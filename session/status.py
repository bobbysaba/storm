"""Status indicators: the internet check, GPS fix age, the broker connection
and the update check.

``StatusSession`` decides what each indicator says and how it should look
(``level`` is a status pill level: ok, warn, error, off, accent, muted,
deps) and says so as events. Where the pill is, and how it is drawn,
is the front end's job.
"""
import logging
import socket
import threading
import time
from typing import Callable

from core.events import Event
from core.timers import RepeatingTimer, call_later
from data.endpoints import DOCS_URL

log = logging.getLogger(__name__)

NET_CHECK_MS = 30_000
GPS_CHECK_MS = 5_000
UPDATE_CHECK_MS = 10 * 60 * 1000
RESTART_DELAY_S = 0.6
GPS_STALE_S = 5
GPS_LOST_S = 30
SLOW_CONNECT_S = 1.0

DEPS_COMMAND = "conda env update -f envs/storm.yml --prune"

# the update checker's check_done codes besides "this many commits behind"
UPDATE_ERROR = -1
UPDATE_DEV_BUILD = -2

NET_STATUS = {
    "ok": ("● NET OK", "ok"),
    "slow": ("● NET SLOW", "warn"),
}
NET_NONE = ("● NO INTERNET", "error")

BROKER_DISCONNECT_REASONS = {
    -1: "setup error (cert/key/path)",
    7: "connection lost",
    128: "connection dropped (the broker restarted or the network went away; retrying)",
    129: "malformed packet",
    130: "protocol error",
    131: "implementation-specific error",
    132: "unsupported protocol version",
    133: "client ID invalid",
    134: "bad username/password",
    135: "not authorized (wrong login, or it may not use these topics)",
    136: "server unavailable",
    137: "server busy",
    138: "banned",
    140: "bad auth method",
    149: "packet too large",
    151: "quota exceeded",
    153: "payload format invalid",
}


# tried in turn; HTTPS first, since some networks block outside DNS servers
NET_PROBES = (("1.1.1.1", 443), ("8.8.8.8", 443), ("1.1.1.1", 53))


def probe_network(connect=socket.create_connection, clock=time.monotonic) -> str:
    """"ok", "slow" or "none": a TCP connection to the first of NET_PROBES
    that answers."""
    for address in NET_PROBES:
        try:
            t0 = clock()
            connect(address, timeout=2).close()
        except OSError:
            continue
        return "slow" if clock() - t0 > SLOW_CONNECT_S else "ok"
    return "none"


def gps_status(last_obs: float, now: float) -> tuple[str, str]:
    """(text, level) from the monotonic time of this vehicle's last fix
    (0 for none yet)."""
    age = now - last_obs
    if last_obs == 0.0 or age > GPS_LOST_S:
        return "● NO GPS FIX", "error"
    if age > GPS_STALE_S:
        return "● GPS STALE", "warn"
    return "● GPS OK", "ok"


class StatusSession:
    """
    Events (any thread: the timer's, a check's, or the caller's):
      net(state, text, level): the internet check finished (state is "ok",
          "slow" or "none")
      gps(text, level): the GPS fix indicator
      broker(text, level, tooltip): the broker indicator; ``tooltip`` None
          leaves the current one
      message(text): the status line
      update(text, level, enabled, visible): the update indicator; ``text``
          and ``enabled`` None leave it as it is
      restart(): the update is installed, restart STORM now
    """

    EVENTS = ("net", "gps", "broker", "message", "update", "restart")

    def __init__(self, checker=None, probe: Callable[[], str] = probe_network,
                 schedule: Callable[[float, Callable], object] = call_later,
                 clock: Callable[[], float] = time.monotonic,
                 current_message: Callable[[], str] = lambda: ""):
        """``checker`` is the update checker (``data.update_checker.UpdateChecker``),
        None to skip the update indicator. ``current_message()`` is the status
        line's text, so a broker message is cleared only if it is still there."""
        for name in self.EVENTS:
            setattr(self, name, Event())
        self._probe = probe
        self._schedule = schedule
        self._clock = clock
        self._current_message = current_message
        self._net_timer = RepeatingTimer(self.check_net, NET_CHECK_MS)
        self._gps_timer = RepeatingTimer(self.check_gps, GPS_CHECK_MS)
        self._update_timer = RepeatingTimer(self.check_update, UPDATE_CHECK_MS)
        self._checker = checker
        self.net_state = "ok"
        self.broker_connected = False
        self.last_local_obs = 0.0
        if checker is not None:
            checker.check_done.connect(self._check_done)
            checker.pull_done.connect(self._pull_done)

    def start_net_check(self) -> None:
        """Check now, then every 30 s."""
        self.check_net()
        self._net_timer.start()

    def start_gps_check(self) -> None:
        """Show the fix now, then re-evaluate every 5 s."""
        self.check_gps()
        self._gps_timer.start()

    def stop_gps_check(self) -> None:
        """Stop re-evaluating GPS fix age and clear the last fix timestamp."""
        self._gps_timer.stop()
        self.last_local_obs = 0.0

    def start_update_check(self) -> None:
        """Check now, then every 10 min."""
        if self._checker is None:
            return
        self.check_update()
        self._update_timer.start()

    def stop(self) -> None:
        self._net_timer.stop()
        self._gps_timer.stop()
        self._update_timer.stop()

    # internet

    def check_net(self) -> None:
        threading.Thread(target=self._check_net, daemon=True, name="net-check").start()

    def _check_net(self) -> None:
        self.receive_net(self._probe())

    def receive_net(self, state: str) -> None:
        self.net_state = state
        text, level = NET_STATUS.get(state, NET_NONE)
        self.net.emit(state, text, level)

    @property
    def online(self) -> bool:
        return self.net_state != "none"

    # GPS

    def local_obs(self) -> None:
        """This vehicle's own observation arrived."""
        self.last_local_obs = self._clock()

    def check_gps(self) -> None:
        self.gps.emit(*gps_status(self.last_local_obs, self._clock()))

    # broker

    def broker_unconfigured(self) -> None:
        self.broker.emit("● NO BROKER", "off",
                         "No [mqtt] host in storm.toml: no live vehicles, "
                         f"annotations or drawings. See {DOCS_URL}ref/configuration/.")

    def broker_up(self) -> None:
        self.broker_connected = True
        self.broker.emit("● MQTT OK", "ok", None)
        if self._current_message().startswith("MQTT:"):
            self.message.emit("")

    def broker_failed(self, reason: str) -> None:
        """The broker couldn't be reached or TLS failed (STORM keeps retrying)."""
        self.broker_connected = False
        self.broker.emit("● MQTT OFFLINE", "error",
                         f"Can't connect to the broker: {reason}. "
                         f"STORM keeps trying; {DOCS_URL}team/broker/ has fixes.")
        self.message.emit(f"MQTT: offline: {reason}")

    def broker_refused(self, topic: str, reason: str, topic_root: str) -> None:
        """Connected, but the login may not read these topics: without this the
        map just stays empty."""
        self.message.emit(
            f"MQTT: the broker won't send {topic} ({reason.lower()}): this login may not use "
            f"topic_root \"{topic_root}\"; check topic_root and the broker's access list")

    def broker_down(self, code: int) -> None:
        self.broker_connected = False
        self.broker.emit("● MQTT OFFLINE", "error", None)
        reason = BROKER_DISCONNECT_REASONS.get(code, "connection/auth error")
        self.message.emit(f"MQTT: offline ({code}) {reason}")

    # updates

    def check_update(self) -> None:
        if self._checker is not None:
            self._checker.start_check()

    def request_update(self) -> None:
        """The indicator was clicked: pull the update."""
        self.update.emit("↑ UPDATING...", "muted", False, True)
        self._checker.start_pull()

    def _check_done(self, commits_behind: int) -> None:
        if commits_behind > 0:
            self.update.emit("↑ UPDATE AVAILABLE", "accent", True, True)
        elif commits_behind == UPDATE_DEV_BUILD:
            self.update.emit("DEV BUILD", "off", False, True)
        else:
            # error or current: stay silent
            self.update.emit(None, None, None, False)

    def _pull_done(self, success: bool, deps_changed: bool) -> None:
        if success and deps_changed:
            # can't restart safely if the conda env changed: tell the user
            self.update.emit(f"↑ DEPS CHANGED — RUN: {DEPS_COMMAND}  THEN RESTART",
                             "deps", False, True)
        elif success:
            self.update.emit("↑ RESTARTING...", "ok", None, True)
            self._schedule(RESTART_DELAY_S, self.restart.emit)
        else:
            self.update.emit("↑ UPDATE FAILED — RETRY", "error", True, True)
