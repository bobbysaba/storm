"""Qt side of the broker connection: its events, as signals on the window's thread."""
import functools

from PyQt6.QtCore import QObject, pyqtSignal

from core.qt_signals import emit_alive
from network.broker import BrokerClient


class MQTTClient(QObject):
    """Owns a BrokerClient (``broker``) and repeats its events as signals.
    The rest of its interface is the broker's, so the sync modules take either."""

    connected         = pyqtSignal()
    disconnected      = pyqtSignal(int)
    connect_failed    = pyqtSignal(str)
    subscribe_refused = pyqtSignal(str, str)
    message_received  = pyqtSignal(str, bytes)

    def __init__(self, *args, parent=None, **kwargs):
        super().__init__(parent)
        self.broker = broker = BrokerClient(*args, **kwargs)
        for name in BrokerClient.EVENTS:
            getattr(broker, name).connect(functools.partial(emit_alive, self, name))
        self.topic_root = broker.topic_root
        self.daily_reset_utc = broker.daily_reset_utc
        self.connect_to_broker = broker.connect_to_broker
        self.publish = broker.publish
        self.subscribe = broker.subscribe
        self.add_tap = broker.add_tap
        self.remove_tap = broker.remove_tap
        self.disconnect = broker.disconnect
