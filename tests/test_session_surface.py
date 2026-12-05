"""SurfaceSession and ArchiveAsosSession: which sources are on, which stations
show, what the ASOS box asks for, and ARCHIVE's replay at the clock."""
from datetime import datetime, timezone
from types import SimpleNamespace

from core.events import Event
from session.surface import ASOS_PLOT_PREFIX, ArchiveAsosSession, SurfaceSession, plot_id

T0 = datetime(2024, 4, 27, 20, 0, tzinfo=timezone.utc)


class Feed:
    """A SurfaceFeed: records what it was asked."""

    def __init__(self, bbox=None, sources=("mesonet",)):
        for name in ("observations_updated", "status_updated", "diagnostics_updated", "error"):
            setattr(self, name, Event())
        self.sources = {key: object() for key in sources}
        self.enabled = {}
        self.asos_enabled = False
        self.asos_bbox = bbox
        self.fetches = []

    def network_enabled(self, key):
        return self.enabled.get(key, False)

    def set_network_enabled(self, key, enabled):
        self.enabled[key] = enabled

    def set_asos_enabled(self, enabled):
        self.asos_enabled = enabled

    def clear_asos_bbox(self):
        self.asos_bbox = None

    def fetch_asos_bbox(self, *box):
        self.asos_bbox = box
        self.fetches.append(box)


class Later:
    def __init__(self):
        self.calls = []

    def __call__(self, delay_s, callback):
        self.calls.append((delay_s, callback))

    def run(self):
        calls, self.calls = self.calls, []
        for _delay, callback in calls:
            callback()


def station(source, sid, lat=35.0, lon=-97.0):
    return {"id": f"surface:{source}:{sid}", "source": source, "name": sid,
            "obs": SimpleNamespace(lat=lat, lon=lon)}


def make(**kw):
    thin = kw.pop("thin", lambda items: items)
    feed = Feed(**kw)
    later = Later()
    session = SurfaceSession(feed, thin=thin, schedule=later)
    got = []
    for name in SurfaceSession.EVENTS:
        getattr(session, name).connect(lambda *a, _n=name: got.append((_n, *a)))
    return session, feed, got, later


def names(got):
    return [g[0] for g in got]


# ── sources ───────────────────────────────────────────────────────────────

def test_a_source_button_switches_its_feed_and_layer():
    session, feed, got, _ = make()
    session.source_toggled("mesonet", True)
    assert feed.enabled == {"mesonet": True}
    assert got == [("layer_active", "source:mesonet", True)]


def test_an_unknown_source_is_ignored():
    session, feed, got, _ = make()
    session.source_toggled("nope", True)
    assert feed.enabled == {} and got == []


def test_turning_a_source_off_takes_its_plots_off_the_map():
    session, feed, got, _ = make()
    session.source_toggled("mesonet", True)
    session.receive([station("mesonet", "A"), station("mesonet", "B")])
    got.clear()
    generation = session.generation
    session.source_toggled("mesonet", False)
    assert names(got) == ["layer_active", "removed"]
    _, ids, new_generation = got[1]
    assert sorted(ids) == ["surface:mesonet:A", "surface:mesonet:B"] and new_generation > generation
    session.source_toggled("mesonet", False)
    assert names(got).count("removed") == 1                 # nothing left to take off


# ── which stations show ───────────────────────────────────────────────────

def test_only_stations_of_sources_that_are_on_show():
    session, feed, got, _ = make(sources=("mesonet", "other"))
    feed.enabled = {"mesonet": True}
    session.receive([station("mesonet", "A"), station("other", "B"), station("asos", "KOUN")])
    (_, items, gone, _g), = got
    assert [i["id"] for i in items] == ["surface:mesonet:A"] and gone == set()


def test_asos_shows_once_it_is_on_with_a_box():
    session, feed, got, _ = make()
    feed.asos_enabled = True
    session.receive([station("asos", "KOUN")])
    assert got[-1][1] == []                                 # no box yet
    feed.asos_bbox = (-98.0, 35.0, -97.0, 36.0)
    session.receive([station("asos", "KOUN")])
    assert [i["id"] for i in got[-1][1]] == ["surface:asos:KOUN"]


def test_stations_that_dropped_out_are_reported_gone():
    session, feed, got, _ = make()
    feed.enabled = {"mesonet": True}
    session.receive([station("mesonet", "A"), station("mesonet", "B")])
    session.receive([station("mesonet", "B")])
    assert got[-1][2] == {"surface:mesonet:A"}


def test_every_update_is_a_new_generation_for_a_render_in_flight():
    session, feed, got, _ = make()
    feed.enabled = {"mesonet": True}
    session.receive([station("mesonet", "A")])
    session.receive([station("mesonet", "A")])
    assert got[0][3] < got[1][3] == session.generation


def test_lite_mode_thinning_applies_after_the_source_filter():
    seen = []

    def thin(items):
        seen.append([i["id"] for i in items])
        return items[:1]

    session, feed, got, _ = make(sources=("mesonet", "other"), thin=thin)
    feed.enabled = {"mesonet": True}
    session.receive([station("mesonet", "A"), station("mesonet", "B"), station("other", "C")])
    assert seen == [["surface:mesonet:A", "surface:mesonet:B"]]
    assert [i["id"] for i in got[0][1]] == ["surface:mesonet:A"]
    assert got[0][2] == set()
    session.receive([])
    assert got[1][2] == {"surface:mesonet:A"}


def test_the_feeds_own_events_pass_through():
    session, feed, got, _ = make()
    feed.status_updated.emit("ASOS: 12 stations")
    feed.diagnostics_updated.emit({"a": 1})
    feed.error.emit("mesonet: HTTP 500")
    assert got == [("status", "ASOS: 12 stations"), ("diagnostics", {"a": 1}),
                   ("error", "mesonet: HTTP 500")]


# ── the ASOS box ──────────────────────────────────────────────────────────

def test_asos_on_asks_for_a_box_only_when_there_is_none():
    session, feed, got, _ = make()
    session.asos_toggled(True)
    assert feed.asos_enabled and got == [("layer_active", "asos", True), ("box", True)]

    session, feed, got, _ = make(bbox=(-98.0, 35.0, -97.0, 36.0))
    session.asos_toggled(True)
    assert got == [("layer_active", "asos", True)]


def test_asos_off_leaves_the_box_and_takes_its_plots_off():
    session, feed, got, _ = make(bbox=(-98.0, 35.0, -97.0, 36.0))
    feed.asos_enabled = True
    session.receive([station("asos", "KOUN"), station("mesonet", "A")])
    got.clear()
    session.asos_toggled(False)
    assert not feed.asos_enabled and feed.asos_bbox is not None     # the box is kept
    assert names(got) == ["layer_active", "box", "removed"]
    assert got[1] == ("box", False) and got[2][1] == ["surface:asos:KOUN"]


def test_a_new_box_clears_the_old_one_and_turns_asos_on():
    session, feed, got, _ = make(bbox=(-98.0, 35.0, -97.0, 36.0))
    session.asos_toggled(True)
    feed.asos_enabled = True
    session.receive([station("asos", "KOUN")])
    got.clear()
    generation = session.generation
    session.new_box()
    assert feed.asos_bbox is None and session.generation > generation
    assert ("removed", ["surface:asos:KOUN"], session.generation) in got
    assert got[-1] == ("box", True) and ("asos_switch", True) not in got   # it's on already


def test_a_new_box_with_asos_off_switches_the_button_on():
    session, feed, got, _ = make(bbox=(-98.0, 35.0, -97.0, 36.0))
    session.new_box()
    assert ("asos_switch", True) in got and got[-1] == ("box", True)


def test_a_drawn_box_is_fetched_shortly_after():
    session, feed, got, later = make()
    session.box_drawn(-98.0, 35.0, -97.0, 36.0)
    assert got == [("notice", "Fetching ASOS observations…"), ("box", False)]
    assert feed.fetches == [] and later.calls[0][0] == 0.05
    later.run()
    assert feed.fetches == [(-98.0, 35.0, -97.0, 36.0)]


def test_a_fetch_that_fails_to_start_is_said():
    session, feed, got, later = make()

    def boom(*box):
        raise RuntimeError("no network")

    feed.fetch_asos_bbox = boom
    session.box_drawn(-98.0, 35.0, -97.0, 36.0)
    later.run()
    assert got[-1] == ("notice", "ASOS fetch error: no network")


def test_cancelling_the_first_box_turns_asos_off():
    session, feed, got, _ = make()
    session.asos_toggled(True)
    got.clear()
    session.box_cancelled()
    assert got == [("box", False), ("asos_switch", False), ("notice", "ASOS: box canceled")]


def test_cancelling_a_redraw_keeps_asos_on():
    session, feed, got, _ = make(bbox=(-98.0, 35.0, -97.0, 36.0))
    session.asos_toggled(True)
    got.clear()
    session.box_cancelled()
    assert got == [("box", False)]


def test_an_asos_error_ends_the_box_and_other_errors_do_not():
    session, feed, got, _ = make()
    feed.error.emit("mesonet: HTTP 500")
    assert got == [("error", "mesonet: HTTP 500")]
    got.clear()
    feed.error.emit("ASOS: HTTP 503")
    assert got == [("error", "ASOS: HTTP 503"), ("box", False)]


# ── ARCHIVE's ASOS replay ─────────────────────────────────────────────────

class ArchiveFeed:
    def __init__(self):
        for name in ("station_updated", "station_removed", "stations_cleared",
                     "load_started", "load_finished", "error"):
            setattr(self, name, Event())
        self.stations = False
        self.loading = False
        self.times = []
        self.calls = []

    def has_stations(self):
        return self.stations

    def is_loading(self):
        return self.loading

    def clear(self):
        self.calls.append("clear")
        self.stations = False

    def set_bbox(self, *box):
        self.calls.append(("box", box))
        self.loading = True

    def on_time_changed(self, when):
        self.times.append(when)

    def observations_by_station(self):
        return {"OUN": [1, 2], "OKC": []}


def make_archive():
    feed = ArchiveFeed()
    session = ArchiveAsosSession(feed)
    got = []
    for name in ArchiveAsosSession.EVENTS:
        getattr(session, name).connect(lambda *a, _n=name: got.append((_n, *a)))
    return session, feed, got


def test_plot_ids_carry_the_asos_prefix():
    assert plot_id("KOUN") == ASOS_PLOT_PREFIX + "KOUN" == "surface:asos:KOUN"


def test_asos_on_asks_for_a_box_unless_stations_are_shown_or_loading():
    session, feed, got = make_archive()
    session.toggled(True)
    assert got == [("layer_active", True), ("box", True)] and session.box_open
    session, feed, got = make_archive()
    feed.stations = True
    session.toggled(True)
    assert got == [("layer_active", True)]
    session, feed, got = make_archive()
    feed.loading = True
    session.toggled(True)
    assert got == [("layer_active", True)]


def test_asos_off_clears_everything():
    session, feed, got = make_archive()
    session.toggled(True)
    feed.station_updated.emit("OUN", "Norman", object())
    got.clear()
    session.toggled(False)
    assert feed.calls == ["clear"] and session.latest() == {}
    assert ("box", False) in got and ("cleared",) in got
    assert got[-1] == ("pill", "ASOS: turn on, then drag a box on the map")


def test_each_station_is_kept_as_its_latest_report():
    session, feed, got = make_archive()
    obs = object()
    feed.station_updated.emit("OUN", "Norman", obs)
    assert session.latest() == {"surface:asos:OUN": ("Norman", obs)} and got == [("plots",)]
    feed.station_removed.emit("OUN")
    assert session.latest() == {}
    snapshot = session.latest()
    feed.station_updated.emit("OKC", "Oklahoma City", obs)
    assert snapshot == {}                                    # a copy, not the live dict


def test_the_clock_reaches_the_feed_before_the_plots_redraw():
    session, feed, got = make_archive()
    session.clock_changed(T0)
    assert feed.times == [T0] and got == [("plots",)]


def test_a_drawn_box_goes_to_the_feed_and_says_so():
    session, feed, got = make_archive()
    session.box_drawn(-98.0, 35.0, -97.0, 36.0)
    assert feed.calls == [("box", (-98.0, 35.0, -97.0, 36.0))]
    assert got == [("notice", "ASOS: finding stations…"),
                   ("pill", "ASOS: finding stations in the box…")]


def test_backing_out_of_the_box_with_nothing_loaded_turns_asos_off():
    session, feed, got = make_archive()
    session.toggled(True)
    got.clear()
    session.box_left()
    assert got == [("asos_switch", False), ("notice", "ASOS: box canceled")] and not session.box_open


def test_leaving_the_box_after_drawing_keeps_asos_on():
    session, feed, got = make_archive()
    session.toggled(True)
    session.box_drawn(-98.0, 35.0, -97.0, 36.0)               # the feed is loading now
    got.clear()
    session.box_left()
    assert got == []


def test_a_new_box_backed_out_of_keeps_the_stations():
    session, feed, got = make_archive()
    session.toggled(True)
    feed.stations = True
    session.request_box()
    got.clear()
    session.box_left()
    assert got == []


def test_loading_says_how_many_stations():
    session, feed, got = make_archive()
    feed.load_started.emit(1)
    feed.load_started.emit(3)
    assert [g[1] for g in got] == ["ASOS: fetching history for 1 station…",
                                   "ASOS: fetching history for 3 stations…"]


def test_stations_arriving_light_the_layer_status_and_redo_trails():
    session, feed, got = make_archive()
    session.toggled(True)
    got.clear()
    feed.load_finished.emit(2)
    assert got == [("success",), ("status", "ASOS: 2 stations"), ("trails",)]


def test_an_empty_box_turns_asos_off_unless_a_box_is_being_drawn():
    session, feed, got = make_archive()
    session.toggled(True)
    session.box_left()
    got.clear()
    feed.load_finished.emit(0)
    assert got == [("asos_switch", False), ("status", "ASOS: no reports in this box"), ("trails",)]

    session, feed, got = make_archive()
    session.toggled(True)                                    # the box is still open
    got.clear()
    feed.load_finished.emit(0)
    assert ("asos_switch", False) not in got


def test_an_error_marks_the_layer_and_turns_asos_off_with_nothing_shown():
    session, feed, got = make_archive()
    session.toggled(True)
    session.box_left()
    got.clear()
    feed.error.emit("ASOS history unavailable: HTTP 503")
    assert got == [("error", "ASOS history unavailable: HTTP 503"), ("asos_switch", False),
                   ("status", "ASOS history unavailable: HTTP 503")]


def test_trail_platforms_are_the_stations_with_reports():
    session, feed, got = make_archive()
    assert session.trail_observations() == {"ASOS OUN": [1, 2]}
