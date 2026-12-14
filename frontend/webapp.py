"""The Harvest web app: one box, live progress, candidate sessions as cards.

    python frontend/webapp.py --demo     # made-up sample library, scripted model, no API calls
    python frontend/webapp.py            # your Harvest Library and a real model (spends credit)
    python frontend/webapp.py --lan      # home network too: needs HARVEST_WEB_PASSWORD in .env

Order 016: the searches read the Harvest Library (harvest.db) through the MCP server. With
HARVEST_WEB_PASSWORD set (in .env, never in the repo), every route needs a login (frontend/login.py).
With --lan and no password the server refuses to start. Without a password and without --lan it
listens on 127.0.0.1 (this Mac only) with no login. Demo mode (made-up data) needs no password.

The browser sends one question. The server runs it through the same harness the terminal uses,
in find mode, and streams newline-separated JSON back:

    {"type": "progress", "text": "Searching by meaning…"}      (zero or more, live)
    {"type": "trace", "event": {...}}                            (every trace event, live)
    {"type": "result", "answer": "...", "cards": [...], ...}    (once, at the end)
    {"type": "error", "message": "..."}                          (instead of a result)

Order 020: after a search's cards, the page shows the steering grid (frontend/grid.py): GET /api/grid draws it, and
POST /api/go sends the ticks into the loop, in two steps (an estimate and a token first, no model call; the call only
with that token and approve). Every model call the page makes is written to the spend store (page_calls), tagged with
its page run.

Order 021: the answer (frontend/answer.py). Order 026: after a search returns cards, /api/ask writes it on its own,
one call with no approval step (Todd: typing the question is the approval), and streams it as {"type": "answer"} after
the result, with its cost. POST /api/answer is still there, two steps like Go, but the page no longer offers it.
Format and destination ticks on the grid write the result to a file (frontend/export.py); with no model work ticked
that is free and needs no approval. The folder dialog (a folder I choose) shows on the Mac running the page only.

Order 022: Hard Search (frontend/hardsearch.py). Pick results on the cards and confirm: POST /api/hardsearch/start
fetches the starting bundle, free (7 days each way, both platforms). POST /api/hardsearch/step runs a free pursuit at
once; the paid one is two steps like the answer, and refused when it could pass the chase's dollar limit (POST
/api/hardsearch/limit; $1 to start). GET /api/hardsearch is the chase with its timeline; GET /api/hardsearch/related
the sessions near in meaning. The chase's model calls go to page_calls under the search's page run.

Order 023 (frontend/card_results.py): on each card, Summary from agent (the matched message or the whole bundle) and
What was decided, POST /api/card/<action>, two steps like the answer; a stored result for the same material comes back
first with no call. Carry it forward is a free action (POST /api/action/carry_forward). POST /api/card/write writes a
card's result out with the format and destination ticks, free.

Order 029 (frontend/sources.py): each [S:.. M:..] mark in the answer is a highlighted "source" link naming its platform
(from the library's records); GET /source/<session id>?m=<message id> shows that raw message on its own page (no ?m:
the whole session, a page at a time). The answer sits beside the Hard Search box and the cards on a wide window.

Order 028: Research (frontend/research_page.py, harness/research.py) reads the whole library for one question and
lists what it finds, each with its session and message ids, platform, date, a short quote and who said it. POST
/api/research/estimate gives every depth (best matches by meaning, the summaries then the chats they point at, every
chat) with its estimate and what it can miss, and a token; nothing is called. POST /api/research/start takes that
token, the depth, the dollar cap he types (no default) and approve: true, and reads in the background. GET
/api/research/<id> is where it stands; POST .../stop stops it before its next call; POST .../continue goes on, two
steps again, without paying twice for what was read; POST .../write writes the list out with the format and
destination ticks.

Order 035: an Artifacts button opens a sheet listing every artifact (GET /api/artifacts, newest first, a page at a
time as it scrolls) with a search over them by name and by what the chat around them was about (?q=). Each row
downloads through /api/file/<id> when the library holds its bytes or its text, opens its text on the page (GET
/api/artifact/<id>/text), says why when the library holds neither, and links to its chat and message.

The cards are built from the search tools' structured results, not by parsing the model's
prose; the model's list only decides which ones to show and in what order. The conversation
lives in this process's memory (one per browser session) and is lost when the server stops.
"""

import argparse
import io
import json
import queue
import re
import secrets
import sqlite3
import sys
import tempfile
import threading
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from flask import (
    Flask,
    Response,
    jsonify,
    render_template,
    request,
    send_file,
    session,
    stream_with_context,
)

HERE = Path(__file__).parent
LAN_HOST = "mac.lan"  # TODO(mac): the Mac's name on the home network, if different
SEARCH_TOOLS = ("search_semantic", "search_keyword")
TRACE_SWITCHES = ("flow", "decisions", "tokens", "say", "data")   # everything but `full`


# --- help: one editable file, split into sections --------------------------------------------

def load_help(path=None, surface: str = "web") -> list:
    """The help sections for readers (no example questions). One file: frontend/help.md."""
    from harness import helptext
    return [s.for_reader() for s in helptext.load_help(surface, path)]


# --- progress: trace events -> short plain sentences -------------------------------------

def progress_for(event: dict) -> str | None:
    """A sentence for the person watching, or None for events that aren't worth showing."""
    kind = event.get("kind")
    if kind == "mcp_ready" and not event.get("reused"):
        return "Getting ready…"
    if kind == "embedder_load":
        return "Loading the search model…"
    if kind == "model_call":
        return "Thinking…" if event.get("n", 1) == 1 else "Reading what came back…"
    if kind == "tool_call":
        return {"search_semantic": "Searching by meaning…",
                "search_keyword": "Searching exact words…"}.get(event.get("name"),
                                                              f"Using {event.get('name')}…")
    if kind == "tool_result" and event.get("results") is not None:
        n = event["results"]
        return f"Found {n} possible session{'' if n == 1 else 's'}"
    return None


# --- cards: structured search results -> one card per session ----------------------------

# Match strength is NOT a probability. Order 016: the library's searches return sessions best first with no
# distance, so a band comes from how a session was found (by meaning, by exact words, or both) and its place in a
# search's list (1 = that search's best). TOP is a rough draft, not tuned on judged results.
TOP = 3
BANDS = {"strong": "Strong match", "good": "Good match", "possible": "Possible match"}


def strength(found_by: list, position=None, matched_summary: bool = False) -> dict:
    """Band for one session. Strong: both searches found it and it is near the top of one of them.
    Good: both searches, or the exact words, found it; or it is near the top by meaning; or its summary matched.
    Possible: the rest."""
    both = "meaning" in found_by and "exact words" in found_by
    top = position is not None and position <= TOP
    if both and top:
        band = "strong"
    elif both or "exact words" in found_by or top or matched_summary:
        band = "good"
    else:
        band = "possible"
    return {"band": band, "label": BANDS[band]}


def build_cards(captured: list, answer: str) -> list:
    """Merge every search result by session id. Order and selection follow the model's list
    (the ids in `answer`); if it named none, show everything: found by both searches first, then by
    best place in a search's list. Order 036: each excerpt is shown as plain text (read.plain_snippet)."""
    from harvest_db import read
    by_id: dict[str, dict] = {}
    for tool, text in captured:
        try:
            data = json.loads(text)
        except ValueError:
            continue
        method = "meaning" if tool == "search_semantic" else "exact words"
        for pos, r in enumerate((data.get("results") or []) if isinstance(data, dict) else [], 1):
            tid = r.get("thread_id")
            if not tid:
                continue
            card = by_id.setdefault(tid, {
                "session_id": tid, "title": r.get("title") or "(untitled)", "date": r.get("date"),
                "platform": r.get("platform"), "excerpt": read.plain_snippet(r.get("snippet") or ""),
                "position": pos, "matched_summary": False, "found_by": [], "message_ids": [],
                "harness_text": bool(r.get("harness_text"))})
            for mid in r.get("message_ids") or []:         # the matched messages, for the raw message and bundle
                if mid not in card["message_ids"]:
                    card["message_ids"].append(mid)
            if method not in card["found_by"]:
                card["found_by"].append(method)
            card["matched_summary"] = card["matched_summary"] or bool(r.get("matched_summary"))
            if pos < card["position"]:
                card["position"] = pos
                if r.get("snippet"):
                    card["excerpt"] = read.plain_snippet(r["snippet"])   # the best-placed list's snippet, as plain text
                    card["harness_text"] = bool(r.get("harness_text"))   # order 033: the excerpt is harness text
    named = [t for t in dict.fromkeys(re.findall(r"id:\s*([\w\-]+)", answer or "")) if t in by_id]
    if named:
        cards = [by_id[t] for t in named]
    else:
        cards = sorted(by_id.values(), key=lambda c: (-len(c["found_by"]), c["position"]))
    for i, c in enumerate(cards, 1):
        c["rank"] = i
        c["strength"] = strength(c["found_by"], c["position"], c["matched_summary"])
    return cards


# --- the harness, with two small additions for the web ----------------------------------

def make_harness_class():
    from harness.agent import Harness

    class WebHarness(Harness):
        """Remembers the structured search results of the current question."""

        captured: list

        def call_tool(self, name, args):
            text, is_error = super().call_tool(name, args)
            if name in SEARCH_TOOLS and not is_error:
                self.captured.append((name, text))   # the uncapped text, before the harness trims it
            return text, is_error

    WebHarness.captured = []
    return WebHarness


def make_sink_tracer():
    """A tracer that, besides doing what any tracer does, hands each event to `.sink`."""
    from harness import trace

    class SinkTracer(trace.Tracer):
        sink = None

        @property
        def heavy(self):
            return True      # the drawer's `full` switch needs the bulky detail; it stays in memory

        def emit(self, kind, **fields):
            event = super().emit(kind, **fields)
            if event is not None and self.sink is not None:
                self.sink(event)
            return event

    return SinkTracer(TRACE_SWITCHES, out=lambda line: None, color=False)


# --- the app --------------------------------------------------------------------------------

def make_route_fn(demo: bool):
    """The default router for the web app: `route_fn(message, history_len, notify) -> Route`.

    Rules always; the free local match only with the real embedder (the demo's stand-in embedder has
    different distances, so the thresholds don't apply); the Haiku classifier only outside demo mode.
    `notify(text)` is called when the classifier is about to run, so the page can say so."""
    import config
    from harness import router
    index = None
    if config.EMBEDDER != "fake":
        from common.embedder import embed
        index = router.HelpIndex(embed, surface="web")
        threading.Thread(target=lambda: _quietly(index.warm), daemon=True).start()   # never block start-up
    classify = None
    if not demo:
        from harness.classifier import make_classifier
        classify = make_classifier(None)

    def route_fn(message, history_len, notify=None):
        def classifier(text):
            if notify:
                notify("Checking what you asked…")
            return classify(text)
        return router.route(message, history_len=history_len, help_index=index,
                            classifier=classifier if classify else None)
    return route_fn


def _quietly(fn):
    try:
        fn()
    except Exception:
        pass            # the router carries on without the local match


def help_payload(route) -> dict:
    """What the page shows for a help route: the section's own text from frontend/help.md."""
    from harness import helptext
    section = helptext.find_section(helptext.load_help("web"), route.section or "About Harvest")
    section = section or helptext.find_section(helptext.load_help("web"), "About Harvest")
    return section.for_reader()


def create_app(harness=None, demo: bool = False, runs_dir=None, static_site: bool = False,
               lan: bool = False, route_fn=None, password: str = "", sleep=None, choose_folder=None,
               downloads_dir=None, choices_file=None) -> Flask:
    """`harness`: a Harness (a test passes one with a scripted client). Default: a real one.
    `route_fn(message, history_len, notify)`: decides help / search / refuse before any search or
    model call (see harness/router.py); a test passes a stand-in.
    `password`: when given, every route but /login and the static files needs a login (frontend/login.py);
    `sleep` replaces the wait after a wrong try (tests).
    `choose_folder()` and `downloads_dir()` replace the macOS folder dialog and ~/Downloads (tests, order 021).
    `choices_file`: where remembered grid ticks are kept (order 026); default beside the spend store."""
    import config
    from common.errors import HarvestError
    from harness import trace

    if harness is None:
        from harness.agent import Harness
        harness = Harness()
    if not hasattr(harness, "captured"):     # wrap: a plain Harness gets the capture too
        WebHarness = make_harness_class()
        wrapped = WebHarness(client=harness.client, env=harness.env, log=harness.log)
        harness = wrapped
    harness.captured = []

    if route_fn is None:
        route_fn = make_route_fn(demo)
    runs_root = Path(runs_dir) if runs_dir else config.ROOT / "runs"
    tracer = make_sink_tracer()
    trace._tracer = tracer       # the harness reads the global tracer on every turn

    app = Flask(__name__, template_folder=str(HERE / "templates"),
                static_folder=str(HERE / "static"), static_url_path="/static")
    app.secret_key = secrets.token_hex(16)   # new each start; sessions don't outlive the server
    if password:
        from frontend import login
        login.install(app, password, **({"sleep": sleep} if sleep else {}))
    histories: dict[str, list] = {}
    lock = threading.Lock()                  # one question at a time: one MCP connection

    def _history() -> list:
        sid = session.setdefault("sid", uuid.uuid4().hex)
        return histories.setdefault(sid, [])

    from frontend import actions, answer, card_results, export, grid, hardsearch
    from harness import research, skill_hook
    from harvest_db import read, spend

    models = [{"name": k, "id": v} for k, v in config.MODELS.items()]
    model_ids = {m["id"] for m in models}
    last_search: dict[str, dict] = {}        # per browser session: the newest search's run, question, results, model
    pending_go: dict[str, dict] = {}         # per browser session: the one Go waiting for approval
    pending_answer: dict[str, dict] = {}     # per browser session: the one answer waiting for approval
    chases: dict[str, object] = {}           # order 022: per browser session, the one Hard Search
    pending_step: dict[str, dict] = {}       # order 022: per browser session, the one paid step waiting for approval
    pending_card: dict[str, dict] = {}       # order 023: per browser session, the one card result waiting for approval
    card_docs: dict[str, dict] = {}          # order 023: per browser session, card results a format tick can write out
    choose = choose_folder or export.choose_folder
    downloads = downloads_dir or export.downloads_dir
    choices = grid.Choices(choices_file or grid.choices_path())   # order 026: survives a restart of the page
    limit_file = Path(choices_file or grid.choices_path()).parent / "settings.json"   # Todd's answer length limit

    def _sid() -> str:
        return session.setdefault("sid", uuid.uuid4().hex)

    # --- order 037: the skill improvement hook (harness/skill_hook.py) ------------------------------------------------

    def _hook(**kw):
        """Ask at the end of a run whether improvements to skills are identified: None when switched off. Never
        raises; what it proposes is kept in the spend store and shown with the run."""
        return skill_hook.after(limit_file, spend.connect, client_for=harness._client_for, **kw)

    def _hook_estimate(con, model: str, question: str = "") -> dict:
        """What the hook adds to a run's estimate (or that it is switched off)."""
        try:
            return skill_hook.estimate(con, model, question, on=skill_hook.enabled(limit_file))
        except Exception as e:     # noqa: BLE001  an estimate problem here must not stop the run's own estimate
            return {"on": True, "priced": False, "note": f"What the skill improvement hook adds could not be "
                                                         f"estimated: {type(e).__name__}"}

    def _titles(cards) -> str:
        return "Results found: " + "; ".join(c.get("title") or "(untitled)" for c in cards or []) if cards else ""

    def _sink(run: str, purpose: str, bundle: str | None = None):
        """usage_sink for one page run: writes each model call to the spend store as it returns (and gives its cost
        in micro-dollars)."""
        def sink(model, usage):
            con = spend.connect()
            try:
                return spend.log_page_call(con, page_run=run, purpose=purpose, model=model, usage=usage,
                                           bundle=bundle)
            finally:
                con.close()
        return sink

    def _write_files(question: str, ans: dict | None, cards: list, ticked_ids, model=None) -> dict:
        """Write the result in the ticked formats to the ticked destinations: {written: [paths]} or {write_error}."""
        try:
            return {"written": export.write(export.document(question, ans, cards, model=model), ticked_ids,
                                            choose=choose, downloads=downloads)}
        except export.CannotWrite as e:
            return {"written": [], "write_error": str(e)}
        except ImportError as e:
            return {"written": [], "write_error": f"The {e.name} package is not installed, so nothing was written."}
        except OSError as e:
            return {"written": [], "write_error": f"Could not write the file: {e}. Nothing more was written."}

    def _spend_now(run: str | None, bundles) -> dict:
        con = spend.connect()
        try:
            return spend.page_spend(con, run, bundles)
        finally:
            con.close()

    def _priced_models() -> list[dict]:
        """Order 025: the dropdown's choices with their price per 1M tokens, read from the price book each time the
        page loads, so a price added with scripts/spend.py add-price shows on the next load."""
        try:
            con = spend.connect()
        except (HarvestError, sqlite3.Error, OSError):
            return grid.model_choices(None, models)
        try:
            return grid.model_choices(con, models)
        finally:
            con.close()

    @app.get("/favicon.ico")
    def favicon():
        """Browsers ask for /favicon.ico on their own, before any login; it is the same file as /static/favicon.ico."""
        return app.send_static_file("favicon.ico")

    @app.get("/")
    def index():
        return render_template("app.html", demo=demo, static_site=static_site, lan=lan, login=bool(password),
                               actions=actions.card_actions(), models=_priced_models(),
                               model=config.resolve_model(None), research_meaning_n=research.MEANING_CHATS)

    def _limit_view():
        """The answer length limit, the models' most, and what a reply of that length costs on each model."""
        n = answer.reply_limit(limit_file)
        costs = []
        con = None
        try:
            con = spend.connect()
            for m in models:
                price = spend.price_in_effect(con, m["id"])
                if price is not None:
                    costs.append(f"{m['name']} ${n * price['output_per_mtok'] / 1e6:.4f}")
        except Exception:      # no price book: the setting still shows
            pass
        finally:
            if con is not None:
                con.close()
        return {"limit": n, "model_max": answer.MODEL_MAX_TOKENS,
                "note": f"tokens, thinking included. Most the model allows: {answer.MODEL_MAX_TOKENS:,}."
                        + (f" A reply that uses all of it costs at most: {', '.join(costs)}." if costs else "")}

    @app.get("/api/answer-limit")
    def answer_limit():
        return jsonify(_limit_view())

    @app.post("/api/answer-limit")
    def set_answer_limit():
        try:
            answer.set_reply_limit(limit_file, (request.get_json(silent=True) or {}).get("limit"))
        except (TypeError, ValueError):
            return jsonify(error=f"Pick a whole number from 1 to {answer.MODEL_MAX_TOKENS:,}."), 400
        return jsonify(_limit_view())

    @app.get("/api/grid")
    def grid_view():
        """The steering grid: every registry entry, built or not, the remembered ticks, and the spend strip."""
        last = last_search.get(_sid()) or {}
        body = grid.payload(choices.get(), _spend_now(last.get("run"), last.get("result_ids") or []))
        return jsonify(**body, run=last.get("run"))

    @app.post("/api/go")
    def go():
        """Go, step 1 (no token): check the ticks, keep or clear the remembered ones, and answer with what the first
        model call could cost and a token. Nothing is called. Step 2 (that token and approve: true): run the loop."""
        from harness.agent import history_to_json, load_prompt
        data = request.get_json(silent=True) or {}
        sid = _sid()
        last = last_search.get(sid)
        if not last:
            return jsonify(error="Search first: Go steers the newest search's results."), 400
        token = data.get("token")
        if token is None:
            ticked, unknown = grid.check_ticks(data.get("ticked"))
            if unknown:
                return jsonify(error="Not in the registry: " + ", ".join(unknown)), 400
            if not ticked:
                return jsonify(error="Tick at least one box first."), 400
            ids = [a["id"] for a in ticked]
            fmts, dests = export.ticks(ids)
            if bool(fmts) != bool(dests):
                return jsonify(error="Tick a format and a destination to write a file."), 400
            choices.save_or_clear(ids)
            model_work = [a for a in ticked if a["id"] not in export.FORMATS and a["id"] not in export.DESTINATIONS
                          and a["id"] != "remember"]
            if not model_work and fmts:
                # Order 021: nothing for a model to do, so writing the file is free and needs no approval.
                out = _write_files(last["question"], last.get("answer"), last.get("cards") or [], ids,
                                   model=last.get("model"))
                return jsonify(ticked=ids, free=True, **out)
            model = (data.get("model") or "").strip() or last["model"]
            model = config.resolve_model(model)
            if model not in model_ids:
                return jsonify(error="That model is not in the list."), 400
            message = grid.go_message(last["question"], last["result_ids"], ticked)
            history = _history()
            chars = (len(load_prompt(config.MODES["find"]["prompt"])) + len(json.dumps(harness.tools, default=str))
                     + len(json.dumps(history_to_json(history + [{"role": "user", "content": message}]), default=str)))
            con = spend.connect()
            try:
                est = grid.estimate(con, model, chars, config.MAX_TOKENS, config.MAX_MODEL_CALLS)
                est["skill_hook"] = _hook_estimate(con, model, last["question"])     # order 037
            finally:
                con.close()
            token = secrets.token_hex(8)
            pending_go[sid] = {"token": token, "run": last["run"], "message": message, "model": model,
                               "result_ids": list(last["result_ids"]), "ticked": [a["id"] for a in ticked],
                               "question": last["question"]}
            return jsonify(needs_approval=True, token=token, estimate=est, model=model,
                           ticked=[a["id"] for a in ticked],
                           paid_ticked=[a["id"] for a in ticked if a["paid"] is True],
                           cost_undecided=[a["id"] for a in ticked if a["paid"] is None],
                           not_built=[a["id"] for a in ticked if not a["built"]])
        p = pending_go.get(sid)
        if not p or p["token"] != token:
            return jsonify(error="That Go is no longer waiting. Press Go again."), 409
        if data.get("approve") is not True:
            pending_go.pop(sid, None)
            return jsonify(cancelled=True, note="Nothing was called.")
        pending_go.pop(sid, None)
        history = _history()
        bundle = p["result_ids"][0] if len(p["result_ids"]) == 1 else None
        with lock:
            start = len(history)
            history.append({"role": "user", "content": p["message"]})
            harness.captured = []
            harness.usage_sink = _sink(p["run"], "go", bundle)
            try:
                r = harness.run_turn(history, mode="find", model=p["model"])
            except HarvestError as e:
                del history[start:]
                return jsonify(error=str(e)), 400
            except Exception as e:
                del history[start:]
                return jsonify(error=f"Something broke: {type(e).__name__}: {e}"), 500
            finally:
                harness.usage_sink = None
            cards = build_cards(harness.captured, r.answer)
        files = {}
        if export.ticks(p["ticked"])[0]:          # order 021: the Go's answer and its results, written out
            files = _write_files(p["question"], {"text": r.answer, "model": r.model}, cards, p["ticked"])
        hk = _hook(kind="go", run=p["run"], model=p["model"], question=p["question"],
                   skill=(last_search.get(sid) or {}).get("skill"),
                   result_text=skill_hook.result_lines("Boxes ticked: " + ", ".join(p["ticked"]), r.answer,
                                                       _titles(cards)))
        return jsonify(answer=r.answer, cards=cards, stop=r.stop, model=r.model, model_calls=r.model_calls,
                       ticked=p["ticked"], spend=_spend_now(p["run"], p["result_ids"]), skill_hook=hk, **files)

    def _answer_on_its_own(sid: str, run: str, events) -> None:
        """Order 026: after a search returns cards, the answer is written with no cost box or approve button (Todd:
        typing the question is the approval). Exactly one call, logged under the search's page run with purpose
        "answer" and shown with its cost. Help, refusals and a search with no cards never come here. Runs inside the
        search's lock. A failure here never loses the cards, which are already sent."""
        last = last_search.get(sid) or {}
        if last.get("run") != run or not last.get("cards"):
            return None
        ids = [c["session_id"] for c in last["cards"]]
        bundle = ids[0] if len(ids) == 1 else None
        try:
            ans = answer.write(last["question"], last["cards"], last["model"], harness._client_for,
                               sink=_sink(run, "answer", bundle), skill=last.get("skill"),
                               limit=answer.reply_limit(limit_file))
        except HarvestError as e:
            events.put({"type": "answer", "run": run, "error": str(e)})
            return None
        except Exception as e:      # noqa: BLE001  the cards are shown already; say what broke
            events.put({"type": "answer", "run": run, "error": f"Something broke: {type(e).__name__}: {e}"})
            return None
        last["answer"] = {k: ans[k] for k in ("text", "settled", "model", "sources")}   # what a format tick writes
        try:
            now = _spend_now(run, ids)
        except Exception:           # noqa: BLE001  the answer still shows
            now = None
        events.put({"type": "answer", "run": run, **ans,
                    "cost_usd": spend.usd(ans["cost_microusd"]) if ans["cost_microusd"] is not None else None,
                    "spend": now})
        return ans

    @app.post("/api/answer")
    def answer_question():
        """Order 021, the answer. Step 1 (no token): build the material from the newest search's results and answer
        with what the one call could cost and a token; nothing is called. Step 2 (that token and approve: true): the
        call, logged to the spend store under the search's page run."""
        data = request.get_json(silent=True) or {}
        sid = _sid()
        last = last_search.get(sid)
        if not last or not last.get("cards"):
            return jsonify(error="Search first: the answer is written from the newest search's results."), 400
        token = data.get("token")
        if token is None:
            model = config.resolve_model((data.get("model") or "").strip() or last["model"])
            if model not in model_ids:
                return jsonify(error="That model is not in the list."), 400
            try:
                mat = answer.material(last["question"], last["cards"])
            except HarvestError as e:
                return jsonify(error=str(e)), 400
            con = spend.connect()
            try:
                limit = answer.reply_limit(limit_file)
                est = answer.estimate(con, model, mat, skill=last.get("skill"), limit=limit)
                est["skill_hook"] = _hook_estimate(con, model, last["question"])     # order 037
            finally:
                con.close()
            token = secrets.token_hex(8)
            pending_answer[sid] = {"token": token, "run": last["run"], "model": model, "material": mat,
                                   "cards": last["cards"], "question": last["question"], "skill": last.get("skill"),
                                   "limit": limit}                     # the number the estimate was figured on
            return jsonify(needs_approval=True, token=token, estimate=est, model=model,
                           material={"chars": mat["chars"], "sessions": mat["sessions"], "left_out": mat["left_out"],
                                     "notes": mat["notes"]})
        p = pending_answer.get(sid)
        if not p or p["token"] != token:
            return jsonify(error="That answer is no longer waiting. Ask for it again."), 409
        pending_answer.pop(sid, None)
        if data.get("approve") is not True:
            return jsonify(cancelled=True, note="Nothing was called.")
        ids = [c["session_id"] for c in p["cards"]]
        bundle = ids[0] if len(ids) == 1 else None
        provider = config.provider_for(p["model"])
        with lock:
            try:
                resp = answer.call(harness._client_for(provider), provider, p["model"], p["material"],
                                   skill=p.get("skill"), limit=p["limit"])
            except HarvestError as e:
                return jsonify(error=str(e)), 400
            except Exception as e:
                return jsonify(error=f"Something broke: {type(e).__name__}: {e}"), 500
        note = None
        try:
            _sink(p["run"], "answer", bundle)(p["model"], resp.usage)
        except Exception as e:      # the call is already paid for; say so rather than drop the answer
            note = f"Could not write this call to the spend store: {type(e).__name__}"
        ans = {**answer.shaped(answer.response_text(resp), p["material"], p["cards"], was_cut=answer.cut_off(resp),
                               limit=p["limit"]),
               "model": p["model"], "skill": p.get("skill"), "skill_label": answer.skill_label(p.get("skill"))}
        if last_search.get(sid, {}).get("run") == p["run"]:
            last_search[sid]["answer"] = {k: ans[k] for k in ("text", "settled", "model", "sources")}   # written out
        hk = _hook(kind="answer", run=p["run"], model=p["model"], question=p["question"], skill=p.get("skill"),
                   result_text=skill_hook.result_lines(skill_hook.strip_marks(ans["text"]), _titles(p["cards"])))
        return jsonify(**ans, spend=_spend_now(p["run"], ids), note=note, skill_hook=hk)

    # --- order 022: Hard Search --------------------------------------------------------------------------------

    def _chase_state(ch) -> dict:
        con = spend.connect()
        try:
            conn = read.connect_ro()
            try:
                return ch.state(con, conn)
            finally:
                conn.close()
        finally:
            con.close()

    @app.get("/api/hardsearch")
    def hardsearch_view():
        """The chase of this browser session: its steps, its timeline, its spend against the limit, what's next."""
        ch = chases.get(_sid())
        if ch is None:
            return jsonify(error="No Hard Search yet: pick results and confirm the topic first."), 404
        return jsonify(_chase_state(ch))

    @app.post("/api/hardsearch/start")
    def hardsearch_start():
        """Confirm the topic (the picked results) and fetch the starting bundle: free, without asking."""
        data = request.get_json(silent=True) or {}
        sid = _sid()
        last = last_search.get(sid)
        if not last or not last.get("cards"):
            return jsonify(error="Search first: Hard Search starts from the newest search's results."), 400
        known = {c["session_id"]: c for c in last["cards"]}
        picks = []
        for p in data.get("picks") or []:
            psid = (p or {}).get("session_id") if isinstance(p, dict) else None
            if psid not in known:
                return jsonify(error="Pick results from the newest search."), 400
            picks.append({"session_id": psid, "title": known[psid].get("title"),
                          "message_ids": [str(m) for m in (p.get("message_ids") or known[psid].get("message_ids") or [])]})
        if not picks:
            return jsonify(error="Pick at least one result first."), 400
        if data.get("confirm") is not True:
            return jsonify(error="Confirm the topic to start."), 400
        try:
            ch = hardsearch.Chase(last["question"], picks, last["run"],
                                  data.get("limit_usd", hardsearch.LIMIT_USD))
            conn = read.connect_ro()
            try:
                rec = read.recipe()
                ch.start(conn, rec, read.embedder(rec))
            finally:
                conn.close()
        except hardsearch.ChaseError as e:
            return jsonify(error=str(e)), 400
        except HarvestError as e:
            return jsonify(error=str(e)), 400
        chases[sid] = ch
        pending_step.pop(sid, None)
        return jsonify(_chase_state(ch))

    @app.post("/api/hardsearch/limit")
    def hardsearch_limit():
        """Set this chase's dollar limit (the box on the page)."""
        data = request.get_json(silent=True) or {}
        ch = chases.get(_sid())
        if ch is None:
            return jsonify(error="No Hard Search yet."), 404
        try:
            ch.limit = hardsearch.to_micro(data.get("limit_usd"))
        except hardsearch.ChaseError as e:
            return jsonify(error=str(e)), 400
        pending_step.pop(_sid(), None)          # an estimate made under the old limit is not good any more
        return jsonify(_chase_state(ch))

    @app.post("/api/hardsearch/step")
    def hardsearch_step():
        """One pursuit. Free (the topic, a side thread): runs now. Paid (other phrasings): step 1 answers with the
        cost and a token and calls nothing, or says it would pass the limit; step 2 (that token and approve: true)
        checks the limit again, makes the one call, logs it, and searches."""
        data = request.get_json(silent=True) or {}
        sid = _sid()
        ch = chases.get(sid)
        if ch is None:
            return jsonify(error="No Hard Search yet: pick results and confirm the topic first."), 404
        token = data.get("token")
        rec = read.recipe()
        if token is None:
            offer = str(data.get("offer_id") or "")
            if offer != "phrasings":
                try:
                    conn = read.connect_ro()
                    try:
                        ch.free_step(conn, rec, read.embedder(rec), offer)
                    finally:
                        conn.close()
                except hardsearch.ChaseError as e:
                    return jsonify(error=str(e)), 400
                return jsonify(_chase_state(ch))
            model = config.resolve_model((data.get("model") or "").strip() or last_search.get(sid, {}).get("model"))
            if model not in model_ids:
                return jsonify(error="That model is not in the list."), 400
            material = ch.phrasings_material()
            con = spend.connect()
            try:
                est = ch.check_paid(con, model, material)
                est["skill_hook"] = _hook_estimate(con, model, ch.question)     # order 037
            finally:
                con.close()
            if not est["fits"]:
                pending_step.pop(sid, None)
                return jsonify(refused=True, estimate=est, error=est["why_not"]), 403
            token = secrets.token_hex(8)
            pending_step[sid] = {"token": token, "chase": ch.id, "model": model, "material": material}
            return jsonify(needs_approval=True, token=token, estimate=est, model=model)
        p = pending_step.get(sid)
        if not p or p["token"] != token or p["chase"] != ch.id:
            return jsonify(error="That step is no longer waiting. Pick it again."), 409
        pending_step.pop(sid, None)
        if data.get("approve") is not True:
            return jsonify(cancelled=True, note="Nothing was called.")
        con = spend.connect()
        try:
            est = ch.check_paid(con, p["model"], p["material"])      # the limit again: spend may have moved
        finally:
            con.close()
        if not est["fits"]:
            return jsonify(refused=True, estimate=est, error=est["why_not"]), 403
        provider = config.provider_for(p["model"])
        with lock:
            try:
                resp = hardsearch.call(harness._client_for(provider), provider, p["model"], p["material"])
            except HarvestError as e:
                return jsonify(error=str(e)), 400
            except Exception as e:
                return jsonify(error=f"Something broke: {type(e).__name__}: {e}"), 500
        note, cost = None, 0
        con = spend.connect()
        try:
            cost = spend.log_page_call(con, page_run=ch.run, purpose=ch.purpose, model=p["model"], usage=resp.usage)
        except Exception as e:      # the call is already paid for; say so rather than drop the step
            note = f"Could not write this call to the spend store: {type(e).__name__}"
        finally:
            con.close()
        conn = read.connect_ro()
        try:
            step = ch.paid_step(conn, rec, read.embedder(rec), hardsearch.response_text(resp), cost)
        finally:
            conn.close()
        # Order 037: after the paid step, the hook, under this chase's limit (skipped when it could pass it).
        hk = None
        if skill_hook.enabled(limit_file):
            con = spend.connect()
            try:
                room = ch.limit - ch.spent(con)
            finally:
                con.close()
            hk = _hook(kind="hardsearch", run=ch.run, model=p["model"], question=ch.question, purpose=ch.hook_purpose,
                       room=room, skill=(last_search.get(sid) or {}).get("skill"),
                       result_text=skill_hook.result_lines(
                           "Topic: " + "; ".join(x.get("title") or "(untitled)" for x in ch.picks),
                           "Phrasings it searched: " + "; ".join(step.get("phrasings") or []),
                           f"{len(step['new'])} new hits in {step['sessions_new']} sessions; {step['seen_again']} "
                           "already found.",
                           "\n".join(f"- {x.get('title') or ''}: {x.get('snippet') or ''}"[:300] for x in step["new"][:20])))
        return jsonify(**_chase_state(ch), note=note, skill_hook=hk)

    @app.get("/api/hardsearch/related")
    def hardsearch_related():
        """Related chats: sessions near in meaning to everything the chase found, not found yet. Free."""
        ch = chases.get(_sid())
        if ch is None:
            return jsonify(error="No Hard Search yet."), 404
        rec = read.recipe()
        conn = read.connect_ro()
        try:
            return jsonify(related=ch.related(conn, rec, read.embedder(rec)))
        finally:
            conn.close()

    @app.get("/api/actions")
    def action_list():
        """The action registry: what the cards' buttons (and later the steering grid) are drawn from."""
        return jsonify(actions=actions.registry())

    def _keep_doc(result: dict) -> str:
        """Order 023: keep a card result for writing out; the page gets back only its id."""
        docs = card_docs.setdefault(_sid(), {})
        doc_id = secrets.token_hex(8)
        docs[doc_id] = {"question": (last_search.get(_sid()) or {}).get("question") or "", "result": result}
        while len(docs) > 50:                          # the oldest go first
            docs.pop(next(iter(docs)))
        return doc_id

    @app.post("/api/action/<action>")
    def action(action):
        """One free action on one result: reads harvest.db and the file store, read-only; no model call."""
        data = request.get_json(silent=True) or {}
        view, status = actions.run(action, data)
        if status == 200 and view.get("document"):     # order 023: carry it forward can be written out
            view["doc_id"] = _keep_doc(view.pop("document"))
        return jsonify(view), status

    @app.post("/api/card/<action>")
    def card_result(action):
        """Order 023: a summary from the agent (scope message or bundle) or what was decided, on one card.
        Step 1 (no token): build the material; a stored result for the same material comes back at once, with no
        call and no cost (unless fresh: true); otherwise the estimate and a token, and nothing is called.
        Step 2 (that token and approve: true): the one call with the chosen model, logged to the spend store under
        the search's page run and this bundle, and kept."""
        if action not in card_results.PROMPTS:
            return jsonify(error="No such paid action."), 404
        data = request.get_json(silent=True) or {}
        sid = _sid()
        last = last_search.get(sid)
        token = data.get("token")
        if token is None:
            if not last or not last.get("cards"):
                return jsonify(error="Search first: these run on a result of the newest search."), 400
            card = next((c for c in last["cards"] if c["session_id"] == (data.get("session_id") or "")), None)
            if card is None:
                return jsonify(error="Pick a result of the newest search."), 400
            model = config.resolve_model((data.get("model") or "").strip() or last["model"])
            if model not in model_ids:
                return jsonify(error="That model is not in the list."), 400
            try:
                mat = card_results.material(action, data.get("scope"), card["session_id"],
                                            data.get("message_ids") or card.get("message_ids") or [])
            except card_results.Refused as e:
                return jsonify(error=str(e)), 400
            except HarvestError as e:
                return jsonify(error=str(e)), 400
            con = spend.connect()
            try:
                row = None if data.get("fresh") is True else spend.stored_page_result(
                    con, action, mat["scope"], mat["session_id"], mat["sha256"])
                if row is not None:
                    view = card_results.result_view(row, stored=True)
                    return jsonify(stored=True, result=view, doc_id=_keep_doc(_card_doc(view, card)))
                est = card_results.estimate(con, model, mat)
                est["skill_hook"] = _hook_estimate(con, model, last["question"])     # order 037
            finally:
                con.close()
            token = secrets.token_hex(8)
            pending_card[sid] = {"token": token, "run": last["run"], "model": model, "material": mat, "card": card,
                                 "question": last["question"], "skill": last.get("skill")}
            return jsonify(needs_approval=True, token=token, estimate=est, model=model, action=action,
                           scope=mat["scope"], material={"chars": mat["chars"], "messages": len(mat["ids"]),
                                                         "left_out": mat["left_out"], "notes": mat["notes"]})
        p = pending_card.get(sid)
        if not p or p["token"] != token or p["material"]["action"] != action:
            return jsonify(error="That request is no longer waiting. Ask for it again."), 409
        pending_card.pop(sid, None)
        if data.get("approve") is not True:
            return jsonify(cancelled=True, note="Nothing was called.")
        mat = p["material"]
        provider = config.provider_for(p["model"])
        with lock:
            try:
                resp = card_results.call(harness._client_for(provider), provider, p["model"], mat)
            except HarvestError as e:
                return jsonify(error=str(e)), 400
            except Exception as e:
                return jsonify(error=f"Something broke: {type(e).__name__}: {e}"), 500
        text = card_results.response_text(resp)
        srcs = card_results.sources(text, mat["session_id"], mat["ids"])
        note = None
        try:
            con = spend.connect()
            try:
                cost = spend.log_page_call(con, page_run=p["run"], purpose=action, model=p["model"], usage=resp.usage,
                                           bundle=mat["session_id"])
                rid = spend.store_page_result(con, action=action, scope=mat["scope"], session_id=mat["session_id"],
                                              material_sha256=mat["sha256"], message_ids=mat["ids"],
                                              left_out=mat["left_out"], prompt=card_results.PROMPTS[action],
                                              model=p["model"], page_run=p["run"], cost=cost, text=text,
                                              sources=srcs)
                view = card_results.result_view(con.execute("SELECT * FROM page_results WHERE result_id = ?",
                                                            (rid,)).fetchone(), stored=False)
            finally:
                con.close()
        except Exception as e:      # the call is already paid for; say so rather than drop the result
            note = f"Could not write this call to the spend store: {type(e).__name__}"
            view = card_results.linked({"action": action, "scope": mat["scope"], "title": card_results.LABELS[action],
                                        "session_id": mat["session_id"], "message_ids": mat["ids"],
                                        "left_out": mat["left_out"], "text": text, "sources": srcs,
                                        "model": p["model"], "stored": False, "notes": []})
        view["notes"] = (view["notes"] + [n for n in mat["notes"] if "were left out" not in n or not view["notes"]]
                         + ([note] if note else []))
        hk = _hook(kind="card", run=p["run"], model=p["model"], question=p.get("question") or "", skill=p.get("skill"),
                   result_text=skill_hook.result_lines(f"{card_results.LABELS[action]} on the result "
                                                       f"\"{p['card'].get('title') or '(untitled)'}\":",
                                                       skill_hook.strip_marks(text)))
        return jsonify(result=view, doc_id=_keep_doc(_card_doc(view, p["card"])),
                       spend=_spend_now(p["run"], [mat["session_id"]]), skill_hook=hk)

    def _card_doc(view: dict, card: dict) -> dict:
        return {"heading": view["title"], "stem": "harvest-" + view["action"].replace("_", "-"), "text": view["text"],
                "sources": view["sources"], "model": view.get("model"), "session_id": view["session_id"],
                "title": card.get("title"), "platform": card.get("platform"), "message_ids": view["message_ids"],
                "notes": view.get("notes") or []}

    @app.post("/api/card/write")
    def card_write():
        """Order 023: write one card result out with the format and destination ticks. Free: no model call."""
        data = request.get_json(silent=True) or {}
        kept = (card_docs.get(_sid()) or {}).get(data.get("doc_id") or "")
        if kept is None:
            return jsonify(error="That result is no longer kept here. Run it again."), 404
        ticked = [str(t) for t in data.get("ticked") or []]
        fmts, dests = export.ticks(ticked)
        if not fmts or not dests:
            return jsonify(error="Tick a format and a destination to write a file."), 400
        try:
            return jsonify(written=export.write(export.card_document(kept["question"], kept["result"]), ticked,
                                                choose=choose, downloads=downloads))
        except export.CannotWrite as e:
            return jsonify(written=[], write_error=str(e))
        except ImportError as e:
            return jsonify(written=[], write_error=f"The {e.name} package is not installed, so nothing was written.")
        except OSError as e:
            return jsonify(written=[], write_error=f"Could not write the file: {e}. Nothing more was written.")

    @app.get("/api/file/<int:artifact_id>")
    def file_download(artifact_id):
        """A held file, found only by the sha256 the database stores for it, always as a download."""
        from harvest_db import read
        f = read.held_file(artifact_id)
        if f.get("error"):
            return jsonify(error=f["error"]), 404
        if f["path"] is None and f.get("text") is None:
            return jsonify(error="Not held: the file store does not have this file."), 404
        name = re.sub(r"[\x00-\x1f\x7f/\\]", "_", Path(f["name"] or "").name).strip(". ")
        if f["path"] is not None:
            resp = send_file(f["path"], as_attachment=True, download_name=name or f["sha256"][:12],
                             mimetype="application/octet-stream", max_age=0)
        else:       # order 035: held only as text in harvest.db; the same download, the same headers
            resp = send_file(io.BytesIO(f["text"].encode("utf-8")), as_attachment=True,
                             download_name=name or f"artifact-{artifact_id}.txt",
                             mimetype="application/octet-stream", max_age=0)
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Content-Security-Policy"] = "sandbox"
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.get("/api/artifacts")
    def artifact_list():
        """Order 035: the Artifacts sheet. Every artifact newest first a page at a time, or with ?q= the ones whose name
        or chat matches. Read-only, no model call. Files download only through /api/file/<id>."""
        from harvest_db import read
        try:
            offset = int(request.args.get("offset") or 0)
        except ValueError:
            offset = 0
        try:
            return jsonify(read.list_artifacts(request.args.get("q") or "", offset=offset))
        except FileNotFoundError as e:
            return jsonify(error=str(e)), 404

    @app.get("/api/artifact/<int:artifact_id>/text")
    def artifact_text(artifact_id):
        """Order 035: Open on an artifact the export holds as text: its text as JSON, drawn as plain text on the page."""
        from harvest_db import read
        t = read.artifact_text(artifact_id)
        resp = jsonify(t)
        resp.status_code = 404 if t.get("error") else 200
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.get("/source/<session_id>")
    def source_page(session_id):
        """Order 029: an answer's "source" link. The raw message (?m=<message id>) or, with no message named, the whole
        session a page at a time (?page=n), exactly as harvest.db holds them, with the platform from the library's
        records. Read-only, no model call, behind the login like every other route. Opens in its own tab."""
        from frontend import sources
        try:
            page = int(request.args.get("page") or 1)
        except ValueError:
            page = 1
        v = sources.view(session_id, request.args.get("m") or None, page=page)
        resp = app.make_response((render_template("source.html", v=v), 404 if v.get("error") else 200))
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.post("/api/ask")
    def ask():
        data = request.get_json(silent=True) or {}
        question = (data.get("question") or "").strip()
        if not question:
            return jsonify(error="Ask a question first."), 400
        history = _history()
        sid = _sid()
        events: queue.Queue = queue.Queue()
        force_search = data.get("route") == "search"      # the "Search my chats instead" button
        model = (data.get("model") or "").strip() or None  # the page's model dropdown; none means the default
        if model is not None:
            model = config.resolve_model(model)
            if model not in model_ids:
                return jsonify(error="That model is not in the list."), 400

        def answer_without_a_search(r):
            """Help and refusals: no search, no model call, and nothing added to the model's history
            (so it is never resent, or paid for, with a later search)."""
            info = {"kind": r.kind, "rule": r.rule, "reason": r.reason, "section": r.section,
                    "classifier_tokens": list(r.classifier_tokens)}
            if r.kind == "help":
                h = help_payload(r)
                text = h["title"] + "\n\n" + "\n".join(h["paragraphs"] + h["bullets"])
                events.put({"type": "result", "kind": "help", "answer": text, "help": h, "cards": [],
                            "stop": "help", "route": info, "can_search": True})
            else:
                events.put({"type": "result", "kind": "refuse", "cards": [], "stop": "refuse", "route": info,
                            "answer": "That doesn't look like a question about your chats.",
                            "can_search": True})

        run = uuid.uuid4().hex[:12]                       # order 020: this search's page run, for the spend store

        def work():
            r = None
            if not force_search:
                try:
                    r = route_fn(question, len(history), lambda t: events.put({"type": "progress", "text": t}))
                except Exception:
                    r = None                           # a router problem must never lose a search
            if r is not None and any(r.classifier_tokens or ()):
                tin, tout = (list(r.classifier_tokens) + [0, 0])[:2]
                try:
                    _sink(run, "router")(config.ROUTER_MODEL, {"input_tokens": tin, "output_tokens": tout})
                except Exception as e:
                    events.put({"type": "progress", "text": f"Could not write the router's call to the spend "
                                                            f"store: {type(e).__name__}"})
            if r is not None and r.kind in ("help", "refuse"):
                with lock:
                    tracer.sink = lambda ev: events.put({"type": "trace", "event": ev})
                    try:
                        trace.emit_route(r, tracer)
                    finally:
                        tracer.sink = None
                answer_without_a_search(r)
                events.put(None)
                return
            route_info = None if r is None else {
                "kind": r.kind, "rule": r.rule, "reason": r.reason,
                "classifier_tokens": list(r.classifier_tokens)}
            # Order 036: the skill (skills/) this question matched; "Search my chats instead" skips the router, so match
            # it here too.
            from harness import skills as skills_mod
            skill_name = getattr(r, "skill", None) if r is not None else None
            if r is None:
                found = skills_mod.match(question)
                skill_name = found.name if found else None
            sk = skills_mod.get(skill_name)
            skill_info = sk.brief() if sk else None
            with lock:
                start = len(history)
                history.append({"role": "user", "content": question})
                harness.captured = []
                def sink(ev):
                    events.put({"type": "trace", "event": ev})
                    text = progress_for(ev)
                    if text:
                        events.put({"type": "progress", "text": text})
                tracer.sink = sink
                harness.usage_sink = _sink(run, "search")
                try:
                    if r is not None:
                        trace.emit_route(r, tracer)
                    r = harness.run_turn(history, mode="find", model=model, **({"skill": skill_name} if skill_name else {}))
                    cards = build_cards(harness.captured, r.answer)
                    last_search[sid] = {"run": run, "question": question, "model": r.model, "skill": skill_name,
                                        "result_ids": [c["session_id"] for c in cards],
                                        "cards": [{k: c.get(k) for k in ("session_id", "title", "date", "platform",
                                                                         "message_ids")} for c in cards]}
                    events.put({"type": "result", "kind": "search", "answer": r.answer, "cards": cards,
                                "stop": r.stop, "model": r.model, "model_calls": r.model_calls,
                                "tokens": r.input_tokens + r.output_tokens, "route": route_info, "run": run,
                                "answering": bool(cards), "skill": skill_info})
                    ans = _answer_on_its_own(sid, run, events) if cards else None
                    # Order 037: the end of the search (with its answer when one was written) asks whether
                    # improvements to skills are identified. Help and refusals never come here.
                    if ans is not None:
                        hk = _hook(kind="answer", run=run, model=r.model, question=question, skill=skill_name,
                                   result_text=skill_hook.result_lines(skill_hook.strip_marks(ans.get("text")),
                                                                       _titles(cards)))
                    elif r.model_calls:
                        hk = _hook(kind="search", run=run, model=r.model, question=question, skill=skill_name,
                                   result_text=skill_hook.result_lines(r.answer, _titles(cards)))
                    else:
                        hk = None              # no model call, so nothing is asked
                    if hk is not None:
                        events.put({"type": "skill_hook", "run": run, **hk})
                except HarvestError as e:       # something to fix: a missing key, the archive's path
                    del history[start:]
                    events.put({"type": "error", "message": str(e)})
                except Exception as e:
                    del history[start:]
                    events.put({"type": "error", "message": f"Something broke: {type(e).__name__}: {e}"})
                finally:
                    tracer.sink = None
                    harness.usage_sink = None
                    events.put(None)

        threading.Thread(target=work, daemon=True).start()

        def stream():
            while (item := events.get()) is not None:
                yield json.dumps(item, ensure_ascii=False, default=str) + "\n"

        return Response(stream_with_context(stream()), mimetype="application/x-ndjson",
                        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    @app.get("/api/help")
    def help_text():
        return jsonify(sections=load_help())

    @app.post("/api/trace/render")
    def trace_render():
        """Events + switches -> readable lines, by the same renderer the terminal uses."""
        data = request.get_json(silent=True) or {}
        try:
            switches = trace.parse_switches(data.get("switches") or [])
        except HarvestError as e:
            return jsonify(error=str(e)), 400
        events = [e for e in (data.get("events") or []) if isinstance(e, dict)]
        return jsonify(lines=trace.render_events(events, switches, color=False, width=100))

    @app.get("/api/trace/runs")
    def trace_runs():
        """The made-up demo run, plus saved runs under runs/ (real ones hold private chat text,
        so demo mode lists only the made-up one)."""
        runs = [{"id": "demo", "label": "Demo run (made up)"}]
        if not demo and runs_root.is_dir():
            found = sorted(runs_root.glob("**/trace.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
            runs += [{"id": str(p.parent.relative_to(runs_root)), "label": str(p.parent.relative_to(runs_root))}
                     for p in found[:50]]
        return jsonify(runs=runs)

    @app.get("/api/trace/runs/<path:rid>")
    def trace_run(rid):
        if rid == "demo":
            return jsonify(events=trace.demo_events())
        if demo:
            return jsonify(error="Saved runs are hidden in demo mode."), 404
        folder = (runs_root / rid).resolve()
        if runs_root.resolve() not in folder.parents or not (folder / "trace.jsonl").is_file():
            return jsonify(error="No such saved run."), 404
        from scripts.show_trace import load_events
        try:
            return jsonify(events=load_events(folder))
        except HarvestError as e:
            return jsonify(error=str(e)), 400

    # --- order 028: research the whole library (frontend/research_page.py, harness/research.py) -----------------

    from frontend import research_page
    desk = research_page.Desk(harness._client_for, hook_settings=limit_file)

    @app.post("/api/research/estimate")
    def research_estimate():
        """Every depth with its estimate, what it can miss, and a token. Free: nothing is called."""
        data = request.get_json(silent=True) or {}
        view, status = desk.estimate(_sid(), data, config.resolve_model(None), model_ids)
        return jsonify(view), status

    @app.post("/api/research/start")
    def research_start():
        """That token, the depth, the cap he typed and approve: true. No cap: refused (there is no default)."""
        view, status = desk.start(_sid(), request.get_json(silent=True) or {})
        return jsonify(view), status

    @app.get("/api/research/runs")
    def research_runs():
        return jsonify(desk.runs())

    @app.get("/api/research/<run_id>")
    def research_view(run_id):
        view, status = desk.view(run_id)
        return jsonify(view), status

    @app.post("/api/research/<run_id>/stop")
    def research_stop(run_id):
        view, status = desk.stop(run_id)
        return jsonify(view), status

    @app.post("/api/research/<run_id>/continue")
    def research_continue(run_id):
        """Step 1 (no token): what is left and its estimate, and a token; nothing is called. Step 2: that token,
        approve: true and a cap he types (it covers the whole run)."""
        view, status = desk.go_on(_sid(), run_id, request.get_json(silent=True) or {})
        return jsonify(view), status

    @app.post("/api/research/<run_id>/write")
    def research_write(run_id):
        """Write the list out with the format and destination ticks. Free."""
        data = request.get_json(silent=True) or {}
        ticked = [str(t) for t in data.get("ticked") or []]
        view, status = desk.write(run_id, ticked,
                                  lambda doc, t: export.write(doc, t, choose=choose, downloads=downloads))
        return jsonify(view), status

    # --- order 037: Skills: what the hook proposed, his yes or no, undo, his own remarks, the switch -------------------

    def _skills_call(fn):
        try:
            con = spend.connect()
        except Exception as e:     # noqa: BLE001
            return jsonify(error=f"Could not open the spend store: {type(e).__name__}"), 500
        try:
            return jsonify(fn(con))
        except skill_hook.SkillError as e:
            return jsonify(error=str(e)), 400
        except (OSError, ValueError) as e:
            return jsonify(error=f"Could not change the skill file: {e}"), 400
        finally:
            con.close()

    @app.get("/api/skills")
    def skills_view():
        """The Skills sheet: every skill now, the proposals with their state and the run each came from, the changes
        made (with undo) and his remarks. Free: no model call."""
        return _skills_call(lambda con: {**skill_hook.listing(con), "on": skill_hook.enabled(limit_file)})

    @app.post("/api/skills/switch")
    def skills_switch():
        """Switch the skill improvement hook on or off. Kept in the page's settings file."""
        on = (request.get_json(silent=True) or {}).get("on")
        if not isinstance(on, bool):
            return jsonify(error="Say on: true or on: false."), 400
        return jsonify(on=skill_hook.set_enabled(limit_file, on))

    @app.post("/api/skills/proposal/<int:proposal_id>/approve")
    def skills_approve(proposal_id):
        """His yes: the skill file changes now; the change is kept so it can be undone."""
        return _skills_call(lambda con: skill_hook.approve(con, proposal_id))

    @app.post("/api/skills/proposal/<int:proposal_id>/decline")
    def skills_decline(proposal_id):
        return _skills_call(lambda con: skill_hook.decline(con, proposal_id))

    @app.post("/api/skills/change/<int:change_id>/undo")
    def skills_undo(change_id):
        return _skills_call(lambda con: skill_hook.undo(con, change_id))

    @app.post("/api/skills/remark")
    def skills_remark():
        """His own remark on a run or a skill: written down as typed. No model call, no skill changed."""
        data = request.get_json(silent=True) or {}
        return _skills_call(lambda con: skill_hook.remark(con, str(data.get("text") or ""), run=data.get("run"),
                                                          kind=data.get("kind"), skill=data.get("skill")))

    @app.post("/api/new")
    def new():
        for kept in (histories, last_search, pending_go, pending_answer, chases, pending_step):
            kept.pop(session.get("sid"), None)
        session.pop("sid", None)
        return jsonify(ok=True)

    return app


def apply_demo_environment() -> None:
    """Point everything at a freshly built sample library. Must run before `config` is imported."""
    import os
    folder = Path(tempfile.mkdtemp(prefix="harvest-demo-"))
    os.environ.pop("HARVEST_DB", None)
    os.environ.pop("HARVEST_DERIVED_DB", None)
    os.environ.pop("HARVEST_MCP_SOURCE", None)
    os.environ.update({
        "HARVEST_LIBRARY": str(folder / "library"),
        "HARVEST_MIN_FREE_GB": "0",
        "HARVEST_SPEND_STORE": str(folder / "spend" / "spend.db"),
        "HARVEST_EMBEDDER": "fake",
        "HARVEST_ENV_FILE": str(folder / "no-such.env"),      # never read the real key
        "HARVEST_DATA_DIR": str(folder / "data"),
        "HARVEST_LIBRARY_DISTILLATIONS": str(folder / "library" / "distillations.db"),   # none: the tool says so
    })
    os.environ.pop("ANTHROPIC_API_KEY", None)
    os.environ.pop("OPENAI_API_KEY", None)
    import contextlib
    import io

    from frontend import sample_library
    with contextlib.redirect_stdout(io.StringIO()):          # the importer's progress lines
        sample_library.build(Path(os.environ["HARVEST_LIBRARY"]))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Harvest web app (this Mac only by default; --lan needs a password).")
    ap.add_argument("--demo", action="store_true",
                    help="made-up sample library and a scripted model: no real data, no API calls")
    ap.add_argument("--lan", action="store_true", help="listen on the home network, not just this Mac")
    ap.add_argument("--port", type=int, default=5050)
    a = ap.parse_args(argv)
    from frontend import login
    secret = "" if a.demo else login.password()
    refusal = login.startup_check(a.lan, a.demo, secret)
    if refusal:
        print(refusal, file=sys.stderr)
        return 2
    harness = None
    if a.demo:
        apply_demo_environment()
        from frontend.demo_model import DemoClient
        from harness.agent import Harness
        harness = Harness(client=DemoClient())
        print("DEMO: made-up library, scripted model, no API calls, no login.")
    elif secret:
        print("Login: on (password from HARVEST_WEB_PASSWORD).")
    else:
        print("WARNING: no login (HARVEST_WEB_PASSWORD is not set). This Mac only.")
    host = "0.0.0.0" if a.lan else "127.0.0.1"
    print(f"Open http://{LAN_HOST if a.lan else '127.0.0.1'}:{a.port}")
    create_app(harness, demo=a.demo, lan=a.lan, password=secret).run(host=host, port=a.port, threaded=True)
    return 0


if __name__ == "__main__":
    from scripts._cli import run_main
    run_main(main)
