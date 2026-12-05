"""ContextMenuSession: what the right-click menu knows about the point and the feature under it."""
import json

from session.context_menu import ContextMenuSession, parse_feature
from core.modes import ARCHIVE, VEHICLE

SITES = [
    {"site_id": "KTLX", "lat": 35.333, "lon": -97.278},
    {"site_id": "KVNX", "lat": 36.741, "lon": -98.128},
    {"site_id": "KINX", "lat": 36.175, "lon": -95.564},
    {"site_id": "KFDR", "lat": 34.362, "lon": -98.976},
    {"site_id": "", "lat": 0, "lon": 0},
]


class Inputs:
    def __init__(self, **kw):
        self.values = dict(mode=VEHICLE, hrrr=True, annotations=True, cones=True, sites=SITES,
                           excluded=set(), provider=None, annotation={}, drawing={},
                           followable=set(), series=set())
        self.values.update(kw)

    def mode(self): return self.values["mode"]
    def hrrr(self): return self.values["hrrr"]
    def annotations(self): return self.values["annotations"]
    def cones(self): return self.values["cones"]
    def radar_sites(self): return self.values["sites"]
    def radar_excluded(self): return self.values["excluded"]
    def provider_sounding(self): return self.values["provider"]
    def annotation_type(self, fid): return self.values["annotation"].get(fid)
    def drawing_title(self, fid): return self.values["drawing"].get(fid)
    def vehicle_followable(self, fid): return fid in self.values["followable"]
    def vehicle_timeseries(self, fid): return fid in self.values["series"]


def ctx(feature=None, lat=35.2, lon=-97.4, **kw):
    return ContextMenuSession(Inputs(**kw)).context(lat, lon, json.dumps(feature) if feature else "")


def test_bad_or_missing_feature_json_is_no_feature():
    assert parse_feature("") is None
    assert parse_feature("{not json") is None
    assert parse_feature("[1, 2]") is None
    assert parse_feature('{"kind": "vehicle"}') == {"kind": "vehicle"}


def test_point_context_carries_the_modes_and_nearest_sites():
    c = ctx()
    assert [s for s, _ in c.radar_sites] == ["KTLX", "KFDR", "KVNX"]
    assert c.mode == VEHICLE and c.hrrr and c.annotations and c.cones
    assert c.raob is not None


def test_archive_leaves_out_the_sites_it_has_no_data_for():
    c = ctx(mode=ARCHIVE, excluded={"KTLX"})
    assert [s for s, _ in c.radar_sites] == ["KFDR", "KVNX", "KINX"]


def test_annotation_is_named_and_an_unknown_one_dropped():
    c = ctx({"kind": "annotation", "id": "a1"}, annotation={"a1": "debris"})
    assert c.feature["type_key"] == "debris"
    assert ctx({"kind": "annotation", "id": "gone"}).feature is None


def test_drawing_gets_its_title_and_an_unknown_one_is_dropped():
    c = ctx({"kind": "drawing", "id": "d1"}, drawing={"d1": "Dryline"})
    assert c.feature["title"] == "Dryline"
    assert ctx({"kind": "drawing", "id": "gone"}).feature is None


def test_vehicle_follow_and_timeseries():
    c = ctx({"kind": "vehicle", "id": "v1"}, followable={"v1"}, series={"v1"})
    assert c.vehicle_followable and c.vehicle_timeseries
    c = ctx({"kind": "vehicle", "id": "v2"}, followable={"v1"})
    assert not c.vehicle_followable and not c.vehicle_timeseries


def test_surface_station_looks_for_the_radiosonde_at_the_station():
    near = ctx({"kind": "surface_station", "id": "KOKC", "lat": 35.39, "lon": -97.6}, lat=45.0, lon=-120.0)
    far = ctx(lat=45.0, lon=-120.0)
    assert near.raob["station_id"] != far.raob["station_id"]


def test_provider_sounding_only_near_its_launch():
    near = ctx(provider=(35.2, -97.4, "NSSL"))
    far = ctx(provider=(45.0, -100.0, "NSSL"))
    assert near.provider_sounding == "NSSL"
    assert far.provider_sounding == ""


def test_menu_and_track_menu():
    session = ContextMenuSession(Inputs())
    assert any(i.action == "measure_from" for i in session.menu(35.2, -97.4))
    items = session.track_menu(35.2, -97.4, '{"kind": "track_point", "id": 3}', None)
    assert [i.action for i in items if i.action] == ["title", "track_point_select",
                                                      "track_point_delete", "track_marker_add"]
