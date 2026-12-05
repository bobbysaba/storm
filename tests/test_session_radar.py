from datetime import datetime, timedelta, timezone

from core.events import Event
from session.radar import CACHE_MAX, PRODUCTS, RadarSession

NOW = datetime(2026, 5, 20, 22, 0, tzinfo=timezone.utc)


class FakeFeed:
    """What RadarSession uses of a RadarFeed, recording what it is told."""

    def __init__(self):
        self.new_data = Event()
        self.fetch_error = Event()
        self.calls = []

    def __getattr__(self, name):
        if name.startswith(("set_", "start", "stop", "fetch_now", "reset_history")):
            return lambda *a: self.calls.append((name, *a))
        raise AttributeError(name)


class Inline:
    def submit(self, fn, *args):
        fn(*args)


class Scan:
    def __init__(self, site, product, minutes_ago, colormap=""):
        self.site, self.product, self.colormap = site, product, colormap
        self.scan_time = NOW - timedelta(minutes=minutes_ago)


def make(enabled=True, **kw):
    feed = FakeFeed()
    executor = kw.pop("executor", None) or Inline()
    decode = kw.pop("decode", lambda site, product, raw: Scan(site, product, raw[0]))
    session = RadarSession(feed=feed, executor=executor, now=lambda: NOW, decode=decode, **kw)
    session.configure("KTLX", "N0B")
    if enabled:
        session.set_enabled(True)
    got = []
    for name in RadarSession.EVENTS:
        getattr(session, name).connect(lambda *a, _n=name: got.append((_n, *a)))
    return session, feed, got


def names(got):
    return [g[0] for g in got]


def arrive(session, product, *minutes_ago, site="KTLX"):
    for m in minutes_ago:
        session.on_data(site, product, bytes([m]))


def test_configure_sets_all_four_products_and_the_site_quietly():
    session, feed, got = make(enabled=False)
    assert ("set_products", list(PRODUCTS)) in feed.calls
    assert ("set_site", "KTLX") in feed.calls and got == []


def test_turning_on_starts_the_feed_and_says_fetching():
    session, feed, got = make(enabled=False)
    got2 = []
    session.status.connect(got2.append)
    session.layer_active.connect(lambda on: got2.append(("layer", on)))
    gen = session.generation
    session.set_enabled(True)
    assert ("start",) in feed.calls and ("fetch_now",) in feed.calls
    assert got2 == [("layer", True), "Fetching KTLX radar data…"]
    assert session.generation == gen + 1


def test_turning_off_drops_everything():
    session, feed, got = make()
    arrive(session, "N0B", 4)
    gen = session.generation
    del got[:]
    session.set_enabled(False)
    assert session.cache == {} and session.generation == gen + 1
    assert ("reset_history",) in feed.calls and ("stop",) in feed.calls
    assert names(got) == ["layer_active", "loop", "disabled", "status"]
    assert got[-1] == ("status", "")


def test_data_is_ignored_while_off():
    session, feed, got = make(enabled=False)
    arrive(session, "N0B", 4)
    assert session.cache == {} and got == []


def test_a_scan_is_kept_and_drawn_when_live():
    session, feed, got = make()
    arrive(session, "N0B", 4)
    assert [s.product for s in session.scans()] == ["N0B"]
    assert names(got) == ["layer_success", "cache_size", "render"]
    assert got[-1][1] is session.scans()[0]


def test_another_product_is_kept_but_not_drawn():
    session, feed, got = make()
    arrive(session, "N0U", 4)
    assert len(session.scans("N0U")) == 1 and "render" not in names(got)


def test_a_stale_scan_is_dropped():
    session, feed, got = make()
    arrive(session, "N0B", 50)
    assert session.cache == {} and got == []


def test_a_repeated_scan_time_is_kept_once():
    session, feed, got = make()
    arrive(session, "N0B", 4, 4)
    assert len(session.scans()) == 1


def test_the_cache_holds_six_and_the_last_35_minutes():
    session, feed, got = make()
    arrive(session, "N0B", 30, 25, 20, 15, 10, 8, 6, 4, 2)
    assert len(session.scans()) == CACHE_MAX
    assert [round((NOW - s.scan_time).total_seconds() / 60) for s in session.scans()] == [15, 10, 8, 6, 4, 2]
    session.cache.clear()
    arrive(session, "N0B", 44)           # fresh enough to arrive, older than the window
    assert session.scans() == []


def test_fetched_once_every_product_has_a_scan():
    session, feed, got = make()
    for product in PRODUCTS[:-1]:
        arrive(session, product, 3)
    assert "fetched" not in names(got)
    arrive(session, "N0K", 3)
    assert names(got).count("fetched") == 1
    arrive(session, "N0K", 2)
    assert names(got).count("fetched") == 1


def test_a_failed_decode_is_reported():
    session, feed, got = make(decode=lambda *a: None)
    arrive(session, "N0B", 4)
    assert got == [("decode_failed", "KTLX", "N0B")]


def test_a_decode_that_finishes_after_a_site_change_is_dropped():
    pending = []

    class Later:
        def submit(self, fn, *args):
            pending.append((fn, args))

    session, feed, got = make(executor=Later())
    arrive(session, "N0B", 4)
    session.set_site("KICT")
    for fn, args in pending:
        fn(*args)
    assert session.cache == {}


def test_a_scan_decoded_after_turning_off_is_dropped():
    pending = []

    class Later:
        def submit(self, fn, *args):
            pending.append((fn, args))

    session, feed, got = make(executor=Later())
    arrive(session, "N0B", 4)
    session.set_enabled(False)
    for fn, args in pending:
        fn(*args)
    assert session.cache == {}


def test_a_scan_is_not_drawn_while_paged_back_or_looping():
    session, feed, got = make()
    arrive(session, "N0B", 12, 8)
    session.show_frame(0)                   # paged back
    del got[:]
    arrive(session, "N0B", 4)
    assert "render" not in names(got) and "cache_size" in names(got)
    session.show_frame(len(session.scans()) - 1)
    session.set_looping(True)
    del got[:]
    arrive(session, "N0B", 2)
    assert "render" not in names(got)


def test_paged_back_stays_put_as_scans_arrive():
    session, feed, got = make()
    arrive(session, "N0B", 12, 8, 6)
    session.show_frame(0)
    arrive(session, "N0B", 4)
    assert session.frame == 0 and not session.at_latest


def test_live_follows_new_scans():
    session, feed, got = make()
    arrive(session, "N0B", 12, 8, 4)
    assert session.frame == 2 and session.at_latest


def test_site_change_starts_over():
    session, feed, got = make()
    arrive(session, "N0B", 4)
    del got[:]
    session.set_site("KICT")
    assert session.cache == {} and session.site == "KICT" and ("set_site", "KICT") in feed.calls
    assert names(got) == ["loop", "reset", "layer_restart", "status"]
    assert got[1] == ("reset", True) and got[-1] == ("status", "Fetching KICT radar data…")


def test_site_change_while_off_just_clears_the_status():
    session, feed, got = make(enabled=False)
    session.set_site("KICT")
    assert got[-1] == ("status", "") and "layer_restart" not in names(got)


def test_a_site_change_lets_the_backfill_complete_again():
    session, feed, got = make()
    for p in PRODUCTS:
        arrive(session, p, 3)
    session.set_site("KICT")
    del got[:]
    for p in PRODUCTS:
        arrive(session, p, 3, site="KICT")
    assert names(got).count("fetched") == 1


def test_product_with_scans_shows_the_latest():
    session, feed, got = make()
    arrive(session, "N0U", 8, 4)
    del got[:]
    session.set_product("N0U")
    assert names(got) == ["loop", "reset", "cache_size", "show_scan"]
    assert got[-1][1] is session.scans("N0U")[-1] and session.frame == 1


def test_product_without_scans_fetches_it():
    session, feed, got = make()
    session.set_product("N0C")
    assert names(got) == ["loop", "reset", "hide_scan", "status"]
    assert got[-1] == ("status", "Fetching radar product N0C…")
    assert feed.calls.count(("fetch_now",)) == 2          # the toggle's, and this


def test_unavailable_product_says_so_instead_of_fetching():
    session, feed, got = make()
    session.set_availability({"N0K": False})
    fetches = feed.calls.count(("fetch_now",))
    del got[:]
    session.set_product("N0K")
    assert names(got) == ["loop", "reset", "hide_scan", "unavailable"]
    assert feed.calls.count(("fetch_now",)) == fetches


def test_product_while_off_hides():
    session, feed, got = make(enabled=False)
    session.set_product("N0U")
    assert names(got) == ["loop", "hide_scan", "status"]


def test_show_frame_shows_that_scan_and_remembers_it():
    session, feed, got = make()
    arrive(session, "N0B", 12, 8, 4)
    del got[:]
    session.show_frame(1)
    assert got == [("show_scan", session.scans()[1])] and session.frame == 1


def test_show_frame_out_of_range_shows_nothing():
    session, feed, got = make()
    arrive(session, "N0B", 4)
    del got[:]
    session.show_frame(5)
    assert got == []


def test_loop_advances_and_wraps():
    session, feed, got = make()
    arrive(session, "N0B", 12, 8, 4)
    session.set_looping(True)
    del got[:]
    for _ in range(4):
        session.advance()
    assert [g[1] for g in got if g[0] == "frame_moved"] == [0, 1, 2, 0]
    assert [g[1] for g in got if g[0] == "show_scan"] == session.scans() + session.scans()[:1]


def test_stopping_the_loop_snaps_to_live():
    session, feed, got = make()
    arrive(session, "N0B", 12, 8, 4)
    session.set_looping(True)
    session.advance()
    del got[:]
    session.set_looping(False)
    assert got == [("loop", False), ("frame_moved", 2), ("show_scan", session.scans()[-1])]


def test_loop_will_not_start_while_off():
    session, feed, got = make(enabled=False)
    session.set_looping(True)
    assert got == [("loop", False)] and not session.looping


def test_a_loop_tick_while_off_stops_the_timer():
    session, feed, got = make(enabled=False)
    session.advance()
    assert got == [("loop", False)]


def test_mask_scan_picks_the_reflectivity_nearest_in_time():
    session, feed, got = make()
    arrive(session, "N0B", 12, 8, 4)
    vel = Scan("KTLX", "N0U", 7, colormap="nws_vel")
    assert session.mask_scan(vel) is session.scans("N0B")[1]
    assert session.mask_scan(Scan("KTLX", "N0B", 7, colormap="nws_ref")) is None


def test_mask_scan_needs_reflectivity_for_the_site():
    session, feed, got = make()
    assert session.mask_scan(Scan("KTLX", "N0U", 7, colormap="nws_vel")) is None


def test_fetch_error_only_while_on():
    session, feed, got = make()
    feed.fetch_error.emit("boom")
    assert got == [("layer_error", "boom")]
    session.set_enabled(False)
    del got[:]
    feed.fetch_error.emit("again")
    assert got == []


def test_fetch_asks_the_feed_only_while_on():
    session, feed, got = make(enabled=False)
    session.fetch()
    assert ("fetch_now",) not in feed.calls
    session.set_enabled(True)
    session.fetch()
    assert feed.calls.count(("fetch_now",)) == 2


def test_the_front_end_can_hold_the_switch():
    on = [False]
    session = RadarSession(feed=FakeFeed(), executor=Inline(), now=lambda: NOW,
                           decode=lambda s, p, raw: Scan(s, p, raw[0]), enabled=lambda: on[0])
    session.configure("KTLX", "N0B")
    arrive(session, "N0B", 4)
    assert session.cache == {}
    on[0] = True
    arrive(session, "N0B", 4)
    assert len(session.scans()) == 1
