"""StatusSession: what each indicator says for the internet, GPS, broker and update states."""
import threading

from core.events import Event
from session.status import StatusSession, gps_status, probe_network


class FakeChecker:
    def __init__(self):
        self.check_done = Event()
        self.pull_done = Event()
        self.checks = 0
        self.pulls = 0

    def start_check(self):
        self.checks += 1

    def start_pull(self):
        self.pulls += 1


def make(message="", checker=None, now=100.0, probe=lambda: "ok"):
    scheduled = []
    clock = [now]
    session = StatusSession(checker=checker, probe=probe,
                            schedule=lambda delay, fn: scheduled.append((delay, fn)),
                            clock=lambda: clock[0], current_message=lambda: message)
    got = []
    for name in StatusSession.EVENTS:
        getattr(session, name).connect(lambda *a, _n=name: got.append((_n, *a)))
    return session, got, scheduled, clock


def test_probe_network_states():
    class Sock:
        def close(self):
            pass

    ticks = iter([0.0, 0.2])
    assert probe_network(lambda *a, **k: Sock(), clock=lambda: next(ticks)) == "ok"
    ticks = iter([0.0, 1.5])
    assert probe_network(lambda *a, **k: Sock(), clock=lambda: next(ticks)) == "slow"

    def refuse(*a, **k):
        raise OSError

    assert probe_network(refuse) == "none"

    # a network that blocks outside DNS but not HTTPS is still online
    tried = []

    def only_dns_blocked(address, **k):
        tried.append(address)
        if address[1] == 53:
            raise OSError
        return Sock()

    assert probe_network(only_dns_blocked) == "ok" and tried[0][1] == 443


def test_net_check_reports_on_its_own_thread():
    done = threading.Event()
    session, got, _, _ = make(probe=lambda: "slow")
    session.net.connect(lambda *a: done.set())
    session.check_net()
    assert done.wait(2)
    assert got == [("net", "slow", "● NET SLOW", "warn")]
    assert session.online


def test_no_internet_is_offline():
    session, got, _, _ = make()
    session.receive_net("none")
    assert got == [("net", "none", "● NO INTERNET", "error")]
    assert not session.online


def test_gps_ages_from_ok_to_stale_to_lost():
    assert gps_status(0.0, 50.0) == ("● NO GPS FIX", "error")
    assert gps_status(98.0, 100.0) == ("● GPS OK", "ok")
    assert gps_status(90.0, 100.0) == ("● GPS STALE", "warn")
    assert gps_status(60.0, 100.0) == ("● NO GPS FIX", "error")


def test_gps_follows_the_local_observation():
    session, got, _, clock = make(now=100.0)
    session.check_gps()
    session.local_obs()
    session.check_gps()
    clock[0] = 110.0
    session.check_gps()
    assert [g[1] for g in got] == ["● NO GPS FIX", "● GPS OK", "● GPS STALE"]


def test_broker_connect_clears_its_own_message_only():
    session, got, _, _ = make(message="MQTT: offline: timed out")
    session.broker_up()
    assert got == [("broker", "● MQTT OK", "ok", None), ("message", "")]
    assert session.broker_connected

    session, got, _, _ = make(message="Map: online tiles")
    session.broker_up()
    assert got == [("broker", "● MQTT OK", "ok", None)]


def test_broker_failure_and_drop():
    session, got, _, _ = make()
    session.broker_failed("timed out")
    assert got[0][:3] == ("broker", "● MQTT OFFLINE", "error")
    assert "timed out" in got[0][3]
    assert got[1] == ("message", "MQTT: offline: timed out")
    got.clear()
    session.broker_down(135)
    assert got[0] == ("broker", "● MQTT OFFLINE", "error", None)
    assert got[1][1].startswith("MQTT: offline (135) not authorized")
    assert not session.broker_connected
    got.clear()
    session.broker_down(999)
    assert got[1] == ("message", "MQTT: offline (999) connection/auth error")


def test_broker_refused_names_the_topic_root():
    session, got, _, _ = make()
    session.broker_refused("storm/#", "Not authorized", "storm")
    (name, text), = got
    assert name == "message"
    assert "storm/#" in text and "not authorized" in text and 'topic_root "storm"' in text


def test_no_broker_configured():
    session, got, _, _ = make()
    session.broker_unconfigured()
    assert got[0][:3] == ("broker", "● NO BROKER", "off")
    assert "[mqtt] host" in got[0][3]


def test_update_available_then_clicked():
    checker = FakeChecker()
    session, got, _, _ = make(checker=checker)
    checker.check_done.emit(3)
    session.request_update()
    assert got == [("update", "↑ UPDATE AVAILABLE", "accent", True, True),
                   ("update", "↑ UPDATING...", "muted", False, True)]
    assert checker.pulls == 1


def test_update_dev_build_error_and_current():
    checker = FakeChecker()
    session, got, _, _ = make(checker=checker)
    checker.check_done.emit(-2)
    checker.check_done.emit(-1)
    checker.check_done.emit(0)
    assert got == [("update", "DEV BUILD", "off", False, True),
                   ("update", None, None, None, False),
                   ("update", None, None, None, False)]


def test_update_pulled_restarts_after_a_moment():
    checker = FakeChecker()
    session, got, scheduled, _ = make(checker=checker)
    checker.pull_done.emit(True, False)
    assert got == [("update", "↑ RESTARTING...", "ok", None, True)]
    (delay, fn), = scheduled
    assert delay == 0.6
    fn()
    assert got[-1] == ("restart",)


def test_update_pulled_with_new_dependencies_does_not_restart():
    checker = FakeChecker()
    session, got, scheduled, _ = make(checker=checker)
    checker.pull_done.emit(True, True)
    (_, text, level, enabled, visible), = got
    assert "conda env update" in text and level == "deps" and not enabled and visible
    assert scheduled == []


def test_update_failed_can_be_retried():
    checker = FakeChecker()
    session, got, _, _ = make(checker=checker)
    checker.pull_done.emit(False, False)
    assert got == [("update", "↑ UPDATE FAILED — RETRY", "error", True, True)]


def test_without_a_checker_there_is_no_update_check():
    session, got, _, _ = make()
    session.start_update_check()
    session.check_update()
    assert got == []
