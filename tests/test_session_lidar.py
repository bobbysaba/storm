"""LidarSession: which lidars have files, where each scanned, the one picked and its sweep."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import numpy as np

from core.lidar_scans import classify_scans
from providers.nssl.archive.raw_lidar_archive_fetcher import KNOWN_RAW_LIDAR_SOURCES, LidarAsset
from session.lidar import LidarSession

UTC = timezone.utc
T0 = datetime(2023, 6, 9, 20, 0, tzinfo=UTC)
SPAN = (datetime(2023, 6, 9, 12, 0, tzinfo=UTC), T0 + timedelta(hours=6))
KTLX = {"site_id": "KTLX", "lat": 35.333, "lon": -97.278}


def _source(instrument):
    return next(s for s in KNOWN_RAW_LIDAR_SOURCES if s.instrument == instrument and s.product == "ppi")


def _rays(instrument="CLAMPS1", starts=(0, 600), lat=35.0, provenance=None):
    """PPI sweeps of 8 rays at the given seconds after T0."""
    t, az = [], []
    for start in starts:
        for i, a in enumerate(range(0, 360, 45)):
            t.append(T0.timestamp() + start + 2 * i)
            az.append(float(a))
    n = len(t)
    scan_number = np.repeat(np.arange(len(starts), dtype=float), 8)
    rays = SimpleNamespace(
        source=_source(instrument), time_epoch=np.array(t), azimuth_deg=np.array(az),
        elevation_deg=np.full(n, 2.0), scan_number=scan_number,
        latitude=np.full(n, lat), longitude=np.full(n, -97.0),
        fields={"velocity": {"units": "m/s"}, "intensity": {"units": ""}},
        provenance=provenance or {"north_referenced": True})
    rays.scans = classify_scans(rays)
    return rays


class Host:
    """What the session is given, and what it did."""

    def __init__(self, **kw):
        self.now = T0 - timedelta(hours=1)
        self.drawer = False
        self.guests = False
        self.waiting = False
        self.waits = []
        self.renders = []
        self.surveyed, self.loaded = [], []
        fetcher = SimpleNamespace(survey=self.surveyed.append, sources=KNOWN_RAW_LIDAR_SOURCES,
                                  load_files=lambda i, a: self.loaded.append((i, a)))
        self.session = LidarSession(
            fetcher, span=lambda: SPAN, drawer_open=lambda: self.drawer,
            has_guests=lambda: self.guests, waiting=lambda: self.waiting,
            schedule=lambda ms, fn: self.waits.append(fn), current_time=lambda: self.now,
            radar_site=lambda: KTLX, spawn=lambda fn, *a: self.renders.append(a), **kw)
        self.session.clock_to.connect(lambda when: setattr(self, "now", when))   # the window moves it
        self.got = []
        for name in LidarSession.EVENTS:
            getattr(self.session, name).connect(lambda *a, _n=name: self.got.append((_n, *a)))

    def events(self, name):
        return [g[1:] for g in self.got if g[0] == name]

    def last(self, name):
        return self.events(name)[-1]


def test_lidar_opens_only_when_the_date_has_files():
    h = Host()
    h.session.assets_ready({})
    assert h.last("button") == (False, "No lidar data for this date")
    assert h.last("status") == ("No lidar data this date",)
    h.session.assets_ready({KNOWN_RAW_LIDAR_SOURCES[4].platform_id: None})
    assert h.last("button") == (False, "Couldn't check for lidar data")
    asset = LidarAsset(_source("CLAMPS1"), "a.cdf")
    h.session.assets_ready({"CLAMPS1-PPI": [asset]})
    assert h.last("button")[0] and h.surveyed == [{"CLAMPS1": [asset]}]
    assert ("lidar-survey", "Loading lidar scans…") in h.events("activity_begin")


def test_nothing_found_closes_an_open_drawer():
    h = Host()
    h.drawer = True
    h.session.assets_ready({})
    assert h.events("uncheck") == [()]


def test_a_guest_providers_lidars_survey_once_lidar_opens_and_its_tracks_are_in():
    """NSSL's lidars without its profile: nothing downloads until LIDAR is
    opened, which loads NSSL's vehicles; the survey then waits for their
    tracks, so the truck's scans are placed."""
    h = Host()
    h.guests, h.waiting = True, True
    asset = LidarAsset(_source("DLTRUCK1"), "a.cdf")
    h.session.assets_ready({"DLTRUCK1-DL1-PPI": [asset]})
    assert h.last("button")[0] and h.surveyed == [] and h.events("activity_begin") == []
    h.drawer = True
    h.session.drawer_toggled(True)
    assert h.events("load_guests") == [()] and h.surveyed == [] and len(h.waits) == 1
    h.waiting = False
    h.waits.pop()()
    assert h.surveyed == [{"DLTRUCK1": [asset]}] and h.events("activity_begin")
    h.session.drawer_toggled(False)
    h.session.drawer_toggled(True)
    assert len(h.surveyed) == 1 and h.events("load_guests") == [()]            # once


def test_the_teams_own_provider_drawer_surveys_at_startup():
    h = Host()
    asset = LidarAsset(_source("DLTRUCK1"), "a.cdf")
    h.session.assets_ready({"DLTRUCK1-DL1-PPI": [asset]})
    assert h.surveyed == [{"DLTRUCK1": [asset]}]


def test_the_survey_waits_for_the_vehicle_tracks():
    h = Host(monotonic=lambda: 1.0)
    h.waiting = True
    h.session.assets = {"CLAMPS1": ["a"]}
    h.session.start_survey(since=0.0)
    assert h.surveyed == [] and len(h.waits) == 1
    h.waiting = False
    h.waits[0]()
    assert h.surveyed == [{"CLAMPS1": ["a"]}]


def test_the_survey_goes_anyway_after_three_minutes():
    h = Host(monotonic=lambda: 500.0)
    h.waiting = True
    h.session.assets = {"CLAMPS1": ["a"]}
    h.session.start_survey(since=0.0)
    assert h.surveyed == [{"CLAMPS1": ["a"]}]


def test_locations_come_from_the_loaded_files_and_show_while_lidar_is_open():
    h = Host()
    h.session.sites_ready({"CLAMPS1": {"lat": 34.98, "lon": -97.52, "description": "NWC"}})
    h.session.file_ready("CLAMPS1", _rays())
    h.session.file_ready("DLTRUCK1", _rays("DLTRUCK1", starts=(0, 3600), lat=35.5))
    assert [loc.key for loc in h.session.locations] == ["CLAMPS1-1", "DLTRUCK1-1"]
    assert h.last("markers") == ([],)                            # LIDAR closed
    h.drawer = True
    h.session.show_locations(True)
    markers = {m["key"]: m for m in h.last("markers")[0]}
    assert markers["CLAMPS1-1"]["label"] == "CLAMPS1" and markers["DLTRUCK1-1"]["label"] == "20:00Z deployment"
    assert "CLAMPS1 trailer · NWC" in markers["CLAMPS1-1"]["hover"]
    assert "fixed site" in markers["CLAMPS1-1"]["hover"]
    assert "Scanning 20:00–20:10Z · 2 PPI scans" in markers["CLAMPS1-1"]["hover"]
    h.session.survey_finished()
    assert h.last("status") == ("Pick a lidar on the map (2 locations)",)
    assert ("lidar-survey",) in h.events("activity_end")
    h.session.show_locations(False)
    assert h.last("markers") == ([],)


def test_scans_before_12z_belong_to_the_previous_evening():
    h = Host()
    h.session.file_ready("CLAMPS1", _rays(starts=(-9 * 3600,)))        # 11:00Z
    assert h.session.locations == []


def test_picking_a_lidar_goes_to_its_first_scan_and_draws_it():
    h = Host()
    h.session.file_ready("CLAMPS1", _rays())
    h.session.large_by["CLAMPS1"] = ["big"]
    h.drawer = True
    h.session.location_clicked("CLAMPS1-1")
    loc = h.session.location
    assert loc.key == "CLAMPS1-1"
    assert h.last("clock_to") == (T0,) and loc.start == T0
    assert h.loaded == [("CLAMPS1", ["big"])]                   # held-back files follow
    (spec,), = [h.last("location_details")]
    assert spec["spans"] == [(T0, T0 + timedelta(seconds=614))]
    assert spec["place"] == "CLAMPS1 trailer · 20:00Z deployment"
    assert "km from KTLX" in spec["details"]
    assert [m["selected"] for m in h.last("markers")[0]] == [True]
    assert h.events("open_scans") == [()] and h.renders == []   # its window; the map only on request
    assert "Lidar: CLAMPS1 trailer · 20:00Z deployment" in h.last("message")[0]
    h.session.draw_toggled(True)                                # the window's "draw on map"
    [(scan, field, intensity, generation)] = h.renders
    assert scan is loc.scans[0] and field == "velocity" and intensity is None
    assert ("lidar-location",) not in h.events("activity_end")
    h.session.render_done({"generation": generation, "png": b"p", "bounds": [1, 2, 3, 4],
                           "metadata": {"scan": "PPI", "field": "velocity", "vmin": -30,
                                        "vmax": 30, "units": "m/s"}})
    assert h.last("image")[0]["png"] == b"p" and h.session.on_map
    assert "velocity -30 … 30 m/s" in h.last("message")[0]
    assert ("lidar-location",) not in h.events("activity_end")  # its held-back files are loading
    h.session.instrument_loaded("CLAMPS1", 1)
    assert ("lidar-location",) in h.events("activity_end")


def test_the_sweep_follows_the_clock_but_isnt_redrawn_needlessly():
    h = Host()
    h.session.file_ready("CLAMPS1", _rays())
    h.session.location_clicked("CLAMPS1-1")
    h.now = T0
    h.session.draw_toggled(True)
    first = h.renders[-1]
    h.session.render_done({"generation": first[3], "error": "x", "quiet": True})
    h.now = T0 + timedelta(seconds=30)                           # same scan held
    h.session.render_sweep()
    assert len(h.renders) == 1
    h.now = T0 + timedelta(seconds=605)                          # the next scan
    h.session.render_sweep()
    assert h.renders[-1][0] is h.session.scans[1]
    # a change while a render is in flight waits for it, then draws the latest
    h.session.min_intensity_changed(1.01)
    assert len(h.renders) == 2 and h.session.render_pending
    stale = h.renders[-1][3]
    h.session.render_done({"generation": stale, "png": b"old", "bounds": [],
                           "metadata": {"scan": "s", "field": "velocity", "vmin": 0, "vmax": 1, "units": ""}})
    assert h.events("image") == [(None,)] or all(i == (None,) for i in h.events("image"))
    assert h.renders[-1][2] == 1.01


def test_hiding_the_scans_clears_the_map():
    h = Host()
    h.session.file_ready("CLAMPS1", _rays())
    h.session.location_clicked("CLAMPS1-1")
    h.session.draw_toggled(True)
    h.got.clear()
    h.session.draw_toggled(False)
    assert h.events("image") == [(None,)] and not h.session.on_map
    generation = h.renders[-1][3]
    h.session.render_done({"generation": generation, "png": b"p", "bounds": [],
                           "metadata": {"scan": "s", "field": "velocity", "vmin": 0, "vmax": 1, "units": ""}})
    assert h.events("image") == [(None,)]                        # a render that was in flight: dropped
    h.session.draw_toggled(True)
    assert len(h.renders) == 2


def test_a_truck_with_an_estimated_heading_says_so():
    h = Host()
    rays = _rays("DLTRUCK1", provenance={"north_referenced": True, "heading_missing_in_file": True,
                                         "truck_heading_estimate_deg": 92.0,
                                         "azimuth_reference": "estimated from the compass"})
    h.session.file_ready("DLTRUCK1", rays)
    h.session.location_clicked("DLTRUCK1-1")
    spec = h.last("location_details")[0]
    assert "estimated from the vehicle compass (~92°)" in spec["details"]
    assert spec["notice"]["azimuth_reference"] == "estimated from the compass"


def test_a_failed_file_of_the_picked_lidar_is_reported():
    h = Host()
    h.session.file_ready("CLAMPS1", _rays())
    h.session.location_clicked("CLAMPS1-1")
    h.got.clear()
    h.session.error("DLTRUCK1: a.cdf: down")
    assert h.events("message") == []
    h.session.error("CLAMPS1: b.cdf: b.cdf is over 768 MB; not downloaded")
    assert h.last("message") == ("Lidar: b.cdf: b.cdf is over 768 MB; not downloaded",)


def test_a_render_failure_is_said_unless_it_is_only_no_scan():
    h = Host()
    h.session.file_ready("CLAMPS1", _rays())
    h.session.location_clicked("CLAMPS1-1")
    h.session.draw_toggled(True)
    h.got.clear()
    h.session.render_done({"generation": h.session.generation, "error": "no PPI scan now", "quiet": True})
    assert h.events("message") == [] and h.events("image") == [(None,)]
    h.session.drawn_key = None
    h.session.render_sweep()
    h.got.clear()
    h.session.render_done({"generation": h.session.generation, "error": "bad file"})
    assert h.last("message") == ("Lidar: bad file",)


def test_the_background_render_builds_the_png_and_describes_the_scan():
    seen = []

    def renderer(scan, field, intensity):
        seen.append((scan, field, intensity))
        return b"png", [1, 2, 3, 4], {"field": field, "vmin": 0, "vmax": 1, "units": ""}

    h = Host(renderer=renderer)
    h.session.file_ready("CLAMPS1", _rays())
    h.session.location_clicked("CLAMPS1-1")
    h.session.draw_toggled(True)
    (scan, field, intensity, generation), = h.renders
    h.session._render(scan, field, intensity, generation)
    assert seen == [(scan, "velocity", None)]
    assert h.last("image")[0]["metadata"]["scan"] == scan.describe()


def test_the_background_render_reports_a_bad_sweep():
    def renderer(scan, field, intensity):
        raise ValueError("no gates")

    h = Host(renderer=renderer)
    h.session.file_ready("CLAMPS1", _rays())
    h.session.location_clicked("CLAMPS1-1")
    h.session.draw_toggled(True)
    (scan, field, intensity, generation), = h.renders
    h.session._render(scan, field, intensity, generation)
    assert h.last("message") == ("Lidar: no gates",)


def test_a_location_that_grows_with_a_new_file_keeps_being_the_picked_one():
    h = Host()
    h.session.file_ready("CLAMPS1", _rays(starts=(0,)))
    h.session.location_clicked("CLAMPS1-1")
    h.got.clear()
    h.session.file_ready("CLAMPS1", _rays(starts=(300,)))
    assert h.session.location is not None
    assert h.events("location_details")


def test_names_and_markers_come_from_the_sources():
    named = SimpleNamespace(instrument="VAN", mobile=True, name="Lidar van", marker="Van")
    plain = SimpleNamespace(instrument="L2", mobile=False)
    session = LidarSession(SimpleNamespace(sources=[named, plain]), span=lambda: SPAN)
    van = SimpleNamespace(instrument="VAN", place="", deployment="22:03Z deployment")
    site = SimpleNamespace(instrument="L2", number=1, place="the field")
    assert (session.marker_label(van), session.marker_label(site)) == ("22:03Z deployment", "L2")
    assert session.place(van) == "Lidar van · 22:03Z deployment"
    assert session.place(site) == "L2 · the field"


def test_stares_alone_open_the_drawer_and_say_which_lidars():
    from providers.nssl.archive.lidar_stare_archive_fetcher import KNOWN_STARE_SOURCES

    class Stares:
        sources = KNOWN_STARE_SOURCES

        def name(self, instrument):
            return {"DLTRUCK1": "Lidar truck", "CLAMPS1": "CLAMPS1 trailer"}.get(instrument, instrument)

    h = Host()
    h.session.fetcher.stares = Stares()
    h.session.stares_found({"CLAMPS1": ["c.cdf"], "DLTRUCK1": ["t.cdf"], "CLAMPS2": None})
    assert h.last("stares") == (True, "Vertical stares (time-height) from Lidar truck, CLAMPS1 trailer")
    assert h.last("button")[0]                                  # stares alone open the drawer
    h.session.assets_ready({})                                  # no PPI or CSM files: stares still open LIDAR
    assert h.last("button")[0] and "stares only" in h.last("button")[1]
    assert h.last("status") == ("No lidar scans this date; see STARES",)


def test_no_stares_found_says_why():
    h = Host()
    h.session.fetcher.stares = SimpleNamespace(sources=[], name=lambda i: i)
    h.session.stares_found({"CLAMPS1": None})
    assert h.last("stares") == (False, "Couldn't check for lidar stares")
    h.session.stares_found({})
    assert h.last("stares") == (False, "No lidar stares this date")
