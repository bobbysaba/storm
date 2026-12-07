"""The storm-track commands LIVE and ARCHIVE share. The runtime brings
``track`` (a TrackSession), ``hub``, ``_track_line``/``_track_points``/
``_track_keep``, ``_click_mode``, ``_enter_click_mode``, ``_notice``,
``_on_track_changed`` and ``_track_state_payload``."""
from core.storm_track import parse_track_csv, rows_to_points, track_csv_text


class TrackCommands:
    def _apply_track_visibility(self) -> None:
        shown = self._track_keep or self.track.editing
        line = shown and self._track_line
        pts = shown and (self._track_points or self.track.editing)   # you can't edit points you can't see
        self.hub.publish("stormSetTrackLayersVisible", [bool(line), bool(pts)], key="track:vis")

    def cmd_track(self, action: str, **kw):
        if action == "state":
            return self._track_state_payload()
        if action == "editing":
            on = bool(kw.get("value"))
            if on:
                self._enter_click_mode("track")
                self.track.editing = True
                self.hub.publish("stormSetTrackEditMode", [True])
                self._notice(
                    "storm track — click: point at this frame · drag: move (Alt keeps time) · "
                    "right-click: marker · P: point at marker · Delete: remove selected"
                )
            else:
                self.track.editing = False
                if self._click_mode == "track":
                    self._click_mode = ""
                self.hub.publish("stormSetTrackEditMode", [False])
                self._notice("")
            self._on_track_changed()
            return True
        if action == "layers":
            if "line" in kw:
                self._track_line = bool(kw["line"])
            if "points" in kw:
                self._track_points = bool(kw["points"])
            if "keep" in kw:
                self._track_keep = bool(kw["keep"])
            self._apply_track_visibility()
            self._push_track_state()
            return True
        if action == "undo":
            self.track.undo()
            return True
        if action == "redo":
            self.track.redo()
            return True
        if action == "clear":
            self.track.clear()
            return True
        if action == "select":
            self.track.select(kw.get("point_id"))
            return True
        if action == "delete":
            if kw.get("point_id") is not None:
                self.track.delete_point(int(kw["point_id"]))
            else:
                self.track.delete_selected()
            return True
        if action == "add_at_marker":
            self.track.add_point_at_marker()
            return True
        if action == "marker_add":
            self.track.add_marker(float(kw["lat"]), float(kw["lon"]))
            self._push_track_state()
            return True
        if action == "marker_rename":
            self.track.rename_marker(str(kw.get("label") or ""))
            self._push_track_state()
            return True
        if action == "marker_remove":
            self.track.remove_marker()
            self._push_track_state()
            return True
        if action == "apply_rows":
            rows = [(r.get("point_id"), str(r.get("time") or ""), str(r.get("lat") or ""), str(r.get("lon") or ""))
                    for r in (kw.get("rows") or [])]
            originals = {p.point_id: p for p in self.track.points}
            pts, errors = rows_to_points(rows, originals, self.track._day())
            if errors:
                return {"ok": False, "errors": [[r, c, msg] for (r, c), msg in errors.items()]}
            self.track.apply_points(pts)
            return {"ok": True}
        if action == "import_csv":
            csv_text = str(kw.get("csv_text") or "")
            name = str(kw.get("name") or "track.csv")
            try:
                pts = parse_track_csv(csv_text.encode("utf-8"), name)
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}
            if not pts:
                return {"ok": False, "error": f"{name} has no usable points"}
            self.track.apply_points(pts)
            return {"ok": True, "count": len(pts)}
        if action == "export_csv":
            return {"csv": track_csv_text(self.track.points), "filename": self.track.file().name}
        return False
