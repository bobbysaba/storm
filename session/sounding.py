"""Point soundings: which kind the SOUNDING drawer is in, what a click fetches,
what to show when one arrives, which comparison pills to offer, and when a
shown sounding is refetched. Showing it (the Skew-T viewer, the map's click
modes) is the front end's job."""
import threading
from typing import Callable

from core.events import Event
from core.timers import call_later
from data.stations.sounding_utils import launch_within_radius_km, nearest_obs_station

PROVIDER_REFRESH_S = 5 * 60
PROMPTS = {
    "hrrr": "HRRR sounding — click map",
    "obs": "observed sounding — click a station",
    "provider": "provider soundings",
}


def source_id(key: str) -> str:
    """The [[sources]] id in a pill key ("source:id"), or ""."""
    return key.split(":", 1)[1] if key.startswith("source:") else ""


class SoundingSession:
    """
    Modes, from the drawer's sub-bar: "hrrr", "obs", "provider", "source:<id>"
    live; "obs", "uas", "provider" in ARCHIVE (no model sounding there).

    Events (any thread: the one a fetch finished on):
      map_mode(mode): the map's sounding click mode: "hrrr" (click anywhere),
          "obs" (click a station), or "off"
      prompt(text): the click-mode prompt
      notice(text): say this in the status line ("" clears it)
      loaded(sset, available): show this sounding; ``available`` maps each
          comparison pill to offer to what fetching it needs
      compared(sset): add this to the sounding on screen as a comparison
    """

    EVENTS = ("map_mode", "prompt", "notice", "loaded", "compared")

    def __init__(self, hrrr=None, obs=None, provider=None,
                 comp_hrrr=None, comp_obs=None, comp_provider=None,
                 archive: bool = False,
                 shown: Callable[[], object] = lambda: None,
                 provider_label: Callable[[], str] = lambda: "provider",
                 schedule: Callable[[float, Callable], object] = call_later):
        """The feeds are fetchers with a ``sounding_ready`` and a ``fetch_error``
        event; ``comp_*`` fetch the comparisons. ``shown()`` is the sounding
        the viewer has open, or None when it is closed. ``schedule(delay_s,
        callback)`` runs the callback once, later."""
        for name in self.EVENTS:
            setattr(self, name, Event())
        self.archive = archive
        self._hrrr, self._obs, self._provider = hrrr, obs, provider
        self._comp_hrrr, self._comp_obs, self._comp_provider = comp_hrrr, comp_obs, comp_provider
        self._archive_feed = None
        self._sources = self._comp_sources = None
        self._shown, self._provider_label, self._schedule = shown, provider_label, schedule
        self._lock = threading.RLock()
        self._refresh_generation = {"provider": 0, "source": 0}
        self.active = False
        self.mode = ""
        self.last_provider = None       # for the provider's proximity checks
        self.last_sources: dict = {}    # a sounding source's latest set, by "source:<id>"

        for feed in (hrrr, obs, provider):
            self._listen(feed, self.receive)
        for feed in (comp_hrrr, comp_obs, comp_provider):
            self._listen(feed, self.receive_comparison)

    def _listen(self, feed, on_ready) -> None:
        if feed is not None:
            feed.sounding_ready.connect(on_ready)
            feed.fetch_error.connect(self.report_error)

    def attach_archive(self, feed) -> None:
        """ARCHIVE's fetcher (OBS at the archive clock, and a provider's own)."""
        self._archive_feed = feed
        self._listen(feed, self.receive)

    def attach_sources(self, sources, comparison) -> None:
        """The [[sources]] sounding fetchers: one for the viewer, one for comparisons."""
        self._sources, self._comp_sources = sources, comparison
        self._listen(sources, self.receive)
        self._listen(comparison, self.receive_comparison)

    # the drawer

    def activate(self, mode: str) -> None:
        """The SOUNDING drawer opened, in ``mode``."""
        self.active = True
        self.set_mode(mode)

    def deactivate(self) -> None:
        self.active = False
        self.mode = ""
        self.map_mode.emit("off")

    def set_mode(self, mode: str) -> None:
        if not self.active:
            return
        self.mode = mode
        self.prompt.emit(PROMPTS.get(mode, ""))
        if self.archive:
            self._set_archive_mode(mode)
            return
        if self._hrrr is None:
            return
        if mode == "hrrr":
            self.map_mode.emit("hrrr")
        elif mode == "obs":
            self.map_mode.emit("obs")
        elif mode.startswith("source:"):
            self.map_mode.emit("off")
            self.fetch_source(mode)
        else:
            self.map_mode.emit("off")
            self.fetch_provider()

    def _set_archive_mode(self, mode: str) -> None:
        feed = self._archive_feed
        if mode == "obs":
            self.map_mode.emit("obs")
        elif mode == "uas":
            self.map_mode.emit("off")
            name = str(getattr(feed, "uas_name", "") or "UAS")
            self.prompt.emit(f"{name} profiles")
            self.notice.emit(f"Fetching {name} profiles…")
            feed.fetch_uas()
        else:
            self.map_mode.emit("off")
            self.notice.emit(f"Fetching {self._provider_label()} soundings…")
            feed.fetch_provider_sounding()

    # fetching

    def click_map(self, lat: float, lon: float) -> None:
        self.notice.emit("Fetching HRRR sounding…")
        self._hrrr.fetch(lat, lon)

    def click_station(self, station_id: str, name: str, lat: float, lon: float, elev: float) -> None:
        self.notice.emit(f"Fetching OBS sounding {station_id}…")
        if self.archive:
            self._archive_feed.fetch_obs_sounding(station_id, lat, lon, elev)
        else:
            self._obs.fetch(station_id, name, lat, lon, elev)

    def fetch_provider(self) -> None:
        """The provider's live soundings (the drawer's button, or its context-menu entry)."""
        if self._provider is None:
            return
        self.notice.emit(f"Fetching {self._provider_label()} soundings…")
        self._provider.fetch()

    def fetch_source(self, key: str, comparison: bool = False) -> None:
        feed = self._comp_sources if comparison else self._sources
        source = feed.sources.get(source_id(key)) if feed is not None else None
        if source is None:
            return
        self.notice.emit(f"Fetching {source.name}…")
        feed.fetch(source.id)

    def request_comparison(self, source: str, meta: dict) -> None:
        """The viewer's inactive pill was clicked: fetch that sounding to add."""
        if source == "hrrr":
            lat, lon = meta.get("lat", 0.0), meta.get("lon", 0.0)
            if lat == 0.0 and lon == 0.0:
                return
            self.notice.emit("Fetching HRRR comparison sounding…")
            self._comp_hrrr.fetch(lat, lon)
        elif source == "obs":
            station_id = meta.get("station_id", "")
            if not station_id:
                return
            self.notice.emit(f"Fetching OBS comparison sounding {station_id}…")
            self._comp_obs.fetch(station_id, meta.get("name", ""), meta.get("lat", 0.0),
                                 meta.get("lon", 0.0), meta.get("elev", 0.0))
        elif source == "provider":
            self.notice.emit(f"Fetching {self._provider_label()} comparison sounding…")
            self._comp_provider.fetch()
        elif source.startswith("source:"):
            self.fetch_source(source, comparison=True)

    # arrivals

    def receive(self, sset) -> None:
        """A sounding to show (from any fetcher, or a drawer's own)."""
        self.notice.emit("")
        with self._lock:
            if sset.is_provider:
                self.last_provider = sset
        self._remember(sset, shown=True)
        self.loaded.emit(sset, self.available_sources(sset))
        if sset.is_provider and not self.archive:
            self._arm("provider", PROVIDER_REFRESH_S, self._refresh_provider)
        else:
            self._disarm("provider")

    def receive_comparison(self, sset) -> None:
        self.notice.emit("")
        with self._lock:
            if sset.is_provider:
                self.last_provider = sset
        self._remember(sset, shown=False)
        self.compared.emit(sset)

    def report_error(self, message: str) -> None:
        self.notice.emit(f"Sounding: {message}" if self.archive else f"Sounding error: {message}")

    def available_sources(self, sset) -> dict:
        """The comparison pills to offer beside ``sset``: those near enough to
        compare, each with what fetching it needs."""
        available = {}
        with self._lock:
            provider = self.last_provider
            others = dict(self.last_sources)
        # sounding sources fetched this session, near enough to compare
        for key, other in others.items():
            if key != sset.source and launch_within_radius_km(other.lat, other.lon, sset.lat, sset.lon):
                available[key] = {}

        near_provider = (provider is not None
                         and launch_within_radius_km(provider.lat, provider.lon, sset.lat, sset.lon))
        if sset.source == "hrrr":
            obs = nearest_obs_station(sset.lat, sset.lon)
            if obs:
                available["obs"] = obs
            if near_provider:
                available["provider"] = {}
        elif sset.source == "obs":
            available["hrrr"] = {"lat": sset.lat, "lon": sset.lon}
            if near_provider:
                available["provider"] = {}
        elif sset.source in ("provider", "retrieval", "uas") or sset.source.startswith("source:"):
            if sset.lat != 0.0 or sset.lon != 0.0:
                available["hrrr"] = {"lat": sset.lat, "lon": sset.lon}
                obs = nearest_obs_station(sset.lat, sset.lon)
                if obs:
                    available["obs"] = obs

        if self.archive:
            # the comparison fetchers read "now", and archive has no HRRR source
            available.pop("hrrr", None)
        return available

    def stop(self) -> None:
        """Drop any refetch that is waiting."""
        self._disarm("provider")
        self._disarm("source")

    # refetching what the viewer shows

    def _remember(self, sset, shown: bool) -> None:
        """Keep a sounding source's latest set for comparisons; while the
        viewer shows it, refetch it every refresh_min."""
        if not sset.source.startswith("source:"):
            if shown:
                self._disarm("source")
            return
        with self._lock:
            self.last_sources[sset.source] = sset
        if shown and self._sources is not None:
            source = self._sources.sources[source_id(sset.source)]
            self._arm("source", source.refresh_min * 60, self._refresh_source)

    def _arm(self, which: str, delay_s: float, callback: Callable) -> None:
        with self._lock:
            self._refresh_generation[which] += 1
            generation = self._refresh_generation[which]

        def fire():
            with self._lock:
                current = generation == self._refresh_generation[which]
            if current:
                callback()
        self._schedule(delay_s, fire)

    def _disarm(self, which: str) -> None:
        with self._lock:
            self._refresh_generation[which] += 1

    def _refresh_provider(self) -> None:
        sset = self._shown()
        if self.archive or sset is None or not sset.is_provider or self._provider is None:
            return
        self._arm("provider", PROVIDER_REFRESH_S, self._refresh_provider)
        self._provider.fetch()

    def _refresh_source(self) -> None:
        sset = self._shown()
        if sset is not None and sset.source.startswith("source:"):
            self.fetch_source(sset.source)
