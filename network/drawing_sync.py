from core.events import Event
from core.drawing import DrawingAnnotation
from network import topics
from network.item_sync import ItemSync


class DrawingSync(ItemSync):
    """Bidirectional drawing annotation sync over MQTT."""

    CATEGORY = topics.DRAWINGS
    ITEM = DrawingAnnotation

    def __init__(self, mqtt_client, read_only: bool = False):
        self.drawing_received = Event()   # DrawingAnnotation instance
        self.drawing_deleted = Event()   # drawing_id
        super().__init__(mqtt_client, read_only)

    def _received(self, item):
        self.drawing_received.emit(item)

    def _deleted(self, item_id: str, deleted_at: str):
        self.drawing_deleted.emit(item_id)
