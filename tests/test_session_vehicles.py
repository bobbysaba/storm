"""VehicleSession: what is shown, followed and selected, and the scan footprints."""
from datetime import datetime, timedelta, timezone

from core.live_vehicles import HIDE_AFTER_MIN, LiveVehicles
from core.observation import Observation
from core.scan_sector import ScanSector
from core.vehicle_history import VehicleHistoryStore
from session.vehicles import SCAN_MOVE_FIXES_TO_STOP, VehicleSession

NOW = datetime(2026, 5, 1, 20, 0, tzinfo=timezone.utc)
OWN = "me"


def obs(vid=OWN, lat=35.0, lon=-97.0, minutes_ago=0.0, temp=20.0):
    return Observation(vid, lat, lon, NOW - timedelta(minutes=minutes_ago), temperature_c=temp)


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def make(**kw):
    clock = kw.pop("clock", None) or Clock()
    hidden = kw.pop("hidden", set())
    live = LiveVehicles(VehicleHistoryStore(None))
    session = VehicleSession(live, OWN, "truck", home=(36.0, -98.0), publish_interval_s=1.0,
                             now=lambda: NOW, hidden=lambda vid: vid in hidden, clock=clock, **kw)
    got = []
    for name in VehicleSession.EVENTS:
        getattr(session, name).connect(lambda *a, _n=name: got.append((_n, *a)))
    return session, got, clock


def names(got):
    return [g[0] for g in got]


def scan(vid=OWN, follow=False, active=True, lat=35.0, lon=-97.0):
    return ScanSector(vid, active, "point", lat, lon, follow_vehicle=follow)


# ── observations ────────────────────────────────────────────────────────

def test_an_observation_shows_the_vehicle_with_its_history():
    session, got, _ = make()
    session.update(obs("other"))
    assert names(got) == ["vehicle_shown"]
    vehicle, history = got[0][1:]
    assert vehicle.id == "other" and history is not None
    assert "other" in session.vehicles


def test_the_own_vehicle_keeps_no_history_and_the_configured_icon():
    session, got, _ = make()
    session.update(obs(OWN))
    vehicle, history = got[0][1:]
    assert history is None and vehicle.icon_type == "truck"


def test_an_old_observation_hides_instead_of_showing():
    session, got, _ = make()
    session.update(obs("other"))
    got.clear()
    session.update(obs("other", minutes_ago=HIDE_AFTER_MIN + 1))
    assert names(got) == ["vehicle_hidden"] and got[0][1] == "other"
    assert "other" not in session.vehicles


def test_hiding_a_vehicle_that_is_not_there_says_nothing():
    session, got, _ = make()
    session.update(obs("other", minutes_ago=HIDE_AFTER_MIN + 1))
    session.hide("nobody")
    assert got == []


def test_a_vehicle_switched_off_elsewhere_is_not_shown():
    session, got, _ = make(hidden={"NSSL probe1"})
    session.update(obs("NSSL probe1"))
    assert got == [] and not session.vehicles


def test_age_tiers_labels_and_sort_key():
    session, _, _ = make()
    assert session.age_tier(obs(minutes_ago=0.5)) == 0
    assert session.age_tier(obs(minutes_ago=2)) == 1
    assert session.age_tier(obs(minutes_ago=4)) == 2
    assert session.age_tier(obs(minutes_ago=30)) == 3
    assert session.age_label(obs(minutes_ago=0.2)) == "<1m"
    assert session.age_label(obs(minutes_ago=12)) == "12m"
    session.update(obs("a", minutes_ago=2))
    assert session.status_key(session.vehicles["a"]) == 1
    assert session.status_key(type("V", (), {"latest_obs": None})()) == 4


def test_the_own_vehicle_echoing_back_is_ignored_unless_monitoring():
    assert not make()[0].accepts_remote(obs(OWN))
    assert make()[0].accepts_remote(obs("other"))
    assert make(monitor=True)[0].accepts_remote(obs(OWN))


def test_local_obs_publish_at_most_once_per_interval():
    session, got, clock = make()
    session.publish_local(obs())
    session.publish_local(obs())
    clock.t += 0.5
    session.publish_local(obs())
    clock.t += 0.6
    session.publish_local(obs())
    assert names(got) == ["publish_obs", "publish_obs"]


# ── follow and selection ────────────────────────────────────────────────

def test_follow_target_prefers_own_then_selected_then_the_only_one():
    session, _, _ = make()
    assert session.follow_target() is None
    session.update(obs("a"))
    assert session.follow_target() == "a"
    session.update(obs("b"))
    assert session.follow_target() is None
    session.toggle_selected("b")
    assert session.follow_target() == "b"
    session.update(obs(OWN))
    assert session.follow_target() == OWN


def test_the_map_follows_live_fixes_of_the_target_unless_paused():
    session, got, _ = make()
    session.update(obs(OWN))
    session.set_follow(True)
    got.clear()
    session.update(obs(OWN, lat=35.5, lon=-97.5))
    assert ("follow_move", 35.5, -97.5) in got
    got.clear()
    session.update(obs(OWN, lat=36.0), paused=True)
    assert "follow_move" not in names(got)
    got.clear()
    session.update(obs("other"))
    assert "follow_move" not in names(got)


def test_dragging_the_map_stops_following_once():
    session, got, _ = make()
    session.user_dragged()
    assert got == []
    session.set_follow(True)
    session.user_dragged()
    assert not session.follow_mode
    assert [g for g in got if g[0] == "follow"] == [("follow", True), ("follow", False)]


def test_recenter_follows_again_from_where_the_vehicle_is():
    session, got, _ = make()
    session.update(obs(OWN, lat=35.2, lon=-97.2))
    got.clear()
    session.recenter()
    assert session.follow_mode
    assert got == [("follow", True), ("follow_move", 35.2, -97.2)]


def test_selection_toggles_and_a_hidden_vehicle_leaves_it():
    session, got, _ = make()
    session.update(obs("a"))
    session.update(obs("b"))
    session.toggle_selected("a")
    session.toggle_selected("b")
    session.toggle_selected("a")
    assert session.selected == ["b"]
    session.select_first("a")
    assert session.selected == ["a", "b"]
    got.clear()
    session.hide("a")
    assert session.selected == ["b"]
    assert names(got) == ["selection_changed", "vehicle_hidden"]


# ── scan sectors ────────────────────────────────────────────────────────

def test_scan_origin_is_the_running_scan_then_the_vehicle_then_home():
    session, got, _ = make()
    assert session.scan_origin() == (36.0, -98.0, True)
    assert names(got) == ["notice"]
    session.update(obs(OWN, lat=35.1, lon=-97.1))
    got.clear()
    assert session.scan_origin() == (35.1, -97.1, False)
    session.start_scan(scan(lat=34.0, lon=-96.0))
    assert session.scan_origin() == (34.0, -96.0, False)


def test_starting_and_stopping_a_scan_publishes_and_redraws():
    session, got, _ = make()
    first = scan()
    session.start_scan(first)
    assert names(got) == ["scans_changed", "publish_scan", "local_scan_changed"]
    assert got[0][1] == [first]
    got.clear()
    session.stop_scan("done")
    assert names(got) == ["publish_scan", "scans_changed", "local_scan_changed", "notice"]
    assert got[0][1].active is False and got[0][1].vehicle_id == OWN
    assert got[1][1] == [] and got[3][1] == "done"
    assert session.local_scan is None


def test_stopping_with_no_scan_only_redraws():
    session, got, _ = make()
    session.stop_scan("never")
    assert names(got) == ["scans_changed", "local_scan_changed"]


def test_a_remote_scan_comes_and_goes_and_our_own_echo_is_ignored():
    session, got, _ = make()
    session.receive_scan(scan("other"))
    assert list(session.scans) == ["other"]
    session.receive_scan(scan(OWN))
    assert list(session.scans) == ["other"]
    session.receive_scan(scan("other", active=False))
    assert session.scans == {}
    assert names(got) == ["scans_changed", "scans_changed"]


def test_a_viewer_does_show_scans_of_its_own_id():
    session, _, _ = make(viewer=True)
    session.receive_scan(scan(OWN))
    assert OWN in session.scans


def test_drop_scans_by_prefix_or_all():
    session, got, _ = make(archive=True)
    for vid in ("NSSL a", "NSSL b", "wx1"):
        session.receive_scan(scan(vid))
    got.clear()
    session.drop_scans("NSSL")
    assert list(session.scans) == ["wx1"] and names(got) == ["scans_changed"]
    session.drop_scans()
    assert session.scans == {}


def test_a_following_scan_moves_with_the_vehicle_and_publishes_throttled():
    session, got, clock = make()
    session.update(obs(OWN))
    session.start_scan(scan(follow=True))
    got.clear()
    session.update(obs(OWN, lat=35.1, lon=-97.1))
    assert session.local_scan.lat == 35.1
    assert names(got).count("scans_changed") == 1 and "publish_scan" not in names(got)
    clock.t += 1.5
    got.clear()
    session.update(obs(OWN, lat=35.2, lon=-97.2))
    assert "publish_scan" in names(got)


def test_a_stationary_scan_stops_after_the_vehicle_stays_away():
    session, got, _ = make()
    session.start_scan(scan())
    got.clear()
    for _ in range(SCAN_MOVE_FIXES_TO_STOP - 1):
        session.update(obs(OWN, lat=36.0))
    assert session.local_scan is not None
    session.update(obs(OWN, lat=35.0))                  # back at the point: the count starts over
    for _ in range(SCAN_MOVE_FIXES_TO_STOP - 1):
        session.update(obs(OWN, lat=36.0))
    assert session.local_scan is not None
    session.update(obs(OWN, lat=36.0))
    assert session.local_scan is None
    assert ("notice", "Scan stopped: vehicle moved away from the collection point") in got


def test_hiding_a_vehicle_takes_its_scan_with_it():
    session, got, _ = make()
    session.update(obs("a"))
    session.receive_scan(scan("a"))
    got.clear()
    session.hide("a")
    assert names(got) == ["scans_changed", "local_scan_changed", "vehicle_hidden"]
    assert session.scans == {}
