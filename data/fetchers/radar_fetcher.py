"""Qt side of the radar feed: its events, as signals on the window's thread."""
import functools

from PyQt6.QtCore import QObject, pyqtSignal

from core.qt_signals import emit_alive
from data.radar.feed import (  # noqa: F401  (the desktop imports these from here)
    THREDDS_CATALOG_ROOT, THREDDS_FILESERVER_ROOT, RadarFeed, normalize_site, thredds_site_token,
)


class RadarFetcher(QObject):
    """Owns a RadarFeed (``feed``) and repeats each of its events as a signal
    of the same name."""

    new_data    = pyqtSignal(str, str, bytes)   # site, product, raw file bytes
    fetch_error = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.feed = RadarFeed()
        for name in RadarFeed.EVENTS:
            getattr(self.feed, name).connect(functools.partial(emit_alive, self, name))

    def set_site(self, site: str):
        self.feed.set_site(site)

    def set_products(self, products: list[str]):
        self.feed.set_products(products)

    def start(self):
        self.feed.start()

    def stop(self):
        self.feed.stop()

    def reset_history(self):
        self.feed.reset_history()

    def fetch_now(self):
        self.feed.fetch_now()
