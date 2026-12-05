import logging

from core.events import Event
from core.timers import RepeatingTimer

# file tailing and row parsing are shared with the headless publisher
from headless.storm_headless.obs_tail import FieldMap, ObsFileTail

__all__ = ["FieldMap", "ObsFileFeed"]

log = logging.getLogger(__name__)


class ObsFileFeed:
    """
    Watches today's logger file inside a directory for new rows and
    emits obs_ready with the latest one on each poll.  Rolls over to the next
    day's file automatically at midnight.

    Thin timer wrapper around ObsFileTail, which holds the file-format logic.
    """

    EVENTS = ("obs_ready",)

    def __init__(self, data_dir: str,
                 vehicle_id: str,
                 field_map: FieldMap | None = None,
                 poll_interval_s: int = 10):
        self.obs_ready = Event()
        self._tail    = ObsFileTail(data_dir, vehicle_id, field_map=field_map)
        self._poll_ms = poll_interval_s * 1000

        self._timer = RepeatingTimer(self._poll, self._poll_ms)


    def start(self):
        self._poll()
        self._timer.start()
        log.info("ObsFileFeed: watching %s every %ds",
                 self._tail.data_dir, self._poll_ms // 1000)

    def stop(self):
        self._timer.stop()

    def _poll(self):
        obs = self._tail.poll()
        if obs is not None:
            self.obs_ready.emit(obs)
