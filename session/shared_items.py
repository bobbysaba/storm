"""The items the team shares on the map: annotations, drawings and storm cones,
plus the two gestures that build them (a drawing in progress, a storm-motion fix
from two radar frames)."""
import json
import logging
import threading
from datetime import datetime, timedelta, timezone
from typing import NamedTuple

from core.annotation import Annotation
from core.drawing import DrawingAnnotation
from core.events import Event
from core.storm_cone import StormCone, motion_from_fixes
from core.timers import RepeatingTimer

log = logging.getLogger(__name__)

CONE_LIFETIME = timedelta(hours=1)
CONE_CHECK_MS = 60_000
MIN_FIX_DISTANCE_NM = 0.05
_SAME_POINT_TOL = 1e-4        # degrees, about 10 m


def _close(a, b) -> bool:
    return abs(a[0] - b[0]) < _SAME_POINT_TOL and abs(a[1] - b[1]) < _SAME_POINT_TOL


class Fix(NamedTuple):
    """What a click in storm-motion mode led to. ``kind`` is one of:
    no_scan (no radar frame is showing), first (first fix kept), site_changed
    (the radar site differs; the first fix was dropped), not_later, too_close,
    confirm (``motion`` holds heading, speed and distance; the caller asks the
    user, then calls make_cone_from_fix)."""
    kind: str
    time_label: str = ""
    first_label: str = ""
    motion: dict | None = None
    scan_time: datetime | None = None


class SharedItemSession:
    """
    Takes the syncs that publish and receive each kind of item (None for ARCHIVE,
    which is fed through the receive_* commands instead).

    Events:
      annotation_set(annotation, redraw), drawing_set(drawing, redraw),
          cone_set(cone, redraw): show or replace an item on the map. ``redraw``
          is true when an edit replaces one already shown.
      annotation_removed(id), drawing_removed(id), cone_removed(id)
      layer(key, active): "annotations" or "storm_cones" gained its first item
          or lost its last
      draggable(kind, id, on): let an item be dragged ("annotation", "drawing"
          or "cone"), or stop
      prompt(text, needs_click): what the next click or drag does; "" clears it
      annotation_reverted(id, lat, lon): a move was refused; put the marker back
    """

    EVENTS = ("annotation_set", "annotation_removed", "drawing_set", "drawing_removed",
              "cone_set", "cone_removed", "layer", "draggable", "prompt",
              "annotation_reverted")

    def __init__(self, creator: str, annotation_sync=None, drawing_sync=None, cone_sync=None,
                 now=lambda: datetime.now(timezone.utc)):
        for name in self.EVENTS:
            setattr(self, name, Event())
        self.creator = creator
        self.annotations: dict[str, Annotation] = {}
        self.drawings: dict[str, DrawingAnnotation] = {}
        self.cones: dict[str, StormCone] = {}
        self._annotation_sync = annotation_sync
        self._drawing_sync = drawing_sync
        self._cone_sync = cone_sync
        self._now = now
        self._lock = threading.RLock()
        self._expiry = RepeatingTimer(self.expire_cones, CONE_CHECK_MS)

        # the annotation type a map click places ("" for none)
        self.annotation_type = ""
        # an item being dragged to a new place: (kind, id) -> where it was
        self._moving: dict[tuple[str, str], object] = {}
        # a drawing in progress
        self.drawing_type = ""
        self.drawing_points: list[list[float]] = []
        # a storm-motion fix in progress, and a cone waiting to be dragged into place
        self.motion_fix: dict | None = None
        self.pending_cone: dict | None = None

        if annotation_sync is not None:
            annotation_sync.annotation_received.connect(self.receive_annotation)
            annotation_sync.annotation_deleted.connect(self.receive_annotation_deleted)
        if drawing_sync is not None:
            drawing_sync.drawing_received.connect(self.receive_drawing)
            drawing_sync.drawing_deleted.connect(self.receive_drawing_deleted)
        if cone_sync is not None:
            cone_sync.cone_received.connect(self.receive_cone)
            cone_sync.cone_deleted.connect(self.receive_cone_deleted)

    def start(self) -> None:
        """Begin dropping cones that are an hour old (live only)."""
        self._expiry.start()

    def stop(self) -> None:
        self._expiry.stop()

    # annotations

    def place_annotation(self, annotation: Annotation) -> None:
        with self._lock:
            self.annotations[annotation.id] = annotation
        self.annotation_set.emit(annotation, False)
        if self._annotation_sync is not None:
            self._annotation_sync.publish_create(annotation)
        self._annotation_layer()
        log.info("annotation placed: %s at (%.4f, %.4f)", annotation.type_key, annotation.lat, annotation.lon)

    def place_fork(self, lat: float, lon: float) -> None:
        """There is only one fork: any earlier one is removed first."""
        with self._lock:
            old = [aid for aid, a in self.annotations.items() if a.type_key == "fork"]
        for annotation_id in old:
            self.delete_annotation(annotation_id)
        self.place_annotation(Annotation.new(type_key="fork", lat=lat, lon=lon, creator=self.creator))

    def update_annotation(self, annotation: Annotation) -> None:
        with self._lock:
            self.annotations[annotation.id] = annotation
        self.annotation_set.emit(annotation, True)
        if self._annotation_sync is not None:
            self._annotation_sync.publish_update(annotation)
        log.info("annotation updated: %s label=%s", annotation.id, annotation.label)

    def delete_annotation(self, annotation_id: str) -> None:
        with self._lock:
            self.annotations.pop(annotation_id, None)
        self.annotation_removed.emit(annotation_id)
        if self._annotation_sync is not None:
            self._annotation_sync.publish_delete(annotation_id)
        self._annotation_layer()
        log.info("annotation deleted: %s", annotation_id)

    def receive_annotation(self, annotation: Annotation) -> None:
        """Another client's (or ARCHIVE's): shown, not published back."""
        with self._lock:
            self.annotations[annotation.id] = annotation
        self.annotation_set.emit(annotation, False)
        self._annotation_layer()
        log.info("remote annotation received: %s (%s)", annotation.id, annotation.type_key)

    def receive_annotation_deleted(self, annotation_id: str, deleted_at: str = "") -> None:
        with self._lock:
            self.annotations.pop(annotation_id, None)
        self.annotation_removed.emit(annotation_id)
        self._annotation_layer()
        log.info("remote annotation deleted: %s at %s", annotation_id, deleted_at or "unknown")

    # drawings

    def begin_drawing(self, drawing_type: str) -> None:
        self.drawing_type = drawing_type
        self.drawing_points = []

    def cancel_drawing(self) -> None:
        self.drawing_points = []
        self.drawing_type = ""

    def add_drawing_point(self, lat: float, lon: float) -> list[list[float]]:
        self.drawing_points.append([lat, lon])
        return self.drawing_points

    def finish_drawing(self, lat: float, lon: float) -> str:
        """A double-click ends the drawing at (lat, lon). Returns "ok" (the
        points are in ``drawing_points``, a caller asks for details and calls
        place_drawing), "short" (fewer than the type needs; keep drawing) or
        "polygon_short" (a polygon needs three)."""
        pts = self.drawing_points[:]
        while pts and _close(pts[-1], (lat, lon)):      # the double-click's own first click
            pts.pop()
        pts.append([lat, lon])
        self.drawing_points = pts
        if len(pts) < 2:
            return "short"
        if self.drawing_type == "polygon" and len(pts) < 3:
            return "polygon_short"
        return "ok"

    def place_drawing(self, drawing: DrawingAnnotation) -> None:
        with self._lock:
            self.drawings[drawing.id] = drawing
        self.drawing_set.emit(drawing, False)
        if self._drawing_sync is not None:
            self._drawing_sync.publish_create(drawing)
        self._annotation_layer()
        log.info("drawing placed: %s at %d points", drawing.drawing_type, len(drawing.coordinates))

    def update_drawing(self, drawing: DrawingAnnotation) -> None:
        with self._lock:
            self.drawings[drawing.id] = drawing
        self.drawing_set.emit(drawing, True)
        if self._drawing_sync is not None:
            self._drawing_sync.publish_update(drawing)
        log.info("drawing updated: %s", drawing.id)

    def delete_drawing(self, drawing_id: str) -> None:
        with self._lock:
            self.drawings.pop(drawing_id, None)
        self.drawing_removed.emit(drawing_id)
        if self._drawing_sync is not None:
            self._drawing_sync.publish_delete(drawing_id)
        self._annotation_layer()
        log.info("drawing deleted: %s", drawing_id)

    def receive_drawing(self, drawing: DrawingAnnotation) -> None:
        with self._lock:
            self.drawings[drawing.id] = drawing
        self.drawing_set.emit(drawing, False)
        self._annotation_layer()
        log.info("remote drawing received: %s (%s)", drawing.id, drawing.drawing_type)

    def receive_drawing_deleted(self, drawing_id: str) -> None:
        with self._lock:
            self.drawings.pop(drawing_id, None)
        self.drawing_removed.emit(drawing_id)
        self._annotation_layer()
        log.info("remote drawing deleted: %s", drawing_id)

    # storm cones

    def storm_motion_click(self, lat: float, lon: float, scan) -> Fix:
        """A click in storm-motion mode on the radar frame ``scan`` (the one
        showing, or None). The first click keeps a fix; the second, on a later
        frame of the same site, gives the motion between them."""
        if scan is None:
            return Fix("no_scan")
        scan_time = scan.scan_time
        if scan_time.tzinfo is None:
            scan_time = scan_time.replace(tzinfo=timezone.utc)
        label = scan_time.strftime("%H:%MZ")
        site = getattr(scan, "site", "")

        first = self.motion_fix
        if first is None:
            self.motion_fix = {"lat": lat, "lon": lon, "scan_time": scan_time, "site": site,
                               "product": getattr(scan, "product", ""), "time_label": label}
            return Fix("first", label)
        if site != first.get("site", ""):
            self.motion_fix = None
            return Fix("site_changed", label, first["time_label"])
        try:
            motion = motion_from_fixes(first["lat"], first["lon"], first["scan_time"],
                                       lat, lon, scan_time)
        except ValueError:
            return Fix("not_later", label, first["time_label"])
        if motion["distance_nm"] < MIN_FIX_DISTANCE_NM:
            return Fix("too_close", label, first["time_label"])
        motion = {**motion, "heading": int(round(motion["heading"])) % 360}
        return Fix("confirm", label, first["time_label"], motion, scan_time)

    def make_cone_from_fix(self, lat: float, lon: float, fix: Fix) -> None:
        """The user accepted the motion in ``fix``: place the cone at (lat, lon)."""
        self.motion_fix = None
        self.place_cone(StormCone.new(
            lat, lon, heading=fix.motion["heading"], speed_kts=fix.motion["speed_kts"],
            valid_at=fix.scan_time, creator=self.creator))

    def make_cone_from_params(self, lat: float, lon: float) -> None:
        """A cone dragged into place with the speed and heading in ``pending_cone``."""
        params, self.pending_cone = self.pending_cone, None
        self.place_cone(StormCone.new(lat, lon, creator=self.creator, **params))

    def reset_cone_gestures(self) -> None:
        self.motion_fix = None
        self.pending_cone = None

    def leave_annotation_mode(self) -> None:
        """The annotation click mode ended: forget its type and any cone gesture."""
        self.annotation_type = ""
        self.reset_cone_gestures()

    # moving an item: begin_*_move lets it be dragged; *_dropped is the drag's end
    # (the caller then asks the user); *_move_resolved applies or undoes it

    def begin_annotation_move(self, annotation_id: str) -> None:
        self._moving[("annotation", annotation_id)] = True
        self.draggable.emit("annotation", annotation_id, True)
        self.prompt.emit("drag the annotation to its new location", False)

    def annotation_dropped(self, annotation_id: str) -> Annotation | None:
        annotation = self.annotations.get(annotation_id)
        if annotation is None:
            return None
        self.draggable.emit("annotation", annotation_id, False)
        self._moving.pop(("annotation", annotation_id), None)
        self.prompt.emit("", False)
        return annotation

    def annotation_move_resolved(self, annotation: Annotation, lat: float, lon: float,
                                 accepted: bool) -> None:
        if accepted:
            annotation.lat = lat
            annotation.lon = lon
            self.update_annotation(annotation)
        else:
            self.annotation_reverted.emit(annotation.id, annotation.lat, annotation.lon)

    def begin_drawing_move(self, drawing_id: str) -> bool:
        drawing = self.drawings.get(drawing_id)
        if drawing is None:
            return False
        self._moving[("drawing", drawing_id)] = [pt[:] for pt in drawing.coordinates]
        self.draggable.emit("drawing", drawing_id, True)
        self.prompt.emit("drag the drawing to its new location", False)
        return True

    def drawing_dropped(self, drawing_id: str, coordinates_json: str):
        """The drag ended with these coordinates (JSON). Returns (drawing,
        coordinates) to confirm, or None when the drawing is gone or the
        coordinates were unreadable (the drawing is then redrawn as it was)."""
        drawing = self.drawings.get(drawing_id)
        if drawing is None:
            return None
        self.draggable.emit("drawing", drawing_id, False)
        try:
            coordinates = json.loads(coordinates_json)
        except json.JSONDecodeError:
            log.warning("drawing drag end parse failed for %s", drawing_id)
            self._moving.pop(("drawing", drawing_id), None)
            self.prompt.emit("", False)
            self.update_drawing(drawing)
            return None
        return drawing, coordinates

    def drawing_move_resolved(self, drawing: DrawingAnnotation, coordinates: list,
                              accepted: bool) -> None:
        original = self._moving.pop(("drawing", drawing.id), None)
        if accepted:
            drawing.coordinates = coordinates
        elif original is not None:
            drawing.coordinates = original
        self.prompt.emit("", False)
        self.update_drawing(drawing)

    def begin_cone_move(self, cone_id: str) -> None:
        cone = self.cones.get(cone_id)
        if cone is None:
            return
        self._moving[("cone", cone_id)] = (cone.lat, cone.lon)
        self.draggable.emit("cone", cone_id, True)
        self.prompt.emit("drag the storm cone to its new location", False)

    def cone_dropped(self, cone_id: str):
        """Returns (cone, its place before the drag) to confirm, or None."""
        cone = self.cones.get(cone_id)
        if cone is None:
            return None
        self.draggable.emit("cone", cone_id, False)
        original = self._moving.get(("cone", cone_id)) or (cone.lat, cone.lon)
        return cone, original

    def cone_move_resolved(self, cone: StormCone, lat: float, lon: float,
                           accepted: bool) -> None:
        original = self._moving.pop(("cone", cone.id), None)
        if accepted:
            cone.lat = lat
            cone.lon = lon
            cone.created_at = self._now()
        elif original is not None:
            cone.lat, cone.lon = original
        self.prompt.emit("", False)
        self.update_cone(cone)

    def edit_cone(self, cone: StormCone, speed_kts: float, heading: float) -> None:
        cone.speed_kts = speed_kts
        cone.heading = heading
        cone.created_at = self._now()
        self.update_cone(cone)

    def place_cone(self, cone: StormCone) -> None:
        with self._lock:
            self.cones[cone.id] = cone
        self.cone_set.emit(cone, False)
        if self._cone_sync is not None:
            self._cone_sync.publish_create(cone)
        self._cone_layer()
        log.info("storm cone placed: id=%s lat=%.4f lon=%.4f hdg=%.0f spd=%.0f",
                 cone.id, cone.lat, cone.lon, cone.heading, cone.speed_kts)

    def update_cone(self, cone: StormCone) -> None:
        with self._lock:
            self.cones[cone.id] = cone
        self.cone_set.emit(cone, True)
        if self._cone_sync is not None:
            self._cone_sync.publish_update(cone)
        log.info("storm cone updated: id=%s hdg=%.0f spd=%.0f", cone.id, cone.heading, cone.speed_kts)

    def delete_cone(self, cone_id: str) -> None:
        with self._lock:
            self.cones.pop(cone_id, None)
        self.cone_removed.emit(cone_id)
        if self._cone_sync is not None:
            self._cone_sync.publish_delete(cone_id)
        self._cone_layer()
        log.info("storm cone deleted: %s", cone_id)

    def receive_cone(self, cone: StormCone) -> None:
        with self._lock:
            self.cones[cone.id] = cone
        self.cone_set.emit(cone, False)
        self._cone_layer()
        log.info("remote storm cone received: %s", cone.id)

    def receive_cone_deleted(self, cone_id: str) -> None:
        with self._lock:
            self.cones.pop(cone_id, None)
        self.cone_removed.emit(cone_id)
        self._cone_layer()
        log.info("remote storm cone deleted: %s", cone_id)

    def expire_cones(self) -> None:
        """Drop cones older than an hour. Nothing is published: the broker's own
        one-hour expiry has already cleared the retained message."""
        cutoff = self._now() - CONE_LIFETIME
        with self._lock:
            expired = [cid for cid, cone in self.cones.items() if cone.created_at < cutoff]
            for cone_id in expired:
                del self.cones[cone_id]
        for cone_id in expired:
            self.cone_removed.emit(cone_id)
            log.info("storm cone auto-expired (>1 h): %s", cone_id)
        if expired:
            self._cone_layer()

    # layers

    def _annotation_layer(self) -> None:
        self.layer.emit("annotations", bool(self.annotations or self.drawings))

    def _cone_layer(self) -> None:
        self.layer.emit("storm_cones", bool(self.cones))
