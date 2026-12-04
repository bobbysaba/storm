"""The browser viewer's radar: scans in, textures and a message out."""
import http.client
import io
import json
import threading
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest
from PIL import Image

from core.observation import Observation
from core.radar_scan import RadarScan
from data.radar.feed import RadarFeed
from web import radar, relay, server
from web.hub import Hub

T0 = datetime(2026, 5, 6, 18, tzinfo=timezone.utc)


def _scan(minutes=0, colormap="nws_ref"):
    raw = (np.arange(360 * 100).reshape(360, 100) % 256).astype(np.uint8)
    return RadarScan("KTLX", "N0B", T0 + timedelta(minutes=minutes), raw, -32, 90, "dBZ", colormap,
                     35.333, -97.278, np.arange(360) + 0.5, 125.0, 250.0,
                     value_table=np.linspace(-32, 95, 256, dtype=np.float32))


@pytest.fixture
def board(monkeypatch):
    # "raw bytes" are the scan itself
    monkeypatch.setattr(radar, "decode_nexrad_l3", lambda site, product, raw: raw)
    hub = Hub()
    return hub, radar.RadarBoard(hub)


def _radar_messages(hub):
    """The newest scan in each radar message a new browser is sent."""
    return [frames[-1] for frames in _loops(hub)]


def _loops(hub):
    client = hub.connect()
    messages = []
    while not client.messages.empty():
        messages.append(json.loads(client.messages.get_nowait()))
    return [m["radar"]["frames"] for m in messages if "radar" in m]


def test_a_browser_is_told_of_the_newest_scan_and_can_fetch_its_textures(board):
    hub, b = board
    scan = _scan()
    b.on_data("KTLX", "N0B", scan)
    (got,) = _radar_messages(hub)
    assert got["label"] == scan.label and got["time"] == T0.isoformat()
    assert got["meta"]["nAz"] == 360 and got["meta"]["nGates"] == 100
    assert got["token"] == f"KTLX-N0B-{int(T0.timestamp())}"
    data = Image.open(io.BytesIO(b.texture(got["token"], "data")))
    assert np.array_equal(np.asarray(data), scan.raw)
    assert b.texture(got["token"], "az") and b.texture(got["token"], "lut")


def test_an_older_scan_is_ignored_and_old_textures_are_dropped(board):
    hub, b = board
    b.on_data("KTLX", "N0B", _scan(10))
    first = _radar_messages(hub)[0]["token"]
    b.on_data("KTLX", "N0B", _scan(5))
    b.on_data("KTLX", "N0B", _scan(10))
    assert _radar_messages(hub)[0]["token"] == first
    for minutes in range(15, 55, 5):
        b.on_data("KTLX", "N0B", _scan(minutes))
    assert b.texture(first, "data") is None
    assert b.texture(_radar_messages(hub)[0]["token"], "data")


def test_the_loop_is_the_desktops_six_scans_oldest_first(board):
    hub, b = board
    for minutes in range(0, 35, 5):
        b.on_data("KTLX", "N0B", _scan(minutes))
    (frames,) = _loops(hub)
    assert [f["time"] for f in frames] == [(T0 + timedelta(minutes=m)).isoformat()
                                           for m in range(5, 35, 5)]
    assert all(b.texture(f["token"], "data") for f in frames)


def test_scans_from_before_a_gap_leave_the_loop(board):
    hub, b = board
    for minutes in (0, 5, 60):
        b.on_data("KTLX", "N0B", _scan(minutes))
    (frames,) = _loops(hub)
    assert [f["time"] for f in frames] == [(T0 + timedelta(minutes=60)).isoformat()]


def test_each_loop_scan_says_where_the_vehicles_were(monkeypatch):
    monkeypatch.setattr(radar, "decode_nexrad_l3", lambda site, product, raw: raw)
    vehicles = relay.VehicleBoard(Hub())
    for minutes, lat in ((2, 35.0), (3, 35.1), (12, 36.0)):
        when = T0 + timedelta(minutes=minutes)
        vehicles.on_obs(Observation(vehicle_id="probe1", timestamp=when, lat=lat, lon=-97.0), now=when)
    hub = Hub()
    b = radar.RadarBoard(hub, vehicles.positions_at)
    for minutes in (0, 3, 15):
        b.on_data("KTLX", "N0B", _scan(minutes))
    (frames,) = _loops(hub)
    # not heard from yet; a fix at that time; the last fix once past it
    assert [f["vehicles"] for f in frames] == [{}, {"probe1": [35.1, -97.0]},
                                               {"probe1": [36.0, -97.0]}]


def test_a_scan_the_browser_cant_draw_is_left_out(board):
    hub, b = board
    unpacked = _scan()
    unpacked.value_table = None
    b.on_data("KTLX", "N0B", unpacked)
    b.on_data("KTLX", "N0B", None)                      # didn't decode
    assert _radar_messages(hub) == []


def _packed(product, values, azimuths, minutes=0):
    """A scan whose gate codes index ``values``; code 0 is no data."""
    table = np.full(256, np.nan, dtype=np.float32)
    table[1:101] = np.arange(1, 101)
    return RadarScan("KTLX", product, T0 + timedelta(minutes=minutes), np.asarray(values, np.uint8),
                     -75, 75, "kt", "nws_vel", 35.333, -97.278, azimuths, 125.0, 250.0, value_table=table)


def test_other_products_show_only_where_reflectivity_does():
    # four 0.5 deg radials of reflectivity, three gates: strong, weak, none
    ref = _packed("N0B", [[40, 2, 0], [2, 40, 0], [40, 40, 40], [0, 0, 0]], [0.25, 0.75, 1.25, 1.75])
    same = _packed("N0G", np.full((4, 3), 7), [0.25, 0.75, 1.25, 1.75])
    assert radar.masked(same, ref).raw.tolist() == [[7, 0, 0], [0, 7, 0], [7, 7, 7], [0, 0, 0]]
    # 1 deg radials are cut in two, each half masked by its own reflectivity;
    # gates past the reflectivity's reach are hidden
    wide = _packed("N0C", [[5, 5, 5, 5], [6, 6, 6, 6]], [0.5, 1.5])
    got = radar.masked(wide, ref)
    assert got.raw.tolist() == [[5, 0, 0, 0], [0, 5, 0, 0], [6, 6, 6, 0], [0, 0, 0, 0]]
    assert got.azimuths_deg.tolist() == [0.25, 0.75, 1.25, 1.75]
    assert (wide.raw == [[5] * 4, [6] * 4]).all()           # the scan given is left alone


def test_each_product_has_its_own_loop_masked_by_the_nearest_reflectivity(board):
    hub, b = board
    az = np.arange(360) + 0.5
    for minutes, strong in ((0, 40), (5, 2)):
        b.on_data("KTLX", "N0B", _packed("N0B", np.full((360, 10), strong), az, minutes))
    for minutes in (1, 4):
        b.on_data("KTLX", "N0G", _packed("N0G", np.full((360, 10), 7), az, minutes))
    client = hub.connect()
    sent = [json.loads(client.messages.get_nowait()) for _ in range(client.messages.qsize())]
    loops = {m["radar"]["product"]: m["radar"]["frames"] for m in sent if "radar" in m}
    assert {p: len(f) for p, f in loops.items()} == {"N0B": 2, "N0G": 2}
    shown = [int(np.asarray(Image.open(io.BytesIO(b.texture(f["token"], "data")))).max())
             for f in loops["N0G"]]
    assert shown == [7, 0]


def test_the_server_serves_textures_by_token_only(board):
    hub, b = board
    b.on_data("KTLX", "N0B", _scan())
    token = _radar_messages(hub)[0]["token"]
    srv = server.make_server(hub, "127.0.0.1", 0, "http://example.test/demo", b, "KTLX")
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    def get(path):
        conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
        conn.request("GET", path)
        resp = conn.getresponse()
        return resp, resp.read()

    try:
        resp, body = get(f"/demo/radar/gl/data.png?t={token}")
        assert resp.status == 200 and body == b.texture(token, "data")
        assert resp.getheader("Content-Type") == "image/png"
        assert "immutable" in resp.getheader("Cache-Control")
        for path in ("/radar/gl/data.png", "/radar/gl/data.png?t=1",
                     f"/radar/gl/other.png?t={token}", "/radar/gl/../hub.py"):
            assert get(path)[0].status == 404, path
        assert b'"radarSite": "KTLX"' in get("/")[1]
    finally:
        srv.shutdown()
        srv.server_close()


def test_the_feed_fetches_only_as_many_old_scans_as_asked(monkeypatch):
    feed = RadarFeed(backfill=1)
    asked, got = [], []
    monkeypatch.setattr(feed, "_list_recent_datasets",
                        lambda site, product, n: asked.append(n) or [("id", "url")])
    monkeypatch.setattr(feed, "_download_url", lambda url: b"scan")
    feed.new_data.connect(lambda *args: got.append(args))
    feed._fetch_latest("KTLX", "N0B")
    assert asked == [1] and got == [("KTLX", "N0B", b"scan")]


def test_the_desktops_fetcher_repeats_the_feeds_events():
    from data.fetchers.radar_fetcher import RadarFetcher
    fetcher = RadarFetcher()
    got = []
    fetcher.new_data.connect(lambda *args: got.append(args))
    fetcher.set_site("ktlx")
    fetcher.feed.new_data.emit("KTLX", "N0B", b"scan")
    assert got == [("KTLX", "N0B", b"scan")] and fetcher.feed._site == "KTLX"


def test_the_desktops_radar_layer_still_draws_both_ways():
    from ui.map import radar_gl
    from ui.map.radar_layer import RadarOverlay

    class Map:
        def __init__(self):
            self.scripts, self.pngs, self.textures = [], [], []
            self.scheme_handler = self

        def run_js(self, script):
            self.scripts.append(script)

        def set_radar_png(self, png):
            self.pngs.append(png)

        def set_radar_gl(self, textures):
            self.textures.append(textures)

    m = Map()
    overlay = RadarOverlay(m)
    overlay.update(_scan())                     # as a PNG: live radar's default
    assert m.pngs[-1].startswith(b"\x89PNG") and "radar-overlay" in m.scripts[-1]
    overlay.inject_gl(radar_gl.build_payload(_scan()))
    assert set(m.textures[-1]) == {"data", "az", "lut"} and "stormSetRadarGL" in m.scripts[-1]
    overlay._maybe_adjust_grid(10_000.0)
    overlay._maybe_adjust_grid(10_000.0)
    overlay.clear()
    assert any("stormHideRadarGL" in s for s in m.scripts)
