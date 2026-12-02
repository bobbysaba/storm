"""From the headless core to the hub: hazards as they arrive, and vehicles
with their age."""
import logging
import threading
from datetime import datetime, timezone

from core import live_vehicles
from core.live_vehicles import LiveVehicles
from core.vehicle_history import VehicleHistoryStore
from ui import palette as P
from web.hub import Hub

log = logging.getLogger(__name__)

# by age tier (core/live_vehicles.py): fresh, caution, aging, stale
AGE_COLORS = (P.OK, P.WARN, P.WARN_5, P.ERROR)

# which feed event sets which page function, and the key it is kept under
HAZARD_CALLS = {
    "spc_received": ("stormSetSpcGeoJSON", "spc"),
    "nws_received": ("stormSetNwsWarningsGeoJSON", "nws"),
    "spc_watches_received": ("stormSetSpcWatchesGeoJSON", "watches"),
    "spc_mds_received": ("stormSetSpcMdsGeoJSON", "mds"),
}


def relay_hazards(feed, hub: Hub) -> None:
    """Fetch every hazard layer, for Day 1, and send what arrives. Which layers
    a visitor sees is theirs to choose in the page, so the feed doesn't depend
    on who is looking."""
    for key in ("MRGL", "SLGHT", "ENH", "MDT", "HIGH"):
        feed.set_spc_category_enabled(key, True)
    for key in ("tor", "wind", "hail", "prob", "sig"):
        feed.set_spc_product_enabled(key, True)
    feed.set_spc_watches_enabled(True)
    feed.set_spc_mds_enabled(True)
    feed.set_nws_enabled(True)
    for event, (fn, key) in HAZARD_CALLS.items():
        getattr(feed, event).connect(
            lambda *args, fn=fn, key=key: hub.publish(fn, list(args), key=key))
    feed.fetch_error.connect(lambda msg: log.warning("hazards: %s", msg))


def relay_broker(client, hub: Hub, configured: bool) -> None:
    """The server's own broker connection, for the status pill: "ok",
    "offline", or "none" without a [mqtt] host. Never why: that can name the
    broker."""
    hub.status("broker", "offline" if configured else "none")
    client.connected.connect(lambda: hub.status("broker", "ok"))
    client.disconnected.connect(lambda _code: hub.status("broker", "offline"))
    client.connect_failed.connect(lambda _why: hub.status("broker", "offline"))


class VehicleBoard:
    """The team's vehicles, kept like the desktop's and sent to the hub: a
    marker per vehicle, recolored as its data ages, gone after
    live_vehicles.HIDE_AFTER_MIN. Safe to call from any thread."""

    def __init__(self, hub: Hub, icon_for=lambda vid: None):
        self._hub = hub
        self._lock = threading.Lock()
        self._live = LiveVehicles(VehicleHistoryStore(), icon_for=icon_for)
        self._tier: dict[str, int] = {}

    @staticmethod
    def _key(vehicle_id: str) -> str:
        return f"vehicle:{vehicle_id}"

    def on_obs(self, obs, now: datetime | None = None) -> None:
        if obs.lat is None or obs.lon is None or obs.timestamp is None:
            return
        age = live_vehicles.age_minutes(obs, now)
        with self._lock:
            if age > live_vehicles.HIDE_AFTER_MIN:
                self._forget(obs.vehicle_id)
                return
            v, _ = self._live.update(obs)
            tier = self._tier[v.id] = live_vehicles.age_tier(age)
            self._hub.publish(
                "stormAddVehicle",
                [v.id, v.lat, v.lon, AGE_COLORS[tier], v.icon_type, v.id, False],
                key=self._key(v.id))

    def tick(self, now: datetime | None = None) -> None:
        """Recolor the vehicles whose data has aged into another tier, and
        remove the ones that have gone quiet."""
        now = now or datetime.now(timezone.utc)
        with self._lock:
            for v in list(self._live.vehicles.values()):
                age = live_vehicles.age_minutes(v.latest_obs, now)
                if age > live_vehicles.HIDE_AFTER_MIN:
                    self._forget(v.id)
                    continue
                tier = live_vehicles.age_tier(age)
                if tier != self._tier.get(v.id):
                    self._tier[v.id] = tier
                    self._hub.publish(
                        "stormAddVehicle",
                        [v.id, v.lat, v.lon, AGE_COLORS[tier], v.icon_type, v.id, False],
                        key=self._key(v.id))

    def _forget(self, vehicle_id: str) -> None:
        self._live.vehicles.pop(vehicle_id, None)
        self._tier.pop(vehicle_id, None)
        self._hub.drop(self._key(vehicle_id), "stormRemoveVehicle", [vehicle_id])
