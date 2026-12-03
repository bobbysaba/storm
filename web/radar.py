"""The viewer's live radar: one site's recent reflectivity scans, turned into
the textures the map page's WebGL layer draws (ui/map/radar_gl.py). The server
does that once per scan, whoever is looking; each browser does the drawing."""
import logging
import threading
from collections import OrderedDict
from datetime import timedelta

from data.radar.feed import BACKFILL_COUNT, RadarFeed
from data.radar.radar_decoder import decode_nexrad_l3
from ui.map import radar_gl
from web.hub import Hub

log = logging.getLogger(__name__)

PRODUCT = "N0B"                     # super-resolution base reflectivity
PRODUCT_NAME = "REFLECTIVITY (SR)"  # as the desktop's product list
# the loop, as the desktop's: this many scans, none much older than the newest
FRAMES = BACKFILL_COUNT
WINDOW = timedelta(minutes=35)
# scans whose textures can still be asked for: the loop's, and the ones a
# browser may still be fetching as newer scans arrive
KEEP = FRAMES + 2
# every texture is sent to every visitor, so spend a little more on it than
# the desktop does
COMPRESS_LEVEL = 6


class RadarBoard:
    def __init__(self, hub: Hub, positions_at=lambda when: {}):
        """``positions_at`` says where the team's vehicles were at a scan's time."""
        self._hub = hub
        self._positions_at = positions_at
        self._lock = threading.Lock()
        self._textures: OrderedDict[str, dict[str, bytes]] = OrderedDict()
        self._frames: list = []             # (scan time, what browsers are told), oldest first

    def on_data(self, site: str, product: str, raw: bytes) -> None:
        scan = decode_nexrad_l3(site, product, raw)
        if scan is None or (self._frames and scan.scan_time <= self._frames[-1][0]):
            return
        if not radar_gl.supports(scan):
            log.warning("%s: the browser can't draw this scan", scan.label)
            return
        payload = radar_gl.build_payload(scan, compress_level=COMPRESS_LEVEL)
        # names this one scan for good: browsers cache its textures by it
        token = f"{scan.site}-{scan.product}-{int(scan.scan_time.timestamp())}"
        self.add(token, scan.scan_time, scan.label, payload["meta"],
                 {name: payload[f"{name}_png"] for name in ("data", "az", "lut")})

    def add(self, token: str, when, label: str, meta: dict, textures: dict[str, bytes]) -> None:
        """A drawn scan, newer than any held: keep it and tell the browsers."""
        # stored before browsers hear of it, so they never ask too early
        with self._lock:
            self._textures[token] = textures
            while len(self._textures) > KEEP:
                self._textures.popitem(last=False)
        frame = {"label": label, "time": when.isoformat(), "meta": meta, "token": token}
        self._frames.append((when, frame))
        self._frames = [f for f in self._frames if f[0] >= when - WINDOW][-FRAMES:]
        self._hub.status("radar", {"frames": [dict(f, vehicles=self._positions_at(when))
                                              for when, f in self._frames]})
        log.info("radar: %s", label)

    def texture(self, token: str, name: str) -> bytes | None:
        with self._lock:
            return self._textures.get(token, {}).get(name)


def start_radar(site: str, hub: Hub, positions_at) -> tuple[RadarBoard, RadarFeed]:
    """Follow one site, starting with the scans the loop needs."""
    board = RadarBoard(hub, positions_at)
    feed = RadarFeed(backfill=FRAMES)
    feed.new_data.connect(board.on_data)
    feed.fetch_error.connect(lambda why: log.warning("radar: %s", why))
    feed.set_site(site)
    feed.set_products([PRODUCT])
    feed.start()
    return board, feed
