from core.events import Event
from core.annotation import Annotation
from network import topics
from network.item_sync import ItemSync


class AnnotationSync(ItemSync):
    """Bidirectional annotation sync over MQTT."""

    CATEGORY = topics.ANNOTATIONS
    ITEM = Annotation

    def __init__(self, mqtt_client, read_only: bool = False):
        self.annotation_received = Event()   # Annotation instance
        self.annotation_deleted = Event()   # annotation_id, deleted_at (ISO or "")
        super().__init__(mqtt_client, read_only)

    def _received(self, item):
        self.annotation_received.emit(item)

    def _deleted(self, item_id: str, deleted_at: str):
        self.annotation_deleted.emit(item_id, deleted_at)
