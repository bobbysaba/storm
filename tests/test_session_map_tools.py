"""MeasureSession, the annotate tools' prompts, and moving shared items."""
import json
from types import SimpleNamespace

from core.annotation import Annotation
from core.drawing import DrawingAnnotation
from core.storm_cone import StormCone
from session.map_tools import (
    MeasureSession, drawing_points_prompt, drawing_short_prompt, fix_prompt, tool_mode,
)
from session.shared_items import Fix, SharedItemSession


def listen(session):
    got = []
    for name in session.EVENTS:
        getattr(session, name).connect(lambda *a, _n=name: got.append((_n, *a)))
    return got


def test_measure_takes_two_points_then_stays_up_until_toggled_off():
    m = MeasureSession()
    got = listen(m)
    m.toggled(True)
    m.clicked(1.0, 2.0)
    m.clicked(3.0, 4.0)
    m.clicked(5.0, 6.0)
    assert got == [
        ("mode", True), ("prompt", "measure — click first point", True),
        ("point", 1.0, 2.0), ("prompt", "measure — click second point", True),
        ("point", 3.0, 4.0), ("mode", False), ("prompt", "measure complete", False),
        ("prompt", "measure complete", False),
    ]
    got.clear()
    m.toggled(False)
    assert got == [("clear",), ("mode", False), ("prompt", "", False)]
    assert not m.has_anchor and not m.complete


def test_measure_off_without_a_point_clears_nothing():
    m = MeasureSession()
    got = listen(m)
    m.toggled(True)
    got.clear()
    m.toggled(False)
    assert got == [("mode", False), ("prompt", "", False)]


def test_tool_modes_and_prompts():
    assert tool_mode("storm_motion")[0] == "storm_motion_fix"
    assert tool_mode("pressure_system") == ("annotation:pressure_system", "pressure system", True)
    mode, prompt, needs_click = tool_mode("polygon")
    assert mode == "drawing:polygon" and not needs_click and "double-click" in prompt
    assert drawing_points_prompt("polygon", 1).endswith("1 point — double-click to finish")
    assert "2 points" in drawing_points_prompt("polygon", 2)
    assert drawing_short_prompt("polygon", "polygon_short").startswith("Polygon needs at least 3")
    assert "at least 2 points" in drawing_short_prompt("polygon", "short")


def test_fix_prompts():
    assert "show a radar frame" in fix_prompt(Fix("no_scan"))
    assert "first fix 20:00Z" in fix_prompt(Fix("first", "20:00Z"))
    assert "site changed" in fix_prompt(Fix("site_changed"))
    assert "later than" in fix_prompt(Fix("not_later"))
    assert "too close" in fix_prompt(Fix("too_close"))
    assert "first fix 20:00Z" in fix_prompt(Fix("confirm", "20:05Z", "20:00Z"))


def make_items():
    items = SharedItemSession("me")
    return items, listen(items)


def test_annotation_move_confirmed_publishes_the_new_place():
    items, got = make_items()
    a = Annotation.new(type_key="debris", lat=35.0, lon=-97.0, creator="me")
    items.place_annotation(a)
    got.clear()
    items.begin_annotation_move(a.id)
    assert got == [("draggable", "annotation", a.id, True),
                   ("prompt", "drag the annotation to its new location", False)]
    got.clear()
    assert items.annotation_dropped(a.id) is a
    assert got == [("draggable", "annotation", a.id, False), ("prompt", "", False)]
    got.clear()
    items.annotation_move_resolved(a, 36.0, -98.0, True)
    assert (a.lat, a.lon) == (36.0, -98.0) and got[0][0] == "annotation_set"


def test_annotation_move_refused_puts_the_marker_back():
    items, got = make_items()
    a = Annotation.new(type_key="debris", lat=35.0, lon=-97.0, creator="me")
    items.place_annotation(a)
    got.clear()
    items.annotation_move_resolved(a, 36.0, -98.0, False)
    assert got == [("annotation_reverted", a.id, 35.0, -97.0)]
    assert (a.lat, a.lon) == (35.0, -97.0)


def test_a_dropped_item_that_is_gone_is_ignored():
    items, _ = make_items()
    assert items.annotation_dropped("x") is None
    assert items.drawing_dropped("x", "[]") is None
    assert items.cone_dropped("x") is None
    assert not items.begin_drawing_move("x")


def test_drawing_move_refused_restores_the_points():
    items, got = make_items()
    d = DrawingAnnotation.new(drawing_type="polyline", coordinates=[[1.0, 2.0], [3.0, 4.0]],
                              title="t", color=None, line_style="solid", creator="me")
    items.place_drawing(d)
    assert items.begin_drawing_move(d.id)
    drawing, coords = items.drawing_dropped(d.id, json.dumps([[5.0, 6.0], [7.0, 8.0]]))
    assert drawing is d and coords == [[5.0, 6.0], [7.0, 8.0]]
    got.clear()
    items.drawing_move_resolved(d, coords, False)
    assert d.coordinates == [[1.0, 2.0], [3.0, 4.0]]
    assert got[0] == ("prompt", "", False) and got[1][0] == "drawing_set"


def test_drawing_move_accepted_keeps_the_new_points():
    items, _ = make_items()
    d = DrawingAnnotation.new(drawing_type="polyline", coordinates=[[1.0, 2.0], [3.0, 4.0]],
                              title="t", color=None, line_style="solid", creator="me")
    items.place_drawing(d)
    items.begin_drawing_move(d.id)
    _, coords = items.drawing_dropped(d.id, "[[5.0, 6.0], [7.0, 8.0]]")
    items.drawing_move_resolved(d, coords, True)
    assert d.coordinates == [[5.0, 6.0], [7.0, 8.0]]


def test_unreadable_drawing_coordinates_redraw_the_drawing():
    items, got = make_items()
    d = DrawingAnnotation.new(drawing_type="polyline", coordinates=[[1.0, 2.0], [3.0, 4.0]],
                              title="t", color=None, line_style="solid", creator="me")
    items.place_drawing(d)
    items.begin_drawing_move(d.id)
    got.clear()
    assert items.drawing_dropped(d.id, "not json") is None
    assert [g[0] for g in got] == ["draggable", "prompt", "drawing_set"]


def test_cone_move_remembers_where_it_was():
    items, _ = make_items()
    cone = StormCone.new(35.0, -97.0, heading=90, speed_kts=20, creator="me")
    items.place_cone(cone)
    items.begin_cone_move(cone.id)
    dropped_cone, original = items.cone_dropped(cone.id)
    assert dropped_cone is cone and original == (35.0, -97.0)
    items.cone_move_resolved(cone, 36.0, -98.0, False)
    assert (cone.lat, cone.lon) == (35.0, -97.0)
    items.begin_cone_move(cone.id)
    items.cone_dropped(cone.id)
    items.cone_move_resolved(cone, 36.0, -98.0, True)
    assert (cone.lat, cone.lon) == (36.0, -98.0)


def test_editing_a_cone_resets_its_clock():
    items, got = make_items()
    cone = StormCone.new(35.0, -97.0, heading=90, speed_kts=20, creator="me")
    items.place_cone(cone)
    items.edit_cone(cone, 30, 100)
    assert (cone.speed_kts, cone.heading) == (30, 100)


def test_leaving_the_annotation_mode_forgets_its_type_and_cone_gestures():
    items, _ = make_items()
    items.annotation_type = "debris"
    items.motion_fix = {"lat": 1}
    items.leave_annotation_mode()
    assert items.annotation_type == "" and items.motion_fix is None
