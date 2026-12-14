"""Order 038: the login is safe behind a public address. The gate, the https check and the pre-tunnel check run
anywhere; the cookie route test needs Flask (on the Mac)."""

import http.server
import importlib.util
import itertools
import threading
import time

import pytest

from frontend import login
from scripts import check_login_on

HAS_FLASK = importlib.util.find_spec("flask") is not None
needs_flask = pytest.mark.skipif(not HAS_FLASK, reason="Flask is not installed here")
PW = "made-up-test-password"


def test_parallel_wrong_tries_wait_one_after_another_and_a_right_password_still_logs_in():
    spans, record = [], threading.Lock()

    def sleep(seconds):                     # the real delays, run 100 times faster so the test is quick
        start = time.monotonic()
        time.sleep(seconds / 100)
        with record:
            spans.append((start, time.monotonic(), seconds))

    gate = login.Gate(PW, sleep=sleep)
    results = []
    threads = [threading.Thread(target=lambda: results.append(gate.check("wrong"))) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results == [False] * 5
    spans.sort()
    assert [s[2] for s in spans] == [1.0, 2.0, 3.0, 4.0, 5.0]        # the existing delays, no new numbers
    for (_, end, _), (start, _, _) in itertools.pairwise(spans):
        assert start >= end                                            # no two waits overlap
    assert gate.check(PW)                                              # right password logs in, count resets
    assert not gate.check("wrong") and spans[-1][2] == 1.0


def test_https_is_read_from_the_scheme_or_the_tunnel_header():
    assert login.came_over_https("https", None)
    assert login.came_over_https("http", "https")
    assert login.came_over_https("http", "HTTPS, http")
    assert not login.came_over_https("http", None)
    assert not login.came_over_https("http", "")
    assert not login.came_over_https("http", "http, https")


@needs_flask
def test_cookie_is_secure_through_the_tunnel_and_not_over_home_wifi():
    from frontend.demo_model import DemoClient
    from frontend.webapp import create_app
    from harness.agent import Harness
    app = create_app(Harness(client=DemoClient(delay=0)), password=PW, sleep=lambda _s: None)

    def cookie(headers):
        r = app.test_client().post("/login", data={"password": PW}, headers=headers)
        assert r.status_code == 302
        return next(h for h in r.headers.getlist("Set-Cookie") if h.startswith("session="))

    tunnel = cookie({"X-Forwarded-Proto": "https"})
    home = cookie({})
    assert "Secure" in tunnel and "HttpOnly" in tunnel and "SameSite=Strict" in tunnel
    assert "Secure" not in home and "HttpOnly" in home
    c = app.test_client()                                              # home Wi-Fi over http still logs in
    c.post("/login", data={"password": PW})
    assert c.get("/").status_code == 200


def _serve(handler_cls):
    server = http.server.HTTPServer(("127.0.0.1", 0), handler_cls)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


class _LoginOn(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/":
            self.send_response(302)
            self.send_header("Location", "/login")
            self.end_headers()
        elif self.path == "/login":
            body = b'<form><input name="password" type="password"></form>'
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(401)
            self.send_header("Content-Length", "0")
            self.end_headers()

    def log_message(self, *a):
        pass


class _LoginOff(_LoginOn):
    def do_GET(self):
        body = b"<h1>Harvest</h1>"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def test_pre_tunnel_check_passes_only_when_the_page_asks_for_a_login():
    on, on_url = _serve(_LoginOn)
    off, off_url = _serve(_LoginOff)
    try:
        assert check_login_on.check(on_url) is None
        assert "login is off" in check_login_on.check(off_url)
    finally:
        for s in (on, off):
            s.shutdown()
            s.server_close()
    port = on.server_address[1]                                        # now nothing listens there
    assert "nothing answered" in check_login_on.check(f"http://127.0.0.1:{port}")
    assert check_login_on.main(["--port", str(port)]) == 1


def test_home_screen_icon_manifest_and_tags_are_there():
    import json
    from pathlib import Path
    static = Path(login.__file__).parent / "static"
    manifest = json.loads((static / "manifest.json").read_text())
    assert manifest["name"] == "Harvest" and manifest["display"] == "standalone" and manifest["start_url"] == "/"
    assert manifest["theme_color"] == "#143d1f"
    assert {i["sizes"] for i in manifest["icons"]} == {"192x192", "512x512"}

    def png_size(name):
        b = (static / name).read_bytes()
        assert b.startswith(b"\x89PNG"), name
        return int.from_bytes(b[16:20], "big"), int.from_bytes(b[20:24], "big")
    for icon in manifest["icons"]:
        n = int(icon["sizes"].split("x")[0])
        assert png_size(icon["src"].removeprefix("/static/")) == (n, n)
    for name, n in (("apple-touch-icon.png", 180), ("harvest-favicon-32.png", 32), ("harvest-favicon-16.png", 16)):
        assert png_size(name) == (n, n)
    assert (static / "favicon.ico").read_bytes()[:4] == b"\x00\x00\x01\x00"
    # Build A: the real Harvest icons, not the placeholder; same bytes as docs/brand
    brand = static.parent.parent / "docs" / "brand"
    assert (static / "apple-touch-icon.png").read_bytes() == (brand / "apple-touch-icon-180.png").read_bytes()
    assert (static / "favicon.ico").read_bytes() == (brand / "favicon.ico").read_bytes()
    for tag in ('rel="icon" href="/static/favicon.ico"', 'sizes="32x32" href="/static/harvest-favicon-32.png"',
                'sizes="16x16" href="/static/harvest-favicon-16.png"', 'rel="apple-touch-icon"', 'rel="manifest"',
                'name="theme-color" content="#143d1f"', 'name="apple-mobile-web-app-capable"',
                'name="apple-mobile-web-app-title" content="Harvest"', 'name="apple-mobile-web-app-status-bar-style"'):
        assert tag in login.PAGE, tag
        assert tag in login.ICON_TAGS, tag
    templates = static.parent / "templates"
    for page in ("app.html", "source.html"):
        assert '{% include "_icons.html" %}' in (templates / page).read_text(), page


@needs_flask
def test_home_screen_files_open_without_a_login():
    from frontend.demo_model import DemoClient
    from frontend.webapp import create_app
    from harness.agent import Harness
    c = create_app(Harness(client=DemoClient(delay=0)), password=PW, sleep=lambda _s: None).test_client()
    for path in ("/static/apple-touch-icon.png", "/static/manifest.json", "/static/favicon.ico",
                 "/static/harvest-favicon-16.png", "/static/harvest-favicon-32.png",
                 "/static/harvest-favicon-192.png", "/static/harvest-favicon-512.png", "/favicon.ico"):
        assert c.get(path).status_code == 200, path
    assert c.get("/favicon.ico").data == c.get("/static/favicon.ico").data
    page = c.get("/login").get_data(as_text=True)
    assert 'rel="apple-touch-icon"' in page and 'rel="icon"' in page and 'name="theme-color"' in page
    assert c.get("/").status_code == 302                  # the app itself still needs the login


@needs_flask
def test_app_page_carries_the_icon_tags():
    from frontend.demo_model import DemoClient
    from frontend.webapp import create_app
    from harness.agent import Harness
    c = create_app(Harness(client=DemoClient(delay=0)), demo=True).test_client()
    page = c.get("/").get_data(as_text=True)
    for tag in ('rel="icon" href="/static/favicon.ico"', 'rel="apple-touch-icon"', 'rel="manifest"',
                'name="theme-color" content="#143d1f"', 'name="apple-mobile-web-app-status-bar-style"'):
        assert tag in page, tag
