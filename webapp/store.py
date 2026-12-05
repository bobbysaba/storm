"""The server's settings store (D7): one JSON file in the settings folder,
owned by the server.

Keys are the ones the desktop keeps in ``QSettings`` ("session/monitor",
"layers/order", ...), so the first run can copy them over. Values are anything
JSON holds. ``storm.toml`` stays the hand-edited config and is not in here.
"""
import configparser
import json
import logging
import os
import plistlib
import sys
import threading
from pathlib import Path

log = logging.getLogger(__name__)

FILE = "settings.json"
_LEGACY_DONE = "settings/legacy_copied"


class SettingsStore:
    """A dict saved to ``path`` on every change (a temporary file, then a
    rename, so a crash leaves the old file whole). A file that can't be read is
    kept as ``<name>.bad`` and the store starts empty, so one bad write never
    stops STORM from starting."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.RLock()
        self._values: dict = self._read()

    def _read(self) -> dict:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        except OSError as error:
            log.warning("can't read %s: %s", self.path, error)
            return {}
        try:
            values = json.loads(raw)
            if not isinstance(values, dict):
                raise ValueError("not an object")
            return values
        except ValueError as error:
            bad = self.path.with_name(self.path.name + ".bad")
            log.warning("%s is unreadable (%s); kept as %s", self.path, error, bad.name)
            try:
                os.replace(self.path, bad)
            except OSError:
                pass
            return {}

    def _write(self) -> None:
        tmp = self.path.with_name(self.path.name + ".tmp")
        try:
            tmp.write_text(json.dumps(self._values, sort_keys=True, indent=1), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError as error:
            log.warning("can't save %s: %s", self.path, error)

    def get(self, key: str, default=None):
        with self._lock:
            return self._values.get(key, default)

    def set(self, key: str, value) -> None:
        json.dumps(value)               # a value JSON can't hold is refused here, not on disk
        with self._lock:
            self._values[key] = value
            self._write()

    def remove(self, key: str) -> None:
        with self._lock:
            if self._values.pop(key, None) is not None:
                self._write()

    def keys(self, prefix: str = "") -> list[str]:
        with self._lock:
            return sorted(k for k in self._values if k.startswith(prefix))

    def add_missing(self, values: dict) -> int:
        """Keep each of ``values`` this store doesn't have; returns how many."""
        with self._lock:
            new = {k: v for k, v in values.items() if k not in self._values}
            if new:
                self._values.update(new)
                self._write()
            return len(new)

    def copy_once(self, source) -> int:
        """Copy the desktop's saved settings in, once (``source()`` returns a
        dict, or raises ImportError where Qt isn't installed). Keys already
        here win, so nothing the web app saved is replaced."""
        with self._lock:
            if self._values.get(_LEGACY_DONE):
                return 0
        try:
            found = source()
        except ImportError:
            log.info("no desktop settings to copy (Qt isn't installed)")
            return 0
        except Exception:
            log.exception("copying the desktop's settings failed")
            return 0
        copied = self.add_missing(found)
        self.set(_LEGACY_DONE, True)
        if copied:
            log.info("copied %d saved settings from the desktop's store", copied)
        return copied


def _json_safe_setting(value):
    if isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (list, tuple)) and all(isinstance(v, str) for v in value):
        return list(value)
    return None


def _read_qt_plist(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        with path.open("rb") as fh:
            raw = plistlib.load(fh)
    except Exception:
        return {}
    if not isinstance(raw, dict):
        return {}
    found = {}
    for key, val in raw.items():
        clean_key = str(key).replace("\\", "/")
        safe = _json_safe_setting(val)
        if safe is not None:
            found[clean_key] = safe
    return found


def _parse_ini_value(raw: str):
    text = raw.strip()
    if text.startswith("@") and text.endswith(")"):
        return None
    low = text.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if text.startswith('"') and text.endswith('"') and len(text) >= 2:
        return text[1:-1]
    try:
        return int(text)
    except ValueError:
        pass
    try:
        return float(text)
    except ValueError:
        pass
    if ", " in text:
        return [p.strip() for p in text.split(", ")]
    return text


def _read_qt_ini(path: Path) -> dict:
    if not path.is_file():
        return {}
    cp = configparser.RawConfigParser()
    cp.optionxform = str
    try:
        cp.read(path, encoding="utf-8")
    except Exception:
        return {}
    found = {}
    for section in cp.sections():
        prefix = "" if section in ("General", "%General") else f"{section}/"
        for k, v in cp.items(section):
            key = f"{prefix}{k}".replace("%2F", "/").replace("%2f", "/")
            parsed = _parse_ini_value(v)
            if parsed is not None:
                found[key] = parsed
    return found


def export_desktop_settings(home: Path | None = None) -> dict:
    """Read legacy Qt QSettings files/registry without importing PyQt6.

    Used once by ``SettingsStore.copy_once`` when migrating an existing user
    from the retired Qt desktop store into ``settings.json``.
    """
    base = Path(home) if home is not None else Path.home()
    found: dict = {}
    if sys.platform == "darwin":
        prefs = base / "Library" / "Preferences"
        for name in ("com.nssl.STORM.plist", "com.storm.STORM.plist"):
            found.update(_read_qt_plist(prefs / name))
    elif sys.platform == "win32":
        try:
            import winreg  # noqa: PLC0415

            def _walk_reg(hkey, subkey: str, prefix: str = "") -> None:
                try:
                    with winreg.OpenKey(hkey, subkey) as k:
                        idx = 0
                        while True:
                            try:
                                name, val, _ = winreg.EnumValue(k, idx)
                            except OSError:
                                break
                            idx += 1
                            full = f"{prefix}/{name}" if prefix else name
                            safe = _json_safe_setting(val)
                            if safe is not None:
                                found[full] = safe
                        idx = 0
                        while True:
                            try:
                                child = winreg.EnumKey(k, idx)
                            except OSError:
                                break
                            idx += 1
                            _walk_reg(hkey, f"{subkey}\\{child}", f"{prefix}/{child}" if prefix else child)
                except OSError:
                    return

            for root_key in (r"Software\NSSL\STORM", r"Software\STORM\STORM"):
                _walk_reg(winreg.HKEY_CURRENT_USER, root_key)
        except ImportError:
            pass
    else:
        cfg = Path(os.environ.get("XDG_CONFIG_HOME") or (base / ".config"))
        for org in ("NSSL", "STORM"):
            found.update(_read_qt_ini(cfg / org / "STORM.conf"))
    return found
