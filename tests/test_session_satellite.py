from datetime import datetime, timedelta, timezone

from core.events import Event
from session.satellite import HISTORY, SatelliteSession

T0 = datetime(2026, 5, 20, 22, 0, tzinfo=timezone.utc)


class Frame:
    def __init__(self, minutes):
        self.timestamp = T0 + timedelta(minutes=minutes)
        self.time_str = self.timestamp.strftime("%H:%MZ")


class FakeFeed:
    def __init__(self):
        self.band_changed = Event()
        self.frames_updated = Event()
        self.meso_sectors_updated = Event()
        self.fetch_error = Event()
        self.calls = []

    def start(self): self.calls.append(("start",))
    def stop(self): self.calls.append(("stop",))
    def set_active_mode(self, mode): self.calls.append(("set_active_mode", mode))
    def fetch_history(self, mode, count): self.calls.append(("fetch_history", mode, count))


def make():
    feed = FakeFeed()
    session = SatelliteSession(feed=feed)
    got = []
    for name in SatelliteSession.EVENTS:
        getattr(session, name).connect(lambda *a, _n=name: got.append((_n, *a)))
    return session, feed, got


def names(got):
    return [g[0] for g in got]


def test_a_new_sector_without_frames_clears_and_backfills():
    session, feed, got = make()
    session.set_mode("conus")
    assert names(got) == ["loop", "reset", "layer_restart", "sector", "clear_frame", "visible", "status"]
    assert got[-1] == ("status", "Fetching GOES CONUS…") and got[-2] == ("visible", False)
    assert feed.calls == [("set_active_mode", "conus"), ("fetch_history", "conus", HISTORY)]


def test_a_sector_with_frames_shows_the_latest():
    session, feed, got = make()
    frames = [Frame(0), Frame(5)]
    session.cache["conus"] = frames
    session.set_mode("conus")
    assert names(got) == ["loop", "reset", "layer_restart", "sector", "layer_success", "cache_size",
                          "show_frame", "visible", "status"]
    assert ("show_frame", frames[-1]) in got and got[-1] == ("status", "GOES CONUS 22:05Z")
    assert ("layer_success", frames[-1].timestamp) in got
    assert session.frame == 1 and not any(c[0] == "fetch_history" for c in feed.calls)


def test_no_sector_hides_the_overlay():
    session, feed, got = make()
    session.set_mode("")
    assert names(got) == ["loop", "reset", "layer_restart", "visible"] and got[-1] == ("visible", False)
    assert ("set_active_mode", "") in feed.calls


def test_new_frames_for_the_sector_on_screen_are_drawn_when_live():
    session, feed, got = make()
    session.set_mode("conus")
    del got[:]
    frames = [Frame(0)]
    feed.frames_updated.emit("conus", frames)
    assert session.cache["conus"] is frames
    assert names(got) == ["layer_success", "cache_size", "show_frame", "status", "visible",
                          "frames_updated"]


def test_other_sectors_are_only_kept():
    session, feed, got = make()
    session.set_mode("conus")
    del got[:]
    feed.frames_updated.emit("meso1", [Frame(0)])
    assert names(got) == ["frames_updated"] and session.cache["meso1"]


def test_while_looping_the_overlay_is_not_forced_visible():
    session, feed, got = make()
    session.set_mode("conus")
    session.set_looping(True)
    del got[:]
    feed.frames_updated.emit("conus", [Frame(0)])
    assert "visible" not in names(got)


def test_paged_back_stays_put_when_frames_arrive():
    session, feed, got = make()
    session.set_mode("conus")
    feed.frames_updated.emit("conus", [Frame(0), Frame(5), Frame(10)])
    session.request_frame(0)
    del got[:]
    feed.frames_updated.emit("conus", [Frame(0), Frame(5), Frame(10), Frame(15)])
    assert session.frame == 0 and "show_frame" not in names(got) and "cache_size" in names(got)


def test_an_empty_update_changes_nothing_on_screen():
    session, feed, got = make()
    session.set_mode("conus")
    del got[:]
    feed.frames_updated.emit("conus", [])
    assert names(got) == ["frames_updated"]


def test_request_frame_shows_it_and_ignores_out_of_range():
    session, feed, got = make()
    session.set_mode("conus")
    frames = [Frame(0), Frame(5)]
    feed.frames_updated.emit("conus", frames)
    del got[:]
    session.request_frame(0)
    assert got == [("show_frame", frames[0])] and session.frame == 0
    del got[:]
    session.request_frame(9)
    assert got == []


def test_loop_advances_and_wraps():
    session, feed, got = make()
    session.set_mode("conus")
    frames = [Frame(0), Frame(5), Frame(10)]
    feed.frames_updated.emit("conus", frames)
    session.set_looping(True)
    del got[:]
    for _ in range(4):
        session.advance()
    assert [g[1] for g in got if g[0] == "frame_moved"] == [0, 1, 2, 0]
    assert [g[1] for g in got if g[0] == "show_frame"] == frames + frames[:1]


def test_advance_without_frames_does_nothing():
    session, feed, got = make()
    session.set_mode("conus")
    del got[:]
    session.advance()
    assert got == []


def test_switching_off_stops_the_loop_and_leaves_the_overlay():
    session, feed, got = make()
    session.set_mode("conus")
    session.set_looping(True)
    del got[:]
    session.set_active(False)
    assert got == [("loop", False)] and not session.looping


def test_switching_on_redraws_the_latest():
    session, feed, got = make()
    frames = [Frame(0), Frame(5)]
    session.cache["conus"] = frames
    session.set_mode("conus")
    del got[:]
    session.set_active(True)
    assert got == [("sector", "conus"), ("show_frame", frames[-1]), ("visible", True)]


def test_switching_on_with_no_sector_does_nothing():
    session, feed, got = make()
    session.set_active(True)
    assert got == []


def test_feed_events_pass_through():
    session, feed, got = make()
    feed.fetch_error.emit("boom")
    feed.meso_sectors_updated.emit({1: None})
    assert got == [("layer_error", "boom"), ("meso_sectors_updated", {1: None})]


def test_scrubbed_timestamp_survives_a_rolling_cache():
    session, feed, got = make()
    session.set_mode("conus")
    feed.frames_updated.emit("conus", [Frame(0), Frame(5), Frame(10)])
    session.request_frame(1)
    del got[:]

    feed.frames_updated.emit("conus", [Frame(5), Frame(10), Frame(15)])
    assert session.frame == 0
    assert session.frames()[session.frame].timestamp == Frame(5).timestamp
    assert "show_frame" not in names(got)

    frames = [Frame(10), Frame(15), Frame(20)]
    feed.frames_updated.emit("conus", frames)
    assert session.frame == 0
    assert ("show_frame", frames[0]) in got


def test_conus_fetch_uses_the_selected_band_times(monkeypatch):
    from io import BytesIO

    from data.fetchers import satellite_fetcher as satellite

    xml = b"""
    <WMS_Capabilities xmlns="http://www.opengis.net/wms"><Capability><Layer>
      <Layer><Name>goes_visible_imagery</Name>
        <Dimension name="time">2026-05-20T22:00:00Z</Dimension></Layer>
      <Layer><Name>goes_longwave_imagery</Name>
        <Dimension name="time">2026-05-20T22:05:00Z</Dimension></Layer>
    </Layer></Capability></WMS_Capabilities>
    """
    feed = satellite.SatelliteFeed()
    monkeypatch.setattr(feed, "_spawn", lambda *_: None)
    monkeypatch.setattr(satellite, "urlopen", lambda *args, **kwargs: BytesIO(xml))
    feed._worker_caps("vis", 0)
    assert feed.frames("conus")[0].timestamp == T0

    assert feed.set_band("ir")
    feed._worker_caps("vis", 0)
    assert feed.frames("conus") == []
    feed._worker_caps("ir", 1)
    [frame] = feed.frames("conus")
    assert frame.band == "ir"
    assert frame.timestamp == T0 + timedelta(minutes=5)
