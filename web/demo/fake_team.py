"""The demo's made-up team (web/run_demo.sh): vehicles driving
loops on section-line roads around DEMO_CENTER, publishing one-second
observations, plus a few shared annotations, a dryline and a storm cone,
all on a local broker of its own in STORM's wire format.

    DEMO_CENTER="35.22,-97.44" python web/demo/fake_team.py

Only the team is made up; the weather layers STORM shows are the real ones.
"""
import json
import math
import os
import random
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import paho.mqtt.client as mqtt

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from core.annotation import Annotation  # noqa: E402
from core.drawing import DrawingAnnotation  # noqa: E402
from core.scan_sector import ScanSector  # noqa: E402
from core.storm_cone import StormCone  # noqa: E402
from headless.storm_headless import topics, vehicle_payload  # noqa: E402
from headless.storm_headless.observation import Observation  # noqa: E402

HOST, PORT, ROOT = "127.0.0.1", 1883, topics.DEFAULT_ROOT
CENTER = tuple(float(v) for v in os.environ.get("DEMO_CENTER", "35.22,-97.44").split(","))
CREATOR = "demo-team"

# (id, icon, speed m/s, loop as (east km, north km) corners from CENTER)
VEHICLES = [
    ("probe1", "mesonet", 22.0, [(-30, -10), (-30, 14), (-6, 14), (-6, -10)]),
    ("probe2", "mesonet", 20.0, [(8, -18), (8, 6), (32, 6), (32, -18)]),
    ("scout1", "car", 25.0, [(-12, 20), (18, 20), (18, 30), (-12, 30)]),
    ("lidar1", "lidar", 0.0, [(-2, -4)]),
]


def offset(east_km: float, north_km: float) -> tuple[float, float]:
    lat = CENTER[0] + north_km / 111.0
    lon = CENTER[1] + east_km / (111.0 * math.cos(math.radians(CENTER[0])))
    return lat, lon


class Driver:
    """Position along a closed loop of straight legs, at a constant speed."""

    def __init__(self, corners, speed_ms):
        self.corners, self.speed = corners, speed_ms
        self.legs = [(a, corners[(i + 1) % len(corners)]) for i, a in enumerate(corners)]
        self.lengths = [math.dist(a, b) for a, b in self.legs]
        self.total = sum(self.lengths)
        self.km = random.uniform(0, self.total)       # start somewhere on the loop

    def step(self, seconds: float) -> tuple[float, float, float | None]:
        """(lat, lon, heading) after driving *seconds* more."""
        if self.total == 0:
            return (*offset(*self.corners[0]), None)
        self.km = (self.km + self.speed * seconds / 1000.0) % self.total
        left = self.km
        for (a, b), length in zip(self.legs, self.lengths):
            if left <= length:
                f = left / length
                east, north = a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f
                heading = math.degrees(math.atan2(b[0] - a[0], b[1] - a[1])) % 360
                return (*offset(east, north), heading)
            left -= length
        return (*offset(*self.corners[0]), None)


def weather(lat: float, lon: float, t: float) -> dict:
    """Plausible warm-sector values: moist east, drier west (a dryline), with noise."""
    west = (CENTER[1] - lon) * 90.0                      # km west of center, roughly
    drying = max(0.0, min(1.0, (west + 10.0) / 30.0))
    return {
        "temperature_c": 29.0 + 3.0 * drying + 0.4 * math.sin(t / 300.0) + random.gauss(0, 0.1),
        "dewpoint_c": 20.0 - 10.0 * drying + random.gauss(0, 0.15),
        "wind_speed_ms": max(0.0, 9.0 + 2.0 * math.sin(t / 120.0) + random.gauss(0, 0.8)),
        "wind_dir_deg": (165.0 + 60.0 * drying + random.gauss(0, 8.0)) % 360,
        "pressure_mb": 965.0 - 0.02 * west + random.gauss(0, 0.05),
    }


def shared_items() -> list[tuple[str, dict]]:
    """What the team has already put on the map: (topic category, payload)."""
    now = datetime.now(timezone.utc)
    closure = Annotation.new("road_closure", *offset(-18, 4), creator="probe1")
    flooded = Annotation.new("flooded", *offset(14, -6), creator="probe2")
    debris = Annotation.new("debris", *offset(4, 22), creator="scout1")
    dryline = DrawingAnnotation.new(
        "dryline", [list(offset(-14, y)) for y in (-60, -25, 0, 25, 60)], creator=CREATOR)
    cone = StormCone("demo-cone", *offset(-40, 18), heading=240.0, speed_kts=25.0,
                     creator=CREATOR, created_at=now - timedelta(minutes=4))
    lat, lon = offset(*dict((v[0], v[3]) for v in VEHICLES)["lidar1"][0])
    scan = ScanSector("lidar1", True, "sector", lat, lon, range_m=8000.0, azimuth_deg=300.0,
                      beam_width_deg=90.0)
    # a scan sector's topic ends in its vehicle's id
    return [(topics.ANNOTATIONS, a.to_dict()) for a in (closure, flooded, debris)] + [
        (topics.DRAWINGS, dryline.to_dict()), (topics.CONES, cone.to_dict()),
        (topics.SCAN_SECTORS, scan.to_dict() | {"id": "lidar1"})]


def connect() -> mqtt.Client:
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="demo-fake-team",
                         protocol=mqtt.MQTTv5)
    for _ in range(60):                                  # the broker starts alongside
        try:
            client.connect(HOST, PORT)
            client.loop_start()
            return client
        except OSError:
            time.sleep(0.5)
    sys.exit("fake_team: no broker on 127.0.0.1:1883")


def main() -> None:
    client = connect()
    for category, item in shared_items():
        client.publish(topics.topic(ROOT, category, item["id"]), json.dumps(item), qos=1, retain=True)
    drivers = {vid: (icon, Driver(corners, speed)) for vid, icon, speed, corners in VEHICLES}
    last = time.monotonic()
    while True:
        now = time.monotonic()
        dt, last = now - last, now
        stamp = datetime.now(timezone.utc)
        for vid, (icon, driver) in drivers.items():
            lat, lon, heading = driver.step(dt)
            obs = Observation(vid, lat, lon, stamp, icon_type=icon, heading_deg=heading,
                              **weather(lat, lon, now))
            client.publish(vehicle_payload.vehicle_topic(vid, ROOT),
                           json.dumps(vehicle_payload.build_payload(obs)),
                           qos=vehicle_payload.PUBLISH_QOS)
        time.sleep(1.0)


if __name__ == "__main__":
    main()
