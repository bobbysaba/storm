"""Surface stations (ASOS) for browsers: each station's latest report as a
station plot, colored by its age as on the desktop."""
import threading
from datetime import datetime

from ui.layers.surface_plot_layer import _surface_obs_fingerprint
from web.hub import Hub


class SurfaceBoard:
    """Keeps every station's latest report and tells browsers what its plot
    looks like. Which stations a visitor sees is theirs, by the box they draw."""

    def __init__(self, hub: Hub, plots):
        self._hub = hub
        self._plots = plots
        self._lock = threading.Lock()
        self._stations: dict[str, tuple] = {}       # id -> (name, obs)
        self._shown: dict[str, str] = {}            # id -> token

    def on_obs(self, station_id: str, name: str, obs, now: datetime) -> None:
        with self._lock:
            self._stations[station_id] = (name, obs)
            self._show(station_id, now)

    def tick(self, now: datetime) -> None:
        """Recolor the plots whose reports have aged."""
        with self._lock:
            for station_id in self._stations:
                self._show(station_id, now)

    def image(self, station_id: str) -> bytes | None:
        with self._lock:
            token = self._shown.get(station_id)
        return self._plots.image(token) if token else None

    def _show(self, station_id: str, now: datetime) -> None:
        name, obs = self._stations[station_id]
        key, _lat, _lon, color = _surface_obs_fingerprint(obs, station_id, now)
        token = self._plots.add(key, color)
        if self._shown.get(station_id) == token:
            return
        self._shown[station_id] = token
        self._hub.status("surface", {"id": station_id, "name": name, "lat": obs.lat, "lon": obs.lon,
                                     "token": token}, key=f"surface:{station_id}")
