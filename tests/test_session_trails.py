"""TrailSession: which vehicles get a trail, when it rebuilds, and what it says."""
from datetime import datetime, timedelta, timezone

from core.observation import Observation
from core.storm_motion import mean_motion
from core.storm_track import StormTrack
from session.trails import TrailOptions, TrailSession, merge_observations

T0 = datetime(2024, 4, 27, 20, 0, tzinfo=timezone.utc)


def _obs(vid, seconds, lat=35.0, lon=-98.0, t=25.0):
    return Observation(vid, lat + seconds * 1e-5, lon, T0 + timedelta(seconds=seconds), temperature_c=t,
                       dewpoint_c=20.0, pressure_mb=950.0, wind_speed_ms=10.0, wind_dir_deg=180.0)


def rows(vid, **kw):
    return [_obs(vid, s, **kw) for s in range(0, 600, 10)]


class Later:
    """A schedule() that holds the callbacks until the test runs them."""

    def __init__(self):
        self.calls = []

    def __call__(self, delay_s, callback):
        self.calls.append((delay_s, callback))

    def run(self):
        calls, self.calls = self.calls, []
        for _delay, callback in calls:
            callback()


def make(observations=None, **kw):
    clock = [T0 + timedelta(minutes=10)]
    track = StormTrack()
    later = Later()
    session = TrailSession(
        now=lambda: clock[0], observations=lambda: observations if observations is not None else {},
        motion=lambda: mean_motion(track.points), track_points=lambda: track.points,
        schedule=later, **kw)
    got = []
    for name in TrailSession.EVENTS:
        getattr(session, name).connect(lambda *a, _n=name: got.append((_n, *a)))
    return session, got, clock, track, later


def on(session, quantity="temperature", minutes=15, tts=False, barbs=False, sr=False):
    session.set_options(True, quantity, minutes, tts, barbs, sr)


def test_off_clears():
    session, got, *_ = make({"p1": rows("p1")})
    session.refresh()
    assert got == [("cleared",)]


def test_on_builds_the_trails_and_their_scale():
    session, got, *_ = make({"p1": rows("p1")})
    on(session)
    session.refresh()
    name, fc, stops, units, label = got[0]
    assert name == "built" and units == "°C" and label == "Temperature" and len(stops) >= 4
    assert [f for f in fc["features"] if f["properties"]["kind"] == "trail"]
    assert got[1] == ("status", "")


def test_says_why_nothing_is_drawn():
    session, got, clock, *_ = make({"p1": rows("p1")})
    clock[0] = T0 + timedelta(hours=3)
    on(session)
    session.refresh()
    assert got[0][2] == [] and got[1] == ("status", "No temperature in the last 15 min")


def test_time_to_space_without_a_track_is_ignored():
    session, got, *_ = make({"p1": rows("p1")})
    on(session, tts=True)
    session.refresh()
    assert got[1] == ("status", "")        # built plain trails, not "no observations in the track's span"


def test_storm_motion_enables_time_to_space_and_asos_join():
    seen = {}

    class Builder:
        def build(self, observations, *args, **kwargs):
            seen["ids"] = set(observations)
            seen["no_station_pressure"] = kwargs["no_station_pressure"]
            seen["tts"] = kwargs["time_to_space"]
            return {"features": []}, (0.0, 1.0), 0

    session, got, clock, track, _ = make({"p1": rows("p1")}, asos=lambda: {"ASOS OUN": rows("o")},
                                          builder=Builder())
    on(session, tts=True)
    session.refresh()
    assert seen == {"ids": {"p1"}, "no_station_pressure": frozenset(), "tts": False}

    track.place(T0, 35.0, -98.1)
    track.place(T0 + timedelta(minutes=20), 35.0, -98.0)
    session.refresh()
    assert seen == {"ids": {"p1", "ASOS OUN"}, "no_station_pressure": frozenset({"ASOS OUN"}), "tts": True}
    assert got[-1] == ("status", "No observations within the storm track's time span")


def test_selected_vehicles_limit_the_trails_and_hidden_ones_never_show():
    selected = []
    hidden = set()
    session, *_ = make({"p1": rows("p1"), "p2": rows("p2"), "p3": rows("p3")},
                       selected=lambda: selected, hidden=lambda vid: vid in hidden)
    assert set(session.shown_observations()) == {"p1", "p2", "p3"}
    selected.extend(["p1", "p2"])
    hidden.add("p2")
    assert set(session.shown_observations()) == {"p1"}


def test_rebuilds_are_coalesced_and_run_once():
    session, got, _, _, later = make({"p1": rows("p1")})
    on(session)
    assert not session.pending
    session.request()
    session.request(T0)                     # a clock tick doesn't start another
    assert session.pending and len(later.calls) == 1 and later.calls[0][0] == 0.25
    later.run()
    assert not session.pending and got and got[0][0] == "built"
    session.request()
    assert len(later.calls) == 1            # and can be asked again


def test_stop_drops_a_pending_rebuild():
    session, got, _, _, later = make({"p1": rows("p1")})
    on(session)
    session.request()
    session.stop()
    later.run()
    session.request()
    assert got == [] and not later.calls


def test_track_changed_reports_availability_and_asks_for_a_rebuild():
    session, got, _, _, later = make()
    session.track_changed(object())
    session.track_changed(None)
    assert [g for g in got if g[0] == "track_available"] == [("track_available", True),
                                                             ("track_available", False)]
    assert session.pending and len(later.calls) == 1


def test_merge_prefers_one_second_data_then_trailers_then_history():
    dense = rows("p1")
    trailer = rows("CLAMPS1")
    found = merge_observations({"p1": dense},
                               {"CLAMPS1": trailer, "p1": rows("x")},
                               {"p1": rows("old"), "p2": rows("p2"), "p3": [], "CLAMPS1": rows("c")})
    assert found["p1"] is dense and found["CLAMPS1"] is trailer
    assert set(found) == {"p1", "p2", "CLAMPS1"}


def test_options_default_to_off():
    assert TrailSession(lambda: T0, lambda: {}).options == TrailOptions()
