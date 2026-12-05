"""A contours source on the map: which runs and fields it has, which fields are
on, and the tiles to draw for the run on screen.

``ContourSession`` keeps what the source listed and what was fetched, and says
what to show as events. The drawer, the map and the status line are the front
end's job; the run on screen is the drawer's, so the session asks for it
(``current_time``).
"""
from datetime import datetime
from typing import Callable

from core.events import Event
from data.fetchers.contour_fetcher import ContourFeed

DEFAULT_MAXZOOM = 8


def overlay_time_label(value: object) -> str:
    """"15:00Z" from an ISO valid time, else what can be read of it."""
    text = str(value or "")
    if not text:
        return ""
    try:
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        return datetime.fromisoformat(text).strftime("%H:%MZ")
    except ValueError:
        if "T" in text:
            return text.split("T", 1)[1].replace(":00Z", "Z")[:6]
    return text


def clip_bounds(source: list[float], area: tuple | None) -> list[float]:
    """``source`` ([w, s, e, n]) cut to ``area`` (the offline tiles' bounds,
    None for no limit); the source's own if they don't overlap."""
    if not area or len(source) != 4:
        return source
    west = max(source[0], area[0])
    south = max(source[1], area[1])
    east = min(source[2], area[2])
    north = min(source[3], area[3])
    if west >= east or south >= north:
        return source
    return [west, south, east, north]


class ContourSession:
    """
    Events (any thread: the feed's, or the caller's):
      times(runs): the source's runs, oldest first
      products(variables): the fields of the run on screen
      status(text): the drawer's status
      message(text): the status line
      layer_active(on): the layer pill's contours entry
      layer_success(valid_time): fields drawn; ``valid_time`` is ISO or None
      layer_error(text): something failed
      overlay(spec): draw this field (a dict: product, tile_url, source_layer,
          bounds [w, s, e, n], minzoom, maxzoom, units, tile_key, tile_path)
      cleared(product): take this field off the map
      visible(on): show or hide the contours
      opaque(): the contours go back to full opacity
    """

    EVENTS = ("times", "products", "status", "message", "layer_active",
              "layer_success", "layer_error", "overlay", "cleared", "visible",
              "opaque")

    def __init__(self, feed: ContourFeed, label: str = "Contours",
                 current_time: Callable[[], str] = lambda: "",
                 area: Callable[[], tuple | None] = lambda: None):
        """``current_time()`` is the run picked in the drawer ("" for none);
        ``area()`` the bounds the map has tiles for, if limited."""
        for name in self.EVENTS:
            setattr(self, name, Event())
        self.feed = feed
        self.label = label
        self._current_time = current_time
        self._area = area
        self.runs: list = []
        self.variables_by_time: dict[str, list] = {}
        self.active: set[str] = set()
        self.visible_on = False
        self.current_metadata: dict | None = None
        self.status_text = ""
        self._cache: dict[tuple[str, str], dict] = {}
        feed.times_ready.connect(self._on_times)
        feed.variables_ready.connect(self._on_variables)
        feed.overlay_ready.connect(self._on_overlay)
        feed.fetch_error.connect(self._on_error)

    def start(self) -> None:
        self.feed.refresh_catalog()
        self.status.emit(f"{self.label}: times")

    # the drawer

    def drawer_toggled(self, checked: bool) -> None:
        if not checked:
            return
        if not self.runs:
            self.feed.refresh_catalog()
        self.visible_on = bool(self.active)
        self.layer_active.emit(self.visible_on)
        if self.current_metadata and self.visible_on:
            self._display(self.current_metadata)
        self.visible.emit(self.visible_on)

    def product_toggled(self, product_id: str, enabled: bool) -> None:
        if not product_id:
            return
        time_id = self._current_time()
        if enabled:
            self.active.add(product_id)
            self.visible_on = True
            self.layer_active.emit(True)
            self.opaque.emit()
            if time_id:
                self.status.emit(f"loading {product_id}")
                self._fetch(product_id, time_id)
        else:
            self.active.discard(product_id)
            self.cleared.emit(product_id)
            if not self.active:
                self.visible_on = False
                self.layer_active.emit(False)
                self.visible.emit(False)

    def frame_requested(self) -> None:
        """The drawer moved to another run."""
        time_id = self._current_time()
        if not time_id:
            return
        if time_id not in self.variables_by_time:
            self.status.emit(f"loading {self.run_label(time_id)}")
            self.feed.fetch_variables(time_id)
            return
        self.products.emit(self.variables_by_time.get(time_id, []))
        self._fetch_current()

    def refresh_requested(self) -> None:
        self.status.emit("refreshing")
        self.variables_by_time.clear()
        self.feed.refresh_catalog()

    def visible_toggled(self, visible: bool) -> None:
        self.visible_on = bool(visible)
        self.layer_active.emit(self.visible_on)
        if self.visible_on:
            self.opaque.emit()
        self.visible.emit(self.visible_on and bool(self.active))

    # what the source says

    def run_label(self, time_id: str) -> str:
        """A run's label in the drawer's times (e.g. 15:00Z), else its id."""
        for run in self.runs:
            if run.time_id == time_id:
                return run.label
        return time_id

    def _on_times(self, runs) -> None:
        self.runs = list(runs)
        self.times.emit(self.runs)
        self.status.emit(f"{self.label}: {len(self.runs)} times")
        if self.runs:
            self.feed.fetch_variables(self._current_time())

    def _on_variables(self, time_id: str, variables) -> None:
        self.variables_by_time[time_id] = list(variables)
        if time_id != self._current_time():
            return
        self.products.emit(variables)
        self.status.emit(f"{self.run_label(time_id)}: {len(variables)} vars")
        if self.active:
            self._fetch_current()

    def _fetch_current(self) -> None:
        time_id = self._current_time()
        if not time_id:
            return
        available = {getattr(var, "variable_id", "")
                     for var in self.variables_by_time.get(time_id, [])}
        for product_id in sorted(self.active):
            if available and product_id not in available:
                continue
            self._fetch(product_id, time_id)

    def _fetch(self, product_id: str, time_id: str) -> None:
        cached = self._cache.get((product_id, time_id))
        if cached is not None:
            self._on_overlay(cached)
            return
        self.status.emit(f"loading {product_id} {self.run_label(time_id)}")
        self.feed.fetch_overlay(product_id, time_id)

    def _on_overlay(self, metadata: dict) -> None:
        self.current_metadata = metadata
        self.layer_success.emit(metadata.get("valid_time"))
        product_id = str(metadata.get("product") or "")
        time_id = str(metadata.get("time") or self._current_time())
        if product_id and time_id:
            self._cache[(product_id, time_id)] = metadata
        summary = self._summary(metadata)
        self.status_text = summary
        self.status.emit(summary.replace(f"{self.label} ", "", 1))
        self.message.emit(summary)
        if self.visible_on:
            self._display(metadata)

    def _summary(self, metadata: dict) -> str:
        label = str(metadata.get("label") or metadata.get("product") or "")
        valid = overlay_time_label(metadata.get("valid_time"))
        if valid:
            return f"{self.label} {label} valid {valid}"
        time_id = str(metadata.get("time") or "")
        if time_id:
            return f"{self.label} {label} {self.run_label(time_id)}"
        return f"{self.label} {label}"

    def _display(self, metadata: dict) -> None:
        bounds = metadata.get("bounds") or metadata.get("bbox") or []
        if len(bounds) != 4:
            self._on_error("metadata missing bounds")
            return
        tile_url = str(metadata.get("tile_url") or "")
        source_layer = str(metadata.get("source_layer") or "")
        if not tile_url or not source_layer:
            self._on_error("metadata missing tile source")
            return
        self.overlay.emit({
            "product": str(metadata.get("product") or ""),
            "tile_url": tile_url,
            "source_layer": source_layer,
            "bounds": clip_bounds([float(v) for v in bounds], self._area()),
            "minzoom": int(metadata.get("minzoom") or 0),
            "maxzoom": int(metadata.get("maxzoom") or DEFAULT_MAXZOOM),
            "units": str(metadata.get("units") or ""),
            "tile_key": str(metadata.get("tile_key") or ""),
            "tile_path": str(metadata.get("tile_path") or ""),
        })
        self.visible.emit(True)

    def _on_error(self, msg: str) -> None:
        self.status.emit(f"{self.label}: {msg}")
        self.layer_error.emit(str(msg))
