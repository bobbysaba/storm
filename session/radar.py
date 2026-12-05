"""Live radar: which site and product are on, the decoded scans kept per
site/product, which frame is up, and the loop. Drawing a scan is the front
end's job: the session says which one."""
import copy
import logging
import threading
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Callable

import numpy as np

from core.events import Event
from data.radar.feed import BACKFILL_COUNT, RadarFeed
from data.radar.radar_decoder import decode_nexrad_l3
from ui.map import radar_gl
from ui.map import radar_overlay as ro

log = logging.getLogger(__name__)

PRODUCTS = ("N0B", "N0U", "N0C", "N0K")     # always all four, whatever the catalog probe says
# a decoded scan older than this when it arrives is dropped
LIVE_MAX_AGE = timedelta(minutes=45)
# per product: the last 35 minutes, and never more than this many scans
CACHE_WINDOW = timedelta(minutes=35)
CACHE_MAX = 6
# the products drawn through a reflectivity mask
MASKED_COLORMAPS = ("nws_vel", "nws_cc", "nws_kdp")


class RadarSession:
    """
    Events (any thread: the one that gave the command, or the decoding one):
      layer_active(enabled): the radar layer's health key was switched
      layer_restart(): the site changed, so its health starts over
      layer_success(scan_time), layer_error(text): the layer's health
      status(text): say this in the status line ("" clears it)
      fetched(): every product has a scan; "Fetching" can go
      reset(site_changed): the site or product changed; reset the frame controls
      disabled(): radar was switched off and everything held was dropped
      hide_scan(): nothing to show now (clear the current scan)
      unavailable(): the product on screen is marked unavailable here
      cache_size(n): the frame count for the product on screen
      frame_moved(index): the frame controls move to this one
      render(scan): a newer live scan arrived; draw it
      show_scan(scan): draw this cached scan
      loop(running): start or stop the loop timer
      decode_failed(site, product)
    Additional signal (internal/board hook, not in EVENTS):
      scan_kept(scan): a decoded scan was kept in the cache (any product)
    """

    EVENTS = ("layer_active", "layer_restart", "layer_success", "layer_error", "status", "fetched",
              "reset", "disabled", "hide_scan", "unavailable", "cache_size", "frame_moved", "render",
              "show_scan", "loop", "decode_failed")

    def __init__(self, feed: RadarFeed | None = None, executor=None,
                 decode: Callable = decode_nexrad_l3, now: Callable[[], datetime] | None = None,
                 enabled: Callable[[], bool] | None = None):
        """``enabled`` lets a front end that already holds the on/off switch
        say what it is; without it the session keeps its own."""
        for name in self.EVENTS:
            setattr(self, name, Event())
        self.scan_kept = Event()
        self.feed = feed if feed is not None else RadarFeed()
        self.feed.new_data.connect(self.on_data)
        self.feed.fetch_error.connect(self._on_fetch_error)
        self._owns_executor = executor is None
        self._executor = executor if executor is not None else ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="radar-decode")
        self._decode = decode
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._enabled = enabled
        self._on = False
        self._lock = threading.RLock()
        self.cache: dict[str, list] = {}            # "site/product" -> scans, oldest first
        self.site = ""
        self.product = PRODUCTS[0]
        self.availability = {p: True for p in PRODUCTS}
        self.generation = 0                         # work from an earlier one is dropped
        self.looping = False
        self.frame = 0                              # what the frame controls' slider says,
        self._frames = 1                            # and the count it was last given
        self._backfilled = False
        self._backfill_seen: set[str] = set()
        self.feed.set_products(list(PRODUCTS))

    # ── state ───────────────────────────────────────────────────────────

    @property
    def enabled(self) -> bool:
        return self._enabled() if self._enabled is not None else self._on

    @property
    def at_latest(self) -> bool:
        return self.frame >= self._frames - 1

    def scans(self, product: str | None = None) -> list:
        return self.cache.get(f"{self.site}/{product or self.product}", [])

    def mask_scan(self, scan):
        """The reflectivity scan nearest in time that hides ``scan``'s weak
        gates, or None for a product drawn unmasked."""
        if getattr(scan, "colormap", "") not in MASKED_COLORMAPS:
            return None
        refs = self.cache.get(f"{getattr(scan, 'site', '')}/{PRODUCTS[0]}", [])
        if not refs:
            return None
        return min(refs, key=lambda ref: abs((ref.scan_time - scan.scan_time).total_seconds()))

    # ── commands ────────────────────────────────────────────────────────

    def configure(self, site: str, product: str | None = None) -> None:
        """The site and product the controls start on; nothing is announced."""
        self.site = site
        if product:
            self.product = product
        self.feed.set_site(site)

    def start(self) -> None:
        self.feed.start()
        self.feed.fetch_now()
        self.status.emit(f"Fetching {self.site} radar data…")

    def stop(self) -> None:
        self.feed.stop()
        if self._owns_executor:
            self._executor.shutdown(wait=False, cancel_futures=True)

    def fetch(self) -> None:
        if self.enabled:
            self.feed.fetch_now()

    def set_enabled(self, enabled: bool) -> None:
        with self._lock:
            self._on = enabled
            self.layer_active.emit(enabled)
            if enabled:
                self.generation += 1            # renders queued before this are stale
                self.start()
                return
            self._stop_loop()
            self.cache.clear()
            self.generation += 1
            self._restart_frames()
            self.feed.reset_history()
            self.feed.stop()
            self.disabled.emit()
            self.status.emit("")

    def set_site(self, site: str) -> None:
        with self._lock:
            self.generation += 1
            self.site = site
            self.feed.set_site(site)
            self._stop_loop()
            self.cache.clear()
            self._restart_frames()
            self.reset.emit(True)
            if not self.enabled:
                self.status.emit("")
                return
            self._backfilled = False
            self._backfill_seen = set()
            self.layer_restart.emit()
            self.status.emit(f"Fetching {site} radar data…")

    def set_product(self, product: str) -> None:
        with self._lock:
            self.product = product
            self._stop_loop()
            if not self.enabled:
                self.hide_scan.emit()
                self.status.emit("")
                return
            scans = self.scans()
            self._restart_frames()
            self.reset.emit(False)
            if scans:
                self._set_size(len(scans))
                self.show_scan.emit(scans[-1])
            else:
                self.hide_scan.emit()
                if not self.availability.get(product, True):
                    self.unavailable.emit()
                else:
                    self.status.emit(f"Fetching radar product {product}…")
                    self.feed.fetch_now()

    def set_availability(self, availability: dict) -> None:
        self.availability = dict(availability)

    def show_frame(self, index: int) -> None:
        """The controls asked for this frame."""
        with self._lock:
            if not self.enabled:
                return
            scans = self.scans()
            self.frame = index
            if 0 <= index < len(scans):
                self.show_scan.emit(scans[index])

    def set_looping(self, looping: bool) -> None:
        with self._lock:
            if looping and not self.enabled:
                self._stop_loop()
                return
            was, self.looping = self.looping, looping
            self.loop.emit(looping)
            scans = self.scans()
            if not looping and was and scans:
                # a stopped loop snaps back to the live frame
                self._move_to(len(scans) - 1)
                self.show_scan.emit(scans[-1])

    def advance(self) -> None:
        """One tick of the loop timer."""
        with self._lock:
            if not self.enabled:
                self._stop_loop()
                return
            scans = self.scans()
            if scans:
                self._move_to((self.frame + 1) % len(scans))     # wraps, so the loop plays on
                self.show_scan.emit(scans[self.frame])

    # ── data ────────────────────────────────────────────────────────────

    def on_data(self, site: str, product: str, raw: bytes) -> None:
        """A scan file arrived; decode it off the caller's thread."""
        if not self.enabled:
            return
        log.debug("radar data received: %s/%s (%d bytes)", site, product, len(raw))
        try:
            self._executor.submit(self._decode_scan, self.generation, site, product, raw)
        except RuntimeError:
            pass  # executor already shut down during concurrent stop

    def _decode_scan(self, generation: int, site: str, product: str, raw: bytes) -> None:
        if generation != self.generation:       # the site changed while this waited
            return
        scan = self._decode(site, product, raw)
        if scan is None:
            self.decode_failed.emit(site, product)
            return
        self._keep(generation, site, product, scan)

    def _keep(self, generation: int, site: str, product: str, scan) -> None:
        with self._lock:
            if generation != self.generation or not self.enabled:
                return
            when = scan.scan_time
            when = when.replace(tzinfo=timezone.utc) if when.tzinfo is None else when.astimezone(timezone.utc)
            now = self._now()
            if now - when > LIVE_MAX_AGE:
                log.warning("discarding stale live radar scan: %s/%s %s", site, product, when)
                return
            scan.scan_time = when
            self.layer_success.emit(when)

            scans = self.cache.setdefault(f"{site}/{product}", [])
            if scans and scans[-1].scan_time == when:       # THREDDS sometimes serves a file twice
                return
            scans.append(scan)
            while scans and scans[0].scan_time < now - CACHE_WINDOW:
                scans.pop(0)
            while len(scans) > CACHE_MAX:
                scans.pop(0)
            if scan not in scans:
                return
            self.scan_kept.emit(scan)

            if not self._backfilled:
                self._backfill_seen.add(product)
                if set(PRODUCTS) <= self._backfill_seen:
                    self._backfilled = True
                    self.fetched.emit()

            if product != self.product:             # only the product on screen is drawn
                return
            was_live = self.at_latest
            self._set_size(len(scans))
            if not self.looping and was_live:
                self.render.emit(scan)

    def _on_fetch_error(self, text: str) -> None:
        if self.enabled:
            self.layer_error.emit(text)

    # ── frames ──────────────────────────────────────────────────────────

    def _stop_loop(self) -> None:
        self.looping = False
        self.loop.emit(False)

    def _restart_frames(self) -> None:
        self.frame, self._frames = 0, 1

    def _set_size(self, n: int) -> None:
        """The frame controls get ``n`` frames; they stay live if they were."""
        was_live = self.at_latest
        self._frames = n
        self.frame = n - 1 if was_live else min(self.frame, n - 1)
        self.cache_size.emit(n)

    def _move_to(self, index: int) -> None:
        self.frame = index
        self.frame_moved.emit(index)


# ── Browser texture board (moved from web/radar.py) ─────────────────────────

REFLECTIVITY = "N0B"
FRAMES = BACKFILL_COUNT
WINDOW = timedelta(minutes=35)
KEEP = FRAMES + 2
COMPRESS_LEVEL = 6


def _spacing(azimuths) -> float:
    return float(np.median(np.diff(np.sort(np.asarray(azimuths, dtype=float)))))


def masked(scan, ref):
    """``scan`` without the gates where reflectivity is weak or missing, which
    the desktop hides as it draws.  Done to the gate codes here, so the browser
    needs only the one scan."""
    az = np.asarray(scan.azimuths_deg, dtype=float)
    raw = scan.raw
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
    token = f"{scan.site}-{scan.product}-{int(scan.scan_time.timestamp())}"
    return token, payload["meta"], {name: payload[f"{name}_png"] for name in ("data", "az", "lut")}


class RadarBoard:
    """Recent scans of each product turned into WebGL textures (and on-demand
    PNGs for fallback), pushed to browsers via ``hub``."""

    def __init__(self, hub, positions_at=lambda when: {}, *,
                 decode: Callable = decode_nexrad_l3,
                 compress_level: int = COMPRESS_LEVEL):
        self._hub = hub
        self._positions_at = positions_at
        self._decode = decode
        self._compress_level = compress_level
        self._lock = threading.Lock()
        self._textures: dict[str, OrderedDict] = {}     # product -> token -> textures
        self._scans: dict[str, OrderedDict] = {}        # product -> token -> (scan, mask_scan)
        self._frames: dict[str, list] = {}              # product -> (scan time, frame dict)
        self._refs: list = []                           # recent reflectivity scans

    def attach(self, session: RadarSession) -> None:
        """Follow a ``RadarSession``: prepare textures for every kept scan and
        clear when the site changes or radar is disabled."""
        session.scan_kept.connect(self.add_scan)
        session.reset.connect(lambda site_changed: self.clear() if site_changed else None)
        session.disabled.connect(self.clear)

    def clear(self) -> None:
        with self._lock:
            self._textures.clear()
            self._scans.clear()
            self._frames.clear()
            self._refs.clear()

    def on_data(self, site: str, product: str, raw: bytes) -> None:
        scan = self._decode(site, product, raw)
        if scan is None:
            return
        self.add_scan(scan)

    def add_scan(self, scan) -> None:
        product = scan.product
        with self._lock:
            held = self._frames.get(product)
            if held and scan.scan_time <= held[-1][0]:
                return
            is_gl = drawable(scan)
            if product == REFLECTIVITY:
                self._refs = [r for r in self._refs if r.scan_time >= scan.scan_time - WINDOW] + [scan]
            refs = list(self._refs)
        if not is_gl:
            log.warning("%s: the browser can't draw this scan with WebGL", scan.label)
            return
        mask_ref = None
        if product != REFLECTIVITY and refs:
            mask_ref = min(refs, key=lambda r: abs(r.scan_time - scan.scan_time))
        token, meta, textures = prepare(scan, refs, compress_level=self._compress_level)
        self.add(product, token, scan.scan_time, scan.label, meta, textures,
                 scan=scan, mask_scan=mask_ref)

    def add(self, product: str, token: str, when, label: str, meta: dict,
            textures: dict[str, bytes], scan=None, mask_scan=None) -> None:
        """A drawn scan, newer than any held of its product: keep it and tell
        the browsers."""
        with self._lock:
            kept = self._textures.setdefault(product, OrderedDict())
            kept[token] = textures
            while len(kept) > KEEP:
                kept.popitem(last=False)
            if scan is not None:
                scans = self._scans.setdefault(product, OrderedDict())
                scans[token] = (scan, mask_scan)
                while len(scans) > KEEP:
                    scans.popitem(last=False)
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

    def png(self, token: str, grid_size: int | None = None) -> tuple[bytes, list] | None:
        """Render a PNG fallback for ``token`` on demand."""
        with self._lock:
            entry = None
            for kept in self._scans.values():
                if token in kept:
                    entry = kept[token]
                    break
        if entry is None:
            return None
        scan, mask_ref = entry
        size = grid_size or ro.RENDER_GRID_SIZE
        png_bytes, bounds, _ = ro.render_scan_to_png(scan, size, mask_scan=mask_ref)
        return png_bytes, bounds
