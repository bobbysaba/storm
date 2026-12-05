"""Doppler lidar (archive LIDAR): which lidars have files for the session, where
and when each scanned, the one picked, and the sweep drawn from it.

``LidarSession`` takes the combined lidar fetcher (archive/combined.py: its
``sources``, ``survey``, ``load_files``, optional ``stares``) and keeps what it
reports. It says what to show as events. Buttons, the scan and stare windows,
the map and the status line are the front end's; so is anything about the
clock, which the session asks for through callables.

A lidar is picked like a radar station: while LIDAR is open, every place a lidar
scanned from this session is marked (core/lidar_scans.locations). Picking one
moves the clock to its first scan; its sweeps are drawn as the clock reaches
them (each held until the next, up to 10 min), and its scanning periods show
under the time slider.
"""
import logging
import math
import threading
import time
from datetime import datetime
from typing import Callable

from core import lidar_scans
from core.events import Event

log = logging.getLogger(__name__)

SURVEY_WAIT_MAX_S = 180            # the survey waits this long at most for startup to settle
STARES_ONLY = "Doppler lidar: vertical stares only for this date"


def _spawn_thread(fn, *args) -> None:
    threading.Thread(target=fn, args=args, daemon=True, name="lidar-render").start()


class LidarSession:
    """
    Events (any thread: the caller's, the fetcher's, or the render thread's):
      button(enabled, tooltip): the LIDAR buttons
      status(text): the drawer's lidar button
      message(text): the status line
      uncheck(): close the LIDAR drawer
      activity_begin(key, text), activity_end(key): "Loading …" in the archive indicator
      markers(list): the location markers for the map (dicts: key, lat, lon,
          label, hover, selected); empty while LIDAR is closed
      location_details(spec): the picked location, for the drawer, the scan window and
          the slider (a dict: place, details, spans, coverage_label, scans,
          heading, notice); None when none is picked
      clock_to(when): pause the clock and move it here
      open_scans(): show the picked lidar's scan window
      image(result): draw this rendered sweep (a dict: png, bounds, metadata);
          None takes it off the map
      stares(available, tooltip): the STARES button
      load_guests(): load the guest providers' vehicles (the survey needs their tracks)
    """

    EVENTS = ("button", "status", "message", "uncheck", "activity_begin", "activity_end",
              "markers", "location_details", "clock_to", "open_scans", "image", "stares", "load_guests")

    def __init__(self, fetcher, *, span: Callable[[], tuple],
                 drawer_open: Callable[[], bool] = lambda: False,
                 has_guests: Callable[[], bool] = lambda: False,
                 waiting: Callable[[], bool] = lambda: False,
                 schedule: Callable[[int, Callable], None] = lambda ms, fn: None,
                 current_time: Callable[[], datetime] = lambda: datetime.min,
                 pick_scan: Callable[[list], object] | None = None,
                 radar_site: Callable[[], dict | None] = lambda: None,
                 renderer: Callable | None = None,
                 spawn: Callable = _spawn_thread,
                 monotonic: Callable[[], float] = time.monotonic):
        """``span()`` is the (start, end) the session's scans fall in;
        ``waiting()`` says startup or the vehicle tracks are still loading;
        ``pick_scan(scans)`` the scan the map should show (the scan window's, else
        the one at the clock); ``radar_site()`` the case radar ({site_id, lat,
        lon}); ``renderer(scan, field, min_intensity)`` -> (png, bounds, metadata)."""
        for name in self.EVENTS:
            setattr(self, name, Event())
        self.fetcher = fetcher
        self._span = span
        self._drawer_open = drawer_open
        self._has_guests = has_guests
        self._waiting = waiting
        self._schedule = schedule
        self._current_time = current_time
        self._pick_scan = pick_scan or (lambda scans: lidar_scans.scan_at(scans, current_time()))
        self._radar_site = radar_site
        self._renderer = renderer
        self._spawn = spawn
        self._monotonic = monotonic
        self._lock = threading.RLock()

        self.assets: dict = {}            # instrument -> its files found for the session
        self.sites: dict = {}             # fixed lidar -> recorded site (its files' header)
        self.files_by: dict = {}          # instrument -> loaded files (RawLidarRays with .scans)
        self.large_by: dict = {}          # instrument -> files held back for size
        self.large_loading: set = set()   # instruments whose held-back files are loading
        self.locations: list = []         # every place a lidar scanned from
        self.survey_done = False
        self.survey_pending = False       # a guest's: waits for the drawer to open
        self.location = None              # the picked location
        self.scans: list = []             # its scans
        self.field = "velocity"
        self.min_intensity = None
        self.draw_on_map = False
        self.generation = 0               # bumped whatever makes a render in flight stale
        self.drawn_key = None             # (scan, field, min intensity) on the map now
        self.render_in_flight = False
        self.render_pending = False
        self.awaiting_first_render = False
        self.on_map = False
        self.button_enabled = False       # what the LIDAR buttons were last told
        self.stare_assets: dict = {}      # instrument -> its stare files for the session

    # ── what the fetcher found ───────────────────────────────────────────

    def assets_ready(self, assets_by_source: dict) -> None:
        found, unresolved = {}, set()
        for source in self.fetcher.sources:
            assets = assets_by_source.get(source.platform_id)
            if assets is None and source.platform_id in assets_by_source:
                unresolved.add(source.instrument)
            elif assets:
                found.setdefault(source.instrument, []).extend(assets)
        self.assets = found
        available = bool(found)
        stares_only = not available and bool(self.stare_assets)
        self._button(
            available or stares_only,
            self._described("Doppler lidar") if available
            else STARES_ONLY if stares_only
            else "Couldn't check for lidar data" if unresolved else "No lidar data for this date")
        if not available:
            self.status.emit(
                "Couldn't check the lidars" if unresolved
                else "No lidar scans this date; see STARES" if stares_only else "No lidar data this date")
            if self._drawer_open() and not stares_only:
                self.uncheck.emit()
            return
        if self._has_guests() and not self._drawer_open():
            # a guest provider's lidars (NSSL's, without its profile): nothing
            # downloads until the drawer is opened, and the truck needs the
            # provider's vehicle track, which loads then
            self.survey_pending = True
            self.status.emit("Finding lidar scans…")
            return
        self._begin_survey()

    def _button(self, enabled: bool, tooltip: str) -> None:
        self.button_enabled = enabled
        self.button.emit(enabled, tooltip)

    def _described(self, what: str) -> str:
        description = str(getattr(self.fetcher, "description", "") or "")
        return f"{what}: {description}" if description else what

    def drawer_toggled(self, on: bool) -> None:
        if not on or not self.survey_pending:
            return
        self.load_guests.emit()
        self._begin_survey()

    def _begin_survey(self) -> None:
        self.survey_pending = False
        self.status.emit("Finding lidar scans…")
        self.activity_begin.emit("lidar-survey", "Loading lidar scans…")
        self.start_survey(self._monotonic())

    def start_survey(self, since: float) -> None:
        """Survey once startup has settled (the first radar image drawn, the
        vehicle tracks loaded: the truck's scans are placed from its track), so
        the big files don't load on top of them. After 3 min it goes anyway."""
        if self._waiting() and self._monotonic() - since < SURVEY_WAIT_MAX_S:
            self._schedule(1000, lambda: self.start_survey(since))
            return
        self.fetcher.survey(dict(self.assets))

    def stares_found(self, found: dict) -> None:
        self.stare_assets = {k: v for k, v in found.items() if v}
        stares = self.fetcher.stares
        names = [stares.name(k) for k in dict.fromkeys(s.instrument for s in stares.sources)
                 if k in self.stare_assets]
        unresolved = any(v is None for v in found.values())
        self.stares.emit(
            bool(names),
            f"Vertical stares (time-height) from {', '.join(names)}" if names
            else "Couldn't check for lidar stares" if unresolved else "No lidar stares this date")
        if names and not self.button_enabled:
            # no scans found (yet): stares alone still open the drawer
            self._button(True, STARES_ONLY)

    def sites_ready(self, sites: dict) -> None:
        self.sites = dict(sites)
        for instrument in sites:
            self.rebuild_locations(instrument)

    def file_ready(self, instrument: str, rays) -> None:
        self.files_by.setdefault(instrument, []).append(rays)
        self.rebuild_locations(instrument)

    def large_file(self, instrument: str, asset, size: int) -> None:
        log.info("Lidar %s: %s (%.0f MB) loads once picked", instrument, asset.filename, size / 1e6)
        self.large_by.setdefault(instrument, []).append(asset)
        if self.location is not None and self.location.instrument == instrument:
            self._load_large(instrument)

    def _load_large(self, instrument: str) -> None:
        """The picked lidar's larger files, held back from the survey."""
        assets = self.large_by.pop(instrument, [])
        if assets:
            self.large_loading.add(instrument)
            self.fetcher.load_files(instrument, assets)

    def instrument_loaded(self, instrument: str, files: int = 0) -> None:
        self.large_loading.discard(instrument)
        self._maybe_end_location_loading()
        self._show_status()

    def survey_finished(self) -> None:
        self.survey_done = True
        self.activity_end.emit("lidar-survey")
        self._show_status()

    def error(self, msg: str) -> None:
        log.warning("Raw lidar: %s", msg)
        loc = self.location
        if loc is not None and msg.startswith(f"{loc.instrument}: "):
            # e.g. a held-back file over the download cap: say why scans are missing
            self.message.emit(f"Lidar: {msg[len(loc.instrument) + 2:]}")

    def _show_status(self) -> None:
        """On the lidar button while none is picked."""
        if not self.survey_done:
            return
        n = len(self.locations)
        self.status.emit(
            f"Pick a lidar on the map ({n} location{'s' if n != 1 else ''})" if n
            else "No lidar PPI scans this session")

    def rebuild_locations(self, instrument: str) -> None:
        scans = lidar_scans.timeline(self.files_by.get(instrument, []), *self._span())
        found, unplaced = lidar_scans.locations(instrument, scans, self.sites.get(instrument))
        if unplaced:
            log.info("Lidar %s: %d scan(s) with no position", instrument, unplaced)
        self.locations = [loc for loc in self.locations if loc.instrument != instrument] + found
        chosen = self.location
        if chosen is not None and chosen.instrument == instrument:
            # the same place, now with whatever the new file added
            same = next((loc for loc in found if chosen.scans and chosen.scans[0] in loc.scans), None)
            if same is not None:
                self.location = same
                self.scans = same.scans
                self._show_location_details()
                self.render_sweep()
        self.show_locations(self._drawer_open())
        self._show_status()

    # ── what a location is called ────────────────────────────────────────

    def place(self, loc) -> str:
        """'CLAMPS1 trailer · NWC Vehicle Bay', 'Lidar truck · 22:03Z deployment'"""
        return f"{self.source_text(loc.instrument, 'name')} · {loc.place or loc.deployment}"

    def marker_label(self, loc) -> str:
        """The map marker's text: a mobile lidar's says which deployment."""
        mobile = any(s.mobile for s in self.fetcher.sources if s.instrument == loc.instrument)
        return loc.deployment if mobile else self.source_text(loc.instrument, "marker")

    def source_text(self, instrument: str, field: str) -> str:
        """A lidar's name or marker from the provider's sources (NSSL's
        "Lidar truck" / "Truck"), else its instrument id."""
        for source in self.fetcher.sources:
            if source.instrument == instrument and getattr(source, field, ""):
                return str(getattr(source, field))
        return instrument

    def location_text(self, loc, with_distance: bool = True) -> str:
        text = f"{self.place(loc)} ({loc.lat:.3f}, {loc.lon:.3f})"
        return text + (self.distance_from_radar(loc.lat, loc.lon) if with_distance else "")

    def distance_from_radar(self, lat: float, lon: float) -> str:
        radar = self._radar_site()
        if radar is None:
            return ""
        dlat = math.radians(lat - radar["lat"])
        dlon = math.radians(lon - radar["lon"]) * math.cos(math.radians(radar["lat"]))
        return f", {6371.0 * math.hypot(dlat, dlon):.0f} km from {radar['site_id']}"

    @staticmethod
    def heading_text(loc) -> str:
        """How a location's scan directions were set: a fixed lidar's are
        north-referenced; a mobile one's come from the heading in its files, or
        from its compass when a file has none."""
        sources = list({id(s.source): s.source for s in loc.scans}.values())
        if not any(getattr(getattr(r, "source", None), "mobile", False) for r in sources):
            return "Heading: fixed site (north-referenced)"
        prov = [r.provenance for r in sources]
        if any(p.get("north_referenced") is False for p in prov):
            return "Heading: unknown (no recorded heading or compass) — not mapped"
        estimated = [p["truck_heading_estimate_deg"] for p in prov
                     if p.get("heading_missing_in_file") and p.get("truck_heading_estimate_deg") is not None]
        if estimated:
            return f"Heading: estimated from the vehicle compass (~{estimated[0]:.0f}°) ⚠ not in the file"
        recorded = [p["truck_heading_deg"] for p in prov if p.get("truck_heading_deg") is not None]
        return f"Heading: recorded in the file ({recorded[0]:.0f}°)" if recorded else "Heading: recorded in the file"

    # ── the location markers ─────────────────────────────────────────────

    def show_locations(self, shown: bool) -> None:
        """Every lidar location while LIDAR is open, the picked one ringed;
        hovering one tells when it scanned and how its scan directions were set."""
        markers = []
        for loc in (self.locations if shown else []):
            chosen = loc is self.location
            n = len(loc.scans)
            hover = (f"{self.place(loc)}\n"
                     f"{lidar_scans.describe_periods(lidar_scans.periods(loc.scans))}"
                     f" · {n} PPI scan{'s' if n != 1 else ''}\n"
                     f"{self.heading_text(loc)}\n"
                     + ("Showing its scans" if chosen else "Click to show its scans"))
            markers.append({"key": loc.key, "lat": loc.lat, "lon": loc.lon,
                            "label": self.marker_label(loc), "hover": hover, "selected": chosen})
        self.markers.emit(markers)

    def location_clicked(self, key: str) -> None:
        loc = next((l for l in self.locations if l.key == key), None)
        if loc is None:
            return
        self.location = loc
        self.scans = loc.scans
        self.generation += 1
        self.drawn_key = None
        self._set_image(None)
        self.activity_begin.emit("lidar-location", f"Loading {self.place(loc)}…")
        self.awaiting_first_render = True
        self._load_large(loc.instrument)        # any larger files follow in the background
        # to its first scan, so what was happening then is on screen; the clock
        # moves before the drawer's field list (which redraws) is filled
        self.clock_to.emit(loc.start)
        self._show_location_details()
        self.open_scans.emit()                  # picking a lidar opens its scans
        self.show_locations(self._drawer_open())
        self.render_sweep()                     # even if the clock was already there
        self.message.emit(f"Lidar: {self.location_text(loc, False)}, "
                          f"first scan {loc.start:%H:%M:%S} UTC")

    def _show_location_details(self) -> None:
        loc = self.location
        if loc is None:
            self.location_details.emit(None)
            return
        spans = lidar_scans.periods(loc.scans)
        n = len(loc.scans)
        details = (f"{self.location_text(loc)}\n{lidar_scans.describe_periods(spans)} · "
                   f"{n} PPI scan{'s' if n != 1 else ''}\n"
                   f"{self.heading_text(loc)}\nClick to center the map on it")
        sources = list({id(s.source): s.source for s in loc.scans}.values())
        notice = next((r.provenance for r in sources
                       if r.provenance.get("heading_missing_in_file")
                       or r.provenance.get("north_referenced") is False), None)
        self.location_details.emit({
            "place": self.place(loc), "details": details, "spans": spans,
            "coverage_label": self.location_text(loc, False), "scans": loc.scans,
            "heading": self.heading_text(loc), "notice": notice,
        })

    # ── the sweep on the map ─────────────────────────────────────────────

    def draw_toggled(self, on: bool) -> None:
        """Draw the scan window's scan on the map, or stop (it stays picked)."""
        self.draw_on_map = on
        self.generation += 1
        self.drawn_key = None
        if not on:
            self._set_image(None)
            return
        self.render_sweep()

    def field_selected(self, field: str) -> None:
        self.field = field
        self.render_sweep()

    def min_intensity_changed(self, value) -> None:
        self.min_intensity = value
        self.render_sweep()

    def render_sweep(self) -> None:
        """Draw the sweep at the clock, but only when that's a different sweep
        (or field, or filter) from the one on the map: a sweep is held for
        minutes, and redrawing it on every clock tick only churns the map."""
        if not self.scans or not self.draw_on_map:
            self.awaiting_first_render = False
            self._maybe_end_location_loading()
            return
        scan = self._pick_scan(self.scans)
        key = (id(scan) if scan is not None else None, self.field, self.min_intensity)
        if key == self.drawn_key:
            return
        with self._lock:
            self.generation += 1
            if self.render_in_flight:
                self.render_pending = True
                return
            self.drawn_key = key
            self.render_in_flight = True
            generation = self.generation
        self._spawn(self._render, scan, self.field, self.min_intensity, generation)

    def _render(self, scan, field: str, min_intensity, generation: int) -> None:
        """Runs on a background thread: one sweep's PNG, or why there's none."""
        if scan is None:
            self.render_done({"generation": generation, "error": "no PPI scan now", "quiet": True})
            return
        try:
            png, bounds, metadata = self._renderer(scan, field, min_intensity)
        except Exception as exc:  # noqa: BLE001
            if not isinstance(exc, ValueError):
                log.error("Lidar sweep render failed: %s", exc, exc_info=True)
            self.render_done({"generation": generation, "error": str(exc)})
            return
        metadata["scan"] = scan.describe()
        self.render_done({"generation": generation, "png": png, "bounds": bounds,
                          "metadata": metadata})

    def render_done(self, result: dict) -> None:
        with self._lock:
            self.render_in_flight = False
        current = result["generation"] == self.generation
        if current:
            self.awaiting_first_render = False
            self._maybe_end_location_loading()
        if current and self.location is not None and self.draw_on_map:
            if "error" in result:
                if not result.get("quiet"):
                    self.message.emit(f"Lidar: {result['error']}")
                self._set_image(None)
            else:
                self._set_image(result)
                meta = result["metadata"]
                self.message.emit(
                    f"Lidar: {self.place(self.location)} · {meta['scan']} · "
                    f"{meta['field']} {meta['vmin']:g} … {meta['vmax']:g} {meta['units']}".rstrip())
        with self._lock:
            pending, self.render_pending = self.render_pending, False
        if pending:
            self.drawn_key = None               # what's drawn may be stale: check again
            self.render_sweep()

    def _set_image(self, result: dict | None) -> None:
        self.on_map = result is not None
        self.image.emit(result)

    def _maybe_end_location_loading(self) -> None:
        """The picked lidar is ready once its held-back files have loaded and
        its first sweep (or "no sweep now") has come back."""
        loc = self.location
        if loc is None or (not self.awaiting_first_render
                           and loc.instrument not in self.large_loading):
            self.activity_end.emit("lidar-location")
