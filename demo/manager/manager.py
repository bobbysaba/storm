"""The demo's front door (demo/README.md): serves the landing page, starts one
session container per visitor through the Docker socket, and removes
sessions that run past their time. Standard library only.

    GET  /                 landing page (index.html)
    GET  /api/status       {"active": n, "max": n, "minutes": n}
    POST /api/start        -> {"sid": ...}; 429 when full
    GET  /api/ready/<sid>  {"ready": bool}: the session's Xpra answers

Caddy sends /s/<sid>/ straight to the session (demo/Caddyfile).
"""
import http.client
import json
import logging
import os
import re
import secrets
import socket
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

IMAGE = os.environ.get("DEMO_IMAGE", "storm-demo")
NETWORK = os.environ.get("DEMO_NETWORK", "storm-demo")
MAX_SESSIONS = int(os.environ.get("DEMO_MAX_SESSIONS", "2"))
MAX_MINUTES = int(os.environ.get("DEMO_MAX_MINUTES", "20"))
MEMORY_MB = int(os.environ.get("DEMO_MEMORY_MB", "1536"))
SWAP_MB = int(os.environ.get("DEMO_SWAP_MB", "512"))   # headroom past MEMORY_MB before a kill
CPUS = float(os.environ.get("DEMO_CPUS", "1.0"))
DEMO_CENTER = os.environ.get("DEMO_CENTER", "")
PORT = int(os.environ.get("PORT", "8080"))

LABEL = "storm.demo"
PREFIX = "storm-demo-"
SID_RE = re.compile(r"^[0-9a-f]{16}$")
INDEX = (Path(__file__).with_name("index.html")).read_bytes()

log = logging.getLogger("demo")
_start_lock = threading.Lock()


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path="/var/run/docker.sock"):
        super().__init__("localhost", timeout=30)
        self._path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self._path)


def docker(method: str, path: str, body=None):
    """One Docker Engine API call; returns (status, decoded JSON or None)."""
    conn = _UnixConnection()
    try:
        payload = json.dumps(body).encode() if body is not None else None
        conn.request(method, path, body=payload, headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        raw = resp.read()
        return resp.status, (json.loads(raw) if raw else None)
    finally:
        conn.close()


def sessions() -> list[dict]:
    filters = urllib.parse.quote(json.dumps({"label": [LABEL]}))
    status, found = docker("GET", f"/containers/json?filters={filters}")
    return found if status == 200 else []


def start_session(client_ip: str) -> tuple[int, dict]:
    with _start_lock:
        running = sessions()
        mine = [c for c in running if c["Labels"].get(f"{LABEL}.ip") == client_ip]
        for c in mine:                     # one session per visitor: a new one replaces it
            docker("DELETE", f"/containers/{c['Id']}?force=true")
        if len(running) - len(mine) >= MAX_SESSIONS:
            return 429, {"error": "full", "max": MAX_SESSIONS}
        sid = secrets.token_hex(8)
        env = [f"DEMO_CENTER={DEMO_CENTER}"] if DEMO_CENTER else []
        spec = {
            "Image": IMAGE,
            "Env": env,
            "Labels": {LABEL: "1", f"{LABEL}.ip": client_ip},
            "HostConfig": {
                "NetworkMode": NETWORK,
                "AutoRemove": True,
                "Init": True,
                "Memory": MEMORY_MB * 1024 * 1024,
                "MemorySwap": (MEMORY_MB + SWAP_MB) * 1024 * 1024,
                "NanoCpus": int(CPUS * 1e9),
                "PidsLimit": 1024,
                "CapDrop": ["ALL"],
                "SecurityOpt": ["no-new-privileges"],
                "ShmSize": 256 * 1024 * 1024,
            },
        }
        status, made = docker("POST", f"/containers/create?name={PREFIX}{sid}", spec)
        if status != 201:
            log.error("create failed: %s %s", status, made)
            return 500, {"error": "could not start a session"}
        status, _ = docker("POST", f"/containers/{made['Id']}/start")
        if status not in (204, 304):
            log.error("start failed: %s", status)
            return 500, {"error": "could not start a session"}
        log.info("started %s for %s", sid, client_ip)
        return 200, {"sid": sid, "minutes": MAX_MINUTES}


def ready(sid: str) -> bool:
    try:
        with socket.create_connection((PREFIX + sid, 14500), timeout=1):
            return True
    except OSError:
        return False


def reaper() -> None:
    """Remove sessions past MAX_MINUTES (they end on their own when the tab closes)."""
    while True:
        cutoff = time.time() - MAX_MINUTES * 60
        for c in sessions():
            if c["Created"] < cutoff:
                log.info("time's up for %s", c["Names"][0])
                docker("DELETE", f"/containers/{c['Id']}?force=true")
        time.sleep(30)


class Handler(BaseHTTPRequestHandler):
    def _send(self, status: int, body: bytes, kind="application/json"):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, data: dict):
        self._send(status, json.dumps(data).encode())

    def _client_ip(self) -> str:
        # Caddy puts the visitor's address first
        forwarded = self.headers.get("X-Forwarded-For", "")
        return forwarded.split(",")[0].strip() or self.client_address[0]

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            self._send(200, INDEX, "text/html; charset=utf-8")
        elif self.path == "/api/status":
            self._json(200, {"active": len(sessions()), "max": MAX_SESSIONS, "minutes": MAX_MINUTES})
        elif self.path.startswith("/api/ready/"):
            sid = self.path.rsplit("/", 1)[-1]
            self._json(200, {"ready": bool(SID_RE.match(sid)) and ready(sid)})
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self):
        if self.path != "/api/start":
            return self._json(404, {"error": "not found"})
        self._json(*start_session(self._client_ip()))

    def log_message(self, fmt, *args):
        log.debug(fmt, *args)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    threading.Thread(target=reaper, daemon=True).start()
    log.info("demo manager on :%d (image %s, network %s, max %d sessions, %d min)",
             PORT, IMAGE, NETWORK, MAX_SESSIONS, MAX_MINUTES)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
