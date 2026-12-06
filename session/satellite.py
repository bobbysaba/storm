"""Live satellite: which GOES sector is on, the frames kept for each, which
frame is up, and the loop. Drawing a frame is the front end's job."""
from core.events import Event
from data.fetchers.satellite_fetcher import SatelliteFeed

MODES = ("conus", "meso1", "meso2")
HISTORY = 10        # frames asked for when a sector is first picked


class SatelliteSession:
    """
    Events (on the thread of the command, or of the feed):
      layer_restart(), layer_success(timestamp), layer_error(text): layer health
      status(text): say this in the status line
      reset(): the sector changed; reset the frame controls
      sector(mode): the map's sector
      clear_frame(): drop the frame on the map
      visible(on): show or hide the overlay
      cache_size(n): the frame count for the sector on screen
      frame_moved(index): the frame controls move to this one
      show_frame(frame): draw this frame (and show its time)
      loop(running): start or stop the loop timer
      frames_updated(mode, frames), meso_sectors_updated(sectors): the feed's,
          after the session has taken them in
    """

    EVENTS = ("layer_restart", "layer_success", "layer_error", "status", "reset", "sector",
              "clear_frame", "visible", "cache_size", "frame_moved", "show_frame", "loop",
              "frames_updated", "meso_sectors_updated")

    def __init__(self, feed: SatelliteFeed | None = None):
        for name in self.EVENTS:
            setattr(self, name, Event())
        self.feed = feed if feed is not None else SatelliteFeed()
        self.feed.band_changed.connect(self._on_band_changed)
        self.feed.frames_updated.connect(self._on_frames)
        self.feed.meso_sectors_updated.connect(self.meso_sectors_updated.emit)
        self.feed.fetch_error.connect(self.layer_error.emit)
        self.cache: dict[str, list] = {m: [] for m in MODES}
        self.mode = ""
        self.looping = False
        self.frame = 0                  # what the frame controls' slider says,
        self._frames = 1                # and the count it was last given

    @property
    def at_latest(self) -> bool:
        return self.frame >= self._frames - 1

    def frames(self, mode: str | None = None) -> list:
        return self.cache.get(self.mode if mode is None else mode, [])

    def start(self) -> None:
        self.feed.start()

    def stop(self) -> None:
        self.feed.stop()

    # ── commands ────────────────────────────────────────────────────────

    def set_active(self, active: bool) -> None:
        """The layer's switch. Off stops the loop and leaves the overlay up."""
        if not active:
            self._stop_loop()
            return
        if not self.mode:
            return
        self.sector.emit(self.mode)
        frames = self.frames()
        if frames:
            self.show_frame.emit(frames[-1])
            self.visible.emit(True)

    def set_mode(self, mode: str) -> None:
        self.mode = mode
        self._stop_loop()
        self.frame, self._frames = 0, 1
        self.reset.emit()
        self.feed.set_active_mode(mode)
        self.layer_restart.emit()          # each sector has its own data age
        if not mode:
            self.visible.emit(False)
            return
        self.sector.emit(mode)
        frames = self.frames()
        if frames:
            last = frames[-1]
            self.layer_success.emit(last.timestamp)
            self._set_size(len(frames))
            self.show_frame.emit(last)
            self.visible.emit(True)
            self.status.emit(f"GOES {mode.upper()} {last.time_str}")
        else:
            # so the last sector's frame doesn't linger
            self.clear_frame.emit()
            self.visible.emit(False)
            self.feed.fetch_history(mode, HISTORY)    # so the loop plays at once
            self.status.emit(f"Fetching GOES {mode.upper()}…")

    def request_frame(self, index: int) -> None:
        """The controls asked for this frame."""
        frames = self.frames()
        if 0 <= index < len(frames):
            self.frame = index
            self.show_frame.emit(frames[index])

    def set_looping(self, looping: bool) -> None:
        self.looping = looping
        self.loop.emit(looping)

    def advance(self) -> None:
        """One tick of the loop timer."""
        frames = self.frames()
        if frames:
            self.frame = (self.frame + 1) % len(frames)
            self.frame_moved.emit(self.frame)
            self.show_frame.emit(frames[self.frame])

    # ── data ────────────────────────────────────────────────────────────

    def _on_band_changed(self) -> None:
        self.cache = {mode: [] for mode in MODES}
        if not self.mode:
            return
        self._stop_loop()
        self.frame, self._frames = 0, 1
        self.reset.emit()
        self.clear_frame.emit()
        self.visible.emit(False)
        self.layer_restart.emit()
        self.frames_updated.emit(self.mode, [])

    def _on_frames(self, mode: str, frames: list) -> None:
        previous = self.frames(mode)
        was_live = self.at_latest and not self.looping
        shown = previous[self.frame] if mode == self.mode and 0 <= self.frame < len(previous) else None
        self.cache[mode] = frames
        if mode == self.mode and frames:
            self.layer_success.emit(frames[-1].timestamp)
            if shown is not None and not was_live:
                self._frames = len(frames)
                self.frame = next((i for i, frame in enumerate(frames)
                                   if frame.timestamp >= shown.timestamp), len(frames) - 1)
                self.cache_size.emit(len(frames))
                if frames[self.frame].timestamp != shown.timestamp:
                    self.show_frame.emit(frames[self.frame])
            else:
                self._set_size(len(frames))
            if was_live or shown is None:
                self.show_frame.emit(frames[-1])
                self.status.emit(f"GOES {mode.upper()} {frames[-1].time_str}")
                if not self.looping:
                    self.visible.emit(True)
        self.frames_updated.emit(mode, frames)

    # ── frames ──────────────────────────────────────────────────────────

    def _stop_loop(self) -> None:
        self.looping = False
        self.loop.emit(False)

    def _set_size(self, n: int) -> None:
        """The frame controls get ``n`` frames; they stay live if they were."""
        was_live = self.at_latest
        self._frames = n
        self.frame = n - 1 if was_live else min(self.frame, n - 1)
        self.cache_size.emit(n)
