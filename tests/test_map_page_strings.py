"""Names and notes that arrive from the broker are data on the map page, never
script or markup."""
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.annotation import Annotation
from core.drawing import DrawingAnnotation
from core.storm_cone import StormCone
from ui.map.widget import MapWidget

HOSTILE = "a\\'); window.pwned=1; ('"
TEMPLATE = Path(__file__).resolve().parents[1] / "ui" / "map" / "map_template.html"


class Page:
    def __init__(self):
        self.scripts = []
        self.scheme_handler = SimpleNamespace(remove_station_plots=lambda ids: None)

    def run_js(self, script):
        self.scripts.append(script)


def _script(method, *args):
    page = Page()
    getattr(MapWidget, method)(page, *args)
    return page.scripts[-1]


@pytest.mark.parametrize("method, args", [
    ("remove_vehicle", ()), ("remove_drawing", ()), ("remove_annotation", ()), ("remove_storm_cone", ()),
    ("set_drawing_draggable", (True,)), ("set_annotation_draggable", (True,)),
    ("set_storm_cone_draggable", (True,)), ("move_annotation", (35.0, -97.0)),
    ("move_station_plot", (35.0, -97.0)), ("remove_station_plot", ()),
    ("remove_surface_station_plot", ()),
])
def test_ids_are_passed_as_strings(method, args):
    assert json.dumps(HOSTILE) in _script(method, HOSTILE, *args)


def test_an_annotations_text_is_passed_as_strings():
    a = Annotation(HOSTILE, HOSTILE, HOSTILE, 35.0, -97.0, "x", None)
    assert _script("add_annotation", a) == (
        f"stormAddAnnotation({json.dumps(HOSTILE)}, 35.0, -97.0, {json.dumps(HOSTILE)}, "
        f"{json.dumps(HOSTILE)});")


def test_drawing_and_cone_ids_are_passed_as_strings():
    d = DrawingAnnotation.new("polyline", [[35, -97], [36, -96]])
    c = StormCone.new(35.0, -97.0, heading=240, speed_kts=30)
    d.id = c.id = HOSTILE
    for method, item in (("add_drawing", d), ("add_storm_cone", c)):
        assert f"({json.dumps(HOSTILE)}, " in _script(method, item)


def test_the_page_never_builds_markup_from_a_label_or_vehicle_name():
    page = TEMPLATE.read_text(encoding="utf-8")
    assert not re.search(r"\(label \|\| 'FORK'\)\.toUpperCase\(\) \+ '</div>'", page)
    assert "+ p.vehicle +" not in page
