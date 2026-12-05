"""The launch form's decisions, apart from any window: what it starts with
(the last launch's choices), what it refuses (a mode with no broker login to
publish with, a wrong admin passphrase, a vehicle with no ID) and what it
remembers.

``ui/launch/dialog.py`` draws the form with Qt and the browser's launch page
(webapp/static/launch.js) draws it in HTML; both ask this for the rest. The
store is anything with ``get(key, default)`` and ``set(key, value)``: the
server's ``SettingsStore`` or the desktop's ``QSettings``. Keys are the ones
the desktop has always saved, so a copy of its settings carries over.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import config
from core.modes import ARCHIVE, MODES, MONITOR, VEHICLE, VIEWER
from ui.toolbar_icons import VEHICLE_ICON_SVGS

PBKDF2_ITERATIONS = 600_000

ICONS = ("car", "drone", "mesonet", "lidar", "radar", "hailcam", "balloon")
ICON_LABELS = {"car": "CAR", "drone": "DRONE", "mesonet": "MESO", "lidar": "LIDAR", "radar": "RADAR",
               "hailcam": "HAIL", "balloon": "BALLOON"}
LAYERS = ("spc", "nws", "radar")                       # shown at launch, on the DATA row
SATELLITE = (("", "OFF"), ("conus", "CONUS"), ("auto_meso", "AUTO-MESO"))
RESOLUTIONS = ((-1, "Dynamic (auto-adjust)"), (256, "256 px  (fast)"), (384, "384 px"), (512, "512 px"),
               (768, "768 px  (sharp)"), (1024, "1024 px  (ultra)"), (1536, "1536 px  (max)"))


def verify_passphrase(passphrase: str, stored: str) -> bool:
    """*passphrase* against a ``base64(salt):base64(dk)`` PBKDF2 hash."""
    try:
        salt_b64, dk_b64 = stored.split(":", 1)
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(dk_b64)
    except Exception:
        return False
    key = hashlib.pbkdf2_hmac("sha256", passphrase.encode(), salt, PBKDF2_ITERATIONS)
    return hmac.compare_digest(key, expected)


class LaunchRefused(Exception):
    """The form can't launch yet. ``title`` and ``text`` are what to tell the
    person; ``field`` names the input to put the cursor in."""

    def __init__(self, title: str, text: str, field: str = ""):
        super().__init__(text)
        self.title, self.text, self.field = title, text, field


@dataclass(frozen=True)
class Launch:
    """What a launch chose."""
    mode: str
    vehicle_id: str = ""
    data_dir: str = ""
    obs_layout: str = ""
    vehicle_icon: str = "car"
    admin: bool = False
    layers: frozenset = frozenset()                  # of LAYERS, on at launch
    satellite: str = ""
    obs: frozenset = frozenset()                     # station_obs source ids, on at launch
    radar_resolution: int = -1
    archive_start: datetime | None = None            # UTC, ARCHIVE only
    case_package: str = ""                           # path to case package ZIP, ARCHIVE only

    @property
    def monitor(self) -> bool:
        return self.mode == MONITOR

    @property
    def viewer(self) -> bool:
        return self.mode == VIEWER

    @property
    def archive(self) -> bool:
        return self.mode == ARCHIVE


def default_archive_start(now: datetime | None = None) -> datetime:
    """Yesterday at 20:00 UTC, the form's first guess."""
    now = now or datetime.now(timezone.utc)
    return (now - timedelta(days=1)).replace(hour=20, minute=0, second=0, microsecond=0)


def parse_archive_start(text) -> datetime:
    """An ISO date and time as UTC ("2025-05-20T20:00:00", with or without Z)."""
    try:
        when = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        raise LaunchRefused("Archive Time", "The ARCHIVE start time isn't a date and time.",
                            "archive_time") from None
    when = when.replace(tzinfo=timezone.utc) if when.tzinfo is None else when.astimezone(timezone.utc)
    return when.replace(microsecond=0)


@dataclass
class LaunchSession:
    """``settings`` is ``settings.SETTINGS``; ``verified`` is "admin" once the
    passphrase was given in this STORM run (it isn't asked again)."""
    store: object
    settings: object
    verified: set = field(default_factory=set)
    admin_hash: str | None = None            # None: the build's (config.ADMIN_PASSPHRASE_HASH)

    # -- what the form starts with -------------------------------------------

    def obs_sources(self) -> tuple:
        return tuple(self.settings.sources_of("station_obs"))

    def saved(self) -> dict:
        """The last launch's choices, keyed as the desktop saves them."""
        get = self.store.get
        saved = {
            "vehicle_id": str(get("launch/vehicle_id", "") or ""),
            "data_dir": str(get("launch/data_dir", "") or ""),
            "obs_layout": str(get("launch/obs_layout", "") or ""),
            "mode": get("launch/mode", VEHICLE),
            "vehicle_icon": get("launch/vehicle_icon", "car"),
            "auto_satellite": str(get("launch/auto_satellite", "") or ""),
            "radar_resolution": _int(get("launch/radar_resolution", -1), -1),
        }
        for layer in LAYERS:
            saved[f"auto_{layer}"] = _bool(get(f"launch/auto_{layer}", False))
        for source in self.obs_sources():
            saved[f"auto_obs_{source.id}"] = _bool(get(f"launch/auto_obs_{source.id}", False))
        if saved["mode"] not in MODES:
            saved["mode"] = VEHICLE
        elif saved["mode"] == ARCHIVE:
            saved["mode"] = VIEWER
        if saved["vehicle_icon"] not in ICONS:
            saved["vehicle_icon"] = "car"
        if saved["auto_satellite"] not in dict(SATELLITE):
            saved["auto_satellite"] = ""
        if saved["radar_resolution"] not in dict(RESOLUTIONS):
            saved["radar_resolution"] = -1
        return saved

    def form(self) -> dict:
        """Everything the page needs to draw the form, as JSON."""
        saved = self.saved()
        layouts = [[name, fields.label or name] for name, fields in self.settings.obs_layouts]
        names = [name for name, _ in layouts]
        return {
            "mode": saved["mode"],
            "vehicle_id": saved["vehicle_id"],
            "data_dir": saved["data_dir"],
            "obs_layout": saved["obs_layout"] if saved["obs_layout"] in names else (names[0] if names else ""),
            "obs_layouts": layouts,
            "vehicle_icon": saved["vehicle_icon"],
            "icons": [[key, ICON_LABELS[key]] for key in ICONS],
            "icon_svgs": {key: VEHICLE_ICON_SVGS[key].replace("{c}", "currentColor") for key in ICONS},
            "layers": [layer for layer in LAYERS if saved[f"auto_{layer}"]],
            "satellite": saved["auto_satellite"],
            "satellites": [list(item) for item in SATELLITE],
            "obs_sources": [{"id": s.id, "short": s.short, "name": s.name,
                             "on": saved[f"auto_obs_{s.id}"]} for s in self.obs_sources()],
            "radar_resolution": saved["radar_resolution"],
            "resolutions": [list(item) for item in RESOLUTIONS],
            "archive_time": default_archive_start().strftime("%Y-%m-%dT%H:%M:%S"),
            "admin_verified": "admin" in self.verified,
            "admin_configured": bool(self.admin_passphrase_hash),
            "problems": list(self.settings.problems),
            "settings_unread": bool(getattr(self.settings, "unread", False)),
            "settings_file": self.settings.path.name,
        }

    @property
    def admin_passphrase_hash(self) -> str:
        return config.ADMIN_PASSPHRASE_HASH if self.admin_hash is None else self.admin_hash

    # -- launching -----------------------------------------------------------

    def submit(self, request: dict) -> Launch:
        """Check the form and remember its choices. Raises ``LaunchRefused``."""
        mode = request.get("mode", VEHICLE)
        if mode not in MODES:
            raise LaunchRefused("Launch Mode", f"No launch mode {mode!r}.")
        if problems := self.settings.broker_problems(mode):
            lines = "\n".join(f"  • {p}" for p in problems)
            raise LaunchRefused(
                "No Broker Login",
                f"{mode.upper()} mode needs a broker it can publish to "
                f"([mqtt] in {self.settings.path.name}):\n\n{lines}\n\n"
                "VIEWER and ARCHIVE launch without one.")
        admin = bool(request.get("admin"))
        if admin and "admin" not in self.verified:
            stored = self.admin_passphrase_hash
            if not stored:
                raise LaunchRefused("Admin Passphrase Not Configured",
                                    "Admin/Labs mode is not configured for this build.", "admin")
            if not verify_passphrase(str(request.get("passphrase", "")), stored):
                raise LaunchRefused("Incorrect Admin Passphrase",
                                    "The admin passphrase you entered is incorrect.", "passphrase")
            self.verified.add("admin")
        vehicle = mode == VEHICLE
        vehicle_id = str(request.get("vehicle_id", "")).strip()
        if vehicle and not vehicle_id:
            raise LaunchRefused("Vehicle ID Required", "Please enter a vehicle ID before launching.",
                                "vehicle_id")
        layers = frozenset(layer for layer in request.get("layers", ()) if layer in LAYERS)
        satellite = request.get("satellite", "")
        satellite = satellite if satellite in dict(SATELLITE) else ""
        sources = {s.id for s in self.obs_sources()}
        obs = frozenset(i for i in request.get("obs", ()) if i in sources)
        resolution = _int(request.get("radar_resolution", -1), -1)
        resolution = resolution if resolution in dict(RESOLUTIONS) else -1
        icon = request.get("vehicle_icon", "car")
        icon = icon if icon in ICONS else "car"
        names = [name for name, _ in self.settings.obs_layouts]
        layout = request.get("obs_layout", "")
        layout = layout if layout in names else (names[0] if names else "")
        launch = Launch(
            mode=mode,
            vehicle_id=vehicle_id if vehicle else "",
            data_dir=str(request.get("data_dir", "")).strip() if vehicle else "",
            obs_layout=layout if vehicle else "",
            vehicle_icon=icon if vehicle else "car",
            admin=admin, layers=layers, satellite=satellite, obs=obs, radar_resolution=resolution,
            archive_start=parse_archive_start(request.get("archive_time")) if mode == ARCHIVE else None,
            case_package=str(request.get("case_package", "") or "").strip() if mode == ARCHIVE else "")
        self._remember(launch, request, sources)
        return launch

    def _remember(self, launch: Launch, request: dict, sources) -> None:
        put = self.store.set
        put("launch/vehicle_id", str(request.get("vehicle_id", "")).strip())
        put("launch/data_dir", str(request.get("data_dir", "")).strip())
        put("launch/obs_layout", request.get("obs_layout", "") or "")
        # ARCHIVE needs choosing each time, so it isn't what the form opens on
        put("launch/mode", launch.mode if launch.mode != ARCHIVE else VIEWER)
        icon = request.get("vehicle_icon")
        put("launch/vehicle_icon", icon if icon in ICONS else "car")
        for layer in LAYERS:
            put(f"launch/auto_{layer}", layer in launch.layers)
        put("launch/auto_satellite", launch.satellite)
        for source_id in sources:
            put(f"launch/auto_obs_{source_id}", source_id in launch.obs)
        put("launch/radar_resolution", launch.radar_resolution)


def _bool(value) -> bool:
    return value if isinstance(value, bool) else str(value).lower() in ("true", "1")


def _int(value, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default
