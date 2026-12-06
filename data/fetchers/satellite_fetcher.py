
import logging
import math
import threading
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.request import urlopen, Request

from core.events import Event
from core.timers import RepeatingTimer, call_later

import runtime_flags

from data import endpoints
from data.satellite import feed as aws
from data.satellite.frames import (
    MAX_FRAMES, MESO_KEEP_S, MESO_THIN_STRIDE_S,  # noqa: F401 -- used here and by tests
    local_meso_history, parse_nowcoast_times as _parse_nowcoast_times, parse_time as _parse_time,
    strip_ns as _strip_ns, thin_meso_frames,
)

log = logging.getLogger(__name__)

IEM_WMS       = endpoints.IEM_GOES_EAST_WMS
IEM_CAPS_URL  = IEM_WMS + "?SERVICE=WMS&VERSION=1.1.1&REQUEST=GetCapabilities"

NOWCOAST_WMS      = endpoints.NOWCOAST_SATELLITE_WMS
NOWCOAST_CAPS_URL = NOWCOAST_WMS + "?SERVICE=WMS&VERSION=1.3.0&REQUEST=GetCapabilities"

BANDS = {"vis": ("02", "goes_visible_imagery"), "ir": ("13", "goes_longwave_imagery")}

CAPS_POLL_MS = 5 * 60 * 1000   # 5 min — matches CONUS scan cadence
MESO_POLL_MS =      60 * 1000  # 1 min — matches MESO scan cadence

REQUEST_TIMEOUT = 20

# fixed CONUS image extent — used as nominal bbox for time-only SatFrames.
CONUS_BBOX = [-116.0, 28.0, -82.0, 49.0]

# meso images are square (sector ≈ 1000×1000 km)
MESO_W, MESO_H = 2048, 2048


@dataclass
class SatFrame:
    timestamp: datetime
    png:       bytes        # empty for CONUS (tile-based); image bytes for MESO
    bbox:      list         # [west, south, east, north]
    band:      str = "vis"
    content_type: str = "image/png"

    @property
    def frame_id(self) -> str:
        return self.timestamp.strftime("%Y%m%dT%H%M%S")

    @property
    def time_str(self) -> str:
        return self.timestamp.strftime("%H:%MZ")

    @property
    def time_iso(self) -> str:
        """ISO 8601 UTC string for WMS TIME parameter."""
        return self.timestamp.strftime("%Y-%m-%dT%H:%M:%S.000Z")


class SatelliteFeed:
    """
    Background poller for satellite imagery.

    Signals:
        band_changed()              — cached frames were cleared for a band switch
        meso_sectors_updated(object)  — {1: bbox_or_None, 2: bbox_or_None}
        frames_updated(str, object)   — (mode, list[SatFrame]) when the cache
                                        changes for that mode.
            mode is one of "conus", "meso1", "meso2".

    CONUS frames have png=b'' — the map uses a MapLibre raster tile source
    pointed at nowCOAST WMS with the frame's TIME value.
    MESO frames have png set to the image bytes. Only the sector set with
    set_active_mode() is polled.
    """

    EVENTS = ("band_changed", "meso_sectors_updated", "frames_updated", "fetch_error")

    def __init__(self, *, aws_meso: bool = False):
        self.band_changed = Event()
        self.meso_sectors_updated = Event()
        self.frames_updated = Event()
        self.fetch_error = Event()

        self._meso_bboxes: dict[int, dict | None] = {1: None, 2: None}
        self._frames:      dict[str, list]         = {"conus": [], "meso1": [], "meso2": []}
        self._active_mode = ""
        self._aws_meso = aws_meso
        self._aws_feed = None
        self._radar_times: tuple[datetime, ...] = ()
        self._aws_history_seconds = MESO_KEEP_S
        self._lock = threading.RLock()
        self.band = "vis"
        self._band_generation = 0

        # per-key inflight guard so parallel polls don't stack up
        self._inflight: set[str | tuple[str, int | aws.SatelliteFeed]] = set()

        self._caps_timer = RepeatingTimer(self._poll_caps, CAPS_POLL_MS)
        self._meso_timer = RepeatingTimer(self._poll_meso, aws.POLL_S * 1000 if aws_meso else MESO_POLL_MS)


    def start(self):
        self._caps_timer.start()
        self._meso_timer.start()

        # stagger initial fetches to avoid simultaneous TLS handshakes
        call_later(2, self._poll_caps)
        log.info("SatelliteFeed: started")

    def stop(self):
        with self._lock:
            self._aws_feed = None
        for t in (self._caps_timer, self._meso_timer):
            t.stop()

    def set_active_mode(self, mode: str):
        """Mode currently shown on the map ("" when the layer is off). MESO
        polling only runs for the active sector; caps polling always runs."""
        mode = (mode or "").strip().lower()
        with self._lock:
            if self._aws_meso and mode != self._active_mode:
                # Selecting a sector again backfills the time spent away.
                self._aws_feed = self._new_aws_feed()
            self._active_mode = mode

    def set_band(self, band: str) -> bool:
        if not isinstance(band, str) or band not in BANDS:
            return False
        with self._lock:
            if band == self.band:
                return True
            self.band = band
            self._band_generation += 1
            if self._aws_meso:
                self._aws_feed = self._new_aws_feed()
            for mode in self._frames:
                self._frames[mode] = []
            self.band_changed.emit()
        if self._active_mode:
            self.fetch_history(self._active_mode)
        return True

    def _spawn_for_band(self, key, worker, *args):
        with self._lock:
            band, generation = self.band, self._band_generation
            self._spawn((key, generation), lambda: worker(band, generation, *args))

    def fetch_now(self, mode: str = ""):
        """Trigger an immediate fetch — pass mode="conus"/"meso1"/"meso2" or
        empty string to refresh everything."""
        targets = [mode] if mode else ["caps", "meso"]
        for m in targets:
            if m in ("caps", "conus"):
                call_later(0, self._poll_caps)
            elif m in ("meso", "meso1", "meso2"):
                call_later(0, self._poll_meso)

    def fetch_history(self, mode: str, count: int = MAX_FRAMES):
        """Backfill recent frames for a mode.
        CONUS: triggers a caps refresh (nowCOAST TIME list is the history).
        MESO: fetches recent AWS scans or the current IEM frame."""
        mode = (mode or "").strip().lower()
        if mode not in ("conus", "meso1", "meso2"):
            return
        if mode == "conus":
            # conus history comes from nowCOAST caps TIME dimension
            self._spawn_for_band("caps", self._worker_caps)
            return
        if self._aws_meso:
            self._poll_meso()
            return
        key = f"{mode}_hist"
        self._spawn_for_band(key, self._worker_history, mode)

    def frames(self, mode: str) -> list:
        """Return a snapshot of the cached frames for the given mode."""
        with self._lock:
            return list(self._frames.get(mode, []))


    def _poll_caps(self):
        self._spawn_for_band("caps", self._worker_caps)

    def _poll_meso(self):
        mode = self._active_mode
        if mode not in ("meso1", "meso2"):
            return
        idx = int(mode[-1])
        with self._lock:
            if self._aws_meso:
                if mode == self._active_mode and self._aws_feed is not None:
                    reader = self._aws_feed
                    self._spawn((mode, reader),
                                lambda: self._worker_aws(mode, reader))
            elif self._meso_bboxes.get(idx):
                self._spawn_for_band(mode, self._worker_meso, idx)
            else:
                self.fetch_history(mode)

    def _spawn(self, key: str | tuple[str, int | aws.SatelliteFeed], fn):
        with self._lock:
            if key in self._inflight:
                return
            self._inflight.add(key)
        threading.Thread(target=self._guarded(key, fn), daemon=True).start()

    def _guarded(self, key: str | tuple[str, int | aws.SatelliteFeed], fn):
        def _run():
            try:
                fn()
            except Exception as exc:
                log.warning("SatelliteFeed[%s]: %s", key, exc)
                request = key[0] if isinstance(key, tuple) else key
                with self._lock:
                    mode = self._active_mode
                    current = not isinstance(key, tuple) or key[1] in (
                        self._band_generation, self._aws_feed)
                    if current and ((request == "caps" and mode == "conus")
                                    or (mode.startswith("meso") and request in (mode, f"{mode}_hist"))):
                        self.fetch_error.emit(str(exc))
            finally:
                with self._lock:
                    self._inflight.remove(key)
        return _run


    def _worker_caps(self, band: str, generation: int):
        if not self._aws_meso:
            self._spawn("meso_caps", self._worker_meso_caps)
        with urlopen(NOWCOAST_CAPS_URL, timeout=REQUEST_TIMEOUT) as resp:
            root = ET.fromstring(resp.read())
        times = _parse_nowcoast_times(root, BANDS[band][1])
        if not times:
            raise ValueError("nowCOAST returned no GOES frame times")
        timestamps = sorted({_parse_time(t) for t in times})
        frames = [SatFrame(timestamp=t, png=b"", bbox=list(CONUS_BBOX), band=band)
                  for t in timestamps[-MAX_FRAMES:]]
        with self._lock:
            if generation != self._band_generation or frames == self._frames["conus"]:
                return
            self._frames["conus"] = frames
            self.frames_updated.emit("conus", frames)

    def set_radar_times(self, times, *, history_seconds: float) -> None:
        """Refresh the listing when the radar playback inventory changes."""
        if not self._aws_meso:
            return
        times = tuple(sorted(set(times)))
        with self._lock:
            if times == self._radar_times:
                return
            self._radar_times = times
            self._aws_history_seconds = max(MESO_KEEP_S, history_seconds)
            if self._active_mode in aws.SECTORS:
                self._aws_feed = self._new_aws_feed()

    def _new_aws_feed(self):
        radar_times = self._radar_times
        reader = aws.SatelliteFeed(
            held=lambda mode, band, when: any(
                frame.band == band and frame.timestamp == when for frame in self.frames(mode)
            ),
            select_history=lambda frames: local_meso_history(frames, radar_times),
            history_seconds=self._aws_history_seconds,
        )
        reader.new_frame.connect(
            lambda mode, band, when, image, bbox: self._on_aws_frame(
                reader, mode, band, when, image, bbox)
        )
        return reader

    def _worker_aws(self, mode: str, reader: aws.SatelliteFeed):
        with self._lock:
            if reader is not self._aws_feed:
                return
            band = self.band
        next_poll = float("-inf")
        while True:
            with self._lock:
                if reader is not self._aws_feed or mode != self._active_mode:
                    return
            now = time.monotonic()
            if now >= next_poll:
                next_poll = now + aws.POLL_S
                reader.poll(datetime.now(timezone.utc), pairs=((mode, band),), raise_errors=True)
            if not reader.work():
                with self._lock:
                    if reader is self._aws_feed:
                        cache = self._frames[mode]
                        kept = local_meso_history(cache, self._radar_times)
                        if len(kept) != len(cache):
                            cache[:] = kept
                            self.frames_updated.emit(mode, list(cache))
                return

    def _on_aws_frame(self, reader, mode, band, when, image, bbox):
        with self._lock:
            if reader is not self._aws_feed or mode != self._active_mode or band != self.band:
                return
            idx = int(mode[-1])
            if not self._frames[mode] or when >= self._frames[mode][-1].timestamp:
                bounds = dict(zip(("west", "south", "east", "north"), bbox))
                if self._meso_bboxes[idx] != bounds:
                    self._meso_bboxes[idx] = bounds
                    self.meso_sectors_updated.emit(dict(self._meso_bboxes))
            self._push_frame(mode, SatFrame(when, image, bbox, band, "image/webp"),
                             self._band_generation)

    def _worker_meso_caps(self):
        with urlopen(IEM_CAPS_URL, timeout=REQUEST_TIMEOUT) as resp:
            iem_xml = resp.read()
        iem_root = ET.fromstring(iem_xml.decode("utf-8", errors="replace"))
        sectors  = _parse_meso_bboxes(iem_root)
        with self._lock:
            self._meso_bboxes = sectors
        self.meso_sectors_updated.emit(sectors)
        log.debug(
            "SatelliteFeed: IEM caps MESO-1=%s  MESO-2=%s",
            sectors.get(1), sectors.get(2),
        )

    def _worker_meso(self, band: str, generation: int, idx: int):
        with self._lock:
            bbox = self._meso_bboxes.get(idx)
        if not bbox:
            return
        w = bbox["west"]; s = bbox["south"]; e = bbox["east"]; n = bbox["north"]
        layer = f"mesoscale-{idx}_ch{BANDS[band][0]}"
        url = _iem_wms_url(layer, w, s, e, n, MESO_W, MESO_H)
        png = self._fetch_image(url)
        if png:
            self._push_frame(f"meso{idx}", SatFrame(
                timestamp=datetime.now(timezone.utc),
                png=png,
                bbox=[w, s, e, n],
                band=band,
            ), generation)

    def _worker_history(self, band: str, generation: int, mode: str):
        """Backfill MESO frames (CONUS history is handled via _worker_caps)."""
        idx   = 1 if mode == "meso1" else 2
        with self._lock:
            bbox = self._meso_bboxes.get(idx)

        if not bbox:
            self._worker_meso_caps()
            with self._lock:
                if not self._meso_bboxes.get(idx):
                    raise ValueError(f"IEM has no bounds for MESO-{idx}")
        # IEM has no TIME dimension, so just fetch the latest frame.
        self._worker_meso(band, generation, idx)

    def _fetch_image(self, url: str) -> bytes:
        """Download a WMS GetMap PNG and return its bytes, or b"" on error."""
        try:
            req = Request(url, headers={"User-Agent": "STORM/1.0"})
            with urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
                ct = resp.headers.get("Content-Type", "")
                if "image" not in ct:
                    log.warning("SatelliteFeed: unexpected Content-Type: %s", ct)
                    return b""
                return resp.read()
        except Exception as exc:
            log.warning("SatelliteFeed: image fetch error: %s", exc)
            return b""

    def _push_frame(self, mode: str, frame: SatFrame, generation: int):
        with self._lock:
            if generation != self._band_generation:
                return
            cache = self._frames.setdefault(mode, [])
            if self._aws_meso:
                if any(old.timestamp == frame.timestamp for old in cache):
                    return
            elif cache and cache[-1].bbox == frame.bbox and cache[-1].png == frame.png:
                return
            cache.append(frame)
            cache.sort(key=lambda item: item.timestamp)
            if self._aws_meso:
                cache[:] = local_meso_history(cache, self._radar_times)
            elif runtime_flags.FLAGS.lite_mode:
                del cache[:-MAX_FRAMES]
            else:
                cache[:] = thin_meso_frames(cache)
            frames_copy = list(cache)
            self.frames_updated.emit(mode, frames_copy)
        log.debug(
            "SatelliteFeed[%s]: cached %s (%d/%d)",
            mode, frame.time_str, len(frames_copy), MAX_FRAMES,
        )



def _parse_meso_bboxes(root: ET.Element) -> dict:
    _strip_ns(root)
    sectors: dict = {1: None, 2: None}
    for layer in root.iter("Layer"):
        name_el = layer.find("Name")
        bbox_el  = layer.find("LatLonBoundingBox")
        if name_el is None or bbox_el is None:
            continue
        name = (name_el.text or "").strip()
        if name == "mesoscale-1_ch02":
            idx = 1
        elif name == "mesoscale-2_ch02":
            idx = 2
        else:
            continue
        try:
            sectors[idx] = {
                "west":  float(bbox_el.attrib["minx"]),
                "south": float(bbox_el.attrib["miny"]),
                "east":  float(bbox_el.attrib["maxx"]),
                "north": float(bbox_el.attrib["maxy"]),
            }
        except (KeyError, ValueError):
            pass
    return sectors


_MERC_R = 6378137.0
_MERC_LAT_LIMIT = 85.05112878


def _lonlat_to_merc(lon: float, lat: float) -> tuple[float, float]:
    lat = max(-_MERC_LAT_LIMIT, min(_MERC_LAT_LIMIT, lat))
    x = math.radians(lon) * _MERC_R
    y = math.log(math.tan(math.pi / 4 + math.radians(lat) / 2)) * _MERC_R
    return x, y


def _iem_wms_url(layer: str, west: float, south: float, east: float, north: float,
                 width: int, height: int, time_str: str | None = None) -> str:
    # render in Web Mercator so the pixel grid matches the MapLibre basemap.
    minx, miny = _lonlat_to_merc(west, south)
    maxx, maxy = _lonlat_to_merc(east, north)
    base = (
        f"{IEM_WMS}?SERVICE=WMS&VERSION=1.1.1&REQUEST=GetMap"
        f"&LAYERS={layer}&SRS=EPSG:3857"
        f"&BBOX={minx},{miny},{maxx},{maxy}&WIDTH={width}&HEIGHT={height}"
        f"&FORMAT=image/png&TRANSPARENT=TRUE&STYLES="
    )
    if time_str:
        base += f"&TIME={time_str}"
    return base
