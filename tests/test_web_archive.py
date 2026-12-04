"""ARCHIVE: the replay's day prepared for visitors' own clocks."""
import gzip
import json
from datetime import datetime, timezone

from tests.test_web_replay import START, _day
from web.relay import VehicleBoard
from web.replay import archive as arc

row = lambda t: [t, 41.0, -98.0, 20.0, 15.0, 5.0, 180.0, 950.0, 90.0]


def _built(tmp_path, **parts):
    (tmp_path / "radar").mkdir()
    for name in ("data", "az", "lut"):
        (tmp_path / "radar" / f"KUEX-N0B-1.{name}.png").write_bytes(name.encode())
    day = _day(tmp_path, **parts)
    built = arc.Archive(day)
    built.build()
    return built


def _at(built, seconds):
    return arc.at(built, datetime.fromtimestamp(START + seconds, timezone.utc))


def test_the_day_is_cut_into_pieces(tmp_path):
    built = _built(tmp_path)
    index = json.loads(gzip.decompress(built.index))
    assert (index["start"], index["end"], index["chunk"], index["chunks"]) == (START, START + 600, 300, 2)
    assert built.chunk("1") and built.chunk("2") is None
    for bad in ("-1", "x", "", "1.5", "9999999", "²"):
        assert built.chunk(bad) is None


def test_things_are_there_from_their_own_time_on(tmp_path):
    built = _built(tmp_path)
    assert "annotation:a1" not in _at(built, 48)
    assert "annotation:a1" in _at(built, 50)             # no live viewer's delay
    assert "annotation:a1" in _at(built, 400)            # carried into the next piece
    assert _at(built, 10)["vehicle:probe1"]["fn"] == "stormAddVehicle"


def test_a_piece_says_what_goes_away(tmp_path):
    gone = [START + 20, "annotation", {"id": "a1", "deleted": True}]
    made = [START + 10, "annotation", {"id": "a1", "type_key": "tornado", "label": "x", "lat": 41,
                                       "lon": -98, "creator": "c",
                                       "created_at": "2026-05-17T21:30:10Z"}]
    built = _built(tmp_path, items=[made, gone])
    assert "annotation:a1" in _at(built, 12)
    assert not any(key.endswith("a1") for key in _at(built, 22))


def test_history_stops_at_the_visitors_clock(tmp_path):
    built = _built(tmp_path)
    assert len(built.history("probe1", 0, START)["rows"]) == 1
    assert len(built.history("probe1", 0, START + 200)["rows"]) == 2
    assert built.history("probe1", START, START + 200)["rows"][0][0] == START + 100
    assert built.history("nobody", 0, START) is None
    assert isinstance(built._vehicles, VehicleBoard)


def test_only_the_days_images_are_read(tmp_path):
    scan = {"t": int(START), "product": "N0B", "token": "KUEX-N0B-1", "label": "x",
            "time": "2026-05-17T21:30:00+00:00", "meta": {}}
    built = _built(tmp_path, radar=[scan])
    assert built.texture("KUEX-N0B-1", "az") == b"az"
    assert built.texture("../manifest", "az") is None
    assert built.texture("KUEX-N0B-1", "json") is None
    assert built.image("../manifest") is None


def test_trails_come_by_quantity_without_a_storm_track(tmp_path):
    built = _built(tmp_path)
    meta = json.loads(gzip.decompress(built.index))["trails"]
    keys = [q[0] for q in meta["quantities"]]
    assert "theta_e" in keys and "sr_wind" not in keys
    rows = json.loads(gzip.decompress(built.trails("temperature")))["probe1"]
    assert rows[0][:4] == [START - 10, 41.0, -98.0, 20.0]
    assert built.trails("sr_wind") is None


def _volume(folder):
    (folder / "level2").mkdir()
    token = f"KUEX-L2-{int(START)}-0-reflectivity"
    for name in ("data", "az", "lut"):
        (folder / "level2" / f"{token}.{name}.png").write_bytes(b"l2 " + name.encode())
    (folder / "level2.json").write_text(json.dumps({"site": "KUEX", "volumes": [int(START)]}))
    (folder / "level2" / f"{int(START)}.json").write_text(json.dumps({
        "t": int(START), "tilts": ["0.5"], "products": [["reflectivity", "Reflectivity (REF)"]],
        "scans": {"reflectivity": {"0.5": {"token": token, "meta": {}, "tilt": 0.5, "note": ""}}}}))
    return token


def test_level2_volumes_stand_in_for_the_live_radar(tmp_path):
    token = _volume(tmp_path)
    scan = {"t": int(START), "product": "N0B", "token": "KUEX-N0B-1", "label": "x",
            "time": "2026-05-17T21:30:00+00:00", "meta": {}}
    built = _built(tmp_path, radar=[scan])
    index = json.loads(gzip.decompress(built.index))
    assert index["volumes"] == index["scans"] == [int(START)]
    assert not any(key.startswith("radar ") for key in _at(built, 100))
    assert json.loads(gzip.decompress(built.volume("0")))["scans"]["reflectivity"]["0.5"]["token"] == token
    for bad in ("1", "-1", "x", ""):
        assert built.volume(bad) is None
    assert built.texture(token, "az") == b"l2 az"


def test_only_the_days_soundings_are_read(tmp_path):
    (tmp_path / "soundings").mkdir()
    (tmp_path / "soundings" / "OAX-1.webp").write_bytes(b"picture")
    built = _built(tmp_path, soundings={"map": "{}", "stations": {"OAX": [{"t": 1}]}})
    assert built.sounding("OAX-1", "webp") == b"picture"
    assert built.sounding("OAX-2", "webp") is None
    assert built.sounding("../manifest", "json") is None
    assert built.sounding("OAX-1", "png") is None
    assert json.loads(gzip.decompress(built.soundings()))["stations"]["OAX"] == [{"t": 1}]
    assert built.winds() is None                        # a day without any


def test_only_the_days_lidar_sweeps_are_read(tmp_path):
    (tmp_path / "lidar").mkdir()
    (tmp_path / "lidar" / "DL-1.json.gz").write_bytes(gzip.compress(b"{}"))
    built = _built(tmp_path, lidar={"locations": [{"scans": [{"token": "DL-1"}]}]})
    assert gzip.decompress(built.sweep("DL-1")) == b"{}"
    assert built.sweep("DL-2") is None
    assert built.sweep("../manifest") is None


def test_a_day_without_lidar_scans_has_none(tmp_path):
    assert _built(tmp_path).lidar() is None


def test_a_lidar_sweep_keeps_the_gates_as_the_file_has_them():
    import base64
    from types import SimpleNamespace

    import numpy as np

    from web.replay import lidar

    velocity = np.ma.masked_invalid(np.array([[1.5, np.nan], [-40.0, 2.0]], dtype=np.float32))
    rays = SimpleNamespace(
        distance_m=np.array([50.0, 68.0]), azimuth_deg=np.array([270.0, 271.0]),
        elevation_deg=np.array([1.0, 1.0]), latitude=np.array([41.0, np.nan]),
        longitude=np.array([-98.0, np.nan]), ground_geometry_valid=np.array([True, False]),
        fields={"velocity": {"units": "m/s", "data": velocity}})
    sent = lidar.sweep(SimpleNamespace(source=rays, indices=np.array([0, 1])))
    assert sent["lat"] == [41.0, None] and sent["placed"] == [True, False]
    values = np.frombuffer(base64.b64decode(sent["fields"]["velocity"]["data"]), dtype="<f4")
    np.testing.assert_array_equal(values, [1.5, np.nan, -40.0, 2.0])
    json.dumps(sent, allow_nan=False)


def test_wind_parameters_follow_the_intensity_floor():
    import numpy as np

    from core.vad import VADProfile, VADSet, calculate_vad_parameters
    from web.replay import profiles

    heights = np.arange(100.0, 3300.0, 100.0)
    noisy = heights > 1500
    profile = VADProfile(timestamp=datetime.fromtimestamp(START, timezone.utc), site="x", heights_m=heights,
                         wind_dir=np.linspace(150, 270, len(heights)), wind_spd=np.linspace(10, 60, len(heights)),
                         intensity=np.where(noisy, 1.001, 1.02))
    source = profiles.wind_source(VADSet([profile]), "Lidar")
    assert len(source["floors"]) == profiles.INTENSITY_STEPS + 1
    for step, floor in ((0, None), (profiles.DEFAULT_STEP, 1.002), (25, 1.025)):
        found = source["floors"][step]
        kept = profile.above(floor)
        if not len(kept.heights_m):
            assert found["profiles"] == []
            continue
        want = calculate_vad_parameters(kept).shear_0_3
        got = source["params"][found["params"][0]]["shear_0_3"]
        assert got == (None if want is None else round(want, 2))
