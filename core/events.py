"""Plain-Python stand-in for a Qt signal, for code that must run without Qt."""
import logging

log = logging.getLogger(__name__)


class Event:
    """Listeners run in the thread that emits. One that raises is logged and
    doesn't stop the others."""

    def __init__(self):
        self._listeners = ()

    def connect(self, listener) -> None:
        self._listeners += (listener,)

    def disconnect(self, listener) -> None:
        self._listeners = tuple(l for l in self._listeners if l != listener)

    def emit(self, *args) -> None:
        for listener in self._listeners:
            try:
                listener(*args)
            except Exception:
                log.exception("Event listener failed")
