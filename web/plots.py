"""Station plots for browsers: the desktop's own images
(ui/layers/station_plot_layer.py), each named by what it shows.

A live server renders one when a browser first asks for it. A replay's were
all rendered by web/replay/build.py. Either way a browser's token only looks up
an image the server already knows about.
"""
import hashlib
import threading
from collections import OrderedDict
from pathlib import Path

from ui.layers.station_plot_layer import _display_key, render_cached

# a vehicle plot's center dot; a surface station's is its report's age color
VEHICLE_COLOR = "#E8EAF0"
KEEP = 20000        # a loop's older plots must still render


def name(key: tuple, color: str) -> str:
    return hashlib.sha256(repr((key, color)).encode()).hexdigest()[:20]


def vehicle_plot(obs) -> tuple[tuple, str]:
    return _display_key(obs), VEHICLE_COLOR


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
