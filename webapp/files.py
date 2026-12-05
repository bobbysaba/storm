"""In-page local file and folder browser for STORM's web server (plan step 8).

Lists directories and files only inside the user's home folder, the case
packages folder, and the local folders named in ``storm.toml``. Every incoming
path (including symlinks) is resolved before checking its root so requests can
never read or escape outside those allowed trees.
"""
from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path

from core.case_package import PACKAGES_ROOT, read as read_case_package

STUDIO_ROOT = Path(__file__).resolve().parents[1] / "data" / "studio"


def _candidate_dir(raw: str | Path | None) -> Path | None:
    """Turn a storm.toml local path entry into a canonical directory root, or None."""
    if not raw or not isinstance(raw, (str, Path)):
        return None
    text = str(raw).strip()
    if not text or "://" in text:
        return None
    # bare provider names (e.g. "nssl") in [archive] history / vehicle_obs are not paths
    if isinstance(raw, str) and "/" not in text and "\\" not in text and not text.startswith((".", "~")):
        return None
    path = Path(text).expanduser()
    try:
        resolved = path.resolve()
    except OSError:
        resolved = Path(os.path.abspath(str(path)))
    if resolved.is_file() or (path.suffix and not resolved.is_dir()):
        return resolved.parent
    return resolved


def allowed_roots(settings=None) -> list[tuple[str, Path]]:
    """Canonical ``[(label, Path), ...]`` allowed for local browsing."""
    roots: list[tuple[str, Path]] = []
    seen: set[Path] = set()

    def add(label: str, path: Path | None) -> None:
        if path is None:
            return
        try:
            resolved = path.expanduser().resolve()
        except OSError:
            resolved = Path(os.path.abspath(str(path.expanduser())))
        if resolved in seen:
            return
        seen.add(resolved)
        roots.append((label, resolved))

    add("Home", Path.home())
    add("Case Packages", PACKAGES_ROOT)
    add("Studio Projects", STUDIO_ROOT)

    if settings is not None:
        archive = getattr(settings, "archive", None)
        if archive is not None:
            rec = getattr(archive, "recordings", None)
            if rec is not None:
                add("Recordings", Path(rec))
            for entry in getattr(archive, "history", None) or ():
                add("Archive History", _candidate_dir(entry))
            for entry in getattr(archive, "vehicle_obs", None) or ():
                add("Vehicle Obs", _candidate_dir(entry))
        for src in getattr(settings, "sources", ()) or ():
            add(getattr(src, "short", "") or "Source", _candidate_dir(getattr(src, "url", "")))
            add(getattr(src, "short", "") or "Source", _candidate_dir(getattr(src, "path", "")))
        map_cfg = getattr(settings, "map", None)
        if map_cfg is not None:
            add("Deployments", _candidate_dir(getattr(map_cfg, "deployment_locations", "")))
        for cp in getattr(settings, "code_providers", ()) or ():
            if not getattr(cp, "builtin", False):
                add(f"Provider {cp.name}", getattr(cp, "path", None))
                for _k, v in getattr(cp, "options", ()) or ():
                    if isinstance(v, (str, Path)):
                        add(f"Provider {cp.name}", _candidate_dir(v))
    return roots


def is_allowed(path: Path, roots: list[tuple[str, Path]] | list[Path]) -> bool:
    """True when canonical *path* equals or lies inside at least one allowed root."""
    try:
        resolved = path.expanduser().resolve()
    except OSError:
        resolved = Path(os.path.abspath(str(path.expanduser())))
    for item in roots:
        root = item[1] if isinstance(item, tuple) else item
        if resolved == root or resolved.is_relative_to(root):
            return True
    return False


def resolve_allowed(raw_path: str | Path, roots: list[tuple[str, Path]] | list[Path],
                    *, must_exist: bool = False) -> Path:
    """Resolve *raw_path* (including symlinks) and enforce ``roots`` containment."""
    text = str(raw_path or "").strip()
    if not text:
        raise ValueError("a file path is required")
    path = Path(text).expanduser()
    try:
        resolved = path.resolve()
    except OSError as exc:
        raise PermissionError(f"cannot access path: {exc}") from None
    if not is_allowed(resolved, roots):
        raise PermissionError("path is outside allowed folders")
    if must_exist and not resolved.exists():
        raise FileNotFoundError(f"not found: {resolved}")
    return resolved


def default_directory(roots: list[tuple[str, Path]], *, ext: str = "") -> Path:
    """Best initial directory to open for a picker."""
    if ext.lower() == ".zip":
        for label, root in roots:
            if label == "Case Packages":
                if root.is_dir():
                    return root
                if root.parent.is_dir() and is_allowed(root.parent, roots):
                    return root.parent
    for _label, root in roots:
        if root.is_dir():
            return root
    return roots[0][1] if roots else Path.home().resolve()


def list_directory(raw_path: str | None, roots: list[tuple[str, Path]],
                   *, kind: str = "any", ext: str = "") -> dict:
    """Browse *raw_path* inside *roots*.

    ``kind`` is ``"dir"`` (folders only) or ``"any"``/``"file"`` (folders + files).
    ``ext`` filters files by suffix (e.g. ``".zip"``).
    """
    target = resolve_allowed(raw_path, roots) if raw_path and str(raw_path).strip() else default_directory(roots, ext=ext)
    if target.is_file():
        target = target.parent
        if not is_allowed(target, roots):
            raise PermissionError("path is outside allowed folders")
    if not target.is_dir():
        # walk up inside allowed roots to an existing directory when browsing defaults
        probe = target.parent
        while probe != probe.parent and is_allowed(probe, roots) and not probe.is_dir():
            probe = probe.parent
        if probe.is_dir() and is_allowed(probe, roots):
            target = probe
        else:
            raise FileNotFoundError(f"directory does not exist: {target}")

    suffix = ext.lower() if ext else ""
    if suffix and not suffix.startswith("."):
        suffix = "." + suffix

    entries: list[dict] = []
    try:
        children = list(target.iterdir())
    except OSError as exc:
        raise PermissionError(f"cannot read directory: {exc}") from None

    dirs: list[tuple[str, dict]] = []
    files: list[tuple[str, dict]] = []
    for child in children:
        if child.name.startswith("."):
            continue
        try:
            resolved = child.resolve()
        except OSError:
            continue
        if not is_allowed(resolved, roots):
            continue
        try:
            is_dir = resolved.is_dir()
        except OSError:
            continue
        if is_dir:
            dirs.append((child.name.lower(), {
                "name": child.name,
                "path": str(resolved),
                "isDir": True,
                "size": None,
            }))
        elif kind != "dir":
            if suffix and child.suffix.lower() != suffix:
                continue
            try:
                size = resolved.stat().st_size
            except OSError:
                size = None
            files.append((child.name.lower(), {
                "name": child.name,
                "path": str(resolved),
                "isDir": False,
                "size": size,
            }))

    dirs.sort(key=lambda item: item[0])
    files.sort(key=lambda item: item[0])
    entries.extend(item[1] for item in dirs)
    entries.extend(item[1] for item in files)

    parent = str(target.parent) if target.parent != target and is_allowed(target.parent, roots) else None
    quick = [
        {"label": label, "path": str(root)}
        for label, root in roots
        if root.is_dir()
    ]
    return {
        "path": str(target),
        "parent": parent,
        "roots": quick,
        "entries": entries,
    }


def case_preview(raw_path: str, roots: list[tuple[str, Path]]) -> dict:
    """Validate and inspect a case package ZIP inside *roots* for the UI."""
    path = resolve_allowed(raw_path, roots, must_exist=True)
    if not path.is_file():
        raise ValueError(f"not a file: {path.name}")
    manifest, tracks = read_case_package(path)
    case = manifest.get("case") or {}
    when_iso = str(case.get("archive_time") or "")
    when = datetime.fromisoformat(when_iso.replace("Z", "+00:00"))
    when = when.replace(tzinfo=timezone.utc) if when.tzinfo is None else when.astimezone(timezone.utc)
    frame = manifest.get("time_frame")
    span = f"{frame['start'][11:16]}–{frame['end'][11:16]} UTC" if frame else "whole session"
    packed = len(manifest.get("data", []))
    n_tracks = len(tracks)
    summary = (
        f"Case: {path.name} · {case.get('radar_station') or 'No radar'} · {span} · "
        f"{n_tracks} track{'s' if n_tracks != 1 else ''} · {packed} file{'s' if packed != 1 else ''}"
    )
    return {
        "path": str(path),
        "name": path.name,
        "archive_time": when.strftime("%Y-%m-%dT%H:%M:%S"),
        "session_date": when.date().isoformat(),
        "radar_station": case.get("radar_station") or "",
        "tracks": n_tracks,
        "files": packed,
        "summary": summary,
    }
