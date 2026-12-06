"""Server-side Video Studio controller and pure-Python Pillow export writer (step 9).

Owns the active ``core.studio.Project``, undo/redo stacks, keyframe thumbnails,
project JSON open/save under ``data/studio/``, export planning, capture readiness
checks, and server-side GIF/PNG rendering + browser MP4/PNG upload saving.
"""
from __future__ import annotations

import base64
import io
import json
import logging
import tempfile
import threading
import uuid
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode

from PIL import Image

from core import perf_log
from core.level2_radar_scan import L2_PRODUCTS
from core.studio import (
    EASINGS,
    GIF_MAX_WIDTH,
    RESOLUTIONS,
    TIME_STEPS,
    Keyframe,
    Overlays,
    Project,
    View,
)
from session import case as case_session
from webapp import files as file_browser

log = logging.getLogger(__name__)

UNDO_LIMIT = 50


def _same_view(a: View, b: View) -> bool:
    return all(abs(x - y) < 1e-6 for x, y in zip(vars(a).values(), vars(b).values()))


def _parse_view(raw) -> View:
    if not isinstance(raw, dict):
        raise ValueError("a camera view is required")
    return View(
        lon=float(raw["lon"]),
        lat=float(raw["lat"]),
        zoom=float(raw["zoom"]),
        bearing=float(raw.get("bearing", 0.0)),
        pitch=float(raw.get("pitch", 0.0)),
    )


def _parse_iso(val: str) -> datetime:
    dt = case_session.parse_iso(str(val))
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _thumb_key(kf: Keyframe) -> str:
    v = kf.view
    return f"{kf.time.isoformat()}|{v.lon:.5f}|{v.lat:.5f}|{v.zoom:.3f}|{v.bearing:.1f}|{v.pitch:.1f}"


class WebFrameWriter:
    """Pure-Python Pillow writer for Video Studio GIF animations and PNG frame folders."""

    def __init__(self, path: Path, fmt: str, size: tuple[int, int], fps: int):
        self.path = Path(path)
        self.fmt = fmt
        self.size = size
        self.fps = max(1, int(fps))
        self.count = 0
        self.canceled = False
        self._gif_frames: list[Image.Image] = []
        if self.fmt == "png":
            self.path.mkdir(parents=True, exist_ok=True)
        elif self.fmt == "gif":
            self.path.parent.mkdir(parents=True, exist_ok=True)

    def write_png_bytes(self, png_bytes: bytes, repeat: int = 1) -> None:
        if self.canceled:
            return
        rep = max(1, int(repeat))
        if self.fmt == "png":
            for _ in range(rep):
                dest = self.path / f"{self.path.name}_{self.count:05d}.png"
                dest.write_bytes(png_bytes)
                self.count += 1
            return
        if self.fmt == "gif":
            with Image.open(io.BytesIO(png_bytes)) as img:
                rgb = img.convert("RGB")
            if rgb.width > GIF_MAX_WIDTH:
                rgb = rgb.resize(
                    (GIF_MAX_WIDTH, max(2, round(rgb.height * GIF_MAX_WIDTH / rgb.width))),
                    Image.LANCZOS,
                )
            q = rgb.quantize(colors=255, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
            for _ in range(rep):
                self._gif_frames.append(q)
                self.count += 1
            return
        raise ValueError(f"WebFrameWriter cannot write format {self.fmt!r}")

    def finish(self) -> str:
        if self.canceled:
            return "Export canceled"
        if self.fmt == "gif":
            if not self._gif_frames:
                raise ValueError("no frames to write")
            first, rest = self._gif_frames[0], self._gif_frames[1:]
            first.save(
                self.path,
                save_all=True,
                append_images=rest,
                loop=0,
                duration=max(10, round(1000 / self.fps)),
                optimize=False,
                disposal=1,
            )
            self._gif_frames = []
            return f"{self.count} frames → {self.path.name}"
        if self.fmt == "png":
            return f"{self.count} PNG frames in {self.path.name}/"
        return f"{self.count} frames → {self.path.name}"

    def cancel(self) -> None:
        self.canceled = True
        self._gif_frames = []
        if self.fmt == "gif":
            try:
                self.path.unlink(missing_ok=True)
            except OSError:
                pass


class StudioController:
    """Server-side Video Studio state owned by ``ArchiveRuntime``."""

    def __init__(self, runtime):
        self._rt = runtime
        self._lock = threading.RLock()
        self.open = False
        self.project = Project()
        self.selected_idx = -1
        self.playhead = 0.0
        self.path: Path | None = None
        self.dirty = False
        self._undo: list[tuple[dict, int]] = []
        self._redo: list[tuple[dict, int]] = []
        self._coalesce = None
        self._thumbs: dict[str, bytes] = {}
        self._exports: dict[str, dict] = {}
        self._last_export_bytes: bytes | None = None

    def folder(self) -> Path:
        day = self._rt._session_day()
        return file_browser.STUDIO_ROOT / f"{day:%Y%m%d}"

    def _allowed_roots(self) -> list[tuple[str, Path]]:
        roots = file_browser.allowed_roots(self._rt.settings)
        studio_root = file_browser.STUDIO_ROOT.resolve()
        if all(r.resolve() != studio_root for _, r in roots):
            roots.append(("Studio Projects", file_browser.STUDIO_ROOT))
        return roots

    def _snapshot(self, coalesce=None) -> None:
        if coalesce is not None and coalesce == self._coalesce:
            return
        self._coalesce = coalesce
        self._undo.append((self.project.to_json(), self.selected_idx))
        del self._undo[:-UNDO_LIMIT]
        self._redo.clear()
        self.dirty = True

    def _selected_kf(self) -> Keyframe | None:
        ks = self.project.sorted()
        return ks[self.selected_idx] if 0 <= self.selected_idx < len(ks) else None

    def _set_selected_kf(self, kf: Keyframe | None) -> None:
        if kf is None:
            self.selected_idx = -1
            return
        ks = self.project.sorted()
        self.selected_idx = ks.index(kf) if kf in ks else -1

    def _restore(self, state: tuple[dict, int]) -> None:
        data, idx = state
        self.project = Project.from_json(data)
        ks = self.project.sorted()
        self.selected_idx = idx if 0 <= idx < len(ks) else -1
        self.playhead = min(self.playhead, self.project.duration())
        self._coalesce = None
        self.dirty = True

    def push_state(self) -> None:
        self._rt.hub.status("studio_state", self.state_payload())

    def state_payload(self) -> dict:
        with self._lock:
            p = self.project
            ks = p.sorted()
            if not (0 <= self.selected_idx < len(ks)):
                self.selected_idx = -1
            scans = self._rt.studio_scan_times()
            win0, win1 = self._rt.clock.window
            total_frames = p.frame_count()
            distinct = p.distinct_frames(scans) if len(ks) >= 2 else 0
            gap = self._scan_interval(scans)
            cur_radar = self._rt.studio_radar_state()
            kfs_out = []
            for i, kf in enumerate(ks):
                seg_case_s = (ks[i + 1].time - kf.time).total_seconds() if i + 1 < len(ks) else 0.0
                seg_len = p.segment_length(i) if i + 1 < len(ks) else 0.0
                seg_spd = p.segment_speed(i) if i + 1 < len(ks) else 0.0
                tkey = _thumb_key(kf)
                kfs_out.append({
                    "index": i,
                    "at": round(kf.at, 4),
                    "leaves": round(kf.leaves, 4),
                    "hold": round(kf.hold, 3),
                    "timeIso": kf.time.astimezone(timezone.utc).isoformat(),
                    "timeEpoch": kf.time.timestamp(),
                    "view": asdict(kf.view),
                    "viewDesc": kf.view.describe(),
                    "easing": kf.easing,
                    "radar": kf.radar,
                    "radarText": self._radar_text(kf.radar),
                    "thumbUrl": "/studio/thumb?" + urlencode({"k": tkey}) if tkey in self._thumbs else "",
                    "hasMove": i + 1 < len(ks),
                    "segCaseSeconds": seg_case_s,
                    "segLength": round(seg_len, 3),
                    "segSpeed": round(seg_spd, 3),
                    "pace": self._scan_pace(gap, abs(seg_spd)) if seg_case_s != 0 else "",
                })
            return {
                "open": self.open,
                "name": p.name,
                "path": str(self.path) if self.path else "",
                "dirty": self.dirty,
                "folder": str(self.folder()),
                "duration": round(p.duration(), 4),
                "playhead": round(self.playhead, 4),
                "selectedIndex": self.selected_idx,
                "canUndo": bool(self._undo),
                "canRedo": bool(self._redo),
                "fps": p.fps,
                "resolution": p.resolution,
                "resolutions": [{"key": k, "label": k.split(" (")[0], "size": list(v) if v else None}
                                for k, v in RESOLUTIONS.items()],
                "format": p.format,
                "timeStep": p.time_step,
                "timeSteps": list(TIME_STEPS.keys()),
                "easings": list(EASINGS),
                "overlays": asdict(p.overlays),
                "fileStem": p.file_stem(),
                "totalFrames": total_frames,
                "distinctFrames": distinct,
                "currentRadar": cur_radar,
                "currentRadarText": self._radar_text(cur_radar),
                "sessionSpan": [win0.timestamp(), win1.timestamp()],
                "clockEpoch": self._rt.clock.current_time.timestamp(),
                "scanEpochs": [s.timestamp() for s in scans],
                "keyframes": kfs_out,
            }

    @staticmethod
    def _scan_interval(scans: list[datetime]) -> float | None:
        if len(scans) < 3:
            return None
        gaps = sorted((b - a).total_seconds() for a, b in zip(scans, scans[1:]))
        return gaps[len(gaps) // 2]

    @staticmethod
    def _scan_pace(gap: float | None, speed: float) -> str:
        if not gap or speed <= 0:
            return ""
        each = gap / speed
        return f"a radar scan every {each:.1f} s" if each < 10 else f"a radar scan every {each:.0f} s"

    @staticmethod
    def _radar_text(radar: dict | None) -> str:
        if not radar:
            return ""
        product = str(radar.get("product") or "")
        label = L2_PRODUCTS.get(product, {}).get("label", product)
        short = label[label.find("(") + 1:label.rfind(")")] if "(" in label else label
        tilt = radar.get("tilt")
        return f"{radar.get('station', '?')} {short}" + (f" · tilt {tilt + 1}" if tilt else "")

    def _store_thumb_b64(self, kf: Keyframe, b64: str | None) -> None:
        if not b64 or not isinstance(b64, str):
            return
        raw = b64.split(",", 1)[1] if b64.startswith("data:") and "," in b64 else b64
        try:
            self._thumbs[_thumb_key(kf)] = base64.b64decode(raw)
        except Exception:
            pass

    def get_thumb(self, key: str) -> bytes | None:
        with self._lock:
            return self._thumbs.get(key)

    def handle_command(self, action: str, **kw):
        with self._lock:
            if action == "open":
                self.open = True
                self.push_state()
                return self.state_payload()
            if action == "close":
                self.open = False
                self.push_state()
                return {"open": False}
            if action == "state":
                return self.state_payload()
            if action == "folder":
                f = self.folder()
                f.mkdir(parents=True, exist_ok=True)
                return {"folder": str(f)}
            if action == "add_keyframe":
                return self._cmd_add_keyframe(kw)
            if action == "retake_keyframe":
                return self._cmd_retake_keyframe(kw)
            if action == "use_radar":
                return self._cmd_use_radar(kw)
            if action == "select":
                idx = int(kw.get("index", -1))
                ks = self.project.sorted()
                self.selected_idx = idx if 0 <= idx < len(ks) else -1
                self._coalesce = None
                if kw.get("seek") and 0 <= self.selected_idx < len(ks):
                    self.playhead = ks[self.selected_idx].at
                self.push_state()
                return self.state_payload()
            if action == "delete":
                return self._cmd_delete(kw)
            if action == "duplicate":
                return self._cmd_duplicate(kw)
            if action == "move":
                return self._cmd_move(kw)
            if action == "edit_keyframe":
                return self._cmd_edit_keyframe(kw)
            if action == "retime":
                return self._cmd_retime(kw)
            if action == "seek":
                return self._cmd_seek(kw)
            if action == "settings":
                return self._cmd_settings(kw)
            if action == "undo":
                if self._undo:
                    self._redo.append((self.project.to_json(), self.selected_idx))
                    self._restore(self._undo.pop())
                self.push_state()
                return self.state_payload()
            if action == "redo":
                if self._redo:
                    self._undo.append((self.project.to_json(), self.selected_idx))
                    self._restore(self._redo.pop())
                self.push_state()
                return self.state_payload()
            if action == "new":
                self.project = Project()
                self.selected_idx = -1
                self.playhead = 0.0
                self.path = None
                self.dirty = False
                self._undo.clear()
                self._redo.clear()
                self._coalesce = None
                self.push_state()
                return self.state_payload()
            if action == "save":
                return self._cmd_save(kw)
            if action == "load":
                return self._cmd_load(kw)
            if action == "plan":
                return self._cmd_plan()
            if action == "prepare_frame":
                return self._cmd_prepare_frame(kw)
            if action == "frame_status":
                return self._frame_status()
            if action == "export_begin":
                return self._cmd_export_begin(kw)
            if action == "export_finish":
                return self._cmd_export_finish(kw)
            if action == "export_cancel":
                return self._cmd_export_cancel(kw)
        raise ValueError(f"unknown studio action {action!r}")

    def _cmd_add_keyframe(self, kw: dict):
        when = self._rt.clock.current_time
        view = _parse_view(kw.get("view"))
        p = self.project
        ks = p.sorted()
        at_end = not ks or self.playhead >= p.duration() - 1e-3
        on = p.keyframe_at(self.playhead)
        last = ks[-1] if ks else None
        if at_end and last is not None and when == last.time and _same_view(view, last.view):
            return {"added": False, "flash": f"No change since keyframe {len(ks)}", "state": self.state_payload()}
        self._snapshot()
        sel = self._selected_kf()
        easing = sel.easing if sel is not None else "smooth"
        if at_end:
            kf = p.append(when, view, easing=easing)
            what = "added"
        elif on is not None:
            on.time, on.view = when, view
            kf, what = on, "updated"
        else:
            kf = p.add(Keyframe(at=self.playhead, time=when, view=view, easing=easing))
            what = "inserted"
        kf.radar = self._rt.studio_radar_state()
        self._set_selected_kf(kf)
        self.playhead = kf.at
        self._store_thumb_b64(kf, kw.get("thumb_png_b64"))
        self.push_state()
        return {"added": True, "flash": f"Keyframe {self.selected_idx + 1} {what} · {when:%H:%M:%SZ}",
                "state": self.state_payload()}

    def _cmd_retake_keyframe(self, kw: dict):
        idx = int(kw.get("index", self.selected_idx))
        ks = self.project.sorted()
        if not (0 <= idx < len(ks)):
            raise ValueError("no keyframe selected")
        view = _parse_view(kw.get("view"))
        self._snapshot()
        kf = ks[idx]
        kf.time = self._rt.clock.current_time
        kf.view = view
        kf.radar = self._rt.studio_radar_state()
        self._store_thumb_b64(kf, kw.get("thumb_png_b64"))
        self.push_state()
        return self.state_payload()

    def _cmd_use_radar(self, kw: dict):
        idx = int(kw.get("index", self.selected_idx))
        ks = self.project.sorted()
        if not (0 <= idx < len(ks)):
            raise ValueError("no keyframe selected")
        state = self._rt.studio_radar_state()
        if state is None:
            return self.state_payload()
        self._snapshot()
        ks[idx].radar = state
        self.push_state()
        return self.state_payload()

    def _cmd_delete(self, kw: dict):
        idx = int(kw.get("index", self.selected_idx))
        ks = self.project.sorted()
        if not (0 <= idx < len(ks)):
            return self.state_payload()
        self._snapshot()
        self.project.remove(ks[idx], ripple=bool(kw.get("ripple", False)))
        ks2 = self.project.sorted()
        self.selected_idx = min(idx, len(ks2) - 1) if ks2 else -1
        self.playhead = min(self.playhead, self.project.duration())
        self.push_state()
        return self.state_payload()

    def _cmd_duplicate(self, kw: dict):
        idx = int(kw.get("index", self.selected_idx))
        ks = self.project.sorted()
        if not (0 <= idx < len(ks)):
            raise ValueError("no keyframe selected")
        kf = ks[idx]
        self._snapshot()
        dup = Keyframe(
            at=kf.at, time=kf.time, view=View(**asdict(kf.view)),
            easing=kf.easing, radar=dict(kf.radar) if kf.radar else None,
        )
        self.project.add(dup)
        self._set_selected_kf(kf)
        self.push_state()
        return self.state_payload()

    def _cmd_move(self, kw: dict):
        idx = int(kw.get("index", self.selected_idx))
        ks = self.project.sorted()
        if not (0 <= idx < len(ks)):
            raise ValueError("no keyframe selected")
        kf = ks[idx]
        self._snapshot(("move", id(kf)))
        self.project.move(kf, float(kw["at"]), ripple=bool(kw.get("ripple", True)))
        self._set_selected_kf(kf)
        self.playhead = min(self.playhead, self.project.duration())
        self.push_state()
        return self.state_payload()

    def _cmd_edit_keyframe(self, kw: dict):
        idx = int(kw.get("index", self.selected_idx))
        ks = self.project.sorted()
        if not (0 <= idx < len(ks)):
            raise ValueError("no keyframe selected")
        kf = ks[idx]
        if kw.get("time_iso"):
            t = _parse_iso(kw["time_iso"])
            if t != kf.time:
                self._snapshot()
                kf.time = t
        if kw.get("easing") in EASINGS and kf.easing != kw["easing"]:
            self._snapshot(("easing", id(kf)))
            kf.easing = kw["easing"]
        if kw.get("hold") is not None:
            self._snapshot(("hold", id(kf)))
            self.project.set_hold(kf, float(kw["hold"]))
        if kw.get("length") is not None and idx + 1 < len(ks):
            self._snapshot(("length", id(kf)))
            self.project.set_segment_length(idx, float(kw["length"]))
        if kw.get("speed") is not None and idx + 1 < len(ks):
            spd = float(kw["speed"])
            if spd > 0:
                self._snapshot()
                self.project.set_segment_speed(idx, spd)
        if kw.get("speed_all") is not None and len(ks) >= 2:
            spd = float(kw["speed_all"])
            if spd > 0:
                self._snapshot()
                for i in range(len(ks) - 1):
                    self.project.set_segment_speed(i, spd)
        self._set_selected_kf(kf)
        self.playhead = min(self.playhead, self.project.duration())
        self.push_state()
        return self.state_payload()

    def _cmd_retime(self, kw: dict):
        if len(self.project.keyframes) < 2:
            return self.state_payload()
        if kw.get("duration") is not None:
            d = self.project.duration()
            target = max(0.5, float(kw["duration"]))
            if d <= 0:
                return self.state_payload()
            factor = target / d
            self._snapshot(("length", "movie"))
        else:
            factor = max(1e-3, float(kw.get("factor", 1.0)))
            self._snapshot()
        self.project.retime(factor)
        self.playhead *= factor
        self.push_state()
        return self.state_payload()

    def _cmd_seek(self, kw: dict):
        m = min(max(0.0, float(kw.get("playhead", 0.0))), self.project.duration())
        self.playhead = m
        result = {"playhead": self.playhead}
        if kw.get("apply") and self.project.keyframes:
            t, view = self.project.evaluate(m)
            stepped = self.project.stepped(t, self._rt.studio_scan_times())
            radar = self.project.radar_at(m)
            self._rt.studio_apply_radar(radar)
            self._rt.clock.pause()
            if self._rt.clock.current_time != stepped:
                self._rt.clock.set_time(stepped)
            result["timeIso"] = stepped.isoformat()
            result["view"] = asdict(view)
            result["radar"] = radar
        return result

    def _cmd_settings(self, kw: dict):
        p = self.project
        if "name" in kw:
            p.name = str(kw["name"] or "").strip() or "movie"
        if kw.get("format") in ("mp4", "gif", "png"):
            p.format = kw["format"]
        if kw.get("resolution") in RESOLUTIONS:
            p.resolution = kw["resolution"]
        if kw.get("fps") is not None:
            p.fps = max(1, min(120, int(kw["fps"])))
        if kw.get("time_step") in TIME_STEPS:
            p.time_step = kw["time_step"]
        ov = kw.get("overlays")
        if isinstance(ov, dict):
            p.overlays = Overlays(
                time_stamp=bool(ov.get("time_stamp", p.overlays.time_stamp)),
                status_line=bool(ov.get("status_line", p.overlays.status_line)),
                legend=bool(ov.get("legend", p.overlays.legend)),
            )
        self.dirty = True
        self.push_state()
        return self.state_payload()

    def _cmd_save(self, kw: dict):
        roots = self._allowed_roots()
        if kw.get("path"):
            dest = file_browser.resolve_allowed(str(kw["path"]), roots)
        elif kw.get("dir") or kw.get("filename"):
            folder = file_browser.resolve_allowed(str(kw.get("dir") or self.folder()), roots)
            name = Path(str(kw.get("filename") or f"{self.project.name}.json")).name
            if not name.lower().endswith(".json"):
                name += ".json"
            dest = file_browser.resolve_allowed(str(folder / name), roots)
        elif self.path is not None:
            dest = self.path
        else:
            folder = self.folder()
            folder.mkdir(parents=True, exist_ok=True)
            dest = file_browser.resolve_allowed(str(folder / f"{self.project.name}.json"), roots)
        self.project.save(dest)
        self.path = dest
        self.dirty = False
        self.push_state()
        return {"path": str(dest), "filename": dest.name}

    def _cmd_load(self, kw: dict):
        roots = self._allowed_roots()
        src = file_browser.resolve_allowed(str(kw.get("path") or ""), roots, must_exist=True)
        project = Project.load(src)
        self.project = project
        self.path = src
        self.dirty = False
        self._undo.clear()
        self._redo.clear()
        self._coalesce = None
        ks = project.sorted()
        self.selected_idx = 0 if ks else -1
        self.playhead = 0.0
        self.push_state()
        applied = self._cmd_seek({"playhead": 0.0, "apply": bool(ks)})
        return {"state": self.state_payload(), "applied": applied}

    def _cmd_plan(self):
        scans = self._rt.studio_scan_times()
        raw = self.project.plan(scans)
        if not raw:
            raise ValueError("add two or more keyframes first")
        frames = []
        last_key = None
        distinct = 0
        for i, (when, view) in enumerate(raw):
            radar = self.project.radar_at(i / self.project.fps)
            key = (
                when.isoformat(),
                json.dumps(radar, sort_keys=True),
                round(view.lon, 7), round(view.lat, 7),
                round(view.zoom, 5), round(view.bearing, 4), round(view.pitch, 4),
            )
            same = key == last_key
            if not same:
                distinct += 1
            last_key = key
            frames.append({
                "index": i,
                "timeIso": when.isoformat(),
                "timeLabel": f"{when.astimezone(timezone.utc):%Y-%m-%d %H:%M:%S} UTC",
                "view": asdict(view),
                "radar": radar,
                "sameAsPrev": same,
            })
        size = RESOLUTIONS.get(self.project.resolution)
        default_dir = self.folder()
        default_dir.mkdir(parents=True, exist_ok=True)
        return {
            "frames": frames,
            "total": len(frames),
            "distinctCount": distinct,
            "fps": self.project.fps,
            "format": self.project.format,
            "resolution": self.project.resolution,
            "size": list(size) if size else None,
            "overlays": asdict(self.project.overlays),
            "fileStem": self.project.file_stem(),
            "defaultDir": str(default_dir),
            "frameDefaultName": f"storm_{self._rt.clock.current_time.astimezone(timezone.utc):%Y%m%d_%H%M%S}Z.png",
        }

    def _cmd_prepare_frame(self, kw: dict):
        radar = kw.get("radar")
        if radar is not None:
            self._rt.studio_apply_radar(radar)
        if kw.get("time_iso"):
            when = _parse_iso(kw["time_iso"])
            self._rt.clock.pause()
            if self._rt.clock.current_time != when:
                self._rt.clock.set_time(when)
        return self._frame_status()

    def _frame_status(self) -> dict:
        t = self._rt.clock.current_time.astimezone(timezone.utc)
        return {
            "pending": self._rt.studio_frame_pending(),
            "dataLine": self._rt.studio_data_line(),
            "timeLabel": f"{t:%Y-%m-%d %H:%M:%S} UTC",
        }

    def _cmd_export_begin(self, kw: dict):
        fmt = str(kw.get("format") or self.project.format)
        if fmt not in ("mp4", "gif", "png"):
            raise ValueError(f"unsupported studio format {fmt!r}")
        roots = self._allowed_roots()
        folder = file_browser.resolve_allowed(str(kw.get("dir") or self.folder()), roots)
        folder.mkdir(parents=True, exist_ok=True)
        name = Path(str(kw.get("filename") or self.project.file_stem())).name
        if fmt != "png" and not name.lower().endswith(f".{fmt}"):
            name += f".{fmt}"
        elif fmt == "png" and name.lower().endswith(".png"):
            name = name[:-4]
        dest = file_browser.resolve_allowed(str(folder / name), roots)
        w = max(2, int(kw.get("width", 1280)))
        h = max(2, int(kw.get("height", 720)))
        w -= w % 2
        h -= h % 2
        fps = max(1, int(kw.get("fps", self.project.fps)))
        writer = WebFrameWriter(dest, fmt, (w, h), fps) if fmt in ("gif", "png") else None
        if fmt == "mp4":
            dest.parent.mkdir(parents=True, exist_ok=True)
        eid = uuid.uuid4().hex[:12]
        self._exports[eid] = {
            "id": eid,
            "path": dest,
            "fmt": fmt,
            "fps": fps,
            "size": (w, h),
            "writer": writer,
            "clock_was": self._rt.clock.current_time,
            "radar_was": self._rt.studio_radar_state(),
            "last_png": None,
            "mp4_pending": None,
        }
        return {"exportId": eid, "path": str(dest), "filename": dest.name}

    def _restore_after_export(self, job: dict) -> None:
        self._rt.studio_apply_radar(job.get("radar_was"))
        cwas = job.get("clock_was")
        if cwas is not None and self._rt.clock.current_time != cwas:
            self._rt.clock.set_time(cwas)

    def _cmd_export_finish(self, kw: dict):
        eid = str(kw.get("export_id") or "")
        job = self._exports.pop(eid, None)
        if job is None:
            raise ValueError("unknown export job")
        try:
            slow = int(kw.get("slow_frames", 0))
            if job["fmt"] in ("gif", "png"):
                msg = job["writer"].finish()
            else:
                path: Path = job["path"]
                pending = job["mp4_pending"]
                if pending is None:
                    raise ValueError("no MP4 data received")
                count = int(kw.get("frames", 0))
                pending.replace(path)
                job["mp4_pending"] = None
                msg = f"{count} frames → {path.name}" if count else f"Saved {path.name}"
            if slow:
                msg += f" ({slow} slow frame{'s' if slow != 1 else ''})"
            perf_log.event("studio.export", format=job["fmt"], size=list(job["size"]), fps=job["fps"], message=msg)
            self._rt._notice(f"Video saved: {msg}")
            return {"ok": True, "message": msg, "path": str(job["path"])}
        finally:
            self._discard_pending_mp4(job)
            self._restore_after_export(job)

    def _cmd_export_cancel(self, kw: dict):
        eid = str(kw.get("export_id") or "")
        job = self._exports.pop(eid, None)
        if job is None:
            return {"canceled": True}
        try:
            if job["writer"] is not None:
                job["writer"].cancel()
            else:
                self._discard_pending_mp4(job)
            return {"canceled": True}
        finally:
            self._restore_after_export(job)

    @staticmethod
    def _discard_pending_mp4(job: dict) -> None:
        pending = job["mp4_pending"]
        if pending is not None:
            try:
                pending.unlink(missing_ok=True)
            except OSError:
                log.warning("Could not remove Studio export %s", pending, exc_info=True)

    def discard_mp4_exports(self) -> None:
        """Remove staged videos when the archive session closes."""
        with self._lock:
            for export_id, job in list(self._exports.items()):
                if job["fmt"] == "mp4":
                    self._discard_pending_mp4(job)
                    del self._exports[export_id]

    def handle_upload(self, query, body: bytes) -> dict:
        kind = query("kind")
        if kind == "png_save":
            roots = self._allowed_roots()
            folder = file_browser.resolve_allowed(str(query("dir") or self.folder()), roots)
            folder.mkdir(parents=True, exist_ok=True)
            name = Path(str(query("filename") or "storm_frame.png")).name
            if not name.lower().endswith(".png"):
                name += ".png"
            dest = file_browser.resolve_allowed(str(folder / name), roots)
            dest.write_bytes(body)
            return {"path": str(dest), "filename": dest.name, "bytes": len(body)}

        eid = query("id")
        with self._lock:
            job = self._exports.get(eid)
            if job is None:
                raise ValueError("unknown or canceled export job")
            if kind == "mp4":
                if job["fmt"] != "mp4" or not body:
                    raise ValueError("expected MP4 data for an MP4 export job")
                dest = job["path"]
                pending = job["mp4_pending"]
                if pending is None:
                    with tempfile.NamedTemporaryFile(dir=dest.parent, prefix=".storm-mp4-", delete=False) as temp:
                        pending = job["mp4_pending"] = Path(temp.name)
                try:
                    pending.write_bytes(body)
                except OSError:
                    self._discard_pending_mp4(job)
                    job["mp4_pending"] = None
                    raise
                return {"path": str(dest), "bytes": len(body)}

        if kind == "frame":
            repeat = max(1, int(query("repeat") or 1))
            if body:
                job["last_png"] = body
            png = job["last_png"]
            if not png:
                raise ValueError("empty PNG frame upload")
            job["writer"].write_png_bytes(png, repeat=repeat)
            return {"count": job["writer"].count}

        raise ValueError(f"unknown upload kind {kind!r}")
