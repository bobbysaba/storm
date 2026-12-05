"""core/timers.py: the Qt-free repeating timer and one-shot delay."""
import threading
import time

from core.timers import RepeatingTimer, call_later


def _wait(predicate, seconds=2.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end and not predicate():
        time.sleep(0.01)
    return predicate()


def test_repeats_until_stopped():
    ticks = []
    timer = RepeatingTimer(lambda: ticks.append(1), 20)
    timer.start()
    assert _wait(lambda: len(ticks) >= 3)
    timer.stop()
    settled = len(ticks)
    time.sleep(0.1)
    assert len(ticks) <= settled + 1 and not timer.active


def test_start_on_a_running_timer_keeps_one_thread():
    ticks = []
    timer = RepeatingTimer(lambda: ticks.append(threading.get_ident()), 20)
    timer.start()
    timer.start()
    assert _wait(lambda: len(ticks) >= 3)
    timer.stop()
    assert len(set(ticks)) == 1


def test_a_failing_callback_does_not_stop_the_timer():
    calls = []

    def callback():
        calls.append(1)
        raise RuntimeError("boom")

    timer = RepeatingTimer(callback, 20)
    timer.start()
    assert _wait(lambda: len(calls) >= 3)
    timer.stop()


def test_call_later_runs_once_off_the_calling_thread():
    seen = []
    call_later(0.02, lambda: seen.append(threading.current_thread() is threading.main_thread()))
    assert _wait(lambda: seen)
    time.sleep(0.1)
    assert seen == [False]
