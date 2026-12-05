"""The hazard layers: SPC outlooks, watches and MDs, NWS warnings, the CWA
overlay, the legend, and the text behind a clicked polygon."""
import json
import threading
from typing import Protocol

from core.events import Event
from data.hazards import discussion
from data.hazards.feed import HazardFeed

OUTLOOK_CATEGORIES = ("MRGL", "SLGHT", "ENH", "MDT", "HIGH")
SPC_PRODUCTS = ("tor", "wind", "hail", "prob", "sig")
SPC_DAY_PRODUCTS = {
    1: ("outlook", "tor", "wind", "hail"),
    2: ("outlook", "tor", "wind", "hail"),
    3: ("outlook", "prob"),
    **{day: ("prob",) for day in range(4, 9)},
}
# the SPC modes and the layer-health key each one lights
MODE_LAYERS = {"outlook": "spc_outlook", **{p: f"spc_{p}" for p in SPC_PRODUCTS}}
MODE_LABELS = {
    "outlook": "SPC outlook", "tor": "SPC tornado", "wind": "SPC wind",
    "hail": "SPC hail", "prob": "SPC probability", "sig": "SPC significant",
}


class FilterStore(Protocol):
    """Where the NWS phenomenon filter survives a restart."""

    def load(self) -> set[str] | None: ...
    def save(self, codes: set[str] | None) -> None: ...


class HazardSession:
    """
    Events:
      layer_active(key, enabled): a layer's health key was switched
      visibility(kind, key, enabled): show or hide on the map. ``kind`` is
          "category" (key MRGL..HIGH), "product" (key tor..sig), or one of
          "watches", "mds", "nws", "cwa" (key None)
      fetching(text): something is being fetched; say so
      data_received(): a layer has data (or a poll found nothing failing)
      spc(cat, wind, hail, tor, prob, sig), nws(geojson), watches(geojson),
      mds(geojson): the feed's data, after data_received
      legend(active_layers, nws_phenoms): the legend's contents changed
      error(text): a fetch failed
      text_loading(titles): a click is fetching these polygons' text
      text_ready(title, text): one polygon's text arrived
    """

    EVENTS = ("layer_active", "visibility", "fetching", "data_received", "spc", "nws", "watches",
              "mds", "legend", "error", "text_loading", "text_ready")

    def __init__(self, feed: HazardFeed | None = None, store: FilterStore | None = None,
                 archive: bool = False):
        for name in self.EVENTS:
            setattr(self, name, Event())
        self.feed = feed if feed is not None else HazardFeed()
        self._store = store
        self._archive = archive
        self.nws_phenoms: set[str] = set()      # in the last NWS fetch, filter or no
        self.spc_day = 1
        self.spc_mode = ""
        self._generation = 0                    # which click's text is still wanted
        self._lock = threading.Lock()

        feed = self.feed
        feed.spc_received.connect(self._on_spc)
        feed.nws_received.connect(self._on_nws)
        feed.nws_raw_phenoms_received.connect(self._on_phenoms)
        feed.spc_watches_received.connect(self._on_watches)
        feed.spc_mds_received.connect(self._on_mds)
        feed.up_to_date.connect(self.data_received.emit)
        feed.fetch_error.connect(self.error.emit)

    # lifecycle

    def saved_filter(self) -> set[str] | None:
        """The NWS filter from the last run, for a caller to show and apply
        (set_nws_filter) before start()."""
        return self._store.load() if self._store else None

    def start(self) -> None:
        self.feed.start()

    def stop(self) -> None:
        self.feed.stop()

    # data from the feed

    def _on_spc(self, *geojson) -> None:
        self.data_received.emit()
        self.spc.emit(*geojson)

    def _on_nws(self, geojson) -> None:
        self.data_received.emit()
        self.nws.emit(geojson)

    def _on_watches(self, geojson) -> None:
        self.data_received.emit()
        self.watches.emit(geojson)

    def _on_mds(self, geojson) -> None:
        self.data_received.emit()
        self.mds.emit(geojson)

    def _on_phenoms(self, phenoms) -> None:
        """From the raw (unfiltered) NWS data, so turning a phenomenon off in
        the legend doesn't remove the button that turns it back on."""
        self.nws_phenoms = set(phenoms or ())
        self.update_legend()

    # commands

    def update_legend(self) -> None:
        self.legend.emit(self.feed.active_layers(), self.nws_phenoms)

    def fetch(self) -> None:
        """The refresh button."""
        self.fetching.emit("Refreshing hazards…")
        self.feed.fetch_now()

    def _fetch_or_replay(self, fresh: bool, replay, text: str) -> None:
        if fresh:
            replay()
        else:
            self.fetching.emit(text)
            self.feed.fetch_now()

    def set_spc_day(self, day: int) -> None:
        self.spc_day = day
        self.feed.set_spc_day(day)

    def set_spc_mode(self, mode: str) -> None:
        """``mode``: one of MODE_LAYERS, or "" for none."""
        feed = self.feed
        self.spc_mode = mode
        for m, layer in MODE_LAYERS.items():
            self.layer_active.emit(layer, mode == m)
        outlook_on = mode == "outlook"
        for key in OUTLOOK_CATEGORIES:
            feed.set_spc_category_enabled(key, outlook_on)
            self.visibility.emit("category", key, outlook_on)
        for key in SPC_PRODUCTS:
            feed.set_spc_product_enabled(key, mode == key)
            self.visibility.emit("product", key, mode == key)

        if mode:
            label = f"Fetching {MODE_LABELS.get(mode, 'SPC')}…"
            cached = feed.spc_category_cached() if outlook_on else (
                feed.spc_product_cached(mode) if mode in SPC_PRODUCTS else True)
            if not cached:
                feed.force_spc_refresh()
                self.fetching.emit(label)
                feed.fetch_now()
            else:
                self._fetch_or_replay(feed.is_spc_fresh(), feed.emit_cached_spc, label)
        self.update_legend()

    def set_watches(self, enabled: bool) -> None:
        self.layer_active.emit("spc_watches", enabled)
        self.feed.set_spc_watches_enabled(enabled)
        self.visibility.emit("watches", None, enabled)
        if enabled:
            self._fetch_or_replay(self.feed.is_watches_fresh(), self.feed.emit_cached_watches,
                                  "Fetching SPC watches…")
        self.update_legend()

    def set_mds(self, enabled: bool) -> None:
        self.layer_active.emit("spc_mds", enabled)
        self.feed.set_spc_mds_enabled(enabled)
        self.visibility.emit("mds", None, enabled)
        if enabled:
            self._fetch_or_replay(self.feed.is_mds_fresh(), self.feed.emit_cached_mds,
                                  "Fetching SPC MDs…")
        self.update_legend()

    def set_nws(self, enabled: bool) -> None:
        self.layer_active.emit("nws_warnings", enabled)
        self.feed.set_nws_enabled(enabled)
        self.visibility.emit("nws", None, enabled)
        if enabled:
            self._fetch_or_replay(self.feed.is_nws_fresh(), self.feed.emit_cached_nws,
                                  "Fetching NWS warnings…")
        self.update_legend()

    def set_cwa(self, enabled: bool) -> None:
        """The map loads the static GeoJSON the first time it is shown."""
        self.layer_active.emit("cwa", enabled)
        self.visibility.emit("cwa", None, enabled)

    def set_nws_filter(self, codes: set[str] | None) -> None:
        """``codes``: the phenomena to show; none or empty shows all. Saved, and
        applied to the map now."""
        codes = set(codes) if codes else None
        self.feed.set_nws_filter(codes)
        if self._store:
            self._store.save(codes)
        if self.feed.is_nws_fresh():
            self.feed.emit_cached_nws()
        else:
            self.feed.fetch_now()

    # a click on a polygon

    def click(self, payload: str, spc_day: int | None = None, archive_time=None) -> None:
        """``payload`` is what the map sends for a click: the features under it.
        ``spc_day`` is the one on screen (ARCHIVE keeps its own, not the live
        feed's). In ARCHIVE the text is the archive time's, not now's."""
        try:
            raw = json.loads(payload)
        except ValueError:
            return
        stamp = archive_time.strftime("%Y-%m-%dT%H:%M:%SZ") if archive_time is not None else None
        found = discussion.targets(raw, spc_day or self.spc_day, stamp)
        if not found:
            return
        with self._lock:
            self._generation += 1
            generation = self._generation
        self.text_loading.emit([t[0] for t in found])
        for title, kind, identifier in found:
            threading.Thread(target=self._fetch_text, args=(generation, title, kind, identifier),
                             daemon=True).start()

    def _fetch_text(self, generation: int, title: str, kind: str, identifier) -> None:
        text = discussion.fetch_text(kind, identifier, archive=self._archive)
        with self._lock:
            current = generation == self._generation
        if current:         # a newer click has replaced this one's panel
            self.text_ready.emit(title, text)
