"""The browser viewer: hub, relay, server and the pieces shared with the Qt page."""
import http.client
import json
import re
import socket
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from core import live_vehicles as lv
from core.observation import Observation
from data.hazards.feed import HazardFeed
from web import relay, server
from web.hub import RESET, Hub

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 5, 6, 18, tzinfo=timezone.utc)


def _drain(client):
    out = []
    while not client.messages.empty():
        out.append(client.messages.get_nowait())
    return out


def _calls(messages):
    return [(m["fn"], m["args"]) if "fn" in m else m for m in map(json.loads, messages)]


# --- hub ---------------------------------------------------------------------

def test_a_new_browser_gets_a_reset_then_the_current_state():
    hub = Hub()
    hub.publish("stormAddVehicle", ["p1", 35, -97], key="vehicle:p1")
    hub.publish("stormSetSpcMdsGeoJSON", ["{}"], key="mds")
    hub.publish("stormAddVehicle", ["p1", 35.1, -97], key="vehicle:p1")        # replaces
    hub.publish("stormFlash", [1])                                              # no key: not kept
    client = hub.connect()
    assert _calls(_drain(client)) == [
        {"reset": True},
        ("stormAddVehicle", ["p1", 35.1, -97]),
        ("stormSetSpcMdsGeoJSON", ["{}"]),
    ]
    assert json.loads(RESET) == {"reset": True}


def test_what_is_published_reaches_every_connected_browser():
    hub = Hub()
    a, b = hub.connect(), hub.connect()
    _drain(a), _drain(b)
    hub.publish("stormAddVehicle", ["p1"], key="vehicle:p1")
    hub.disconnect(b)
    hub.publish("stormAddVehicle", ["p2"], key="vehicle:p2")
    assert _calls(_drain(a)) == [("stormAddVehicle", ["p1"]), ("stormAddVehicle", ["p2"])]
    assert _drain(b) == [hub.message("stormAddVehicle", ["p1"])]


def test_drop_forgets_the_key_and_sends_the_removal_once():
    hub = Hub()
    hub.publish("stormAddVehicle", ["p1"], key="vehicle:p1")
    client = hub.connect()
    _drain(client)
    hub.drop("vehicle:p1", "stormRemoveVehicle", ["p1"])
    hub.drop("vehicle:p1", "stormRemoveVehicle", ["p1"])
    assert _calls(_drain(client)) == [("stormRemoveVehicle", ["p1"])]
    assert _calls(_drain(hub.connect())) == [{"reset": True}]


def test_a_browser_that_cant_keep_up_is_dropped():
    hub = Hub(queue_size=3)
    slow, quick = hub.connect(), hub.connect()
    for i in range(20):
        hub.publish("stormFlash", [i])
        _drain(quick)
    assert slow.dropped and not quick.dropped
    assert hub.client_count == 1


def test_a_full_server_turns_browsers_away():
    hub = Hub(max_clients=1)
    first = hub.connect()
    assert hub.connect() is None
    hub.disconnect(first)
    assert hub.connect() is not None


# --- what the page may be told ------------------------------------------------

def test_the_page_allows_exactly_the_calls_the_server_makes():
    js = (ROOT / "web" / "static" / "viewer.js").read_text(encoding="utf-8")
    allowed = set(re.findall(r'"(storm\w+)"', re.search(r"var ALLOWED = \[(.*?)\];", js, re.S).group(1)))
    sent = {fn for fn, _ in relay.HAZARD_CALLS.values()} | {"stormAddVehicle", "stormRemoveVehicle"}
    sent |= {fn for pair in relay.ITEM_CALLS.values() for fn in pair} | {"stormSetScanSectors"}
    assert allowed == sent


def test_every_function_the_viewer_calls_is_in_the_map_page():
    page = (ROOT / "ui" / "map" / "map_template.html").read_text(encoding="utf-8")
    js = (ROOT / "web" / "static" / "viewer.js").read_text(encoding="utf-8")
    for name in set(re.findall(r'"(storm[A-Z]\w+)"', js)):
        assert f"window.{name} = function" in page, name


def test_the_shim_has_every_slot_of_the_qt_bridge():
    slots = set(re.findall(r"@pyqtSlot\([^)]*\)\n    def (on_\w+)", (ROOT / "ui" / "map" / "bridge.py").read_text(encoding="utf-8")))
    shim = (ROOT / "web" / "static" / "shim.js").read_text(encoding="utf-8")
    listed = set(re.findall(r'^\s+"(on_\w+)",?$', shim, re.M)) | set(re.findall(r"bridge\.(on_\w+) =", shim))
    assert len(slots) == 29 and listed == slots


# --- the page --------------------------------------------------------------------

def test_the_web_page_has_no_qt_in_it(tmp_path, monkeypatch):
    import sqlite3
    import ui.map.html as html
    path = tmp_path / "storm.mbtiles"                 # local tiles must not leak in
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE metadata (name TEXT, value TEXT)")
    conn.execute("CREATE TABLE tiles (zoom_level, tile_column, tile_row, tile_data)")
    conn.execute("INSERT INTO tiles VALUES (0, 0, 0, x'00')")
    conn.commit(), conn.close()
    monkeypatch.setattr(html, "TILES_PATH", str(path))
    page = server.build_page("https://example.org/demo/storm").decode()
    assert "qrc:" not in page and "storm://" not in page and "__STORM_" not in page
    assert f'url: "{html.ONLINE_TILEJSON}",' in page
    assert "https://example.org/demo/storm/static/maplibre-gl.js" in page
    assert page.index("shim.js") < page.index("viewer.js") < page.index("maplibre-gl.js") + 10_000
    assert "https://example.org/demo/storm/static/cwa_boundaries.geojson" in page
    assert page.count("https://example.org/demo/storm/plots/") == 1


def test_the_qt_page_is_unchanged():
    import ui.map.html as html
    page = html.build_map_html()
    assert '<script src="qrc:///qtwebchannel/qwebchannel.js"></script>' in page
    for url in ("storm://app/static/cwa_boundaries.geojson", "storm://app/plots/", "storm://app/radar/gl/"):
        assert url in page
    assert "__STORM_" not in page and "web/viewer" not in page


# --- relay -----------------------------------------------------------------------

def test_hazards_are_all_fetched_and_each_kept_for_new_browsers():
    hub, feed = Hub(), HazardFeed()
    relay.relay_hazards(feed, hub)
    assert feed.active_layers() == ["spc-cat", "spc-tor", "spc-wind", "spc-hail", "spc-prob",
                                    "spc-sig", "spc-watches", "spc-mds", "nws-warnings"]
    feed.spc_received.emit("c", "w", "h", "t", "p", "s")
    feed.nws_received.emit("n")
    feed.spc_watches_received.emit("a")
    feed.spc_mds_received.emit("m")
    feed.nws_received.emit("n2")
    got = _calls(_drain(hub.connect()))
    assert got == [{"reset": True},
                   ("stormSetSpcGeoJSON", ["c", "w", "h", "t", "p", "s"]),
                   ("stormSetNwsWarningsGeoJSON", ["n2"]),
                   ("stormSetSpcWatchesGeoJSON", ["a"]),
                   ("stormSetSpcMdsGeoJSON", ["m"])]


def _obs(vid="p1", minutes=0.0, lat=35.0, **kw):
    return Observation(vehicle_id=vid, timestamp=NOW - timedelta(minutes=minutes), lat=lat, lon=-97.0, **kw)


def test_vehicles_are_drawn_recolored_as_they_age_and_removed():
    hub = Hub()
    board = relay.VehicleBoard(hub, icon_for={"fofs": "mesonet"}.get)
    client = hub.connect()
    _drain(client)
    board.on_obs(_obs(icon_type="lidar"), NOW)
    board.on_obs(_obs("fofs"), NOW)
    board.tick(NOW + timedelta(seconds=30))                         # same tier: nothing new
    board.tick(NOW + timedelta(minutes=2))                          # fresh -> caution
    board.tick(NOW + timedelta(minutes=2, seconds=5))
    board.tick(NOW + timedelta(minutes=lv.HIDE_AFTER_MIN + 1))
    messages = _drain(client)
    got = [(m["fn"], m["args"]) for m in map(json.loads, messages) if "fn" in m]
    fn = lambda name: [a for f, a in got if f == name]
    assert fn("stormAddVehicle")[:2] == [
        ["p1", 35.0, -97.0, relay.AGE_COLORS[lv.FRESH], "lidar", "p1", False],
        ["fofs", 35.0, -97.0, relay.AGE_COLORS[lv.FRESH], "mesonet", "fofs", False]]
    assert [a[3] for a in fn("stormAddVehicle")[2:]] == [relay.AGE_COLORS[lv.CAUTION]] * 2
    assert sorted(a[0] for a in fn("stormRemoveVehicle")) == ["fofs", "p1"]
    assert _calls(_drain(hub.connect())) == [{"reset": True}]


def test_stale_and_positionless_observations_are_not_drawn():
    hub = Hub()
    board = relay.VehicleBoard(hub)
    client = hub.connect()
    _drain(client)
    board.on_obs(_obs(minutes=lv.HIDE_AFTER_MIN + 1), NOW)
    board.on_obs(_obs(lat=None), NOW)
    assert _drain(client) == []


# --- server ----------------------------------------------------------------------

@pytest.fixture
def running(monkeypatch):
    started = []

    def start(hub=None, public_url="http://test.invalid", heartbeat=None):
        if heartbeat:
            monkeypatch.setattr(server, "HEARTBEAT_S", heartbeat)
        hub = hub or Hub()
        srv = server.make_server(hub, "127.0.0.1", 0, public_url)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        started.append(srv)
        return hub, srv.server_address[1]
    yield start
    for srv in started:
        srv.shutdown()
        srv.server_close()


def _get(port, path, method="GET"):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request(method, path)
    resp = conn.getresponse()
    body = resp.read()
    conn.close()
    return resp, body


def test_the_server_serves_the_page_and_its_assets(running):
    _, port = running()
    resp, body = _get(port, "/")
    assert resp.status == 200 and resp.getheader("Content-Type").startswith("text/html")
    assert b"http://test.invalid/web/viewer.js" in body
    assert resp.getheader("X-Content-Type-Options") == "nosniff"
    resp, body = _get(port, "/static/maplibre-gl.js")
    assert (resp.status, resp.getheader("Content-Type")) == (200, "text/javascript") and len(body) > 100_000
    assert _get(port, "/web/viewer.js")[0].getheader("Content-Type") == "text/javascript"
    assert _get(port, "/static/fonts/Noto%20Sans%20Regular/0-255.pbf")[0].status == 200
    assert _get(port, "/static/maplibre-gl.js", "HEAD")[1] == b""
    assert _get(port, "/favicon.ico")[0].status == 204
    assert json.loads(_get(port, "/healthz")[1]) == {"clients": 0}


@pytest.mark.parametrize("path", [
    "/static/../config.py", "/static/%2e%2e/config.py", "/static/..%2fconfig.py", "/web/../hub.py",
    "/static/", "/static/fonts", "/nothing", "/static//etc/passwd", "/events/../config.py",
])
def test_nothing_outside_the_asset_folders_is_served(running, path):
    _, port = running()
    resp, body = _get(port, path)
    assert resp.status == 404 and b"import" not in body


def test_requests_may_come_with_the_proxys_path_or_without(running):
    _, port = running(public_url="https://example.org/demo/storm/")
    assert b"https://example.org/demo/storm/web/viewer.js" in _get(port, "/")[1]
    for prefix in ("", "/demo/storm"):
        assert _get(port, prefix + "/static/maplibre-gl.css")[0].status == 200
        assert _get(port, prefix + "/healthz")[0].status == 200
    assert _get(port, "/demo/storm")[0].status == 200


def _event(stream):
    lines = []
    while True:
        line = stream.readline().decode().rstrip("\n")
        if not line and lines:
            return "\n".join(lines)
        lines.append(line) if line else None


def _open_events(port):
    """A raw connection to /events: (socket, stream positioned after the headers, headers)."""
    sock = socket.create_connection(("127.0.0.1", port), timeout=5)
    sock.sendall(b"GET /events HTTP/1.1\r\nHost: x\r\n\r\n")
    stream = sock.makefile("rb")
    head = []
    while (line := stream.readline().rstrip(b"\r\n")):
        head.append(line.decode())
    return sock, stream, head


def test_events_stream_the_state_and_what_comes_after(running):
    hub, port = running(heartbeat=0.2)
    hub.publish("stormAddVehicle", ["p1"], key="vehicle:p1")
    sock, stream, head = _open_events(port)
    assert " 200 " in head[0] and "Content-Type: text/event-stream" in head
    assert _event(stream) == "data: " + RESET
    assert _event(stream) == "data: " + hub.message("stormAddVehicle", ["p1"])
    assert _event(stream) == ": keep-alive"
    hub.publish("stormAddVehicle", ["p2"], key="vehicle:p2")
    assert json.loads(_event(stream)[6:])["args"] == ["p2"]
    assert hub.client_count == 1
    sock.shutdown(socket.SHUT_RDWR)                       # the browser goes away
    sock.close()
    for _ in range(50):                                   # the handler notices at its next write
        if hub.client_count == 0:
            break
        threading.Event().wait(0.1)
    assert hub.client_count == 0


def test_a_full_server_answers_503(running):
    hub, port = running(hub=Hub(max_clients=1))
    sock, _, head = _open_events(port)
    assert " 200 " in head[0]
    assert _get(port, "/events")[0].status == 503
    sock.close()


# --- map controls ----------------------------------------------------------------

def test_scan_sectors_are_sent_together_and_expire():
    from core.scan_sector import ScanSector
    hub = Hub()
    client = hub.connect()
    board = relay.ItemBoard(hub, 8)
    now = datetime(2026, 5, 17, 21, tzinfo=timezone.utc)
    sector = lambda vid, active=True: ScanSector(vid, active, "circle", 40.0, -98.0, range_m=5000.0)
    vehicles = lambda: [[f["properties"]["vehicle_id"] for f in json.loads(args[0])["features"]]
                        for fn, args in _calls(_drain(client)) if fn == "stormSetScanSectors"]
    _drain(client)
    board.on_scan(sector("a"), now)
    board.on_scan(sector("b"), now)
    assert vehicles() == [["a"], ["a", "b"]]
    board.on_scan(sector("a", active=False), now)
    assert vehicles() == [["b"]]
    board.on_scan(sector("never-seen", active=False), now)
    assert vehicles() == []
    board.tick(now + timedelta(days=1))                   # the daily reset
    assert vehicles() == [[]]


def test_the_viewers_keys_are_the_desktops():
    from ui import shortcuts
    js = (ROOT / "web" / "static" / "viewer.js").read_text(encoding="utf-8")
    table = re.search(r"var KEYS = \[\n(.*?)\n  \];", js, re.S).group(1)
    listed = re.findall(r'\["([^"]+)", "(\w+)", "([^"]+)", "([^"]+)"\]', table)
    desktop = {s.action: (s.group, s.keys[0], s.label) for s in shortcuts.for_mode(shortcuts.LIVE)}
    assert len(listed) == 11
    for group, action, key, label in listed:
        assert desktop[action] == (group, key, label), action


def test_the_layers_pill_lists_the_desktops_layers():
    from ui import layer_order
    from web.server import page_layers
    page = (ROOT / "ui" / "map" / "map_template.html").read_text(encoding="utf-8")
    sent = page_layers()
    assert [key for key, _, _ in sent["order"]] == layer_order.DEFAULT_LAYERS
    radar = next(ids for key, _, ids in sent["order"] if key == "radar")
    assert "radar-gl" in radar and "var RADAR_GL_LYR = 'radar-gl'" in page
    assert "radar-gl" not in layer_order.MAPLIBRE_LAYERS["radar"]


def test_a_layer_added_since_an_order_was_saved_goes_above_the_one_under_it():
    from ui import layer_order
    saved = [k for k in layer_order.DEFAULT_LAYERS if k != "lidar"]
    saved.remove("radar")
    saved.append("radar")                       # radar moved to the top
    merged = layer_order.merge_saved(saved, layer_order.DEFAULT_LAYERS)
    assert merged[-2:] == ["radar", "lidar"]


def test_text_size_scales_only_font_sizes():
    from web.server import _FONT_PX, WEB_STATIC, stylesheet
    css = stylesheet(WEB_STATIC / "viewer.css").decode()
    assert "font-size: calc(11px * var(--text-scale, 1));" in css
    assert 'font: 500 calc(11px * var(--text-scale, 1)) "Segoe UI"' in css
    assert not _FONT_PX.search(css)


# --- without Qt ------------------------------------------------------------------

def test_the_viewer_runs_without_qt():
    code = ("import sys; sys.modules['PyQt6'] = None\n"
            "import web.__main__, web.server, web.relay, web.hub, web.radar\n"
            "from web.hub import Hub\n"
            "from web.relay import VehicleBoard\n"
            "from web.server import build_page\n"
            "assert b'viewer.js' in build_page('http://x')\n")
    subprocess.run([sys.executable, "-c", code], cwd=ROOT, check=True)


def test_listening_on_all_interfaces_needs_a_public_url():
    done = subprocess.run([sys.executable, "-m", "web", "--host", "0.0.0.0"], cwd=ROOT,
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 2 and "--public-url is needed" in done.stderr


# --- looking like the desktop -------------------------------------------------

def test_the_stylesheet_takes_its_colors_from_the_desktop_palette(running):
    from ui import palette as P
    _, port = running()
    resp, body = _get(port, "/web/viewer.css")
    css = body.decode()
    assert resp.status == 200 and resp.getheader("Content-Type") == "text/css"
    assert "$" not in css and P.ACCENT in css and P.alpha(P.BG_PANEL, 0.95) in css


def test_the_page_carries_the_desktops_version_icon_and_legend():
    import config
    from ui.hazard_legend import PRODUCT_LEGENDS
    head = server.page_head("http://x")
    cfg = json.loads(re.search(r"window\.STORM_WEB = (.*);</script>", head).group(1))
    assert cfg["version"] == config.VERSION and "<path" in cfg["icons"]["hazards"]
    assert cfg["legend"]["spc-mds"] == [list(e) for e in PRODUCT_LEGENDS["spc-mds"]]


def test_phones_lay_the_page_out_at_their_own_width():
    assert 'name="viewport" content="width=device-width' in server.page_head("http://x")


def test_the_broker_state_reaches_browsers_without_the_reason():
    from core.events import Event
    class Client:
        connected, disconnected, connect_failed = Event(), Event(), Event()
    hub, client = Hub(), Client()
    relay.relay_broker(client, hub, configured=True)
    state = lambda: [m for m in map(json.loads, _drain(hub.connect())) if "broker" in m]
    assert state() == [{"broker": "offline"}]
    client.connected.emit()
    assert state() == [{"broker": "ok"}]
    client.connect_failed.emit("secret.host:8883 refused")
    assert state() == [{"broker": "offline"}]
    other = Hub()
    relay.relay_broker(Client(), other, configured=False)
    assert json.loads(_drain(other.connect())[1]) == {"broker": "none"}


# --- the vehicle panel ---------------------------------------------------------

def _panel(messages):
    return [m["vehicle"] for m in map(json.loads, messages) if "vehicle" in m]


def test_the_panel_is_told_what_the_desktop_would_show(monkeypatch):
    from core import units
    monkeypatch.setattr(units, "fahrenheit", lambda: True)
    hub = Hub()
    board = relay.VehicleBoard(hub)
    board.on_obs(_obs(temperature_c=30.0, wind_speed_ms=10.0, wind_dir_deg=195.0, pressure_mb=965.0), NOW)
    (got,) = _panel(_drain(hub.connect()))
    assert got == {"id": "p1", "type": "car", "tier": lv.FRESH, "color": relay.AGE_COLORS[lv.FRESH],
                   "age": "<1m", "lat": 35.0, "lon": -97.0, "time": "06 May 2026 1800 UTC",
                   "temp": "86°F", "dew": "--", "wind": "19kt @ 195°", "pres": "965.0mb",
                   "met": True}


def test_the_panels_age_moves_on_without_redrawing_the_marker_each_minute():
    hub = Hub()
    board = relay.VehicleBoard(hub)
    board.on_obs(_obs(), NOW)
    client = hub.connect()
    _drain(client)
    board.tick(NOW + timedelta(minutes=10))
    _drain(client)
    board.tick(NOW + timedelta(minutes=11))                     # same color, older
    messages = _drain(client)
    assert [v["age"] for v in _panel(messages)] == ["11m"]
    assert not any("stormAddVehicle" in m for m in messages)
    board.tick(NOW + timedelta(minutes=lv.HIDE_AFTER_MIN + 1))
    assert _calls(_drain(hub.connect())) == [{"reset": True}]    # gone from the panel too


def test_a_marker_changes_color_on_time_when_the_age_text_has_not():
    # "3m" reads the same from 2.5 to 3.5 minutes; the color changes at 3
    hub = Hub()
    board = relay.VehicleBoard(hub)
    board.on_obs(_obs(), NOW)
    board.tick(NOW + timedelta(minutes=2.9))
    client = hub.connect()
    _drain(client)
    board.tick(NOW + timedelta(minutes=3.1))
    messages = _drain(client)
    markers = [m["args"][3] for m in map(json.loads, messages) if m.get("fn") == "stormAddVehicle"]
    assert markers == [relay.AGE_COLORS[lv.AGING]]
    assert [(v["age"], v["tier"]) for v in _panel(messages)] == [("3m", lv.AGING)]


# --- shared items --------------------------------------------------------------

def _item_board():
    from core.annotation import Annotation
    from core.drawing import DrawingAnnotation
    from core.storm_cone import StormCone
    hub = Hub()
    a = Annotation.new("flooded", 35.0, -97.0, label="low water")
    d = DrawingAnnotation.new("dryline", [[35, -98], [36, -98]])
    c = StormCone("c1", 35.0, -97.0, heading=240, speed_kts=25, creator="x",
                  created_at=NOW - timedelta(minutes=4))
    return hub, relay.ItemBoard(hub, daily_reset_utc=8), a, d, c


def test_shared_items_are_sent_as_the_desktop_draws_them():
    hub, board, a, d, c = _item_board()
    board.on_annotation(a, NOW)
    board.on_drawing(d, NOW)
    board.on_cone(c, NOW)
    got = dict(c for c in _calls(_drain(hub.connect()))[1:] if isinstance(c, tuple))
    assert got["stormAddAnnotation"] == [a.id, 35.0, -97.0, "flooded", "low water"]
    assert got["stormAddDrawing"][0] == d.id and json.loads(got["stormAddDrawing"][1]) == d.to_dict()
    assert got["stormAddStormCone"][0] == "c1" and got["stormAddStormCone"][2:] == [35.0, -97.0]
    assert json.loads(got["stormAddStormCone"][1])["type"] == "FeatureCollection"


def test_a_deleted_item_leaves_the_map_and_isnt_sent_to_new_browsers():
    hub, board, a, _, _ = _item_board()
    board.on_annotation(a, NOW)
    client = hub.connect()
    _drain(client)
    board.remove("annotation", a.id)
    board.remove("annotation", a.id)
    assert _calls(_drain(client)) == [("stormRemoveAnnotation", [a.id])]
    assert _calls(_drain(hub.connect())) == [{"reset": True}]


def test_cones_last_an_hour_and_the_rest_until_the_daily_reset():
    hub, board, a, d, c = _item_board()                 # NOW is 18Z, the reset 08Z
    board.on_annotation(a, NOW)
    board.on_drawing(d, NOW)
    board.on_cone(c, NOW)
    client = hub.connect()
    _drain(client)
    board.tick(NOW + timedelta(minutes=55))
    assert _drain(client) == []
    board.tick(NOW + timedelta(minutes=56))
    assert _calls(_drain(client)) == [("stormRemoveStormCone", ["c1"])]
    board.tick(NOW + timedelta(hours=13, minutes=59))
    assert _drain(client) == []
    board.tick(NOW + timedelta(hours=14))
    assert sorted(f for f, _ in _calls(_drain(client))) == ["stormRemoveAnnotation", "stormRemoveDrawing"]
    board.on_cone(c, NOW + timedelta(hours=2))          # already too old
    assert _calls(_drain(hub.connect())) == [{"reset": True}]


def test_items_from_the_broker_reach_the_board():
    from network.annotation_sync import AnnotationSync
    from network.broker import BrokerClient
    from network.drawing_sync import DrawingSync
    from network.scan_sector_sync import ScanSectorSync
    from network.storm_cone_sync import StormConeSync
    hub, board, a, _, _ = _item_board()
    client = BrokerClient()
    board.listen(AnnotationSync(client, True), DrawingSync(client, True), StormConeSync(client, True),
                 ScanSectorSync(client, read_only=True))
    client.message_received.emit(f"storm/annotations/{a.id}", json.dumps(a.to_dict()).encode())
    assert [c[0] for c in _calls(_drain(hub.connect()))[1:] if isinstance(c, tuple)] == ["stormAddAnnotation"]
    client.message_received.emit(f"storm/annotations/{a.id}", b"")
    assert _calls(_drain(hub.connect())) == [{"reset": True}]


def _info(messages):
    return {m["item"]["kind"]: m["item"] for m in map(json.loads, messages) if "item" in m}


def test_a_click_is_told_what_the_desktops_dialog_shows():
    hub, board, a, d, c = _item_board()
    board.on_annotation(a, NOW)
    board.on_drawing(d, NOW)
    board.on_cone(c, NOW)
    got = _info(_drain(hub.connect()))
    assert (got["annotation"]["title"], got["annotation"]["fields"]) == ("Flooded Road", [["Note", "low water"]])
    assert got["annotation"]["place"] == "LAT 35.0000   LON -97.0000"
    assert (got["drawing"]["title"], got["drawing"]["fields"]) == ("Dryline", [])      # a front has no title
    assert got["cone"]["fields"] == [["Speed", "25 kts"], ["Heading", "240°"]]
    board.remove("annotation", a.id)
    assert "annotation" not in _info(_drain(hub.connect()))



def test_the_page_carries_what_it_says_about_itself(tmp_path):
    demo = server.load_about(server.ROOT / "web" / "demo" / "about-20260517.json")
    assert json.dumps(demo["title"]) in server.page_head("http://x", about=demo)
    assert '"about": null' in server.page_head("http://x")

    bad = tmp_path / "about.json"
    for text in ('{"title": "t"}', '{"title": "t", "intro": "i", "sections": [["h"]]}',
                 '{"title": "t", "intro": 1, "sections": []}', "[]"):
        bad.write_text(text, encoding="utf-8")
        with pytest.raises(ValueError):
            server.load_about(bad)
