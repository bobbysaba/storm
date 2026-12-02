"""Clicked hazards: which texts they have, and the URLs the texts come from."""
import json
from unittest import mock

import pytest

from data import endpoints
from data.hazards import discussion

TS = "2024-05-17T00:30:00Z"


def _feature(source, **props):
    return {"source": source, "properties": props}


@pytest.mark.parametrize("feature, live, archived", [
    (_feature("spc-tor", spc_day=2), ("DAY 2 CONVECTIVE OUTLOOK", "swo", "2"), f"2|{TS}"),
    (_feature("spc-cat"), ("DAY 3 CONVECTIVE OUTLOOK", "swo", "3"), f"3|{TS}"),
    (_feature("spc-prob", spc_day=5), ("DAY 4-8 CONVECTIVE OUTLOOK", "swo", "5"), f"5|{TS}"),
    (_feature("spc-mds", name="MD 812"), ("MESOSCALE DISCUSSION 0812", "mcd", "0812"), "0812"),
    (_feature("spc-watches", watch_num="0029", event="Tornado Watch"),
     ("TORNADO WATCH 0029", "watch", "0029"), f"0029|{TS}"),
    (_feature("nws-warnings", warning_url="http://x/1", prod_type="TORNADO WARNING", wfo="OUN"),
     ("Tornado Warning — OUN", "warning", "http://x/1"), "http://x/1"),
])
def test_targets(feature, live, archived):
    assert discussion.targets(feature, 3) == [live]
    assert discussion.targets([feature], 3, TS) == [(*live[:2], archived)]


def test_features_without_text_are_skipped():
    assert discussion.targets([_feature("spc-watches"), _feature("nws-warnings"), _feature("cwa")], 1) == []


@pytest.mark.parametrize("kind, identifier, url", [
    ("swo", "1", f"{endpoints.IEM_AFOS}?pil=SWODY1&limit=1&fmt=text"),
    ("swo", "6", f"{endpoints.IEM_AFOS}?pil=SWOD48&limit=1&fmt=text"),
    ("swo", f"2|{TS}", f"{endpoints.IEM_AFOS}?pil=SWODY2&limit=1&fmt=text&sdate=2024-05-17&edate=2024-05-18"),
    ("mcd", "0812", endpoints.spc_md_text("0812")),
    ("watch", "0029", f"{endpoints.IEM_AFOS}?pil=SEL9&limit=1&fmt=text"),
    ("watch", f"0029|{TS}", f"{endpoints.IEM_AFOS}?pil=SEL9&limit=1&fmt=text&sdate=2024-05-16&edate=2024-05-18"),
])
def test_text_urls(kind, identifier, url):
    with mock.patch.object(discussion, "_fetch", return_value="TEXT") as fetch:
        assert discussion.fetch_text(kind, identifier) == "TEXT"
    fetch.assert_called_once_with(url)


def test_live_warning_text_joins_its_parts():
    body = json.dumps({"properties": {"headline": "H", "description": "", "instruction": "I"}})
    with mock.patch.object(discussion, "_fetch", return_value=body):
        assert discussion.fetch_text("warning", "http://x/1") == "H\n\nI"
    with mock.patch.object(discussion, "_fetch", return_value="<html>"):
        assert discussion.fetch_text("warning", "http://x/1") == "(Warning text unavailable)"


def test_archive_warning_text_comes_from_iems_vtec_api():
    viewer = "https://x/?year=2024&wfo=OUN&phenomena=TO&significance=W&eventid=0042"
    body = json.dumps({"event_exists": True, "report": {"text": "WARNING"}})
    with mock.patch.object(discussion, "_fetch", return_value=body) as fetch:
        assert discussion.fetch_text("warning", viewer, archive=True) == "WARNING"
    fetch.assert_called_once_with(
        f"{endpoints.IEM_VTEC_EVENT}?wfo=OUN&year=2024&phenomena=TO&significance=W&etn=42")


def test_a_failure_becomes_the_text():
    with mock.patch.object(discussion, "_fetch", side_effect=OSError("no network")):
        assert discussion.fetch_text("mcd", "0812") == "Failed to load discussion:\nno network"
