"""Tests for step 9: Video Studio, D9 muxer/upload, debug panel, perf log, and runtime flags."""
from __future__ import annotations

import base64
import http.client
import io
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest
from PIL import Image

import runtime_flags
from core import perf_log
from core.level2_radar_scan import Level2RadarScan
from web.hub import Hub
from web.server import make_server
from webapp import __main__ as web_main
from webapp import files as file_browser
from webapp.app import App
from webapp.commands import CommandError
from webapp.store import SettingsStore

import numpy as np

T0 = datetime(2025, 5, 20, 20, 0, tzinfo=timezone.utc)


class _FakeSettings:
    def __init__(self, tmp_path):
        self.path = tmp_path / "storm.toml"
        self.found = True
        self.problems = ()
        self.unread = False
        self.code_providers = ()
        self.obs_layouts = (("default", SimpleNamespace(label="")),)
        self.archive = SimpleNamespace(
            vehicle_history_dir="",
            vehicle_obs_dir="",
            recordings_dir="",
            vehicle_icon=lambda _vid: None,
        )
        self.map = SimpleNamespace(time_zones=("America/Chicago",), deployment_locations="")

    def sources_of(self, _kind):
        return ()

    def broker_problems(self, _mode=""):
        return ()


def _png_bytes(color=(255, 159, 28)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 36), color).save(buf, format="PNG")
    return buf.getvalue()


def _http_raw(port: int, method: str, path: str, body: bytes, **headers):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    all_headers = {"Host": f"127.0.0.1:{port}", **headers}
    conn.request(method, path, body=body, headers=all_headers)
    resp = conn.getresponse()
    data = resp.read()
    conn.close()
    return resp.status, data


def test_cli_debug_run_profiles_no_webgl_and_perf_log(tmp_path, monkeypatch):
    monkeypatch.setattr(perf_log, "SAMPLE_S", 0.05)
    monkeypatch.setattr("data.radar.feed.RadarFeed.start", lambda self: None)
    monkeypatch.setattr("data.radar.feed.RadarFeed.fetch_now", lambda self: None)
    monkeypatch.setattr("data.hazards.feed.HazardFeed.start", lambda self: None)
    monkeypatch.setattr("data.hazards.feed.HazardFeed.fetch_now", lambda self: None)
    app = None
    try:
        args = web_main.build_parser().parse_args([
            "--debug-run", "2", "--disable-radar", "--perf-log", "--no-webgl",
        ])
        debug = web_main.apply_cli_flags(args)
        assert debug is True
        assert runtime_flags.FLAGS.debug_run == 2
        assert runtime_flags.FLAGS.no_webgl is True
        assert runtime_flags.FLAGS.disable_radar is True

        p = web_main.start_perf_log(True, root=tmp_path, argv=["python", "-m", "webapp", "--perf-log"])
        assert p is not None and p.parent == tmp_path / "perf_logs"

        store = SettingsStore(tmp_path / "settings.json")
        app = App(store, tmp_path / "tiles", tmp_path / "static", token="tok",
                  settings=_FakeSettings(tmp_path), root=tmp_path, probe=lambda: "ok", debug=True)
        app.hub = Hub()
        app.commands.run("launch_start", {"request": {"mode": "viewer"}})
        cfg = app.shell.config()
        assert cfg["debugOpen"] is True and cfg["noWebgl"] is True and cfg["perfLog"] is True

        lines = app.commands.run("debug_status", {})
        joined = "\n".join(lines)
        assert "─── RUNTIME" in joined and "radar disabled by flag" in joined

        assert app.commands.run("perf_event", {"kind": "gpu", "renderer": "TestGPU"}) is True
        with pytest.raises(CommandError):
            app.commands.run("perf_event", {"kind": "forbidden"})

        # Switching no_webgl updates SettingsStore and LiveRuntime radar state
        assert app.commands.run("no_webgl_set", {"on": False}) is False
        assert store.get("map/no_webgl") is False
        assert json.loads(app.hub._state["status:radar_state"])["radar_state"]["gl"] is True
    finally:
        if app is not None:
            app.stop()
        import logging
        root_log = logging.getLogger()
        for h in list(root_log.handlers):
            if isinstance(h, web_main._PerfWarnHandler):
                root_log.removeHandler(h)
        perf_log.stop()
        runtime_flags.reset_flags()


def test_studio_lifecycle_files_pending_and_exports_with_upload_guard(tmp_path, monkeypatch):
    monkeypatch.setattr("archive.fetchers.mqtt_reader.ArchiveMQTTFeed.load", lambda self: None)
    monkeypatch.setattr("archive.fetchers.hazard_archive_fetcher.ArchiveHazardFeed.load_day_data", lambda self: None)
    monkeypatch.setattr("archive.fetchers.radar_archive_fetcher.ArchiveRadarFeed.load_index", lambda self: None)
    monkeypatch.setattr("archive.fetchers.radar_archive_fetcher.ArchiveRadarFeed.on_time_changed", lambda self, t: None)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "home"))
    (tmp_path / "home").mkdir()
    studio_root = tmp_path / "studio_projects"
    monkeypatch.setattr(file_browser, "STUDIO_ROOT", studio_root)

    store = SettingsStore(tmp_path / "settings.json")
    app = App(store, tmp_path / "tiles", tmp_path / "static", token="tok",
              settings=_FakeSettings(tmp_path), root=tmp_path, probe=lambda: "ok")
    app.hub = Hub()
    server = None
    try:
        app.commands.run("launch_start", {"request": {
            "mode": "archive", "session_date": "2025-05-20", "archive_time": "2025-05-20T20:00:00Z",
        }})
        rt = app.runtime

        # Mock radar scan readiness for studio_frame_pending & studio_data_line
        scan = Level2RadarScan(
            site="KTLX", product="REF", scan_time=T0, raw=np.full((360, 20), 40.0, dtype=np.float32),
            vmin=-32.0, vmax=90.0, units="dBZ", colormap="nws_ref",
            radar_lat=35.33, radar_lon=-97.28, azimuths_deg=np.arange(360, dtype=np.float32),
            first_gate_m=2125.0, gate_width_m=250.0, tilt_deg=0.5,
            available_tilts=[0.5], available_products=["reflectivity"], pyart_field="reflectivity",
        )
        if rt._radar_feed is not None:
            rt._radar_feed.shutdown()   # else its index fetch outlives the test
        rt._radar_feed = SimpleNamespace(
            station="KTLX", index_loading=False, _nearest_scan_before=lambda _t: T0,
            scan_times=lambda: [T0, T0 + timedelta(minutes=5)], shutdown=lambda: None,
        )
        rt._current_radar_scan = scan
        rt.radar_session.settled_scan = scan
        rt.radar_session.in_flight = False
        assert rt.studio_frame_pending() is None
        assert "KTLX" in rt.studio_data_line()

        # Open Studio & add two keyframes
        st = app.commands.run("studio", {"action": "open"})
        assert st["open"] is True
        thumb_b64 = base64.b64encode(_png_bytes()).decode("ascii")
        res1 = app.commands.run("studio", {
            "action": "add_keyframe",
            "view": {"lon": -97.5, "lat": 35.2, "zoom": 8.0, "bearing": 0.0, "pitch": 0.0},
            "thumb_png_b64": "data:image/png;base64," + thumb_b64,
        })
        assert res1["added"] is True
        turl = res1["state"]["keyframes"][0]["thumbUrl"]

        app.commands.run("studio", {"action": "prepare_frame", "time_iso": "2025-05-20T20:10:00Z"})
        res2 = app.commands.run("studio", {
            "action": "add_keyframe",
            "view": {"lon": -97.2, "lat": 35.5, "zoom": 9.0, "bearing": 15.0, "pitch": 0.0},
        })
        assert res2["added"] is True and len(res2["state"]["keyframes"]) == 2

        # Edit, undo, redo, save, and load project JSON
        edited = app.commands.run("studio", {"action": "edit_keyframe", "index": 0, "hold": 1.5, "easing": "ease-in"})
        assert edited["keyframes"][0]["hold"] == pytest.approx(1.5)
        undone = app.commands.run("studio", {"action": "undo"})
        assert undone["keyframes"][0]["hold"] == pytest.approx(0.0)
        redone = app.commands.run("studio", {"action": "redo"})
        assert redone["keyframes"][0]["hold"] == pytest.approx(1.5)

        saved = app.commands.run("studio", {"action": "save", "dir": str(studio_root), "filename": "demo.json"})
        assert Path(saved["path"]).is_file()
        app.commands.run("studio", {"action": "new"})
        assert len(app.commands.run("studio", {"action": "state"})["keyframes"]) == 0
        loaded = app.commands.run("studio", {"action": "load", "path": saved["path"]})
        assert len(loaded["state"]["keyframes"]) == 2

        # Refuse saves outside allowed roots
        with pytest.raises(CommandError):
            app.commands.run("studio", {"action": "save", "path": str(tmp_path / "escape.json")})

        # HTTP server for D9 trial page + guard enforcement on /studio/upload
        server = make_server(app.hub, "127.0.0.1", 0, None, app=app)
        port = server.server_address[1]
        import threading
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()

        # Fetch the encoded thumbnail URL through the same query parser a browser uses.
        code, thumbnail = _http_raw(port, "GET", turl, b"", Cookie=f"{app.guard.cookie_name}=tok")
        assert code == 200 and thumbnail == base64.b64decode(thumb_b64)

        # Trial page served
        code, body, ctype, _ = app.get("/studio/trial", lambda _k: "")
        assert code == 200 and b"StormMp4Muxer" in body

        # /studio/upload rejects missing token or wrong content type; /events stays 405
        assert _http_raw(port, "POST", "/events", b"{}")[0] == 405
        assert _http_raw(port, "POST", "/studio/upload?kind=png_save", b"abc",
                         **{"Content-Type": "application/octet-stream"})[0] == 403
        assert _http_raw(port, "POST", "/studio/upload?kind=png_save", b"abc",
                         **{"Content-Type": "application/json", "X-Storm-Token": "tok"})[0] == 415

        # Single PNG frame save
        png = _png_bytes()
        q_png = urlencode({"kind": "png_save", "dir": str(studio_root), "filename": "snap.png"})
        st_code, st_body = _http_raw(
            port, "POST",
            f"/studio/upload?{q_png}",
            png,
            **{"Content-Type": "application/octet-stream", "X-Storm-Token": "tok"},
        )
        assert st_code == 200 and (studio_root / "snap.png").read_bytes() == png

        # Server-side Pillow GIF export with repeat frame
        job = app.commands.run("studio", {
            "action": "export_begin", "dir": str(studio_root), "filename": "anim.gif",
            "format": "gif", "width": 64, "height": 36, "fps": 10, "total": 2,
        })
        q1 = urlencode({"kind": "frame", "id": job["exportId"], "index": 0, "repeat": 1})
        q2 = urlencode({"kind": "frame", "id": job["exportId"], "index": 1, "repeat": 1})
        c1, _ = _http_raw(
            port, "POST", f"/studio/upload?{q1}", png,
            **{"Content-Type": "application/octet-stream", "X-Storm-Token": "tok"},
        )
        c2, _ = _http_raw(
            port, "POST", f"/studio/upload?{q2}", b"",
            **{"Content-Type": "application/octet-stream", "X-Storm-Token": "tok"},
        )
        assert c1 == 200 and c2 == 200
        fin = app.commands.run("studio", {"action": "export_finish", "export_id": job["exportId"]})
        assert fin["ok"] is True and Path(fin["path"]).is_file()
        assert fin["message"].startswith("2 frames")
        # Pillow folds identical frames into one held for both: same playback time
        with Image.open(fin["path"]) as gif:
            total_ms = 0
            for i in range(gif.n_frames):
                gif.seek(i)
                total_ms += gif.info["duration"]
            assert total_ms == 200

        # Server-side MP4 binary upload save
        clip = studio_root / "clip.mp4"
        clip.write_bytes(b"previous export")
        mp4_job = app.commands.run("studio", {
            "action": "export_begin", "dir": str(studio_root), "filename": "clip.mp4",
            "format": "mp4", "width": 64, "height": 36, "fps": 30, "total": 2,
        })
        cm, _ = _http_raw(
            port, "POST", f"/studio/upload?kind=mp4&id={mp4_job['exportId']}", b"\x00\x00\x00\x18ftypisom",
            **{"Content-Type": "application/octet-stream", "X-Storm-Token": "tok"},
        )
        assert cm == 200
        assert clip.read_bytes() == b"previous export"
        fin_m = app.commands.run("studio", {"action": "export_finish", "export_id": mp4_job["exportId"], "frames": 2})
        assert fin_m["ok"] is True and Path(fin_m["path"]).read_bytes().startswith(b"\x00\x00\x00\x18ftyp")

        # Cancel cleans up partial MP4
        cancel_job = app.commands.run("studio", {
            "action": "export_begin", "dir": str(studio_root), "filename": clip.name,
            "format": "mp4", "width": 64, "height": 36, "fps": 30, "total": 1,
        })
        _http_raw(
            port, "POST", f"/studio/upload?kind=mp4&id={cancel_job['exportId']}", b"partial",
            **{"Content-Type": "application/octet-stream", "X-Storm-Token": "tok"},
        )
        app.commands.run("studio", {"action": "export_cancel", "export_id": cancel_job["exportId"]})
        assert clip.read_bytes() == b"\x00\x00\x00\x18ftypisom"
        assert not list(studio_root.glob(".storm-mp4-*"))
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()
        app.stop()
