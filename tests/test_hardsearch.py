"""Order 022: Hard Search. A made-up library built here (invented greenhouse and sourdough chats, nothing real), the
fake embedder, a scripted model; no real model, no network.

The page routes need Flask; where Flask is not installed (the cloud draft) those tests skip and the rest still run."""

import contextlib
import datetime as dt
import importlib.util
import io
import json
import secrets
from pathlib import Path
from types import SimpleNamespace

import pytest

import config
from frontend import hardsearch
from harvest_db import read, spend

HAS_FLASK = importlib.util.find_spec("flask") is not None
needs_flask = pytest.mark.skipif(not HAS_FLASK, reason="Flask is not installed here")

# Invented chats. The confirmed topic is A's first message, on March 10.
GPT, CLAUDE = "chatgpt", "claude"
THREADS = {
    "A": ("Greenhouse vent opener", CLAUDE, [
        ("2026-03-10T09:00:00+00:00", "user", "How should I set the greenhouse vent opener for spring?"),
        ("2026-03-10T09:00:30+00:00", "assistant", "Set the wax cylinder greenhouse vent opener to start near 18 C."),
        ("2026-03-12T10:00:00+00:00", "user", "The greenhouse vent opener is stuck again, the Bayliss arm jams."),
        ("2026-03-12T10:00:30+00:00", "assistant", "Free the Bayliss arm pivot and check the greenhouse vent spring."),
    ]),
    "B": ("Spare cylinder", GPT, [                                     # 5 days later, the other platform
        ("2026-03-15T08:00:00+00:00", "user", "Where can I buy a spare cylinder for a greenhouse vent opener?"),
        ("2026-03-15T08:00:20+00:00", "assistant", "Garden suppliers stock greenhouse vent opener cylinders."),
    ]),
    "C": ("Cold frame", GPT, [                                         # 6 days before
        ("2026-03-04T17:00:00+00:00", "user", "Can a greenhouse vent opener work on a cold frame lid?"),
        ("2026-03-04T17:00:20+00:00", "assistant", "Yes, a light greenhouse vent opener lifts a cold frame lid."),
    ]),
    "D": ("Autumn settings", CLAUDE, [                                 # 18 days before: outside the window
        ("2026-02-20T12:00:00+00:00", "user", "What greenhouse vent opener setting suits autumn?"),
        ("2026-02-20T12:00:20+00:00", "assistant", "Lower the greenhouse vent opener start point in autumn."),
    ]),
    "E": ("Heater and vents", GPT, [                                   # weeks later: outside the window
        ("2026-04-25T19:00:00+00:00", "user", "My greenhouse heater fights the greenhouse vent opener at night."),
        ("2026-04-25T19:00:20+00:00", "assistant", "Set the heater thermostat below the greenhouse vent opener start."),
    ]),
    "F": ("Sourdough starter", CLAUDE, [                               # inside the window, another subject
        ("2026-03-11T07:00:00+00:00", "user", "How often should I feed a sourdough starter?"),
        ("2026-03-11T07:00:20+00:00", "assistant", "Feed the sourdough starter once a day at room temperature."),
    ]),
    "G": ("Arm spares", GPT, [                                         # months later, only the Bayliss side thread
        ("2026-06-01T15:00:00+00:00", "user", "Who sells a Bayliss autovent replacement arm?"),
        ("2026-06-01T15:00:20+00:00", "assistant", "Several shops list Bayliss autovent arms."),
    ]),
}


@pytest.fixture(scope="module")
def lib(tmp_path_factory):
    """A small made-up library of its own: {"conn", "rec", "emb", "sid": {letter: session id}, "path"}."""
    from harvest_db import embed, import_zip
    from scripts.make_sample_exports import (
        chatgpt_conversation,
        claude_conversation,
        write_zip,
    )
    folder = tmp_path_factory.mktemp("hardsearch-library")
    gpt = [chatgpt_conversation(t, m) for t, p, m in THREADS.values() if p == GPT]
    cl = [claude_conversation(t, m) for t, p, m in THREADS.values() if p == CLAUDE]
    dbp = str(folder / "harvest.db")
    with contextlib.redirect_stdout(io.StringIO()):
        for z in (write_zip(folder / "z" / "chatgpt.zip", {"conversations-000.json": gpt}),
                  write_zip(folder / "z" / "claude.zip", {"conversations.json": cl, "users.json": [{"uuid": "u-x"}]})):
            assert import_zip.main([str(z), "--db", dbp]) == 0
        assert embed.main(["--db", dbp]) == 0
    conn = read.connect_ro(dbp)
    rec = read.recipe()
    by_title = {r["title"]: r["platform_session_id"] for r in conn.execute("SELECT title, platform_session_id FROM sessions")}
    yield {"conn": conn, "rec": rec, "emb": read.embedder(rec), "path": dbp,
           "sid": {k: by_title[v[0]] for k, v in THREADS.items()}}
    conn.close()


def _first_message(lib, letter):
    sid = lib["sid"][letter]
    row = lib["conn"].execute("SELECT m.platform_message_id FROM messages m JOIN sessions s USING (session_key) "
                              "WHERE s.platform_session_id = ? ORDER BY m.created_epoch LIMIT 1", (sid,)).fetchone()
    return row[0]


def _chase(lib, limit=1.0):
    picks = [{"session_id": lib["sid"]["A"], "message_ids": [_first_message(lib, "A")]}]
    ch = hardsearch.Chase("greenhouse vent opener", picks, run="run-" + secrets.token_hex(4),
                          limit_usd=limit)
    ch.start(lib["conn"], lib["rec"], lib["emb"])
    return ch


def _sessions(lines):
    return {x["session_id"] for x in lines}


def test_starting_bundle_is_7_days_each_way_on_both_platforms(lib):
    ch = _chase(lib)
    lo, hi = ch.window
    anchor = dt.datetime.fromisoformat("2026-03-10T09:00:00+00:00").timestamp()
    assert (lo, hi) == (anchor - 7 * 86400, anchor + 7 * 86400)
    first = ch.steps[0]
    assert len(ch.steps) == 1 and first["kind"] == "start" and first["free"] and first["cost_microusd"] == 0
    got = _sessions(first["new"])
    sid = lib["sid"]
    assert {sid["A"], sid["B"], sid["C"]} <= got                                   # inside: both platforms
    assert not ({sid["D"], sid["E"], sid["G"]} & got)                               # none from outside the window
    assert {x["platform"] for x in first["new"]} >= {GPT, CLAUDE}
    assert all(lo <= x["epoch"] <= hi for x in first["new"])
    a_msgs = {m for x in first["new"] if x["session_id"] == sid["A"] for m in x["message_ids"]}
    later = lib["conn"].execute("SELECT m.platform_message_id FROM messages m JOIN sessions s USING (session_key) "
                                "WHERE s.platform_session_id = ? AND m.created_at LIKE '2026-03-12%'",
                                (sid["A"],)).fetchall()
    assert later and {r[0] for r in later} <= a_msgs                               # forward in the session
    assert all(x["session_id"] and x["message_ids"] for x in first["new"])         # every line carries its ids


def test_each_step_waits_and_a_later_step_finds_sessions_weeks_away(lib):
    ch = _chase(lib)
    sid = lib["sid"]
    offers = {o["id"]: o for o in ch.offers(lib["conn"])}
    assert len(ch.steps) == 1                                                       # nothing ran on by itself
    assert offers["topic"]["paid"] is False and offers["phrasings"]["paid"] is True
    assert any(o["kind"] == "term" for o in offers.values())                        # side threads offered
    ch.free_step(lib["conn"], lib["rec"], lib["emb"], "topic")
    assert len(ch.steps) == 2
    weeks = _sessions(ch.steps[1]["new"])
    assert {sid["D"], sid["E"]} <= weeks                                            # weeks away, both platforms
    assert "topic" not in {o["id"] for o in ch.offers(lib["conn"])}                 # not offered twice
    with pytest.raises(hardsearch.ChaseError):
        ch.free_step(lib["conn"], lib["rec"], lib["emb"], "topic")
    ch.free_step(lib["conn"], lib["rec"], lib["emb"], "term:bayliss")               # a side thread
    assert sid["G"] in _sessions(ch.steps[2]["new"])
    tl = ch.timeline()
    assert [x["epoch"] for x in tl] == sorted(x["epoch"] for x in tl)               # the timeline is in date order
    assert len(tl) == sum(len(s["new"]) for s in ch.steps)                          # every hit once


def test_related_chats_are_new_sessions_with_their_ids(lib):
    ch = _chase(lib)
    rel = ch.related(lib["conn"], lib["rec"], lib["emb"])
    found = _sessions(ch.timeline())
    assert rel and not (_sessions(rel) & found)
    assert all(x["session_id"] and x["message_ids"] and "closeness" in x for x in rel)


def test_a_paid_step_shows_its_cost_and_one_over_the_limit_does_not_run(lib):
    ch = _chase(lib, limit=1.0)
    model = config.MODELS["haiku"]
    con = spend.connect()
    try:
        est = ch.check_paid(con, model, ch.phrasings_material())
        assert est["priced"] and est["fits"] and est["calls"] == 1 and est["limit_usd"] == spend.usd(1_000_000)
        ch.limit = hardsearch.to_micro("0")
        est = ch.check_paid(con, model, ch.phrasings_material())
        assert not est["fits"] and "did not run" in est["why_not"]
        assert not ch.check_paid(con, "made-up-model", "x")["fits"]                 # no price: can't check, no run
        # this chase's own spend counts against its limit; another purpose under the same run does not
        usage = {"input_tokens": 1000, "output_tokens": 100}
        spend.log_page_call(con, page_run=ch.run, purpose="answer", model=model, usage=usage)
        assert ch.spent(con) == 0
        cost = spend.log_page_call(con, page_run=ch.run, purpose=ch.purpose, model=model, usage=usage)
        assert ch.spent(con) == cost > 0
        ch.limit = cost + est_cost(con, ch, model) - 1                                # just short of room for one more
        assert not ch.check_paid(con, model, ch.phrasings_material())["fits"]
    finally:
        con.close()
    for bad in ("-1", "lots", "nan", None):
        with pytest.raises(hardsearch.ChaseError):
            hardsearch.to_micro(bad)


def est_cost(con, ch, model):
    return ch.check_paid(con, model, ch.phrasings_material())["first_call_microusd"]


def test_the_paid_step_searches_each_phrasing_over_all_time(lib):
    ch = _chase(lib)
    text = "1. Bayliss autovent arm\n- heater thermostat clash\n\n- heater thermostat clash"
    assert hardsearch.parse_phrasings(text) == ["Bayliss autovent arm", "heater thermostat clash"]
    step = ch.paid_step(lib["conn"], lib["rec"], lib["emb"], text, cost=1234)
    assert step["free"] is False and step["cost_microusd"] == 1234 and step["phrasings"]
    assert {lib["sid"]["G"], lib["sid"]["E"]} <= _sessions(step["new"])


def test_the_phrasings_call_is_one_call_with_no_tools():
    sent = []
    client = SimpleNamespace(messages=SimpleNamespace(create=lambda **kw: sent.append(kw) or SimpleNamespace(
        content=[SimpleNamespace(type="text", text="a\nb")], usage=SimpleNamespace(input_tokens=10, output_tokens=2))))
    resp = hardsearch.call(client, "anthropic", config.MODELS["haiku"], "Topic: x")
    assert len(sent) == 1 and "tools" not in sent[0] and sent[0]["max_tokens"] == hardsearch.PHRASINGS_MAX_TOKENS
    assert hardsearch.response_text(resp) == "a\nb"


# --- the page (needs Flask) ------------------------------------------------------------------------------------

class Counting:
    """A DemoClient that counts its model calls."""

    def __init__(self):
        from frontend.demo_model import DemoClient
        self.inner, self.n = DemoClient(delay=0), 0
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kw):
        self.n += 1
        return self.inner.messages.create(**kw)


def _app(client, **kw):
    from frontend.webapp import create_app
    from harness.agent import Harness
    return create_app(Harness(client=client), demo=True, **kw)


def _search(c, q="bus idea"):
    lines = [json.loads(x) for x in c.post("/api/ask", json={"question": q}).get_data(as_text=True).split("\n")
             if x.strip()]
    return next(x for x in lines if x["type"] == "result")


@needs_flask
def test_the_page_chase_free_steps_then_approval_then_the_limit():
    client = Counting()
    c = _app(client).test_client()
    assert c.post("/api/hardsearch/start", json={}).status_code == 400              # no search yet
    result = _search(c)
    card = result["cards"][0]
    pick = {"session_id": card["session_id"], "message_ids": card["message_ids"]}
    before = client.n
    assert c.post("/api/hardsearch/start", json={"picks": [pick]}).status_code == 400   # not confirmed
    assert c.post("/api/hardsearch/start", json={"picks": [{"session_id": "nope"}], "confirm": True}).status_code == 400
    s = c.post("/api/hardsearch/start", json={"picks": [pick], "confirm": True}).get_json()
    assert s["limit_usd"] == spend.usd(1_000_000) and len(s["steps"]) == 1 and client.n == before
    s = c.post("/api/hardsearch/step", json={"offer_id": "topic"}).get_json()
    assert len(s["steps"]) == 2 and client.n == before                              # free: no model call
    ask = c.post("/api/hardsearch/step", json={"offer_id": "phrasings"}).get_json()
    assert ask["needs_approval"] and ask["estimate"]["calls"] == 1 and client.n == before
    assert c.post("/api/hardsearch/step", json={"token": "wrong", "approve": True}).status_code == 409
    assert c.post("/api/hardsearch/step", json={"token": ask["token"], "approve": False}).get_json()["cancelled"]
    assert client.n == before
    ask = c.post("/api/hardsearch/step", json={"offer_id": "phrasings"}).get_json()
    s = c.post("/api/hardsearch/step", json={"token": ask["token"], "approve": True}).get_json()
    assert client.n == before + 1 and s["steps"][-1]["kind"] == "phrasings"
    con = spend.connect()
    try:
        rows = con.execute("SELECT purpose FROM page_calls WHERE page_run = ?", (result["run"],)).fetchall()
    finally:
        con.close()
    assert [r[0] for r in rows if r[0].startswith("hardsearch")] == ["hardsearch " + s["id"]]
    assert c.post("/api/hardsearch/limit", json={"limit_usd": "-2"}).status_code == 400
    s = c.post("/api/hardsearch/limit", json={"limit_usd": "0"}).get_json()
    assert s["limit_microusd"] == 0
    r = c.post("/api/hardsearch/step", json={"offer_id": "phrasings"})
    assert r.status_code == 403 and r.get_json()["refused"] and client.n == before + 1   # over the limit: no call
    assert c.get("/api/hardsearch/related").get_json()["related"] is not None
    assert c.get("/api/hardsearch").get_json()["timeline"]


@needs_flask
def test_the_hard_search_routes_need_the_login():
    c = _app(Counting(), password="made-up-password", sleep=lambda s: None).test_client()
    assert c.get("/api/hardsearch").status_code == 401
    assert c.get("/api/hardsearch/related").status_code == 401
    for path in ("/api/hardsearch/start", "/api/hardsearch/step", "/api/hardsearch/limit"):
        assert c.post(path, json={}).status_code == 401


def test_the_prompt_exists():
    assert Path(config.prompt_path(hardsearch.PROMPT)).read_text().strip()
