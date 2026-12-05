import json
import threading
import urllib.error
import urllib.request

import pytest

from web import hazard_text, server
from web.hazard_text import HazardText
from web.hub import Hub

WARNING_URL = "https://api.weather.gov/alerts/urn:oid:1"


def fc(*props):
    return json.dumps({"type": "FeatureCollection", "features": [
        {"type": "Feature", "geometry": None, "properties": p} for p in props]})


def keys(collection):
    return [f["properties"].get("text_key") for f in json.loads(collection)["features"]]


class Fetch:
    def __init__(self, text="some\ntext"):
        self.calls, self.text = [], text

    def __call__(self, kind, identifier):
        self.calls.append((kind, identifier))
        return self.text


def test_each_kind_is_tagged_and_fetched_with_the_servers_own_identifier():
    fetch = Fetch()
    texts = HazardText(fetch)
    outlook = texts.tag("spc", [fc({"spc_day": 1}), fc({"spc_day": 1})])
    layers = [
        texts.tag("mds", [fc({"name": "MD 0042"})])[0],
        texts.tag("watches", [fc({"watch_num": "0007", "event": "Tornado Watch"})])[0],
        texts.tag("nws", [fc({"warning_url": WARNING_URL, "prod_type": "Tornado Warning", "wfo": "KOUN"})])[0],
    ]
    assert keys(outlook[0]) == keys(outlook[1])
    found = [texts.get(keys(c)[0]) for c in [outlook[0], *layers]]
    assert [f["title"] for f in found] == [
        "DAY 1 CONVECTIVE OUTLOOK", "MESOSCALE DISCUSSION 0042", "TORNADO WATCH 0007",
        "Tornado Warning — KOUN"]
    assert fetch.calls == [("swo", "1"), ("mcd", "0042"), ("watch", "0007"), ("warning", WARNING_URL)]
    assert found[0]["text"] == "some text"


def test_archive_text_keeps_day_and_playback_time_with_the_request():
    calls = []

    def fetch(kind, identifier, *, archive=False):
        calls.append((kind, identifier, archive))
        return identifier

    texts = HazardText(fetch)
    tagged = texts.tag("spc", [fc({})], spc_day=6)[0]
    key = keys(tagged)[0]
    first, second = "2025-05-20T20:00:00Z", "2025-05-21T20:00:00Z"
    assert texts.get(key, first) == {"title": "DAY 4-8 CONVECTIVE OUTLOOK", "text": f"6|{first}"}
    texts.get(key, first)
    assert texts.get(key, second)["text"] == f"6|{second}"
    assert calls == [("swo", f"6|{first}", True), ("swo", f"6|{second}", True)]


def test_a_key_the_server_does_not_hold_is_never_fetched():
    fetch = Fetch()
    texts = HazardText(fetch)
    key = keys(texts.tag("mds", [fc({"name": "MD 0042"})])[0])[0]
    assert texts.get(WARNING_URL) is None
    assert texts.get("") is None
    texts.tag("mds", [fc()])                  # it expired
    assert texts.get(key) is None
    assert fetch.calls == []


def test_text_is_kept_then_fetched_again():
    fetch, now = Fetch(), [0.0]
    texts = HazardText(fetch, clock=lambda: now[0])
    key = keys(texts.tag("mds", [fc({"name": "MD 0042"})])[0])[0]
    texts.get(key)
    texts.tag("mds", [fc({"name": "MD 0042"})])
    texts.get(key)
    assert len(fetch.calls) == 1
    now[0] = hazard_text.KEEP_S
    texts.get(key)
    assert len(fetch.calls) == 2


def test_new_outlook_polygons_fetch_the_outlook_again():
    fetch = Fetch()
    texts = HazardText(fetch)
    for _ in range(2):
        key = keys(texts.tag("spc", [fc({"spc_day": 1})])[0])[0]
        texts.get(key)
    assert len(fetch.calls) == 2


def test_a_failure_does_not_show_its_reason():
    texts = HazardText(Fetch("Failed to load discussion:\n<urlopen error /secret/path>"))
    key = keys(texts.tag("mds", [fc({"name": "MD 0042"})])[0])[0]
    assert texts.get(key)["text"] == hazard_text.FAILED


def test_served_by_key():
    texts = HazardText(Fetch())
    key = keys(texts.tag("mds", [fc({"name": "MD 0042"})])[0])[0]
    srv = server.make_server(Hub(), "127.0.0.1", 0, "http://example.test/demo", texts=texts)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{srv.server_address[1]}/demo/hazard/text?k="
        with urllib.request.urlopen(url + key) as reply:
            assert json.load(reply) == {"title": "MESOSCALE DISCUSSION 0042", "text": "some text"}
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(url + "mcd-0000")
        assert err.value.code == 404
    finally:
        srv.shutdown()
        srv.server_close()
