"""LoopSession: the loop time, and what satellite and vehicles do with it. No Qt."""
from datetime import datetime, timedelta, timezone

import pytest

from core.vehicle import Vehicle
from session.loop import RADAR, SATELLITE, LoopSession, Playback, nearest

T0 = datetime(2026, 5, 20, 21, 0, tzinfo=timezone.utc)


def _t(minutes: float) -> datetime:
    return T0 + timedelta(minutes=minutes)


class Frame:
    def __init__(self, t, png=b"x"):
        self.timestamp = t
        self.png = png


class Inputs:
    def __init__(self):
        self.radar_on = True
        self.radar = Playback([_t(m) for m in (0, 5, 10, 15)], 3)
        self.mode = "conus"
        self.frames = {"conus": [Frame(_t(m), png=b"") for m in (-10, 0, 10)]}
        self.satellite = Playback([_t(m) for m in (-10, 0, 10)], 2)
        self.shown = []

    def radar_enabled(self):
        return self.radar_on

    def radar_playback(self):
        return self.radar

    def satellite_mode(self):
        return self.mode

    def satellite_frames(self, mode):
        return self.frames.get(mode, [])

    def satellite_playback(self):
        return self.satellite

    def vehicles(self):
        return self.shown


class Spy:
    def __init__(self, session):
        self.log = []
        for name in session.EVENTS:
            getattr(session, name).connect(lambda *a, n=name: self.log.append((n, *a)))

    def names(self):
        return [e[0] for e in self.log]

    def last(self, name):
        return next(e[1:] for e in reversed(self.log) if e[0] == name)


@pytest.fixture
def inputs():
    return Inputs()


@pytest.fixture
def loop(inputs):
    s = LoopSession(inputs)
    s.spy = Spy(s)
    s.update_satellite_sync()
    s.spy.log.clear()
    return s


def _pause_radar(inputs, loop, frame):
    inputs.radar = Playback(inputs.radar.times, frame)
    loop.publish_radar()


# ── driver and time ─────────────────────────────────────────────────

def test_nearest_picks_the_closest_either_side():
    assert nearest([_t(0), _t(5), _t(10)], _t(6)) == 1
    assert nearest([_t(0), _t(5)], _t(4)) == 1
    assert nearest([], _t(0)) is None


def test_playback_loop_time_only_when_playing_or_off_latest():
    assert Playback([_t(0), _t(5)], 1).loop_time is None
    assert Playback([_t(0), _t(5)], 0).loop_time == _t(0)
    assert Playback([_t(0), _t(5)], 1, looping=True).loop_time == _t(5)
    assert Playback([], 0, looping=True).loop_time is None


def test_driver_is_radar_then_satellite_then_none(loop, inputs):
    assert loop.driver() == RADAR
    inputs.radar_on = False
    assert loop.driver() == SATELLITE
    inputs.mode = ""
    assert loop.driver() is None


def test_scrub_target_is_the_drivers_nearest_frame(loop, inputs):
    assert loop.scrub_target(_t(6)) == (RADAR, 1)
    inputs.radar_on = False
    assert loop.scrub_target(_t(7)) == (SATELLITE, 2)


def test_paused_radar_frame_is_the_loop_time_and_shows_the_chip(loop, inputs):
    _pause_radar(inputs, loop, 1)
    assert loop.loop_time == _t(5)
    assert loop.spy.last("chip") == ("◷ LOOP 21:05Z",)
    _pause_radar(inputs, loop, 3)
    assert loop.loop_time is None and loop.spy.last("chip") == (None,)


def test_radar_off_clears_a_radar_time_but_not_the_satellite_one(loop, inputs):
    _pause_radar(inputs, loop, 1)
    inputs.radar_on = False
    loop.radar_toggled()
    assert loop.loop_time is None
    inputs.satellite = Playback(inputs.satellite.times, 0)
    loop.publish_satellite()
    assert (loop.loop_time, loop.source) == (_t(-10), SATELLITE)
    loop.publish_radar()                      # radar is off and isn't the source
    assert loop.loop_time == _t(-10)


def test_satellite_does_not_publish_while_radar_drives(loop, inputs):
    inputs.satellite = Playback(inputs.satellite.times, 0)
    loop.publish_satellite()
    assert loop.loop_time is None


def test_return_to_live_goes_to_the_source(loop, inputs):
    _pause_radar(inputs, loop, 1)
    loop.return_to_live()
    assert loop.spy.last("go_live") == (RADAR,)


# ── satellite follows ───────────────────────────────────────────────

def test_satellite_is_synced_while_radar_drives(loop, inputs):
    inputs.radar_on = False
    loop.update_satellite_sync()
    assert loop.spy.last("satellite_synced") == (False,)
    inputs.radar_on = True
    loop.update_satellite_sync()
    assert loop.spy.last("satellite_synced") == (True,)


def test_satellite_shows_the_frame_at_the_loop_time(loop, inputs):
    _pause_radar(inputs, loop, 1)                       # 21:05
    loop.on_time_changed(loop.loop_time, RADAR)
    idx, frame, render = loop.spy.last("satellite_frame")
    assert idx == 1 and frame is inputs.frames["conus"][1] and render
    assert loop.ready_to_step() is False                # CONUS tiles are loading


def test_same_frame_is_not_drawn_twice(loop, inputs):
    loop.on_time_changed(_t(6), RADAR)
    loop.on_time_changed(_t(7), RADAR)
    assert [e[3] for e in loop.spy.log if e[0] == "satellite_frame"] == [True, False]


def test_no_frame_close_enough_dims_then_undims(loop, inputs):
    inputs.frames["conus"] = [Frame(_t(-30))]
    loop.on_time_changed(_t(0), RADAR)
    assert "satellite_no_frame" in loop.spy.names() and loop.spy.last("satellite_dim") == (True,)
    inputs.frames["conus"] = [Frame(_t(-1))]
    loop.satellite_changed("conus")
    assert loop.spy.last("satellite_dim") == (False,)


def test_back_to_live_restores_the_newest_frame(loop, inputs):
    loop.on_time_changed(_t(5), RADAR)
    loop.on_time_changed(None, RADAR)
    idx, frame = loop.spy.last("satellite_live")
    assert idx == 2 and frame is inputs.frames["conus"][-1]


def test_new_frames_repick_only_while_following(loop, inputs):
    loop.satellite_changed("conus")                     # live and not following
    assert "satellite_frame" not in loop.spy.names()
    _pause_radar(inputs, loop, 1)
    loop.on_time_changed(loop.loop_time, RADAR)
    loop.spy.log.clear()
    loop.satellite_changed("conus")
    assert loop.spy.last("satellite_frame")[2] is True  # redrawn: the frames changed
    loop.spy.log.clear()
    loop.satellite_changed("meso1")                     # not the sector on screen
    assert loop.spy.log == []


def test_satellite_driven_loop_does_not_move_the_satellite(loop, inputs):
    inputs.radar_on = False
    loop.update_satellite_sync()
    loop.spy.log.clear()
    loop.on_time_changed(_t(0), SATELLITE)
    assert "satellite_frame" not in loop.spy.names()


# ── vehicles follow ─────────────────────────────────────────────────

def _truck(vid, fixes):
    v = Vehicle(vid, fixes[0][1], -97.0)
    for m, lat in fixes:
        v.track.append(_t(m).timestamp(), lat, -97.0)
    return v


def test_vehicles_follow_only_when_enabled(loop, inputs):
    inputs.shown = [_truck("truck1", [(0, 35.0), (5, 35.5), (15, 36.0)])]
    _pause_radar(inputs, loop, 1)
    loop.on_time_changed(loop.loop_time, RADAR)
    assert "vehicle_past" not in loop.spy.names()
    loop.set_vehicles(True)
    loop.on_time_changed(loop.loop_time, RADAR)
    assert "vehicles_past" in loop.spy.names()
    vid, lat, lon, label = loop.spy.last("vehicle_past")
    assert (vid, label) == ("truck1", "21:05Z") and lat == pytest.approx(35.5)


def test_vehicle_without_a_fix_yet_is_hidden_once_then_restored(loop, inputs):
    inputs.shown = [_truck("late", [(12, 35.0)])]
    loop.set_vehicles(True)
    loop.set_time(_t(5))
    loop.follow_vehicles()
    loop.follow_vehicles()
    assert loop.spy.names().count("vehicle_gone") == 1
    loop.set_time(None)
    loop.follow_vehicles()
    assert "vehicles_live" in loop.spy.names() and not loop.vehicles_shown
    loop.follow_vehicles()
    assert loop.spy.names().count("vehicles_live") == 1


def test_turning_sync_off_sends_vehicles_home(loop, inputs):
    inputs.shown = [_truck("truck1", [(0, 35.0)])]
    loop.set_vehicles(True)
    loop.set_time(_t(5))
    loop.follow_vehicles()
    assert loop.vehicles_shown
    loop.set_enabled(False)
    loop.follow_vehicles()
    assert not loop.vehicles_shown
