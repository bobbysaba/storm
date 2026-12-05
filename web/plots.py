"""Station plots for browsers: the desktop's own images
(ui/layers/station_plot_layer.py), each named by what it shows.

A live server renders one when a browser first asks for it. A replay's were
all rendered by web/replay/build.py. Either way a browser's token only looks up
an image the server already knows about.
"""
import base64
import hashlib
import logging
import threading
from collections import OrderedDict
from pathlib import Path

from ui.layers.station_plot_layer import _display_key, render_cached

log = logging.getLogger(__name__)

# a vehicle plot's center dot; a surface station's is its report's age color
VEHICLE_COLOR = "#E8EAF0"
KEEP = 20000        # a loop's older plots must still render


def name(key: tuple, color: str) -> str:
    return hashlib.sha256(repr((key, color)).encode()).hexdigest()[:20]


def vehicle_plot(obs) -> tuple[tuple, str]:
    return _display_key(obs), VEHICLE_COLOR


def publish_vehicle_plot(hub, plots: "RenderedPlots", shown_cache: dict, vehicle) -> None:
    """Render/cache a vehicle's station plot when its readings change, or move it."""
    obs = getattr(vehicle, "latest_obs", None)
    if obs is None or vehicle.lat is None or vehicle.lon is None:
        return
    key, color = vehicle_plot(obs)
    token = plots.add(key, color)
    pos = (round(vehicle.lat, 5), round(vehicle.lon, 5))
    prev = shown_cache.get(vehicle.id)
    if prev and prev[0] == token:
        if prev[1] != pos:
            shown_cache[vehicle.id] = (token, pos)
            hub.publish("stormMoveStationPlot", [vehicle.id, vehicle.lat, vehicle.lon])
        return
    try:
        png_bytes = plots.image(token)
    except Exception as exc:
        log.warning("Vehicle station plot render failed for %s: %s", vehicle.id, exc)
        return
    if not png_bytes:
        return
    shown_cache[vehicle.id] = (token, pos)
    b64 = base64.b64encode(png_bytes).decode("ascii")
    hub.publish("stormAddStationPlot", [vehicle.id, vehicle.lat, vehicle.lon, b64],
                key=f"vehplot:{vehicle.id}")


def drop_vehicle_plot(hub, shown_cache: dict, vehicle_id: str) -> None:
    """Remove a vehicle's station plot marker from the map and Hub state."""
    shown_cache.pop(vehicle_id, None)
    hub.drop(f"vehplot:{vehicle_id}", "stormRemoveStationPlot", [vehicle_id])


class RenderedPlots:
    """For a live server: remembers what each token shows, renders on request."""

    def __init__(self):
        self._lock = threading.Lock()
        self._shown: OrderedDict[str, tuple] = OrderedDict()
        self._drawing = threading.Lock()        # one matplotlib figure at a time

    def add(self, key: tuple, color: str) -> str:
        token = name(key, color)
        with self._lock:
            self._shown[token] = (key, color)
            self._shown.move_to_end(token)
            while len(self._shown) > KEEP:
                self._shown.popitem(last=False)
        return token

    def image(self, token: str) -> bytes | None:
        with self._lock:
            found = self._shown.get(token)
        if found is None:
            return None
        with self._drawing:
            return render_cached(*found)


class PreparedPlots:
    """For a replay: the folder of PNGs build.py rendered."""

    def __init__(self, folder: Path):
        self._folder = folder
        # only names that are really there reach a file
        self._known = {p.stem for p in folder.glob("*.png")}

    def __bool__(self) -> bool:
        return bool(self._known)

    def add(self, key: tuple, color: str) -> str:
        return name(key, color)

    def image(self, token: str) -> bytes | None:
        return (self._folder / f"{token}.png").read_bytes() if token in self._known else None
