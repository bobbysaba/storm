import json
import threading
from datetime import datetime, timezone

import pytest

from core.events import Event
from data.hazards import discussion
from session.hazards import HazardSession


class FakeFeed:
    """What HazardSession uses of a HazardFeed, recording what it is told."""

    def __init__(self):
        for name in ("spc_received", "nws_received", "nws_raw_phenoms_received",
                     "spc_watches_received", "spc_mds_received", "fetch_error", "up_to_date"):
            setattr(self, name, Event())
        self.calls = []
        self.fresh = set()
        self.cached = set()
        self.active = []

    def __getattr__(self, name):
        if name.startswith(("set_", "force_", "emit_cached", "fetch_now", "start", "stop")):
            return lambda *a: self.calls.append((name, *a))
        raise AttributeError(name)

    def is_spc_fresh(self): return "spc" in self.fresh
    def is_watches_fresh(self): return "watches" in self.fresh
    def is_mds_fresh(self): return "mds" in self.fresh
    def is_nws_fresh(self): return "nws" in self.fresh
    def spc_category_cached(self): return "category" in self.cached
    def spc_product_cached(self, key): return key in self.cached
    def active_layers(self): return list(self.active)


class Store:
    def __init__(self, codes=None):
        self.codes = codes

    def load(self): return self.codes
    def save(self, codes): self.codes = codes


def record(session):
    got = []
    for name in HazardSession.EVENTS:
        getattr(session, name).connect(lambda *a, _n=name: got.append((_n, *a)))
    return got


def make(**kw):
    feed = FakeFeed()
    session = HazardSession(feed, **kw)
    return session, feed, record(session)


def test_mode_shows_only_its_layer_and_fetches_what_is_not_cached():
    session, feed, got = make()
    session.set_spc_mode("tor")
    assert ("layer_active", "spc_tor", True) in got
    assert ("layer_active", "spc_wind", False) in got
    assert ("visibility", "product", "tor", True) in got
    assert ("visibility", "category", "ENH", False) in got
    assert ("fetching", "Fetching SPC tornado…") in got
    assert ("force_spc_refresh",) in feed.calls and ("fetch_now",) in feed.calls
    assert got[-1][0] == "legend"


def test_mode_replays_a_fresh_cache_without_fetching():
    session, feed, got = make()
    feed.cached.add("category")
    feed.fresh.add("spc")
    session.set_spc_mode("outlook")
    assert ("emit_cached_spc",) in feed.calls
    assert ("fetch_now",) not in feed.calls
    assert not [g for g in got if g[0] == "fetching"]


def test_mode_refetches_a_stale_cache_without_forcing():
    session, feed, got = make()
    feed.cached.add("wind")
    session.set_spc_mode("wind")
    assert ("fetch_now",) in feed.calls
    assert ("force_spc_refresh",) not in feed.calls


def test_no_mode_turns_everything_off_and_fetches_nothing():
    session, feed, got = make()
    session.set_spc_mode("")
    assert ("layer_active", "spc_outlook", False) in got
    assert ("fetch_now",) not in feed.calls


@pytest.mark.parametrize("setter, layer, kind, replay, text", [
    ("set_watches", "spc_watches", "watches", "emit_cached_watches", "Fetching SPC watches…"),
    ("set_mds", "spc_mds", "mds", "emit_cached_mds", "Fetching SPC MDs…"),
    ("set_nws", "nws_warnings", "nws", "emit_cached_nws", "Fetching NWS warnings…"),
])
def test_toggle_on_replays_when_fresh_and_fetches_when_not(setter, layer, kind, replay, text):
    session, feed, got = make()
    getattr(session, setter)(True)
    assert ("layer_active", layer, True) in got
    assert ("visibility", kind, None, True) in got
    assert ("fetching", text) in got and ("fetch_now",) in feed.calls

    session, feed, got = make()
    feed.fresh.add(kind)
    getattr(session, setter)(True)
    assert (replay,) in feed.calls and ("fetch_now",) not in feed.calls


def test_toggle_off_fetches_nothing_but_updates_the_legend():
    session, feed, got = make()
    session.set_nws(False)
    assert ("visibility", "nws", None, False) in got
    assert ("fetch_now",) not in feed.calls
    assert got[-1][0] == "legend"


def test_feed_data_is_data_received_then_the_data():
    session, feed, got = make()
    feed.nws_received.emit("{}")
    feed.spc_received.emit(*"abcdef")
    assert got == [("data_received",), ("nws", "{}"), ("data_received",), ("spc", *"abcdef")]


def test_raw_phenoms_update_the_legend_with_the_feeds_active_layers():
    session, feed, got = make()
    feed.active = ["nws-warnings"]
    feed.nws_raw_phenoms_received.emit({"TO", "SV"})
    assert got == [("legend", ["nws-warnings"], {"TO", "SV"})]
    assert session.nws_phenoms == {"TO", "SV"}


def test_feed_errors_and_polls_pass_through():
    session, feed, got = make()
    feed.fetch_error.emit("down")
    feed.up_to_date.emit()
    assert got == [("error", "down"), ("data_received",)]


def test_nws_filter_is_saved_applied_and_replayed():
    store = Store()
    session, feed, got = make(store=store)
    feed.fresh.add("nws")
    session.set_nws_filter({"TO"})
    assert store.codes == {"TO"}
    assert ("set_nws_filter", {"TO"}) in feed.calls and ("emit_cached_nws",) in feed.calls
    session.set_nws_filter(set())
    assert store.codes is None and ("set_nws_filter", None) in feed.calls


def test_nws_filter_fetches_when_nothing_is_fresh():
    session, feed, got = make()
    session.set_nws_filter({"SV"})
    assert ("fetch_now",) in feed.calls


def test_saved_filter_comes_from_the_store():
    assert make(store=Store({"TO"}))[0].saved_filter() == {"TO"}
    assert make()[0].saved_filter() is None


def test_cwa_is_layer_and_visibility_only():
    session, feed, got = make()
    session.set_cwa(True)
    assert got == [("layer_active", "cwa", True), ("visibility", "cwa", None, True)]
    assert not feed.calls


def test_fetch_button_says_so_and_fetches():
    session, feed, got = make()
    session.fetch()
    assert got == [("fetching", "Refreshing hazards…")] and ("fetch_now",) in feed.calls


class TextFetches:
    """discussion.fetch_text, held until released, so a test sets the order."""

    def __init__(self, monkeypatch, found):
        self.gates = {}
        self.args = []
        monkeypatch.setattr(discussion, "targets", lambda raw, day, stamp: (
            self.args.append((day, stamp)) or found))
        monkeypatch.setattr(discussion, "fetch_text", self.fetch)

    def fetch(self, kind, identifier, archive=False):
        gate = self.gates.setdefault(kind, threading.Event())
        assert gate.wait(5)
        return f"text of {kind}{' (archive)' if archive else ''}"

    def release(self, kind):
        self.gates.setdefault(kind, threading.Event()).set()


def wait_for(got, name, count=1):
    deadline = threading.Event()
    for _ in range(500):
        if len([g for g in got if g[0] == name]) >= count:
            return
        deadline.wait(0.01)
    raise AssertionError(f"no {name} in {got}")


def test_click_loads_then_delivers_each_text(monkeypatch):
    session, feed, got = make()
    fetches = TextFetches(monkeypatch, [("Day 1", "swo", None), ("MD 12", "md", "12")])
    session.click(json.dumps([{}]), spc_day=2)
    assert got[0] == ("text_loading", ["Day 1", "MD 12"])
    assert fetches.args == [(2, None)]
    fetches.release("swo")
    fetches.release("md")
    wait_for(got, "text_ready", 2)
    assert {g for g in got if g[0] == "text_ready"} == {
        ("text_ready", "Day 1", "text of swo"), ("text_ready", "MD 12", "text of md")}


def test_a_newer_click_drops_the_older_clicks_text(monkeypatch):
    session, feed, got = make()
    fetches = TextFetches(monkeypatch, [("First", "first", None)])
    session.click("[{}]")
    fetches = TextFetches(monkeypatch, [("Second", "second", None)])
    session.click("[{}]")
    fetches.release("second")
    wait_for(got, "text_ready")
    TextFetches.release(fetches, "first")   # the old thread's gate is its own TextFetches'
    assert [g for g in got if g[0] == "text_ready"] == [("text_ready", "Second", "text of second")]


def test_archive_click_asks_for_the_archive_time_and_text(monkeypatch):
    session, feed, got = make(archive=True)
    fetches = TextFetches(monkeypatch, [("Day 1", "swo", None)])
    session.click("[{}]", archive_time=datetime(2025, 5, 20, 21, 30, tzinfo=timezone.utc))
    assert fetches.args == [(1, "2025-05-20T21:30:00Z")]
    fetches.release("swo")
    wait_for(got, "text_ready")
    assert got[-1] == ("text_ready", "Day 1", "text of swo (archive)")


def test_click_with_nothing_to_fetch_or_bad_json_says_nothing(monkeypatch):
    session, feed, got = make()
    session.click("not json")
    TextFetches(monkeypatch, [])
    session.click("[{}]")
    assert got == []
