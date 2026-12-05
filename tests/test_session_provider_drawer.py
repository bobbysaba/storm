"""ProviderDrawerSession: the vehicles a provider's drawer shows, and its soundings rows."""
from datetime import datetime, timezone
from types import SimpleNamespace

from core.events import Event
from core.observation import Observation
from session.provider_drawer import ProviderDrawerSession

T = datetime(2023, 6, 9, 20, tzinfo=timezone.utc)


class Reader:
    def __init__(self):
        self.vehicle_position = Event()
        self.resent = []
        self.histories = {}
        self.fresh = set()

    def resend(self, when):
        self.resent.append(when)

    def has_fresh_observation(self, vehicle_id, when):
        return vehicle_id in self.fresh

    def observations_by_vehicle(self):
        return self.histories

    def vehicle_histories(self):
        return self.histories


class Surface:
    def __init__(self, rows):
        self.rows = rows
        self.installed = None

    def at(self, key, when):
        return self.rows[key]

    def install(self, rows):
        self.installed = rows


class Soundings:
    uas_name = "CopterSonde"

    def __init__(self):
        self.calls = []

    def fetch_provider_sounding(self):
        self.calls.append("sounding")

    def fetch_retrievals(self):
        self.calls.append("retrievals")

    def fetch_uas(self):
        self.calls.append("uas")


def make(team=False, shown=(), message="", surface=None):
    soundings = Soundings()
    drawer = SimpleNamespace(label="NSSL", soundings=soundings)
    guests, started, resent = [], [], []

    def make_guest():
        guest = SimpleNamespace(mqtt=Reader(), dense=Reader(), surface=surface, shown={}, tracks_loaded=False)
        guests.append(guest)
        return guest

    session = ProviderDrawerSession(
        drawer, team=team, tag="NSSL", current_time=lambda: T, shown=lambda: list(shown),
        message_now=lambda: message, resend_team=resent.append, make_guest=make_guest,
        start_guest=started.append)
    got = []
    for name in ProviderDrawerSession.EVENTS:
        getattr(session, name).connect(lambda *a, _n=name: got.append((_n, *a)))
    return session, got, SimpleNamespace(guests=guests, started=started, resent=resent, soundings=soundings)


def obs(vehicle_id="probe1"):
    return Observation(vehicle_id, 35.0, -97.0, T)


def test_the_teams_provider_starts_on_and_a_guest_starts_off():
    assert make(team=True)[0].vehicles_on and not make(team=False)[0].vehicles_on


def test_turning_a_guests_vehicles_on_loads_them_once():
    session, got, seen = make()
    session.item_toggled("vehicles", True)
    assert session.vehicles_on and len(seen.guests) == 1 and seen.started == seen.guests
    assert ("message", "Loading NSSL vehicles…") in got and ("trails",) in got
    session.item_toggled("lidar", True)
    session.item_toggled("lidar", False)
    assert len(seen.guests) == 1


def test_lidar_and_soundings_load_the_truck_track_without_showing_vehicles():
    session, got, seen = make()
    session.item_toggled("lidar", True)
    assert len(seen.guests) == 1 and not session.vehicles_on
    assert ("message", "Loading NSSL vehicles…") not in got
    session.item_toggled("lidar", False)
    assert len(seen.guests) == 1


def test_the_teams_own_provider_has_no_guest():
    session, _, seen = make(team=True)
    session.load_guest()
    assert session.guest is None and seen.guests == []


def test_turning_the_teams_vehicles_off_hides_them_all_and_on_sends_them_again():
    session, got, seen = make(team=True, shown=["probe1", "NSSL x", "CLAMPS1"])
    session.set_vehicles(False)
    assert [g[1] for g in got if g[0] == "hide_vehicle"] == ["probe1", "NSSL x", "CLAMPS1"]
    assert not [g for g in got if g[0] == "drop_scans"]
    session.set_vehicles(True)
    assert seen.resent == [T]


def test_turning_a_guests_vehicles_off_hides_its_tagged_ones_and_drops_its_scans():
    session, got, _ = make(shown=["NSSL probe1", "wx1"])
    session.vehicles_on = True
    session.set_vehicles(False)
    assert [g[1] for g in got if g[0] == "hide_vehicle"] == ["NSSL probe1"]
    assert ("drop_scans", "NSSL") in got


def test_turning_a_loaded_guests_vehicles_back_on_sends_them_again():
    session, got, seen = make()
    session.load_guest()
    guest = session.guest
    guest.shown["a"] = object()
    session.set_vehicles(True)
    assert guest.mqtt.resent == [T] and guest.dense.resent == [T] and guest.shown == {}


def test_a_guests_positions_show_tagged_unless_a_fresher_one_second_obs_exists():
    session, got, _ = make()
    session.load_guest()
    session.on_position(obs())
    assert not [g for g in got if g[0] == "vehicle"]            # VEHICLES off
    session.vehicles_on = True
    session.on_position(obs())
    assert got[-1][0] == "vehicle" and got[-1][1].vehicle_id == "NSSL probe1"
    got.clear()
    session.guest.dense.fresh.add("probe1")
    session.on_position(obs())
    assert got == []
    session.on_dense_position(obs())
    assert got[-1][1].vehicle_id == "NSSL probe1"
    session.guest.dense.fresh.clear()
    got.clear()
    session.on_dense_position(obs())
    assert got == []


def test_a_guests_scan_sectors_are_tagged_copies():
    session, got, _ = make()
    session.vehicles_on = True
    scan = SimpleNamespace(vehicle_id="probe1", azimuth=1)
    session.on_scan_sector(scan)
    name, tagged = got[-1]
    assert name == "scan" and tagged.vehicle_id == "NSSL probe1" and scan.vehicle_id == "probe1"
    got.clear()
    session.vehicles_on = False
    session.on_scan_sector(scan)
    assert got == []


def test_a_backward_jump_clears_the_guests_vehicles_and_scans():
    session, got, _ = make(shown=["NSSL probe1", "wx1"])
    session.clear_vehicles()
    assert got == [("hide_vehicle", "NSSL probe1"), ("drop_scans", "NSSL")]


def test_loaded_tracks_report_how_many_have_one_second_obs():
    session, got, _ = make(message="Loading NSSL vehicles…")
    session.load_guest()
    session.tracks_loaded({"a", "b"})
    assert session.guest.tracks_loaded and got[-1] == ("message", "NSSL vehicles: 2 with one-second obs")
    session.tracks_loaded(set())
    assert got[-1] == ("message", "NSSL vehicles: no one-second obs this date")


def test_loaded_tracks_leave_a_message_that_is_not_theirs():
    session, got, _ = make(message="Radar: loading KTLX…")
    session.load_guest()
    session.tracks_loaded({"a"})
    assert not [g for g in got if g[0] == "message"]


def test_the_guest_track_is_one_second_data_else_recorded_positions():
    session, _, _ = make()
    assert session.guest_track("lid1") == []
    session.load_guest()
    session.guest.mqtt.histories = {"lid1": ["mqtt"]}
    assert session.guest_track("lid1") == ["mqtt"]
    session.guest.dense.histories = {"lid1": ["dense"]}
    assert session.guest_track("lid1") == ["dense"]
    assert session.guest_track("nobody") == []


def test_surface_playback_shows_tagged_obs_and_hides_a_station_with_none():
    here, gone = obs("a"), None
    surface = Surface({"a": here, "b": gone})
    session, got, _ = make(surface=surface)
    session.vehicles_on = True
    session.load_guest()
    got.clear()
    session.update_surface(T)
    assert ("hide_vehicle", "NSSL b") in got
    shown = [g for g in got if g[0] == "vehicle"]
    assert len(shown) == 1 and shown[0][1].vehicle_id == "NSSL a"
    got.clear()
    session.update_surface(T)                                    # unchanged: nothing sent again
    assert [g for g in got if g[0] == "vehicle"] == []
    session.surface_loaded({"rows": 1})
    assert surface.installed == {"rows": 1}


def test_surface_playback_waits_for_vehicles_to_be_on():
    surface = Surface({"a": obs("a")})
    session, got, _ = make(surface=surface)
    session.load_guest()
    session.update_surface(T)
    assert got == []


def test_the_soundings_rows_say_what_they_fetch():
    session, got, seen = make()
    session.item_requested("sounding")
    session.item_requested("retrievals")
    session.item_requested("uas")
    assert seen.soundings.calls == ["sounding", "retrievals", "uas"]
    assert [g[1] for g in got if g[0] == "message"] == [
        "Fetching NSSL radiosondes…", "Fetching NSSL retrievals…", "Fetching CopterSonde profiles…"]
    assert len(seen.guests) == 1                                 # the radiosondes sit on the truck's track


def test_uas_sites_are_said_and_listed():
    session, got, _ = make()
    session.uas_ready({"A": 1, "B": 2})
    assert got == [("uas_sets", {"A": 1, "B": 2}), ("message", "CopterSonde: 2 site(s)")]
    got.clear()
    session.uas_ready({})
    assert got[-1] == ("message", "CopterSonde: no ascents by 20:00Z on 2023-06-09")
