"""The viewer's radar: one site's recent scans of each product, turned into the
textures the map page's WebGL layer draws (ui/map/radar_gl.py). The server does
that once per scan, whoever is looking; each browser does the drawing."""
import copy
import logging
import threading
from collections import OrderedDict
from datetime import timedelta

import numpy as np

from data.radar.feed import BACKFILL_COUNT, RadarFeed
from data.radar.radar_decoder import decode_nexrad_l3
from ui.map import radar_gl
from ui.map import radar_overlay as ro
from web.hub import Hub

log = logging.getLogger(__name__)

REFLECTIVITY = "N0B"                # super-resolution, and the others' mask
# the desktop's live products under its names for them, reflectivity first so
# it is there to mask the rest.  Velocity is N0G, 0.5 deg like the others: the
# desktop asks for N0U and gets what the catalog has instead, NBU at 1.8 deg.
PRODUCTS = ((REFLECTIVITY, "REFLECTIVITY (SR)"), ("N0G", "VELOCITY"),
            ("N0C", "CORR COEFF"), ("N0K", "SPEC DIFF PHASE"))
# the loop, as the desktop's: this many scans, none much older than the newest
FRAMES = BACKFILL_COUNT
WINDOW = timedelta(minutes=35)
# scans whose textures can still be asked for: the loop's, and the ones a
# browser may still be fetching as newer scans arrive
KEEP = FRAMES + 2
# every texture is sent to every visitor, so spend a little more on it than
# the desktop does
COMPRESS_LEVEL = 6


def _spacing(azimuths) -> float:
    return float(np.median(np.diff(np.sort(np.asarray(azimuths, dtype=float)))))


def masked(scan, ref):
    """``scan`` without the gates where reflectivity is weak or missing, which
    the desktop hides as it draws.  Done to the gate codes here, so the browser
    needs only the one scan."""
    az = np.asarray(scan.azimuths_deg, dtype=float)
    raw = scan.raw
    # 1 deg radials against 0.5 deg reflectivity: cut each in two, so the mask
    # keeps reflectivity's detail
    parts = max(1, round(_spacing(az) / _spacing(ref.azimuths_deg)))
    if parts > 1:
        width = _spacing(az) / parts
        offsets = (np.arange(parts) - (parts - 1) / 2) * width
        az = (az[:, None] + offsets[None, :]).ravel() % 360.0
        raw = np.repeat(raw, parts, axis=0)
    rows = ro._az_row_table(ref.azimuths_deg)[
        (az % 360.0 * (ro._AZ_BINS / 360.0)).astype(np.int32) % ro._AZ_BINS]
    gates = np.rint((scan.ranges_m - ref.first_gate_m) / ref.gate_width_m).astype(np.int64)
    inside = (gates >= 0) & (gates < ref.raw.shape[1])
    values = ref.data[np.ix_(np.maximum(rows, 0), np.where(inside, gates, 0))]
    # NaN compares False, so a missing gate is hidden too
    seen = (values >= ro._MIN_REF_DBZ) & inside[None, :] & (rows >= 0)[:, None]

    out = copy.copy(scan)
    nothing = int(np.flatnonzero(np.isnan(scan.value_table))[0])
    out.raw = np.where(seen, raw, nothing).astype(raw.dtype)
    out.azimuths_deg = az.astype(np.float32)
    return out


def drawable(scan) -> bool:
    """A packed-code scan the shader's textures can hold."""
    return (scan.value_table is not None and scan.geodesy == "sphere"
            and max(scan.raw.shape) <= radar_gl.MAX_TEXTURE)


def prepare(scan, refs: list, compress_level: int = COMPRESS_LEVEL) -> tuple[str, dict, dict]:
    """(token, meta, textures) for one scan.  ``refs`` are the reflectivity
    scans around it; the nearest in time masks any other product, as on the
    desktop."""
    if scan.product != REFLECTIVITY and refs:
        scan = masked(scan, min(refs, key=lambda r: abs(r.scan_time - scan.scan_time)))
    payload = radar_gl.build_payload(scan, compress_level=compress_level)
    # names this one scan for good: browsers cache its textures by it
    token = f"{scan.site}-{scan.product}-{int(scan.scan_time.timestamp())}"
    return token, payload["meta"], {name: payload[f"{name}_png"] for name in ("data", "az", "lut")}


class RadarBoard:
    def __init__(self, hub: Hub, positions_at=lambda when: {}):
        """``positions_at`` says where the team's vehicles were at a scan's time."""
        self._hub = hub
        self._positions_at = positions_at
        self._lock = threading.Lock()
        self._textures: dict[str, OrderedDict] = {}     # product -> token -> textures
        self._frames: dict[str, list] = {}      # product -> (scan time, what browsers are told)
        self._refs: list = []                   # recent reflectivity scans, to mask with

    def on_data(self, site: str, product: str, raw: bytes) -> None:
        scan = decode_nexrad_l3(site, product, raw)
        if scan is None:
            return
        held = self._frames.get(product)
        if held and scan.scan_time <= held[-1][0]:
            return
        if not drawable(scan):
            log.warning("%s: the browser can't draw this scan", scan.label)
            return
        if product == REFLECTIVITY:
            self._refs = [r for r in self._refs if r.scan_time >= scan.scan_time - WINDOW] + [scan]
        token, meta, textures = prepare(scan, self._refs)
        self.add(product, token, scan.scan_time, scan.label, meta, textures)

    def add(self, product: str, token: str, when, label: str, meta: dict,
            textures: dict[str, bytes]) -> None:
        """A drawn scan, newer than any held of its product: keep it and tell
        the browsers."""
        # stored before browsers hear of it, so they never ask too early
        with self._lock:
            kept = self._textures.setdefault(product, OrderedDict())
            kept[token] = textures
            while len(kept) > KEEP:
                kept.popitem(last=False)
        frame = {"label": label, "time": when.isoformat(), "meta": meta, "token": token}
        frames = self._frames.get(product, []) + [(when, frame)]
        frames = self._frames[product] = [f for f in frames if f[0] >= when - WINDOW][-FRAMES:]
        self._hub.status("radar", {"product": product, "frames": [
            dict(f, vehicles=self._positions_at(at)) for at, f in frames]}, key=f"radar {product}")
        log.info("radar: %s", label)

    def texture(self, token: str, name: str) -> bytes | None:
        with self._lock:
            for kept in self._textures.values():
                if token in kept:
                    return kept[token].get(name)
        return None


def start_radar(site: str, hub: Hub, positions_at) -> tuple[RadarBoard, RadarFeed]:
    """Follow one site, starting with the scans the loop needs."""
    board = RadarBoard(hub, positions_at)
    feed = RadarFeed(backfill=FRAMES)
    feed.new_data.connect(board.on_data)
    feed.fetch_error.connect(lambda why: log.warning("radar: %s", why))
    feed.set_site(site)
    feed.set_products([code for code, _ in PRODUCTS])
    feed.start()
    return board, feed
