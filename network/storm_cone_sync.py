from core.events import Event
from core.storm_cone import StormCone
from network import topics
from network.item_sync import ItemSync


class StormConeSync(ItemSync):
    """Bidirectional storm cone sync over MQTT."""

    CATEGORY = topics.CONES
    ITEM = StormCone

    def __init__(self, mqtt_client, read_only: bool = False):
        self.cone_received = Event()   # StormCone instance
        self.cone_deleted = Event()   # cone_id
        super().__init__(mqtt_client, read_only)

    def _expiry(self) -> int:
        return 3600   # cones expire after an hour, not at the daily reset

    def _received(self, item):
        self.cone_received.emit(item)

    def _deleted(self, item_id: str, deleted_at: str):
        self.cone_deleted.emit(item_id)
