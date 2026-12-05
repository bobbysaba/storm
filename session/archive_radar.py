"""ARCHIVE's radar frames: which scan to draw, the render that makes it, and the
sharper render that follows once the clock has been still.

``ArchiveRadarSession`` keeps the render bookkeeping: a generation that drops
work for an earlier station, the newest scan waiting for the render pool, and
the scan whose sharp render is on screen. It renders in its own pools and says
what to draw as events. Drawing, the layer's health and the status text are the
front end's.

What it needs of the front end:
  renderer: has ``gl_supported(scan)``, ``build_payload(scan)``,
      ``render_png(scan, grid)`` -> (png, bounds), ``prepare_sharp(scan, grid,
      crop_m)``, ``render_sharp(scan, grid, crop_m)`` -> (png, bounds),
      ``crop_radius_m(scan)``, ``memory_ok()`` and ``next_size(grid, cpu_s)``
  cache: a ``RadarSuperresCache`` (make_key, get, put)
  playback: () -> Playback, the clock now
  station: () -> the archive radar's site, None before one is picked
  next_scan_after: (time) -> the next scan's time or None
"""
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Callable, NamedTuple

from core.events import Event

log = logging.getLogger(__name__)

MIN_GRID = 768              # the normal render's grid, whatever the live one uses
SHARP_WAIT_MS = 500         # how long the clock stays still before the sharp render


class Playback(NamedTuple):
    now: datetime
    playing: bool
    speed: float


class ArchiveRadarSession:
    """
    Events (any thread: the commands', or the render pools'):
      frame(scan, gl, png, bounds): draw this scan; ``gl`` is the WebGL payload,
          else ``png`` and ``bounds`` are the image
      render_error(text): the render failed
      sharp(png, bounds): draw the sharper render of the frame on screen
      settled(scan): this frame is final (its sharp render is up, or will not come)
      wait_sharp(): start the wait for the sharp render
      cancel_sharp(): stop that wait
    """

    EVENTS = ("frame", "render_error", "sharp", "settled", "wait_sharp", "cancel_sharp")

    def __init__(self, renderer, cache, playback: Callable[[], Playback],
                 station: Callable[[], str | None],
                 next_scan_after: Callable[[datetime], datetime | None],
                 render_grid: int = MIN_GRID, sharp_size: int = 4096,
                 executor=None, sharp_executor=None):
        for name in self.EVENTS:
            setattr(self, name, Event())
        self._renderer = renderer
        self._cache = cache
        self._playback = playback
        self._station = station
        self._next_scan_after = next_scan_after
        self._grid = max(render_grid, MIN_GRID)
        self._executor = executor or ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="archive-radar-render")
        self._sharp_executor = sharp_executor or ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="archive-radar-superres")
        self._lock = threading.RLock()
        self.generation = 0
        self.pending_scan = None        # the newest scan waiting for the render pool
        self.in_flight = False
        self.sharp_pending = None       # (generation, station, scan) on screen
        self.sharp_size = sharp_size    # steps down on a slow computer
        self.sharp_busy = False
        self.sharp_wall_s: float | None = None     # how long the last sharp render took
        self.settled_scan = None        # the scan whose sharp render is up, or was skipped for good
        self._shutdown = False

    # ── commands ─────────────────────────────────────────────────────────

    @property
    def busy(self) -> bool:
        """A frame is being rendered, or one is waiting to be."""
        return self.in_flight or self.pending_scan is not None

    def new_station(self) -> None:
        """The station changed: renders under way are for the wrong one."""
        self._drop_work()

    def data_toggled(self, on: bool) -> None:
        """RADAR's "show on map": renders under way would draw after it."""
        self._drop_work(keep_in_flight=True)
        if not on:
            self.settled_scan = None

    def scan_received(self, scan) -> None:
        self.pending_scan = scan
        self._submit_pending()

    def redraw(self, scan) -> None:
        """Render this scan again (WebGL could not draw it)."""
        self.scan_received(scan)

    def playing_changed(self, playing: bool) -> None:
        """Paused: give the frame on screen its sharp render if playback skipped it."""
        if not playing and self.sharp_pending is not None:
            self.wait_sharp.emit()

    def sharp_due(self) -> None:
        """The clock has been still for a moment: show the frame on screen sharp,
        from the cache or from a background render."""
        pending = self.sharp_pending
        station = self._station()
        if pending is None or station is None:
            return
        generation, pending_station, scan = pending
        if generation != self.generation or pending_station != station:
            return
        key = self._cache.make_key(
            station, scan.pyart_field, scan.tilt_deg, scan.scan_time,
            getattr(scan, "velocity_processing", "") or "")
        cached = self._cache.get(key)
        if cached is not None:
            self.sharp.emit(*cached)
            self._settle(scan)
            return
        if self.sharp_would_be_stale(scan):
            return                      # rendered on pause (playing_changed)
        if self._shutdown or not self._renderer.memory_ok():
            if not self._shutdown:
                log.info("Skipping the sharp radar render: system memory is low")
                self._settle(scan)
            return
        self.sharp_busy = True
        try:
            self._sharp_executor.submit(
                self._render_sharp, generation, station, scan, key,
                self.sharp_size, self._renderer.crop_radius_m(scan))
        except RuntimeError:
            self.sharp_busy = False

    def sharp_would_be_stale(self, scan) -> bool:
        """While playing: would the next radar scan reach the clock before a
        sharp render of this one finishes (judged by the last one's time)? Its
        result would be thrown away, and the work only slows the decoding
        playback needs."""
        clock = self._playback()
        if not clock.playing:
            return False
        if self.sharp_busy:
            return True                 # don't queue behind one still rendering
        if self.sharp_wall_s is None:
            return False
        upcoming = self._next_scan_after(scan.scan_time)
        if upcoming is None:
            return False
        wall_left = (upcoming - clock.now).total_seconds() / max(clock.speed, 1)
        return wall_left < self.sharp_wall_s

    def shutdown(self) -> None:
        with self._lock:
            self._shutdown = True
            self.pending_scan = None
        self.cancel_sharp.emit()
        for executor in (self._executor, self._sharp_executor):
            executor.shutdown(wait=False, cancel_futures=True)

    # ── the normal render ────────────────────────────────────────────────

    def _drop_work(self, keep_in_flight: bool = False) -> None:
        with self._lock:
            self.generation += 1
            self.pending_scan = None
            if not keep_in_flight:
                self.in_flight = False
        self.cancel_sharp.emit()
        self.sharp_pending = None

    def _submit_pending(self) -> None:
        """Render the newest pending scan. No-op while a render is under way:
        its result submits the newest one then."""
        with self._lock:
            scan = self.pending_scan
            if self._shutdown or scan is None or self.in_flight:
                return
            self.pending_scan = None
            self.in_flight = True
            generation = self.generation
        try:
            self._executor.submit(self._render, generation, scan, self._grid)
        except RuntimeError:
            with self._lock:
                self.in_flight = False

    def _render(self, generation: int, scan, grid: int) -> None:
        """Runs in the render pool. Builds the scan's WebGL textures (sharp at
        any zoom), or where WebGL can't draw it renders a PNG."""
        if generation != self.generation:
            return
        try:
            if self._renderer.gl_supported(scan):
                payload = self._renderer.build_payload(scan)
                if generation == self.generation:
                    self.render_ready({"gen": generation, "scan": scan, "gl": payload})
                return
            png, bounds = self._renderer.render_png(scan, grid)
        except Exception as exc:
            log.error("Archive radar render failed: %s", exc)
            self.render_ready({"gen": generation, "scan": scan, "error": str(exc)})
            return
        if generation != self.generation:
            return
        self.render_ready({"gen": generation, "scan": scan, "png": png, "bounds": bounds})

    def render_ready(self, result: dict) -> None:
        """A render finished (on the render pool's thread)."""
        with self._lock:
            self.in_flight = False
        if result["gen"] == self.generation:
            scan = result["scan"]
            if "error" in result:
                self.render_error.emit(result["error"])
            else:
                self.frame.emit(scan, result.get("gl"), result.get("png"), result.get("bounds"))
                if "gl" in result:
                    # already sharp at any zoom: no sharp render to wait for
                    self.cancel_sharp.emit()
                    self.sharp_pending = None
                    self._settle(scan)
                else:
                    # (re)start the wait before this frame's sharp render
                    self.sharp_pending = (self.generation, self._station(), scan)
                    self.wait_sharp.emit()
        if self.pending_scan is not None:
            self._submit_pending()

    # ── the sharp render ─────────────────────────────────────────────────

    def _render_sharp(self, generation: int, station: str, scan, key: tuple,
                      grid: int, crop_radius_m: float) -> None:
        """Runs in the sharp-render pool."""
        try:
            # once per station and size (~5 s at 4096 px on an M2), so it's
            # left out of the timing that steps the size down
            self._renderer.prepare_sharp(scan, grid, crop_radius_m)
            # this thread's CPU time, not wall time: while scans still
            # download and decode, a render also waits on them
            started, started_wall = time.thread_time(), time.perf_counter()
            png, bounds = self._renderer.render_sharp(scan, grid, crop_radius_m)
        except Exception as exc:
            log.error("Archive radar sharp render failed: %s", exc)
            self.sharp_busy = False
            self.sharp_ready({"gen": generation, "station": station, "scan": scan,
                              "error": str(exc)})
            return
        self.sharp_busy = False
        took = time.thread_time() - started
        self.sharp_wall_s = time.perf_counter() - started_wall
        smaller = self._renderer.next_size(grid, took)
        if smaller < self.sharp_size:
            self.sharp_size = smaller
            log.info("Archive radar sharp render took %.1f s of CPU at %d px; using %d px from now on",
                     took, grid, smaller)
        self.sharp_ready({"gen": generation, "station": station, "scan": scan, "key": key,
                          "png": png, "bounds": bounds})

    def sharp_ready(self, result: dict) -> None:
        """A sharp render finished: cache it and show it, unless the clock or
        station has moved on since it was submitted."""
        if result["gen"] != self.generation:
            return
        station = self._station()
        if station is None or result["station"] != station:
            return
        if "error" in result:
            self._settle(result["scan"])     # the normal render stays on screen
            return
        self._cache.put(result["key"], result["png"], result["bounds"])
        pending = self.sharp_pending
        if pending is None or pending[2] is not result["scan"]:
            return
        self.sharp.emit(result["png"], result["bounds"])
        self._settle(result["scan"])

    def _settle(self, scan) -> None:
        self.settled_scan = scan
        self.settled.emit(scan)
