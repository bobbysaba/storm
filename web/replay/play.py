"""Play a prepared day (build.py) as if it were live: the server keeps its own
clock, hands the same boards what a live viewer would have received by then,
and starts over at the end. Nothing is fetched or rendered."""
import json
import logging
import threading
import time
from bisect import bisect_right
from datetime import datetime, timezone
from pathlib import Path

from core.annotation import Annotation
from core.drawing import DrawingAnnotation
from core.observation import Observation
from core.scan_sector import ScanSector
from core.storm_cone import StormCone
from data.satellite.frames import MESO_KEEP_S
from web.hazard_text import HazardText
from web.hub import Hub
from web.plots import PreparedPlots
from web.radar import RadarBoard
from web.relay import HAZARD_CALLS, ItemBoard, VehicleBoard
from web.replay import FORMAT
from web.satellite import SatelliteBoard
from web.surface import SurfaceBoard

log = logging.getLogger(__name__)

STEP_S = 0.5
# how long after a scan starts a live viewer would have had it
RADAR_DELAY_S = 60
SATELLITE_DELAY_S = 30
SURFACE_DELAY_S = 180
CONUS_FRAMES = 10
ITEMS = {"annotation": (Annotation, "on_annotation"), "drawing": (DrawingAnnotation, "on_drawing"),
         "cone": (StormCone, "on_cone"), "scan": (ScanSector, "on_scan")}


def utc(epoch: float) -> datetime:
    return datetime.fromtimestamp(epoch, timezone.utc)


class Day:
    """The folder build.py wrote."""

    def __init__(self, folder: Path):
        self.folder = folder
        read = lambda name: json.loads((folder / name).read_text(encoding="utf-8"))
        manifest = read("manifest.json")
        if manifest["format"] != FORMAT:
            raise ValueError(f"{folder}: replay format {manifest['format']}, this server plays {FORMAT}")
        seconds = lambda key: datetime.fromisoformat(manifest[key].replace("Z", "+00:00")).timestamp()
        self.site = manifest["site"]
        self.start, self.end = seconds("start"), seconds("end")
        self.data_end = max(seconds("data_end"), self.end) if "data_end" in manifest else self.end
        self.vehicles = sorted(
            ([row[0], vehicle, row] for vehicle, rows in read("vehicles.json").items() for row in rows),
            key=lambda v: v[0])
        self.items = read("items.json")                     # [epoch, kind, record], oldest first
        self.hazards = read("hazards.json")                 # layer -> [[epoch, args]]
        self.texts = read("texts.json")                     # "kind|identifier" -> [[epoch, text]]
        self.radar = read("radar.json")                     # scans, oldest first
        # ARCHIVE's radar (level2.py): the volumes' times, and what each has
        self.level2 = []
        if (folder / "level2.json").is_file():
            self.level2 = [dict(read(f"level2/{t}.json"), t=t) for t in read("level2.json")["volumes"]]
        # ARCHIVE's profiles (profiles.py): lidar winds, observed soundings
        self.winds = read("winds.json") if (folder / "winds.json").is_file() else None
        self.soundings = read("soundings.json") if (folder / "soundings.json").is_file() else None
        self.lidar = read("lidar.json") if (folder / "lidar.json").is_file() else None   # lidar.py
        satellite = read("satellite.json") if (folder / "satellite.json").is_file() else []
        self.satellite = sorted(satellite, key=lambda f: f["t"])
        self.conus = {f["token"]: f for f in self.satellite if f["sector"] == "conus"}
        # {station id: {name, lat, lon, rows}}; rows are [epoch, temp, dew, wind, direction, pressure]
        stations = read("surface.json") if (folder / "surface.json").is_file() else {}
        self.stations = stations
        self.surface = sorted(([row[0], station, row] for station, s in stations.items() for row in s["rows"]),
                              key=lambda r: r[0])
        self.plots = PreparedPlots(folder / "plots")


class _Cursor:
    """The entries of a time-ordered list that have come due since the last call."""

    def __init__(self, entries: list, at=lambda entry: entry[0]):
        self._entries, self._times, self._done = entries, [at(e) for e in entries], 0

    def due(self, now: float) -> list:
        end = bisect_right(self._times, now)
        got, self._done = self._entries[self._done:end], max(self._done, end)
        return got


class Replay:
    """Stands where the live server has its feeds. Has the radar's ``texture``,
    the satellite's ``image``, the hazards' ``texts``, and the vehicles'
    ``history`` and station plots for the HTTP server."""

    def __init__(self, day: Day, hub: Hub, icon_for=lambda vid: None, speed: float = 1.0,
                 clock=time.monotonic, delayed: bool = True):
        """``delayed``: hand things over when a live viewer would have had them,
        not at their own times as ARCHIVE does."""
        self.day, self.hub, self.speed = day, hub, speed
        self._radar_delay, self._satellite_delay, self._surface_delay = (
            (RADAR_DELAY_S, SATELLITE_DELAY_S, SURFACE_DELAY_S) if delayed else (0, 0, 0))
        self._icon_for = icon_for
        self._clock = clock
        self._began = clock()
        self._now = day.start
        self._lap = -1
        self._stop = threading.Event()
        self.texts = HazardText(fetch=self._text)
        self._radar = self._vehicles = self._satellite = self._surface = None

    def position(self) -> tuple[int, float]:
        """(how many times the day has started over, the replay's time now)."""
        elapsed = (self._clock() - self._began) * self.speed
        lap, into = divmod(elapsed, self.day.end - self.day.start)
        return int(lap), self.day.start + into

    def step(self) -> None:
        lap, now = self.position()
        self._now = now
        if lap == self._lap:
            self._advance(now)
            return
        self._lap = lap
        # everything up to now, then one new picture for every browser
        with self.hub.rebuild():
            self._rewind()
            self._advance(now)

    def _rewind(self) -> None:
        day = self.day
        self._vehicles = VehicleBoard(self.hub, icon_for=self._icon_for, plots=day.plots or None)
        self._surface = SurfaceBoard(self.hub, day.plots)
        self._items = ItemBoard(self.hub, 8)
        self._radar = RadarBoard(self.hub, self._vehicles.positions_at)
        self._satellite = SatelliteBoard(self.hub, clock=lambda: utc(self._now),
                                         positions_at=self._vehicles.positions_at)
        self.texts.clear()
        self._due_vehicles = _Cursor(day.vehicles)
        self._due_surface = _Cursor(day.surface, at=lambda r: r[0] + self._surface_delay)
        self._due_items = _Cursor(day.items)
        self._due_hazards = {layer: _Cursor(found) for layer, found in day.hazards.items()}
        self._due_radar = _Cursor(day.radar, at=lambda s: s["t"] + self._radar_delay)
        self._due_satellite = _Cursor(day.satellite, at=lambda f: f["t"] + self._satellite_delay)
        self._conus: list = []
        # there is no broker; the day's vehicles and items arrive as if from one
        self.hub.status("broker", "ok")

    def _advance(self, now: float) -> None:
        for t, vehicle, row in self._due_vehicles.due(now):
            _, lat, lon, temp, dew, speed, direction, pressure, heading = row
            obs = Observation(vehicle_id=vehicle, timestamp=utc(t), lat=lat, lon=lon,
                              temperature_c=temp, dewpoint_c=dew, wind_speed_ms=speed,
                              wind_dir_deg=direction, pressure_mb=pressure, heading_deg=heading)
            self._vehicles.on_obs(obs, utc(t))
        self._vehicles.tick(utc(now))
        # a station only needs its newest report of those now due
        latest = {station: row for _, station, row in self._due_surface.due(now)}
        for station, row in latest.items():
            self._surface.on_obs(station, self.day.stations[station]["name"],
                                 self._station_obs(station, row), utc(now))
        self._surface.tick(utc(now))
        for t, kind, record in self._due_items.due(now):
            if record.get("deleted"):
                self._items.remove(kind, record["id"])
                continue
            cls, method = ITEMS[kind]
            try:
                getattr(self._items, method)(cls.from_dict(record), utc(t))
            except Exception as exc:
                log.warning("%s %s: %s", kind, record.get("id"), exc)
        self._items.tick(utc(now))
        calls = {key: fn for fn, key in HAZARD_CALLS.values()}
        for layer, cursor in self._due_hazards.items():
            found = cursor.due(now)
            if found:
                args = self.texts.tag(layer, list(found[-1][1]))
                self.hub.publish(calls[layer], args, key=layer)
        # scans too old for the loop aren't worth reading
        for scan in self._due_radar.due(now):
            if scan["t"] >= now - MESO_KEEP_S:
                self._add_radar(scan)
        conus = False
        for frame in self._due_satellite.due(now):
            if frame["t"] < now - MESO_KEEP_S:
                continue
            if frame["sector"] == "conus":
                self._conus = (self._conus + [frame])[-CONUS_FRAMES:]
                conus = True
            else:
                self._satellite.on_frame(frame["sector"], frame["band"], utc(frame["t"]),
                                         self._file(frame["token"]), frame["bbox"])
        if conus:
            self._satellite.on_conus([(utc(f["t"]), {"token": f["token"], "bbox": f["bbox"]})
                                      for f in self._conus])

    def _station_obs(self, station: str, row: list) -> Observation:
        t, temp, dew, speed, direction, pressure = row
        where = self.day.stations[station]
        return Observation(vehicle_id=station, timestamp=utc(t), lat=where["lat"], lon=where["lon"],
                           temperature_c=temp, dewpoint_c=dew, wind_speed_ms=speed,
                           wind_dir_deg=direction, pressure_mb=pressure)

    def _add_radar(self, scan: dict) -> None:
        folder = self.day.folder / "radar"
        textures = {name: (folder / f"{scan['token']}.{name}.png").read_bytes()
                    for name in ("data", "az", "lut")}
        self._radar.add(scan["product"], scan["token"], datetime.fromisoformat(scan["time"]), scan["label"],
                        scan["meta"], textures)

    def _file(self, token: str) -> bytes:
        return (self.day.folder / "satellite" / f"{token}.webp").read_bytes()

    # -- what the HTTP server asks for ----------------------------------------
    def texture(self, token: str, name: str) -> bytes | None:
        return self._radar.texture(token, name) if self._radar else None

    def image(self, token: str) -> bytes | None:
        # only names in the day's own list reach a file
        if token in self.day.conus:
            return self._file(token)
        return self._satellite.image(token) if self._satellite else None

    def history(self, vehicle_id: str, since: float = 0.0) -> dict | None:
        return self._vehicles.history(vehicle_id, since) if self._vehicles else None

    def station_plot(self, station_id: str) -> bytes | None:
        return self._surface.image(station_id) if self._surface else None

    def _text(self, kind: str, identifier: str) -> str:
        sent = [text for t, text in self.day.texts.get(f"{kind}|{identifier}", []) if t <= self._now]
        return sent[-1] if sent else "(No discussion text found)"

    # -- running --------------------------------------------------------------
    def tell_time(self) -> None:
        """Browsers date everything by this clock, not their own."""
        self.hub.status("clock", {"now": int(self.position()[1] * 1000), "speed": self.speed})

    def start(self) -> None:
        self.step()
        self.tell_time()
        threading.Thread(target=self._run, daemon=True).start()
        log.info("replaying %s to %s, %gx", utc(self.day.start), utc(self.day.end), self.speed)

    def _run(self) -> None:
        told = self._clock()
        while not self._stop.wait(STEP_S):
            try:
                self.step()
                if self._clock() - told >= 1:
                    told = self._clock()
                    self.tell_time()
            except Exception:
                log.exception("replay step failed")

    def stop(self) -> None:
        self._stop.set()
