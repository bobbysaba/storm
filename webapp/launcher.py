"""Starting STORM's server, or finding the one that is already running (D5, D6).

One server per person: ``storm.lock`` in the settings folder is held for as long
as it runs, and ``server.json`` beside it says where (port, token, pid). The
first launch takes the lock, starts the server on a port the OS picks and opens
a tab in the default browser. A later launch finds the lock taken, reads
``server.json`` and opens another tab on that server.
"""
import json
import logging
import os
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

log = logging.getLogger(__name__)

LOCK = "storm.lock"
INSTANCE = "server.json"
GRACE_S = 120               # with no tab open, the server stops after this (D6)
FIND_S = 15                 # how long a launch waits for a starting server to say where it is


class InstanceLock:
    """An exclusive lock on a file, held until ``release`` or the process ends
    (the system drops it if the process dies, so there is no stale lock)."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._file = None

    def acquire(self) -> bool:
        file = open(self.path, "a+b")
        try:
            if sys.platform == "win32":
                import msvcrt
                file.seek(0)
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            file.close()
            return False
        self._file = file
        return True

    def release(self) -> None:
        file, self._file = self._file, None
        if file is None:
            return
        try:
            if sys.platform == "win32":
                import msvcrt
                file.seek(0)
                msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(file.fileno(), fcntl.LOCK_UN)
        finally:
            file.close()


def write_instance(folder: Path, port: int, token: str) -> None:
    """Say where the running server is. Only its owner may read the token."""
    path = Path(folder) / INSTANCE
    tmp = path.with_name(INSTANCE + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump({"pid": os.getpid(), "port": port, "token": token}, fh)
    os.replace(tmp, path)


def remove_instance(folder: Path) -> None:
    try:
        (Path(folder) / INSTANCE).unlink()
    except OSError:
        pass


def read_instance(folder: Path) -> dict | None:
    try:
        found = json.loads((Path(folder) / INSTANCE).read_text(encoding="utf-8"))
        return found if isinstance(found.get("port"), int) and isinstance(found.get("token"), str) else None
    except (OSError, ValueError, AttributeError):
        return None


def is_storm(port: int, pid: int | None = None) -> bool:
    """Is the server on ``port`` STORM's (and the process ``pid``, if known)?"""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=3) as reply:
            body = json.load(reply)
    except (OSError, ValueError, urllib.error.URLError):
        return False
    return isinstance(body, dict) and body.get("app") == "storm" and (pid is None or body.get("pid") == pid)


def tab_url(port: int, token: str) -> str:
    return f"http://127.0.0.1:{port}/?token={token}"


def open_tab(port: int, token: str, opener=webbrowser.open_new_tab) -> bool:
    return bool(opener(tab_url(port, token)))


def open_existing(folder: Path, opener=webbrowser.open_new_tab, wait_s: float = FIND_S) -> bool:
    """Open a tab on the server already running. A server that took the lock
    but hasn't said where yet gets ``wait_s`` to. False if there is none to
    reach."""
    deadline = time.monotonic() + wait_s
    while True:
        found = read_instance(folder)
        if found and is_storm(found["port"], found.get("pid")):
            return open_tab(found["port"], found["token"], opener)
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.25)


def watch(app, hub, server, grace_s: float = GRACE_S, keep_running=lambda: False,
          poll_s: float = 1.0) -> threading.Thread:
    """Stop the server when the page asks (QUIT), or ``grace_s`` after the last
    tab has gone, so a reload or a reopened tab finds it still there (D6).
    ``keep_running()`` true holds it up with no tab open: VEHICLE mode keeps
    publishing and stops only on QUIT."""
    def run():
        empty_since = time.monotonic()
        while not app.wait_quit(poll_s):
            if hub.client_count or keep_running():
                empty_since = time.monotonic()
            elif time.monotonic() - empty_since >= grace_s:
                log.info("no tab for %d s: stopping", grace_s)
                break
        server.shutdown()
    thread = threading.Thread(target=run, name="storm-watch", daemon=True)
    thread.start()
    return thread
