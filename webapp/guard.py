"""Who may talk to the server (D4).

The server listens on 127.0.0.1 only, but any page open in the person's browser
can send requests there, so it checks three things:

* ``Host`` is this server's own address (a rebound DNS name isn't).
* A request with an ``Origin`` has this server's.
* Everything but the page's public assets carries the token: the launcher opens
  ``/?token=...``, the server turns that into a cookie and a plain address, and
  a command also sends the token in a header (a cookie alone would ride along
  on a request from a page on another port of the same host).
"""
import hmac
import secrets
from dataclasses import dataclass
from http.cookies import SimpleCookie

# shipped files and the health check: nothing in them belongs to the person
_OPEN = ("/static/", "/web/", "/app/", "/healthz", "/favicon.ico")
HEADER = "X-Storm-Token"


@dataclass(frozen=True)
class Verdict:
    """Not "go ahead": a refusal (``status``, ``text``), or the token's first
    visit, which has a ``cookie`` to set and no status."""
    status: int = 0
    text: str = ""
    cookie: str = ""


class Guard:
    def __init__(self, token: str | None = None):
        self.token = token or secrets.token_urlsafe(32)
        self.host = ""
        self.origin = ""
        self.cookie_name = "storm_token"

    def bind(self, host: str, port: int) -> None:
        """Say where the server listens. The cookie is named by the port: a
        cookie is shared by every port of a host."""
        self.host = f"{host}:{port}"
        self.origin = f"http://{self.host}"
        self.cookie_name = f"storm_token_{port}"

    def _same(self, given: str) -> bool:
        return bool(given) and hmac.compare_digest(given.encode(), self.token.encode())

    def _cookie(self, headers) -> str:
        jar = SimpleCookie()
        try:
            jar.load(headers.get("Cookie", ""))
        except Exception:
            return ""
        morsel = jar.get(self.cookie_name)
        return morsel.value if morsel else ""

    def check(self, method: str, path: str, headers, query) -> Verdict | None:
        """None to go ahead. ``query(name)`` gives a query value or ''."""
        if headers.get("Host", "") != self.host:
            return Verdict(403, "wrong host")
        origin = headers.get("Origin")
        if origin is not None and origin != self.origin:
            return Verdict(403, "wrong origin")
        if method == "POST":
            # a command or studio binary upload is sent by the page with its token
            if headers.get("Sec-Fetch-Site", "same-origin") not in ("same-origin", "none"):
                return Verdict(403, "wrong origin")
            ctype = headers.get("Content-Type", "").lower()
            if path == "/studio/upload":
                if not ctype.startswith("application/octet-stream"):
                    return Verdict(415, "uploads are binary")
            elif not ctype.startswith("application/json"):
                return Verdict(415, "commands are JSON")
            return None if self._same(headers.get(HEADER, "")) else Verdict(403, "no token")
        if path.startswith(_OPEN):
            return None
        if self._same(self._cookie(headers)):
            return None
        if path in ("/", "/index.html") and self._same(query("token")):
            cookie = (f"{self.cookie_name}={self.token}; Path=/; HttpOnly; SameSite=Strict; "
                      "Max-Age=31536000")
            return Verdict(cookie=cookie)
        return Verdict(403, "Open STORM from its icon: this address needs the link it made.")
