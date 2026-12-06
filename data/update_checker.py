
from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import threading

# Suppress console windows on Windows for all subprocess calls
_HIDE_WINDOW = {"creationflags": 0x08000000} if sys.platform == "win32" else {}

from core.events import Event


class UpdateChecker:
    """Runs git fetch / pull on daemon threads and reports results as events.

    Events:
        check_done(int):         commits behind the tracked branch (origin/main normally).
                                 -1 = network/git error
                                 -2 = dev build (dirty working tree or local commits)
        pull_done(bool, bool):   (success, deps_changed)
    """

    EVENTS = ("check_done", "pull_done")

    def __init__(self):
        self.check_done = Event()
        self.pull_done = Event()
        self._root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def start_check(self):
        threading.Thread(target=self._do_check, daemon=True).start()

    def start_pull(self):
        threading.Thread(target=self._do_pull, daemon=True).start()

    def _do_check(self):
        git_dir = os.path.join(self._root, ".git")
        if not os.path.isdir(git_dir):
            self.check_done.emit(-3)   # not a git install — zip download
            return
        try:
            # a field laptop's slow link needed more than 10 s; this runs in
            # the background, so waiting longer costs nothing
            subprocess.run(
                ["git", "fetch", "--quiet"],
                cwd=self._root, timeout=30,
                capture_output=True, check=True, **_HIDE_WINDOW,
            )
            # compare with the branch this checkout tracks (origin/main for a
            # normal install; a test branch for field testing), else main
            tracked = subprocess.run(
                ["git", "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"],
                cwd=self._root, timeout=5, capture_output=True, text=True, **_HIDE_WINDOW,
            ).stdout.strip() or "origin/main"
            dirty = subprocess.run(
                ["git", "status", "--porcelain"],
                cwd=self._root, timeout=5,
                capture_output=True, text=True, check=True, **_HIDE_WINDOW,
            ).stdout.strip()
            ahead = subprocess.run(
                ["git", "rev-list", f"{tracked}..HEAD", "--count"],
                cwd=self._root, timeout=5,
                capture_output=True, text=True, check=True, **_HIDE_WINDOW,
            ).stdout.strip()
            if dirty or int(ahead) > 0:
                self.check_done.emit(-2)   # dev build — don't offer update
                return
            r = subprocess.run(
                ["git", "rev-list", f"HEAD..{tracked}", "--count"],
                cwd=self._root, timeout=5,
                capture_output=True, text=True, check=True, **_HIDE_WINDOW,
            )
            self.check_done.emit(int(r.stdout.strip()))
        except Exception:
            self.check_done.emit(-1)

    def _env_hash(self) -> str:
        fname = "storm.yml"
        path  = os.path.join(self._root, "envs", fname)
        try:
            with open(path, "rb") as f:
                return hashlib.sha256(f.read()).hexdigest()
        except Exception:
            return ""

    def _do_pull(self):
        try:
            hash_before = self._env_hash()
            subprocess.run(
                ["git", "pull"],
                cwd=self._root, timeout=30,
                capture_output=True, check=True, **_HIDE_WINDOW,
            )
            hash_after  = self._env_hash()
            deps_changed = bool(hash_before) and hash_before != hash_after
            self.pull_done.emit(True, deps_changed)
        except Exception:
            self.pull_done.emit(False, False)
