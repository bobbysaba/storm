"""The app server's parts, put together: the guard, the commands, the
settings store and the local tiles, behind ``web.server.make_server``."""
import logging
import os
import platform
import threading
import time
from pathlib import Path
from uuid import uuid4

import config
import log_context
import runtime_flags
import settings as storm_settings
from core import case_package, perf_log
from core.timers import RepeatingTimer
from session import state as session_state
from session.availability import AvailabilityFeed, finder_schema, snapshot_payload
from session.context_menu import ContextMenuSession
from session.launch import LaunchRefused, LaunchSession
from session.status import StatusSession, probe_network
from web.hub import Hub, SessionPublisher
from web.server import say_loading_first
from webapp import files as file_browser
from webapp import page, palette
from webapp.commands import CommandError, Commands
from webapp.guard import Guard
from webapp.shell import Shell, menu_json
from webapp.store import SettingsStore
from webapp.tiles import Tiles

log = logging.getLogger(__name__)

# the map page's calls up to Python, which the page (web/static/shim.js)
# forwards as ``bridge``; the pointer, the right-click menu and hazard text
# stay in the page. A test keeps the two in step.
BRIDGE_SLOTS = frozenset({
    "on_map_click", "on_annotation_click",
    "on_annotation_drag_end", "on_drawing_drag_end", "on_storm_cone_drag_end",
    "on_storm_cone_place_drag_end", "on_private_pin_route",
    "on_track_point_add", "on_track_point_select", "on_track_point_move",
    "on_private_pin_copy", "on_storm_cone_click", "on_map_dblclick", "on_drawing_click",
    "on_radar_station_click", "on_lidar_location_click", "on_js_console",
    "on_sounding_click", "on_obs_station_click", "on_asos_bbox", "on_asos_box_cancelled",
    "on_user_drag", "on_satellite_idle", "on_radar_gl_failed", "on_map_loaded",
    "on_map_pick_for_route",
})

_page_log = logging.getLogger("webapp.page")


def _page_console(line="", *_rest) -> None:
    """The map page's console line ("error ...", "warn ...", "log ..."):
    warnings and errors go in STORM's log, the rest only when debugging."""
    level, _, text = str(line).partition(" ")
    _page_log.log(logging.WARNING if level in ("warn", "error") else logging.DEBUG,
                  "%s: %s", level, text[:2000])


MAX_BODY = 1 << 20          # a command is small; a megabyte is already odd
MAX_UPLOAD = 512 << 20      # studio binary exports (MP4 / PNG frames)
SESSION_SAVE_MS = 60_000   # the last-session view is saved this often, and at unlaunch


class App:
    """What ``make_server(app=...)`` asks for: ``guard``, ``commands``,
    ``max_body``, ``get(path, query)``, ``post(path, query, body)`` and ``healthz()``."""

    def __init__(self, store: SettingsStore, tiles_dir: Path, static_dir: Path,
                 token: str | None = None, settings=None, checker=None, root: Path | None = None,
                 probe=probe_network, debug: bool = False, hosted: bool = False):
        """``settings`` is ``settings.SETTINGS``; ``checker`` is the update
        checker (``data.update_checker.UpdateChecker``), None for no update
        check; ``root`` is where STORM's own logs are; ``probe()`` says whether the
        internet is reachable ("ok", "slow" or "none"); ``hosted`` turns off
        editing, local file access, and publishing."""
        self.store = store
        self.settings = settings or storm_settings.SETTINGS
        self.root = Path(root) if root else Path(static_dir).parent
        self.guard = Guard(token)
        self.instance_id = uuid4().hex
        self.commands = Commands()
        self.tiles = Tiles(tiles_dir, static_dir)
        self.max_body = MAX_BODY
        self.max_upload = MAX_UPLOAD
        self.debug = bool(debug)
        self.hosted = bool(hosted)
        self.hub: Hub | None = None
        self.started = time.time()
        self.launcher = LaunchSession(store, self.settings)
        self.launch = None                  # session.launch.Launch, once chosen
        self.shell: Shell | None = None
        self.runtime: LiveRuntime | ArchiveRuntime | None = None
        self._publisher: SessionPublisher | None = None
        self.update = {"text": "", "level": "off", "enabled": False, "visible": False}
        self.restart_requested = False
        self._map_page = b""
        self._slots: dict[str, list] = {}
        self._quit = threading.Event()
        self._lock = threading.RLock()
        self._session_timer = RepeatingTimer(self._save_session, SESSION_SAVE_MS)
        self._status_message = ""
        self._broker_tooltip = ""
        self._availability_gen = 0
        self._availability_snapshot = None
        self._availability: AvailabilityFeed | None = None
        self.status = StatusSession(checker=checker, probe=probe,
                                    current_message=lambda: self._status_message)
        self.status.update.connect(self._on_update)
        self.status.net.connect(lambda state, text, level: self._tell("net", [state, text, level]))
        self.status.gps.connect(lambda text, level: self._tell("gps", [text, level]))
        self.status.broker.connect(self._on_broker_status)
        self.status.message.connect(self.set_status_message)
        self.status.restart.connect(self._restart)
        self._register()

    def start(self) -> None:
        """Begin the checks that run before a launch is chosen (updates)."""
        self.status.start_update_check()

    def stop(self) -> None:
        if self._availability is not None:
            self._availability.close()
        self.status.stop()
        self._unlaunch()

    def _tell(self, name: str, value) -> None:
        if self.hub is not None:
            self.hub.status(f"status_{name}", value)

    def set_status_message(self, text: str) -> None:
        self._status_message = text or ""
        self._tell("message", self._status_message)

    def _on_broker_status(self, text: str, level: str, tooltip) -> None:
        if tooltip is not None:
            self._broker_tooltip = tooltip
        self._tell("broker", [text, level, self._broker_tooltip])

    def _on_update(self, text, level, enabled, visible) -> None:
        if text is not None:
            self.update["text"] = text
        if level is not None:
            self.update["level"] = level
        if enabled is not None:
            self.update["enabled"] = enabled
        if visible is not None:
            self.update["visible"] = visible
        self._tell("update", dict(self.update))

    def _restart(self) -> None:
        self.restart_requested = True
        self.request_quit()

    # -- the map page's bridge --------------------------------------------------

    def on_slot(self, slot: str, fn) -> None:
        """Call ``fn(*args)`` when the page calls ``bridge.<slot>``. Sessions
        and the window's pieces attach here, as the Qt window connects the
        bridge's signals."""
        if slot not in BRIDGE_SLOTS:
            raise ValueError(f"no bridge slot {slot!r}")
        self._slots.setdefault(slot, []).append(fn)

    # -- stopping ---------------------------------------------------------------

    @property
    def quit_requested(self) -> bool:
        return self._quit.is_set()

    def wait_quit(self, timeout: float) -> bool:
        return self._quit.wait(timeout)

    def request_quit(self) -> None:
        self._quit.set()

    def keep_running(self) -> bool:
        """True while running in VEHICLE mode so publishing continues without tabs open."""
        return bool(self.launch is not None and self.launch.mode == "vehicle")

    # -- server hooks -------------------------------------------------------------

    def get(self, path: str, query):
        found = page.asset(path)
        if found is not None:
            return found
        if path == "/studio/trial":
            return 200, page.trial_page().encode("utf-8"), "text/html; charset=utf-8", "no-store"
        if path in ("/", "/index.html"):
            return 200, self._map_page or page.launch_page(self.guard.token, instance_id=self.instance_id), "text/html; charset=utf-8", "no-cache"
        if self.runtime is not None:
            rt = self.runtime.get(path, query)
            if rt is not None:
                return rt
        return self.tiles.get(path)

    # -- launching -------------------------------------------------------------

    def _deny_hosted(self) -> None:
        if self.hosted:
            raise CommandError("this action is turned off in hosted mode")

    def _launch(self, request) -> dict:
        if not isinstance(request, dict):
            raise CommandError("a launch is an object")
        with self._lock:
            if self.launch is not None:
                raise CommandError("STORM is already launched: change mode first")
            req = dict(request)
            if self.hosted:
                if str(req.get("mode", "")).strip().lower() == "vehicle":
                    raise CommandError("publishing is turned off in hosted mode")
                req["admin"] = False
                req.pop("data_dir", None)
                req.pop("case_package", None)
            try:
                launch = self.launcher.submit(req)
            except LaunchRefused as refused:
                return {"refused": {"title": refused.title, "text": refused.text, "field": refused.field}}
            if launch.mode == "archive" and launch.case_package:
                try:
                    file_browser.resolve_allowed(
                        launch.case_package, file_browser.allowed_roots(self.settings), must_exist=True
                    )
                except Exception as exc:
                    return {"refused": {"title": "Case Package", "text": str(exc), "field": ""}}
            if self._availability is not None:
                self._availability.cancel()
            self.launch = launch
            log_context.set_case(f"archive {launch.archive_start:%Y-%m-%d}" if launch.archive_start else launch.mode)
            publisher = self._publisher = SessionPublisher(self.hub or Hub())
            if launch.mode in ("viewer", "monitor", "vehicle"):
                from webapp.live import LiveMenuInputs, LiveRuntime
                self.shell = Shell(self.store, self.settings, launch, self.root, debug_open=self.debug)
                logging.getLogger().addHandler(self.shell.log)
                self.runtime = LiveRuntime(
                    publisher, self.store, self.settings, self.tiles,
                    mode=launch.mode, admin=launch.admin, vehicle_id=launch.vehicle_id,
                    data_dir=launch.data_dir, obs_layout=launch.obs_layout,
                    vehicle_icon=launch.vehicle_icon, status=self.status,
                    launch_layers=launch.layers,
                    launch_satellite=launch.satellite,
                    launch_obs=launch.obs,
                    radar_resolution=launch.radar_resolution,
                    explicit_layers=("layers" in req),
                )
                self.shell.menu = ContextMenuSession(LiveMenuInputs(self.runtime))
                self.runtime.attach_slots(self)
                self.runtime.start()
                self._restore_session()
                if launch.mode == "vehicle":
                    self.status.start_gps_check()
                else:
                    self._tell("gps", None)
            elif launch.mode == "archive":
                from webapp.archive import ArchiveMenuInputs, ArchiveRuntime
                rt = ArchiveRuntime(
                    publisher, self.store, self.settings, self.tiles,
                    archive_start=launch.archive_start,
                    case_package_path=launch.case_package,
                    on_restart=lambda restart: self._on_case_restart(publisher, restart),
                )
                meta = rt.toolbar_meta()
                self.shell = Shell(self.store, self.settings, launch, self.root, debug_open=self.debug, **meta)
                logging.getLogger().addHandler(self.shell.log)
                self.runtime = rt
                self.shell.menu = ContextMenuSession(ArchiveMenuInputs(rt))
                rt.attach_slots(self)
                rt.start()
                self._restore_session()
                self._tell("gps", None)
                self._tell("broker", None)
            palette.register(self.shell, self.runtime, hosted=self.hosted)
            self._map_page = self._build_map_page()
            self.status.start_net_check()
        log.info("launched in %s mode", launch.mode)
        return {"launched": True, "mode": launch.mode}

    def _need_availability(self) -> AvailabilityFeed:
        if self._availability is None:
            feed = AvailabilityFeed()
            feed.updated.connect(self._on_availability_updated)
            self._availability = feed
        return self._availability

    def _on_availability_updated(self, generation: int, snapshot) -> None:
        if generation != self._availability_gen:
            return
        self._availability_snapshot = snapshot
        if self.hub is not None and self._availability is not None:
            self.hub.status("archive_availability", snapshot_payload(snapshot, self._availability.platforms))

    def _on_case_restart(self, publisher: SessionPublisher, restart) -> None:
        def swap():
            with self._lock:
                if publisher is not self._publisher:
                    return
                self._unlaunch()
                res = self._launch({
                    "mode": "archive",
                    "archive_time": restart.archive_time.isoformat(),
                    "case_package": restart.case_package or "",
                })
                if self.hub is not None and res.get("launched"):
                    self.hub.notify("reload_page", True)
        threading.Thread(target=swap, daemon=True, name="archive-relaunch").start()

    def _build_map_page(self) -> bytes:
        from ui.map import html     # the one map page, the desktop's and the viewer's
        from webapp.archive import ArchiveRuntime
        from webapp.live import LiveRuntime
        base = self.guard.origin
        live_cfg = self.runtime.config() if isinstance(self.runtime, LiveRuntime) else None
        arc_cfg = self.runtime.config() if isinstance(self.runtime, ArchiveRuntime) else None
        head = page.shell_head(base, self.guard.token, self.shell.config(),
                               live_config=live_cfg, archive_config=arc_cfg, instance_id=self.instance_id)
        text = html.build_map_html(base=base, head=head, tiles_dir=self.tiles.dir, basemap_notice=False)
        return say_loading_first(text).encode("utf-8")

    def _unlaunch(self) -> None:
        with self._lock:
            self.status.stop_gps_check()
            self._broker_tooltip = ""
            self._status_message = ""
            if self._publisher is not None:
                self._publisher.close()
                self._publisher = None
                if self.hub is not None:
                    with self.hub.rebuild():
                        self._tell("update", dict(self.update))
            self._save_session()
            self._session_timer.stop()
            if self.runtime is not None:
                self.runtime.stop()
                self.runtime = None
            self._slots.clear()
            if self.shell is not None:
                logging.getLogger().removeHandler(self.shell.log)
            self.launch = self.shell = None
            self._map_page = b""

    def _launch_reset(self) -> bool:
        """Back to the launch page (ARCHIVE's Change Day, or a different mode)."""
        self.status.stop()
        self._unlaunch()
        self.start()
        return True

    def _need_shell(self) -> Shell:
        if self.shell is None:
            raise CommandError("launch STORM first")
        return self.shell

    def _need_runtime(self):
        if self.runtime is None:
            raise CommandError("launch STORM first")
        return self.runtime

    def _need_archive(self):
        from webapp.archive import ArchiveRuntime
        if not isinstance(self.runtime, ArchiveRuntime):
            raise CommandError("launch STORM in ARCHIVE mode first")
        return self.runtime

    def _files_list(self, path=None, kind="any", ext="") -> dict:
        self._deny_hosted()
        roots = file_browser.allowed_roots(self.settings)
        try:
            return file_browser.list_directory(path, roots, kind=str(kind or "any"), ext=str(ext or ""))
        except (PermissionError, FileNotFoundError, ValueError) as exc:
            raise CommandError(str(exc)) from None

    def _case_preview(self, path: str) -> dict:
        self._deny_hosted()
        roots = file_browser.allowed_roots(self.settings)
        try:
            return file_browser.case_preview(path, roots)
        except Exception as exc:
            raise CommandError(str(exc)) from None

    def _availability_start(self, refresh=False) -> dict:
        feed = self._need_availability()
        self._availability_gen += 1
        if refresh:
            self._availability_snapshot = None
        feed.request(self._availability_gen, refresh=bool(refresh))
        return snapshot_payload(self._availability_snapshot, feed.platforms)

    def _availability_stop(self) -> bool:
        self._availability_gen += 1
        if self._availability is not None:
            self._availability.cancel()
        return True

    def _availability_state(self) -> dict:
        plats = self._availability.platforms if self._availability is not None else None
        return snapshot_payload(self._availability_snapshot, plats)

    def _availability_schema(self) -> dict:
        plats = self._availability.platforms if self._availability is not None else None
        return finder_schema(plats)

    def _shell_call(self, name: str, *args):
        """A shell method whose ValueError is the page's mistake, not ours."""
        try:
            return getattr(self._need_shell(), name)(*args)
        except ValueError as error:
            raise CommandError(str(error)) from None

    def _palette_places(self, query: str) -> list[dict]:
        from data.fetchers.routing_fetcher import search_places

        self._need_shell()
        query = str(query).strip()[:200]
        if len(query) < 3:
            return []
        if not self.status.online:
            raise CommandError("Place search requires an internet connection.")
        try:
            matches = search_places(query)
        except (OSError, ValueError) as error:
            raise CommandError("Place search is unavailable. Try again in a moment.") from error
        return [{"title": name, "category": "Place", "location": [lat, lon]}
                for name, lat, lon in matches if -90 <= lat <= 90 and -180 <= lon <= 180]

    def _context_menu(self, lat, lon, feature=""):
        if self.runtime is not None and self.runtime.track.editing:
            marker = self.runtime.track.marker_pos
            label = marker["label"] if marker else None
            feat = feature if isinstance(feature, str) else ""
            return menu_json(self._need_shell().menu.track_menu(float(lat), float(lon), feat, label))
        return self._shell_call("context_menu", lat, lon, feature)

    def _debug_status(self) -> list[str]:
        shell = self._need_shell()
        lines = [f"STORM {config.VERSION}  python {platform.python_version()}  {platform.platform()}",
                 f"mode: {shell.mode}{' (admin)' if shell.launch.admin else ''}",
                 f"server: {self.guard.host}  up {time.time() - self.started:.0f}s  "
                 f"pages open: {self.hub.client_count if self.hub else 0}",
                 f"settings: {self.settings.path.name}"
                 f"{'' if self.settings.found else ' (not found)'}",
                 f"net: {self.status.net_state}"]
        flags = runtime_flags.FLAGS
        disabled = [k.replace("disable_", "") for k in (
            "disable_radar", "disable_mqtt", "disable_annotations",
            "disable_deploy_locs", "disable_data_inputs",
        ) if getattr(flags, k, False)]
        lines.append("─── RUNTIME ─────────────────────────────")
        lines.append(
            f"debug_run: {flags.debug_run}  lite: {flags.lite_mode}  "
            f"no_webgl: {shell.no_webgl()}  disabled: {', '.join(disabled) or 'none'}"
        )
        lines.append(f"perf_log: {perf_log.path() or 'off'}")
        lines += [f"settings problem: {p}" for p in self.settings.problems]
        if self.runtime is not None and hasattr(self.runtime, "debug_status_lines"):
            lines.extend(self.runtime.debug_status_lines())
        return lines

    def _set_no_webgl(self, on) -> bool:
        val = self._shell_call("set_no_webgl", bool(on))
        if self.runtime is not None and hasattr(self.runtime, "set_no_webgl"):
            self.runtime.set_no_webgl(val)
        return val

    def _perf_event(self, kind: str, **fields) -> bool:
        if not perf_log.enabled():
            return False
        allowed = {"gpu", "screen", "studio.export", "map.load"}
        if kind not in allowed:
            raise CommandError(f"unknown perf event {kind!r}")
        clean = {}
        for k, v in fields.items():
            if isinstance(k, str) and len(k) <= 40 and isinstance(v, (str, int, float, bool)):
                clean[k] = v[:200] if isinstance(v, str) else v
        perf_log.event(kind, **clean)
        return True

    def post(self, path: str, query, body: bytes) -> tuple[int, bytes]:
        import json as _json
        if path != "/studio/upload":
            return 405, _json.dumps({"ok": False, "error": "method not allowed"}).encode()
        try:
            self._deny_hosted()
            rt = self._need_archive()
            res = rt.handle_studio_upload(query, body)
            return 200, _json.dumps({"ok": True, "result": res}).encode()
        except CommandError as exc:
            return 400, _json.dumps({"ok": False, "error": str(exc)}).encode()
        except Exception as exc:
            log.warning("studio upload failed: %s", exc)
            return 400, _json.dumps({"ok": False, "error": str(exc)}).encode()

    def _debug_log(self, after=0) -> dict:
        if not isinstance(after, int) or isinstance(after, bool):
            raise CommandError("the log is read from a line number")
        count, lines = self._need_shell().log.since(after)
        return {"next": count, "lines": lines}

    def healthz(self) -> dict:
        return {"app": "storm", "pid": os.getpid(), "instanceId": self.instance_id,
                "clients": self.hub.client_count if self.hub else 0}

    # -- commands -------------------------------------------------------------

    def _register(self) -> None:
        add = self.commands.register
        add("ping", lambda: "pong")
        add("bridge", self._bridge)
        add("quit", self._quit_cmd)
        # the launch page
        add("state", lambda: {"launched": self.launch is not None,
                              "mode": self.launch.mode if self.launch else None,
                              "version": config.VERSION})
        add("launch_form", lambda: self.launcher.form())
        add("launch_start", self._launch)
        add("launch_reset", self._launch_reset)
        add("files_list", self._files_list)
        add("case_preview", self._case_preview)
        add("availability_start", self._availability_start)
        add("availability_stop", self._availability_stop)
        add("availability_state", self._availability_state)
        add("availability_schema", self._availability_schema)
        add("update_state", lambda: dict(self.update))
        add("update_pull", lambda: (self._deny_hosted(), self.status.request_update())[1])
        add("crash_log", lambda: (self._deny_hosted(), Shell.tail_of(self.root))[1])
        # the shell's chrome
        add("about", case_package.storm_version)
        add("palette_search", lambda query="", opened=False: self._shell_call("palette_search", query, opened))
        add("palette_run", lambda id: self._shell_call("palette_run", id))
        add("palette_places", self._palette_places)
        add("context_menu", self._context_menu)
        add("text_scale_set", lambda percent: self._shell_call("set_text_scale", percent))
        add("pins_set", lambda keys: self._shell_call("set_pins", keys))
        add("drawers_open", lambda keys: self._shell_call("set_open_drawers", keys))
        add("layer_order_set", lambda order: self._shell_call("set_layer_order", order))
        add("loop_vehicles_set", lambda on: self._shell_call("set_loop_vehicles", on))
        add("no_webgl_set", self._set_no_webgl)
        add("perf_event", self._perf_event)
        add("layout_reset", lambda: self._shell_call("reset_layout"))
        add("error_log", lambda: self._shell_call("error_log"))
        add("debug_status", self._debug_status)
        add("debug_log", self._debug_log)
        # live / VIEWER & MONITOR commands
        add("radar", lambda action, value=None: self._need_runtime().cmd_radar(action, value))
        add("satellite", lambda action, value=None: self._need_runtime().cmd_satellite(action, value))
        add("timeline", lambda action, value=None: self._need_runtime().cmd_timeline(action, value))
        add("hazards", lambda action, value=None: self._need_runtime().cmd_hazards(action, value))
        add("surface", lambda action, value=None, source="": self._need_runtime().cmd_surface(action, value, source))
        add("contour", lambda action, value=None, product="": self._need_runtime().cmd_contour(action, value, product))
        add("sounding", lambda action, value=None: self._need_runtime().cmd_sounding(action, value))
        add("vehicles", lambda action, id="", value=None: self._need_runtime().cmd_vehicles(action, id, value))
        add("trails", lambda **kw: self._need_runtime().cmd_trails(**kw))
        add("map_tool", lambda action, value=None, id="": self._need_runtime().cmd_map(action, value, id))
        add("deploy_locs", lambda action, value=None, metric="rank_abi": (self._deny_hosted(), self._need_runtime().cmd_deploy_locs(action, value, metric))[1])
        add("annotate", lambda action, **kw: (self._deny_hosted(), self._need_runtime().cmd_annotate(action, **kw))[1])
        add("routing", lambda action, **kw: self._need_runtime().cmd_routing(action, **kw))
        add("scan_sector", lambda action, vehicle_id="", **kw: (self._deny_hosted(), self._need_runtime().cmd_scan_sector(action, vehicle_id, **kw))[1])
        add("track", lambda action, **kw: (self._deny_hosted(), self._need_runtime().cmd_track(action, **kw))[1])
        add("recording", lambda on=None: (self._deny_hosted(), self._need_runtime().cmd_recording(on))[1])
        # archive commands
        add("archive", lambda action, **kw: self._need_archive().cmd_archive(action, **kw))
        add("case_pkg", lambda action, **kw: (self._deny_hosted(), self._need_archive().cmd_case(action, **kw))[1])
        add("case_export_cancel", lambda: (self._deny_hosted(), self._need_archive().cmd_case("export_cancel"))[1])
        add("lidar", lambda action, **kw: self._need_archive().cmd_lidar(action, **kw))
        add("vad", lambda action, **kw: self._need_runtime().cmd_vad(action, **kw))
        add("studio", lambda action, **kw: (self._deny_hosted(), self._need_archive().cmd_studio(action, **kw))[1])
        add("provider_drawer", lambda action, key, item="", value=None:
            self._need_archive().cmd_provider_drawer(action, key, item, value))

    # -- last session (session/state.py) ----------------------------------------

    def _restore_session(self) -> None:
        """Bring back this mode's last view, then keep saving it."""
        if self.hosted or self.runtime is None:
            return
        try:
            self.runtime.restore_session(session_state.load(self.launch.mode, self.store))
        except Exception:
            log.exception("could not restore the last session")
        self._session_timer.start()

    def _save_session(self) -> None:
        # only once restored: a launch that fails partway would save its defaults
        with self._lock:
            if self.hosted or not self._session_timer.active or self.runtime is None or self.shell is None:
                return
            try:
                state = self.runtime.session_state()
                state["drawers"] = list(self.shell.open_drawers)
                session_state.save(self.launch.mode, state, self.store)
            except Exception:
                log.exception("could not save the session")

    def _quit_cmd(self) -> None:
        self._deny_hosted()
        log.info("quit asked for by the page")
        self.request_quit()

    def _bridge(self, slot, args=()) -> None:
        if slot not in BRIDGE_SLOTS:
            raise CommandError(f"no bridge slot {slot!r}")
        if not isinstance(args, list):
            raise CommandError("a slot's arguments are a list")
        if slot == "on_js_console":
            _page_console(*args)
            return
        for fn in list(self._slots.get(slot, ())):
            try:
                fn(*args)
            except Exception:
                log.exception("bridge slot %s failed", slot)
