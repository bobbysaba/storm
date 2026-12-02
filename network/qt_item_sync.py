"""Qt side of the shared item syncs: their events as signals.

The signals matter beyond style: the desktop's startup fetch
([mqtt] shared_items_url) emits them from its own thread, and Qt hands that
over to the window's."""
import functools

from PyQt6.QtCore import QObject, pyqtSignal

from core.qt_signals import emit_alive
from network.annotation_sync import AnnotationSync
from network.drawing_sync import DrawingSync
from network.storm_cone_sync import StormConeSync


class _Signals(QObject):
    SYNC: type
    EVENTS: tuple[str, str]

    def __init__(self, mqtt_client, read_only: bool = False, parent=None):
        super().__init__(parent)
        self.sync = sync = self.SYNC(mqtt_client, read_only)
        for name in self.EVENTS:
            getattr(sync, name).connect(functools.partial(emit_alive, self, name))
        self.publish_create = sync.publish_create
        self.publish_update = sync.publish_update
        self.publish_delete = sync.publish_delete


class QtAnnotationSync(_Signals):
    SYNC, EVENTS = AnnotationSync, ("annotation_received", "annotation_deleted")
    annotation_received = pyqtSignal(object)    # Annotation
    annotation_deleted = pyqtSignal(str, str)   # id, deleted_at (ISO or "")


class QtDrawingSync(_Signals):
    SYNC, EVENTS = DrawingSync, ("drawing_received", "drawing_deleted")
    drawing_received = pyqtSignal(object)       # DrawingAnnotation
    drawing_deleted = pyqtSignal(str)           # id


class QtStormConeSync(_Signals):
    SYNC, EVENTS = StormConeSync, ("cone_received", "cone_deleted")
    cone_received = pyqtSignal(object)          # StormCone
    cone_deleted = pyqtSignal(str)              # id
