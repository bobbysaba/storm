"""The storm track (archive TRACK): hand-placed storm centers, one per radar
frame, saved to the case date's CSV after every edit, plus the reference marker."""
import logging
from pathlib import Path

from core.events import Event
from core.storm_motion import mean_motion, motion_at
from core.storm_track import StormTrack, read_track_csv, write_track_csv
from core.workspace import track_path, unused_path

log = logging.getLogger(__name__)


class TrackSession:
    """
    ``now`` is the archive clock's time, ``radar_context`` the radar fields a new
    point takes from what is on screen, ``day`` the case date.

    Events:
      changed(): the points changed (and were saved): redraw, refresh the drawer
          and the table
      selection(point_id): the selected point changed (None for none)
      marker(marker): the reference marker was placed, renamed or removed;
          ``marker`` is {lat, lon, label} or None
      notice(text): something to say in the status line
    """

    EVENTS = ("changed", "selection", "marker", "notice")

    def __init__(self, day, now, radar_context=lambda: {}):
        for name in self.EVENTS:
            setattr(self, name, Event())
        self.track = StormTrack()
        self.marker_pos: dict | None = None   # one per session, never saved
        self.editing = False
        self.saved = False                    # the date's file has been written or read
        self._day = day
        self._now = now
        self._radar_context = radar_context
        self._save_path: Path | None = None   # set when the date's file couldn't be read

    # state

    @property
    def points(self) -> list:
        return self.track.points

    @property
    def selected_id(self):
        return self.track.selected_id

    def __len__(self) -> int:
        return len(self.track)

    def file(self) -> Path:
        return self._save_path or track_path(self._day())

    def mean_motion(self):
        """The track's mean storm motion (core.storm_motion.StormMotion), or None."""
        return mean_motion(self.track.points)

    def motion_now(self):
        return motion_at(self.track.points, self._now()) if len(self.track) else None

    def geojson(self) -> dict:
        return self.track.geojson(self._now())

    # edits (each one a no-op unless TRACK is open)

    def add_point(self, lat: float, lon: float) -> None:
        if not self.editing:
            return
        point, moved = self.track.place(self._now(), lat, lon, **self._radar_context())
        if moved:
            self.notice.emit(f"Track: moved point {point.point_id} at {point.time:%H:%M:%S} UTC")
        self.commit()

    def move_point(self, point_id: int, lat: float, lon: float, keep_time: bool) -> None:
        """A drag: here, now (MESO-VIEW's retime), or here at its own time with Alt."""
        if not self.editing:
            return
        self.track.move(point_id, lat, lon, None if keep_time else self._now())
        self.commit()

    def select(self, point_id) -> None:
        self.track.selected_id = point_id if self.track.point(point_id) else None
        self.selection.emit(self.track.selected_id)

    def delete_selected(self) -> None:
        if self.editing and self.track.selected_id is not None:
            self.delete_point(self.track.selected_id)

    def delete_point(self, point_id: int) -> None:
        if self.editing and self.track.delete(point_id):
            self.commit()

    def clear(self) -> None:
        if len(self.track):     # undoable, so no confirmation
            self.track.clear()
            self.notice.emit("Track cleared (Ctrl+Z brings it back)")
            self.commit()

    def undo(self) -> None:
        if self.editing and self.track.undo():
            self.commit()

    def redo(self) -> None:
        if self.editing and self.track.redo():
            self.commit()

    def add_point_at_marker(self) -> None:
        if not self.editing:
            return
        if not self.marker_pos:
            self.notice.emit("Track: no marker — right-click the map to add one")
            return
        self.add_point(self.marker_pos["lat"], self.marker_pos["lon"])

    def apply_points(self, points: list) -> None:
        """The table's edits."""
        if points == self.track.points:
            return
        self.track.set_points(points)
        self.notice.emit(f"Track: table edits applied ({len(points)} points)")
        self.commit()

    # reference marker

    def add_marker(self, lat: float, lon: float) -> None:
        """Replaces the old one: there is only ever one."""
        label = self.marker_pos["label"] if self.marker_pos else "M1"
        self.marker_pos = {"lat": lat, "lon": lon, "label": label}
        self.marker.emit(self.marker_pos)

    def rename_marker(self, label: str) -> None:
        if self.marker_pos:
            self.marker_pos["label"] = label.strip() or "M1"
            self.marker.emit(self.marker_pos)

    def remove_marker(self) -> None:
        self.marker_pos = None
        self.marker.emit(None)

    # files

    def open_session_track(self) -> None:
        """Open the case date's saved track (once the archive clock exists)."""
        path = self.file()
        if path.exists():
            try:
                self.track.load(read_track_csv(path))
                self.saved = True
            except (OSError, ValueError) as exc:
                # keep the file as it is: edits save beside it (name_2.csv)
                self._save_path = unused_path(path)
                log.error("Track %s could not be read: %s", path, exc)
                self.notice.emit(
                    f"Track file could not be read ({exc}); edits save to {self._save_path.name}")
        if len(self.track):
            mean = self.mean_motion()
            self.notice.emit(
                f"Storm track loaded ({len(self.track)} points"
                + (f", motion {mean.short()}" if mean else "") + ") — open TRACK to see it")
        self.changed.emit()

    def import_path(self, path: Path) -> None:
        """Replace the track with a CSV (STORM's, MESO-VIEW's, any time / lat / lon table)."""
        try:
            points = read_track_csv(path)
        except (OSError, ValueError) as exc:
            self.notice.emit(f"Track import failed: {exc}")
            return
        if not points:
            self.notice.emit(f"Track import: {path.name} has no usable points")
            return
        self.track.set_points(points)
        self.notice.emit(f"Track: imported {len(points)} points from {path.name} (Ctrl+Z undoes it)")
        self.commit()

    def export(self, path: Path) -> None:
        try:
            write_track_csv(self.track.points, path)
        except OSError as exc:
            self.notice.emit(f"Track export failed: {exc}")
            return
        self.notice.emit(f"Track exported to {path}")

    def commit(self) -> None:
        """Save, then announce a change. Also for points replaced from outside (a case file)."""
        self._autosave()
        self.changed.emit()

    def _autosave(self) -> None:
        path = self.file()
        try:
            write_track_csv(self.track.points, path)
        except OSError as exc:
            log.error("Track autosave to %s failed: %s", path, exc)
            self.notice.emit(f"Track autosave failed: {exc}")
            return
        if not self.saved:
            self.notice.emit(f"Track saved to {path}")
        self.saved = True
