"""Qt side of the hazard feed: its events, as signals on the window's thread."""
import functools

from PyQt6.QtCore import QObject, pyqtSignal

from core.qt_signals import emit_alive
from data.hazards.feed import HazardFeed


class HazardFetcher(QObject):
    """Owns a HazardFeed (``feed``) and repeats each of its events as a signal
    of the same name. Commands and cache checks go to the feed."""

    spc_received             = pyqtSignal(object, object, object, object, object, object)
    nws_received             = pyqtSignal(object)
    nws_raw_phenoms_received = pyqtSignal(object)
    spc_watches_received     = pyqtSignal(object)
    spc_mds_received         = pyqtSignal(object)
    fetch_error              = pyqtSignal(str)
    up_to_date               = pyqtSignal()
    connectivity_changed     = pyqtSignal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.feed = HazardFeed()
        for name in HazardFeed.EVENTS:
            getattr(self.feed, name).connect(functools.partial(emit_alive, self, name))
