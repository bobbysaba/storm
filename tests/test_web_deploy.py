"""What a public, proxied viewer relies on."""
import http.client
import re
import socket
import threading
import time

import pytest

from web import server
from web.hub import Hub

BASE = "https://example.org/demo/storm"


@pytest.fixture
def serve():
    started = []

    def start(**kwargs):
        srv = server.make_server(Hub(), "127.0.0.1", 0, BASE, **kwargs)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        started.append(srv)
        return srv.server_address[1]
    yield start
    for srv in started:
        srv.shutdown()
        srv.server_close()


def _get(port, path, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request("GET", path, headers=headers or {})
    resp = conn.getresponse()
    resp.read()
    conn.close()
    return resp


@pytest.mark.parametrize("header", [b"Content-Length: 40", b"Transfer-Encoding: chunked"])
def test_a_request_with_a_body_gets_one_answer_and_a_closed_connection(serve, header):
    port = serve()
    hidden = b"GET /favicon.ico HTTP/1.1\r\nHost: x\r\n\r\n"
    with socket.create_connection(("127.0.0.1", port), timeout=5) as conn:
        conn.sendall(b"GET /healthz HTTP/1.1\r\nHost: x\r\n" + header + b"\r\n\r\n" + hidden)
        got = b""
        try:
            while data := conn.recv(65536):
                got += data
        except ConnectionResetError:
            pass
    assert got.count(b"HTTP/1.1") <= 1 and b"204" not in got


def test_assets_named_by_their_content_are_kept(serve):
    port = serve()
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request("GET", "/")
    page = conn.getresponse().read().decode()
    conn.close()
    urls = re.findall(re.escape(BASE) + r'(/(?:static|web)/[\w.-]+\.(?:js|css)(?:\?v=\w+)?)"', page)
    assert "/static/maplibre-gl.js" in {u.split("?")[0] for u in urls}
    assert all("?v=" in u for u in urls)
    for url in urls:
        assert "immutable" in _get(port, url).getheader("Cache-Control")
        # another version's name must not be kept under this one's content
        assert "immutable" not in _get(port, url.split("?")[0] + "?v=old").getheader("Cache-Control")


def test_the_page_says_it_is_loading_before_its_scripts_arrive():
    plain = server.build_page(BASE).decode()
    page = server.say_loading_first(plain)
    head, body = page.split("</head>")
    assert "<script" not in head
    assert body.index('id="sv-loading"') < body.index("<script")
    scripts = lambda text: re.findall(r"<script\b[^>]*>.*?</script>", text, re.DOTALL)
    assert scripts(page) == scripts(plain)          # all of them, in the same order


def test_one_address_can_hold_only_so_many_pages_open(serve):
    port = serve(max_per_address=2)

    def listen(address):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        # a visitor can send its own X-Forwarded-For; the proxy's entry is last
        conn.request("GET", "/events", headers={"X-Forwarded-For": f"10.9.9.{len(open_)}, {address}"})
        resp = conn.getresponse()
        open_.append((conn, resp))
        return resp.status

    open_ = []
    assert [listen("192.0.2.1"), listen("192.0.2.1"), listen("192.0.2.1")] == [200, 200, 503]
    assert listen("192.0.2.2") == 200
    for conn, resp in open_:
        resp.close()
        conn.close()
