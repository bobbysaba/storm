"""STORM's settings folder, found without Qt.

It is where Qt's ``QStandardPaths.AppDataLocation`` is for the organization and
application "STORM", so the vehicle history the desktop already keeps there
carries over. ``STORM_HOME`` names another folder (tests, a second profile).
"""
import os
import sys
from pathlib import Path


def data_dir() -> Path:
    """The settings folder, made if it isn't there."""
    raw = os.environ.get("STORM_HOME", "").strip()
    if raw:
        path = Path(raw).expanduser()
    elif sys.platform == "darwin":
        path = Path.home() / "Library" / "Application Support" / "STORM" / "STORM"
    elif sys.platform == "win32":
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        path = Path(base) / "STORM" / "STORM"
    else:
        base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
        path = Path(base) / "STORM" / "STORM"
    path.mkdir(parents=True, exist_ok=True)
    return path
