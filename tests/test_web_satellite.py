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
    assert all(b - a <= 3 + 1 for a, b in zip(minutes, minutes[1:]))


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
    assert got["conus", "vis"]["frames"] == [{"time": T0.isoformat(), "iso": "2026-05-06T18:00:00.000Z"}]


def test_old_images_are_dropped():
    board = satellite.SatelliteBoard(Hub(), clock=lambda: T0)
    for m in range(90):
        board.on_frame("meso1", "vis", T0 + timedelta(minutes=m), b"x", BBOX)
    assert len(board._images) <= 10 + 14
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
