"""python -m webapp: start STORM's app server and open it in a browser tab, or
open another tab on the server that is already running."""
import argparse
import atexit
import errno
import faulthandler
import logging
from logging.handlers import RotatingFileHandler
import os
import signal
import sys
from pathlib import Path

import log_context
import runtime_flags
from core import case_package, perf_log
from data.update_checker import UpdateChecker
from web.hub import Hub
from web.server import make_server
from webapp import launcher
from webapp.app import App
from webapp.guard import Guard
from webapp.paths import data_dir
from webapp.shell import CRASH_LOG, ERROR_LOG
from webapp.store import FILE, SettingsStore, export_desktop_settings

log = logging.getLogger("webapp")
ROOT = Path(__file__).resolve().parents[1]
HOST = "127.0.0.1"          # never anything else


def _desktop_settings() -> dict:
    return export_desktop_settings()


class _PerfWarnHandler(logging.Handler):
    def emit(self, record):
        if record.levelno >= logging.WARNING:
            perf_log.event("log", level=record.levelname, logger=record.name, msg=record.getMessage()[:500])


def start_perf_log(requested: bool, root: Path = ROOT, argv=None) -> Path | None:
    """Start core/perf_log.py when --perf-log or STORM_PERF_LOG=1 is set."""
    if not (requested or perf_log.requested(argv)):
        return None
    log_file = perf_log.start(root=root, argv=argv if argv is not None else sys.argv)
    if log_file is None:
        return None
    atexit.register(perf_log.stop)
    logging.getLogger().addHandler(_PerfWarnHandler())
    log.info("performance log: %s", log_file)
    return log_file


def start_file_logs(root: Path = ROOT) -> None:
    """Keep warnings in storm_errors.log and hard crashes in storm_fault.log,
    the files the Error Log and crash-log views read."""
    try:
        handler = RotatingFileHandler(root / ERROR_LOG, maxBytes=2 * 1024 * 1024,
                                      backupCount=3, encoding="utf-8")
        handler.setLevel(logging.WARNING)
        log_context.install(handler)
        logging.getLogger().addHandler(handler)
        # kept open for the life of the process: faulthandler writes to it on a crash
        faulthandler.enable(file=open(root / CRASH_LOG, "a", buffering=1, encoding="utf-8"),
                            all_threads=True)
    except OSError as exc:      # a read-only install folder must not stop STORM
        log.warning("can't write the log files in %s: %s", root, exc)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="python -m webapp",
        description=__doc__,
        formatter_class=argparse.RawTextHelpFormatter,
    )
    ap.add_argument("--no-browser", action="store_true", help="start the server without opening a tab")
    ap.add_argument("--grace", type=float, default=launcher.GRACE_S, metavar="SECONDS",
                    help="stop this long after the last tab closes (default %(default)s)")
    ap.add_argument("--print-url", action="store_true", help="print the address a tab opens")
    ap.add_argument("--install-shortcuts", action="store_true",
                    help="make the icon that runs this (macOS app, Linux .desktop file, Windows shortcut)")
    ap.add_argument("--debug", action="store_true", help="enable debug logging and show the debug pill")
    ap.add_argument("--log-level", default="INFO", choices=["DEBUG", "INFO", "WARNING", "ERROR"],
                    help="logging verbosity (default: INFO; --debug overrides to DEBUG)")
    ap.add_argument("--perf-log", action="store_true",
                    help="write timings, memory and UI lag to perf_logs/ (also: STORM_PERF_LOG=1)")
    ap.add_argument("--render-grid-size", type=int, default=0, metavar="N",
                    help="radar PNG render resolution override (e.g. 1536, 1024, 768, 512)")
    ap.add_argument(
        "--debug-run",
        type=int,
        choices=range(0, 7),
        default=0,
        metavar="N",
        help=(
            "quick diagnostic profile:\n"
            "  0 normal\n"
            "  1 no WebGL radar (PNG fallback)\n"
            "  2 no WebGL radar + runtime safe flags\n"
            "  3 disable radar path\n"
            "  4 disable MQTT path\n"
            "  5 minimal/offline diagnostic shell\n"
            "  6 MQTT diagnostics (no TLS)"
        ),
    )
    ap.add_argument("--enable-startup-toggles", action=argparse.BooleanOptionalAction, default=None)
    ap.add_argument("--disable-radar", action=argparse.BooleanOptionalAction, default=None)
    ap.add_argument("--disable-mqtt", action=argparse.BooleanOptionalAction, default=None)
    ap.add_argument("--disable-annotations", action=argparse.BooleanOptionalAction, default=None)
    ap.add_argument("--disable-deploy-locs", action=argparse.BooleanOptionalAction, default=None)
    ap.add_argument("--disable-data-inputs", action=argparse.BooleanOptionalAction, default=None)
    ap.add_argument("--mqtt-no-tls", action=argparse.BooleanOptionalAction, default=None)
    ap.add_argument("--lite", action=argparse.BooleanOptionalAction, default=None,
                    help="lite mode: lower radar resolution, fewer surface plots, slower loops")
    ap.add_argument("--gpu-radar", action=argparse.BooleanOptionalAction, default=None,
                    help="draw live reflectivity with WebGL (--no-gpu-radar draws radar as PNGs)")
    ap.add_argument("--no-webgl", action="store_true", default=None,
                    help="draw custom radar/layers without WebGL shaders (PNG fallback)")
    ap.add_argument("--webgl", dest="no_webgl", action="store_false",
                    help="enable WebGL shaders (overrides --debug-run no-webgl)")
    startup = ap.add_mutually_exclusive_group()
    startup.add_argument("--case", metavar="FILE", help="open a .storm case package directly in ARCHIVE")
    startup.add_argument("--monitor", action="store_true", help="open directly in MONITOR mode")
    ap.add_argument("--hosted", action="store_true",
                    help="turn off editing, local file browsing, and vehicle publishing")
    return ap


def apply_cli_flags(args) -> bool:
    """Apply CLI runtime_flags overrides and return whether debug UI/logging is enabled."""
    runtime_flags.reset_flags()
    runtime_flags.apply_debug_run_profile(args.debug_run)
    runtime_flags.apply_overrides(
        enable_startup_toggles=args.enable_startup_toggles,
        disable_radar=args.disable_radar,
        disable_mqtt=args.disable_mqtt,
        disable_annotations=args.disable_annotations,
        disable_deploy_locs=args.disable_deploy_locs,
        disable_data_inputs=args.disable_data_inputs,
        mqtt_no_tls=args.mqtt_no_tls,
        lite_mode=args.lite,
        gpu_radar=args.gpu_radar,
        gpu_archive_radar=False if args.gpu_radar is False else None,
        no_webgl=args.no_webgl,
    )
    runtime_flags.finalize_flags()
    if runtime_flags.FLAGS.lite_mode:
        from ui.map.radar_overlay import apply_lite_mode  # noqa: PLC0415
        apply_lite_mode()
    if getattr(args, "render_grid_size", 0) > 0:
        from ui.map.radar_overlay import set_render_grid_size  # noqa: PLC0415
        set_render_grid_size(args.render_grid_size)
    return bool(args.debug or args.debug_run > 0)


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    if args.install_shortcuts:
        from webapp import shortcuts
        return shortcuts.install()

    debug = apply_cli_flags(args)
    level = logging.DEBUG if debug else getattr(logging, args.log_level, logging.INFO)
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    start_file_logs()
    start_perf_log(args.perf_log, root=ROOT, argv=argv if argv is not None else sys.argv)

    folder = data_dir()
    lock = launcher.InstanceLock(folder / launcher.LOCK)
    if not lock.acquire():
        if launcher.open_existing(folder):
            return 0
        print("STORM is already starting, or is stuck: quit it and try again.", file=sys.stderr)
        return 1
    restart = False
    try:
        code, restart = serve(args, folder, debug=debug)
        return code
    finally:
        launcher.remove_instance(folder)
        lock.release()
        if restart:
            log.info("restarting for an update")
            os.execv(sys.executable, [sys.executable, "-m", "webapp", *sys.argv[1:]])


def serve(args, folder: Path, *, debug: bool = False) -> tuple[int, bool]:
    """Run the server until it is told to stop. Returns the exit code and whether to restart."""
    store = SettingsStore(folder / FILE)
    store.copy_once(_desktop_settings)
    hub = Hub()
    restart_port = int(os.environ.pop("STORM_UPDATE_PORT", "0"))
    restart_token = os.environ.pop("STORM_UPDATE_TOKEN", None)
    app = App(store, ROOT / "tiles", ROOT / "static", token=restart_token,
              checker=UpdateChecker(), root=ROOT,
              debug=debug, hosted=bool(getattr(args, "hosted", False)))
    app.hub = hub
    try:
        server = make_server(hub, HOST, restart_port, None, app=app)
    except OSError as error:
        if not restart_port or error.errno != errno.EADDRINUSE:
            raise
        log.warning("update could not reuse port %d; opening a new address", restart_port)
        app.guard = Guard()
        restart_port = 0
        server = make_server(hub, HOST, 0, None, app=app)
    port = server.server_address[1]
    launcher.write_instance(folder, port, app.guard.token)
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: app.request_quit())
    launcher.watch(app, hub, server, grace_s=args.grace, keep_running=app.keep_running)
    app.start()
    try:
        request = None
        if args.case:
            case_path = Path(args.case).resolve()
            manifest, _ = case_package.read(case_path)
            request = {
                "mode": "archive",
                "archive_time": manifest["case"]["archive_time"],
                "case_package": str(case_path),
            }
        elif args.monitor:
            request = {"mode": "monitor"}
        if request:
            res = app._launch(request)
            if not res.get("launched"):
                raise RuntimeError(res.get("refused", {}).get("text", "could not launch STORM"))
        log.info("STORM is at http://%s:%d", HOST, port)
        if args.print_url:
            print(launcher.tab_url(port, app.guard.token), flush=True)
        if not restart_port and not args.no_browser and not launcher.open_tab(port, app.guard.token):
            log.warning("no browser could be opened; the address is %s", launcher.tab_url(port, app.guard.token))
        server.serve_forever()
    finally:
        server.server_close()
        app.stop()
    if app.restart_requested:
        os.environ["STORM_UPDATE_PORT"] = str(port)
        os.environ["STORM_UPDATE_TOKEN"] = app.guard.token
    return 0, app.restart_requested


if __name__ == "__main__":
    sys.exit(main())
