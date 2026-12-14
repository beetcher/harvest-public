"""Step 11 (optional): a small web page for Harvest, for the phone or laptop.

    python frontend/web.py            # this Mac only:      http://127.0.0.1:5050
    python frontend/web.py --lan      # home network too:   http://mac.lan:5050

Order 016: with HARVEST_WEB_PASSWORD set (in .env, never in the repo), every route needs a login
(frontend/login.py). --lan without a password refuses to start. Use --lan only on your home network,
never on public Wi-Fi, and never forward the port on the router.

Like chat.py this is only a window: it calls harness.agent.run_turn() and shows
the answer. The conversation lives in this process's memory, one per browser
session, and is lost when the server stops.
"""

import argparse
import secrets
import sys
import threading
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from flask import Flask, jsonify, render_template, request, session

import config
from common.errors import HarvestError

LAN_HOST = "mac.lan"  # TODO(mac): the Mac's name on the home network, if different


def create_app(run_turn=None, password: str = "", sleep=None) -> Flask:
    if run_turn is None:
        from harness.agent import run_turn
    app = Flask(__name__, template_folder=str(Path(__file__).parent / "templates"))
    app.secret_key = secrets.token_hex(16)  # new each start; sessions don't outlive the server
    if password:
        from frontend import login
        login.install(app, password, **({"sleep": sleep} if sleep else {}))
    histories: dict[str, list] = {}
    lock = threading.Lock()  # one question at a time: the harness shares one MCP connection

    def _history() -> list:
        sid = session.setdefault("sid", uuid.uuid4().hex)
        return histories.setdefault(sid, [])

    @app.get("/")
    def index():
        return render_template(
            "index.html", models=list(config.MODELS), prompts=config.list_system_prompts(),
            default_model=next(k for k, v in config.MODELS.items() if v == config.DEFAULT_MODEL),
            default_prompt=config.ACTIVE_PROMPT, login=bool(password))

    @app.post("/ask")
    def ask():
        data = request.get_json(silent=True) or {}
        question = (data.get("question") or "").strip()
        if not question:
            return jsonify(error="Ask a question first."), 400
        model = config.resolve_model(data.get("model"))
        prompt = data.get("prompt") or config.ACTIVE_PROMPT
        if prompt not in config.list_system_prompts():
            return jsonify(error=f"Unknown prompt {prompt}"), 400
        with lock:
            history = _history()
            start = len(history)
            history.append({"role": "user", "content": question})
            try:
                r = run_turn(history, model=model, prompt=prompt)
            except HarvestError as e:   # something to fix (a missing key, the archive's path)
                del history[start:]
                return jsonify(error=str(e)), 503
            except Exception as e:
                del history[start:]
                return jsonify(error=f"Something broke: {type(e).__name__}: {e}"), 500
        return jsonify(answer=r.answer, sources=r.sources, model=r.model, prompt=r.prompt,
                       model_calls=r.model_calls, tokens=r.input_tokens + r.output_tokens)

    @app.post("/new")
    def new():
        histories.pop(session.get("sid"), None)
        session.pop("sid", None)
        return jsonify(ok=True)

    return app


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Harvest web page (this Mac only by default; --lan needs a password).")
    ap.add_argument("--lan", action="store_true", help="listen on the home network, not just this Mac")
    ap.add_argument("--port", type=int, default=5050)
    a = ap.parse_args(argv)
    from frontend import login
    secret = login.password()
    refusal = login.startup_check(a.lan, False, secret)
    if refusal:
        print(refusal, file=sys.stderr)
        return 2
    host = "0.0.0.0" if a.lan else "127.0.0.1"
    print("Login: on (password from HARVEST_WEB_PASSWORD)." if secret
          else "WARNING: no login (HARVEST_WEB_PASSWORD is not set). This Mac only.")
    print(f"Open http://{LAN_HOST if a.lan else '127.0.0.1'}:{a.port}")
    create_app(password=secret).run(host=host, port=a.port, threaded=True)
    return 0


if __name__ == "__main__":
    from scripts._cli import run_main
    run_main(main)
