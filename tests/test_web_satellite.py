"""The browser viewer's satellite: listings in, images and a message out."""
import http.client
import json
import threading
from datetime import datetime, timedelta, timezone

from data.satellite import feed
from web import satellite, server
from web.hub import Hub

T0 = datetime(2026, 5, 6, 18, tzinfo=timezone.utc)
BBOX = [-102.0, 26.0, -87.0, 39.0]


def _key(when, sector="1", channel="02"):
    stamp = when.strftime("%Y%j%H%M%S") + "0"
    return (f"ABI-L2-CMIPM/{when:%Y/%j/%H}/OR_ABI-L2-CMIPM{sector}-M6C{channel}"
            f"_G19_s{stamp}_e{stamp}_c{stamp}.nc")


def _listing(*minutes):
    return "".join(f"<Contents><Key>{_key(T0 + timedelta(minutes=m))}</Key></Contents>"
                   for m in minutes)


def _scans(*minutes):
    return feed.parse_keys(_listing(*minutes), "meso1", "vis")


def test_a_scans_time_is_its_start_time():
    (scan,) = _scans(7)
    assert scan.timestamp == T0 + timedelta(minutes=7) and scan.sector == "meso1"


def test_a_loop_starts_with_the_newest_and_spaced_older_scans():
    picked = feed.backfill(_scans(*range(0, 59)))
    minutes = [int((s.timestamp - T0).total_seconds() // 60) for s in picked]
    assert minutes[-10:] == list(range(49, 59))
    assert minutes[0] >= 58 - 40
    # no gap a loop frame would fall into
    assert all(b - a <= 2 for a, b in zip(minutes, minutes[1:]))


def test_local_aws_backfill_and_rolling_cache_keep_the_same_history(monkeypatch):
    from data.fetchers.satellite_fetcher import SatFrame, SatelliteFeed

    local = SatelliteFeed(aws_meso=True)
    local.set_active_mode("meso1")
    reader = local._aws_feed
    monkeypatch.setattr(reader, "_get", lambda url: (
        _listing(*range(59)).encode() if f"/{T0:%Y/%j/%H}/" in url else b""
    ))

    def minutes(frames):
        return [int((frame.timestamp - T0).total_seconds() // 60) for frame in frames]

    picked = reader.list_new("meso1", "vis", T0 + timedelta(minutes=58))
    assert minutes(picked) == list(range(29, 49, 2)) + list(range(49, 59))

    # The renderer fills from newest to oldest while live scans keep arriving.
    for scan in [*reversed(picked), *_scans(59, 60), *_scans(7)]:
        local._push_frame("meso1", SatFrame(scan.timestamp, b"webp", BBOX), 0)
    assert minutes(local.frames("meso1")) == list(range(31, 51, 2)) + list(range(51, 61))


def test_local_aws_backfill_pins_radar_matches_outside_the_satellite_window(monkeypatch):
    from data.fetchers.satellite_fetcher import SatelliteFeed
    from session.loop import SATELLITE_TOLERANCE_S, frame_at

    local = SatelliteFeed(aws_meso=True)
    local.set_active_mode("meso1")
    old = T0 + timedelta(minutes=16, seconds=40)
    recent = T0 + timedelta(minutes=34, seconds=40)
    missing = T0 + timedelta(minutes=9)
    local.set_radar_times([old, recent, missing], history_seconds=48 * 60)
    reader = local._aws_feed
    monkeypatch.setattr(reader, "_get", lambda url: (
        _listing(*range(16, 59)).encode() if f"/{T0:%Y/%j/%H}/" in url else b""
    ))
    monkeypatch.setattr(feed, "render", lambda _scan: (b"webp", BBOX))

    now = T0 + timedelta(minutes=58)
    reader.poll(now, pairs=(("meso1", "vis"),))
    while reader.work():
        pass
    times = [frame.timestamp for frame in local.frames("meso1")]
    assert len(times) == 22
    assert times[frame_at(times, old, SATELLITE_TOLERANCE_S["meso1"])] == T0 + timedelta(minutes=16)
    assert times[frame_at(times, recent, SATELLITE_TOLERANCE_S["meso1"])] == T0 + timedelta(minutes=34)
    assert frame_at(times, missing, SATELLITE_TOLERANCE_S["meso1"]) is None


def test_after_the_first_listing_only_later_keys_are_asked_for(monkeypatch):
    f = feed.SatelliteFeed()
    urls = []

    def get(url):
        urls.append(url)
        if "start-after" in url:
            return _listing(11).encode()
        return _listing(9, 10).encode() if f"/{T0:%Y/%j/%H}/" in url else b""
    monkeypatch.setattr(f, "_get", get)
    first = f.list_new("meso1", "vis", T0 + timedelta(minutes=10))
    assert [s.timestamp.minute for s in first] == [9, 10]
    assert len(urls) == 2                       # the loop reaches into last hour
    assert "OR_ABI-L2-CMIPM1-M6C02" in urls[0]
    urls.clear()
    later = f.list_new("meso1", "vis", T0 + timedelta(minutes=11, seconds=30))
    assert [s.timestamp.minute for s in later] == [11]
    assert all("start-after=" in u for u in urls)


def test_the_newest_waiting_scan_is_rendered_first_and_a_bad_one_given_up(monkeypatch):
    f = feed.SatelliteFeed()
    monkeypatch.setattr(f._stop, "wait", lambda s: False)
    done = []
    f.new_frame.connect(lambda sector, band, when, webp, bbox: done.append(when.minute))

    def render(scan):
        if scan.timestamp.minute == 2:
            raise OSError("cut off")
        return b"img", BBOX
    monkeypatch.setattr(feed, "render", render)
    f._pending = {s.key: (s, 0) for s in _scans(1, 2, 3)}
    while f.work():
        pass
    assert done == [3, 1] and not f._pending


def _messages(hub):
    client = hub.connect()
    out = {}
    while not client.messages.empty():
        m = json.loads(client.messages.get_nowait())
        if "satellite" in m:
            out[m["satellite"]["sector"], m["satellite"]["band"]] = m["satellite"]
    return out


def test_a_new_browser_is_told_each_sectors_loop_and_can_fetch_it():
    hub = Hub()
    board = satellite.SatelliteBoard(hub, clock=lambda: T0)
    for m in (2, 1, 3):                         # a backfill arrives out of order
        board.on_frame("meso1", "vis", T0 + timedelta(minutes=m), b"img%d" % m, BBOX)
    board.on_conus_times([T0])
    got = _messages(hub)
    frames = got["meso1", "vis"]["frames"]
    assert [f["time"][14:16] for f in frames] == ["01", "02", "03"]
    assert board.image(frames[0]["token"]) == b"img1" and frames[0]["bbox"] == BBOX
    assert got["conus", "vis"]["frames"] == [{"time": T0.isoformat(), "iso": "2026-05-06T18:00:00.000Z",
                                           "vehicles": {}}]


def test_old_images_are_dropped():
    board = satellite.SatelliteBoard(Hub(), clock=lambda: T0)
    for m in range(90):
        board.on_frame("meso1", "vis", T0 + timedelta(minutes=m), b"x", BBOX)
    assert len(board._images) <= 10 + 20
    assert len(board._retired) <= satellite.KEEP_RETIRED
    assert board.image(f"meso1-vis-{int(T0.timestamp())}") is None


def test_night_follows_the_sun_over_the_sector():
    for hour, dark in ((18, False), (6, True)):      # about noon and midnight CST
        hub = Hub()
        board = satellite.SatelliteBoard(hub, clock=lambda: T0.replace(hour=hour))
        board.on_frame("meso1", "ir", T0, b"x", BBOX)
        assert _messages(hub)["meso1", "ir"]["night"] is dark


def test_the_server_serves_images_by_token_only():
    hub = Hub()
    board = satellite.SatelliteBoard(hub, clock=lambda: T0)
    board.on_frame("meso1", "vis", T0, b"RIFFimage", BBOX)
    token = _messages(hub)["meso1", "vis"]["frames"][0]["token"]
    srv = server.make_server(hub, "127.0.0.1", 0, "http://example.test/demo", satellite=board)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    def get(path):
        conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
        conn.request("GET", path)
        resp = conn.getresponse()
        return resp, resp.read()

    try:
        resp, body = get(f"/demo/satellite/frame.webp?t={token}")
        assert resp.status == 200 and body == b"RIFFimage"
        assert resp.getheader("Content-Type") == "image/webp"
        assert "immutable" in resp.getheader("Cache-Control")
        for path in ("/satellite/frame.webp", "/satellite/frame.webp?t=1"):
            assert get(path)[0].status == 404
        assert b'"satellite": true' in get("/")[1]
    finally:
        srv.shutdown()
        srv.server_close()


def test_a_scan_can_be_rendered_at_a_chosen_width():
    from archive.fetchers import goes_scan
    default = goes_scan._output_size("meso1", BBOX)
    assert default[0] == 1100 and goes_scan._output_size("meso1", BBOX, 2048)[0] == 2048


class _Clock:
    now = 1000.0

    def __call__(self):
        return self.now


def test_nothing_is_fetched_until_someone_watches_and_for_a_while_after(monkeypatch):
    clock, watching, urls, idled = _Clock(), [False], [], []
    f = feed.SatelliteFeed(watched=lambda: watching[0], clock=clock)
    f.idle.connect(idled.append)
    monkeypatch.setattr(f, "_get", lambda url: urls.append(url) or b"")
    monkeypatch.setattr(f, "fetch_conus_times", lambda: urls.append("conus") or [])
    f.meso_step()
    f.conus_step()
    assert not urls and not idled

    watching[0] = True
    f.meso_step()
    f.conus_step()
    assert "conus" in urls and len(urls) > 4

    watching[0] = False
    f._last_key["meso1", "vis"] = "seen"
    clock.now += feed.GRACE_S - 1
    urls.clear()
    f.meso_step()
    assert urls and not idled                   # still within the grace period

    clock.now += 2
    urls.clear()
    for _ in range(2):
        f.meso_step()
        f.conus_step()
    assert not urls and idled == ["meso", "conus"]
    assert not f._last_key                      # the next viewer starts fresh


def test_a_return_fetches_the_newest_and_only_what_is_missing(monkeypatch):
    held = {T0 + timedelta(minutes=m) for m in range(40, 60)}
    f = feed.SatelliteFeed(held=lambda sector, band, when: when in held)
    monkeypatch.setattr(f, "_get", lambda url: _listing(*range(30, 60)).encode()
                        if f"/{T0:%Y/%j/%H}/" in url else b"")
    got = [s.timestamp.minute for s in f.list_new("meso1", "vis", T0 + timedelta(minutes=59))]
    assert got[-1] == 59                        # held, but sent again to show the loop
    assert got[:-1] and max(got[:-1]) < 40


def test_an_idle_spell_never_leaves_old_images_current():
    hub = Hub()
    board = satellite.SatelliteBoard(hub, clock=lambda: T0)
    for m in range(5):
        board.on_frame("meso1", "vis", T0 + timedelta(minutes=m), b"x", BBOX)
    board.on_conus_times([T0])
    board.on_idle("meso")
    board.on_idle("conus")
    assert _messages(hub) == {}                 # a new browser isn't shown them
    assert board.has("meso1", "vis", T0)

    later = T0 + timedelta(hours=2)
    board.on_frame("meso1", "vis", later, b"new", BBOX)
    frames = _messages(hub)["meso1", "vis"]["frames"]
    assert [f["time"] for f in frames] == [later.isoformat()]
    assert not board.has("meso1", "vis", T0)


def test_frames_say_where_vehicles_were_for_a_satellite_loop():
    hub = Hub()
    board = satellite.SatelliteBoard(hub, positions_at=lambda when: {"V1": [when.minute, -99.0]})
    board.on_frame("meso1", "vis", datetime(2026, 5, 17, 22, 3, tzinfo=timezone.utc), b"x", [-100, 35, -90, 45])
    board.on_conus([(datetime(2026, 5, 17, 22, 5, tzinfo=timezone.utc), {"token": "c"})])
    client = hub.connect()
    sent = {}
    while not client.messages.empty():
        found = json.loads(client.messages.get_nowait()).get("satellite")
        if found:
            sent[found["sector"]] = found["frames"]
    assert sent["meso1"][0]["vehicles"] == {"V1": [3, -99.0]}
    assert sent["conus"][0]["vehicles"] == {"V1": [5, -99.0]}
    assert sent["conus"][0]["token"] == "c"
