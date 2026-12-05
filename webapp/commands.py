"""POST /cmd (D3): the browser's side of the conversation.

The body is ``{"cmd": name, "args": {...}}``. ``name`` must have been
registered: the registry is the allow list, so a browser can run what the app
chose to offer and nothing else. The answer is ``{"ok": true, "result": ...}``
or ``{"ok": false, "error": text}``. The server to the browser stays the event
stream.
"""
import json
import logging
from typing import Callable

log = logging.getLogger(__name__)


class CommandError(Exception):
    """A command refused its arguments. The text goes back to the page."""


class Commands:
    def __init__(self):
        self._table: dict[str, Callable[..., object]] = {}

    def register(self, name: str, fn: Callable[..., object]) -> None:
        """``fn(**args)``; what it returns (JSON) is the result."""
        if name in self._table:
            raise ValueError(f"command {name!r} is registered twice")
        self._table[name] = fn

    def names(self) -> list[str]:
        return sorted(self._table)

    def run(self, name: str, args: dict):
        try:
            fn = self._table[name]
        except KeyError:
            raise CommandError(f"unknown command {name!r}") from None
        try:
            return fn(**args)
        except TypeError as error:
            raise CommandError(f"{name}: bad arguments ({error})") from None

    def handle(self, body: bytes) -> tuple[int, bytes]:
        """The status and JSON answer for a request body."""
        def reply(status, **fields):
            return status, json.dumps(fields, separators=(",", ":")).encode()
        try:
            message = json.loads(body)
            name, args = message["cmd"], message.get("args", {})
            if not isinstance(name, str) or not isinstance(args, dict):
                raise TypeError
        except (ValueError, KeyError, TypeError):
            return reply(400, ok=False, error='a command is {"cmd": name, "args": {...}}')
        try:
            return reply(200, ok=True, result=self.run(name, args))
        except CommandError as error:
            return reply(400, ok=False, error=str(error))
        except Exception:
            log.exception("command %s failed", name)
            return reply(500, ok=False, error=f"{name} failed; see STORM's log")
