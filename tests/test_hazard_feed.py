"""HazardFeed, and HazardFetcher (its Qt side). Payload size: server-side coordinate rounding, compact JSON, no raw-byte cache."""
import json
import subprocess
import sys
from email.message import Message
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError, URLError

import pytest

from data.hazards import feed as hf

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("url", [
    hf._spc_layer_url(1),
    hf._spc_layer_url(19),
    hf.SPC_MD_URL,
    hf.WWA_WARNINGS_URL,
    hf.WWA_WATCHES_URL,
])
def test_queries_request_rounded_geometry(url):
    assert "geometryPrecision=4" in url


def test_empty_fc_json_matches_sentinel():
    assert hf._fc_json([]) == hf._EMPTY_FC_STR
    assert not hf._fc_has_features(hf._fc_json([]))


def test_fc_json_is_compact():
    s = hf._fc_json([{"type": "Feature", "geometry": None, "properties": {"a": 1}}])
    assert ", " not in s and ": " not in s
    assert json.loads(s)["features"][0]["properties"] == {"a": 1}


class _Resp:
    def __init__(self, body, etag="abc"):
        self._body = body
        self.headers = {"ETag": etag}

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_get_raw_304_returns_unchanged_without_keeping_bytes():
    f = hf.HazardFeed()
    url = hf.SPC_MD_URL
    with mock.patch.object(hf, "urlopen", return_value=_Resp(b'{"features":[]}')):
        raw, changed = f._get_raw(url)
    assert (raw, changed) == (b'{"features":[]}', True)
    assert not hasattr(f, "_raw_cache")

    not_modified = HTTPError(url, 304, "Not Modified", Message(), None)
    with mock.patch.object(hf, "urlopen", side_effect=not_modified) as m:
        raw, changed = f._get_raw(url)
    assert (raw, changed) == (b"", False)
    assert m.call_args[0][0].get_header("If-none-match") == "abc"


def test_spc_mds_cached_compact():
    f = hf.HazardFeed()
    body = json.dumps({"type": "FeatureCollection", "features": [{
        "type": "Feature",
        "geometry": {"type": "Polygon", "coordinates": [[[-97.71, 39.922], [-97.5, 39.9], [-97.71, 39.922]]]},
        "properties": {"name": "MD 2101"},
    }]}).encode()
    with mock.patch.object(f, "_get_raw", return_value=(body, True)):
        f._fetch_spc_mds()
    assert ", " not in f._mds_cache
    assert json.loads(f._mds_cache)["features"][0]["properties"]["name"] == "MD 2101"


def test_active_layers_in_legend_order():
    f = hf.HazardFeed()
    assert f.active_layers() == []
    f.set_nws_enabled(True)
    f.set_spc_mds_enabled(True)
    f.set_spc_product_enabled("wind", True)
    f.set_spc_category_enabled("ENH", True)
    assert f.active_layers() == ["spc-cat", "spc-wind", "spc-mds", "nws-warnings"]


def test_a_listener_that_raises_does_not_stop_the_others():
    f = hf.HazardFeed()
    got = []
    f.fetch_error.connect(lambda _msg: 1 / 0)
    f.fetch_error.connect(got.append)
    f.fetch_error.emit("x")
    assert got == ["x"]


def test_hazards_import_without_qt():
    code = ("import sys; sys.modules['PyQt6'] = None\n"
            "import data.hazards.feed, data.hazards.discussion\n"
            "data.hazards.feed.HazardFeed()")
    subprocess.run([sys.executable, "-c", code], cwd=ROOT, check=True)


def test_fetcher_repeats_every_event_as_a_signal():
    pytest.importorskip("PyQt6")
    from data.fetchers.hazard_fetcher import HazardFetcher
    fetcher = HazardFetcher()
    args = {"spc_received": tuple("abcdef"), "nws_raw_phenoms_received": ({"TO"},),
            "connectivity_changed": (False,), "up_to_date": ()}
    for name in hf.HazardFeed.EVENTS:
        got = []
        getattr(fetcher, name).connect(lambda *a, got=got: got.append(a))
        sent = args.get(name, ("x",))
        getattr(fetcher.feed, name).emit(*sent)
        assert got == [sent], name


def test_a_deleted_fetcher_is_ignored():
    pytest.importorskip("PyQt6")
    from PyQt6 import sip
    from data.fetchers.hazard_fetcher import HazardFetcher
    fetcher = HazardFetcher()
    feed = fetcher.feed
    sip.delete(fetcher)
    feed.fetch_error.emit("late")


def _serve(pages):
    """urlopen answering with the features of the query's layer, by layer id."""
    def opened(req, timeout):
        labels = pages[int(req.full_url.split("/query")[0].rsplit("/", 1)[1])]
        return _Resp(json.dumps({"features": [
            {"type": "Feature", "geometry": None, "properties": {"LABEL": x}} for x in labels]}).encode())
    return mock.patch.object(hf, "urlopen", side_effect=opened)


def _labels(feed, key):
    fc = feed._spc_cache_by_day[feed._spc_day][hf.SPC_KEYS.index(key)]
    return [f["properties"]["LABEL"] for f in json.loads(fc)["features"]]


@pytest.mark.parametrize("first, second", [("prob", "sig"), ("sig", "prob")])
def test_day_3_prob_and_sig_share_a_layer(first, second):
    f = hf.HazardFeed()
    f.set_spc_day(3)
    with _serve({19: ["15"], 18: ["SIGN"]}):
        f.set_spc_product_enabled(first, True)
        f._fetch_spc()
        f.set_spc_product_enabled(first, False)
        f.set_spc_product_enabled(second, True)
        f._fetch_spc()
    assert _labels(f, "prob") == ["15", "SIGN"]
    assert _labels(f, "sig") == ["SIGN"]


@pytest.mark.parametrize("sig", ["SIGN", "CIG1", "CIG2", "CIG3"])
def test_significant_area_survives_new_probabilities(sig):
    f = hf.HazardFeed()
    f.set_spc_product_enabled("wind", True)
    for prob in ("15", "30"):
        with _serve({7: [prob], 6: [sig]}):
            f._fetch_spc()
        assert _labels(f, "wind") == [prob, sig]


def test_new_significant_area_replaces_the_old():
    f = hf.HazardFeed()
    f.set_spc_product_enabled("wind", True)
    for sig in ("CIG1", "CIG2"):
        with _serve({7: ["15"], 6: [sig]}):
            f._fetch_spc()
    assert _labels(f, "wind") == ["15", "CIG2"]


def test_offline_after_two_failed_cycles_and_back():
    f = hf.HazardFeed()
    got = []
    f.connectivity_changed.connect(got.append)
    f.set_nws_enabled(True)
    f.set_spc_mds_enabled(True)
    with mock.patch.object(hf, "urlopen", side_effect=URLError("down")):
        f._fetch_cycle()
        assert got == []
        f._fetch_cycle()
        f._fetch_cycle()
    assert got == [False]
    not_modified = HTTPError("u", 304, "Not Modified", Message(), None)
    with mock.patch.object(hf, "urlopen", side_effect=not_modified):
        f._fetch_cycle()
    assert got == [False, True]


def _count(event):
    got = []
    event.connect(lambda: got.append(1))
    return got


def _cycle(feed, reply):
    with mock.patch.object(hf, "urlopen", side_effect=reply):
        feed._fetch_cycle()


def _ok(req, timeout):
    return _Resp(b'{"features":[]}')


def test_up_to_date_after_an_unchanged_poll():
    f = hf.HazardFeed()
    f.set_nws_enabled(True)
    got = _count(f.up_to_date)
    _cycle(f, _ok)
    _cycle(f, URLError("down"))
    assert len(got) == 1
    _cycle(f, _ok)
    assert len(got) == 2


def test_a_failing_outlook_is_not_cleared_by_a_good_warnings_poll():
    f = hf.HazardFeed()
    f.set_nws_enabled(True)
    f.set_spc_category_enabled("ENH", True)
    got = _count(f.up_to_date)

    def spc_down(req, timeout):
        if "spc_wx_outlks" in req.full_url.lower():
            raise URLError("down")
        return _ok(req, timeout)
    _cycle(f, spc_down)
    _cycle(f, spc_down)                               # retried, still down
    assert got == []
    f.set_spc_category_enabled("ENH", False)
    _cycle(f, _ok)
    assert len(got) == 1


def test_an_unreadable_reply_is_tried_again():
    f = hf.HazardFeed()
    f.set_nws_enabled(True)
    errors, got = [], _count(f.up_to_date)
    f.fetch_error.connect(errors.append)
    for _ in range(2):
        _cycle(f, lambda req, timeout: _Resp(b"{bad"))
    assert len(errors) == 2 and got == []


@pytest.mark.parametrize("error", [HTTPError("u", 500, "", Message(), None), ConnectionResetError()])
def test_a_failed_probability_layer_is_fetched_at_the_next_poll(error):
    f = hf.HazardFeed()
    f.set_spc_product_enabled("tor", True)
    layers = {3: ["5"], 2: ["CIG1"]}

    def served(down):
        def opened(req, timeout):
            layer = int(req.full_url.split("/query")[0].rsplit("/", 1)[1])
            if layer == down:
                raise error
            return _Resp(json.dumps({"features": [
                {"type": "Feature", "geometry": None, "properties": {"LABEL": x}}
                for x in layers[layer]]}).encode())
        return opened
    _cycle(f, served(down=3))
    assert _labels(f, "tor") == ["CIG1"]
    _cycle(f, served(down=None))
    assert _labels(f, "tor") == ["5", "CIG1"]

