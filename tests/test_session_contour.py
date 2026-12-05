"""ContourSession and BaseLayersSession: what is on, and what to draw."""
from types import SimpleNamespace

from core.events import Event
from session.base_layers import BaseLayersSession
from session.contour import ContourSession, clip_bounds, overlay_time_label


class FakeFeed:
    def __init__(self):
        for name in ("times_ready", "variables_ready", "overlay_ready", "fetch_error"):
            setattr(self, name, Event())
        self.calls = []

    def refresh_catalog(self):
        self.calls.append(("catalog",))

    def fetch_variables(self, time_id):
        self.calls.append(("variables", time_id))

    def fetch_overlay(self, product, time_id):
        self.calls.append(("overlay", product, time_id))


RUNS = [SimpleNamespace(time_id="r1", label="15:00Z"), SimpleNamespace(time_id="r2", label="16:00Z")]
VARS = [SimpleNamespace(variable_id="sbcape"), SimpleNamespace(variable_id="t2m")]


def meta(product="sbcape", time="r1", **kw):
    m = dict(product=product, time=time, label="SBCAPE", valid_time="2026-05-07T15:00:00Z",
             bounds=[-110, 30, -90, 45], tile_url="storm://t/{z}/{x}/{y}", source_layer="c")
    m.update(kw)
    return m


def make(current="r1", area=None):
    feed = FakeFeed()
    state = {"time": current}
    session = ContourSession(feed, label="SFCOA", current_time=lambda: state["time"],
                             area=lambda: area)
    got = []
    for name in ContourSession.EVENTS:
        getattr(session, name).connect(lambda *a, _n=name: got.append((_n, *a)))
    return session, feed, got, state


def test_time_labels():
    assert overlay_time_label("2026-05-07T15:00:00Z") == "15:00Z"
    assert overlay_time_label("") == ""
    assert overlay_time_label("not a time") == "not a time"


def test_bounds_clip_to_the_offline_tiles():
    assert clip_bounds([-110, 30, -90, 45], None) == [-110, 30, -90, 45]
    assert clip_bounds([-110, 30, -90, 45], (-100, 20, -80, 40)) == [-100, 30, -90, 40]
    assert clip_bounds([-110, 30, -90, 45], (0, 0, 10, 10)) == [-110, 30, -90, 45]


def test_start_lists_runs_then_the_first_runs_fields():
    session, feed, got, _ = make()
    session.start()
    feed.times_ready.emit(RUNS)
    assert feed.calls == [("catalog",), ("variables", "r1")]
    assert ("times", RUNS) in got
    assert ("status", "SFCOA: 2 times") in got


def test_a_field_turned_on_is_fetched_then_drawn():
    session, feed, got, _ = make()
    session.runs = RUNS
    session.product_toggled("sbcape", True)
    assert feed.calls == [("overlay", "sbcape", "r1")]
    assert ("layer_active", True) in got and ("opaque",) in got
    got.clear()
    feed.overlay_ready.emit(meta())
    names = [g[0] for g in got]
    assert names == ["layer_success", "status", "message", "overlay", "visible"]
    overlay = got[3][1]
    assert overlay["bounds"] == [-110.0, 30.0, -90.0, 45.0] and overlay["maxzoom"] == 8
    assert got[2] == ("message", "SFCOA SBCAPE valid 15:00Z")
    assert got[1] == ("status", "SBCAPE valid 15:00Z")


def test_a_fetched_field_is_cached_per_run():
    session, feed, got, _ = make()
    session.product_toggled("sbcape", True)
    feed.overlay_ready.emit(meta())
    feed.calls.clear()
    session.product_toggled("sbcape", False)
    session.product_toggled("sbcape", True)
    assert feed.calls == []


def test_last_field_off_hides_the_layer():
    session, _, got, _ = make()
    session.product_toggled("sbcape", True)
    got.clear()
    session.product_toggled("sbcape", False)
    assert got == [("cleared", "sbcape"), ("layer_active", False), ("visible", False)]


def test_a_new_run_loads_its_fields_first():
    session, feed, got, state = make()
    session.runs = RUNS
    session.active = {"sbcape"}
    state["time"] = "r2"
    session.frame_requested()
    assert feed.calls == [("variables", "r2")]
    feed.variables_ready.emit("r2", VARS)
    assert ("products", VARS) in [(g[0], g[1]) for g in got]
    assert ("overlay", "sbcape", "r2") in feed.calls


def test_fields_for_another_run_are_kept_not_shown():
    session, feed, got, _ = make(current="r1")
    feed.variables_ready.emit("r2", VARS)
    assert session.variables_by_time["r2"] == VARS
    assert got == []


def test_an_active_field_the_run_lacks_is_skipped():
    session, feed, _, _ = make()
    session.variables_by_time["r1"] = VARS
    session.active = {"sbcape", "gone"}
    session.frame_requested()
    assert feed.calls == [("overlay", "sbcape", "r1")]


def test_metadata_without_tiles_is_an_error():
    session, feed, got, _ = make()
    session.visible_on = True
    feed.overlay_ready.emit(meta(tile_url=""))
    assert ("layer_error", "metadata missing tile source") in got
    assert not [g for g in got if g[0] == "overlay"]


def test_drawer_reopened_redraws_what_was_on():
    session, feed, got, _ = make()
    session.active = {"sbcape"}
    session.current_metadata = meta()
    session.drawer_toggled(True)
    assert feed.calls == [("catalog",)]
    names = [g[0] for g in got]
    assert names == ["layer_active", "overlay", "visible", "visible"]


def test_refresh_forgets_the_listed_fields():
    session, feed, got, _ = make()
    session.variables_by_time["r1"] = VARS
    session.refresh_requested()
    assert session.variables_by_time == {} and feed.calls == [("catalog",)]
    assert got == [("status", "refreshing")]


def test_base_layers():
    session = BaseLayersSession()
    got = []
    for name in BaseLayersSession.EVENTS:
        getattr(session, name).connect(lambda *a, _n=name: got.append((_n, *a)))
    session.nlcd_toggled(True, 0.5)
    session.basemap_toggled(False)
    assert got == [("layer_active", "nlcd", True), ("nlcd_opacity", 0.5), ("nlcd_visible", True),
                   ("layer_active", "satellite_basemap", False), ("basemap_visible", False)]
