"""ARCHIVE mode in the browser app (plan step 8): file picker security &
browsing, availability / case finder, Level 2 radar (GL/PNG/dealias/tilts),
hazards + damage paths, ASOS replay, Doppler lidar scans & stares, VAD,
provider drawers, trails + storm track, and case export/open."""
import base64
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from core import case_package
from core.level2_radar_scan import Level2RadarScan
from core.observation import Observation
from core.vad import VADProfile, VADSet
from session.availability import (
    AvailabilityFeed,
    dates_by_site,
    finder_schema,
    match_dates,
    snapshot_payload,
)
from web.hub import Hub
from webapp.app import App
from webapp.archive import ArchiveRuntime
from webapp.commands import CommandError
from webapp.store import SettingsStore

ROOT = Path(__file__).resolve().parents[1]
T0 = datetime(2025, 5, 20, 20, 0, tzinfo=timezone.utc)


def _status(hub: Hub, name: str):
    return json.loads(hub._state[f"status:{name}"])[name]


class _ArchiveSettings:
    def __init__(self, tmp_path, rec_dir: Path | None = None, code_providers=()):
        self.path = tmp_path / "storm.toml"
        self.found = True
        self.problems = ()
        self.unread = False
        self.map = SimpleNamespace(deployment_locations="", time_zones=("America/Chicago",))
        self.units = SimpleNamespace(temperature="F", distance="mi")
        self.obs_layouts = (("default", SimpleNamespace(label="")),)
        self.sources = ()
        self.code_providers = tuple(code_providers)
        self.archive = SimpleNamespace(
            recordings=rec_dir or (tmp_path / "recordings"),
            history=None,
            history_prefix="",
            vehicle_obs=None,
            vehicle_obs_path="{vehicle}/{date}.csv",
            vehicle_aliases=(),
            vehicle_icons=(),
            campaigns=(("TORUS", (2022, 2023, 2024, 2025)),),
            session_start_utc=0,
            session_hours=30,
            session_activity_after_hours=12,
            vehicle_icon=lambda vid: "mesonet",
        )

    def sources_of(self, kind):
        return ()

    def broker_problems(self, mode):
        return []


def _l2_scan(station="KTLX", field="reflectivity", tilt_idx=0, when=T0):
    raw = np.full((360, 40), 45.0, dtype=np.float32)
    tilts = (0.5, 1.5, 2.4)
    scan = Level2RadarScan(
        site=station,
        product="REF" if field == "reflectivity" else "VEL",
        scan_time=when,
        raw=raw,
        vmin=-32.0 if field == "reflectivity" else -50.0,
        vmax=90.0 if field == "reflectivity" else 50.0,
        units="dBZ" if field == "reflectivity" else "m/s",
        colormap="nws_ref" if field == "reflectivity" else "nws_vel",
        radar_lat=35.333,
        radar_lon=-97.278,
        azimuths_deg=np.arange(360, dtype=np.float32),
        first_gate_m=2125.0,
        gate_width_m=250.0,
        tilt_deg=tilts[tilt_idx],
        available_tilts=list(tilts),
        available_products=["reflectivity", "velocity", "spectrum_width", "differential_reflectivity"],
        pyart_field=field,
    )
    scan.tilt_index = tilt_idx
    return scan


def test_file_picker_enforces_allowed_roots_and_previews_cases(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    sub = home / "data"
    sub.mkdir()
    rec_dir = tmp_path / "storm_recordings"
    rec_dir.mkdir()
    outside = tmp_path / "secret_outside"
    outside.mkdir()
    (outside / "secret.zip").write_bytes(b"no")
    escape_link = home / "escape"
    escape_link.symlink_to(outside)

    pkg_root = tmp_path / "packages"
    day_dir = pkg_root / "20250520"
    day_dir.mkdir(parents=True)
    case_zip = day_dir / "test_case.zip"
    case_package.build(
        case_zip,
        case={"session_date": "2025-05-20", "archive_time": "2025-05-20T20:15:00Z", "radar_station": "KTLX"},
        tracks=[],
        sources=[],
    )

    monkeypatch.setattr(Path, "home", staticmethod(lambda: home))
    monkeypatch.setattr("webapp.files.PACKAGES_ROOT", pkg_root)

    store = SettingsStore(tmp_path / "settings.json")
    app = App(store, ROOT / "tiles", ROOT / "static", settings=_ArchiveSettings(tmp_path, rec_dir=rec_dir), root=ROOT)

    # Disallows outside root and symlinks escaping home
    with pytest.raises(CommandError, match="outside allowed folders"):
        app.commands.run("files_list", {"path": str(outside)})
    with pytest.raises(CommandError, match="outside allowed folders"):
        app.commands.run("files_list", {"path": str(escape_link)})
    with pytest.raises(CommandError, match="outside allowed folders"):
        app.commands.run("case_preview", {"path": str(outside / "secret.zip")})

    # Folder mode hides files and escaped symlinks, allows storm.toml recordings folder
    dir_res = app.commands.run("files_list", {"path": str(home), "kind": "dir"})
    names = [e["name"] for e in dir_res["entries"]]
    assert names == ["data"]
    rec_res = app.commands.run("files_list", {"path": str(rec_dir), "kind": "dir"})
    assert rec_res["path"] == str(rec_dir.resolve())

    # ZIP filter + case_preview reads manifest metadata cleanly
    (day_dir / "notes.txt").write_text("ignored")
    zip_res = app.commands.run("files_list", {"path": str(day_dir), "kind": "file", "ext": ".zip"})
    assert [e["name"] for e in zip_res["entries"]] == ["test_case.zip"]
    preview = app.commands.run("case_preview", {"path": str(case_zip)})
    assert preview["archive_time"] == "2025-05-20T20:15:00"
    assert preview["radar_station"] == "KTLX"
    app.stop()


def test_availability_and_date_finder_filtering_and_snapshot():
    p1 = SimpleNamespace(platform_id="probe1", display_name="Probe 1", family="Mesonet",
                         key="p1", site="probe1", group="VEHICLES", catalogs=())
    p2 = SimpleNamespace(platform_id="clamps1", display_name="CLAMPS1", family="Lidar",
                         key="c1", site="CLAMPS1", group="INSTRUMENTS", catalogs=())
    sites = {"probe1": [p1], "CLAMPS1": [p2]}
    snap = SimpleNamespace(
        checked=2, total=2,
        platforms={
            "probe1": SimpleNamespace(dates=frozenset({date(2024, 5, 21), date(2025, 5, 20)})),
            "clamps1": SimpleNamespace(dates=frozenset({date(2025, 5, 20)})),
        },
        dates=frozenset({date(2024, 5, 21), date(2025, 5, 20)}),
    )
    by_site = dates_by_site(snap, sites)
    assert match_dates(by_site, chosen=["probe1", "CLAMPS1"], require_all=True) == frozenset({date(2025, 5, 20)})
    assert match_dates(by_site, chosen=["probe1", "CLAMPS1"], require_all=False, years=(2024, 2024)) == frozenset({date(2024, 5, 21)})
    assert finder_schema((p1, p2))["firstYear"] == 1999

    feed = AvailabilityFeed(index=SimpleNamespace(platforms=(p1, p2), scan=lambda _c: iter([snap]), clear=lambda: None))
    seen = []
    feed.updated.connect(lambda gen, s: seen.append((gen, snapshot_payload(s, feed.platforms))))
    feed.request(1)
    feed._thread.join(timeout=2) if False else None
    import time
    deadline = time.monotonic() + 2
    while not seen and time.monotonic() < deadline:
        time.sleep(0.02)
    feed.close()
    assert seen and seen[0][1]["checked"] == 2
    assert "2025-05-20" in seen[0][1]["dates"]


def test_stare_zoom_resolves_individual_rays():
    start = T0.timestamp()
    end = T0 + timedelta(hours=1)
    stare = SimpleNamespace(
        time_epoch=start + np.arange(4),
        height_m=np.array([100.0]),
        fields={"velocity": {"data": np.array([[1.0], [2.0], [3.0], [4.0]]), "units": "m/s"}},
    )
    runtime = SimpleNamespace(
        _lidar_stare_cache={"lidar": stare},
        _lidar_session_span=lambda: (T0, end),
    )

    overview = ArchiveRuntime._stare_data_payload(runtime, "lidar", "velocity", None)
    zoom = ArchiveRuntime._stare_data_payload(runtime, "lidar", "velocity", None, start, start + 4)

    assert overview["width"] > 1
    assert zoom["view"] == [start, start + 4]
    assert zoom["width"] == 1
    np.testing.assert_array_equal(
        np.frombuffer(base64.b64decode(zoom["meansB64"]), dtype=np.float32),
        [1, 2, 3, 4],
    )


def test_archive_runtime_radar_hazards_surface_lidar_vad_trails_track_and_case(tmp_path, monkeypatch):
    # Prevent network fetches during test
    monkeypatch.setattr("archive.fetchers.mqtt_reader.ArchiveMQTTFeed.load", lambda self: self.loaded.emit())
    monkeypatch.setattr("archive.fetchers.hazard_archive_fetcher.ArchiveHazardFeed.load_day_data", lambda self: None)
    monkeypatch.setattr("archive.fetchers.radar_archive_fetcher.ArchiveRadarFeed.load_index",
                        lambda self: self.index_loaded.emit(["2025-05-20T20:00:00Z", "2025-05-20T20:05:00Z"]))
    monkeypatch.setattr("archive.fetchers.radar_archive_fetcher.ArchiveRadarFeed.on_time_changed", lambda self, t: None)
    monkeypatch.setattr("archive.combined.lidar", lambda parts: None)
    monkeypatch.setattr("archive.combined.wind_profiles", lambda parts: None)
    monkeypatch.setattr("settings.code_providers.provided", lambda name, **kw: None)
    monkeypatch.setattr("settings.code_providers.every_hook", lambda settings_obj, hook, **kw: [])

    pkg_root = tmp_path / "packages"
    pkg_dir = pkg_root / "20250520"
    pkg_dir.mkdir(parents=True)
    monkeypatch.setattr("webapp.files.PACKAGES_ROOT", pkg_root)
    monkeypatch.setattr("core.case_package.PACKAGES_ROOT", pkg_root)

    store = SettingsStore(tmp_path / "settings.json")
    hub = Hub()
    app = App(store, ROOT / "tiles", ROOT / "static", settings=_ArchiveSettings(tmp_path), root=ROOT)
    app.hub = hub

    res = app.commands.run("launch_start", {"request": {
        "mode": "archive", "archive_time": "2025-05-20T20:00:00",
    }})
    assert res == {"launched": True, "mode": "archive"}
    assert app.keep_running() is False
    rt = app.runtime
    rt.track._save_path = tmp_path / "track.csv"

    # Clock navigation & scan jump
    app.commands.run("archive", {"action": "step_forward"})
    clk = _status(hub, "archive_clock")
    assert clk["time"] == int((T0 + timedelta(seconds=10)).timestamp() * 1000)
    app.commands.run("archive", {"action": "precision", "value": True})
    app.commands.run("archive", {"action": "step_forward"})
    assert _status(hub, "archive_clock")["time"] == int((T0 + timedelta(seconds=11)).timestamp() * 1000)

    # The shared vehicle rows report age and icon, and clicking a name
    # selects the vehicle for trails while centering the archive map.
    rt.vehicles.update(Observation(
        vehicle_id="Truck", timestamp=T0, lat=35.4, lon=-97.5, icon_type="truck",
    ))
    assert app.commands.run("vehicles", {"action": "select_focus", "id": "Truck", "value": True})
    vehicle, = _status(hub, "vehicles_list")
    assert (vehicle["id"], vehicle["icon"], vehicle["ageTier"], vehicle["selected"]) == (
        "Truck", "truck", 0, True,
    )

    # Radar scan GL payload & HTTP texture + dealias/product/tilt/GL-fallback
    app.commands.run("bridge", {"slot": "on_radar_station_click", "args": ["KTLX"]})
    scan0 = _l2_scan("KTLX", "reflectivity", 0, T0)
    rt._on_archive_radar_scan(scan0)
    rstate = _status(hub, "radar_state")
    assert rstate["site"] == "KTLX" and rstate["vadAvailable"] is False
    assert len(rstate["products"]) == 4 and rstate["tilts"] == [0.5, 1.5, 2.4]

    app.commands.run("radar", {"action": "product", "value": "velocity"})
    app.commands.run("radar", {"action": "tilt", "value": 1})
    app.commands.run("radar", {"action": "dealias", "value": True})
    assert _status(hub, "radar_state")["dealias"] is True
    app.commands.run("bridge", {"slot": "on_radar_gl_failed", "args": ["test"]})
    assert _status(hub, "radar_state")["gl"] is False

    # Damage paths box flow
    monkeypatch.setattr(rt.damage_paths_feed, "set_bbox", lambda w, s, e, n: rt._on_damage_paths_ready({
        "type": "FeatureCollection",
        "features": [{"type": "Feature", "geometry": {"type": "LineString", "coordinates": [[-97.5, 35.2], [-97.4, 35.3]]},
                      "properties": {"ef": 2, "damage_source": "DAT"}}],
    }))
    app.commands.run("hazards", {"action": "damage_paths", "value": True})
    app.commands.run("bridge", {"slot": "on_asos_bbox", "args": [-98.0, 35.0, -97.0, 36.0]})
    assert _status(hub, "damage_paths_state")["state"] == "shown"

    # ASOS surface replay box flow + plot asset GET
    monkeypatch.setattr(rt.asos_feed, "set_bbox", lambda w, s, e, n: rt.asos_feed.station_updated.emit(
        "KOKC", "Oklahoma City",
        Observation(vehicle_id="KOKC", timestamp=T0, lat=35.39, lon=-97.6, temperature_c=24.0, dewpoint_c=19.0),
    ))
    app.commands.run("surface", {"action": "asos", "value": True})
    app.commands.run("bridge", {"slot": "on_asos_bbox", "args": [-98.0, 35.0, -97.0, 36.0]})
    token = rt.surface_plots.add((24, 19, None, None), "#2ECC71")
    code, png_body, ctype, _ = app.get("/plots/asos%3AKOKC.png", lambda k: token if k == "t" else "")
    assert code == 200 and ctype == "image/png" and png_body.startswith(b"\x89PNG")

    # Storm track + storm-relative trails
    app.commands.run("track", {"action": "editing", "value": True})
    app.commands.run("bridge", {"slot": "on_track_point_add", "args": [35.2, -97.5]})
    app.commands.run("archive", {"action": "scrub", "seconds": 3600})
    app.commands.run("bridge", {"slot": "on_track_point_add", "args": [35.4, -97.2]})
    assert _status(hub, "trails_state")["trackAvailable"] is True
    assert app.commands.run("trails", {"enabled": True, "quantity": "sr_wind"}) is True

    # Satellite 5-arg frame & StormCone build_geojson
    rt._on_satellite_frame(SimpleNamespace(
        mode="conus", band="vis", frame_id="1", png=b"\x89PNG",
        bbox=[-100.0, 30.0, -90.0, 40.0], timestamp=T0, time_str="20:00Z",
    ))
    sat_msg = json.loads(hub._state["sat:frame"])
    assert sat_msg["fn"] == "stormSetSatelliteFrame" and len(sat_msg["args"]) == 5
    assert sat_msg["args"][0].startswith("/satellite/frame.png?t=")
    from core.storm_cone import StormCone
    rt._on_cone_received(StormCone("c1", 35.0, -97.0, 240, 25, "x", T0))
    assert json.loads(hub._state["cone:c1"])["fn"] == "stormAddStormCone"

    # VAD payload calculation with synthetic profile set
    prof = VADProfile(
        timestamp=T0,
        site="CLAMPS1",
        # layers start at the lowest height, so 0-6 km shear needs wind above 6100 m
        heights_m=np.array([100.0, 500.0, 1000.0, 3000.0, 6000.0, 7000.0]),
        wind_dir=np.array([160.0, 180.0, 200.0, 230.0, 250.0, 260.0]),
        wind_spd=np.array([15.0, 25.0, 35.0, 45.0, 55.0, 60.0]),
    )
    rt.wind_profiles_feed = SimpleNamespace(
        sets={"clamps1": VADSet([prof])},
        source_name=lambda pid: "CLAMPS1",
        description="CLAMPS",
        fetch=lambda: None,
    )
    app.commands.run("vad", {"action": "fetch"})
    vad = _status(hub, "vad_data")
    assert vad["selected"] == "clamps1" and vad["timeHeight"] is not None
    assert len(vad["profiles"]) == 1 and vad["profiles"][0]["params"]["bwd_0_6"] is not None

    # Case export info & background build
    info = app.commands.run("case_pkg", {"action": "export_info"})
    assert info["defaultFilename"].endswith(".zip")
    started = app.commands.run("case_pkg", {
        "action": "export_start", "dir": str(pkg_dir), "filename": "exported.zip",
        "include_tracks": True, "include_listed": False, "kinds": [],
    })
    assert started["started"] is True
    import time
    deadline = time.monotonic() + 3
    while _status(hub, "case_export_progress").get("running") and time.monotonic() < deadline:
        time.sleep(0.05)
    assert Path(started["path"]).is_file()
    app.stop()


def test_lidar_sweep_keeps_per_ray_geometry_and_masked_gate_intensity():
    rays = SimpleNamespace(
        distance_m=[[100, 200], [150, 250]],
        azimuth_deg=[0, 90],
        elevation_deg=[1, 2],
        latitude=[35, 35.001],
        longitude=[-97, -97],
        fields={
            "velocity": {"data": np.ma.array([[1, 2], [3, 4]], mask=[[False, False], [True, False]]),
                         "units": "m/s"},
            "intensity": {"data": [[1.01, 1.03], [1.03, 1.04]]},
        },
    )
    scan = SimpleNamespace(source=rays, indices=[0, 1], describe=lambda: "PPI")
    runtime = ArchiveRuntime.__new__(ArchiveRuntime)
    runtime.lidar_session = SimpleNamespace(location=object(), scans=[scan])

    payload = runtime._lidar_sweep_payload(0, "velocity", 1.02)

    def unpack(key):
        return np.frombuffer(base64.b64decode(payload[key]), dtype="<f4")

    assert payload["rangePerRay"]
    np.testing.assert_array_equal(unpack("rangeB64"), [100, 200, 150, 250])
    np.testing.assert_array_equal(unpack("elB64"), [1, 2])
    np.testing.assert_allclose(unpack("intensityB64"), [1.01, 1.03, 1.03, 1.04])
    np.testing.assert_array_equal(unpack("valB64"), [np.nan, 2, np.nan, 4])
    assert (payload["vmin"], payload["vmax"]) == (-30, 30)


def test_completing_archive_load_defers_clock_notification(monkeypatch):
    from webapp import archive

    runtime = ArchiveRuntime.__new__(ArchiveRuntime)
    runtime.hub = Hub()
    runtime._loading = {"radar": "pending"}
    runtime._activities = {}
    runtime._stopped = False
    called, scheduled = [], []
    runtime.clock_session = SimpleNamespace(renudge=lambda: called.append("clock"))
    monkeypatch.setattr(archive, "call_later", lambda delay, callback: scheduled.append(callback))

    runtime._set_task("radar", "done")

    assert not called
    assert len(scheduled) == 1
    scheduled[0]()
    assert called == ["clock"]
