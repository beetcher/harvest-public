"""Order 023: Summary from agent (the matched message or the whole bundle), What was decided, Carry it forward. Made-up
library, scripted model; no real model, no network, no real folder dialog.

The page routes need Flask; where Flask is not installed (the cloud draft) those tests skip and the rest still run."""

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import config
from frontend import actions, card_results, export
from harvest_db import read, spend
from tests.test_actions import (  # noqa: F401  (library is a fixture used below)
    _session,
    library,
)

HAS_FLASK = importlib.util.find_spec("flask") is not None
needs_flask = pytest.mark.skipif(not HAS_FLASK, reason="Flask is not installed here")
HAIKU = config.MODELS["haiku"]


class Scripted:
    """Answers every call with the text it is given, and remembers what it was sent."""

    def __init__(self, text, input_tokens=1200):
        self.text, self.sent, self.tin = text, [], input_tokens
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kw):
        self.sent.append(kw)
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=self.text)], stop_reason="end_turn",
                               usage=SimpleNamespace(input_tokens=self.tin, output_tokens=80))


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "SPEND_STORE", tmp_path / "spend.db")
    con = spend.connect()
    yield con
    con.close()


# --- the material (no Flask) -----------------------------------------------------------------------------------

def test_message_scope_holds_only_the_matched_messages_with_ids():
    sid, ids = _session("claude")
    mat = card_results.material("agent_summary", "message", sid, [ids[1]])
    assert mat["scope"] == "message" and mat["ids"] == [ids[1]] and mat["left_out"] == []
    assert f"[S:{sid} M:{ids[1]}]" in mat["text"] and f"M:{ids[0]}]" not in mat["text"]
    assert mat["text"].startswith(card_results.TASKS[("agent_summary", "message")])
    with pytest.raises(card_results.Refused, match="no matched message"):
        card_results.material("agent_summary", "message", sid, [])
    with pytest.raises(card_results.Refused, match="Pick what to summarize"):
        card_results.material("agent_summary", None, sid, [ids[1]])


def test_bundle_scope_and_decided_read_the_whole_bundle():
    sid, ids = _session("chatgpt")
    whole = read.bundle(sid, [ids[0]], page_chars=10 ** 9)
    mat = card_results.material("agent_summary", "bundle", sid, [ids[0]])
    assert mat["ids"] == whole["message_ids"] and mat["left_out"] == [] and mat["notes"] == []
    dec = card_results.material("decided", "message", sid, [ids[0]])          # always over the bundle
    assert dec["scope"] == "bundle" and dec["ids"] == mat["ids"] and dec["sha256"] != mat["sha256"]


def test_a_bundle_too_long_for_one_call_says_what_was_left_out():
    sid, ids = _session("chatgpt")
    whole = read.bundle(sid, [ids[0]], page_chars=10 ** 9)["message_ids"]
    mat = card_results.material("decided", None, sid, [ids[0]], max_chars=1400)
    assert mat["left_out"] and mat["ids"] and mat["ids"] + mat["left_out"] == whole
    assert any(f"{len(mat['left_out'])} of {len(whole)} messages were left out" in n for n in mat["notes"])
    assert "== Left out:" in mat["text"]


# --- the estimate (no Flask) -----------------------------------------------------------------------------------

def test_the_estimate_is_one_call_at_the_dropdowns_model(store):
    sid, ids = _session("claude")
    mat = card_results.material("agent_summary", "message", sid, [ids[1]])
    est = card_results.estimate(store, config.MODELS["sonnet"], mat)
    assert est["calls"] == 1 and est["priced"] and est["model"] == config.MODELS["sonnet"]
    assert est["reply_tokens_max"] == card_results.REPLY_MAX_TOKENS and not est["long_prompt"]


def test_haiku_over_100000_tokens_is_priced_higher_and_says_so(store):
    small = {"action": "decided", "chars": 40_000}
    big = {"action": "decided", "chars": 480_000}                              # about 120,000 tokens
    low = card_results.estimate(store, HAIKU, small)
    high = card_results.estimate(store, HAIKU, big)
    assert not low["long_prompt"] and low["notes"] == []
    assert high["long_prompt"] and "over 100,000 tokens" in high["notes"][0]
    tier = spend.LONG_PROMPT_PRICES[HAIKU]
    want = spend.cost_microusd((tier[1], tier[2], 0, 0), high["prompt_tokens"], card_results.REPLY_MAX_TOKENS)
    assert high["first_call_microusd"] == want
    could = card_results.estimate(store, HAIKU, {"action": "decided", "chars": 300_000})   # 75,000, worst case 150,000
    assert not could["long_prompt"] and "could put" in could["notes"][0]


def test_a_logged_haiku_call_over_100000_tokens_is_priced_higher(store):
    low = spend.log_page_call(store, page_run="r", purpose="decided", model=HAIKU,
                              usage={"input_tokens": 100_000, "output_tokens": 1000})
    high = spend.log_page_call(store, page_run="r", purpose="decided", model=HAIKU,
                               usage={"input_tokens": 100_001, "output_tokens": 1000})
    assert low == spend.cost_microusd((0.10, 0.50, 0, 0), 100_000, 1000)
    assert high == spend.cost_microusd((0.50, 2.50, 0, 0), 100_001, 1000)


# --- the call, the sources and the store (no Flask) -----------------------------------------------------------

def test_one_call_with_no_tools_and_sources_checked():
    sid, ids = _session("claude")
    mat = card_results.material("agent_summary", "message", sid, [ids[1]])
    client = Scripted(f"It was about this [S:{sid} M:{ids[1]}], and that [S:{sid} M:{ids[0]}].")
    resp = card_results.call(client, "anthropic", HAIKU, mat)
    assert len(client.sent) == 1 and "tools" not in client.sent[0] and client.sent[0]["model"] == HAIKU
    assert client.sent[0]["system"] == card_results.system_prompt("agent_summary")
    src = card_results.sources(card_results.response_text(resp), mat["session_id"], mat["ids"])
    assert src == [{"session_id": sid, "message_id": ids[1], "in_material": True},
                   {"session_id": sid, "message_id": ids[0], "in_material": False}]     # not in what it read


def test_a_stored_result_is_found_only_by_the_same_material(store):
    sid, ids = _session("claude")
    mat = card_results.material("decided", None, sid, [ids[0]])
    rid = spend.store_page_result(store, action="decided", scope="bundle", session_id=sid,
                                  material_sha256=mat["sha256"], message_ids=mat["ids"], left_out=[],
                                  prompt="decided_v1", model=HAIKU, page_run="r", cost=12, text="Made up.",
                                  sources=[])
    row = spend.stored_page_result(store, "decided", "bundle", sid, mat["sha256"])
    assert row["result_id"] == rid
    assert spend.stored_page_result(store, "agent_summary", "bundle", sid, mat["sha256"]) is None
    assert spend.stored_page_result(store, "decided", "bundle", sid, "0" * 64) is None
    view = card_results.result_view(row, stored=True)
    assert view["stored"] and view["cost_usd"] == "$0.000012" and view["title"] == "What was decided"
    with pytest.raises(Exception, match="insert-only"), store:
        store.execute("UPDATE page_results SET text = 'changed'")


# --- carry it forward (no Flask) -------------------------------------------------------------------------------

def test_carry_forward_is_made_from_what_is_stored_with_no_model(library, monkeypatch):  # noqa: F811
    from harness import providers
    monkeypatch.setattr(providers, "call_plain", lambda *a, **k: pytest.fail("a model was called"))
    sid = library["session_id"]
    conn = read.connect_ro(library["dir"] / "harvest.db")
    try:
        ids = [r["platform_message_id"] for r in read._messages(conn, read.session(conn, sid)["session_key"])]
        stored = [{"action": "decided", "scope": "bundle", "at": "2026-12-14T00:00:00+00:00", "model": HAIKU,
                   "text": f"Made-up decision [S:{sid} M:{ids[0]}]."}]
        d = card_results.carry_forward(sid, [ids[1]], conn=conn, stored_results=stored)
    finally:
        conn.close()
    assert sid in d["text"] and ids[1] in d["text"] and "held notes.txt" in d["text"] and "gone.png" in d["text"]
    assert "Made-up decision" in d["text"] and "[S:" not in d["text"]
    assert d["chars"] <= card_results.PACK_CHARS and d["message_ids"] == [ids[1]]


def test_the_action_runs_free_and_hands_back_a_document(monkeypatch):
    from harness import providers
    monkeypatch.setattr(providers, "call_plain", lambda *a, **k: pytest.fail("a model was called"))
    sid, ids = _session("chatgpt")
    view, status = actions.run("carry_forward", {"session_id": sid, "message_ids": [ids[0]]})
    assert status == 200 and view["blocks"][0]["type"] == "copy" and sid in view["blocks"][0]["text"]
    assert view["document"]["heading"] == "Carry it forward" and "No model call, no cost." in view["notes"][0]


def test_a_card_result_writes_out_with_its_heading_and_sources(tmp_path):
    sid, ids = _session("claude")
    doc = export.card_document("made-up question", {
        "heading": "What was decided", "stem": "harvest-decided", "text": "Made-up decision.",
        "sources": [{"session_id": sid, "message_id": ids[0], "in_material": True}], "model": HAIKU,
        "session_id": sid, "title": "Made-up title", "platform": "claude", "message_ids": [ids[0]]})
    paths = export.write(doc, ["fmt_md", "dest_downloads"], downloads=lambda: tmp_path)
    text = Path(paths[0]).read_text(encoding="utf-8")
    assert Path(paths[0]).name.startswith("harvest-decided-")
    assert "## What was decided" in text and "Made-up decision." in text and f"message {ids[0]}" in text
    assert f"session {sid}" in text


# --- the page (needs Flask) ------------------------------------------------------------------------------------

class Counting:
    """A DemoClient that counts its model calls."""

    def __init__(self):
        from frontend.demo_model import DemoClient
        self.inner, self.n, self.models = DemoClient(delay=0), 0, []
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kw):
        self.n += 1
        self.models.append(kw.get("model"))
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
def test_both_buttons_show_on_a_card():
    c = _app(Counting()).test_client()
    page = c.get("/").get_data(as_text=True)
    assert "Summary from agent" in page and "What was decided" in page and "Carry it forward" in page


@needs_flask
def test_no_call_without_approval_then_one_logged_call_then_the_stored_result(tmp_path):
    client = Counting()
    c = _app(client, downloads_dir=lambda: tmp_path).test_client()
    assert c.post("/api/card/decided", json={}).status_code == 400                     # no search yet
    result = _search(c)
    card = next(x for x in result["cards"] if x["message_ids"])
    before, sonnet = client.n, config.MODELS["sonnet"]
    ask = {"session_id": card["session_id"], "message_ids": card["message_ids"], "scope": "message", "model": sonnet}
    step1 = c.post("/api/card/agent_summary", json=ask).get_json()
    assert step1["needs_approval"] and step1["estimate"]["calls"] == 1 and client.n == before
    assert c.post("/api/card/agent_summary", json={"token": "wrong", "approve": True}).status_code == 409
    assert c.post("/api/card/agent_summary", json={"token": step1["token"], "approve": False}).get_json()["cancelled"]
    assert client.n == before
    step1 = c.post("/api/card/agent_summary", json=ask).get_json()
    done = c.post("/api/card/agent_summary", json={"token": step1["token"], "approve": True}).get_json()
    assert client.n == before + 1 and client.models[-1] == sonnet
    srcs = done["result"]["sources"]
    assert srcs and all(s["session_id"] == card["session_id"] and s["in_material"] for s in srcs)
    conn = read.connect_ro()
    try:
        assert read.matched_messages(card["session_id"], [s["message_id"] for s in srcs], conn=conn)["messages"]
    finally:
        conn.close()
    con = spend.connect()
    try:
        rows = con.execute("SELECT model, purpose, bundle FROM page_calls WHERE page_run = ? AND purpose = ?",
                           (result["run"], "agent_summary")).fetchall()
    finally:
        con.close()
    assert [tuple(r) for r in rows] == [(sonnet, "agent_summary", card["session_id"])]
    again = c.post("/api/card/agent_summary", json=ask).get_json()                     # stored: no call, no cost
    assert again["stored"] and again["result"]["text"] == done["result"]["text"] and client.n == before + 1
    fresh = c.post("/api/card/agent_summary", json=dict(ask, fresh=True)).get_json()
    assert fresh["needs_approval"] and client.n == before + 1
    w = c.post("/api/card/write", json={"doc_id": again["doc_id"], "ticked": ["fmt_md", "dest_downloads"]}).get_json()
    assert w["written"] and "Summary from agent" in Path(w["written"][0]).read_text(encoding="utf-8")


@needs_flask
def test_carry_forward_on_the_page_calls_no_model(tmp_path):
    client = Counting()
    c = _app(client, downloads_dir=lambda: tmp_path).test_client()
    result = _search(c)
    before = client.n
    card = result["cards"][0]
    view = c.post("/api/action/carry_forward", json={"session_id": card["session_id"],
                                                     "message_ids": card["message_ids"]}).get_json()
    assert client.n == before and view["blocks"][0]["type"] == "copy" and view["doc_id"] and "document" not in view
    w = c.post("/api/card/write", json={"doc_id": view["doc_id"], "ticked": ["fmt_md", "dest_downloads"]}).get_json()
    assert w["written"] and client.n == before


@needs_flask
def test_the_new_routes_need_the_login():
    c = _app(Counting(), password="made-up-password", sleep=lambda s: None).test_client()
    for route in ("/api/card/agent_summary", "/api/card/decided", "/api/card/write", "/api/action/carry_forward"):
        assert c.post(route, json={}).status_code == 401
