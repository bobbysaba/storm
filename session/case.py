"""Case packages (core/case_package.py) in a session: exporting one on a worker
thread, and opening one (its track, clock, data and the day it belongs to).

``CaseSession`` decides what opening a package does and says it as events; the
questions it needs answered go to ``ask`` (a front end's dialog), and the radar
view and the track itself stay the front end's.
"""
import logging
import threading
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from core.events import Event
from core.storm_track import parse_track_csv

log = logging.getLogger(__name__)

FETCH_TIMEOUT_S = 30        # per socket read: Cancel waits at most this long on a stalled download


@dataclass(frozen=True)
class SessionRestart:
    """What main.py's session loop opens after a window closes."""
    archive_time: datetime                 # the date the launch window starts on, or the one opened
    case_package: str | None = None
    launch_window: bool = True             # False: open archive_time (and the package) directly


def iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def package_fetch(url: str, cancel: threading.Event | None = None) -> bytes:
    """A loaded file's bytes for a case package: the copy kept during the
    session when small, otherwise a fresh download, read in pieces so Cancel
    stops it (case_package.build checks the hash)."""
    from urllib.request import Request, urlopen  # noqa: PLC0415
    from core import provenance  # noqa: PLC0415
    kept = provenance.kept_bytes(url)
    if kept is not None:
        return kept
    from data import auth  # noqa: PLC0415
    # the server may want a key or a CA of its own ([[auth]])
    full, headers, context = auth.request(url, {"User-Agent": "Mozilla/5.0 STORM/1.0"})
    chunks = []
    with urlopen(Request(full, headers=headers), timeout=FETCH_TIMEOUT_S,
                 context=context) as response:
        while chunk := response.read(1 << 20):
            if cancel is not None and cancel.is_set():
                raise InterruptedError("export canceled")
            chunks.append(chunk)
    return b"".join(chunks)


class ExportJob:
    """case_package.build on a worker thread; the front end polls it."""

    def __init__(self, path: Path, build_kwargs: dict):
        self.path = path
        self.cancel = threading.Event()
        self.done, self.total, self.label = 0, 1, ""
        self.error: BaseException | None = None
        self.finished = False
        self._kwargs = build_kwargs
        self._thread = threading.Thread(target=self._run, daemon=True, name="case-export")

    def start(self) -> None:
        self._thread.start()

    def _progress(self, done: int, total: int, label: str) -> None:
        self.done, self.total, self.label = done, max(total, 1), label

    def _run(self) -> None:
        from core import case_package  # noqa: PLC0415
        try:
            case_package.build(self.path, progress=self._progress, cancel=self.cancel,
                               fetch=lambda url: package_fetch(url, self.cancel), **self._kwargs)
        except BaseException as exc:  # noqa: BLE001 -- disk full, canceled, ...
            self.error = exc
        finally:
            self.finished = True


def default_frame(session: tuple[datetime, datetime], track_times: list[datetime],
                  clock: datetime) -> tuple[datetime, datetime]:
    """The storm track's span with 30 minutes either side when the date has a
    track, otherwise the hour either side of the clock; never outside the
    session."""
    pad = timedelta(minutes=30)
    points = sorted(track_times)
    if points:
        start, end = points[0] - pad, points[-1] + pad
    else:
        start, end = clock - timedelta(hours=1), clock + timedelta(hours=1)
    start, end = max(start, session[0]), min(end, session[1])
    return (start, end) if end > start else session


def export_filename(day: date, case: dict) -> str:
    return (f"STORM_case_{day:%Y%m%d}_{case.get('radar_station') or 'noradar'}_"
            f"{parse_iso(case['clock_time']):%H%M}Z.zip")


def export_result(job: ExportJob) -> tuple[str, str]:
    """(outcome, text) for a finished export: "canceled", "failed" (the text is
    for a dialog) or "saved" (the text is for the status line)."""
    from core import case_package  # noqa: PLC0415
    if isinstance(job.error, InterruptedError):
        return "canceled", "Case package export canceled"
    if job.error is not None:
        log.error("Case package export to %s failed: %s", job.path, job.error)
        return "failed", f"Couldn't write {job.path.name}:\n{job.error}"
    manifest, tracks = case_package.read(job.path)
    packed, missing = len(manifest.get("data", [])), len(manifest.get("data_not_packed", []))
    changed = manifest.get("data_changed_since_viewed", 0)
    detail = f"{'storm track, ' if tracks else ''}{packed} data file{'s' if packed != 1 else ''}"
    if missing:
        detail += f", {missing} couldn't be downloaded"
    if changed:
        detail += f", {changed} changed upstream since viewed"
    return "saved", f"Case package saved to {job.path} ({detail})"


class CaseSession:
    """
    ``session_day()`` is the date of the session open; ``ask(title, text,
    default_yes, cancel)`` puts a yes/no question to the user (``cancel``: the
    other answer is "Cancel" rather than "No"); ``track()`` is the storm track
    (len, points, set_points) or None, ``track_changed()`` says it was replaced.

    Events:
      message(text): the status line
      warn(title, text): something to show the user
      restart(SessionRestart): close this session for the launch window or
          another date
      clock_to(when, delay_ms): pause the clock and move it, after the delay
      radar(case): restore the package's radar view (a dict from its manifest)
    """

    EVENTS = ("message", "warn", "restart", "clock_to", "radar")

    def __init__(self, *, session_day: Callable[[], date], ask: Callable[..., bool],
                 track: Callable[[], object | None] = lambda: None,
                 track_changed: Callable[[], None] = lambda: None):
        for name in self.EVENTS:
            setattr(self, name, Event())
        self._session_day = session_day
        self._ask = ask
        self._track = track
        self._track_changed = track_changed

    def open_package(self, path: Path, *, at_start: bool = False) -> None:
        """Import the package's track, restore its radar view and clock, and
        serve its data files. A package for another date isn't opened here."""
        from core import case_package, package_sources  # noqa: PLC0415
        try:
            manifest, tracks = case_package.read(path)
        except ValueError as exc:
            self.warn.emit("Open Case Package", f"{path.name}: {exc}")
            return
        case = manifest.get("case") or {}
        day = self._session_day().isoformat()
        if case.get("session_date") != day:
            try:
                when = parse_iso(case["archive_time"])
            except (KeyError, TypeError, ValueError) as exc:
                self.warn.emit("Open Case Package", f"{path.name}: {exc}")
                return
            if self._ask("Open Case Package",
                         f"{path.name} is a case from {case.get('session_date')}; this session is {day}.\n\n"
                         f"Close this session and open {case.get('session_date')}?", True, True):
                self.restart.emit(SessionRestart(when, str(path), launch_window=False))
            return
        if not at_start and manifest.get("data"):
            package_sources.activate(path, manifest["data"])

        imported = self.import_track(tracks)
        self.radar.emit(case)
        if case.get("clock_time"):
            # at launch, after the startup's own first set_time
            self.clock_to.emit(parse_iso(case["clock_time"]), 400 if at_start else 0)

        parts = [f"Opened case package {path.name}"]
        if imported:
            parts.append(f"track: {imported} points")
        frame = manifest.get("time_frame")
        if manifest.get("data"):
            span = f" for {frame['start'][11:16]}–{frame['end'][11:16]}Z" if frame else ""
            parts.append(f"{len(manifest['data'])} data files{span}; anything else downloads from its source")
        self.message.emit(" · ".join(parts))

    def import_track(self, tracks: dict[str, bytes]) -> int:
        """Replace the date's track with the package's (undoable). Asks first
        when the date already has a different track. Returns the points taken."""
        track = self._track()
        if not tracks or track is None:
            return 0
        name, data = next(iter(tracks.items()))
        try:
            points = parse_track_csv(data, name)
        except ValueError as exc:
            log.warning("Case package track %s unreadable: %s", name, exc)
            return 0
        if not points:
            return 0
        if len(track):
            key = lambda pts: sorted((p.time, p.lat, p.lon) for p in pts)
            if key(track.points) == key(points):
                return len(points)          # already this track
            if not self._ask("Open Case Package",
                             f"Replace this date's storm track ({len(track)} points) with the package's "
                             f"({len(points)} points)?\nEdit > Undo Track Edit brings yours back.",
                             False, False):
                return 0
        track.set_points(points)
        self._track_changed()
        return len(points)
