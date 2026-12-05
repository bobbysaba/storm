"""Timers without Qt, for the feeds: a repeating one on its own thread, and a
one-shot delay. Callbacks run on the timer's thread."""
import logging
import threading

log = logging.getLogger(__name__)


class RepeatingTimer:
    """Calls ``callback`` every ``interval_ms`` from start() until stop().
    start() on a running timer leaves it running; ``interval_ms`` may be
    changed at any time and takes effect after the pending wait."""

    def __init__(self, callback, interval_ms: int = 1000):
        self._callback = callback
        self.interval_ms = interval_ms
        self._lock = threading.Lock()
        self._stop: threading.Event | None = None

    @property
    def active(self) -> bool:
        return self._stop is not None

    def start(self) -> None:
        with self._lock:
            if self._stop is not None:
                return
            self._stop = stop = threading.Event()
        threading.Thread(target=self._run, args=(stop,), daemon=True, name="repeating-timer").start()

    def stop(self) -> None:
        with self._lock:
            stop, self._stop = self._stop, None
        if stop is not None:
            stop.set()

    def _run(self, stop: threading.Event) -> None:
        while not stop.wait(self.interval_ms / 1000):
            try:
                self._callback()
            except Exception:
                log.exception("Timer callback failed")


def call_later(delay_s: float, callback) -> threading.Timer:
    """Run ``callback`` once, on its own thread, after ``delay_s``."""
    timer = threading.Timer(delay_s, callback)
    timer.daemon = True
    timer.start()
    return timer
