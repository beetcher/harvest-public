"""Order 020: the steering grid, on the made-up library with a scripted model. No real model, no network.

The page routes need Flask; where Flask is not installed (the cloud draft) those tests skip and the rest still run."""

import datetime as dt
import importlib.util
import json
import sqlite3
from types import SimpleNamespace

import pytest

import config
from frontend import actions, grid
from harvest_db import spend

HAS_FLASK = importlib.util.find_spec("flask") is not None
needs_flask = pytest.mark.skipif(not HAS_FLASK, reason="Flask is not installed here")


@pytest.fixture
def sp(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "SPEND_STORE", tmp_path / "spend" / "spend.db")
    c = spend.connect()
    yield c
    c.close()


# --- the registry and the grid (no Flask) ----------------------------------------------------------------------

def test_every_entry_has_a_group_and_the_named_ones_are_there():
    reg = actions.registry()
    assert all(a["group"] in actions.GROUPS for a in reg)
    by_id = {a["id"]: a for a in reg}
    for i in ("dest_email", "chase_hard", "side_threads"):                              # Todd named these; not built
        assert by_id[i]["built"] is False
    assert by_id["remember"]["built"] is True and by_id["remember"]["group"] == "option"
    assert [a["id"] for a in reg if a["group"] == "format"] == ["fmt_docx", "fmt_pdf", "fmt_md"]   # order 021
    assert [a["id"] for a in actions.card_actions() if a["built"]] == ["raw", "bundle", "original", "files",
                                                                         "agent_summary", "decided", "carry_forward"]
    assert actions.run("remember", {"session_id": "x"})[1] == 404                       # an option is not a card action


def test_grid_shows_every_entry_and_an_added_one_with_no_page_change(monkeypatch):
    d = grid.payload(["remember", "no-such"], None)
    assert [a["id"] for a in d["entries"]] == [a["id"] for a in actions.ACTIONS]
    assert d["remembered"] == ["remember"] and d["groups"][:5] == actions.GROUPS
    added = {"id": "made_up", "label": "Made up", "group": "a new group", "paid": None, "built": False}
    monkeypatch.setattr(actions, "ACTIONS", actions.ACTIONS + [added])
    d = grid.payload([], None)
    assert added in d["entries"] and "a new group" in d["groups"]


def test_go_message_carries_question_results_and_every_tick():
    ticked, unknown = grid.check_ticks(["dest_email", "raw", "nope", "raw"])
    assert [a["id"] for a in ticked] == ["raw", "dest_email"] and unknown == ["nope"]
    msg = grid.go_message("made-up question", ["s1", "s2"], ticked)
    body = json.loads(msg.split("```json\n", 1)[1].rsplit("```", 1)[0])
    assert body["question"] == "made-up question" and body["result_ids"] == ["s1", "s2"]
    assert [t["id"] for t in body["ticked"]] == ["raw", "dest_email"] and body["not_built"] == ["dest_email"]
    assert "not built yet" in msg


def test_remember_keeps_ticks_only_when_ticked():
    ch = grid.Choices()
    ch.save_or_clear(["raw", "remember"])
    assert ch.get() == ["raw", "remember"]
    ch.save_or_clear(["raw"])
    assert ch.get() == []


# --- the spend store (no Flask) --------------------------------------------------------------------------------

def test_page_calls_give_the_three_figures(sp):
    model = config.MODELS["haiku"]
    now = dt.datetime.now(dt.timezone.utc)
    old = (now - dt.timedelta(days=9)).isoformat(timespec="seconds")
    c1 = spend.log_page_call(sp, page_run="r1", purpose="search", model=model,
                             usage=SimpleNamespace(input_tokens=1000, output_tokens=100))
    c2 = spend.log_page_call(sp, page_run="r1", purpose="go", model=model, bundle="s1",
                             usage={"input_tokens": 2000, "output_tokens": 50})
    c3 = spend.log_page_call(sp, page_run="r0", purpose="go", model=model, bundle="s1", at=old,
                             usage={"input_tokens": 500, "output_tokens": 0})
    assert c1 > 0 and c2 > 0 and c3 > 0
    got = spend.page_spend(sp, "r1", ["s1", "s9"])
    assert got["run"] == c1 + c2 and got["bundle"] == c2 + c3 and got["last_days"] == c1 + c2   # the 9-day-old one is out
    unpriced = spend.log_page_call(sp, page_run="r2", purpose="go", model="made-up-model", usage={"input_tokens": 9})
    row = sp.execute("SELECT status, input_tokens FROM page_calls WHERE page_run = 'r2'").fetchone()
    assert unpriced == 0 and tuple(row) == ("unpriced", 9)
    with pytest.raises(sqlite3.IntegrityError, match="keeps every row"), sp:
        sp.execute("DELETE FROM page_calls")                                           # insert-only, like calls


def test_estimate_prices_the_first_call(sp):
    est = grid.estimate(sp, config.MODELS["haiku"], 4000, 8000, 8)
    assert est["priced"] and est["prompt_tokens"] == 1000 and est["first_call_microusd"] > 0
    assert grid.estimate(sp, "made-up-model", 4000, 8000, 8)["first_call_usd"] is None


def test_the_harness_hands_every_model_call_to_the_sink(monkeypatch):
    from harness import agent
    calls = iter([SimpleNamespace(content=[SimpleNamespace(type="text", text="done")], stop_reason="end_turn",
                                  usage=SimpleNamespace(input_tokens=7, output_tokens=3))])
    h = agent.Harness(client=SimpleNamespace(messages=SimpleNamespace(create=lambda **k: next(calls))))
    h._loop = object()                          # no MCP server: this turn asks for no tool
    seen = []
    h.usage_sink = lambda model, usage: seen.append((model, usage.input_tokens, usage.output_tokens))
    r = h.run_turn([{"role": "user", "content": "q"}], model=config.MODELS["haiku"])
    assert r.answer == "done" and seen == [(config.MODELS["haiku"], 7, 3)]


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


@needs_flask
def test_go_needs_approval_and_then_the_ticks_reach_the_loop():
    client = Counting()
    c = _app(client).test_client()
    assert c.post("/api/go", json={"ticked": ["raw"]}).status_code == 400          # no search yet
    lines = [json.loads(x) for x in c.post("/api/ask", json={"question": "bus idea"}).get_data(as_text=True).split("\n")
             if x.strip()]
    result = next(x for x in lines if x["type"] == "result")
    assert result["cards"] and result["run"]
    g = c.get("/api/grid").get_json()
    assert [a["id"] for a in g["entries"]] == [a["id"] for a in actions.ACTIONS]
    con = spend.connect()
    try:
        logged = con.execute("SELECT COALESCE(SUM(cost_microusd), 0), COUNT(*) FROM page_calls WHERE page_run = ?",
                             (result["run"],)).fetchone()
    finally:
        con.close()
    assert logged[1] == client.n and g["spend"]["run"] == logged[0]                  # every page call, in the strip
    before = client.n
    step1 = c.post("/api/go", json={"ticked": ["raw", "dest_email"]}).get_json()
    assert step1["needs_approval"] and step1["not_built"] == ["dest_email"] and client.n == before
    assert c.post("/api/go", json={"token": "wrong", "approve": True}).status_code == 409 and client.n == before
    assert c.post("/api/go", json={"token": step1["token"], "approve": False}).get_json()["cancelled"]
    assert client.n == before                                                        # no yes, no call
    step1 = c.post("/api/go", json={"ticked": ["raw", "dest_email"]}).get_json()
    done = c.post("/api/go", json={"token": step1["token"], "approve": True}).get_json()
    assert client.n > before and done["ticked"] == ["raw", "dest_email"] and done["spend"]["run"] >= g["spend"]["run"]


@needs_flask
def test_the_go_message_reaches_the_loop():
    from frontend.demo_model import DemoClient
    from frontend.webapp import create_app
    from harness.agent import Harness
    seen = []

    class Spy(Harness):
        captured: list = []

        def run_turn(self, history, model=None, **kw):
            seen.append(history[-1]["content"])
            return super().run_turn(history, model=model, **kw)

    c = create_app(Spy(client=DemoClient(delay=0)), demo=True).test_client()
    c.post("/api/ask", json={"question": "bus idea"}).get_data()
    tok = c.post("/api/go", json={"ticked": ["side_threads", "bundle"]}).get_json()["token"]
    c.post("/api/go", json={"token": tok, "approve": True})
    assert len(seen) == 2 and '"side_threads"' in seen[1] and '"bundle"' in seen[1] and "bus idea" in seen[1]


@needs_flask
def test_remembered_ticks_come_back_and_unremembered_do_not():
    c = _app(Counting()).test_client()
    c.post("/api/ask", json={"question": "bus idea"}).get_data()
    c.post("/api/go", json={"ticked": ["raw", "remember"]})
    c.post("/api/ask", json={"question": "bus idea again"}).get_data()
    assert c.get("/api/grid").get_json()["remembered"] == ["raw", "remember"]
    c.post("/api/go", json={"ticked": ["raw"]})
    c.post("/api/ask", json={"question": "bus idea once more"}).get_data()
    assert c.get("/api/grid").get_json()["remembered"] == []


@needs_flask
def test_the_new_routes_need_the_login():
    c = _app(Counting(), password="made-up-password", sleep=lambda s: None).test_client()
    assert c.get("/api/grid").status_code == 401
    assert c.post("/api/go", json={"ticked": ["raw"]}).status_code == 401
