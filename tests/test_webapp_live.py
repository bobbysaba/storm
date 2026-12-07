"""Live / VIEWER server runtime: RadarBoard on session/radar.py,
sessions & feeds in App, commands, bridge slots, and asset endpoints."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from core.events import Event
from core.observation import Observation
from core.radar_scan import RadarScan
from session.radar import RadarBoard, RadarSession
from web.hub import Hub
from webapp.app import App
from webapp.live import _load_deploy_locs_geojson
from webapp.store import SettingsStore

ROOT = Path(__file__).resolve().parents[1]
T0 = datetime(2026, 5, 6, 18, 0, tzinfo=timezone.utc)


def _scan(minutes=0, product="N0B"):
    raw = (np.arange(360 * 100).reshape(360, 100) % 256).astype(np.uint8)
    return RadarScan("KTLX", product, T0 + timedelta(minutes=minutes), raw, -32, 90, "dBZ", "nws_ref",
                     35.333, -97.278, np.arange(360) + 0.5, 125.0, 250.0,
                     value_table=np.linspace(-32, 95, 256, dtype=np.float32))


class _FakeFeed:
    def __init__(self):
        self.new_data = Event()
        self.fetch_error = Event()
        self.calls = []

    def __getattr__(self, name):
        if name.startswith(("set_", "start", "stop", "fetch_now", "reset_history")):
            return lambda *a: self.calls.append((name, *a))
        raise AttributeError(name)


class _InlineExec:
    def submit(self, fn, *args):
        fn(*args)


class _FakeSettings:
    def __init__(self, tmp_path):
        self.path = tmp_path / "storm.toml"
        self.found = True
        self.problems = ()
        self.unread = False
        self.map = SimpleNamespace(deployment_locations="")
        self.obs_layouts = (("default", SimpleNamespace(label="")),)

    def sources_of(self, kind):
        return ()

    def broker_problems(self, mode):
        return []


def _status(hub, name):
    return json.loads(hub._state[f"status:{name}"])[name]


def _make_app(tmp_path):
    store = SettingsStore(tmp_path / "settings.json")
    hub = Hub()
    app = App(store, ROOT / "tiles", ROOT / "static", settings=_FakeSettings(tmp_path), root=ROOT)
    app.hub = hub
    return app, hub


def test_radar_board_attaches_to_radar_session_and_renders_png_fallback():
    hub = Hub()
    feed = _FakeFeed()
    scan = _scan()
    session = RadarSession(feed=feed, executor=_InlineExec(),
                           decode=lambda s, p, r: scan, now=lambda: T0 + timedelta(minutes=1))
    session.configure("KTLX", "N0B")
    board = RadarBoard(hub)
    board.attach(session)
    session.set_enabled(True)
    session.on_data("KTLX", "N0B", b"raw")

    token = f"KTLX-N0B-{int(T0.timestamp())}"
    assert board.texture(token, "data") is not None
    png, bounds = board.png(token, grid_size=64)
    assert png.startswith(b"\x89PNG") and len(bounds) == 4

    session.set_site("KFWS")
    assert board.texture(token, "data") is None


def test_app_launch_viewer_starts_runtime_and_serves_commands(tmp_path, monkeypatch):
    app, hub = _make_app(tmp_path)
    # prevent real network calls from background feeds during unit test
    monkeypatch.setattr("data.radar.feed.RadarFeed.start", lambda self: None)
    monkeypatch.setattr("data.radar.feed.RadarFeed.fetch_now", lambda self: None)
    monkeypatch.setattr("data.hazards.feed.HazardFeed.start", lambda self: None)
    monkeypatch.setattr("data.hazards.feed.HazardFeed.fetch_now", lambda self: None)

    res = app.commands.run("launch_start", {"request": {"mode": "viewer"}})
    assert res == {"launched": True, "mode": "viewer"}
    assert app.runtime is not None

    # Radar commands & GL -> PNG fallback
    assert app.commands.run("radar", {"action": "site", "value": "kfws"}) is True
    assert app.runtime.radar.site == "KFWS"
    assert app.commands.run("radar", {"action": "product", "value": "N0U"}) is True
    assert app.runtime.radar.product == "N0U"
    assert app.commands.run("radar", {"action": "opacity", "value": 0.5}) is True
    app.commands.run("bridge", {"slot": "on_radar_gl_failed", "args": ["no webgl"]})
    assert app.runtime._radar_gl_failed is True

    # Map tools & hazards & vehicles & trails
    assert app.commands.run("map_tool", {"action": "measure", "value": True}) is True
    assert app.runtime.map_tools.mode_name == "measure"
    assert app.commands.run("hazards", {"action": "spc_day", "value": 2}) is True
    assert app.runtime.hazards.spc_day == 2
    assert app.commands.run("trails", {"enabled": True}) is True
    assert app.runtime.trails.options.on is True

    # Vehicle history & station plot endpoint
    # a fresh fix: older ones are past live_vehicles.HIDE_AFTER_MIN and not shown
    obs = Observation(vehicle_id="probe1", timestamp=datetime.now(timezone.utc),
                      lat=35.2, lon=-97.4, temperature_c=24.5)
    app.runtime._on_vehicle_obs(obs)
    assert json.loads(hub._state["vehplot:probe1"])["fn"] == "stormAddStationPlot"
    status, body, ctype, _ = app.get("/vehicle/history", lambda k: "probe1" if k == "id" else "")
    assert status == 200 and ctype == "application/json"
    pts = json.loads(body)
    assert len(pts) == 1 and pts[0]["temp_c"] == 24.5

    # Hazard text endpoint
    # keys come from HazardText.tag on the hazard GeoJSON; an unknown one is a 404
    assert app.get("/hazard/text", lambda k: "nope" if k == "t" else "")[0] == 404

    # Unlaunch stops runtime cleanly
    assert app.commands.run("launch_reset", {}) is True
    assert app.runtime is None


def test_monitor_shared_items_scan_sectors_and_menu(tmp_path, monkeypatch):
    app, hub = _make_app(tmp_path)
    monkeypatch.setattr("data.radar.feed.RadarFeed.start", lambda self: None)
    monkeypatch.setattr("data.radar.feed.RadarFeed.fetch_now", lambda self: None)
    monkeypatch.setattr("data.hazards.feed.HazardFeed.start", lambda self: None)
    monkeypatch.setattr("data.hazards.feed.HazardFeed.fetch_now", lambda self: None)

    assert app.commands.run("launch_start", {"request": {"mode": "monitor"}}) == {
        "launched": True, "mode": "monitor"
    }
    rt = app.runtime
    assert rt._ann_sync._read_only is False
    assert rt._draw_sync._read_only is False
    assert rt._cone_sync._read_only is False
    assert rt._sector_sync._read_only is False

    # Context menu exposes MONITOR annotations/drawings/routing/pins
    menu = app.commands.run("context_menu", {"lat": 35.2, "lon": -97.4})
    actions = {it["action"] for it in menu if it.get("action")}
    assert {"route_to", "route_from", "measure_from", "private_pin", "copy_latlon"} <= actions
    assert any(it.get("label") == "Place annotation" for it in menu)
    assert any(it.get("label") == "Draw" for it in menu)

    # Annotations: tool + map click -> dialog prompt -> place -> edit -> drag -> resolve
    assert app.commands.run("annotate", {"action": "tool", "type_key": "road_closure"}) is True
    app.commands.run("bridge", {"slot": "on_map_click", "args": [35.2, -97.4]})
    assert _status(hub, "annotate_place_dialog")["type_key"] == "road_closure"
    assert app.commands.run("annotate", {
        "action": "place", "type_key": "road_closure", "lat": 35.2, "lon": -97.4, "label": "I-35 closed"
    }) is True
    aid = next(iter(rt.shared_items.annotations))
    assert app.commands.run("annotate", {"action": "edit", "id": aid, "op": "save", "label": "Detour"}) is True
    assert rt.shared_items.annotations[aid].label == "Detour"
    app.commands.run("bridge", {"slot": "on_annotation_drag_end", "args": [aid, 35.3, -97.5]})
    assert _status(hub, "annotation_move_confirm")["lat"] == 35.3
    app.commands.run("annotate", {"action": "move_resolve", "id": aid, "lat": 35.3, "lon": -97.5, "accepted": False})
    assert rt.shared_items.annotations[aid].lat == 35.2
    assert app.commands.run("annotate", {"action": "edit", "id": aid, "op": "delete"}) is True
    assert rt.shared_items.annotations == {}

    # Drawings: tool -> clicks -> dblclick -> finish dialog -> place -> flip/edit -> delete
    assert app.commands.run("annotate", {"action": "tool", "type_key": "cold_front"}) is True
    app.commands.run("bridge", {"slot": "on_map_click", "args": [35.0, -98.0]})
    app.commands.run("bridge", {"slot": "on_map_dblclick", "args": [35.5, -97.0]})
    assert _status(hub, "drawing_finish_dialog")["drawing_type"] == "cold_front"
    assert app.commands.run("annotate", {
        "action": "place_drawing", "drawing_type": "cold_front",
        "coordinates": [[35.0, -98.0], [35.5, -97.0]],
    }) is True
    did = next(iter(rt.shared_items.drawings))
    assert app.commands.run("annotate", {"action": "edit_drawing", "id": did, "op": "flip"}) is True
    assert rt.shared_items.drawings[did].flipped is True
    assert app.commands.run("annotate", {"action": "edit_drawing", "id": did, "op": "delete"}) is True
    assert rt.shared_items.drawings == {}

    # Storm cones: two radar fixes -> confirm -> make cone -> edit -> delete
    scan1 = _scan(minutes=0)
    scan2 = _scan(minutes=10)
    rt.radar.cache[f"{rt.radar.site}/{rt.radar.product}"] = [scan1, scan2]
    assert app.commands.run("annotate", {"action": "tool", "type_key": "storm_motion"}) is True
    rt.radar.frame = 0
    app.commands.run("bridge", {"slot": "on_map_click", "args": [35.1, -97.5]})
    rt.radar.frame = 1
    app.commands.run("bridge", {"slot": "on_map_click", "args": [35.2, -97.4]})
    confirm = _status(hub, "cone_motion_confirm")
    assert confirm["speed_kts"] > 0
    assert app.commands.run("annotate", {"action": "cone_from_fix", "lat": 35.2, "lon": -97.4}) is True
    cid = next(iter(rt.shared_items.cones))
    assert app.commands.run("annotate", {
        "action": "edit_cone", "id": cid, "op": "save", "speed_kts": 45, "heading": 225
    }) is True
    assert rt.shared_items.cones[cid].speed_kts == 45
    assert app.commands.run("annotate", {"action": "edit_cone", "id": cid, "op": "delete"}) is True
    assert rt.shared_items.cones == {}

    # Scan sectors: get, apply, stop
    info = app.commands.run("scan_sector", {"action": "get", "vehicle_id": "probe1"})
    assert info["vehicle_id"] == "probe1"
    assert app.commands.run("scan_sector", {
        "action": "apply", "vehicle_id": "probe1", "mode": "sector",
        "lat": 35.2, "lon": -97.4, "range_m": 12000, "azimuth_deg": 240, "beam_width_deg": 60,
    }) is True
    assert "probe1" in rt.vehicles.scans
    assert app.commands.run("scan_sector", {"action": "stop", "vehicle_id": "probe1"}) is True
    assert "probe1" not in rt.vehicles.scans
    app.stop()


def test_monitor_track_routing_recording_and_admin_actions(tmp_path, monkeypatch):
    from data.fetchers.routing_fetcher import RouteResult, RouteStep

    class _AdminSettings(_FakeSettings):
        def __init__(self, tmp_path):
            super().__init__(tmp_path)
            self.archive = SimpleNamespace(recordings=str(tmp_path / "rec"), vehicle_icon="car")

    store = SettingsStore(tmp_path / "settings.json")
    hub = Hub()
    app = App(store, ROOT / "tiles", ROOT / "static", settings=_AdminSettings(tmp_path), root=ROOT)
    app.hub = hub
    monkeypatch.setattr("data.radar.feed.RadarFeed.start", lambda self: None)
    monkeypatch.setattr("data.radar.feed.RadarFeed.fetch_now", lambda self: None)
    monkeypatch.setattr("data.hazards.feed.HazardFeed.start", lambda self: None)
    monkeypatch.setattr("data.hazards.feed.HazardFeed.fetch_now", lambda self: None)
    app.launcher.admin_hash = ""
    assert app.commands.run("launch_start", {"request": {"mode": "monitor", "admin": False}})["launched"]
    rt = app.runtime
    rt.admin = True

    # Admin-only vehicle speed in vehicles_list
    now = datetime.now(timezone.utc)
    rt._on_vehicle_obs(Observation(
        vehicle_id="car1", timestamp=now - timedelta(seconds=10), lat=35.0, lon=-97.0, temperature_c=20.0
    ))
    rt._on_vehicle_obs(Observation(
        vehicle_id="car1", timestamp=now, lat=35.002, lon=-97.0, temperature_c=20.0
    ))
    vlist = _status(hub, "vehicles_list")
    assert vlist[0]["id"] == "car1" and "mph" in vlist[0]["speed"]

    # Routing: pick + fetch + clear
    monkeypatch.setattr(rt.routing_feed, "fetch_route", lambda olat, olon, dlat, dlon: rt._on_route_ready(
        RouteResult(
            geometry={"type": "LineString", "coordinates": [[olon, olat], [dlon, dlat]]},
            steps=[RouteStep("↑", "Head north", 1000.0, 60.0, (dlat, dlon))],
            distance_m=1000.0, duration_s=60.0,
            origin_latlon=(olat, olon), dest_latlon=(dlat, dlon),
        )
    ))
    assert app.commands.run("routing", {"action": "pick", "which": "origin"}) is True
    app.commands.run("bridge", {"slot": "on_map_pick_for_route", "args": [35.0, -97.0]})
    assert app.commands.run("routing", {"action": "set_vehicle", "which": "dest", "id": "car1"}) is True
    assert app.commands.run("routing", {"action": "go"}) is True
    rstate = _status(hub, "routing_state")
    assert rstate["hasRoute"] is True and len(rstate["steps"]) == 1
    assert app.commands.run("routing", {"action": "clear"}) is True
    assert _status(hub, "routing_state")["hasRoute"] is False

    # Recording toggle in MONITOR
    rec = app.commands.run("recording", {"on": True})
    assert rec["recording"] is True and store.get("monitor/record") is True
    assert app.commands.run("recording", {"on": False})["recording"] is False

    # Storm track: editing, points, marker, table validation & commit, CSV export/import
    rt.track._save_path = tmp_path / "track.csv"
    app.commands.run("track", {"action": "layers", "points": False})
    assert app.commands.run("track", {"action": "editing", "value": True}) is True
    assert json.loads(hub._state["track:vis"])["args"] == [True, True]   # points show while editing
    app.commands.run("track", {"action": "marker_add", "lat": 35.1, "lon": -97.2})
    tmenu = app.commands.run("context_menu", {"lat": 35.1, "lon": -97.2})
    assert any(it.get("action") == "track_marker_rename" for it in tmenu)
    app.commands.run("track", {"action": "add_at_marker"})
    assert len(rt.track.points) == 1
    bad = app.commands.run("track", {"action": "apply_rows", "rows": [
        {"point_id": None, "time": "not-a-time", "lat": "35.1", "lon": "-97.2"}
    ]})
    assert bad["ok"] is False and bad["errors"][0][1] == 1
    good = app.commands.run("track", {"action": "apply_rows", "rows": [
        {"point_id": None, "time": "18:00:00", "lat": "35.1", "lon": "-97.2"},
        {"point_id": None, "time": "18:10:00", "lat": "35.2", "lon": "-97.1"},
    ]})
    assert good["ok"] is True and len(rt.track.points) == 2
    assert _status(hub, "track_state")["meanMotion"] is not None
    exported = app.commands.run("track", {"action": "export_csv"})
    assert "lat,lon" in exported["csv"]
    app.commands.run("track", {"action": "clear"})
    assert len(rt.track.points) == 0
    assert app.commands.run("track", {"action": "undo"}) is True
    assert len(rt.track.points) == 2
    app.stop()


def test_vehicle_mode_inputs_gps_broker_badges_and_headless_publish(tmp_path, monkeypatch):
    from headless.storm_headless.obs_tail import FieldMap
    from webapp.launcher import watch

    class _VehicleSettings(_FakeSettings):
        def __init__(self, tmp_path):
            super().__init__(tmp_path)
            self.obs_layouts = (("custom", SimpleNamespace(label="Custom")),)
            self.archive = SimpleNamespace(recordings=str(tmp_path / "rec"), vehicle_icon="car")
            self.broker_cfg = SimpleNamespace(
                configured=True, topic_root="storm", daily_reset_utc=8,
                shared_items_url="", client_id=lambda p: f"{p}-v1",
            )

        def obs_layout(self, name=""):
            return FieldMap()

        def mqtt_for(self, viewer=False):
            return self.broker_cfg

    store = SettingsStore(tmp_path / "settings.json")
    hub = Hub()
    app = App(store, ROOT / "tiles", ROOT / "static", settings=_VehicleSettings(tmp_path), root=ROOT)
    app.hub = hub
    monkeypatch.setattr("data.radar.feed.RadarFeed.start", lambda self: None)
    monkeypatch.setattr("data.radar.feed.RadarFeed.fetch_now", lambda self: None)
    monkeypatch.setattr("data.hazards.feed.HazardFeed.start", lambda self: None)
    monkeypatch.setattr("data.hazards.feed.HazardFeed.fetch_now", lambda self: None)

    started_gps = []
    stopped_gps = []
    monkeypatch.setattr("data.ingest.gps_reader.GPSFeed.start",
                        lambda self: started_gps.append((self._vehicle_id, self._baud)))
    monkeypatch.setattr("data.ingest.gps_reader.GPSFeed.stop",
                        lambda self: stopped_gps.append(self._vehicle_id))
    monkeypatch.setattr("network.broker.BrokerClient.connect_to_broker", lambda self, cfg: None)

    published = []
    monkeypatch.setattr("network.broker.BrokerClient.publish",
                        lambda self, topic, payload, **kw: published.append((topic, json.loads(payload))))

    assert app.keep_running() is False
    res = app.commands.run("launch_start", {"request": {
        "mode": "vehicle", "vehicle_id": "probe1", "vehicle_icon": "mesonet",
    }})
    assert res == {"launched": True, "mode": "vehicle"}
    assert started_gps == [("probe1", 4800)]
    assert app.keep_running() is True
    assert hub.client_count == 0
    assert _status(hub, "status_gps") == ["● NO GPS FIX", "error"]
    assert _status(hub, "status_broker")[0] == "● MQTT OFFLINE"

    # Broker status lifecycle clears MQTT error messages when reconnected
    rt = app.runtime
    rt.broker.connect_failed.emit("connection refused")
    assert _status(hub, "status_broker")[1] == "error"
    assert _status(hub, "status_message").startswith("MQTT:")
    rt.broker.connected.emit()
    assert _status(hub, "status_broker")[0] == "● MQTT OK"
    assert _status(hub, "status_message") == ""

    # Local GPS fix updates badge + publishes to MQTT with launch icon even with 0 browser tabs
    now = datetime.now(timezone.utc)
    rt._gps_reader.obs_ready.emit(Observation(vehicle_id="probe1", timestamp=now, lat=35.2, lon=-97.4))
    assert _status(hub, "status_gps") == ["● GPS OK", "ok"]
    assert len(published) == 1
    assert published[0][0] == "storm/vehicles/probe1"
    assert published[0][1]["icon_type"] == "mesonet"

    # Remote echo for own_id is ignored in VEHICLE mode
    before = rt.live_vehicles.vehicles["probe1"].lat
    rt._vehicle_sync.vehicle_received.emit(Observation(vehicle_id="probe1", timestamp=now, lat=99.0, lon=0.0))
    assert rt.live_vehicles.vehicles["probe1"].lat == before

    # Track A: switching via launch_reset with data_dir starts ObsFileFeed instead of GPSFeed
    assert app.commands.run("launch_reset", {}) is True
    assert stopped_gps == ["probe1"]
    assert app.keep_running() is False
    started_obs = []
    stopped_obs = []
    monkeypatch.setattr("data.ingest.obs_file_watcher.ObsFileFeed.start",
                        lambda self: started_obs.append((str(self._tail._data_dir), self._tail._vehicle_id)))
    monkeypatch.setattr("data.ingest.obs_file_watcher.ObsFileFeed.stop",
                        lambda self: stopped_obs.append(True))

    logger_dir = tmp_path / "logger"
    logger_dir.mkdir()
    assert app.commands.run("launch_start", {"request": {
        "mode": "vehicle", "vehicle_id": "probe2", "vehicle_icon": "drone",
        "data_dir": str(logger_dir), "obs_layout": "custom",
    }}) == {"launched": True, "mode": "vehicle"}
    assert started_obs == [(str(logger_dir), "probe2")]

    # launcher.watch stays alive with 0 tabs in VEHICLE mode until quit command
    import threading

    class _Srv:
        def __init__(self):
            self.stopped = threading.Event()

        def shutdown(self):
            self.stopped.set()

    srv = _Srv()
    watch(app, hub, srv, grace_s=0.05, keep_running=app.keep_running, poll_s=0.02)
    assert not srv.stopped.wait(0.15)
    app.commands.run("quit", {})
    assert srv.stopped.wait(2)
    app.stop()
    assert stopped_obs == [True]


def test_live_pickers_and_satellite_scrub(tmp_path, monkeypatch):
    from data.fetchers.satellite_fetcher import SatFrame
    from data.stations.sounding_stations import STATIONS

    app, hub = _make_app(tmp_path)
    for target in ("data.radar.feed.RadarFeed.start", "data.radar.feed.RadarFeed.fetch_now",
                   "data.hazards.feed.HazardFeed.start", "data.hazards.feed.HazardFeed.fetch_now",
                   "data.fetchers.satellite_fetcher.SatelliteFeed.start",
                   "data.fetchers.satellite_fetcher.SatelliteFeed.fetch_history"):
        monkeypatch.setattr(target, lambda *_: None)

    app.commands.run("launch_start", {"request": {"mode": "viewer"}})
    try:
        rt = app.runtime
        assert app.commands.run("radar", {"action": "stations", "value": True})
        app.commands.run("bridge", {"slot": "on_radar_station_click", "args": ["KFWS"]})
        assert rt.radar.site == "KFWS"
        assert not _status(hub, "radar_state")["stations"]

        assert app.commands.run("sounding", {"action": "activate", "value": "obs"})
        message = json.loads(hub._state["sounding:stations"])
        assert message["fn"] == "stormSetSoundingStations"
        feature = json.loads(message["args"][0])["features"][0]
        sid = feature["properties"]["id"]
        station = STATIONS[sid]
        calls = []
        monkeypatch.setattr(rt.sounding._obs, "fetch", lambda *args: calls.append(args))
        app.commands.run("bridge", {"slot": "on_obs_station_click", "args": [
            sid, station["name"], station["lat"], station["lon"], station["elev"],
        ]})
        assert calls == [(sid, station["name"], station["lat"], station["lon"], station["elev"])]
        app.commands.run("sounding", {"action": "deactivate"})
        assert json.loads(hub._state["sounding:stations"])["fn"] == "stormClearSoundingStations"

        rt.radar.set_enabled(True)
        app.commands.run("satellite", {"action": "mode", "value": "conus"})
        frames = [SatFrame(T0 + timedelta(minutes=i), b"", []) for i in (0, 5, 10)]
        rt.satellite.feed.frames_updated.emit("conus", frames)
        past = int(T0.timestamp() * 1000)
        app.commands.run("timeline", {"action": "scrub", "value": past})
        assert _status(hub, "timeline")["frameTime"] == past
        assert json.loads(hub._state["sat:frame"])["args"] == [frames[0].time_iso, "vis"]

        radar_scans = [_scan(5), _scan(10)]
        rt.radar.cache[f"{rt.radar.site}/{rt.radar.product}"] = radar_scans
        rt.radar._set_size(len(radar_scans))
        app.commands.run("timeline", {"action": "scrub", "value": past + 300_000})
        assert json.loads(hub._state["sat:frame"])["args"] == [frames[1].time_iso, "vis"]
        app.commands.run("timeline", {"action": "live"})
        assert json.loads(hub._state["sat:frame"])["args"] == [frames[-1].time_iso, "vis"]
        assert app.commands.run("satellite", {"action": "band", "value": "ir"})
        assert _status(hub, "satellite_state")["band"] == "ir"
        assert not rt.satellite.frames()
        assert json.loads(hub._state["sat:frame"])["fn"] == "stormClearSatelliteFrame"
        ir_frame = SatFrame(T0 + timedelta(minutes=10), b"", [], band="ir")
        rt.satellite.feed.frames_updated.emit("conus", [ir_frame])
        assert json.loads(hub._state["sat:frame"])["args"] == [ir_frame.time_iso, "ir"]
    finally:
        app.stop()


def test_local_meso_uses_aws_for_the_selected_sector_and_band(tmp_path, monkeypatch):
    from data.satellite import feed as aws

    app, hub = _make_app(tmp_path)
    for target in ("data.radar.feed.RadarFeed.start", "data.radar.feed.RadarFeed.fetch_now",
                   "data.hazards.feed.HazardFeed.start", "data.hazards.feed.HazardFeed.fetch_now",
                   "data.fetchers.satellite_fetcher.SatelliteFeed.start"):
        monkeypatch.setattr(target, lambda *_: None)

    def list_new(_feed, sector, band, now):
        requested.append((sector, band))
        return [aws.Scan(sector, band, now.replace(microsecond=0), f"{sector}-{band}")]

    requested = []
    bbox = [-104, 30, -90, 42]
    image = b"mock WebP"
    monkeypatch.setattr(aws.SatelliteFeed, "list_new", list_new)
    monkeypatch.setattr(aws, "render", lambda _scan: (image, bbox))

    app.commands.run("launch_start", {"request": {"mode": "viewer"}})
    try:
        rt = app.runtime
        feed = rt.satellite.feed
        monkeypatch.setattr(feed, "_spawn", lambda _key, worker: worker())

        assert app.commands.run("satellite", {"action": "mode", "value": "meso1"})
        assert app.commands.run("satellite", {"action": "band", "value": "ir"})
        old_reader = feed._aws_feed
        assert app.commands.run("satellite", {"action": "mode", "value": "meso2"})
        assert requested == [("meso1", "vis"), ("meso1", "ir"), ("meso2", "ir")]

        [frame] = rt.satellite.frames()
        feed._on_aws_frame(old_reader, "meso1", "ir", frame.timestamp + timedelta(minutes=1),
                           image, bbox)
        message = json.loads(hub._state["sat:frame"])
        assert message["fn"] == "stormSetSatelliteFrame"
        url, *bounds = message["args"]
        assert bounds == bbox
        path, token = url.split("?t=")
        assert path == "/satellite/frame.webp"
        assert token == f"meso2-ir-{frame.frame_id}"
        assert rt.get(path, lambda _: token)[:3] == (200, image, "image/webp")
        assert app.commands.run("satellite", {"action": "mode", "value": ""})
        feed._poll_meso()
        assert len(requested) == 3
    finally:
        app.stop()


def test_prev_locs_read_the_csv_and_skip_an_unreadable_one(tmp_path):
    csv = tmp_path / "locs.csv"
    csv.write_text("lat,lon,rank_abi,rank_aoi,rqi\n35.2,-97.4,2,,0.5\nbad,row,,,\n")
    [feature] = json.loads(_load_deploy_locs_geojson(str(csv)))["features"]
    assert feature["geometry"]["coordinates"] == [-97.4, 35.2]
    assert feature["properties"] == {"rank_abi": 2, "rank_aoi": None, "rqi": 0.5}
    assert _load_deploy_locs_geojson(str(tmp_path / "missing.csv")) is None
    assert _load_deploy_locs_geojson("") is None
