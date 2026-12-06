
import functools
import logging
import threading
from datetime import datetime, timezone, timedelta

from core.events import Event
from core.timers import RepeatingTimer

from archive.session import session_bounds

log = logging.getLogger(__name__)

# how often the internal timer fires (wall-clock milliseconds).
_TICK_MS = 500

# available playback speed multipliers.
SPEED_OPTIONS = [1, 5, 10, 30, 60, 120, 300]

# seconds step_forward() advances.
STEP_SECONDS = 30


def _locked(method):
    """Run under the controller's lock: the clock is ticked from a timer
    thread and driven from callers' threads."""
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)
    return wrapper


class TimeControllerFeed:
    """
    Central archive clock.

    Signals
    -------
    time_changed(datetime)
        Emitted every time the current archive time advances, either via
        play-mode ticking or a manual step/jump.  Always UTC-aware.
    playing_changed(bool)
        Emitted when play/pause state changes.
    window_changed(datetime, datetime)
        Emitted when the playable span (start, end) changes.
    """

    EVENTS = ("time_changed", "playing_changed", "window_changed",)

    def __init__(self, start_time: datetime, timer_factory=RepeatingTimer):
        """timer_factory(callback, interval_ms) -> an object with start(), stop()
        and a settable interval_ms; the desktop passes one on the GUI thread."""
        self._lock = threading.RLock()
        self.time_changed = Event()
        self.playing_changed = Event()
        self.window_changed = Event()

        # normalise to UTC.
        if start_time.tzinfo is None:
            start_time = start_time.replace(tzinfo=timezone.utc)
        else:
            start_time = start_time.astimezone(timezone.utc)

        # The session spans its UTC day and can run into the next morning
        # (archive/session.py); until the day's activity is known the end
        # sits at the latest possible point.
        self._window_start, self._window_end = session_bounds(start_time)
        self._current_time: datetime = self._clamp(start_time)
        self._speed_idx: int = 2          # default 10×
        self._playing: bool = False

        # accumulator: wall-clock ms that have elapsed toward the next archive
        self._accum_ms: float = 0.0

        self._timer = timer_factory(self._on_tick, _TICK_MS)


    @property
    def current_time(self) -> datetime:
        return self._current_time

    @property
    def speed(self) -> int:
        return SPEED_OPTIONS[self._speed_idx]

    @property
    def is_playing(self) -> bool:
        return self._playing


    @property
    def window(self) -> tuple[datetime, datetime]:
        return self._window_start, self._window_end

    @_locked
    def set_window_end(self, end: datetime) -> None:
        """Move the end of the playable span (e.g. once the day's activity is
        known); pulls the current time back inside if needed."""
        end = end.astimezone(timezone.utc)
        end = max(end, self._window_start + timedelta(seconds=1))
        if end == self._window_end:
            return
        self._window_end = end
        self.window_changed.emit(self._window_start, self._window_end)
        clamped = self._clamp(self._current_time)
        if clamped != self._current_time:
            self.pause()
            self.set_time(clamped)

    def _clamp(self, dt: datetime) -> datetime:
        return max(self._window_start, min(self._window_end - timedelta(seconds=1), dt))

    @_locked
    def set_time(self, dt: datetime) -> None:
        """Jump to an arbitrary archive time."""
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        else:
            dt = dt.astimezone(timezone.utc)
        self._current_time = self._clamp(dt)
        self._accum_ms = 0.0
        self.time_changed.emit(self._current_time)

    @_locked
    def renudge(self) -> None:
        """Reapply the current time without racing a concurrent seek."""
        self.set_time(self._current_time)

    def step_forward(self) -> None:
        """Advance by STEP_SECONDS and pause."""
        self.step(STEP_SECONDS)

    def step(self, seconds: int) -> None:
        """Pause and move by an arbitrary number of archive seconds."""
        self.pause()
        self._advance(seconds)

    @_locked
    def play(self) -> None:
        if self._playing:
            return
        self._playing = True
        self._accum_ms = 0.0
        self._timer.start()
        self.playing_changed.emit(True)
        log.debug("Archive play started at speed=%dx", self.speed)

    @_locked
    def pause(self) -> None:
        if not self._playing:
            return
        self._playing = False
        self._timer.stop()
        self.playing_changed.emit(False)

    def toggle_play(self) -> None:
        if self._playing:
            self.pause()
        else:
            self.play()

    def set_speed(self, multiplier: int) -> None:
        """Set playback speed.  multiplier must be in SPEED_OPTIONS."""
        if multiplier in SPEED_OPTIONS:
            self._speed_idx = SPEED_OPTIONS.index(multiplier)
        else:
            # clamp to nearest.
            self._speed_idx = min(
                range(len(SPEED_OPTIONS)),
                key=lambda i: abs(SPEED_OPTIONS[i] - multiplier),
            )
        log.debug("Archive speed set to %dx", self.speed)

    def set_speed_by_index(self, idx: int) -> None:
        self._speed_idx = max(0, min(len(SPEED_OPTIONS) - 1, idx))

    @_locked
    def set_precision_playback(self, enabled: bool) -> None:
        """Configure exact one-second ticks for dense observation playback."""
        self.pause()
        self._timer.interval_ms = 1000 if enabled else _TICK_MS
        if enabled:
            self.set_speed(1)
            self._current_time = self._current_time.replace(microsecond=0)
            self.time_changed.emit(self._current_time)

    def window_seconds(self) -> int:
        """Length of the playable span, in seconds."""
        return int((self._window_end - self._window_start).total_seconds())

    def seconds_since_start(self) -> int:
        """Current archive time as seconds since the session's 00:00:00 UTC."""
        return int((self._current_time - self._window_start).total_seconds())

    def set_seconds_since_start(self, secs: int) -> None:
        """Jump to a position given as seconds since the session's 00:00:00 UTC."""
        self.set_time(self._window_start + timedelta(seconds=secs))


    @_locked
    def _on_tick(self) -> None:
        """Called every _TICK_MS wall-clock ms while playing."""
        # each wall-clock tick represents `speed` archive-seconds worth of time.
        archive_seconds = self._timer.interval_ms / 1000.0 * self.speed
        self._advance(archive_seconds)

    @_locked
    def _advance(self, archive_seconds: float) -> None:
        new_time = self._clamp(self._current_time + timedelta(seconds=archive_seconds))
        if new_time != self._current_time:
            self._current_time = new_time
            self.time_changed.emit(self._current_time)
        if self._playing and new_time >= self._window_end - timedelta(seconds=1):
            self.pause()  # reached the end of the session
