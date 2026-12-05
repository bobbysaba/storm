"""Surface observations: which sources are on, which stations are drawn, and
what the ASOS box asks of the map.

``SurfaceSession`` is live SURFACE (ASOS inside a drawn box, plus the
station_obs [[sources]]); ``ArchiveAsosSession`` is ARCHIVE's ASOS replay on
the archive clock. Both say what happened as events. Drawing the station
plots (the PNG render, the map calls) and the click mode that takes the
box are the front end's job.
"""
import logging
import threading
from typing import Callable

from core.events import Event
from core.timers import call_later
from data.sources import layer_key

log = logging.getLogger(__name__)

ASOS_BOX_PROMPT = "ASOS — drag a box on the map"
ASOS_PLOT_PREFIX = "surface:asos:"      # gives the plots ASOS's hourly age colors
FETCH_DELAY_S = 0.05                    # between the box being drawn and its fetch


def plot_id(station_id: str) -> str:
    """The map plot id of an ASOS station."""
    return f"{ASOS_PLOT_PREFIX}{station_id}"


class SurfaceSession:
    """
    Events (any thread: the feed's, or the caller's):
      layer_active(key, on): a layer was switched; ``key`` is its key in the
          layer pill ("asos", or a source's data.sources.layer_key)
      observations(items, gone, generation): the stations to show now, and the
          ids of those no longer shown. ``generation`` changes whenever what
          should be drawn does; a render for an older one is stale
          (compare with ``generation``)
      removed(ids, generation): a source's plots to take off the map
      status(text): the SURFACE pill and the status line
      notice(text): the status line alone
      diagnostics(info): per-source fetch details for the pill
      error(msg): a fetch failed
      box(on): the ASOS box wants drawing on the map (or is done with)
      asos_switch(on): turn the ASOS button on or off
    """

    EVENTS = ("layer_active", "observations", "removed", "status", "notice",
              "diagnostics", "error", "box", "asos_switch")

    def __init__(self, feed, thin: Callable[[list], list] = lambda items: items,
                 schedule: Callable[[float, Callable], object] = call_later):
        """``feed`` is a SurfaceFeed. ``thin(items)`` drops stations that
        aren't worth drawing (lite mode). ``schedule(delay_s, callback)``
        runs the callback once, later."""
        for name in self.EVENTS:
            setattr(self, name, Event())
        self._feed = feed
        self._thin = thin
        self._schedule = schedule
        self._lock = threading.RLock()
        self._station_ids: set[str] = set()
        self.generation = 0
        self.asos_on = False
        feed.observations_updated.connect(self.receive)
        feed.status_updated.connect(self.status.emit)
        feed.diagnostics_updated.connect(self.diagnostics.emit)
        feed.error.connect(self.report_error)

    # the drawer

    def source_toggled(self, source: str, enabled: bool) -> None:
        """A station_obs source's button."""
        if source not in self._feed.sources:
            return
        self._feed.set_network_enabled(source, enabled)
        self.layer_active.emit(layer_key(source), enabled)
        if not enabled:
            self._drop(f"surface:{source}:")

    def asos_toggled(self, enabled: bool) -> None:
        """ASOS's button. Only asks for a box when none was drawn yet."""
        self.asos_on = enabled
        self._feed.set_asos_enabled(enabled)
        self.layer_active.emit("asos", enabled)
        if enabled and self._feed.asos_bbox is None:
            self.box.emit(True)
        elif not enabled:
            self.box.emit(False)
            self._drop(ASOS_PLOT_PREFIX)

    def new_box(self) -> None:
        """Replace the saved ASOS box with a freshly drawn one."""
        with self._lock:
            self.generation += 1
        self._feed.clear_asos_bbox()
        self._drop(ASOS_PLOT_PREFIX)
        if not self.asos_on:
            self.asos_switch.emit(True)
        else:
            self._feed.set_asos_enabled(True)
            self.layer_active.emit("asos", True)
        self.box.emit(True)

    def box_drawn(self, west: float, south: float, east: float, north: float) -> None:
        """The user finished the box. ASOS stays on, auto-refreshing."""
        self.notice.emit("Fetching ASOS observations…")
        self.box.emit(False)

        def start():
            try:
                self._feed.fetch_asos_bbox(west, south, east, north)
            except Exception as exc:
                log.error("ASOS fetch failed to start: %s", exc, exc_info=True)
                self.notice.emit(f"ASOS fetch error: {exc}")

        self._schedule(FETCH_DELAY_S, start)

    def box_cancelled(self) -> None:
        """Esc / right-click while drawing: leave the box, and with none drawn
        yet ASOS has nothing to show, so turn it off."""
        self.box.emit(False)
        if self._feed.asos_bbox is None and self.asos_on:
            self.asos_switch.emit(False)
            self.notice.emit("ASOS: box canceled")

    # the feed

    def source_enabled(self, source: str) -> bool:
        """Whether a station's source is on (ASOS: on, with a box)."""
        if source in self._feed.sources:
            return self._feed.network_enabled(source)
        if source == "asos":
            return bool(self._feed.asos_enabled and self._feed.asos_bbox is not None)
        return False

    def receive(self, items: list) -> None:
        """A fetch's stations: those of sources still on, thinned."""
        items = self._thin([item for item in items if self.source_enabled(item.get("source", ""))])
        with self._lock:
            self.generation += 1
            generation = self.generation
            incoming = {item["id"] for item in items}
            gone = self._station_ids - incoming
            self._station_ids = incoming
        self.observations.emit(items, gone, generation)

    def report_error(self, msg: str) -> None:
        self.error.emit(msg)
        if str(msg).startswith("ASOS:"):
            self.box.emit(False)

    def _drop(self, prefix: str) -> None:
        """Take a source's stations off the map."""
        with self._lock:
            self.generation += 1
            generation = self.generation
            ids = [sid for sid in self._station_ids if sid.startswith(prefix)]
            self._station_ids.difference_update(ids)
        if ids:
            self.removed.emit(ids, generation)


class ArchiveAsosSession:
    """
    ARCHIVE's ASOS replay: IEM's history for the stations in a drawn box,
    shown as the report each had at the archive clock.

    Events (any thread):
      layer_active(on)
      plots(): a station's report changed, or the clock moved and the age
          colors with it: bring the map's plots in line with ``latest()``
      cleared(): no stations any more
      trails(): the stations that can serve as trail platforms changed
      status(text): the SURFACE pill and the status line
      notice(text): the status line alone
      pill(text): the SURFACE pill alone
      success(): stations arrived
      error(msg)
      box(on): the ASOS box wants drawing on the map (or is done with)
      asos_switch(on): turn the ASOS button on or off
    """

    EVENTS = ("layer_active", "plots", "cleared", "trails", "status", "notice", "pill",
              "success", "error", "box", "asos_switch")

    def __init__(self, feed):
        """``feed`` is an ArchiveAsosFeed."""
        for name in self.EVENTS:
            setattr(self, name, Event())
        self._feed = feed
        self._lock = threading.RLock()
        self._latest: dict[str, tuple] = {}     # plot id -> (name, obs) at the clock
        self.asos_on = False
        self.box_open = False
        feed.station_updated.connect(self._on_station_updated)
        feed.station_removed.connect(self._on_station_removed)
        feed.stations_cleared.connect(self._clear)
        feed.load_started.connect(self._on_load_started)
        feed.load_finished.connect(self._on_load_finished)
        feed.error.connect(self._on_error)

    def latest(self) -> dict[str, tuple]:
        """Plot id -> (name, Observation) at the archive clock."""
        with self._lock:
            return dict(self._latest)

    # the drawer

    def toggled(self, enabled: bool) -> None:
        self.asos_on = enabled
        self.layer_active.emit(enabled)
        if enabled:
            if not self._feed.has_stations() and not self._feed.is_loading():
                self._open_box()
            return
        self._close_box()
        self._feed.clear()
        self._clear()
        self.pill.emit("ASOS: turn on, then drag a box on the map")

    def request_box(self) -> None:
        """"new ASOS bbox": the stations shown stay until a new box is drawn."""
        self._open_box()

    def box_drawn(self, west: float, south: float, east: float, north: float) -> None:
        self.notice.emit("ASOS: finding stations…")
        self.pill.emit("ASOS: finding stations in the box…")
        self._feed.set_bbox(west, south, east, north)

    def box_left(self) -> None:
        """The box mode ended, drawn or not. Backing out with nothing loaded
        turns ASOS off again."""
        self.box_open = False
        if not self._feed.has_stations() and not self._feed.is_loading() and self.asos_on:
            self.asos_switch.emit(False)
            self.notice.emit("ASOS: box canceled")

    def clock_changed(self, when) -> None:
        """The archive clock moved. After the feed has: reports that didn't
        change still age with the clock."""
        self._feed.on_time_changed(when)
        self.plots.emit()

    def trail_observations(self) -> dict:
        """ASOS stations as trail platforms, for time-to-space (a fixed
        station only makes a path relative to the storm)."""
        return {f"ASOS {sid}": rows
                for sid, rows in self._feed.observations_by_station().items() if rows}

    # the feed

    def _open_box(self) -> None:
        self.box_open = True
        self.box.emit(True)

    def _close_box(self) -> None:
        self.box_open = False
        self.box.emit(False)

    def _on_station_updated(self, station_id: str, name: str, obs) -> None:
        with self._lock:
            self._latest[plot_id(station_id)] = (name, obs)
        self.plots.emit()

    def _on_station_removed(self, station_id: str) -> None:
        with self._lock:
            self._latest.pop(plot_id(station_id), None)
        self.plots.emit()

    def _clear(self) -> None:
        with self._lock:
            self._latest = {}
        self.cleared.emit()
        self.trails.emit()

    def _on_load_started(self, count: int) -> None:
        self.status.emit(f"ASOS: fetching history for {count} station{'s' if count != 1 else ''}…")

    def _on_load_finished(self, count: int) -> None:
        if count:
            text = f"ASOS: {count} station{'s' if count != 1 else ''}"
            self.success.emit()
        else:
            text = "ASOS: no reports in this box"
            if not self.box_open:
                self.asos_switch.emit(False)    # (resets the pill)
        self.status.emit(text)
        self.trails.emit()

    def _on_error(self, msg: str) -> None:
        self.error.emit(msg)
        if not self._feed.has_stations() and not self.box_open:
            self.asos_switch.emit(False)
        self.status.emit(msg)
