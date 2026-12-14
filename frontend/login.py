"""One password for Harvest's web pages (order 016).

The password is HARVEST_WEB_PASSWORD, read from the environment or from .env (config.ENV_FILE). It is never printed,
logged or kept anywhere but in this process's memory. With a password set, every route but the login page and the
static files needs a logged-in session: a page request is sent to /login, anything else gets 401. The session is
Flask's signed cookie (HttpOnly, SameSite=Strict) under a key made new at each start, so restarting the server logs
everyone out. The check is constant-time, and each wrong try waits before answering, longer the more wrong tries
come in a row (up to MAX_DELAY_S).

Order 038 (phone access through a tunnel):
- Tries go through one at a time. Wrong tries sent side by side queue: each is checked only after the one before
  has finished its wait, so ten parallel wrong tries take 1+2+...+10 seconds (capped as before), not 1 second
  together. A right password is checked in the same queue and still logs in when its turn comes.
- The cookie is marked Secure when the request came in over https: directly, or through the tunnel, which says so
  in X-Forwarded-Proto. Over plain http (home Wi-Fi) it is not, so the browser still keeps it.
- The login page carries the Home Screen icon and manifest too (static files, open without a login), so Safari's
  Add to Home Screen gives a "Harvest" icon even when the phone is not logged in yet.
- Build A (Dec 14): the icon tags come from templates/_icons.html, shared with the app pages; /favicon.ico is open
  without a login too, since browsers ask for it before anyone signs in.

Order 025: a Show/Hide button beside the box switches the typed text between hidden and shown, in the browser only.
It starts hidden, is type="button" so it never submits, and its label says what it will do for screen readers.

The pages decide when a password is required: with --lan and no password they refuse to start; demo mode needs none.
"""

import hmac
import os
import threading
import time
from pathlib import Path

ENV = "HARVEST_WEB_PASSWORD"
DELAY_S = 1.0        # wait after one wrong try; n wrong tries in a row wait n times this
MAX_DELAY_S = 10.0
OPEN_ENDPOINTS = {"login", "static", "favicon"}
# Browser tab and Home Screen icons and the manifest (order 041): the same tags as the app pages, from one file
ICON_TAGS = (Path(__file__).parent / "templates" / "_icons.html").read_text(encoding="utf-8")
SESSION_KEY = "harvest_login"

PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Harvest: log in</title>
""" + ICON_TAGS.replace("{", "{{").replace("}", "}}") + """<style>body{{font:16px system-ui,sans-serif;max-width:22rem;margin:4rem auto;padding:0 1rem}}
input,button{{font:inherit;padding:.5rem;width:100%;box-sizing:border-box;margin-top:.5rem}}
.pwrow{{display:flex;gap:.5rem;align-items:stretch}}.pwrow input{{flex:1}}
.pwrow button{{width:auto;min-width:3.5rem;min-height:2.75rem}}
.err{{color:#b00020}}</style></head><body><h1>Harvest</h1>
<form method="post" action="/login"><label for="pw">Password</label>
<div class="pwrow"><input id="pw" name="password" type="password" autocomplete="current-password" autofocus required>
<button type="button" id="pwshow" aria-controls="pw" aria-pressed="false" aria-label="Show password">Show</button></div>
<button type="submit">Log in</button></form>{message}
<script>(function(){{var b=document.getElementById("pwshow"),i=document.getElementById("pw");
b.addEventListener("click",function(){{var show=i.type==="password";i.type=show?"text":"password";
b.textContent=show?"Hide":"Show";b.setAttribute("aria-label",show?"Hide password":"Show password");
b.setAttribute("aria-pressed",show?"true":"false");i.focus();}});}})();</script></body></html>"""


def password() -> str:
    """The password from the environment, else from .env; empty when neither has one."""
    given = os.environ.get(ENV)
    if given is None:
        import config
        if config.ENV_FILE.is_file():
            from dotenv import dotenv_values
            given = dotenv_values(config.ENV_FILE).get(ENV)
    return (given or "").strip()


class Gate:
    """The check itself, with no web framework: constant-time compare and a growing delay after wrong tries."""

    def __init__(self, secret: str, sleep=time.sleep):
        if not secret:
            raise ValueError("a login needs a password")
        self._secret = secret.encode()
        self._sleep = sleep
        self._wrong = 0
        self._lock = threading.Lock()

    def check(self, given: str | None) -> bool:
        # One try at a time (order 038): the lock is held through a wrong try's wait, so tries sent side by side
        # queue behind it instead of each waiting only its own delay at the same moment.
        with self._lock:
            ok = hmac.compare_digest((given or "").encode(), self._secret)
            self._wrong = 0 if ok else self._wrong + 1
            if not ok:
                self._sleep(min(MAX_DELAY_S, DELAY_S * self._wrong))
        return ok


def came_over_https(scheme: str, forwarded_proto: str | None) -> bool:
    """True when the request reached us over https, or the tunnel in front says it did (X-Forwarded-Proto).
    Only the first value counts when a chain of proxies lists several."""
    first = (forwarded_proto or "").split(",")[0].strip().lower()
    return scheme == "https" or first == "https"


def install(app, secret: str, sleep=time.sleep):
    """Put the login in front of every route of a Flask app. `secret` must not be empty."""
    from flask import jsonify, redirect, request, session
    from flask.sessions import SecureCookieSessionInterface

    class _Sessions(SecureCookieSessionInterface):
        def get_cookie_secure(self, app):   # Secure over https or through the tunnel only (order 038)
            return came_over_https(request.scheme, request.headers.get("X-Forwarded-Proto"))

    gate = Gate(secret, sleep)
    app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Strict")
    app.session_interface = _Sessions()

    @app.before_request
    def need_login():
        if request.endpoint in OPEN_ENDPOINTS or session.get(SESSION_KEY):
            return None
        if request.method == "GET" and not request.path.startswith("/api/"):
            return redirect("/login")
        return jsonify(error="Log in first."), 401

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "GET":
            return PAGE.format(message="")
        if not gate.check(request.form.get("password")):
            return PAGE.format(message='<p class="err">That password is wrong.</p>'), 401
        session.clear()
        session[SESSION_KEY] = True
        return redirect("/")

    @app.post("/logout")
    def logout():
        session.clear()
        return redirect("/login")

    return app


def startup_check(lan: bool, demo: bool, secret: str) -> str | None:
    """Why the server must not start, or None. Shared by both pages."""
    if lan and not demo and not secret:
        return (f"Refusing to start: --lan needs a password. Put {ENV}=... in .env (never in the repo), "
                "or leave out --lan to stay on this Mac.")
    return None
