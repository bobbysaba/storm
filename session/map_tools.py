"""The map tools that take clicks: the measure tool, and what the annotate tools
say while they work. The window owns the dialogs and the click-mode switch; the
words and the measure steps are here."""
from core.annotation import ANNOTATION_TYPE_MAP
from core.drawing import DRAWING_TYPE_MAP
from core.events import Event


def tool_mode(type_key: str) -> tuple[str, str, bool]:
    """(click mode, prompt, needs a click) for an annotate tool picked in the drawer."""
    if type_key in DRAWING_TYPE_MAP:
        label = DRAWING_TYPE_MAP[type_key]["label"]
        return (f"drawing:{type_key}",
                f"{label} — click to add points, double-click to finish", False)
    if type_key == "storm_motion":
        return ("storm_motion_fix", "storm cone — select first radar feature position", False)
    if type_key == "pressure_system":
        label = "pressure system"
    else:
        label = ANNOTATION_TYPE_MAP.get(type_key, {}).get("label", "annotation")
    return f"annotation:{type_key}", label, True


def drawing_points_prompt(drawing_type: str, count: int) -> str:
    label = DRAWING_TYPE_MAP.get(drawing_type, {}).get("label", "")
    return f"{label} — {count} point{'s' if count != 1 else ''} — double-click to finish"


def drawing_short_prompt(drawing_type: str, outcome: str) -> str:
    """What to say when a double-click ended a drawing that is too short."""
    if outcome == "polygon_short":
        return "Polygon needs at least 3 points — keep drawing, then double-click to finish"
    label = DRAWING_TYPE_MAP.get(drawing_type, {}).get("label", "Drawing")
    return f"{label} needs at least 2 points — keep drawing, then double-click to finish"


def fix_prompt(fix) -> str:
    """What to say after a click in storm-motion mode (a ``Fix`` that is not a
    "confirm"; the caller asks the user about those)."""
    if fix.kind == "no_scan":
        return "storm cone — show a radar frame before selecting motion"
    if fix.kind == "first":
        return (f"storm cone — first fix {fix.time_label}; move to a later radar frame"
                " and select the same feature")
    if fix.kind == "site_changed":
        return "storm cone — radar site changed; select the first fix again"
    if fix.kind == "not_later":
        return "storm cone — choose a radar frame later than the first fix"
    if fix.kind == "too_close":
        return "storm cone — second fix is too close; choose the same feature on a later frame"
    return f"storm cone — first fix {fix.first_label}; select a second point"


class MeasureSession:
    """
    Events:
      mode(on): the map's measure cursor
      point(lat, lon): a point for the map to draw
      clear(): take a partial or finished measurement off the map
      prompt(text, needs_click): what the next click does; "" clears it
    """

    EVENTS = ("mode", "point", "clear", "prompt")

    def __init__(self):
        for name in self.EVENTS:
            setattr(self, name, Event())
        self.has_anchor = False
        self.complete = False

    def toggled(self, active: bool) -> None:
        if active:
            self.has_anchor = False
            self.complete = False
            self.mode.emit(True)
            self.prompt.emit("measure — click first point", True)
            return
        if self.has_anchor or self.complete:
            self.clear.emit()
        self.has_anchor = False
        self.complete = False
        self.mode.emit(False)
        self.prompt.emit("", False)

    def clicked(self, lat: float, lon: float) -> None:
        if self.complete:
            self.prompt.emit("measure complete", False)
            return
        self.point.emit(lat, lon)
        if not self.has_anchor:
            self.has_anchor = True
            self.prompt.emit("measure — click second point", True)
        else:
            # the line stays up until the tool is toggled off
            self.has_anchor = False
            self.complete = True
            self.mode.emit(False)
            self.prompt.emit("measure complete", False)


class MapToolsSession:
    """The one click tool the browser has (measure), behind a named mode.

    Events:
      mode(name): the active tool's name, "" when none
      point(lat, lon): a point for the map to draw
      clear(): take a partial or finished measurement off the map
      prompt(text): what the next click does; "" clears it
    """

    EVENTS = ("mode", "point", "clear", "prompt")

    def __init__(self):
        for name in self.EVENTS:
            setattr(self, name, Event())
        self.mode_name = ""
        self._measure = MeasureSession()
        self._measure.point.connect(lambda lat, lon: self.point.emit(lat, lon))
        self._measure.clear.connect(lambda: self.clear.emit())
        self._measure.prompt.connect(lambda text, needs_click: self.prompt.emit(text))
        self._measure.mode.connect(self._measure_mode)

    def _measure_mode(self, on: bool) -> None:
        # the measure session turns itself off when the second point lands
        name = "measure" if on else ""
        if name != self.mode_name:
            self.mode_name = name
            self.mode.emit(name)

    def enter(self, name: str) -> None:
        if name == "measure":
            self._measure.toggled(True)

    def exit(self) -> None:
        if self.mode_name == "measure" or self._measure.has_anchor or self._measure.complete:
            self._measure.toggled(False)

    def map_clicked(self, lat: float, lon: float) -> None:
        if self.mode_name == "measure":
            self._measure.clicked(lat, lon)
