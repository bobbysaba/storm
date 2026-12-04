"""The viewer's live satellite: the MESO images the server holds, with the
CONUS times, told to every browser. The server renders each scan once."""
import logging
import math
import threading
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timezone

from data.satellite.feed import BANDS, LOOP_STRIDE_S, SECTORS, SatelliteFeed
from data.satellite.frames import MESO_KEEP_S, thin_meso_frames
from web.hub import Hub

log = logging.getLogger(__name__)

# images that have left a loop but that a browser may still be fetching
KEEP_RETIRED = 8
# below this sun elevation at a sector's centre, visible imagery shows little
NIGHT_BELOW_DEG = 5.0


def sun_elevation(lat: float, lon: float, when: datetime) -> float:
    """Degrees above the horizon, good to about half a degree."""
    when = when.astimezone(timezone.utc)
    day = when.timetuple().tm_yday
    hours = when.hour + when.minute / 60 + when.second / 3600
    g = 2 * math.pi / 365 * (day - 1 + (hours - 12) / 24)
    declination = (0.006918 - 0.399912 * math.cos(g) + 0.070257 * math.sin(g)
                   - 0.006758 * math.cos(2 * g) + 0.000907 * math.sin(2 * g))
    equation_of_time = 229.18 * (0.000075 + 0.001868 * math.cos(g) - 0.032077 * math.sin(g)
                                 - 0.014615 * math.cos(2 * g) - 0.040849 * math.sin(2 * g))
    hour_angle = math.radians((hours * 60 + equation_of_time + 4 * lon) / 4 - 180)
    phi = math.radians(lat)
    return math.degrees(math.asin(
        math.sin(phi) * math.sin(declination)
        + math.cos(phi) * math.cos(declination) * math.cos(hour_angle)))


@dataclass(frozen=True)
class _Frame:
    timestamp: datetime
    token: str
    bbox: list


class SatelliteBoard:
    def __init__(self, hub: Hub, clock=lambda: datetime.now(timezone.utc), positions_at=lambda when: {}):
        """``positions_at`` says where the team's vehicles were at a frame's time,
        for when satellite drives the loop and VEH is on."""
        self._hub = hub
        self._positions_at = positions_at
        self._clock = clock
        self._lock = threading.Lock()
        self._frames: dict[tuple[str, str], list[_Frame]] = {}
        self._images: dict[str, bytes] = {}
        self._retired: OrderedDict[str, bytes] = OrderedDict()

    def on_frame(self, sector: str, band: str, when: datetime, webp: bytes, bbox: list) -> None:
        # names this one scan for good: browsers cache its image by it
        token = f"{sector}-{band}-{int(when.timestamp())}"
        held = self._frames.get((sector, band), [])
        frames = sorted([f for f in held if f.token != token] + [_Frame(when, token, list(bbox))],
                        key=lambda f: f.timestamp)
        # by age too: after an idle spell the newest few held can be hours old
        recent = [f for f in frames
                  if (frames[-1].timestamp - f.timestamp).total_seconds() <= MESO_KEEP_S]
        kept = thin_meso_frames(recent, LOOP_STRIDE_S)
        self._frames[sector, band] = kept
        # stored before browsers hear of it, so they never ask too early
        with self._lock:
            self._images[token] = webp
            for gone in {f.token for f in frames} - {f.token for f in kept}:
                self._retired[gone] = self._images.pop(gone)
            while len(self._retired) > KEEP_RETIRED:
                self._retired.popitem(last=False)
        newest = kept[-1]
        west, south, east, north = newest.bbox
        night = sun_elevation((south + north) / 2, (west + east) / 2, self._clock()) < NIGHT_BELOW_DEG
        self._hub.status("satellite", {
            "sector": sector, "band": band, "night": night,
            "frames": [{"time": f.timestamp.isoformat(), "token": f.token, "bbox": f.bbox,
                        "vehicles": self._positions_at(f.timestamp)} for f in kept],
        }, key=f"satellite:{sector}:{band}")
        log.debug("satellite: %s %s %s", sector, band, when.strftime("%H:%M:%SZ"))

    def on_conus_times(self, times: list[datetime]) -> None:
        # "iso" is the TIME the map page asks nowCOAST for
        self.on_conus([(t, {"iso": t.strftime("%Y-%m-%dT%H:%M:%S.000Z")}) for t in times])

    def on_conus(self, frames: list[tuple[datetime, dict]]) -> None:
        """The CONUS loop, oldest first: each frame's time, and what draws it."""
        self._hub.status("satellite", {
            "sector": "conus", "band": "vis",
            "frames": [{"time": t.isoformat(), **draws, "vehicles": self._positions_at(t)}
                       for t, draws in frames],
        }, key="satellite:conus")

    def on_idle(self, kind: str) -> None:
        """Nothing new is coming, so stop telling new browsers what was last
        seen. The images stay, for the loop when someone returns."""
        if kind == "conus":
            self._hub.forget("satellite:conus")
            return
        for sector in SECTORS:
            for band in BANDS:
                self._hub.forget(f"satellite:{sector}:{band}")

    def has(self, sector: str, band: str, when: datetime) -> bool:
        return any(f.timestamp == when for f in self._frames.get((sector, band), []))

    def image(self, token: str) -> bytes | None:
        with self._lock:
            return self._images.get(token) or self._retired.get(token)


def start_satellite(hub: Hub, positions_at=lambda when: {}) -> tuple[SatelliteBoard, SatelliteFeed]:
    board = SatelliteBoard(hub, positions_at=positions_at)
    feed = SatelliteFeed(watched=lambda: hub.client_count > 0, held=board.has)
    feed.new_frame.connect(board.on_frame)
    feed.conus_times.connect(board.on_conus_times)
    feed.idle.connect(board.on_idle)
    feed.start()
    return board, feed
