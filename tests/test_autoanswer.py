"""Order 026: the answer is written on its own after a search with cards (typing the question is the approval), a
yes/no question gets the yes or no and the logic behind it, and remembered grid ticks survive a restart of the page.
Made-up library, scripted models only; no real model, no network.

The page routes need Flask; where Flask is not installed (the cloud draft) those tests skip and the rest still run."""

import importlib.util
import json
from types import SimpleNamespace

import pytest

import config
from frontend import answer, grid
from harvest_db import read, spend

HAS_FLASK = importlib.util.find_spec("flask") is not None
needs_flask = pytest.mark.skipif(not HAS_FLASK, reason="Flask is not installed here")


def _cards(query="bus", limit=5):
    res = read.search(query, limit=limit, mode="keyword")["results"]
    assert res, "the made-up library should match this word"
    return [{"session_id": r["session_id"], "title": r["title"], "date": r["date"], "platform": r["platform"],
             "message_ids": r["message_ids"]} for r in res]


class Scripted:
    """Answers every call with the text it is given (a function of the material, or a string)."""

    def __init__(self, text):
        self.text, self.sent = text, []
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kw):
        self.sent.append(kw)
        user = kw["messages"][-1]["content"]
        text = self.text(user) if callable(self.text) else self.text
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)], stop_reason="end_turn",
                               usage=SimpleNamespace(input_tokens=1200, output_tokens=80))


# --- the answer on its own (no Flask) --------------------------------------------------------------------------

def test_a_search_with_cards_gets_exactly_one_answer_call_with_its_cost():
    cards = _cards()
    sid, mid = cards[0]["session_id"], cards[0]["message_ids"][0]
    client = Scripted(f"Settled: yes\nIt was about buses [S:{sid} M:{mid}].")
    asked, logged = [], []

    def client_for(provider):
        asked.append(provider)
        return client

    def sink(model, usage):
        logged.append((model, usage.input_tokens, usage.output_tokens))
        return 1234

    haiku = config.MODELS["haiku"]
    ans = answer.write("made-up question", cards, haiku, client_for, sink=sink)
    assert len(client.sent) == 1 and "tools" not in client.sent[0] and client.sent[0]["model"] == haiku
    assert asked == ["anthropic"] and logged == [(haiku, 1200, 80)]
    assert ans["cost_microusd"] == 1234 and ans["settled"] is True and ans["note"] is None
    assert ans["sources"][0]["in_material"] and ans["sources"][0]["card"] == 1
    assert "needs_approval" not in ans and "token" not in ans


def test_no_cards_no_answer_call():
    client = Scripted("Settled: yes\nnever")
    assert answer.write("q", [], config.MODELS["haiku"], lambda p: client) is None
    assert client.sent == []


def test_a_spend_store_failure_still_returns_the_paid_answer():
    cards = _cards()

    def broken(model, usage):
        raise OSError("disk full")

    ans = answer.write("q", cards, config.MODELS["haiku"], lambda p: Scripted("Settled: no\nNothing here."),
                       sink=broken)
    assert ans["cost_microusd"] is None and "spend store" in ans["note"] and ans["text"].startswith(answer.NOT_SETTLED)


# --- yes/no questions give the logic (no Flask) ----------------------------------------------------------------

def test_the_answer_prompt_asks_for_yes_or_no_and_the_logic_with_sources():
    assert answer.PROMPT == "answer_v3"
    text = answer.system_prompt()
    assert "`Yes` or `No`" in text and "logic behind it" in text and "with its source" in text
    assert "`Settled: yes`" in text and "[S:session_id M:message_id]" in text         # order 021's rules kept


def test_a_yes_no_answer_keeps_its_yes_and_every_step_of_its_logic():
    cards = _cards()
    pairs = [(c["session_id"], m) for c in cards for m in c["message_ids"]]
    assert len(pairs) >= 2, "the made-up library should match two messages"
    (s1, m1), (s2, m2) = pairs[0], pairs[1]
    reply = (f"Settled: yes\nYes.\n\nFirst, the bus idea came up [S:{s1} M:{m1}].\n\n"
             f"Then it was picked up again [S:{s2} M:{m2}].")
    ans = answer.write("Did I talk about buses?", cards, config.MODELS["haiku"], lambda p: Scripted(reply))
    assert ans["text"].startswith("Yes.") and "First," in ans["text"] and "Then" in ans["text"]
    assert len(ans["sources"]) == 2 and all(s["in_material"] for s in ans["sources"])


# --- remembered ticks survive a restart (no Flask) -------------------------------------------------------------

def test_remembered_ticks_come_back_from_the_file_and_unremembered_ones_do_not(tmp_path):
    path = tmp_path / "grid-choices.json"
    grid.Choices(path).save_or_clear(["raw", "fmt_md", "remember", "no-such"])
    assert grid.Choices(path).get() == ["raw", "fmt_md", "remember"]                   # a new process reads it back
    assert json.loads(path.read_text()) == {"ticked": ["raw", "fmt_md", "remember"]}    # only tick ids, nothing else
    assert path.stat().st_mode & 0o777 == 0o600
    grid.Choices(path).save_or_clear(["raw"])                                         # Go without "remember"
    assert grid.Choices(path).get() == []


def test_a_missing_or_broken_file_remembers_nothing(tmp_path):
    assert grid.Choices(tmp_path / "none.json").get() == []
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    assert grid.Choices(bad).get() == []


def test_the_file_sits_beside_the_spend_store(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "SPEND_STORE", tmp_path / "store" / "spend.db")
    assert grid.choices_path() == tmp_path / "store" / "grid-choices.json"


# --- the page (needs Flask) ------------------------------------------------------------------------------------

class Counting:
    """A DemoClient that counts its model calls, and which of them had no tools (the answer)."""

    def __init__(self):
        from frontend.demo_model import DemoClient
        self.inner, self.n, self.plain = DemoClient(delay=0), 0, 0
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kw):
        self.n += 1
        self.plain += "tools" not in kw
        return self.inner.messages.create(**kw)


def _app(client, tmp_path, **kw):
    from frontend.webapp import create_app
    from harness.agent import Harness
    return create_app(Harness(client=client), demo=True, choices_file=tmp_path / "grid-choices.json", **kw)


def _ask(c, q):
    return [json.loads(x) for x in c.post("/api/ask", json={"question": q}).get_data(as_text=True).splitlines()
            if x.strip()]


@needs_flask
def test_a_search_writes_its_answer_with_one_call_and_no_approval_step(tmp_path):
    client = Counting()
    c = _app(client, tmp_path).test_client()
    msgs = _ask(c, "bus idea")
    result = next(m for m in msgs if m["type"] == "result")
    got = [m for m in msgs if m["type"] == "answer"]
    assert result["cards"] and result["answering"] and len(got) == 1 and client.plain == 1
    ans = got[0]
    assert "token" not in ans and "needs_approval" not in ans and ans["text"] and ans["cost_usd"]
    ids = {card["session_id"] for card in result["cards"]}
    assert ans["sources"] and all(s["session_id"] in ids and s["in_material"] for s in ans["sources"])
    con = spend.connect()
    try:
        rows = con.execute("SELECT model, purpose FROM page_calls WHERE page_run = ? AND purpose = 'answer'",
                           (result["run"],)).fetchall()
    finally:
        con.close()
    assert [tuple(r) for r in rows] == [(result["model"], "answer")] and ans["spend"]["run"] > 0


@needs_flask
def test_help_and_refusals_make_no_answer_call(tmp_path):
    from harness.router import Route
    for kind in ("help", "refuse"):
        client = Counting()
        route = lambda m, h, notify=None, k=kind: Route(kind=k, reason="r", rule="test", section="About Harvest")
        c = _app(client, tmp_path, route_fn=route).test_client()
        msgs = _ask(c, "how does this work")
        assert client.n == 0 and not [m for m in msgs if m["type"] == "answer"]
        assert next(m for m in msgs if m["type"] == "result")["kind"] == kind


@needs_flask
def test_go_still_needs_approval(tmp_path):
    client = Counting()
    c = _app(client, tmp_path).test_client()
    _ask(c, "bus idea")
    before = client.n
    step1 = c.post("/api/go", json={"ticked": ["raw"]}).get_json()
    assert step1["needs_approval"] and step1["token"] and client.n == before
    c.post("/api/go", json={"token": step1["token"], "approve": True})
    assert client.n > before


@needs_flask
def test_remembered_ticks_come_back_after_the_app_is_recreated(tmp_path):
    c = _app(Counting(), tmp_path).test_client()
    _ask(c, "bus idea")
    c.post("/api/go", json={"ticked": ["fmt_md", "dest_downloads", "remember"]})
    c = _app(Counting(), tmp_path).test_client()                                     # a restart: new app, new session
    assert c.get("/api/grid").get_json()["remembered"] == ["fmt_md", "dest_downloads", "remember"]
    _ask(c, "bus idea")
    c.post("/api/go", json={"ticked": ["fmt_md", "dest_downloads"]})                  # "remember" unticked
    c = _app(Counting(), tmp_path).test_client()
    assert c.get("/api/grid").get_json()["remembered"] == []
