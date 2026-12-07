"""The browser shell's server side: what the classic chrome is
built from for a launch mode, and what it keeps in the settings store.

The chrome is the desktop's: a toolbar of drawer buttons in groups, the
status pills, the settings pill, the command palette, the shortcut list and
the right-click menu. The page (webapp/static/shell.js) draws it from
``Shell.config()``; the drawers' contents arrive with the steps that build
them (5 to 9) by registering with the page's ``StormShell.drawers``.

Keys in the store are the ones the desktop saves under, so a copy of its
settings carries over.
"""
from __future__ import annotations

import logging
import threading
from collections import deque
from pathlib import Path

import runtime_flags
from core import perf_log, shortcut_table
from core.goes_ir import IR_MAX_K, IR_MIN_K, IR_STOPS
from core.modes import ARCHIVE, MODES, MONITOR, VIEWER
from session import state as session_state
from session.context_menu import ContextMenuSession, Item
from session.launch import Launch
from ui import palette as P
from ui.command_registry import Command, CommandRegistry
from ui.hazard_legend import NWS_PHENOM_LEGEND, PRODUCT_LEGENDS
from ui.layer_order import DEFAULT_LAYERS, LAYER_LABELS, merge_saved
from session.hazards import SPC_DAY_PRODUCTS
from ui.toolbar_icons import TOOLBAR_SVGS
from web.server import page_layers

TEXT_SCALES = (100, 115, 130)

PINS_KEY = "ui/pinned_drawers_v2"
SCALE_KEY = "ui/text_scale"
ORDER_KEY = "layers/order"
RECENT_KEY = "ui/palette_recent"
LOOP_VEHICLES_KEY = "ui/loop_vehicles"
NO_WEBGL_KEY = "map/no_webgl"

# drawers a launch doesn't reopen: SOUNDING and TRACK start a map-click mode,
# LIDAR waits for the day's lidar files
SESSION_SKIP_DRAWERS = ("sounding", "track", "lidar")

LOG_LINES = 500
ERROR_LOG = "storm_errors.log"
CRASH_LOG = "storm_fault.log"
TAIL_LINES = 50


def toolbar(mode: str, settings, *, lidar_button: bool = False,
            provider_drawers: tuple | list = ()) -> list[list[dict]]:
    """The toolbar's groups for a mode, as the desktop lays them out:
    data | analysis | team | map. ``overflow`` buttons go in the ⋯ menu when
    the bar is narrow."""
    archive = mode == ARCHIVE

    def button(key, label, tip, icon=None, overflow=False):
        return {"key": key, "label": label, "tip": tip, "icon": icon or key, "overflow": overflow}

    data = [button("radar", "RADAR", "Show/hide radar controls")]
    if archive and lidar_button:
        data.append(button("lidar", "LIDAR", "Doppler lidar", "lidar", True))
    if archive:
        for d in provider_drawers:
            data.append(button(d["key"], d["label"], d["tip"], "instruments", False))
    data.extend([
        button("satellite", "SATELLITE", "Show/hide GOES satellite imagery overlay"),
        button("hazards", "HAZARDS", "Show/hide SPC and NWS hazard overlays"),
        button("surface", "SURFACE",
               "Show/hide ASOS replay (stations inside a box you draw)" if archive
               else "Show/hide surface observation controls"),
    ])
    contours = settings.sources_of("contours") if hasattr(settings, "sources_of") else ()
    if contours and not archive:      # a contours source is live only
        source = contours[0]
        data.append(button("contours", source.short, f"Show/hide {source.name}",
                           source.icon if source.icon in TOOLBAR_SVGS else "contours", True))
    if hasattr(settings, "sources_of"):
        sources = [("map_tool", source) for source in settings.sources_of("overlay")
                   if not archive or source.archive]
        if not archive:
            sources += [("surface", source) for source in settings.sources_of("station_obs")]
        for command, source in sources:
            if source.where != "toolbar":
                continue
            spec = button(f"source:{source.id}", source.short or source.name, source.name,
                          source.icon if source.icon in TOOLBAR_SVGS else "instruments", True)
            missing = source.missing_key()
            spec["toggle"] = {
                "command": command,
                "args": ({"action": "overlay", "id": source.id} if command == "map_tool"
                         else {"action": "source", "source": source.id}),
                "disabled": bool(missing),
            }
            if missing:
                spec["tip"] += f" (requires {missing})"
            data.append(spec)
    analysis = [button("sounding", "SOUNDING",
                       "Click a station for observed radiosonde data" if archive
                       else "Click map for HRRR point sounding or observed radiosonde data")]
    if archive:
        analysis.append(button("track", "TRACK", "Place storm-track points on the radar, one per frame"))
    team = [button("vehicles", "VEHICLES", "Toggle vehicle panel")]
    if not archive and getattr(settings.map, "deployment_locations", ""):   # live only
        team.append(button("prev_locs", "PREV LOCS", "Show past deployment locations", overflow=True))
    if not archive:
        team.append(button("annotate", "ANNOTATE", "Place road annotations and storm motion cone"))
    return [data, analysis, team, [button("map", "MAP", "Map tools and base layers")]]


def layer_groups(contour_label: str = "") -> dict:
    """The layers pill's groups (what ``web.server.page_layers`` makes for the viewer)."""
    groups = page_layers()
    if contour_label:
        groups["order"] = [[key, contour_label if key == "contours" else label, ids]
                           for key, label, ids in groups["order"]]
    return groups


class LogRing(logging.Handler):
    """The last ``LOG_LINES`` log lines, for the debug panel's LOG tab."""

    def __init__(self, size: int = LOG_LINES):
        super().__init__(level=logging.DEBUG)
        self._lines: deque[str] = deque(maxlen=size)
        self._count = 0
        self._lock = threading.Lock()
        self.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))

    def emit(self, record):
        try:
            line = self.format(record)
        except Exception:
            return
        with self._lock:
            self._lines.append(line)
            self._count += 1

    def since(self, after: int) -> tuple[int, list[str]]:
        """The lines after sequence number ``after``, and the number to ask
        from next. A caller too far behind gets what the ring still has."""
        with self._lock:
            kept = list(self._lines)
            first = self._count - len(kept)
            return self._count, kept[max(after - first, 0):]


def tail(path: Path, lines: int = TAIL_LINES) -> str:
    """The end of a log file; a sentence when there is none."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return f"({path.name} does not exist yet.)"
    except OSError as error:
        return f"(Could not read {path.name}: {error})"
    kept = text.splitlines()[-lines:]
    return "\n".join(kept) if kept else f"({path.name} is empty: nothing recorded.)"


class MenuInputs:
    """Fallback inputs for a map point when runtime menu data is unavailable."""

    def __init__(self, mode: str):
        self._mode = mode

    def mode(self): return self._mode
    def hrrr(self): return self._mode != ARCHIVE
    def annotations(self): return False
    def cones(self): return False
    def radar_sites(self): return []
    def radar_excluded(self): return set()
    def provider_sounding(self): return None
    def annotation_type(self, annotation_id): return None
    def drawing_title(self, drawing_id): return None
    def vehicle_followable(self, vehicle_id): return False
    def vehicle_timeseries(self, vehicle_id): return False


def menu_json(items) -> list[dict]:
    """A menu tree as the page draws it; a separator is an item with no label."""
    return [{"label": i.label, "action": i.action, "args": list(i.args),
             "children": menu_json(i.children)} for i in items]


class Shell:
    """One launch's chrome: the palette's commands, the saved layout and the page config."""

    def __init__(self, store, settings, launch: Launch, root: Path, *,
                 lidar_button: bool = False, provider_drawers: tuple | list = (),
                 debug_open: bool = False):
        if launch.mode not in MODES:
            raise ValueError(f"no mode {launch.mode!r}")
        self.store, self.settings, self.launch, self.root = store, settings, launch, Path(root)
        self.mode = launch.mode
        self._lidar_button = bool(lidar_button)
        self._provider_drawers = tuple(provider_drawers)
        self._debug_open = bool(debug_open or runtime_flags.FLAGS.debug_run > 0)
        self.palette = CommandRegistry(
            load_recent=lambda: store.get(RECENT_KEY, []),
            save_recent=lambda ids: store.set(RECENT_KEY, ids))
        self.palette.add_provider("actions", self._action_commands)
        self._palette_lock = threading.Lock()
        self.log = LogRing()
        self.log.setLevel(logging.INFO)
        self.menu = ContextMenuSession(MenuInputs(self.mode))
        saved = session_state.load(self.mode, store).get("drawers")
        self.open_drawers = [k for k in saved if isinstance(k, str) and k not in SESSION_SKIP_DRAWERS] \
            if isinstance(saved, list) else []

    # -- what is in the chrome -------------------------------------------------

    @property
    def groups(self) -> list[list[dict]]:
        return toolbar(self.mode, self.settings, lidar_button=self._lidar_button,
                       provider_drawers=self._provider_drawers)

    def keys(self) -> list[dict]:
        """The shortcut rows that apply in this mode (``live`` for every mode but ARCHIVE)."""
        kind = shortcut_table.ARCHIVE if self.mode == ARCHIVE else shortcut_table.LIVE
        return [{"action": s.action, "keys": list(s.keys), "label": s.label, "group": s.group,
                 "types_text": any(shortcut_table.types_text(k) for k in s.keys)}
                for s in shortcut_table.for_mode(kind)]

    def config(self) -> dict:
        contour = self.settings.sources_of("contours") if hasattr(self.settings, "sources_of") else ()
        return {
            "mode": self.mode,
            "admin": self.launch.admin,
            "viewer": self.mode == VIEWER,
            "archive": self.mode == ARCHIVE,
            "toolbar": self.groups,
            "spcDayProducts": SPC_DAY_PRODUCTS,
            "icons": {key: svg for key, svg in TOOLBAR_SVGS.items()},
            "keyGroups": list(shortcut_table.GROUPS),
            "keys": self.keys(),
            "textScales": list(TEXT_SCALES),
            "textScale": self.text_scale(),
            "pins": self.pins(),
            "openDrawers": list(self.open_drawers),
            "layers": layer_groups(contour[0].short if contour and self.mode != ARCHIVE else ""),
            "layerOrder": self.layer_order(),
            "accent": P.ACCENT,
            "modeColor": {"vehicle": P.MODE_VEHICLE, "monitor": P.MODE_MONITOR,
                          "viewer": P.MODE_VIEWER, "archive": P.MODE_ARCHIVE}[self.mode],
            "loopVehicles": bool(self.store.get(LOOP_VEHICLES_KEY, False)),
            "noWebgl": self.no_webgl(),
            "debugOpen": self._debug_open,
            "perfLog": perf_log.enabled(),
            "vehicleId": self.launch.vehicle_id,
            "legend": PRODUCT_LEGENDS,
            "nwsLegend": NWS_PHENOM_LEGEND,
            "irStops": IR_STOPS,
            "irRange": [IR_MIN_K, IR_MAX_K],
        }

    # -- the saved layout -------------------------------------------------

    def text_scale(self) -> int:
        try:
            value = int(self.store.get(SCALE_KEY, 100))
        except (TypeError, ValueError):
            return 100
        return value if value in TEXT_SCALES else 100

    def set_text_scale(self, percent) -> int:
        if percent not in TEXT_SCALES:
            raise ValueError(f"text size is one of {', '.join(map(str, TEXT_SCALES))}")
        self.store.set(SCALE_KEY, percent)
        return percent

    def pins(self) -> list[str]:
        saved = self.store.get(PINS_KEY, [])
        return sorted(k for k in saved if isinstance(k, str) and not k.startswith("source:")) if isinstance(saved, list) else []

    def set_open_drawers(self, keys) -> None:
        """The page's open drawers, kept with the last session."""
        if not isinstance(keys, list) or not all(isinstance(k, str) and 0 < len(k) <= 40 for k in keys):
            raise ValueError("open drawers are a list of drawer names")
        self.open_drawers = [k for k in keys if k not in SESSION_SKIP_DRAWERS]

    def set_pins(self, keys) -> list[str]:
        if not isinstance(keys, list) or not all(isinstance(k, str) and 0 < len(k) <= 40 for k in keys):
            raise ValueError("pins are a list of drawer names")
        known = {b["key"] for group in self.groups for b in group if not b.get("toggle")} | {"route", "landcover"}
        kept = sorted(set(keys) & known)
        self.store.set(PINS_KEY, kept)
        return kept

    def layer_order(self) -> list[str]:
        saved = self.store.get(ORDER_KEY, [])
        return merge_saved([k for k in saved if isinstance(k, str)] if isinstance(saved, list) else [],
                           list(DEFAULT_LAYERS))

    def set_layer_order(self, order) -> list[str]:
        if not isinstance(order, list) or not all(isinstance(k, str) for k in order):
            raise ValueError("a layer order is a list of layer names")
        merged = merge_saved(order, list(DEFAULT_LAYERS))
        self.store.set(ORDER_KEY, merged)
        return merged

    def set_loop_vehicles(self, on) -> bool:
        self.store.set(LOOP_VEHICLES_KEY, bool(on))
        return bool(on)

    def no_webgl(self) -> bool:
        return bool(runtime_flags.FLAGS.no_webgl or self.store.get(NO_WEBGL_KEY, False))

    def set_no_webgl(self, on) -> bool:
        flag = bool(on)
        self.store.set(NO_WEBGL_KEY, flag)
        runtime_flags.FLAGS.no_webgl = flag
        return flag

    def reset_layout(self) -> dict:
        """Settings → RESET LAYOUT: no pins, 100% text, the default layer order."""
        for key in (PINS_KEY, SCALE_KEY, ORDER_KEY):
            self.store.remove(key)
        return {"pins": [], "textScale": 100, "layerOrder": self.layer_order()}

    # -- the command palette ---------------------------------------------------

    def _action_commands(self) -> list[Command]:
        drawers = {b["key"]: b for group in self.groups for b in group}
        shown = {s["action"]: s for s in self.keys()}
        commands = []
        for key, b in drawers.items():
            commands.append(Command(f"action:{key}", f"{b['label'].title()}", "Layers", lambda: None,
                                    keys=_first(shown.get(key)), hint=b["tip"], keywords=key))
        for s in self.keys():
            if s["action"] in drawers or s["action"] in ("escape", "help"):
                continue
            commands.append(Command(f"action:{s['action']}", s["label"], s["group"], lambda: None,
                                    keys=_first(s)))
        if self.mode == ARCHIVE:
            commands.append(Command("action:change_day", "Change day", "Action", lambda: None,
                                    keywords="launch date"))
            commands.append(Command("action:case_folder", "Show case packages folder", "Action", lambda: None,
                                    keywords="case zip folder"))
        if self.mode == MONITOR:
            commands.append(Command("action:record_broker", "Record broker traffic", "Action", lambda: None))
        commands.append(Command("action:user_guide", "STORM User Guide", "App", lambda: None))
        commands.append(Command("action:about", "About STORM", "App", lambda: None))
        commands.append(Command("action:help", "Keyboard shortcuts", "App", lambda: None, keys="?",
                                keywords="keys help"))
        return commands

    def palette_search(self, query: str, opened: bool = False) -> list[dict]:
        with self._palette_lock:
            if opened or not self.palette.commands:
                self.palette.refresh()
            results = self.palette.search(str(query)[:200], limit=50)
        return [{"id": c.id, "title": c.title, "category": c.category, "keys": c.keys, "hint": c.hint}
                for c in results]

    def palette_run(self, command_id: str) -> dict:
        """Record the use; a command the page runs comes back as ``{"action": name}``."""
        with self._palette_lock:
            found = next((c for c in self.palette.refresh() if c.id == command_id), None)
            if found is None:
                raise ValueError(f"no command {command_id!r}")
            self.palette.record_use(found.id)
        if found.id.startswith("action:"):
            return {"action": found.id[len("action:"):]}
        found.run()
        return {}

    # -- the right-click menu ----------------------------------------------------

    def context_menu(self, lat, lon, feature="") -> list[dict]:
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (lat, lon)):
            raise ValueError("a menu is asked for at a latitude and longitude")
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError("that point is off the map")
        return menu_json(self.menu.menu(float(lat), float(lon), feature if isinstance(feature, str) else ""))

    # -- logs ------------------------------------------------------------------

    def error_log(self) -> str:
        return tail(self.root / ERROR_LOG)

    @staticmethod
    def tail_of(root: Path) -> str:
        """The crash log, which the launch page offers before there is a shell."""
        return tail(Path(root) / CRASH_LOG)

def _first(shortcut) -> str:
    return shortcut["keys"][0] if shortcut else ""


__all__ = ["Shell", "LogRing", "MenuInputs", "menu_json", "toolbar", "tail", "TEXT_SCALES", "LAYER_LABELS", "Item"]
