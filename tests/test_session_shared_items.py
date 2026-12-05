"""SharedItemSession: the team's annotations, drawings and storm cones."""
from datetime import datetime, timedelta, timezone

from core.annotation import Annotation
from core.drawing import DrawingAnnotation
from core.events import Event
from core.storm_cone import StormCone
from session.shared_items import MIN_FIX_DISTANCE_NM, SharedItemSession

NOW = datetime(2026, 5, 1, 20, 0, tzinfo=timezone.utc)


class FakeSync:
    """Stands in for AnnotationSync, DrawingSync and StormConeSync."""

    def __init__(self):
        for name in ("annotation_received", "annotation_deleted", "drawing_received",
                     "drawing_deleted", "cone_received", "cone_deleted"):
            setattr(self, name, Event())
        self.sent = []

    def publish_create(self, item):
        self.sent.append(("create", item.id))

    def publish_update(self, item):
        self.sent.append(("update", item.id))

    def publish_delete(self, item_id):
        self.sent.append(("delete", item_id))


class Scan:
    def __init__(self, minutes, site="KTLX"):
        self.scan_time = NOW + timedelta(minutes=minutes)
        self.site = site
        self.product = "REF"


def make(sync=True, now=lambda: NOW):
    s = FakeSync() if sync else None
    session = SharedItemSession("me", s, s, s, now=now)
    got = []
    for name in SharedItemSession.EVENTS:
        getattr(session, name).connect(lambda *a, _n=name: got.append((_n, *a)))
    return session, got, s


def annotation(type_key="debris", lat=35.0, lon=-97.0):
    return Annotation.new(type_key=type_key, lat=lat, lon=lon, label="x", creator="me")


def drawing(kind="polyline"):
    return DrawingAnnotation.new(drawing_type=kind, coordinates=[[35, -97], [35.1, -97.1]],
                                 title="t", color=None, line_style="solid", creator="me")


def cone(created=NOW):
    c = StormCone.new(35.0, -97.0, heading=240, speed_kts=25, valid_at=NOW, creator="me")
    c.created_at = created
    return c


def names(got):
    return [g[0] for g in got]


def test_placing_shows_publishes_and_lights_the_layer():
    session, got, sync = make()
    a = annotation()
    session.place_annotation(a)
    assert session.annotations == {a.id: a}
    assert names(got) == ["annotation_set", "layer"]
    assert got[0][2] is False and got[1][1:] == ("annotations", True)
    assert sync.sent == [("create", a.id)]


def test_an_edit_redraws_and_is_published_as_an_update_without_touching_the_layer():
    session, got, sync = make()
    a = annotation()
    session.place_annotation(a)
    got.clear()
    session.update_annotation(a)
    assert got == [("annotation_set", a, True)]
    assert sync.sent[-1] == ("update", a.id)


def test_deleting_the_last_item_turns_the_layer_off():
    session, got, sync = make()
    a = annotation()
    session.place_annotation(a)
    got.clear()
    session.delete_annotation(a.id)
    assert session.annotations == {}
    assert got == [("annotation_removed", a.id), ("layer", "annotations", False)]
    assert sync.sent[-1] == ("delete", a.id)


def test_the_annotations_layer_counts_drawings_too():
    session, got, _ = make()
    a, d = annotation(), drawing()
    session.place_annotation(a)
    session.place_drawing(d)
    got.clear()
    session.delete_annotation(a.id)
    assert got[-1] == ("layer", "annotations", True)
    session.delete_drawing(d.id)
    assert got[-1] == ("layer", "annotations", False)


def test_placing_a_fork_replaces_the_old_one():
    session, got, sync = make()
    session.place_fork(35.0, -97.0)
    first = next(iter(session.annotations))
    session.place_fork(36.0, -98.0)
    assert len(session.annotations) == 1 and first not in session.annotations
    assert ("delete", first) in sync.sent
    assert next(iter(session.annotations.values())).lat == 36.0


def test_what_arrives_from_the_team_is_shown_but_not_published_back():
    session, got, sync = make()
    a, d, c = annotation(), drawing(), cone()
    sync.annotation_received.emit(a)
    sync.drawing_received.emit(d)
    sync.cone_received.emit(c)
    assert (session.annotations, session.drawings, session.cones) == ({a.id: a}, {d.id: d}, {c.id: c})
    assert sync.sent == []
    sync.annotation_deleted.emit(a.id, "2026-05-01T20:00:00Z")
    sync.drawing_deleted.emit(d.id)
    sync.cone_deleted.emit(c.id)
    assert not session.annotations and not session.drawings and not session.cones
    assert sync.sent == []


def test_archive_has_no_syncs_and_publishes_nothing():
    session, got, _ = make(sync=False)
    session.place_cone(cone())
    session.receive_annotation(annotation())
    assert names(got) == ["cone_set", "layer", "annotation_set", "layer"]


def test_cones_expire_after_an_hour_without_a_delete_being_published():
    clock = [NOW]
    session, got, sync = make(now=lambda: clock[0])
    old, fresh = cone(NOW - timedelta(minutes=61)), cone(NOW - timedelta(minutes=59))
    session.receive_cone(old)
    session.receive_cone(fresh)
    got.clear()
    session.expire_cones()
    assert list(session.cones) == [fresh.id]
    assert got == [("cone_removed", old.id), ("layer", "storm_cones", True)]
    assert sync.sent == []
    clock[0] = NOW + timedelta(hours=2)
    session.expire_cones()
    assert got[-1] == ("layer", "storm_cones", False)


def test_a_drawing_collects_points_and_finishes_at_the_double_click():
    session, _, _ = make()
    session.begin_drawing("polyline")
    session.add_drawing_point(35.0, -97.0)
    session.add_drawing_point(35.1, -97.1)
    assert session.finish_drawing(35.2, -97.2) == "ok"
    assert session.drawing_points == [[35.0, -97.0], [35.1, -97.1], [35.2, -97.2]]


def test_a_double_click_is_not_counted_as_the_click_before_it():
    session, _, _ = make()
    session.begin_drawing("polyline")
    session.add_drawing_point(35.0, -97.0)
    session.add_drawing_point(35.2, -97.2)          # the double-click's first click
    assert session.finish_drawing(35.2, -97.2) == "ok"
    assert session.drawing_points == [[35.0, -97.0], [35.2, -97.2]]


def test_a_drawing_needs_two_points_and_a_polygon_three():
    session, _, _ = make()
    session.begin_drawing("polyline")
    assert session.finish_drawing(35.0, -97.0) == "short"
    session.begin_drawing("polygon")
    session.add_drawing_point(35.0, -97.0)
    assert session.finish_drawing(35.1, -97.1) == "polygon_short"
    session.add_drawing_point(35.2, -97.0)
    assert session.finish_drawing(35.3, -97.3) == "ok"


def test_cancelling_a_drawing_forgets_it():
    session, _, _ = make()
    session.begin_drawing("polygon")
    session.add_drawing_point(35.0, -97.0)
    session.cancel_drawing()
    assert session.drawing_type == "" and session.drawing_points == []


def test_storm_motion_needs_a_radar_frame():
    session, _, _ = make()
    assert session.storm_motion_click(35.0, -97.0, None).kind == "no_scan"
    assert session.motion_fix is None


def test_two_fixes_on_later_frames_give_the_motion():
    session, _, _ = make()
    first = session.storm_motion_click(35.0, -97.0, Scan(0))
    assert first.kind == "first" and first.time_label == "20:00Z"
    fix = session.storm_motion_click(35.1, -96.9, Scan(10))
    assert fix.kind == "confirm" and fix.first_label == "20:00Z" and fix.time_label == "20:10Z"
    assert 0 <= fix.motion["heading"] < 360 and fix.motion["speed_kts"] > 0

    session.make_cone_from_fix(35.1, -96.9, fix)
    (placed,) = session.cones.values()
    assert (placed.heading, placed.speed_kts) == (fix.motion["heading"], fix.motion["speed_kts"])
    assert session.motion_fix is None


def test_a_second_fix_on_another_site_drops_the_first():
    session, _, _ = make()
    session.storm_motion_click(35.0, -97.0, Scan(0))
    assert session.storm_motion_click(35.1, -96.9, Scan(10, site="KVNX")).kind == "site_changed"
    assert session.motion_fix is None


def test_a_second_fix_must_be_later_and_far_enough_away_and_keeps_the_first_otherwise():
    session, _, _ = make()
    session.storm_motion_click(35.0, -97.0, Scan(10))
    assert session.storm_motion_click(35.1, -96.9, Scan(0)).kind == "not_later"
    assert session.storm_motion_click(35.0, -97.0, Scan(20)).kind == "too_close"
    assert session.motion_fix is not None
    assert MIN_FIX_DISTANCE_NM > 0


def test_a_cone_dragged_into_place_uses_the_pending_speed_and_heading():
    session, _, _ = make()
    session.pending_cone = {"speed_kts": 30, "heading": 210}
    session.make_cone_from_params(35.0, -97.0)
    (placed,) = session.cones.values()
    assert (placed.speed_kts, placed.heading) == (30, 210)
    assert session.pending_cone is None


def test_resetting_the_gestures_clears_both():
    session, _, _ = make()
    session.pending_cone = {"speed_kts": 30, "heading": 210}
    session.storm_motion_click(35.0, -97.0, Scan(0))
    session.reset_cone_gestures()
    assert session.pending_cone is None and session.motion_fix is None
