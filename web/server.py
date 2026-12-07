"""The viewer's HTTP server: the map page, its assets, and /events, a
server-sent-events stream of the hub's messages.

stdlib only, a thread per connected browser. Meant to sit behind a proxy that
does TLS and compression.
"""
import hashlib
import json
import logging
import math
import queue
import re
import sys
import threading
from types import SimpleNamespace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import config
import settings
from core.goes_ir import IR_MAX_K, IR_MIN_K, IR_STOPS
from ui import palette as P
from ui.layer_order import ALWAYS_ON_TOP, DEFAULT_LAYERS, LAYER_LABELS, MAPLIBRE_LAYERS
from ui.hazard_legend import NWS_PHENOM_LEGEND, PRODUCT_LEGENDS
from ui.layers.surface_plot_layer import ASOS_FRESH_MIN
from ui.toolbar_icons import TOOLBAR_SVGS
from web.hub import Hub
from web.radar import PRODUCTS

log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "static"          # MapLibre, glyphs, CWA boundaries (shared with the desktop)
WEB_STATIC = Path(__file__).parent / "static"
HEARTBEAT_S = 15
# an idle or stalled connection is closed; longer than a proxy keeps one open
IDLE_TIMEOUT_S = 180
# an asset named by its content never changes under that name
FOREVER = "public, max-age=31536000, immutable"

# not the system's table: on Windows it can call .js text/plain, which a
# browser then refuses to run (nosniff)
CONTENT_TYPES = {
    ".js": "text/javascript", ".css": "text/css", ".html": "text/html; charset=utf-8",
    ".json": "application/json", ".geojson": "application/geo+json",
    ".pbf": "application/x-protobuf", ".png": "image/png", ".svg": "image/svg+xml",
    ".webp": "image/webp",
}


def page_layers() -> dict:
    """The layers pill's groups, bottom to top, as the desktop's."""
    groups = dict(MAPLIBRE_LAYERS)
    # the browser draws radar with WebGL, whose layer the desktop's table lacks
    groups["radar"] = [*groups["radar"], "radar-gl"]
    return {"order": [[key, LAYER_LABELS[key], groups[key]] for key in DEFAULT_LAYERS],
            "onTop": ALWAYS_ON_TOP}


# the app scales its text, not its boxes (the settings pill's text size)
_FONT_PX = re.compile(r"(?<![\w-])(font(?:-size)?:\s*(?:\d{3}\s+)?)(\d+(?:\.\d+)?)px")


def load_about(path: Path) -> dict:
    """What the page says about itself (--about): {"title", "intro",
    "sections": [[heading, text], ...]}, all plain text."""
    about = json.loads(path.read_text(encoding="utf-8"))
    try:
        texts = [about["title"], about["intro"]]
        texts += [t for heading, text in about["sections"] for t in (heading, text)]
    except (KeyError, TypeError, ValueError):
        raise ValueError(f"{path}: needs title, intro and sections of [heading, text]") from None
    if not all(isinstance(t, str) for t in texts):
        raise ValueError(f"{path}: title, intro, headings and texts must be strings")
    return about


def page_head(base: str, radar_site: str = "", satellite: bool = False, replay: bool = False,
              surface: bool = False, archive: bool = False, level2: bool = False,
              winds: bool = False, soundings: bool = False, lidar: bool = False,
              about: dict | None = None, token: str = "") -> str:
    """The tags that connect the map page to this server (in place of Qt's).
    ``token`` is the app server's (webapp/): the page sends it with each command."""
    # the version, icons and legend are the desktop's own
    cfg = json.dumps({"base": base, "version": config.VERSION, "radarSite": radar_site,
                      "radarProducts": PRODUCTS,
                      "radarAge": list(config.LAYER_AGE_THRESHOLDS_MIN["radar"]),
                      "icons": {k: TOOLBAR_SVGS[k]
                                for k in ("radar", "satellite", "hazards", "surface", "vehicles",
                                          "sounding", "lidar", "map", "gear")},
                      "layers": page_layers(),
                      "surface": surface,
                      "accent": P.ACCENT,
                      "surfaceAge": list(ASOS_FRESH_MIN),
                      "ageColors": [P.OK, P.WARN, P.ERROR],
                      "satellite": satellite,
                      "replay": replay,
                      "about": about,
                      # the app server's commands (webapp/): the bridge sends its slots there
                      "token": token,
                      # this server can also play the day on the visitor's clock
                      "archive": archive,
                      # and there has the Level 2 volumes, with tilts
                      "level2": level2,
                      # and lidar wind profiles, observed soundings
                      "winds": winds,
                      "soundings": soundings,
                      "lidar": lidar,
                      "timeZones": list(settings.SETTINGS.map.time_zones),
                      "satelliteAge": list(config.LAYER_AGE_THRESHOLDS_MIN["satellite"]),
                      # coldest first: [kelvin, [r, g, b]]
                      "irStops": IR_STOPS, "irRange": [IR_MIN_K, IR_MAX_K],
                      "legend": PRODUCT_LEGENDS,
                      "nwsLegend": NWS_PHENOM_LEGEND}).replace("</", "<\\/")
    # without a viewport, phones lay the page out at desktop width and shrink it
    return ('<meta name="viewport" content="width=device-width, initial-scale=1"/>\n'
            f'  <link href="{base}/web/viewer.css" rel="stylesheet"/>\n'
            f'  <link href="{base}/web/timeseries.css" rel="stylesheet"/>\n'
            f"  <script>window.STORM_WEB = {cfg};</script>\n"
            f'  <script src="{base}/web/shim.js"></script>\n'
            f'  <script src="{base}/web/timeline.js"></script>\n'
            f'  <script src="{base}/web/timeseries.js"></script>\n'
            f'  <script src="{base}/web/layers.js"></script>\n'
            f'  <script src="{base}/web/trails.js"></script>\n'
            f'  <script src="{base}/web/level2.js"></script>\n'
            f'  <script src="{base}/web/archive.js"></script>\n'
            f'  <script src="{base}/web/winds.js"></script>\n'
            f'  <script src="{base}/web/soundings.js"></script>\n'
            f'  <script src="{base}/web/lidar.js"></script>\n'
            f'  <script src="{base}/web/viewer.js"></script>')


def read_asset(folder: Path, file: Path) -> bytes:
    themed = folder is WEB_STATIC and file.suffix == ".css"
    return stylesheet(file) if themed else file.read_bytes()


_ASSET_URL = r'="{base}(/static/|/web/)([\w.-]+\.(?:js|css))"'
_SCRIPT = re.compile(r"[ \t]*<script\b[^>]*>.*?</script>[ \t]*\n?", re.DOTALL)
LOADING = '  <div id="sv-loading" role="status">Loading map</div>\n'


def say_loading_first(page: str) -> str:
    """The head's scripts, moved to the top of the body behind "Loading map":
    in the head, nothing is drawn until the last of them has arrived."""
    head, body = page.split("</head>", 1)
    scripts = "".join(_SCRIPT.findall(head))
    opening, rest = body.split("<body>", 1)
    return f"{_SCRIPT.sub('', head)}</head>{opening}<body>\n{LOADING}{scripts}{rest}"


def version_assets(page: str, base: str) -> tuple[str, dict[str, str]]:
    """Name the page's scripts and stylesheets by their content, so a browser
    keeps them until they change. Returns the page and {path: version}."""
    versions = {}

    def named(match):
        prefix, name = match.groups()
        folder = STATIC if prefix == "/static/" else WEB_STATIC
        file = _file_under(folder, name)
        if file is None:
            return match.group(0)
        version = hashlib.sha256(read_asset(folder, file)).hexdigest()[:12]
        versions[prefix + name] = version
        return f'="{base}{prefix}{name}?v={version}"'

    return re.sub(_ASSET_URL.format(base=re.escape(base)), named, page), versions


def build_page(base: str, radar_site: str = "", satellite: bool = False, replay: bool = False,
               surface: bool = False, archive: bool = False, level2: bool = False,
               winds: bool = False, soundings: bool = False, lidar: bool = False,
               about: dict | None = None, token: str = "", online_basemap: bool = True,
               tiles_dir: Path | None = None) -> bytes:
    from ui.map import html
    head = page_head(base, radar_site, satellite, replay, surface, archive, level2, winds, soundings, lidar,
                     about, token)
    return html.build_map_html(base=base, head=head,
                               online_basemap=online_basemap, tiles_dir=tiles_dir).encode("utf-8")


def stylesheet(path: Path) -> bytes:
    """web/static CSS names colors as the desktop's stylesheets do ($token,
    $token@alpha, from ui/palette.py)."""
    css = P.qss(path.read_text(encoding="utf-8"))
    return _FONT_PX.sub(r"\1calc(\2px * var(--text-scale, 1))", css).encode("utf-8")


def _file_under(folder: Path, relative: str) -> Path | None:
    """The file at relative inside folder, or None: no way out of the folder."""
    try:
        path = (folder / relative).resolve()
        path.relative_to(folder.resolve())
    except (ValueError, OSError):
        return None
    return path if path.is_file() else None


def make_server(hub: Hub, host: str, port: int, public_url: str | None,
                radar=None, radar_site: str = "", satellite=None, texts=None,
                replay: bool = False, plots=None, history=None,
                station_plot=None, archive=None,
                about: dict | None = None, max_per_address: int = 0, app=None) -> ThreadingHTTPServer:
    """``public_url`` is where browsers reach this server, with any path a proxy
    adds ("https://example.org/demo/storm"). Requests may come with that path
    or without it. ``max_per_address`` caps one address's open pages (0: no
    cap); the address is the one the proxy in front reports.

    ``app`` makes this the app's server (webapp/app.py): ``public_url`` may be
    None, for the address the server was given (a port of 0 picks a free one),
    every request but the page's assets goes through ``app.guard``, POST
    /cmd runs ``app.commands``, and ``app.get`` serves the rest (local tiles).
    """
    site = SimpleNamespace(base="", prefix="", page=b"", versions={})

    def prepare(url: str) -> None:
        site.base = url.rstrip("/")
        site.prefix = urlsplit(site.base).path
        page = build_page(site.base, radar_site if radar else "", satellite is not None, replay,
                          station_plot is not None, archive is not None,
                          bool(archive and archive.day.level2), bool(archive and archive.day.winds),
                          bool(archive and archive.day.soundings), bool(archive and archive.day.lidar), about,
                          token=app.guard.token if app else "", online_basemap=app is None,
                          tiles_dir=app.tiles.dir if app else None)
        text, site.versions = version_assets(say_loading_first(page.decode("utf-8")), site.base)
        site.page = text.encode("utf-8")

    streams: dict[str, int] = {}            # address -> its open /events
    streams_lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "storm-web"
        sys_version = ""
        timeout = IDLE_TIMEOUT_S

        def log_message(self, fmt, *args):
            log.debug("%s %s", self.address_string(), fmt % args)

        def do_HEAD(self):
            self._route(head=True)

        def do_GET(self):
            self._route(head=False)

        def do_POST(self):
            path = unquote(urlsplit(self.path).path)
            if app is None or path not in ("/cmd", "/studio/upload") or (path != "/cmd" and not hasattr(app, "post")):
                self._refuse(405, b"method not allowed")
                return
            denied = app.guard.check("POST", path, self.headers, self._query)
            if denied:
                self._refuse(denied.status, denied.text.encode())
                return
            try:
                length = int(self.headers.get("Content-Length", ""))
            except ValueError:
                length = -1
            limit = app.max_body if path == "/cmd" else getattr(app, "max_upload", 512 << 20)
            if not 0 <= length <= limit:
                self._refuse(413 if length > 0 else 411, b"bad length")
                return
            body = self.rfile.read(length)
            if path == "/cmd":
                status, reply = app.commands.handle(body)
            else:
                status, reply = app.post(path, self._query, body)
            self._send(status, reply, "application/json", False)

        def _refuse(self, status: int, body: bytes):
            # a body this handler didn't read can't be left for the next request
            self.close_connection = True
            self._send(status, body, "text/plain", False, close=True)

        def _route(self, head: bool):
            # nothing here takes a body, and one left unread would be read as
            # the next request on a connection a proxy shares between visitors
            if self.headers.get("Transfer-Encoding") or self.headers.get("Content-Length", "0") != "0":
                self.close_connection = True
                self.send_response(400)
                self.send_header("Content-Length", "0")
                self.send_header("Connection", "close")
                self.end_headers()
                return
            path = unquote(urlsplit(self.path).path)
            if site.prefix and (path == site.prefix or path.startswith(site.prefix + "/")):
                path = path[len(site.prefix):] or "/"
            if app is not None:
                verdict = app.guard.check("GET", path, self.headers, self._query)
                if verdict is not None:
                    self._guarded(verdict, head)
                    return
                found = app.get(path, self._query)
                if found is not None:
                    status, body, ctype, cache = found
                    self._send(status, body, ctype, head, cache=cache)
                    return
            if path in ("/", "/index.html"):
                self._send(200, site.page, "text/html; charset=utf-8", head, cache="no-cache")
            elif path == "/events":
                self._events(head)
            elif path in ("/radar/gl/data.png", "/radar/gl/az.png", "/radar/gl/lut.png"):
                self._radar_texture(path.rsplit("/", 1)[1][:-4], head)
            elif path == "/satellite/frame.webp":
                self._satellite_image(head)
            elif path == "/plot.png":
                self._vehicle_plot(head)
            elif path.startswith("/plots/") and path.endswith(".png"):
                self._station_plot(path[len("/plots/"):-len(".png")], head)
            elif path.startswith("/archive/"):
                self._archive(path[len("/archive/"):], head)
            elif path in ("/sounding.webp", "/sounding.json"):
                self._sounding(path.rsplit(".", 1)[1], head)
            elif path == "/vehicle/history":
                self._history(head)
            elif path == "/hazard/text":
                self._hazard_text(head)
            elif path == "/favicon.ico":
                self.send_response(204)
                self.send_header("Cache-Control", "public, max-age=86400")
                self.end_headers()
            elif path == "/healthz":
                body = json.dumps(app.healthz() if app else {"clients": hub.client_count}).encode()
                self._send(200, body, "application/json", head, cache="no-store")
            elif path.startswith("/static/") or path.startswith("/web/"):
                folder, name = (STATIC, path[8:]) if path.startswith("/static/") else (WEB_STATIC, path[5:])
                file = _file_under(folder, name)
                if file is None and folder is STATIC and name.startswith("fonts/") and name.endswith(".pbf"):
                    # a glyph range STORM doesn't ship (Cherokee in an Oklahoma
                    # label): an empty one, which MapLibre skips
                    self._send(200, b"", CONTENT_TYPES[".pbf"], head, cache="public, max-age=86400")
                elif file is None:
                    self._send(404, b"not found", "text/plain", head)
                else:
                    ctype = CONTENT_TYPES.get(file.suffix.lower(), "application/octet-stream")
                    if self._query("v") and self._query("v") == site.versions.get(path):
                        cache = FOREVER
                    else:
                        cache = "public, max-age=86400" if folder is STATIC else "no-cache"
                    self._send(200, read_asset(folder, file), ctype, head, cache=cache)
            else:
                self._send(404, b"not found", "text/plain", head)

        def _guarded(self, verdict, head: bool):
            """The guard's answer when it isn't "go ahead": a refusal, or the
            token's first visit, which becomes a cookie and a plain address."""
            if verdict.cookie:
                self.send_response(302)
                self.send_header("Location", site.prefix + "/")
                self.send_header("Set-Cookie", verdict.cookie)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", "0")
                self._security_headers()
                self.end_headers()
            else:
                self._send(verdict.status, verdict.text.encode(), "text/plain", head)

        def _query(self, name: str) -> str:
            return parse_qs(urlsplit(self.path).query).get(name, [""])[0]

        def _number(self, name: str) -> float | None:
            try:
                value = float(self._query(name))
            except ValueError:
                return None
            return value if math.isfinite(value) else None

        def _archive(self, what: str, head: bool):
            # prepared pieces of the day: the query only picks one of them
            if archive is None or what not in ("index", "chunk", "trails", "volume", "winds", "soundings",
                                           "lidar", "sweep"):
                self._send(404, b"not found", "text/plain", head)
                return
            if not archive.ready:
                self._send(503, b"preparing", "text/plain", head)
                return
            if what == "index":
                body = archive.index
            elif what == "chunk":
                body = archive.chunk(self._query("i"))
            elif what == "volume":
                body = archive.volume(self._query("i"))
            elif what == "winds":
                body = archive.winds()
            elif what == "soundings":
                body = archive.soundings()
            elif what == "lidar":
                body = archive.lidar()
            elif what == "sweep":
                body = archive.sweep(self._query("i"))
            else:
                body = archive.trails(self._query("q"))
            if body is None:
                self._send(404, b"not found", "text/plain", head)
            else:
                self._send(200, body, "application/json", head, cache="no-cache", encoding="gzip")

        def _sounding(self, kind: str, head: bool):
            # the token only looks up a launch the day has
            body = archive.sounding(self._query("t"), kind) if archive else None
            if body is None:
                self._send(404, b"not found", "text/plain", head)
            else:
                self._send(200, body, CONTENT_TYPES["." + kind], head, cache="public, max-age=3600")

        def _send(self, status, body: bytes, ctype: str, head: bool, cache: str = "no-store",
                  encoding: str = "", close: bool = False):
            if status >= 400:
                log.warning("%d %s", status, self.path)
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            if encoding:
                self.send_header("Content-Encoding", encoding)
            if close:
                self.send_header("Connection", "close")
            self._security_headers()
            self.end_headers()
            if not head:
                self.wfile.write(body)

        def _security_headers(self):
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")

        def _radar_texture(self, name: str, head: bool):
            # the token only looks up a scan the server already has
            token = parse_qs(urlsplit(self.path).query).get("t", [""])[0]
            png = radar.texture(token, name) if radar else None
            if png is None and archive:
                png = archive.texture(token, name)
            if png is None:
                self._send(404, b"not found", "text/plain", head)
            else:
                self._send(200, png, "image/png", head, cache="public, max-age=3600, immutable")

        def _satellite_image(self, head: bool):
            token = parse_qs(urlsplit(self.path).query).get("t", [""])[0]
            image = satellite.image(token) if satellite else None
            if image is None and satellite and archive:
                image = archive.image(token)
            if image is None:
                self._send(404, b"not found", "text/plain", head)
            else:
                self._send(200, image, "image/webp", head, cache="public, max-age=3600, immutable")

        def _vehicle_plot(self, head: bool):
            token = parse_qs(urlsplit(self.path).query).get("t", [""])[0]
            png = plots.image(token) if plots else None
            if png is None:
                self._send(404, b"not found", "text/plain", head)
            else:
                self._send(200, png, "image/png", head, cache="public, max-age=3600, immutable")

        def _station_plot(self, station_id: str, head: bool):
            # where the map page looks for a surface station's plot; it changes
            # an ARCHIVE visitor names the plot of their own time
            token = self._query("t")
            if token:
                png = plots.image(token) if plots and station_plot else None
            else:
                png = station_plot(station_id) if station_plot else None
            if png is None:
                self._send(404, b"not found", "text/plain", head)
            else:
                self._send(200, png, "image/png", head)

        def _history(self, head: bool):
            # the id only looks up a vehicle the server holds
            query = parse_qs(urlsplit(self.path).query)
            try:
                since = float(query.get("since", ["0"])[0])
            except ValueError:
                since = 0.0
            vehicle = query.get("id", [""])[0]
            until = self._number("until")
            if until is None:
                found = history(vehicle, since) if history else None
            else:
                found = archive.history(vehicle, since, until) if archive and archive.ready else None
            if found is None:
                self._send(404, b"not found", "text/plain", head)
            else:
                self._send(200, json.dumps(found, separators=(",", ":")).encode(), "application/json", head)

        def _hazard_text(self, head: bool):
            # the key only looks up a hazard the server already has
            key = parse_qs(urlsplit(self.path).query).get("k", [""])[0]
            when = self._number("t")
            if when is None:
                found = texts.get(key) if texts else None
            else:
                found = archive.text(key, when) if archive and archive.ready else None
            if found is None:
                self._send(404, b"not found", "text/plain", head)
            else:
                self._send(200, json.dumps(found).encode(), "application/json", head)

        def _events(self, head: bool):
            # the last entry is the proxy's own; anything before it, a visitor sent
            forwarded = self.headers.get("X-Forwarded-For", "").rsplit(",", 1)[-1].strip()
            address = forwarded or self.client_address[0]
            with streams_lock:
                allowed = not max_per_address or streams.get(address, 0) < max_per_address
                if allowed:
                    streams[address] = streams.get(address, 0) + 1
            if not allowed:
                self._send(503, b"too many pages open", "text/plain", head)
                return
            try:
                self._stream(head)
            finally:
                with streams_lock:
                    streams[address] -= 1
                    if not streams[address]:
                        del streams[address]

        def _stream(self, head: bool):
            client = hub.connect()
            if client is None:
                self._send(503, b"full", "text/plain", head, cache="no-store")
                return
            self.close_connection = True
            try:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("X-Accel-Buffering", "no")
                self.send_header("Connection", "close")
                self._security_headers()
                self.end_headers()
                if head:
                    return
                while not client.dropped:
                    try:
                        msg = client.messages.get(timeout=HEARTBEAT_S)
                        self.wfile.write(f"data: {msg}\n\n".encode())
                    except queue.Empty:
                        self.wfile.write(b": keep-alive\n\n")
                    self.wfile.flush()
            except OSError:           # the browser went away
                pass
            finally:
                hub.disconnect(client)

        def finish(self):
            try:
                super().finish()
            except OSError:
                pass

    class Server(ThreadingHTTPServer):
        daemon_threads = True
        block_on_close = False
        request_queue_size = 128

        def handle_error(self, request, client_address):
            exc = sys.exc_info()[1]
            if isinstance(exc, (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)):
                return
            super().handle_error(request, client_address)

    server = Server((host, port), Handler)
    bound = server.server_address[1]
    if app is not None:
        app.guard.bind(host, bound)
    prepare(public_url or f"http://{host}:{bound}")
    return server
