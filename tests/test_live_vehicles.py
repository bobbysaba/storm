"""Vehicle state, the broker client and the syncs run without Qt; through
MQTTClient, what they receive still arrives on the window's thread."""
import json
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from core import live_vehicles as lv
from core.observation import Observation
from core.vehicle_history import VehicleHistoryStore

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 5, 6, 18, tzinfo=timezone.utc)


def _obs(vid="p1", minutes=0, **kw):
    return Observation(vehicle_id=vid, timestamp=NOW - timedelta(minutes=minutes), lat=35.0, lon=-97.0, **kw)


@pytest.mark.parametrize("minutes, tier", [
    (0, lv.FRESH), (1, lv.FRESH), (1.01, lv.CAUTION), (3, lv.CAUTION),
    (3.01, lv.AGING), (5, lv.AGING), (5.01, lv.STALE), (600, lv.STALE),
])
def test_age_tiers(minutes, tier):
    assert lv.age_tier(minutes) == tier


@pytest.mark.parametrize("minutes, label", [(0, "<1m"), (0.99, "<1m"), (1, "1m"), (59.4, "59m"), (90, "1.5h")])
def test_age_labels(minutes, label):
    assert lv.age_label(minutes) == label


def test_an_observation_from_the_future_is_new():
    assert lv.age_minutes(_obs(minutes=-5), NOW) == 0.0
    assert lv.age_minutes(_obs(minutes=5), NOW) == 5.0


def test_update_tracks_position_icon_and_history():
    live = lv.LiveVehicles(VehicleHistoryStore(), icon_for={"fofs": "mesonet"}.get)
    v, history = live.update(_obs(minutes=1, icon_type="lidar", temperature_c=25.0))
    assert (v.icon_type, len(history), len(v.track)) == ("lidar", 1, 1)
    again, _ = live.update(_obs())                        # no icon: keeps the one it had
    assert again is v and v.icon_type == "lidar" and v.latest_obs.timestamp == NOW
    assert live.update(_obs("fofs"))[0].icon_type == "mesonet"
    assert live.update(_obs("other"))[0].icon_type == "car"
    assert set(live.vehicles) == {"p1", "fofs", "other"}


def test_no_history_without_met_data_or_for_the_own_vehicle():
    live = lv.LiveVehicles(VehicleHistoryStore())
    assert live.update(_obs())[1] is None
    v, history = live.update(_obs("me", temperature_c=25.0, icon_type="car"), own_id="me", own_icon="radar")
    assert history is None and v.icon_type == "radar"
    assert live.update(_obs(temperature_c=0.0))[1] is not None


def test_broker_and_vehicles_import_without_qt():
    code = ("import sys; sys.modules['PyQt6'] = None\n"
            "from network.broker import BrokerClient\n"
            "from network.vehicle_sync import VehicleSync\n"
            "from network.scan_sector_sync import ScanSectorSync\n"
            "from core.live_vehicles import LiveVehicles\n"
            "client = BrokerClient(); VehicleSync(client); ScanSectorSync(client)")
    subprocess.run([sys.executable, "-c", code], cwd=ROOT, check=True)


def test_through_the_qt_client_vehicles_arrive_on_the_main_thread():
    pytest.importorskip("PyQt6")
    from PyQt6.QtCore import QCoreApplication
    from PyQt6.QtWidgets import QApplication
    from network.mqtt_client import MQTTClient
    from network.vehicle_sync import VehicleSync
    app = QCoreApplication.instance() or QApplication([])
    client = MQTTClient()
    sync = VehicleSync(client)
    got = []
    sync.vehicle_received.connect(lambda obs: got.append((obs.vehicle_id, threading.current_thread())))
    raw = json.dumps({"vehicle_id": "p1", "lat": 35, "lon": -97, "timestamp": NOW.isoformat()}).encode()
    paho = threading.Thread(target=client.broker.message_received.emit, args=("storm/vehicles/p1", raw))
    paho.start()
    paho.join()
    assert got == []                                      # queued, not run on the paho thread
    app.processEvents()
    assert got == [("p1", threading.main_thread())]


def test_the_qt_client_repeats_every_broker_event():
    pytest.importorskip("PyQt6")
    from network.broker import BrokerClient
    from network.mqtt_client import MQTTClient
    client = MQTTClient(client_id="x", topic_root="lab", daily_reset_utc=3)
    assert (client.topic_root, client.daily_reset_utc) == ("lab", 3)
    args = {"connected": (), "disconnected": (7,), "connect_failed": ("why",),
            "subscribe_refused": ("t", "why"), "message_received": ("t", b"x")}
    assert set(args) == set(BrokerClient.EVENTS)
    for name, sent in args.items():
        got = []
        getattr(client, name).connect(lambda *a, got=got: got.append(a))
        getattr(client.broker, name).emit(*sent)
        assert got == [sent], name
