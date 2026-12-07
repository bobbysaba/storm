"""The browser shell: the launch form's rules, the chrome's
config per mode, what it saves, the palette and the right-click menu, and the
two pages the server serves (launch, then map)."""
import base64
import hashlib
import http.client
import json
import logging
import threading
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from core import shortcut_table
from core.modes import ARCHIVE, MODES, MONITOR, VEHICLE, VIEWER
from session import launch as launching
from session.launch import Launch, LaunchRefused, LaunchSession
from web import server
from web.hub import Hub
from webapp import page, shell
from webapp.app import App
from webapp.guard import Guard
from webapp.shell import LogRing, Shell
from webapp.store import SettingsStore

ROOT = Path(__file__).resolve().parents[1]


def hashed(passphrase: str) -> str:
    salt = b"pepper"
    key = hashlib.pbkdf2_hmac("sha256", passphrase.encode(), salt, launching.PBKDF2_ITERATIONS)
    return f"{base64.b64encode(salt).decode()}:{base64.b64encode(key).decode()}"


class FakeSettings:
    """The parts of ``settings.SETTINGS`` the launch form and the shell read."""

    def __init__(self, tmp_path, broker=(), problems=(), sources=None, deployment="", unread=False):
        self.path = tmp_path / "storm.toml"
        self.found = True
        self.problems = tuple(problems)
        self.unread = unread
        self.map = SimpleNamespace(deployment_locations=deployment)
        self.obs_layouts = (("default", SimpleNamespace(label="")),
                            ("logger2", SimpleNamespace(label="Second logger")))
        self._broker = list(broker)
        self._sources = sources or {}

    def sources_of(self, kind):
        return tuple(self._sources.get(kind, ()))

    def broker_problems(self, mode):
        return list(self._broker) if mode in (VEHICLE, MONITOR) else []


def obs_source(source_id="mesonet", short="MESO"):
    return SimpleNamespace(id=source_id, short=short, name=f"{short} network", icon="", kind="station_obs")


@pytest.fixture
def store(tmp_path):
    return SettingsStore(tmp_path / "settings.json")


# --- the shortcut table, without Qt -------------------------------------------------

def test_no_key_means_two_things_in_one_mode():
    shortcut_table.check_unique()
    for mode in (shortcut_table.LIVE, shortcut_table.ARCHIVE):
        keys = [shortcut_table.normalize(k) for s in shortcut_table.for_mode(mode) for k in s.keys]
        assert len(keys) == len(set(keys))


def test_two_spellings_of_a_key_are_one_key():
    assert shortcut_table.normalize("Ctrl+Shift+Z") == shortcut_table.normalize("shift+ctrl+z")
    assert shortcut_table.normalize("Escape") == shortcut_table.normalize("Esc")
    assert shortcut_table.normalize("Ctrl+K") != shortcut_table.normalize("K")


def test_a_clash_is_caught(monkeypatch):
    row = shortcut_table.Shortcut("also_radar", ("r",), "Also radar", "Layers")
    monkeypatch.setattr(shortcut_table, "SHORTCUTS", shortcut_table.SHORTCUTS + (row,))
    with pytest.raises(ValueError, match="bound to both"):
        shortcut_table.check_unique()


def test_the_shell_uses_the_shared_shortcut_table():
    assert shortcut_table.SHORTCUTS
    assert len(shortcut_table.for_mode("archive")) >= len(shortcut_table.for_mode("live"))
    assert shortcut_table.for_mode("live")


def test_the_text_sizes_include_default_scale():
    assert 100 in shell.TEXT_SCALES and all(isinstance(s, int) and s > 0 for s in shell.TEXT_SCALES)


# --- the launch form ------------------------------------------------------------------

def launcher(tmp_path, store, **kwargs):
    admin_hash = kwargs.pop("admin_hash", "")
    return LaunchSession(store, FakeSettings(tmp_path, **kwargs), admin_hash=admin_hash)


def test_the_form_starts_from_the_last_launch_and_archive_is_never_the_default(tmp_path, store):
    session = launcher(tmp_path, store, sources={"station_obs": [obs_source()]})
    first = session.form()
    assert first["mode"] == VEHICLE and first["vehicle_icon"] == "car" and first["satellite"] == ""
    assert first["obs_sources"] == [{"id": "mesonet", "short": "MESO", "name": "MESO network", "on": False}]
    assert first["obs_layout"] == "default" and len(first["obs_layouts"]) == 2
    session.submit({"mode": ARCHIVE, "archive_time": "2025-05-20T20:00:00", "layers": ["spc", "radar"],
                    "satellite": "conus", "obs": ["mesonet"], "radar_resolution": 768})
    again = session.form()
    assert again["mode"] == VIEWER
    assert again["layers"] == ["spc", "radar"] and again["satellite"] == "conus"
    assert again["obs_sources"][0]["on"] is True and again["radar_resolution"] == 768


def test_the_form_reads_what_the_desktop_saved(tmp_path, store):
    # QSettings gives strings and ints for what it stored
    for key, value in {"launch/vehicle_id": "car7", "launch/auto_nws": "true", "launch/mode": "monitor",
                       "launch/vehicle_icon": "nonsense", "launch/radar_resolution": "512"}.items():
        store.set(key, value)
    form = launcher(tmp_path, store).form()
    assert (form["vehicle_id"], form["layers"], form["mode"]) == ("car7", ["nws"], MONITOR)
    assert form["vehicle_icon"] == "car" and form["radar_resolution"] == 512


def test_the_form_says_what_is_wrong_with_the_settings_file(tmp_path, store):
    form = launcher(tmp_path, store, problems=["[mqtt] host is not text"], unread=True).form()
    assert form["problems"] == ["[mqtt] host is not text"] and form["settings_unread"] is True
    assert form["settings_file"] == "storm.toml"
    json.dumps(form)                           # all of it goes to the page


def test_a_mode_that_publishes_needs_a_broker_it_can_publish_to(tmp_path, store):
    session = launcher(tmp_path, store, broker=["no broker is set"])
    for mode in (VEHICLE, MONITOR):
        with pytest.raises(LaunchRefused) as refused:
            session.submit({"mode": mode, "vehicle_id": "car1"})
        assert refused.value.title == "No Broker Login" and "no broker is set" in refused.value.text
    assert session.submit({"mode": VIEWER}).mode == VIEWER
    assert session.submit({"mode": ARCHIVE, "archive_time": "2025-05-20T20:00"}).archive


def test_a_vehicle_needs_an_id(tmp_path, store):
    with pytest.raises(LaunchRefused) as refused:
        launcher(tmp_path, store).submit({"mode": VEHICLE, "vehicle_id": "   "})
    assert refused.value.field == "vehicle_id"


def test_only_a_vehicle_keeps_its_vehicle_settings(tmp_path, store):
    session = launcher(tmp_path, store)
    car = session.submit({"mode": VEHICLE, "vehicle_id": " car1 ", "data_dir": "/data", "vehicle_icon": "drone",
                          "obs_layout": "logger2"})
    assert (car.vehicle_id, car.data_dir, car.vehicle_icon, car.obs_layout) == ("car1", "/data", "drone", "logger2")
    viewer = session.submit({"mode": VIEWER, "vehicle_id": "car1", "data_dir": "/data", "vehicle_icon": "drone"})
    assert (viewer.vehicle_id, viewer.data_dir, viewer.vehicle_icon, viewer.obs_layout) == ("", "", "car", "")
    # what was typed is still the form's next start
    assert session.form()["vehicle_id"] == "car1" and session.form()["vehicle_icon"] == "drone"


def test_what_the_page_sends_is_checked(tmp_path, store):
    session = launcher(tmp_path, store, sources={"station_obs": [obs_source()]})
    launch = session.submit({"mode": VIEWER, "layers": ["spc", "bogus"], "satellite": "x", "obs": ["mesonet", "nope"],
                             "radar_resolution": 99, "vehicle_icon": "tank", "obs_layout": "gone"})
    assert launch.layers == {"spc"} and launch.satellite == "" and launch.obs == {"mesonet"}
    assert launch.radar_resolution == -1
    with pytest.raises(LaunchRefused):
        session.submit({"mode": "teleport"})


@pytest.mark.parametrize("text, expected", [
    ("2025-05-20T20:00:00", datetime(2025, 5, 20, 20, tzinfo=timezone.utc)),
    ("2025-05-20T20:00", datetime(2025, 5, 20, 20, tzinfo=timezone.utc)),
    ("2025-05-20T20:00:00Z", datetime(2025, 5, 20, 20, tzinfo=timezone.utc)),
    ("2025-05-20T15:00:00-05:00", datetime(2025, 5, 20, 20, tzinfo=timezone.utc)),
])
def test_the_archive_start_is_utc(text, expected):
    assert launching.parse_archive_start(text) == expected


def test_a_bad_archive_time_is_refused_with_its_field(tmp_path, store):
    with pytest.raises(LaunchRefused) as refused:
        launcher(tmp_path, store).submit({"mode": ARCHIVE, "archive_time": "last tuesday"})
    assert refused.value.field == "archive_time"
    assert launching.default_archive_start(datetime(2026, 12, 4, 9, 30, tzinfo=timezone.utc)) == \
        datetime(2026, 12, 3, 20, tzinfo=timezone.utc)


def test_admin_needs_the_passphrase_once_per_run(tmp_path, store):
    session = launcher(tmp_path, store, admin_hash=hashed("open sesame"))
    with pytest.raises(LaunchRefused) as refused:
        session.submit({"mode": VIEWER, "admin": True, "passphrase": "wrong"})
    assert (refused.value.title, refused.value.field) == ("Incorrect Admin Passphrase", "passphrase")
    assert session.submit({"mode": VIEWER, "admin": True, "passphrase": "open sesame"}).admin
    assert session.form()["admin_verified"] is True
    assert session.submit({"mode": VIEWER, "admin": True}).admin          # not asked again
    assert not session.submit({"mode": VIEWER}).admin


def test_admin_in_a_build_without_a_passphrase_is_refused(tmp_path, store):
    session = launcher(tmp_path, store, admin_hash="")
    assert session.form()["admin_configured"] is False
    with pytest.raises(LaunchRefused) as refused:
        session.submit({"mode": VIEWER, "admin": True, "passphrase": ""})
    assert refused.value.title == "Admin Passphrase Not Configured"


def test_a_malformed_stored_hash_never_matches():
    assert not launching.verify_passphrase("x", "not-a-hash")
    assert not launching.verify_passphrase("x", "!!:!!")
    assert launching.verify_passphrase("pw", hashed("pw"))


def test_the_vehicle_icons_are_drawn_for_the_page_in_the_buttons_color(tmp_path, store):
    icons = launcher(tmp_path, store).form()["icon_svgs"]
    assert set(icons) == set(launching.ICONS)
    assert all("{c}" not in svg and "currentColor" in svg for svg in icons.values())


# --- the toolbar and the chrome's config ------------------------------------------------

def keys(groups):
    return [[b["key"] for b in group] for group in groups]


def test_the_toolbar_is_the_desktops_for_each_mode(tmp_path):
    live = FakeSettings(tmp_path, deployment="locs.csv")
    assert keys(shell.toolbar(VIEWER, live)) == [
        ["radar", "satellite", "hazards", "surface"], ["sounding"], ["vehicles", "prev_locs", "annotate"], ["map"]]
    archive = keys(shell.toolbar(ARCHIVE, live))
    # TRACK is ARCHIVE's; no deployment locations, annotations or contours there
    assert archive == [["radar", "satellite", "hazards", "surface"], ["sounding", "track"], ["vehicles"], ["map"]]
    assert "prev_locs" not in keys(shell.toolbar(VEHICLE, FakeSettings(tmp_path)))[2]


def test_a_contours_source_gets_its_own_button_live_only(tmp_path):
    source = SimpleNamespace(short="SFCOA", name="Surface analysis", icon="contours", kind="contours")
    live = FakeSettings(tmp_path, sources={"contours": [source]})
    data = shell.toolbar(VIEWER, live)[0]
    assert data[-1] == {"key": "contours", "label": "SFCOA", "tip": "Show/hide Surface analysis",
                        "icon": "contours", "overflow": True}
    assert "contours" not in keys(shell.toolbar(ARCHIVE, live))[0]
    # an icon the toolbar doesn't have falls back rather than drawing nothing
    odd = SimpleNamespace(short="X", name="X", icon="nope", kind="contours")
    assert shell.toolbar(VIEWER, FakeSettings(tmp_path, sources={"contours": [odd]}))[0][-1]["icon"] == "contours"


def test_every_button_has_an_icon_the_page_can_draw(tmp_path, store):
    settings = FakeSettings(tmp_path, deployment="x", sources={"contours": [
        SimpleNamespace(short="C", name="C", icon="", kind="contours")]})
    for mode in MODES:
        config = Shell(store, settings, Launch(mode=mode), ROOT).config()
        assert all(b["icon"] in config["icons"] for group in config["toolbar"] for b in group)
        json.dumps(config)


def test_the_keys_shown_are_the_modes(tmp_path, store):
    live = Shell(store, FakeSettings(tmp_path), Launch(mode=VIEWER), ROOT).keys()
    archive = Shell(store, FakeSettings(tmp_path), Launch(mode=ARCHIVE), ROOT).keys()
    assert "loop" in {k["action"] for k in live} and "play" not in {k["action"] for k in live}
    assert "play" in {k["action"] for k in archive} and "loop" not in {k["action"] for k in archive}
    assert {k["action"]: k["types_text"] for k in live}["radar"] is True
    assert {k["action"]: k["types_text"] for k in live}["palette"] is False


def test_a_mode_the_launch_page_never_offers_is_refused(tmp_path, store):
    with pytest.raises(ValueError):
        Shell(store, FakeSettings(tmp_path), Launch(mode="teleport"), ROOT)


# --- what the shell saves ----------------------------------------------------------------

def make_shell(tmp_path, store, mode=VIEWER, **kwargs):
    return Shell(store, FakeSettings(tmp_path, **kwargs), Launch(mode=mode), tmp_path)


def test_text_size_is_one_of_the_desktops_and_survives_a_restart(tmp_path, store):
    s = make_shell(tmp_path, store)
    assert s.text_scale() == 100
    assert s.set_text_scale(130) == 130
    assert make_shell(tmp_path, SettingsStore(tmp_path / "settings.json")).text_scale() == 130
    for bad in (99, "130", None, 130.5):
        with pytest.raises(ValueError):
            s.set_text_scale(bad)
    store.set(shell.SCALE_KEY, "huge")
    assert s.text_scale() == 100               # an unreadable value is the default


def test_pins_are_drawers_the_toolbar_has(tmp_path, store):
    s = make_shell(tmp_path, store)
    assert s.set_pins(["radar", "hazards", "bogus", "radar"]) == ["hazards", "radar"]
    assert s.pins() == ["hazards", "radar"]
    assert s.set_pins(["route"]) == ["route"]           # a child drawer can be pinned too
    for bad in ("radar", [1], [""], ["x" * 41], None):
        with pytest.raises(ValueError):
            s.set_pins(bad)
    store.set(shell.PINS_KEY, "radar")
    assert s.pins() == []


def test_the_layer_order_keeps_new_layers_in_place(tmp_path, store):
    from ui.layer_order import DEFAULT_LAYERS
    s = make_shell(tmp_path, store)
    assert s.layer_order() == DEFAULT_LAYERS
    saved = s.set_layer_order(["radar", "nlcd", "unknown"])
    assert saved[0] == "radar" and "unknown" not in saved and sorted(saved) == sorted(DEFAULT_LAYERS)
    assert s.layer_order() == saved
    with pytest.raises(ValueError):
        s.set_layer_order("radar")


def test_reset_layout_forgets_pins_size_and_order(tmp_path, store):
    s = make_shell(tmp_path, store)
    s.set_pins(["radar"])
    s.set_text_scale(115)
    s.set_layer_order(["radar"])
    from ui.layer_order import DEFAULT_LAYERS
    assert s.reset_layout() == {"pins": [], "textScale": 100, "layerOrder": DEFAULT_LAYERS}
    assert (s.pins(), s.text_scale()) == ([], 100)
    # the desktop's own keys, so a copy of its settings is read as it is
    assert {shell.PINS_KEY, shell.SCALE_KEY, shell.ORDER_KEY} == {"ui/pinned_drawers_v2", "ui/text_scale",
                                                                  "layers/order"}


# --- the command palette ------------------------------------------------------------------

def test_the_palette_finds_a_drawer_and_runs_it_in_the_page(tmp_path, store):
    s = make_shell(tmp_path, store)
    found = s.palette_search("haz", opened=True)
    assert found[0]["id"] == "action:hazards" and found[0]["keys"] == "H"
    assert s.palette_run("action:hazards") == {"action": "hazards"}
    assert store.get(shell.RECENT_KEY) == ["action:hazards"]
    # what was just run leads when nothing is typed
    assert s.palette_search("", opened=True)[0]["id"] == "action:hazards"
    with pytest.raises(ValueError):
        s.palette_run("action:not-a-command")


def test_the_palette_offers_only_what_the_mode_has(tmp_path, store):
    live = {c["id"] for c in make_shell(tmp_path, store, VIEWER).palette_search("", opened=True)}
    archive = {c["id"] for c in make_shell(tmp_path, store, ARCHIVE).palette_search("", opened=True)}
    assert "action:track" not in live and "action:track" in archive
    assert "action:loop" in live and "action:loop" not in archive
    assert "action:escape" not in live                   # a key, not a command


def test_the_palette_ignores_an_absurd_query(tmp_path, store):
    assert make_shell(tmp_path, store).palette_search("x" * 10_000, opened=True) == []


# --- the right-click menu -------------------------------------------------------------------

def test_the_menu_is_what_the_point_offers_as_json(tmp_path, store):
    items = make_shell(tmp_path, store, VIEWER).context_menu(35.2, -97.4)
    actions = [i["action"] for i in items if i["action"]]
    assert "copy_latlon" in actions and "measure_from" in actions and "private_pin" in actions
    assert "route_to" not in actions                      # VIEWER doesn't route
    copy = next(i for i in items if i["action"] == "copy_latlon")
    assert copy == {"label": "Copy 35.20000, -97.40000", "action": "copy_latlon", "args": [35.2, -97.4],
                    "children": []}
    json.dumps(items)
    # nothing to place until the annotation tools are in the browser
    assert not any(i["label"] == "Place annotation" for i in items)
    assert "route_to" in [i["action"] for i in make_shell(tmp_path, store, MONITOR).context_menu(35, -97)]


@pytest.mark.parametrize("lat, lon", [(91, 0), (0, 181), ("35", -97), (True, 0), (None, 1)])
def test_the_menu_refuses_a_point_off_the_map(tmp_path, store, lat, lon):
    with pytest.raises(ValueError):
        make_shell(tmp_path, store).context_menu(lat, lon)


# --- logs -------------------------------------------------------------------------------------

def test_the_log_ring_hands_out_each_line_once():
    ring = LogRing(size=3)
    log = logging.getLogger("tests.shell")
    log.addHandler(ring)
    log.setLevel(logging.INFO)
    try:
        for i in range(2):
            log.info("line %d", i)
        count, lines = ring.since(0)
        assert count == 2 and ["line 0" in lines[0], "line 1" in lines[1]] == [True, True]
        log.info("line 2")
        assert ring.since(count)[1][0].endswith("line 2")
        for i in range(3, 8):
            log.info("line %d", i)
        count, lines = ring.since(0)               # a reader far behind gets what is kept
        assert count == 8 and len(lines) == 3 and lines[-1].endswith("line 7")
        assert ring.since(count) == (8, [])
    finally:
        log.removeHandler(ring)


def test_a_log_tail_says_what_is_missing(tmp_path):
    assert "does not exist" in shell.tail(tmp_path / "none.log")
    (tmp_path / "empty.log").write_text("")
    assert "is empty" in shell.tail(tmp_path / "empty.log")
    (tmp_path / "some.log").write_text("\n".join(f"l{i}" for i in range(100)))
    tail = shell.tail(tmp_path / "some.log", lines=3).splitlines()
    assert tail == ["l97", "l98", "l99"]
    assert "storm_fault" in Shell.tail_of(tmp_path / "missing")


# --- the pages and the server ---------------------------------------------------------------

@pytest.fixture
def running(tmp_path, monkeypatch):
    monkeypatch.setattr("data.radar.feed.RadarFeed.start", lambda self: None)
    monkeypatch.setattr("data.radar.feed.RadarFeed.fetch_now", lambda self: None)
    monkeypatch.setattr("data.hazards.feed.HazardFeed.start", lambda self: None)
    monkeypatch.setattr("data.hazards.feed.HazardFeed.fetch_now", lambda self: None)
    monkeypatch.setattr("archive.fetchers.mqtt_reader.ArchiveMQTTFeed.load", lambda self: None)
    monkeypatch.setattr("archive.fetchers.hazard_archive_fetcher.ArchiveHazardFeed.load_day_data", lambda self: None)
    monkeypatch.setattr("archive.fetchers.radar_archive_fetcher.ArchiveRadarFeed.load_index", lambda self: None)
    monkeypatch.setattr("archive.fetchers.radar_archive_fetcher.ArchiveRadarFeed.on_time_changed", lambda self, t: None)
    started = []

    def start(settings=None, **kwargs):
        kwargs.setdefault("probe", lambda: "ok")            # no real connection from a test
        app = App(SettingsStore(tmp_path / "settings.json"), tmp_path, ROOT / "static", token="tok",
                  settings=settings or FakeSettings(tmp_path), root=tmp_path, **kwargs)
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


def http_request(port, method, path, body=None, **headers):
    headers.setdefault("Host", f"127.0.0.1:{port}")
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request(method, path, body=body, headers=headers)
    resp = conn.getresponse()
    data = resp.read()
    conn.close()
    return resp, data


def cmd(port, name, args=None):
    resp, data = http_request(port, "POST", "/cmd", json.dumps({"cmd": name, "args": args or {}}),
                              **{"Content-Type": "application/json", "X-Storm-Token": "tok"})
    return resp.status, json.loads(data)


def get(port, path):
    return http_request(port, "GET", path, Cookie=f"storm_token_{port}=tok")


def test_the_launch_page_comes_first_and_the_map_after_a_launch(running):
    app, port = running()
    resp, body = get(port, "/")
    assert resp.status == 200 and b"/app/launch.js" in body and b"/app/shell.js" not in body
    assert cmd(port, "state") == (200, {"ok": True, "result": {"launched": False, "mode": None,
                                                                "version": cmd(port, "state")[1]["result"]["version"]}})
    status, reply = cmd(port, "launch_start", {"request": {"mode": "viewer"}})
    assert (status, reply["result"]) == (200, {"launched": True, "mode": "viewer"})
    resp, body = get(port, "/")
    page_text = body.decode()
    assert "/app/shell.js" in page_text and "/web/shim.js" in page_text and "/app/launch.js" not in page_text
    assert "/web/viewer.js" not in page_text                        # the hosted viewer's script isn't the app's
    assert "window.STORM_WEB" in page_text and '"token":"tok"' in page_text
    assert page_text.count("window.STORM_WEB") == 1
    assert cmd(port, "state")[1]["result"]["mode"] == "viewer"


def test_the_shell_config_in_the_page_is_the_modes(running):
    app, port = running()
    cmd(port, "launch_start", {"request": {"mode": "archive", "archive_time": "2025-05-20T20:00"}})
    text = get(port, "/")[1].decode()
    config = json.loads(text.split("window.STORM_WEB = ", 1)[1].split(";</script>", 1)[0])["shell"]
    assert config["mode"] == "archive" and config["archive"] is True
    assert "track" in [b["key"] for g in config["toolbar"] for b in g]


def test_a_config_cant_close_the_script_it_is_in():
    payload = "</script><b>"
    head = page.shell_head("http://x", "tok", {"note": payload})
    assert head.count("</script>") == page.shell_head("http://x", "tok", {}).count("</script>")
    assert payload not in head
    launch = page.launch_page(payload).decode()
    assert launch.count("</script>") == page.launch_page("tok").decode().count("</script>")
    assert payload not in launch


def test_a_refused_launch_is_an_answer_not_an_error(running, tmp_path):
    app, port = running(FakeSettings(tmp_path, broker=["no broker is set"]))
    status, reply = cmd(port, "launch_start", {"request": {"mode": "vehicle", "vehicle_id": "car1"}})
    assert status == 200 and reply["result"]["refused"]["title"] == "No Broker Login"
    assert app.launch is None and get(port, "/")[1].count(b"/app/launch.js") == 1
    assert cmd(port, "launch_start", {"request": "viewer"})[0] == 400


def test_a_second_launch_waits_for_a_reset(running):
    app, port = running()
    assert cmd(port, "launch_start", {"request": {"mode": "viewer"}})[1]["result"]["launched"]
    status, reply = cmd(port, "launch_start", {"request": {"mode": "monitor"}})
    assert status == 400 and "change mode" in reply["error"]
    assert cmd(port, "launch_reset") == (200, {"ok": True, "result": True})
    assert app.shell is None and b"/app/launch.js" in get(port, "/")[1]
    assert cmd(port, "launch_start", {"request": {"mode": "monitor"}})[1]["result"]["mode"] == "monitor"


def test_changing_archive_day_drops_retained_and_late_map_events(running, monkeypatch):
    monkeypatch.setattr("archive.fetchers.vehicle_obs_archive_fetcher.ArchiveVehicleObsFeed.load",
                        lambda self: None)
    app, port = running()

    def launch_day(day):
        status, reply = cmd(port, "launch_start", {
            "request": {"mode": "archive", "archive_time": f"2025-05-{day}T20:00"},
        })
        assert (status, reply["result"]) == (200, {"launched": True, "mode": "archive"})

    def replay():
        client = app.hub.connect()
        try:
            return [json.loads(client.messages.get_nowait()) for _ in range(client.messages.qsize())]
        finally:
            app.hub.disconnect(client)

    launch_day(20)
    old = app.runtime.hub
    old.publish("stormAddVehicle", ["old-truck"], key="veh:old-truck")
    old.publish("stormAddAnnotation", ["old-pin"], key="ann:old-pin")
    old.status("sounding_data", {"label": "old sounding"})
    first_day = replay()
    assert {"fn": "stormAddAnnotation", "args": ["old-pin"]} in first_day
    assert {"sounding_data": {"label": "old sounding"}} in first_day

    assert cmd(port, "launch_reset") == (200, {"ok": True, "result": True})
    launch_day(21)
    app.runtime.hub.publish("stormAddVehicle", ["new-truck"], key="veh:new-truck")
    old.publish("stormAddAnnotation", ["late-pin"], key="ann:late-pin")
    old.status("sounding_data", {"label": "late sounding"})
    old.drop("veh:new-truck", "stormRemoveVehicle", ["new-truck"])

    second_day = replay()
    assert all("sounding_data" not in msg for msg in second_day)
    calls = [msg for msg in second_day if msg.get("fn") in ("stormAddVehicle", "stormAddAnnotation")]
    assert calls == [{"fn": "stormAddVehicle", "args": ["new-truck"]}]


def test_a_mode_brings_back_its_last_view(running):
    app, port = running()
    store = app.store
    cmd(port, "launch_start", {"request": {"mode": "viewer"}})
    assert cmd(port, "drawers_open", {"keys": ["radar", "sounding", "hazards"]})[1]["ok"]
    assert cmd(port, "drawers_open", {"keys": "radar"})[0] == 400
    cmd(port, "satellite", {"action": "opacity", "value": 0.4})
    cmd(port, "launch_reset")
    saved = json.loads(store.get("session/viewer"))
    assert saved["drawers"] == ["radar", "hazards"]             # SOUNDING would start a click mode
    assert saved["satellite"]["opacity"] == 40 and "radar_site" in saved
    assert store.get("session/monitor") is None                 # each mode keeps its own

    cmd(port, "launch_start", {"request": {"mode": "viewer"}})
    assert app.shell.config()["openDrawers"] == ["radar", "hazards"]
    assert app.runtime.session_state()["satellite"]["opacity"] == 40


def test_the_shells_commands_wait_for_a_launch(running):
    app, port = running()
    for name, args in (("palette_search", {}), ("text_scale_set", {"percent": 115}), ("pins_set", {"keys": []}),
                       ("context_menu", {"lat": 35, "lon": -97}), ("debug_status", {}), ("error_log", {})):
        status, reply = cmd(port, name, args)
        assert status == 400 and "launch STORM first" in reply["error"], name
    cmd(port, "launch_start", {"request": {"mode": "viewer"}})
    assert cmd(port, "text_scale_set", {"percent": 115}) == (200, {"ok": True, "result": 115})
    status, reply = cmd(port, "text_scale_set", {"percent": 99})
    assert status == 400 and "text size" in reply["error"]
    assert cmd(port, "pins_set", {"keys": ["radar", "x"]})[1]["result"] == ["radar"]
    status, reply = cmd(port, "context_menu", {"lat": 999, "lon": 0})
    assert status == 400 and "off the map" in reply["error"]
    assert cmd(port, "palette_search", {"query": "radar", "opened": True})[1]["result"][0]["id"] == "action:radar"
    assert cmd(port, "palette_run", {"id": "action:radar"})[1]["result"] == {"action": "radar"}
    assert cmd(port, "layout_reset")[1]["result"]["textScale"] == 100


def test_the_palette_searches_and_runs_live_map_commands(running, tmp_path, monkeypatch):
    points = tmp_path / "deploy.csv"
    points.write_text("lat,lon,rank_abi\n35,-97,1\n")
    app, port = running(FakeSettings(tmp_path, deployment=str(points)))
    cmd(port, "launch_start", {"request": {"mode": "viewer"}})
    rt = app.runtime
    rt.live_vehicles.vehicles["test-truck"] = SimpleNamespace(lat=35, lon=-97)
    monkeypatch.setattr(rt, "_meso_available", {1: True, 2: False})
    calls = []
    for name in ("radar", "satellite", "hazards", "vehicles", "deploy_locs"):
        monkeypatch.setattr(rt, f"cmd_{name}", lambda *args, name=name: calls.append((name, *args)))

    def find(query):
        return {row["id"] for row in cmd(port, "palette_search", {"query": query, "opened": True})[1]["result"]}

    assert "satellite:meso2" not in find("meso2")
    assert "spc_product:prob" not in find("probability")
    for query, ident, expected in (
        ("KTLX", "site:KTLX", ("radar", "site", "KTLX")),
        ("N0U", "product:N0U", ("radar", "product", "N0U")),
        ("meso1", "satellite:meso1", ("satellite", "mode", "meso1")),
        ("infrared", "satellite_band:ir", ("satellite", "band", "ir")),
        ("day 8", "spc_day:8", ("hazards", "spc_day", 8)),
        ("tornado", "spc_product:tor", ("hazards", "spc_mode", "tor")),
        ("warnings", "hazard:nws", ("hazards", "nws", not rt.hazards.feed._nws_enabled)),
        ("center on test-truck", "vehicle_center:test-truck", ("vehicles", "focus", "test-truck")),
        ("follow test-truck", "vehicle_follow:test-truck", ("vehicles", "follow", "test-truck", True)),
        ("prev locs", "deploy:35.0000,-97.0000", ("deploy_locs", "visible", True)),
    ):
        assert ident in find(query)
        assert cmd(port, "palette_run", {"id": ident})[0] == 200
        assert calls[-1] == expected
    rt.live_vehicles.vehicles.pop("test-truck")
    assert cmd(port, "palette_run", {"id": "vehicle_follow:test-truck"})[0] == 400


def test_palette_place_search_is_explicit_and_works_only_online(running, monkeypatch):
    app, port = running()
    cmd(port, "launch_start", {"request": {"mode": "viewer"}})
    calls = []

    def search(query):
        calls.append(query)
        return [("Norman, Oklahoma", 35.2, -97.4)]

    monkeypatch.setattr("data.fetchers.routing_fetcher.search_places", search)
    cmd(port, "palette_search", {"query": "Norman"})
    assert cmd(port, "palette_places", {"query": "No"})[1]["result"] == []
    assert calls == []
    assert cmd(port, "palette_places", {"query": " Norman "})[1]["result"] == [
        {"title": "Norman, Oklahoma", "category": "Place", "location": [35.2, -97.4]},
    ]
    assert calls == ["Norman"]
    app.status.receive_net("none")
    assert cmd(port, "palette_places", {"query": "Norman"})[0] == 400
    assert calls == ["Norman"]


def test_the_archive_palette_respects_radar_and_satellite_availability(running, monkeypatch):
    app, port = running()
    status, _ = cmd(port, "launch_start", {"request": {"mode": "archive", "archive_time": "2025-05-20T20:00"}})
    assert status == 200
    rt = app.runtime
    monkeypatch.setattr(rt, "radar_sites", [
        {"site_id": "KOUN", "name": "Norman, OK", "lat": 35.236, "lon": -97.463},
        {"site_id": "KTLX", "name": "Oklahoma City, OK", "lat": 35.333, "lon": -97.278},
    ])
    monkeypatch.setattr(rt, "_radar_products_list", [{"code": "velocity", "label": "Velocity"}])
    monkeypatch.setattr(rt, "_sat_unavailable", "No imagery for this date")

    def find(query):
        return {row["id"] for row in cmd(port, "palette_search", {"query": query, "opened": True})[1]["result"]}

    assert "site:KOUN" not in find("KOUN")
    assert "site:KTLX" in find("KTLX")
    assert "product:velocity" in find("velocity")
    assert "satellite:conus" not in find("conus")
    assert "spc_day:8" in find("day 8")


def test_the_debug_panel_reads_status_and_new_log_lines(running):
    app, port = running()
    cmd(port, "launch_start", {"request": {"mode": "viewer"}})
    lines = cmd(port, "debug_status")[1]["result"]
    assert lines[0].startswith("STORM ") and "mode: viewer" in lines[1] and "pages open: 0" in lines[2]
    logging.getLogger("webapp.test").warning("something to read")
    first = cmd(port, "debug_log", {"after": 0})[1]["result"]
    assert any("something to read" in line for line in first["lines"])
    assert cmd(port, "debug_log", {"after": first["next"]})[1]["result"]["lines"] == []
    assert cmd(port, "debug_log", {"after": "0"})[0] == 400
    (app.root / shell.ERROR_LOG).write_text("one\ntwo\n")
    assert cmd(port, "error_log")[1]["result"] == "one\ntwo"
    assert "storm_fault" in cmd(port, "crash_log")[1]["result"]
    app.stop()
    logging.getLogger("webapp.test").warning("after the reset")
    assert app.shell is None


def test_a_launch_page_update_is_what_the_checker_reported(running):
    from core.events import Event
    checker = SimpleNamespace(check_done=Event(), pull_done=Event(), start_check=lambda: None,
                              start_pull=lambda: None)
    app, port = running(checker=checker)
    assert cmd(port, "update_state")[1]["result"]["visible"] is False
    checker.check_done.emit(3)
    state = cmd(port, "update_state")[1]["result"]
    assert state == {"text": "↑ UPDATE AVAILABLE", "level": "accent", "enabled": True, "visible": True}
    checker.check_done.emit(0)
    assert cmd(port, "update_state")[1]["result"]["visible"] is False


def test_a_restart_for_an_update_stops_the_server(running):
    app, _ = running()
    app._restart()
    assert app.restart_requested and app.quit_requested


# --- the shipped files ----------------------------------------------------------------------

def test_the_apps_files_are_open_and_their_colors_are_filled_in(running):
    app, port = running()
    resp, body = http_request(port, "GET", "/app/shell.css")
    assert resp.status == 200 and resp.getheader("Content-Type") == "text/css"
    text = body.decode()
    assert "$" not in text                                # every color token was replaced
    assert "var(--text-scale, 1)" in text                 # font sizes follow the text size
    resp, body = http_request(port, "GET", "/app/launch.js")
    assert resp.status == 200 and resp.getheader("Content-Type") == "text/javascript"
    assert http_request(port, "GET", "/app/nope.js")[0].status == 404
    assert http_request(port, "GET", "/app/../README.md")[0].status in (403, 404)
    assert http_request(port, "GET", "/app/shell.js", Host="evil.example")[0].status == 403


def test_the_guard_leaves_the_apps_files_open_and_nothing_else_of_it():
    guard = Guard("tok")
    guard.bind("127.0.0.1", 1234)
    assert guard.check("GET", "/app/shell.js", {"Host": "127.0.0.1:1234"}, lambda n: "") is None
    assert guard.check("GET", "/cmd", {"Host": "127.0.0.1:1234"}, lambda n: "").status == 403


def test_the_page_keeps_every_color_and_slot_the_scripts_use():
    """The scripts name ids and hooks the other files must have."""
    js = (ROOT / "webapp" / "static" / "shell.js").read_text(encoding="utf-8")
    shim = (ROOT / "web" / "static" / "shim.js").read_text(encoding="utf-8")
    # every page hook the shim calls on window.StormViewer exists on the shell's
    called = set(__import__("re").findall(r"window\.StormViewer\.(\w+)", shim))
    declared = set(__import__("re").findall(r'"(\w+)"', js.split("window.StormViewer = {}")[1].split("].forEach")[0]))
    assert called <= declared, called - declared
    css = (ROOT / "webapp" / "static" / "shell.css").read_text(encoding="utf-8")
    for ident in ("st-top", "st-toolbar", "st-status", "st-settings", "st-timeline", "st-palette", "st-keys", "st-menu"):
        assert f'"{ident}"' in js and f"#{ident}" in css, ident
