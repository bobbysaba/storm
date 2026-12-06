"""Live loop sync: the radar loop drives, satellite and vehicles follow.

Each frame the radar loop shows publishes that frame's time here; satellite
and vehicles follow. With radar off, the satellite loop drives and only
vehicles follow. ``None`` means live. ARCHIVE has its own clock and does not
use this. Drawing and the frame controls are the front end's job.
"""
from __future__ import annotations

import bisect
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from core.events import Event
from data.satellite.frames import MESO_RADAR_TOLERANCE_S

RADAR = "radar"
SATELLITE = "satellite"

# how far back a satellite frame may be from the loop time and still be shown
SATELLITE_TOLERANCE_S = {"conus": 600, "meso1": MESO_RADAR_TOLERANCE_S, "meso2": MESO_RADAR_TOLERANCE_S}
# longest the radar loop waits for CONUS satellite tiles before stepping anyway
TILE_WAIT_S = 1.5


def frame_at(times: list[datetime], t: datetime, tolerance_s: float) -> int | None:
    """Index of the latest time at or before ``t``, if within ``tolerance_s``.

    ``times`` must be sorted ascending.
    """
    i = bisect.bisect_right(times, t) - 1
    if i < 0 or (t - times[i]).total_seconds() > tolerance_s:
        return None
    return i


def nearest(times: list[datetime], t: datetime) -> int | None:
    """Index of the time closest to ``t`` (either side), None with no times."""
    if not times:
        return None
    return min(range(len(times)), key=lambda i: abs((times[i] - t).total_seconds()))


@dataclass
class Playback:
    """What a drawer's frame controls say: the frame times and where they stand."""
    times: list = field(default_factory=list)
    frame: int = 0
    looping: bool = False
    at_latest: bool | None = None       # None: the last frame is the latest

    def __post_init__(self):
        if self.at_latest is None:
            self.at_latest = self.frame >= len(self.times) - 1

    @property
    def shown_time(self) -> datetime | None:
        return self.times[min(self.frame, len(self.times) - 1)] if self.times else None

    @property
    def loop_time(self) -> datetime | None:
        """The frame's time while it's a loop time (playing, or off the latest)."""
        return self.shown_time if self.looping or not self.at_latest else None


class LoopInputs(Protocol):
    """What the loop reads from the front end when it decides."""

    def radar_enabled(self) -> bool: ...
    def radar_playback(self) -> Playback: ...
    def satellite_mode(self) -> str: ...
    def satellite_frames(self, mode: str) -> list: ...      # SatFrame-like: timestamp, png
    def satellite_playback(self) -> Playback: ...
    def vehicles(self) -> list: ...                         # the ones to show, with .id and .track


class LoopSession:
    """Holds the loop time, who drives it, and whether layers follow it.

    Events (on the thread of the command):
      time_changed(t, source): effective loop time (datetime or None), driver
      vehicles_changed(on): "include vehicles" turned on or off
      chip(text): the LOOP chip's text, None to hide it
      satellite_synced(on): the satellite drawer follows the radar loop
      satellite_frame(index, frame, render): show this satellite frame; ``render``
          when it isn't already drawn
      satellite_live(index, frame): back to the newest frame
      satellite_dim(on): dim the overlay, no frame is near the loop time
      satellite_no_frame(): the frame label reads "no frame"
      vehicles_past(): vehicle markers start showing loop positions
      vehicle_past(vehicle_id, lat, lon, label): this vehicle was here at the loop time
      vehicle_gone(vehicle_id): no fix yet at the loop time
      vehicles_live(): markers go back to live positions
      go_live(source): the driver's drawer jumps to its latest frame
    """

    EVENTS = ("time_changed", "vehicles_changed", "chip", "satellite_synced",
              "satellite_frame", "satellite_live", "satellite_dim", "satellite_no_frame",
              "vehicles_past", "vehicle_past", "vehicle_gone", "vehicles_live", "go_live")

    def __init__(self, inputs: LoopInputs | None = None, clock=time.monotonic):
        for name in self.EVENTS:
            setattr(self, name, Event())
        self.inputs = inputs
        self._clock = clock
        self._enabled = True
        self._vehicles = False
        self._time: datetime | None = None
        self._source = RADAR
        self._tiles_pending_since: float | None = None
        self._satellite_synced = False
        self._following = False
        self._frame = None
        self._dimmed = False
        self._vehicles_shown = False
        self._hidden: set[str] = set()

    # ── state ───────────────────────────────────────────────────────────

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def vehicles(self) -> bool:
        """True when vehicles follow the loop (needs sync on)."""
        return self._enabled and self._vehicles

    @property
    def source(self) -> str:
        return self._source

    @property
    def loop_time(self) -> datetime | None:
        """Effective loop time: None while live or with sync off."""
        return self._time if self._enabled else None

    @property
    def vehicles_shown(self) -> bool:
        """True while vehicle markers show loop positions instead of live ones."""
        return self._vehicles_shown

    def driver(self) -> str | None:
        """Which drawer the timeline drives: radar while its data is on, else
        the satellite sector, else none."""
        if self.inputs.radar_enabled():
            return RADAR
        return SATELLITE if self.inputs.satellite_mode() else None

    def playback(self, kind: str) -> Playback:
        return self.inputs.radar_playback() if kind == RADAR else self.inputs.satellite_playback()

    def timeline_times(self, kind: str) -> list:
        """Frame times of a driver kind; the satellite's are its sector's."""
        if kind == RADAR:
            return self.inputs.radar_playback().times
        mode = self.inputs.satellite_mode()
        return [f.timestamp for f in self.inputs.satellite_frames(mode)] if mode else []

    def scrub_target(self, t: datetime) -> tuple[str, int] | None:
        """(driver, frame index) nearest ``t``, None with nothing to show."""
        kind = self.driver()
        if kind is None:
            return None
        i = nearest(self.timeline_times(kind), t)
        return None if i is None else (kind, i)

    # ── loop time ───────────────────────────────────────────────────────

    def set_time(self, t: datetime | None, source: str = RADAR) -> None:
        if t == self._time and source == self._source:
            return
        before = self.loop_time
        self._time = t
        self._source = source
        if self.loop_time != before or (self._enabled and t is not None):
            self._emit_time()

    def set_enabled(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if enabled == self._enabled:
            return
        before_vehicles = self.vehicles
        self._enabled = enabled
        self._tiles_pending_since = None
        self._emit_time()
        if self.vehicles != before_vehicles:
            self.vehicles_changed.emit(self.vehicles)

    def set_vehicles(self, enabled: bool) -> None:
        before = self.vehicles
        self._vehicles = bool(enabled)
        if self.vehicles != before:
            self.vehicles_changed.emit(self.vehicles)

    def _emit_time(self) -> None:
        t = self.loop_time
        self.time_changed.emit(t, self._source)
        self.chip.emit(None if t is None else f"◷ LOOP {t.strftime('%H:%MZ')}")

    # CONUS satellite frames are WMS tiles that load after the time changes;
    # the radar loop holds its next step until they land or TILE_WAIT_S passes.
    def mark_tiles_pending(self) -> None:
        self._tiles_pending_since = self._clock()

    def mark_tiles_idle(self) -> None:
        self._tiles_pending_since = None

    def ready_to_step(self) -> bool:
        if self._tiles_pending_since is None:
            return True
        if self._clock() - self._tiles_pending_since >= TILE_WAIT_S:
            self._tiles_pending_since = None
            return True
        return False

    # ── drivers ─────────────────────────────────────────────────────────

    def publish_radar(self) -> None:
        """Publish the radar frame on screen, or live; radar drives while its data is on."""
        if not self.inputs.radar_enabled():
            if self._source == RADAR:
                self.set_time(None, RADAR)
            return
        self.set_time(self.inputs.radar_playback().loop_time, RADAR)

    def publish_satellite(self) -> None:
        """With radar off the satellite loop drives (vehicles follow it)."""
        if self.inputs.radar_enabled():
            return
        self.set_time(self.inputs.satellite_playback().loop_time, SATELLITE)

    def radar_toggled(self) -> None:
        self.publish_radar()
        self.update_satellite_sync()

    def update_satellite_sync(self) -> None:
        """Satellite follows the radar loop (own playback off) while radar drives."""
        synced = self._enabled and self.inputs.radar_enabled()
        was_synced = self._satellite_synced
        self._satellite_synced = synced
        self.satellite_synced.emit(synced)
        if synced and not was_synced:
            self.follow_satellite(self.loop_time if self._source == RADAR else None)
        elif was_synced and not synced:
            self.follow_satellite(None)
            self.publish_satellite()

    def return_to_live(self) -> None:
        self.go_live.emit(self._source)

    # ── followers ───────────────────────────────────────────────────────

    def on_time_changed(self, t, source: str) -> None:
        """The loop time moved: the layers that follow it move too."""
        if source == RADAR:
            self.follow_satellite(t)
        self.follow_vehicles()

    def satellite_changed(self, mode: str) -> None:
        """New frames or a new sector: re-pick the frame for the loop time."""
        if mode != self.inputs.satellite_mode():
            return
        if self._source != RADAR or (self.loop_time is None and not self._following):
            return
        self._frame = None
        self.follow_satellite(self.loop_time)

    def follow_satellite(self, t) -> None:
        """Show the satellite frame at or before ``t``; None restores the live frame."""
        mode = self.inputs.satellite_mode()
        frames = self.inputs.satellite_frames(mode) if mode else []
        if t is None or not self._satellite_synced or not mode:
            if self._following:
                self._following = False
                self._frame = None
                self._set_dimmed(False)
                if frames:
                    self.satellite_live.emit(len(frames) - 1, frames[-1])
            return

        self._following = True
        idx = frame_at([f.timestamp for f in frames], t,
                       SATELLITE_TOLERANCE_S.get(mode, 600)) if frames else None
        if idx is None:
            self._set_dimmed(True)
            self.satellite_no_frame.emit()
            return
        self._set_dimmed(False)
        frame = frames[idx]
        render = frame is not self._frame
        self._frame = frame
        self.satellite_frame.emit(idx, frame, render)
        if render and not frame.png:
            # CONUS: WMS tiles for the new time load asynchronously
            self.mark_tiles_pending()

    def _set_dimmed(self, dimmed: bool) -> None:
        if dimmed != self._dimmed:
            self._dimmed = dimmed
            self.satellite_dim.emit(dimmed)

    def follow_vehicles(self) -> None:
        """Move vehicle markers to where they were at the loop time, or back to live."""
        t = self.loop_time if self.vehicles else None
        if t is None:
            if self._vehicles_shown:
                self._vehicles_shown = False
                self._hidden.clear()
                self.vehicles_live.emit()
            return

        if not self._vehicles_shown:
            self._vehicles_shown = True
            self.vehicles_past.emit()
        ts = t.timestamp()
        label = t.strftime("%H:%MZ")
        for v in list(self.inputs.vehicles()):
            pos = v.track.position_at(ts)
            if pos is None:
                # no fix yet at that time
                if v.id not in self._hidden:
                    self._hidden.add(v.id)
                    self.vehicle_gone.emit(v.id)
                continue
            self._hidden.discard(v.id)
            self.vehicle_past.emit(v.id, pos[0], pos[1], label)
