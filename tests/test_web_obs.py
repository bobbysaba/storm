"""Observations in the browser viewer: vehicle station plots, surface stations
and a vehicle's timeseries."""
import json
from datetime import datetime, timedelta, timezone

from core.observation import Observation
from ui import palette as P
from web import plots
from web.hub import Hub
from web.relay import VehicleBoard
from web.surface import SurfaceBoard

NOW = datetime(2026, 5, 17, 22, tzinfo=timezone.utc)


def _obs(seconds=0, temp=20.0, **kwargs):
    values = {"vehicle_id": "probe1", "lat": 41.0, "lon": -98.0, "temperature_c": temp, "dewpoint_c": 15.0,
              "wind_speed_ms": 5.0, "wind_dir_deg": 180.0, "pressure_mb": 950.0, **kwargs}
    return Observation(timestamp=NOW + timedelta(seconds=seconds), **values)


def _messages(hub, name):
    client = hub.connect()
    found = []
    while not client.messages.empty():
        message = json.loads(client.messages.get_nowait())
        if name in message:
            found.append(message[name])
    hub.disconnect(client)
    return found


def test_a_vehicle_has_a_plot_that_a_new_browser_is_told_of():
    hub, store = Hub(), plots.RenderedPlots()
    board = VehicleBoard(hub, plots=store)
    board.on_obs(_obs(), NOW)
    [plot] = _messages(hub, "plot")
    assert plot["id"] == "probe1" and store.image(plot["token"]).startswith(b"\x89PNG")
    assert store.image("nothing") is None


def test_the_plot_leaves_with_the_vehicle():
    hub = Hub()
    board = VehicleBoard(hub, plots=plots.RenderedPlots())
    board.on_obs(_obs(), NOW)
    board.tick(NOW + timedelta(hours=11))
    assert _messages(hub, "plot") == []


def test_a_loop_time_has_the_plot_the_vehicle_had_then():
    store = plots.RenderedPlots()
    board = VehicleBoard(Hub(), plots=store)
    board.on_obs(_obs(0, temp=20.0), NOW)
    board.on_obs(_obs(60, temp=30.0), NOW)
    then = board.positions_at(NOW + timedelta(seconds=30))["probe1"]
    latest = board.positions_at(NOW + timedelta(seconds=90))["probe1"]
    assert then[2] == plots.name(*plots.vehicle_plot(_obs(temp=20.0)))
    assert latest[2] == plots.name(*plots.vehicle_plot(_obs(temp=30.0)))
    assert store.image(then[2]).startswith(b"\x89PNG")
    assert board.positions_at(NOW - timedelta(seconds=1)) == {}


def test_without_plots_a_loop_time_has_only_positions():
    board = VehicleBoard(Hub())
    board.on_obs(_obs(), NOW)
    assert board.positions_at(NOW) == {"probe1": [41.0, -98.0]}


def test_history_is_in_display_units_after_a_time():
    board = VehicleBoard(Hub())
    board.on_obs(_obs(0), NOW)
    board.on_obs(_obs(2, temp=None), NOW)
    found = board.history("probe1")
    assert found["temp"] == "°F" and [r[0] - NOW.timestamp() for r in found["rows"]] == [0, 2]
    assert found["rows"][0][1:] == [68.0, 59.0, 9.72, 180.0, 950.0]
    assert found["rows"][1][1] is None
    assert len(board.history("probe1", NOW.timestamp())["rows"]) == 1
    assert board.history("someone else") is None


def test_a_surface_plot_is_recolored_as_its_report_ages():
    hub, store = Hub(), plots.RenderedPlots()
    board = SurfaceBoard(hub, store)
    station = "surface:asos:KGRI"
    board.on_obs(station, "Grand Island", _obs(vehicle_id=station), NOW)
    [fresh] = _messages(hub, "surface")
    board.tick(NOW + timedelta(minutes=100))
    [old] = _messages(hub, "surface")
    assert old["token"] != fresh["token"]
    assert old["token"] == plots.name(plots.vehicle_plot(_obs())[0], P.ERROR)
    assert board.image(station).startswith(b"\x89PNG")
    assert board.image("surface:asos:NONE") is None


def test_prepared_plots_only_serve_the_files_there(tmp_path):
    (tmp_path / "abc.png").write_bytes(b"png")
    (tmp_path.parent / "secret.png").write_bytes(b"no")
    store = plots.PreparedPlots(tmp_path)
    assert store.image("abc") == b"png"
    assert store.image("../secret") is None
