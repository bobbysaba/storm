"""The ARCHIVE clock's rules: how far each step goes, where the timeline ends,
and which radar scan the scan buttons land on. Drawing the playback bar is
the front end's job; the clock itself (the ticking, the window, the current
time) is archive.time_controller.TimeControllerFeed."""
import logging
from datetime import datetime, timedelta

from archive.session import activity_end, session_bounds
from core.events import Event

log = logging.getLogger(__name__)

# seconds a step and a skip move
STEP_S = 10
SKIP_S = 60
PRECISION_STEP_S = 1        # with one-second observations a step is a second
PRECISION_SKIP_S = 10


class ArchiveClockSession:
    """
    Events (any thread: the one that asked):
      precision(on): one-second navigation was switched
      scan_index(times): the radar station's scan times changed (a list of
          UTC datetimes, chronological), for the scan buttons and ticks
      window_fitted(end, markers): the timeline now ends at ``end``, judged
          from this many activity markers
    """

    EVENTS = ("precision", "scan_index", "window_fitted")

    def __init__(self, clock, opened: datetime | None = None):
        """``clock`` is a TimeControllerFeed (or an adapter over one).
        ``opened`` is the time the session was opened at; the timeline
        never ends before half an hour after it."""
        for name in self.EVENTS:
            setattr(self, name, Event())
        self._clock = clock
        self.opened = opened if opened is not None else clock.current_time
        self.precise = False
        self.scan_times: list[datetime] = []

    # playback

    def toggle_play(self) -> None:
        self._clock.toggle_play()

    def set_speed_index(self, idx: int) -> None:
        self._clock.set_speed_by_index(idx)

    def set_precision(self, enabled: bool) -> None:
        """One-second steps and ticks while dense observations are available."""
        self.precise = enabled
        self._clock.set_precision_playback(enabled)
        self.precision.emit(enabled)

    def renudge(self) -> None:
        """Tell every subscriber the time again: some may have been wired up
        after the first time_changed."""
        self._clock.set_time(self._clock.current_time)

    # navigation

    def step_back(self) -> None:
        self._clock.step(-(PRECISION_STEP_S if self.precise else STEP_S))

    def step_forward(self) -> None:
        self._clock.step(PRECISION_STEP_S if self.precise else STEP_S)

    def skip_start(self) -> None:
        self._clock.step(-(PRECISION_SKIP_S if self.precise else SKIP_S))

    def skip_end(self) -> None:
        self._clock.step(PRECISION_SKIP_S if self.precise else SKIP_S)

    def scrub(self, seconds_since_start: int) -> None:
        """The slider was released: pause and go there."""
        self._clock.pause()
        self._clock.set_seconds_since_start(seconds_since_start)

    def time_at(self, seconds_since_start: int) -> datetime:
        """The time a slider position stands for (while it's being dragged)."""
        start, _ = self._clock.window
        return start + timedelta(seconds=seconds_since_start)

    def jump_to(self, when: datetime) -> None:
        self._clock.set_time(when)

    def set_scan_times(self, iso_times: list[str]) -> None:
        """The radar station's scan index (ISO UTC strings, chronological).
        Replaces the previous list when the station changes."""
        self.scan_times = [datetime.fromisoformat(t.replace("Z", "+00:00")) for t in iso_times]
        self.scan_index.emit(list(self.scan_times))

    def jump_to_scan(self, direction: int) -> None:
        """Pause on the nearest radar scan before (-1) or after (+1) the
        clock. Does nothing until the scan index has loaded."""
        current = self._clock.current_time
        if direction < 0:
            target = next((t for t in reversed(self.scan_times) if t < current), None)
        else:
            target = next((t for t in self.scan_times if t > current), None)
        if target is None:
            return
        self._clock.pause()
        self._clock.set_time(target)

    # the timeline's end

    def fit_window(self, history: list | None, vehicle_obs: list | None = None,
                   waiting_for_vehicle_obs: bool = False) -> datetime | None:
        """Size the timeline to the day's activity (archive/session.py) once
        the evidence is in: the recorded MQTT history's activity times
        (``history``, None until it has loaded), plus the one-second vehicle
        tracks' whenever those are being loaded -- waiting for both so the
        timeline doesn't shrink and then grow again. With no evidence at all
        the session keeps its full UTC day. Returns the new end, or None
        while still waiting."""
        if history is None or waiting_for_vehicle_obs:
            return None
        times = list(history) + list(vehicle_obs or ())
        end = activity_end(self.opened, times)
        if end is None:
            start, cap = session_bounds(self.opened)
            end = min(cap, start + timedelta(days=1))
        log.info("Archive session runs to %s (%d activity markers)", end.isoformat(), len(times))
        self._clock.set_window_end(end)
        self.window_fitted.emit(end, len(times))
        return end
