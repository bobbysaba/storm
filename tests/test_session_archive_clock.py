"""ArchiveClockSession: step sizes, the scan buttons, and where the timeline ends."""
from datetime import datetime, timedelta, timezone

from archive.session import session_bounds
from archive.time_controller import TimeControllerFeed
from session.archive_clock import ArchiveClockSession


def _t(hour, minute=0, second=0, day=16):
    return datetime(2026, 4, day, hour, minute, second, tzinfo=timezone.utc)


def make(at=_t(12)):
    clock = TimeControllerFeed(at)
    session = ArchiveClockSession(clock, opened=at)
    got = []
    for name in ArchiveClockSession.EVENTS:
        getattr(session, name).connect(lambda *a, _n=name: got.append((_n, *a)))
    return session, clock, got


SCANS = ["2026-04-16T11:45:00Z", "2026-04-16T11:52:00Z", "2026-04-16T12:03:00Z", "2026-04-16T12:10:00Z"]


def test_steps_are_ten_seconds_and_a_minute():
    session, clock, _ = make()
    session.step_back()
    assert clock.current_time == _t(11, 59, 50)
    session.step_forward()
    session.skip_end()
    assert clock.current_time == _t(12, 1)
    session.skip_start()
    assert clock.current_time == _t(12, 0)


def test_precision_steps_are_a_second_and_ten_seconds():
    session, clock, got = make()
    session.set_precision(True)
    assert got == [("precision", True)]
    session.skip_start()
    session.step_back()
    assert clock.current_time == _t(11, 59, 49)
    session.step_forward()
    session.skip_end()
    assert clock.current_time == _t(12, 0)


def test_precision_playback_is_one_second_ticks():
    session, clock, _ = make()
    session.set_precision(True)
    assert clock.speed == 1 and clock._timer.interval_ms == 1000
    session.set_precision(False)
    assert not session.precise and clock._timer.interval_ms == 500


def test_a_step_pauses_playback():
    session, clock, _ = make()
    clock.play()
    session.step_forward()
    assert not clock.is_playing


def test_scrubbing_pauses_and_goes_there():
    session, clock, _ = make()
    clock.play()
    start, _ = clock.window
    session.scrub(3600)
    assert not clock.is_playing and clock.current_time == start + timedelta(hours=1)


def test_a_slider_position_is_a_time_from_the_window_start():
    session, clock, _ = make()
    assert session.time_at(90) == clock.window[0] + timedelta(seconds=90)


def test_scan_buttons_do_nothing_before_the_index_loads():
    session, clock, _ = make()
    session.jump_to_scan(1)
    assert clock.current_time == _t(12)


def test_the_scan_index_is_kept_and_announced():
    session, clock, got = make()
    session.set_scan_times(SCANS)
    assert session.scan_times[0] == _t(11, 45) and got == [("scan_index", session.scan_times)]


def test_scan_buttons_land_on_the_nearest_scan_and_pause():
    session, clock, _ = make()
    session.set_scan_times(SCANS)
    clock.play()
    session.jump_to_scan(-1)
    assert clock.current_time == _t(11, 52) and not clock.is_playing
    session.jump_to_scan(1)
    assert clock.current_time == _t(12, 3)
    session.jump_to_scan(1)
    assert clock.current_time == _t(12, 10)
    session.jump_to_scan(1)                                   # past the last one: stays
    assert clock.current_time == _t(12, 10)


def test_renudge_says_the_time_again():
    session, clock, _ = make()
    times = []
    clock.time_changed.connect(times.append)
    session.renudge()
    assert times == [_t(12)]


# ── the timeline's end ──────────────────────────────────────

def test_the_end_waits_for_the_history():
    session, clock, got = make(_t(20, day=27))
    end = clock.window[1]
    assert session.fit_window(None) is None and clock.window[1] == end and got == []


def test_the_end_waits_for_one_second_tracks_that_are_loading():
    session, clock, got = make(_t(20, day=27))
    end = clock.window[1]
    assert session.fit_window([_t(21, day=27)], None, waiting_for_vehicle_obs=True) is None
    assert clock.window[1] == end


def test_the_end_follows_the_last_activity_plus_the_margin():
    session, clock, got = make(_t(20, day=27))
    end = session.fit_window([_t(21, day=27)], [_t(2, day=28)])
    assert end == _t(2, 30, day=28) and clock.window[1] == end
    assert got == [("window_fitted", end, 2)]


def test_with_no_activity_the_session_keeps_its_full_utc_day():
    session, clock, got = make(_t(20, day=27))
    assert session.fit_window([]) == _t(0, day=28)
    start, cap = session_bounds(_t(20, day=27))
    assert clock.window[1] == min(cap, start + timedelta(days=1))
