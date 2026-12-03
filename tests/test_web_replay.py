"""The replay: a prepared day played on the server's own clock."""
import json
from datetime import datetime, timezone

import pytest

from web.hub import RESET, Hub
from web.replay import FORMAT
from web.replay.play import Day, Replay

START = datetime(2026, 5, 17, 21, 30, tzinfo=timezone.utc).timestamp()
END = START + 600


def _day(folder, **parts):
    iso = lambda t: datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    row = lambda t: [t, 41.0, -98.0, 20.0, 15.0, 5.0, 180.0, 950.0, 90.0]
    files = {
        "manifest": {"format": FORMAT, "site": "KUEX", "start": iso(START), "end": iso(END)},
        "vehicles": {"probe1": [row(START - 10), row(START + 100)]},
        "items": [[START + 50, "annotation", {"id": "a1", "type_key": "tornado", "label": "x", "lat": 41,
                                              "lon": -98, "creator": "c", "created_at": iso(START + 50)}]],
        "hazards": {}, "texts": {"mcd|0001": [[START - 60, "first"], [START + 200, "second"]]},
        "radar": [], "satellite": [{"t": START - 60, "sector": "conus", "band": "vis",
                                    "token": "conus-vis-1", "bbox": [-1, -1, 1, 1]}],
        **parts,
    }
    for name, value in files.items():
        (folder / f"{name}.json").write_text(json.dumps(value))
    return Day(folder)


class _Clock:
    now = 0.0

    def __call__(self):
        return self.now


def _drain(client):
    out = []
    while not client.messages.empty():
        out.append(json.loads(client.messages.get_nowait()))
    return out


def _replay(tmp_path, **kwargs):
    clock, hub = _Clock(), Hub()
    return Replay(_day(tmp_path, **kwargs), hub, clock=clock), hub, clock


def test_things_arrive_when_the_replay_reaches_them(tmp_path):
    replay, hub, clock = _replay(tmp_path)
    replay.step()
    client = hub.connect()
    assert "stormAddAnnotation" not in [m.get("fn") for m in _drain(client)]
    clock.now = 60
    replay.step()
    assert "stormAddAnnotation" in [m.get("fn") for m in _drain(client)]


def test_the_day_starts_over_and_browsers_start_over_with_it(tmp_path):
    replay, hub, clock = _replay(tmp_path)
    replay.step()
    client = hub.connect()
    clock.now = 60
    replay.step()
    _drain(client)
    clock.now = 600 + 1
    replay.step()
    messages = _drain(client)
    assert messages[0] == json.loads(RESET)
    assert "stormAddAnnotation" not in [m.get("fn") for m in messages]
    assert any(m.get("fn") == "stormAddVehicle" for m in messages)
    assert replay.position() == (1, START + 1)


def test_text_is_what_had_been_sent_by_then(tmp_path):
    replay, _, clock = _replay(tmp_path)
    replay.step()
    assert replay._text("mcd", "0001") == "first"
    clock.now = 300
    replay.step()
    assert replay._text("mcd", "0001") == "second"


def test_only_images_of_the_day_are_read(tmp_path):
    replay, _, _ = _replay(tmp_path)
    (tmp_path / "satellite").mkdir()
    (tmp_path / "satellite" / "conus-vis-1.webp").write_bytes(b"image")
    replay.step()
    assert replay.image("conus-vis-1") == b"image"
    assert replay.image("../manifest.json") is None


def test_a_folder_from_another_format_is_refused(tmp_path):
    _day(tmp_path)
    (tmp_path / "manifest.json").write_text(json.dumps({"format": FORMAT + 1}))
    with pytest.raises(ValueError):
        Day(tmp_path)


def test_a_station_report_arrives_after_its_delay_with_the_vehicles_plot(tmp_path):
    from web import plots

    (tmp_path / "plots").mkdir()
    (tmp_path / "plots" / "x.png").write_bytes(b"png")
    station = {"name": "Grand Island", "lat": 41.0, "lon": -98.3,
               "rows": [[START - 200, 20.0, 10.0, 5.0, 180.0, 1005.0], [START - 20, 21.0, 10.0, 5.0, 180.0, 1005.0]]}
    replay, hub, clock = _replay(tmp_path, surface={"surface:asos:KGRI": station})
    assert replay.day.plots and isinstance(replay.day.plots, plots.PreparedPlots)
    replay.step()
    messages = _drain(hub.connect())
    first = [m["surface"] for m in messages if "surface" in m]
    assert [s["id"] for s in first] == ["surface:asos:KGRI"]
    assert [m["plot"]["id"] for m in messages if "plot" in m] == ["probe1"]
    clock.now = 170                  # the second report is 3 minutes old
    replay.step()
    later = [m["surface"] for m in _drain(hub.connect()) if "surface" in m]
    assert later[0]["token"] != first[0]["token"]
    assert len(replay.history("probe1")["rows"]) == 2
