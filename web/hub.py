"""What the server tells browsers: map calls, and the latest of each, kept for
whoever connects next.

A message is one call of a ``storm*`` function in the map page, ``{"fn": name,
"args": [...]}``, as JSON. Never script text: the page only runs the names it
allows (web/static/viewer.js), so data from a feed or the broker can't run code.
"""
import json
import queue
import threading
from contextlib import contextmanager

RESET = json.dumps({"reset": True})


class Client:
    """One browser's queue of messages. Full means it isn't keeping up."""

    def __init__(self, size: int):
        self.messages: queue.Queue = queue.Queue(maxsize=size)
        self.dropped = False


class Hub:
    def __init__(self, max_clients: int = 500, queue_size: int = 256):
        self._lock = threading.Lock()
        self._clients: set[Client] = set()
        self._state: dict[str, str] = {}        # key -> the message that sets it
        self._max_clients = max_clients
        self._queue_size = queue_size
        self._held = False                      # inside rebuild()

    @property
    def client_count(self) -> int:
        return len(self._clients)

    @staticmethod
    def message(fn: str, args: list) -> str:
        return json.dumps({"fn": fn, "args": args}, separators=(",", ":"))

    def publish(self, fn: str, args: list, key: str | None = None) -> None:
        """Send a call to every browser. With a key, it is also what a browser
        that connects later is sent for that key, until the key is replaced or
        dropped."""
        msg = self.message(fn, args)
        with self._lock:
            if key is not None:
                self._state[key] = msg
            self._send_locked(msg)

    def status(self, name: str, value, key: str | None = None) -> None:
        """Tell every browser, now and when it connects, something that isn't a
        call on the page: {name: value}. The latest for a key replaces it."""
        msg = json.dumps({name: value}, separators=(",", ":"))
        with self._lock:
            self._state[key or f"status:{name}"] = msg
            self._send_locked(msg)

    def notify(self, name: str, value) -> None:
        """Send a status to connected browsers without retaining it for replay."""
        msg = json.dumps({name: value}, separators=(",", ":"))
        with self._lock:
            self._send_locked(msg)

    def forget(self, key: str) -> None:
        """Stop sending a key to browsers that connect from now on."""
        with self._lock:
            self._state.pop(key, None)

    def drop(self, key: str, fn: str, args: list) -> None:
        """Forget a key, and send the call that takes it off the map."""
        with self._lock:
            if self._state.pop(key, None) is not None:
                self._send_locked(self.message(fn, args))

    @contextmanager
    def rebuild(self):
        """Replace the whole picture: what is published inside starts from
        nothing and isn't sent as it goes. Every browser then gets what a new
        one would, a reset and the state."""
        with self._lock:
            self._held = True
            self._state.clear()
        try:
            yield
        finally:
            with self._lock:
                self._held = False
                for client in self._clients:
                    # what it hasn't read yet describes the old picture
                    with client.messages.mutex:
                        client.messages.queue.clear()
                        client.messages.maxsize = self._queue_size + len(self._state) + 1
                    for msg in (RESET, *self._state.values()):
                        client.messages.put_nowait(msg)

    def connect(self) -> Client | None:
        """A new browser, sent a reset and then the current state; None if the
        server is full."""
        with self._lock:
            if len(self._clients) >= self._max_clients:
                return None
            client = Client(self._queue_size + len(self._state) + 1)
            client.messages.put_nowait(RESET)
            for msg in self._state.values():
                client.messages.put_nowait(msg)
            self._clients.add(client)
            return client

    def disconnect(self, client: Client) -> None:
        with self._lock:
            self._clients.discard(client)

    def _send_locked(self, msg: str) -> None:
        if self._held:
            return
        for client in list(self._clients):
            try:
                client.messages.put_nowait(msg)
            except queue.Full:
                client.dropped = True
                self._clients.discard(client)


class SessionPublisher:
    """Publish to the shared stream while the owning runtime is active."""

    def __init__(self, hub: Hub):
        self._hub = hub
        self._lock = threading.Lock()
        self._closed = False

    def close(self) -> None:
        with self._lock:
            self._closed = True

    def publish(self, fn: str, args: list, key: str | None = None) -> None:
        with self._lock:
            if not self._closed:
                self._hub.publish(fn, args, key)

    def status(self, name: str, value, key: str | None = None) -> None:
        with self._lock:
            if not self._closed:
                self._hub.status(name, value, key)

    def notify(self, name: str, value) -> None:
        with self._lock:
            if not self._closed:
                self._hub.notify(name, value)

    def drop(self, key: str, fn: str, args: list) -> None:
        with self._lock:
            if not self._closed:
                self._hub.drop(key, fn, args)
