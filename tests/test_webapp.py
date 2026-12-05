"""The app server (webapp/): settings store, guard, commands, tiles, the server
that joins them, and the launcher's lock, instance file and grace period."""
import http.client
import json
import re
import sqlite3
import threading
import zlib
from pathlib import Path

import pytest

from session import state as session_state
from web import server
from web.hub import Hub
from webapp import launcher
from webapp.app import BRIDGE_SLOTS, App
from webapp.commands import CommandError, Commands
from webapp.guard import Guard
from webapp.store import SettingsStore
from webapp.tiles import Tiles

ROOT = Path(__file__).resolve().parents[1]


# --- settings store ------------------------------------------------------------

def test_the_store_keeps_what_it_is_given_across_restarts(tmp_path):
    path = tmp_path / "settings.json"
    store = SettingsStore(path)
    store.set("layers/order", ["radar", "hazards"])
    store.set("ui/scale", 1.25)
    assert SettingsStore(path).get("layers/order") == ["radar", "hazards"]
    store.remove("ui/scale")
    assert SettingsStore(path).get("ui/scale", "none") == "none"
    assert store.keys("layers/") == ["layers/order"]
    assert not list(tmp_path.glob("*.tmp"))


def test_a_value_json_cant_hold_is_refused_and_not_saved(tmp_path):
    store = SettingsStore(tmp_path / "settings.json")
    with pytest.raises(TypeError):
        store.set("bad", object())
    assert store.get("bad") is None


@pytest.mark.parametrize("text", ["{not json", "[1, 2]"])
def test_an_unreadable_file_is_kept_aside_and_the_store_starts_empty(tmp_path, text):
    path = tmp_path / "settings.json"
    path.write_text(text)
    store = SettingsStore(path)
    assert store.keys() == []
    assert (tmp_path / "settings.json.bad").read_text() == text
    store.set("a", 1)
    assert SettingsStore(path).get("a") == 1


def test_the_desktops_settings_are_copied_once_and_never_over_the_new_ones(tmp_path):
    store = SettingsStore(tmp_path / "settings.json")
    store.set("ui/scale", 2.0)
    assert store.copy_once(lambda: {"ui/scale": 1.0, "layers/order": ["radar"]}) == 1
    assert (store.get("ui/scale"), store.get("layers/order")) == (2.0, ["radar"])
    assert store.copy_once(lambda: {"more": 1}) == 0 and store.get("more") is None


def test_no_qt_means_nothing_to_copy_and_it_is_tried_again(tmp_path):
    store = SettingsStore(tmp_path / "settings.json")

    def no_qt():
        raise ImportError("PyQt6")
    assert store.copy_once(no_qt) == 0
    assert store.copy_once(lambda: {"a": 1}) == 1


def test_the_saved_session_is_the_same_in_either_store(tmp_path):
    store = SettingsStore(tmp_path / "settings.json")
    session_state.save("vehicle", {"radar": {"data": True}, "sfcoa": 1}, store)
    assert session_state.load("vehicle", store) == {"radar": {"data": True}, "contours": 1}
    assert session_state.load("archive", store) == {}
    session_state.clear("vehicle", store)
    assert session_state.load("vehicle", store) == {}
    store.set("session/monitor", "{not json")
    assert session_state.load("monitor", store) == {}


# --- commands --------------------------------------------------------------------

def test_only_registered_commands_run():
    commands = Commands()
    commands.register("add", lambda a, b=0: a + b)
    assert commands.handle(b'{"cmd": "add", "args": {"a": 1, "b": 2}}') == (
        200, b'{"ok":true,"result":3}')
    status, body = commands.handle(b'{"cmd": "rm", "args": {}}')
    assert status == 400 and "unknown command" in json.loads(body)["error"]
    status, body = commands.handle(b'{"cmd": "add", "args": {"c": 1}}')
    assert status == 400 and "bad arguments" in json.loads(body)["error"]


@pytest.mark.parametrize("body", [b"", b"[]", b"{}", b'{"cmd": 1}', b'{"cmd": "add", "args": [1]}'])
def test_a_malformed_command_is_a_400(body):
    commands = Commands()
    commands.register("add", lambda: 1)
    status, reply = commands.handle(body)
    assert status == 400 and json.loads(reply)["ok"] is False


def test_a_command_that_raises_says_so_without_the_trace():
    commands = Commands()

    def boom():
        raise RuntimeError("secret detail")

    def refuse():
        raise CommandError("not like that")
    commands.register("boom", boom)
    commands.register("refuse", refuse)
    status, body = commands.handle(b'{"cmd": "boom"}')
    assert status == 500 and b"secret detail" not in body
    assert commands.handle(b'{"cmd": "refuse"}')[0] == 400
    with pytest.raises(ValueError):
        commands.register("boom", boom)


# --- guard -----------------------------------------------------------------------

def _guard():
    guard = Guard("tok")
    guard.bind("127.0.0.1", 5000)
    return guard


def _ask(guard, method="GET", path="/", query=None, **headers):
    headers = {"Host": "127.0.0.1:5000", **{k.replace("_", "-"): v for k, v in headers.items()}}
    return guard.check(method, path, headers, lambda name: (query or {}).get(name, ""))


def test_the_page_needs_the_token_once_then_a_cookie():
    guard = _guard()
    assert _ask(guard).status == 403
    first = _ask(guard, query={"token": "tok"})
    assert first.status == 0 and "storm_token_5000=tok" in first.cookie
    assert "HttpOnly" in first.cookie and "SameSite=Strict" in first.cookie
    assert _ask(guard, Cookie="storm_token_5000=tok") is None
    assert _ask(guard, Cookie="storm_token_5000=nope").status == 403
    assert _ask(guard, Cookie="storm_token_4000=tok").status == 403     # another port's cookie
    assert _ask(guard, query={"token": "wrong"}).status == 403


def test_a_token_in_the_address_works_only_for_the_page():
    guard = _guard()
    assert _ask(guard, path="/events", query={"token": "tok"}).status == 403
    assert _ask(guard, path="/events", Cookie="storm_token_5000=tok") is None


def test_shipped_files_and_the_health_check_need_no_token():
    guard = _guard()
    for path in ("/static/maplibre-gl.js", "/web/viewer.js", "/healthz", "/favicon.ico"):
        assert _ask(guard, path=path) is None
    assert _ask(guard, path="/tiles/0/0/0.pbf").status == 403


def test_another_host_or_origin_is_refused_even_with_the_token():
    guard = _guard()
    jar = {"Cookie": "storm_token_5000=tok"}
    assert _ask(guard, Host="evil.example:5000", **jar).status == 403          # DNS rebinding
    assert _ask(guard, path="/healthz", Host="evil.example:5000").status == 403
    assert _ask(guard, Origin="http://evil.example", **jar).status == 403
    assert _ask(guard, Origin="http://127.0.0.1:5000", **jar) is None


def test_a_command_needs_the_token_header_json_and_this_origin():
    guard = _guard()
    ok = {"Content_Type": "application/json", "X_Storm_Token": "tok"}
    assert _ask(guard, "POST", "/cmd", **ok) is None
    assert _ask(guard, "POST", "/cmd", Cookie="storm_token_5000=tok",
                Content_Type="application/json").status == 403       # a cookie alone isn't enough
    assert _ask(guard, "POST", "/cmd", X_Storm_Token="tok", Content_Type="text/plain").status == 415
    assert _ask(guard, "POST", "/cmd", Origin="http://evil.example", **ok).status == 403
    assert _ask(guard, "POST", "/cmd", Sec_Fetch_Site="cross-site", **ok).status == 403
    assert _ask(guard, "POST", "/cmd", Sec_Fetch_Site="same-origin", **ok) is None


def test_every_guard_gets_its_own_token():
    assert Guard().token != Guard().token and len(Guard().token) >= 32


# --- tiles -----------------------------------------------------------------------

def _mbtiles(path, tiles):
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE tiles (zoom_level, tile_column, tile_row, tile_data)")
    conn.executemany("INSERT INTO tiles VALUES (?, ?, ?, ?)", tiles)
    conn.commit()
    conn.close()


@pytest.fixture
def tiles(tmp_path):
    gz = zlib.compressobj(wbits=31)
    pbf = gz.compress(b"vector") + gz.flush()
    # row 1 counts from the south: at zoom 1 that is y = 0
    _mbtiles(tmp_path / "storm.mbtiles", [(1, 0, 1, pbf)])
    _mbtiles(tmp_path / "storm_nlcd.mbtiles", [(2, 1, 3, b"PNG")])
    fonts = tmp_path / "static" / "fonts" / "Stack"
    fonts.mkdir(parents=True)
    (fonts / "0-255.pbf").write_bytes(b"glyphs")
    return Tiles(tmp_path, tmp_path / "static")


def test_the_base_map_comes_from_the_mbtiles_file_with_y_flipped(tiles):
    assert tiles.get("/tiles/1/0/0.pbf") == (200, b"vector", "application/x-protobuf", "public, max-age=300")
    # no tile there: an empty one, not an error, so the map skips it quietly
    assert tiles.get("/tiles/1/1/1.pbf")[:2] == (200, b"")


def test_an_image_tile_that_is_missing_is_a_404(tiles):
    assert tiles.get("/nlcdtiles/2/1/0.png")[:2] == (200, b"PNG")
    assert tiles.get("/nlcdtiles/2/0/0.png")[0] == 404
    assert tiles.get("/satellitetiles/2/0/0.jpg")[0] == 404          # no such file


def test_a_bad_tile_address_is_a_400(tiles):
    for path in ("/tiles/a/b/c.pbf", "/tiles/1/9/0.pbf", "/tiles/1/0.pbf", "/tiles/-1/0/0.pbf"):
        assert tiles.get(path)[0] == 400, path


def test_a_missing_tile_file_is_an_empty_base_map(tmp_path):
    assert Tiles(tmp_path, tmp_path).get("/tiles/0/0/0.pbf")[:2] == (200, b"")
    assert not (tmp_path / "storm.mbtiles").exists()                 # looking never creates one


def test_contour_tiles_are_served_under_their_key(tiles, tmp_path):
    _mbtiles(tmp_path / "contours.mbtiles", [(1, 0, 1, b"iso")])
    tiles.set_contour_tiles("run 1", str(tmp_path / "contours.mbtiles"))
    assert tiles.get("/contourtiles/run%201/1/0/0.pbf")[:2] == (200, b"iso")
    assert tiles.get("/contourtiles/other/1/0/0.pbf")[:2] == (200, b"")


def test_glyphs_stay_inside_the_fonts_folder(tiles):
    assert tiles.get("/fonts/Stack/0-255.pbf")[:2] == (200, b"glyphs")
    assert tiles.get("/fonts/Stack/256-511.pbf")[:2] == (200, b"")
    assert tiles.get("/fonts/../fonts/../../x.pbf")[0] == 404
    assert tiles.get("/fonts/Stack/0-255.txt")[0] == 404
    assert tiles.get("/nothing") is None


# --- the server --------------------------------------------------------------------

@pytest.fixture
def running(tmp_path):
    started = []

    def start(**kwargs):
        store = SettingsStore(tmp_path / "settings.json")
        app = App(store, tmp_path, ROOT / "static", token="tok", **kwargs)
        hub = Hub()
        app.hub = hub
        srv = server.make_server(hub, "127.0.0.1", 0, None, app=app)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        started.append((srv, app))
        return app, srv.server_address[1]
    yield start
    for srv, app in started:
        srv.shutdown()
        srv.server_close()
        app.stop()


def _http(port, method, path, body=None, **headers):
    headers.setdefault("Host", f"127.0.0.1:{port}")
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request(method, path, body=body, headers=headers)
    resp = conn.getresponse()
    data = resp.read()
    conn.close()
    return resp, data


def _cmd(port, cmd, args=None, **headers):
    body = json.dumps({"cmd": cmd, "args": args or {}})
    headers = {"Content-Type": "application/json", "X-Storm-Token": "tok", **headers}
    resp, data = _http(port, "POST", "/cmd", body, **headers)
    return resp.status, json.loads(data)


def test_the_page_is_served_after_the_token_becomes_a_cookie(running):
    _, port = running()
    assert _http(port, "GET", "/")[0].status == 403
    resp, _ = _http(port, "GET", "/?token=tok")
    assert resp.status == 302 and resp.getheader("Location") == "/"
    cookie = resp.getheader("Set-Cookie").split(";")[0]
    assert cookie == f"storm_token_{port}=tok"
    resp, body = _http(port, "GET", "/", Cookie=cookie)
    assert resp.status == 200
    # before a launch is chosen the page is the launch form, which carries the
    # token its commands send (the map page after it: tests/test_webapp_shell.py)
    assert b"/app/launch.js" in body
    assert b'"token":"tok"' in body


def test_the_demo_page_has_no_token():
    assert '"token": ""' in server.build_page("http://test.invalid").decode()


def test_assets_and_the_health_check_are_open_but_only_on_this_host(running):
    _, port = running()
    assert _http(port, "GET", "/static/maplibre-gl.js")[0].status == 200
    resp, body = _http(port, "GET", "/healthz")
    assert json.loads(body)["app"] == "storm" and json.loads(body)["clients"] == 0
    assert _http(port, "GET", "/healthz", Host="evil.example")[0].status == 403


def test_events_and_tiles_need_the_cookie(running):
    _, port = running()
    assert _http(port, "GET", "/events")[0].status == 403
    assert _http(port, "GET", "/tiles/0/0/0.pbf")[0].status == 403
    resp, body = _http(port, "GET", "/tiles/0/0/0.pbf", Cookie=f"storm_token_{port}=tok")
    assert (resp.status, body) == (200, b"")


def test_a_command_runs_with_the_token_and_not_without(running):
    _, port = running()
    assert _cmd(port, "ping") == (200, {"ok": True, "result": "pong"})
    resp, _ = _http(port, "POST", "/cmd", '{"cmd": "ping"}', **{"Content-Type": "application/json"})
    assert resp.status == 403
    resp, _ = _http(port, "POST", "/cmd", '{"cmd": "ping"}',
                    **{"Content-Type": "application/json", "X-Storm-Token": "tok",
                       "Origin": "http://evil.example"})
    assert resp.status == 403
    assert _http(port, "POST", "/events", "{}")[0].status == 405


def test_the_wrong_token_never_runs_a_command(running):
    app, port = running()
    seen = []
    app.commands.register("note", lambda: seen.append(1))
    resp, _ = _http(port, "POST", "/cmd", '{"cmd": "note"}',
                    **{"Content-Type": "application/json", "X-Storm-Token": "wrong"})
    assert resp.status == 403 and seen == []


def _post_with_length(port, length):
    """A command whose Content-Length is ``length`` ("" for none), sent without
    the body: the server answers from the headers, before it reads any."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.putrequest("POST", "/cmd", skip_host=True)
    headers = {"Host": f"127.0.0.1:{port}", "Content-Type": "application/json", "X-Storm-Token": "tok"}
    if length != "":
        headers["Content-Length"] = str(length)
    for k, v in headers.items():
        conn.putheader(k, v)
    conn.endheaders()
    status = conn.getresponse().status
    conn.close()
    return status


def test_a_command_body_has_a_limit_and_a_length(running):
    _, port = running()
    assert _post_with_length(port, 2 << 20) == 413
    assert _post_with_length(port, "") == 411


def test_settings_and_the_saved_session_go_through_the_store(running, tmp_path):
    _, port = running()
    assert _cmd(port, "settings_set", {"key": "ui/scale", "value": 1.25})[1]["ok"]
    assert _cmd(port, "settings_get", {"key": "ui/scale"})[1]["result"] == 1.25
    assert SettingsStore(tmp_path / "settings.json").get("ui/scale") == 1.25
    assert _cmd(port, "settings_get", {"key": "nope", "default": 7})[1]["result"] == 7
    _cmd(port, "settings_remove", {"key": "ui/scale"})
    assert _cmd(port, "settings_get", {"key": "ui/scale"})[1]["result"] is None
    assert _cmd(port, "settings_set", {"key": "", "value": 1})[0] == 400
    assert _cmd(port, "settings_set", {"key": "k" * 500, "value": 1})[0] == 400
    _cmd(port, "session_save", {"mode": "monitor", "state": {"radar": {"site": "KTLX"}}})
    assert _cmd(port, "session_load", {"mode": "monitor"})[1]["result"] == {"radar": {"site": "KTLX"}}
    assert _cmd(port, "session_load", {"mode": "../../x"})[0] == 400
    assert _cmd(port, "session_save", {"mode": "monitor", "state": [1]})[0] == 400
    _cmd(port, "session_clear", {"mode": "monitor"})
    assert _cmd(port, "session_load", {"mode": "monitor"})[1]["result"] == {}


def test_the_maps_calls_reach_what_is_attached_to_the_slot(running):
    app, port = running()
    clicks = []
    app.on_slot("on_map_click", lambda lat, lon: clicks.append((lat, lon)))
    assert _cmd(port, "bridge", {"slot": "on_map_click", "args": [35.2, -97.4]})[0] == 200
    assert clicks == [(35.2, -97.4)]
    assert _cmd(port, "bridge", {"slot": "on_user_drag", "args": []})[0] == 200     # nothing attached
    assert _cmd(port, "bridge", {"slot": "on_nothing", "args": []})[0] == 400
    assert _cmd(port, "bridge", {"slot": "on_map_click", "args": "x"})[0] == 400
    with pytest.raises(ValueError):
        app.on_slot("on_nothing", print)


def test_a_slot_that_raises_does_not_fail_the_page(running):
    app, port = running()
    app.on_slot("on_user_drag", lambda: 1 / 0)
    assert _cmd(port, "bridge", {"slot": "on_user_drag", "args": []})[0] == 200


def test_quit_is_a_command(running):
    app, port = running()
    assert not app.quit_requested
    _cmd(port, "quit")
    assert app.quit_requested


def test_the_bridge_slots_match_the_shim():
    shim = (ROOT / "web" / "static" / "shim.js").read_text(encoding="utf-8")
    noop = set(re.findall(r'"(on_\w+)"', shim.split("var bridge = {}")[0]))
    bound = set(re.findall(r"bridge\.(on_\w+)\s*=", shim))
    assert noop | bound >= BRIDGE_SLOTS


def test_the_shim_sends_slots_to_the_server_only_when_it_has_a_token():
    shim = (ROOT / "web" / "static" / "shim.js").read_text(encoding="utf-8")
    assert "window.STORM_WEB.token" in shim and "cmd: cmd" in shim and "X-Storm-Token" in shim
    # the hosted demo has no token, so none of this runs there
    assert shim.index("if (token)") > shim.index("NOOP_SLOTS")


# --- launcher --------------------------------------------------------------------

def test_a_second_lock_on_the_same_file_is_refused_until_the_first_lets_go(tmp_path):
    first = launcher.InstanceLock(tmp_path / "storm.lock")
    second = launcher.InstanceLock(tmp_path / "storm.lock")
    assert first.acquire()
    assert not second.acquire()
    first.release()
    assert second.acquire()
    second.release()


def test_the_instance_file_says_where_the_server_is_and_only_its_owner_reads_it(tmp_path):
    launcher.write_instance(tmp_path, 5123, "tok")
    found = launcher.read_instance(tmp_path)
    assert (found["port"], found["token"]) == (5123, "tok")
    assert (tmp_path / launcher.INSTANCE).stat().st_mode & 0o077 == 0
    launcher.remove_instance(tmp_path)
    assert launcher.read_instance(tmp_path) is None
    (tmp_path / launcher.INSTANCE).write_text("{not json")
    assert launcher.read_instance(tmp_path) is None


def _opener(opened):
    """Like webbrowser.open_new_tab: remembers the address, says it worked."""
    return lambda url: opened.append(url) or True


def test_a_second_launch_opens_a_tab_on_the_running_server(running, tmp_path):
    _, port = running()
    opened = []
    launcher.write_instance(tmp_path, port, "tok")      # the pid in it is this process's, as the server's is
    assert launcher.open_existing(tmp_path, _opener(opened), wait_s=0)
    assert opened == [f"http://127.0.0.1:{port}/?token=tok"]


def test_a_launch_finds_nothing_when_the_file_is_missing_or_stale(tmp_path):
    opened = []
    assert not launcher.open_existing(tmp_path, opened.append, wait_s=0)           # no file
    launcher.write_instance(tmp_path, 1, "tok")                                    # nobody there
    assert not launcher.open_existing(tmp_path, opened.append, wait_s=0)
    assert opened == []


def test_a_launch_waits_for_a_server_that_is_still_starting(running, tmp_path):
    _, port = running()
    opened = []
    threading.Timer(0.4, launcher.write_instance, (tmp_path, port, "tok")).start()
    assert launcher.open_existing(tmp_path, _opener(opened), wait_s=5)
    assert len(opened) == 1


class _Server:
    def __init__(self):
        self.stopped = threading.Event()

    def shutdown(self):
        self.stopped.set()


class _Hub:
    client_count = 0


def _app(tmp_path):
    return App(SettingsStore(tmp_path / "s.json"), tmp_path, tmp_path)


def _watched(app, hub, **kwargs):
    srv = _Server()
    launcher.watch(app, hub, srv, poll_s=0.02, **kwargs)
    return srv


def test_the_server_stops_a_grace_after_the_last_tab_closes(tmp_path):
    srv = _watched(_app(tmp_path), _Hub(), grace_s=0.2)
    assert srv.stopped.wait(2)


def test_a_tab_open_holds_it_up_and_closing_it_starts_the_wait(tmp_path):
    hub = _Hub()
    hub.client_count = 1
    srv = _watched(_app(tmp_path), hub, grace_s=0.1)
    assert not srv.stopped.wait(0.4)
    hub.client_count = 0
    assert srv.stopped.wait(2)


def test_vehicle_mode_keeps_it_running_with_no_tab_until_quit(tmp_path):
    app = _app(tmp_path)
    srv = _watched(app, _Hub(), grace_s=0.1, keep_running=lambda: True)
    assert not srv.stopped.wait(0.4)
    app.request_quit()
    assert srv.stopped.wait(2)


def test_the_shortcuts_run_the_launcher(tmp_path):
    from webapp import shortcuts
    app = shortcuts.mac_app(tmp_path)
    launch = app / "Contents" / "MacOS" / "launch"
    assert "-m webapp" in launch.read_text() and str(shortcuts.ROOT) in launch.read_text()
    assert launch.stat().st_mode & 0o100
    assert (app / "Contents" / "Resources" / "storm.icns").is_file()
    desktop = shortcuts.linux_desktop(tmp_path / "apps").read_text()
    assert "-m webapp" in desktop and "Terminal=false" in desktop


def test_export_desktop_settings_reads_qt_ini_and_plist(tmp_path, monkeypatch):
    import plistlib
    import sys
    from webapp.store import export_desktop_settings

    if sys.platform == "darwin":
        prefs = tmp_path / "Library" / "Preferences"
        prefs.mkdir(parents=True)
        with (prefs / "com.storm.STORM.plist").open("wb") as fh:
            plistlib.dump({"ui\\text_scale": 115, "layers/order": ["radar", "surface"], "bin": b"\x00"}, fh)
        got = export_desktop_settings(tmp_path)
        assert got == {"ui/text_scale": 115, "layers/order": ["radar", "surface"]}
    elif sys.platform != "win32":
        cfg = tmp_path / ".config" / "STORM"
        cfg.mkdir(parents=True)
        monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
        (cfg / "STORM.conf").write_text(
            "[General]\nflag=true\n[ui]\ntext_scale=115\n[layers]\norder=radar, surface\n",
            encoding="utf-8",
        )
        got = export_desktop_settings(tmp_path)
        assert got == {"flag": True, "ui/text_scale": 115, "layers/order": ["radar", "surface"]}


def test_hosted_app_commands_refused(tmp_path):
    store = SettingsStore(tmp_path / "settings.json")
    hosted_app = App(store, tmp_path, tmp_path, hosted=True)
    srv = server.make_server(Hub(), "127.0.0.1", 0, None, app=hosted_app)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        for cmd, args in (
            ("files_list", {}),
            ("case_preview", {"path": "x.storm"}),
            ("quit", {}),
            ("annotate", {"action": "add"}),
            ("launch_start", {"request": {"mode": "vehicle", "vehicle_id": "car1"}}),
        ):
            conn.request("POST", "/cmd", json.dumps({"cmd": cmd, "args": args}),
                         {"Content-Type": "application/json", "X-Storm-Token": hosted_app.guard.token})
            resp = conn.getresponse()
            body = json.loads(resp.read())
            assert resp.status == 400 and "hosted mode" in body["error"], (cmd, resp.status, body)
        status, body = hosted_app.post("/studio/upload", {}, b"123")
        assert status == 400 and b"hosted mode" in body
        conn.close()
    finally:
        srv.shutdown()
        srv.server_close()


def test_main_entry_runs_webapp_parser(monkeypatch):
    import main
    from webapp import __main__ as web_main

    parsed = []
    monkeypatch.setattr(web_main, "main", lambda argv=None: parsed.append(argv) or 0)
    assert main.main(["--no-browser", "--hosted", "--case", "demo.storm"]) == 0
    assert parsed == [["--no-browser", "--hosted", "--case", "demo.storm"]]
    args = web_main.build_parser().parse_args(["--case", "a.storm", "--hosted"])
    assert args.case == "a.storm" and args.hosted is True
