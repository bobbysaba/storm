"""Live GOES-East imagery for the web server, without Qt.

MESO sectors come from NOAA's Cloud and Moisture Imagery files on AWS (about
20 s after a scan starts), rendered here once; CONUS is only a list of times,
which each browser asks nowCOAST for as map tiles. Nothing is fetched unless
someone is watching.
"""
import io
import logging
import re
import threading
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import quote
from urllib.request import urlopen

from archive.fetchers import goes_scan
from core.events import Event
from data import endpoints
from data.satellite.frames import (
    MAX_FRAMES, MESO_KEEP_S, parse_nowcoast_times, parse_time, thin_meso_frames,
)

log = logging.getLogger(__name__)

SECTORS = ("meso1", "meso2")
BANDS = ("vis", "ir")
CHANNELS = {"vis": "C02", "ir": "C13"}      # 0.5 km and 2 km at the satellite
# visible matches what the desktop draws live; infrared has a quarter of the
# detail, so a wider image would only be bigger
WIDTHS = {"vis": 2048, "ir": 1100}
WEBP_QUALITY = 85

POLL_S = 10
CONUS_POLL_S = 120
REQUEST_TIMEOUT = 20
# how far apart the older frames of a loop are: well inside the 3 minutes a frame
# may trail the loop time and still be shown (session/loop.py), since scans come
# a few seconds over a minute apart at times
LOOP_STRIDE_S = 2 * 60
_TRIES = 3
# how long the feed keeps going after the last viewer leaves, so a reload or a
# dropped phone connection doesn't start over
GRACE_S = 5 * 60
STEP_S = 0.5             # how soon a new viewer, or a new scan to render, is noticed

_KEY_RE = re.compile(r"<Key>([^<]+)</Key>")
_START_RE = re.compile(r"_s(\d{13})")


@dataclass(frozen=True)
class Scan:
    sector: str
    band: str
    timestamp: datetime      # when the scan started
    key: str


def parse_keys(xml: str, sector: str, band: str) -> list[Scan]:
    """The scans in an S3 listing, oldest first."""
    scans = []
    for key in _KEY_RE.findall(xml):
        found = _START_RE.search(key)
        if found:
            when = datetime.strptime(found[1], "%Y%j%H%M%S").replace(tzinfo=timezone.utc)
            scans.append(Scan(sector, band, when, key))
    return sorted(scans, key=lambda s: s.timestamp)


def backfill(scans: list[Scan]) -> list[Scan]:
    """The scans a loop starts with: the newest, and older ones spaced out."""
    if not scans:
        return []
    oldest = scans[-1].timestamp - timedelta(seconds=MESO_KEEP_S)
    return thin_meso_frames([s for s in scans if s.timestamp >= oldest], LOOP_STRIDE_S)


def render(scan: Scan) -> tuple[bytes, list[float]]:
    """(WebP image, [west, south, east, north]) for one scan."""
    from PIL import Image

    url = f"{endpoints.s3_bucket_url(endpoints.GOES19_BUCKET)}/{scan.key}"
    data = goes_scan.load_scan(url, scan.sector, None, width=WIDTHS[scan.band])
    pixels = goes_scan.scan_pixels(data, scan.band)
    image = Image.fromarray(pixels, "RGBA" if scan.band == "ir" else "LA").convert("RGBA")
    out = io.BytesIO()
    image.save(out, "WEBP", quality=WEBP_QUALITY)
    return out.getvalue(), data.bbox


class SatelliteFeed:
    """
    Events, fired on the feed's threads:
        new_frame(sector, band, timestamp, webp, bbox): a MESO image
        conus_times(list[datetime]): the CONUS times nowCOAST has, oldest first
        idle(kind): "meso" or "conus" has stopped fetching, nobody watching, so
            what was last reported will go out of date

    ``watched()`` says whether anyone is watching; ``held(sector, band,
    timestamp)`` whether an image from before an idle spell is still there.
    """

    EVENTS = ("new_frame", "conus_times", "idle")

    def __init__(self, watched=lambda: True, held=lambda sector, band, when: False,
                 clock=time.monotonic, *, select_history=backfill, history_seconds=MESO_KEEP_S):
        self.new_frame = Event()
        self.conus_times = Event()
        self.idle = Event()
        self._watched = watched
        self._held = held
        self._clock = clock
        self._select_history = select_history
        self._history_seconds = history_seconds
        self._last_watched = float("-inf")
        # when each was last asked for; None while idle
        self._listed: float | None = None
        self._conus_asked: float | None = None
        self._last_key: dict[tuple[str, str], str] = {}
        self._pending: dict[str, tuple[Scan, int]] = {}     # key -> (scan, failures)
        self._stop = threading.Event()

    def start(self) -> None:
        for step in (self.meso_step, self.conus_step):
            threading.Thread(target=self._run, args=(step,), daemon=True).start()
        log.info("satellite feed started")

    def stop(self) -> None:
        self._stop.set()

    def _get(self, url: str) -> bytes:
        with urlopen(url, timeout=REQUEST_TIMEOUT) as resp:
            return resp.read()

    def wanted(self) -> bool:
        """Someone is watching, or was a moment ago."""
        now = self._clock()
        if self._watched():
            self._last_watched = now
        return now - self._last_watched < GRACE_S

    def list_new(self, sector: str, band: str, now: datetime) -> list[Scan]:
        """Scans posted since the last call; the first time, a loop's worth."""
        last = self._last_key.get((sector, band), "")
        # the hour the loop (or, later, a late file) reaches back into, and this one
        back = timedelta(minutes=10) if last else timedelta(seconds=self._history_seconds)
        hours = sorted({(now - back).strftime("%Y/%j/%H"), now.strftime("%Y/%j/%H")})
        # meso scans are always in scan mode 6
        name = f"OR_ABI-L2-CMIPM{sector[-1]}-M6{CHANNELS[band]}"
        bucket = endpoints.s3_bucket_url(endpoints.GOES19_BUCKET)
        scans = []
        for hour in hours:
            url = f"{bucket}/?list-type=2&prefix=ABI-L2-CMIPM/{hour}/{name}"
            if last:
                url += f"&start-after={quote(last)}"
            scans += parse_keys(self._get(url).decode("utf-8", "replace"), sector, band)
        if not scans:
            return []
        self._last_key[sector, band] = max(s.key for s in scans)
        if last:
            return scans
        # a fresh start: the newest, and whatever of the loop isn't held already
        loop = self._select_history(scans)
        return [s for s in loop[:-1] if not self._held(sector, band, s.timestamp)] + loop[-1:]

    def poll(self, now: datetime, pairs=None, *, raise_errors: bool = False) -> None:
        if pairs is None:
            pairs = ((sector, band) for sector in SECTORS for band in BANDS)
        for sector, band in pairs:
            try:
                for scan in self.list_new(sector, band, now):
                    self._pending[scan.key] = (scan, 0)
            except Exception as exc:
                if raise_errors:
                    raise
                log.warning("satellite: listing %s %s failed: %s", sector, band, exc)
        # never work on something already too old to be kept
        oldest = now - timedelta(seconds=self._history_seconds + 300)
        self._pending = {k: v for k, v in self._pending.items() if v[0].timestamp >= oldest}

    def work(self) -> bool:
        """Render the newest waiting scan; False if there is none."""
        if not self._pending:
            return False
        scan, failures = max(self._pending.values(),
                             key=lambda v: (v[0].timestamp, v[0].band == "vis"))
        try:
            webp, bbox = render(scan)
        except Exception as exc:
            log.warning("satellite: %s failed: %s", scan.key.rsplit("/", 1)[-1], exc)
            if failures + 1 >= _TRIES:
                del self._pending[scan.key]
            else:
                self._pending[scan.key] = (scan, failures + 1)
            self._stop.wait(2)
            return True
        del self._pending[scan.key]
        self.new_frame.emit(scan.sector, scan.band, scan.timestamp, webp, bbox)
        return True

    def fetch_conus_times(self) -> list[datetime]:
        url = f"{endpoints.NOWCOAST_SATELLITE_WMS}?SERVICE=WMS&VERSION=1.3.0&REQUEST=GetCapabilities"
        root = ET.fromstring(self._get(url).decode("utf-8", "replace"))
        return [parse_time(t) for t in parse_nowcoast_times(root)[-MAX_FRAMES:]]

    def meso_step(self) -> float:
        """One turn of the MESO loop; the seconds to wait before the next."""
        if not self.wanted():
            if self._listed is not None:
                # the next viewer gets the newest first, not the scans missed since
                self._listed = None
                self._last_key.clear()
                self._pending.clear()
                self.idle.emit("meso")
            return STEP_S
        if self._listed is None or self._clock() - self._listed >= POLL_S:
            self._listed = self._clock()
            self.poll(datetime.now(timezone.utc))
        # one scan at a time, newest first, so a backlog never delays what's new
        return 0 if self.work() else STEP_S

    def conus_step(self) -> float:
        if not self.wanted():
            if self._conus_asked is not None:
                self._conus_asked = None
                self.idle.emit("conus")
            return STEP_S
        if self._conus_asked is None or self._clock() - self._conus_asked >= CONUS_POLL_S:
            self._conus_asked = self._clock()
            try:
                times = self.fetch_conus_times()
                if times:
                    self.conus_times.emit(times)
            except Exception as exc:
                log.warning("satellite: nowCOAST times failed: %s", exc)
        return STEP_S

    def _run(self, step) -> None:
        while not self._stop.is_set():
            self._stop.wait(step())
