"""Order 021: the answer to the question, and writing a result out as a file. Made-up library, scripted model; no
real model, no network, no real folder dialog.

The page routes need Flask; where Flask is not installed (the cloud draft) those tests skip and the rest still run."""

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import config
from frontend import actions, answer, export
from harvest_db import read, spend

HAS_FLASK = importlib.util.find_spec("flask") is not None
needs_flask = pytest.mark.skipif(not HAS_FLASK, reason="Flask is not installed here")


def _cards(query="bus", limit=5):
    """Cards as the page keeps them, from a real search of the made-up library."""
    res = read.search(query, limit=limit, mode="keyword")["results"]
    assert res, "the made-up library should match this word"
    return [{"session_id": r["session_id"], "title": r["title"], "date": r["date"], "platform": r["platform"],
             "message_ids": r["message_ids"]} for r in res]


class Scripted:
    """Answers every call with the text it is given, and remembers what it was sent."""

    def __init__(self, text):
        self.text, self.sent = text, []
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kw):
        self.sent.append(kw)
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=self.text)], stop_reason="end_turn",
                               usage=SimpleNamespace(input_tokens=1200, output_tokens=80))


# --- the answer (no Flask) -------------------------------------------------------------------------------------

def test_material_holds_the_matched_messages_with_their_ids():
    cards = _cards()
    mat = answer.material("made-up question", cards)
    assert mat["text"].startswith("Question: made-up question")
    first = cards[0]
    assert first["session_id"] in mat["ids"]
    for mid in first["message_ids"]:
        assert f"[S:{first['session_id']} M:{mid}]" in mat["text"]
        assert mid in mat["ids"][first["session_id"]]
    assert mat["chars"] == len(mat["text"]) <= answer.MATERIAL_CHARS


def test_material_stays_inside_its_budget():
    cards = _cards()
    small = answer.material("q", cards, max_chars=1500)
    assert small["chars"] <= 1500 + len("\n\n") * (len(cards) + 2)
    assert set(small["left_out"]) | set(small["sessions"]) == {c["session_id"] for c in cards}


def test_one_call_with_no_tools_and_sources_that_exist():
    cards = _cards()
    mat = answer.material("made-up question", cards)
    sid, mid = cards[0]["session_id"], cards[0]["message_ids"][0]
    client = Scripted(f"Settled: yes\nIt was about buses [S:{sid} M:{mid}], not trains [S:nope M:nope].")
    resp = answer.call(client, "anthropic", config.MODELS["haiku"], mat)
    assert len(client.sent) == 1 and "tools" not in client.sent[0]
    assert client.sent[0]["model"] == config.MODELS["haiku"] and client.sent[0]["max_tokens"] == answer.REPLY_MAX_TOKENS
    text = answer.response_text(resp)
    assert answer.settled(text) is True and not answer.body(text).startswith("Settled")
    src = answer.sources(text, mat, cards)
    assert {k: src[0][k] for k in ("session_id", "message_id", "in_material", "card", "title")} == {
        "session_id": sid, "message_id": mid, "in_material": True, "card": 1, "title": cards[0]["title"]}
    assert src[0]["href"] == f"/source/{sid}?m={mid}" and src[0]["platform_label"] in ("ChatGPT", "Claude")  # order 029
    assert src[1]["in_material"] is False and src[1]["card"] is None
    con = read.connect_ro()                                         # the id the answer names is in the library
    try:
        assert read.matched_messages(sid, [mid], conn=con)["messages"]
    finally:
        con.close()


def test_a_question_the_matches_cannot_settle_says_so():
    text = "Settled: no\nThe material is about buses, not the budget."
    assert answer.settled(text) is False
    assert answer.body(text).startswith(answer.NOT_SETTLED)
    assert answer.settled("no first line") is None


def test_the_estimate_covers_exactly_one_call(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "SPEND_STORE", tmp_path / "spend.db")
    con = spend.connect()
    try:
        est = answer.estimate(con, config.MODELS["haiku"], answer.material("q", _cards()))
    finally:
        con.close()
    assert est["calls"] == 1 and est["max_calls"] == 1 and est["reply_tokens_max"] == answer.REPLY_MAX_TOKENS
    assert est["priced"] and "one call" in est["covers"]


def test_the_demo_model_answers_without_tools():
    pytest.importorskip("anthropic")                                # the demo model builds Anthropic types
    from frontend.demo_model import DemoClient
    cards = _cards()
    mat = answer.material("q", cards)
    text = answer.response_text(answer.call(DemoClient(delay=0), "anthropic", "demo", mat))
    assert answer.settled(text) is True and answer.sources(text, mat, cards)[0]["in_material"]


# --- writing files (no Flask) ----------------------------------------------------------------------------------

def _doc():
    cards = _cards()
    ans = {"text": "It was about buses.", "model": "made-up-model",
           "sources": [{"session_id": cards[0]["session_id"], "message_id": "m1", "in_material": True, "card": 1,
                        "title": cards[0]["title"]}]}
    return export.document("made-up question", ans, cards)


def test_registry_has_todds_formats_and_destinations():
    by_id = {a["id"]: a for a in actions.registry()}
    for i in ("fmt_docx", "fmt_pdf", "fmt_md", "dest_downloads", "dest_folder"):
        assert by_id[i]["built"] is True and by_id[i]["paid"] is False
    assert [a["id"] for a in actions.registry() if a["group"] == "format"] == ["fmt_docx", "fmt_pdf", "fmt_md"]
    assert by_id["dest_email"]["built"] is False


def test_each_format_writes_a_readable_file_and_never_overwrites(tmp_path):
    import docx
    doc = _doc()
    dialog = []
    first = export.write(doc, ["fmt_docx", "fmt_pdf", "fmt_md", "dest_downloads"],
                         choose=lambda: dialog.append(1), downloads=lambda: tmp_path)
    assert dialog == [] and len(first) == 3                                   # no dialog without "a folder I choose"
    by_ext = {p.rsplit(".", 1)[1]: p for p in first}
    assert "made-up question" in Path(by_ext["md"]).read_text(encoding="utf-8")
    assert any("made-up question" in p.text for p in docx.Document(by_ext["docx"]).paragraphs)
    assert Path(by_ext["pdf"]).read_bytes()[:5] == b"%PDF-"
    import datetime as dt
    now = dt.datetime(2026, 12, 14, 9, 0, 0, tzinfo=dt.timezone.utc)
    a = export.write(doc, ["fmt_md", "dest_downloads"], downloads=lambda: tmp_path, now=now)
    b = export.write(doc, ["fmt_md", "dest_downloads"], downloads=lambda: tmp_path, now=now)
    assert a != b and b[0].endswith("-2.md") and Path(a[0]).read_bytes() == Path(b[0]).read_bytes()


def test_the_folder_dialog_is_used_only_for_a_folder_i_choose(tmp_path):
    picked = tmp_path / "picked"
    picked.mkdir()
    calls = []

    def choose():
        calls.append(1)
        return picked

    paths = export.write(_doc(), ["fmt_md", "dest_folder"], choose=choose,
                         downloads=lambda: pytest.fail("Downloads not ticked"))
    assert calls == [1] and paths[0].startswith(str(picked))


def test_a_dialog_that_cannot_be_shown_writes_nothing(tmp_path):
    def cannot():
        raise export.CannotWrite("The folder dialog can only be shown on a Mac. Nothing was written.")
    with pytest.raises(export.CannotWrite, match="Nothing was written"):
        export.write(_doc(), ["fmt_md", "dest_downloads", "dest_folder"], choose=cannot, downloads=lambda: tmp_path)
    assert list(tmp_path.iterdir()) == []                                     # not even the Downloads copy
    with pytest.raises(export.CannotWrite, match="format and a destination"):
        export.write(_doc(), ["fmt_md"], downloads=lambda: tmp_path)


def test_the_real_dialog_refuses_off_a_mac(monkeypatch):
    monkeypatch.setattr(export.sys, "platform", "linux")
    with pytest.raises(export.CannotWrite, match="only be shown on a Mac"):
        export.choose_folder()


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
def test_no_answer_call_without_approval_and_then_one_logged_call():
    client = Counting()
    c = _app(client).test_client()
    assert c.post("/api/answer", json={}).status_code == 400                        # no search yet
    result = _search(c)
    before = client.n
    sonnet = config.MODELS["sonnet"]
    step1 = c.post("/api/answer", json={"model": sonnet}).get_json()
    assert step1["needs_approval"] and step1["estimate"]["calls"] == 1 and client.n == before
    assert c.post("/api/answer", json={"token": "wrong", "approve": True}).status_code == 409 and client.n == before
    assert c.post("/api/answer", json={"token": step1["token"], "approve": False}).get_json()["cancelled"]
    assert client.n == before
    step1 = c.post("/api/answer", json={"model": sonnet}).get_json()
    done = c.post("/api/answer", json={"token": step1["token"], "approve": True}).get_json()
    assert client.n == before + 1 and client.models[-1] == sonnet
    ids = {card["session_id"] for card in result["cards"]}
    assert done["sources"] and all(s["session_id"] in ids and s["in_material"] for s in done["sources"])
    con = spend.connect()
    try:
        row = con.execute("SELECT model, purpose FROM page_calls WHERE page_run = ? AND purpose = 'answer'",
                          (result["run"],)).fetchall()
    finally:
        con.close()
    # order 026: the search already wrote its own answer (the search's model); the old two-step route adds one more
    assert [tuple(r) for r in row] == [(result["model"], "answer"), (sonnet, "answer")]


@needs_flask
def test_go_with_a_format_and_a_destination_writes_free_and_then_the_answer(tmp_path):
    client = Counting()
    picked = []
    c = _app(client, downloads_dir=lambda: tmp_path,
             choose_folder=lambda: picked.append(1) or tmp_path).test_client()
    _search(c)
    before = client.n
    assert c.post("/api/go", json={"ticked": ["fmt_md"]}).status_code == 400        # a format alone
    r = c.post("/api/go", json={"ticked": ["fmt_md", "fmt_docx", "dest_downloads"]}).get_json()
    assert r["free"] and len(r["written"]) == 2 and client.n == before and picked == []
    tok = c.post("/api/answer", json={}).get_json()["token"]
    c.post("/api/answer", json={"token": tok, "approve": True})
    r = c.post("/api/go", json={"ticked": ["fmt_md", "dest_folder"]}).get_json()
    assert picked == [1] and "scripted answer" in Path(r["written"][0]).read_text(encoding="utf-8")
    assert len(list(tmp_path.iterdir())) == 3                                        # nothing overwritten


@needs_flask
def test_the_answer_route_needs_the_login():
    c = _app(Counting(), password="made-up-password", sleep=lambda s: None).test_client()
    assert c.post("/api/answer", json={}).status_code == 401
    assert c.post("/api/go", json={"ticked": ["fmt_md", "dest_downloads"]}).status_code == 401
