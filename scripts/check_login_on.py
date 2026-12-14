"""Order 038: before the tunnel starts, check that the page on this Mac asks for a login.

    python scripts/check_login_on.py              # checks http://127.0.0.1:5050
    python scripts/check_login_on.py --port 5051

Exit 0 only when all three hold:
  - the front page sends a visitor to /login,
  - a data route (/api/help) answers 401,
  - /login shows a password box.
Anything else (nothing listening, the front page opens, /api/help answers) exits 1 with the reason, and the tunnel
step in docs/build-orders/038-mac-run.md does not start. Reads three pages, no password, no model call.
"""

import argparse
import sys
import urllib.error
import urllib.request

TIMEOUT_S = 5


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _get(url: str) -> tuple[int, str, str]:
    """(status, Location header, body) for one GET, without following redirects."""
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(url, timeout=TIMEOUT_S) as r:
            return r.status, r.headers.get("Location", ""), r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Location", ""), e.read().decode("utf-8", "replace")


def check(base: str) -> str | None:
    """Why the page is not safe to put behind the tunnel, or None when login is on."""
    try:
        status, location, _ = _get(base + "/")
        if status not in (301, 302, 303, 307, 308) or not location.rstrip("/").endswith("/login"):
            return f"the front page answered {status} without sending you to /login: login is off"
        status, _, _ = _get(base + "/api/help")
        if status != 401:
            return f"/api/help answered {status}, not 401: login is off"
        status, _, body = _get(base + "/login")
        if status != 200 or 'type="password"' not in body:
            return f"/login answered {status} without a password box"
    except (urllib.error.URLError, OSError) as e:
        return f"nothing answered at {base} ({getattr(e, 'reason', e)}): start the page with --lan first"
    return None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Check the Harvest page asks for a login before the tunnel starts.")
    ap.add_argument("--port", type=int, default=5050)
    a = ap.parse_args(argv)
    base = f"http://127.0.0.1:{a.port}"
    why = check(base)
    if why:
        print(f"NOT SAFE for the tunnel: {why}.", file=sys.stderr)
        return 1
    print(f"Login is on at {base}. Safe to start the tunnel.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
