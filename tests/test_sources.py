"""Order 029: the answer's source marks become "source" links that open the raw message (or the whole session), each
names its platform from the library's records, and the answer sits beside the Hard Search box and the cards on a wide
window. Made-up library, scripted model only; no real model, no network.

The page routes need Flask; where Flask is not installed (the cloud draft) those tests skip and the rest still run."""

import importlib.util
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

import config
from frontend import answer, sources
from harvest_db import embed, import_zip, read

HAS_FLASK = importlib.util.find_spec("flask") is not None
needs_flask = pytest.mark.skipif(not HAS_FLASK, reason="Flask is not installed here")
ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "frontend" / "static"


def _cards(query="bus", limit=5):
    res = read.search(query, limit=limit, mode="keyword")["results"]
    assert res, "the made-up library should match this word"
    return [{"session_id": r["session_id"], "title": r["title"], "date": r["date"], "platform": r["platform"],
             "message_ids": r["message_ids"]} for r in res]


class Scripted:
    def __init__(self, text):
        self.text, self.sent = text, []
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kw):
        self.sent.append(kw)
        text = self.text(kw["messages"][-1]["content"]) if callable(self.text) else self.text
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)], stop_reason="end_turn",
                               usage=SimpleNamespace(input_tokens=900, output_tokens=60))


def _scripted_answer():
    """One answer from a scripted model over the made-up library: a message mark, a whole-session mark, the same mark
    twice and a mark for an id that was not in the material."""
    cards = _cards()
    sid, mid = cards[0]["session_id"], cards[0]["message_ids"][0]
    text = (f"Settled: yes\nIt was about buses [S:{sid} M:{mid}]. The whole chat is here [S:{sid}].\n\n"
            f"Said again [S:{sid} M:{mid}], and once from nowhere [S:{sid} M:made-up-missing].")
    client = Scripted(text)
    ans = answer.write("made-up question", cards, config.MODELS["haiku"], lambda provider: client, sink=None)
    return ans, cards, sid, mid, client


# --- marks become links (no Flask) -------------------------------------------------------------------------------

def test_each_mark_is_a_source_part_and_plain_words_stay_words():
    srcs = [{"session_id": "s1", "message_id": "m1"}, {"session_id": "s1", "message_id": None}]
    paras = sources.paragraphs("One [S:s1 M:m1] two [S:s1].\n\nThree [S:s1 M:m1]", srcs)
    assert paras == [[{"text": "One "}, {"source": 0}, {"text": " two "}, {"source": 1}, {"text": "."}],
                     [{"text": "Three "}, {"source": 0}]]
    # a mark with no source entry is left as the words it was, never dropped
    assert sources.paragraphs("x [S:zz M:yy]", []) == [[{"text": "x "}, {"text": "[S:zz M:yy]"}]]


def test_a_scripted_answer_has_one_call_and_links_for_every_mark():
    ans, _, sid, mid, client = _scripted_answer()
    assert len(client.sent) == 1
    keys = [(s["session_id"], s["message_id"]) for s in ans["sources"]]
    assert keys == [(sid, mid), (sid, None), (sid, "made-up-missing")]          # once each, in order
    first, whole, missing = ans["sources"]
    assert first["in_material"] and first["href"] == f"/source/{sid}?m={mid}" and first["card"] == 1
    assert whole["in_material"] and whole["href"] == f"/source/{sid}"
    assert missing["in_material"] is False                                     # marked, not hidden
    assert missing["href"] == f"/source/{sid}?m=made-up-missing"
    sources_in_text = [p["source"] for para in ans["paragraphs"] for p in para if "source" in p]
    assert sources_in_text == [0, 1, 0, 2]
    assert not any("[S:" in p.get("text", "") for para in ans["paragraphs"] for p in para)
    assert "[S:" in ans["text"]                                                # the text keeps the ids (files too)


def test_each_source_names_its_platform_from_the_library():
    ans, _, sid, *_ = _scripted_answer()
    con = read.connect_ro()
    try:
        row = con.execute("SELECT platform, kind FROM sessions WHERE platform_session_id = ?", (sid,)).fetchone()
    finally:
        con.close()
    want = sources.label(row["platform"], row["kind"])
    assert want in ("ChatGPT", "Claude")
    assert all(s["platform_label"] == want and s["platform"] == read._platform(row["platform"])
               for s in ans["sources"])


def test_a_session_the_library_does_not_hold_has_no_platform():
    o = sources.origins(["made-up-no-such-session"])["made-up-no-such-session"]
    assert o == {"platform": None, "kind": None, "label": sources.UNKNOWN, "found": False, "title": None, "date": None}


def test_platform_names_by_kind():
    assert sources.label("chatgpt", "chat") == "ChatGPT"
    assert sources.label("anthropic", "chat") == "Claude"
    assert sources.label("claude", "code_session") == "Claude Code cloud"
    assert sources.label("claude", "channel") == "Claude Code cloud channel"
    assert sources.label("claude", "made_up_kind") == "Claude (made up kind)"
    assert sources.label(None, None) == sources.UNKNOWN


def test_claude_code_cloud_sessions_are_named_by_kind(tmp_path, monkeypatch):
    """A made-up library with the order 027 cloud files in it: their sessions are platform claude, named by kind."""
    from tests.test_claude_cloud import zips
    monkeypatch.setenv("HARVEST_LIBRARY", str(tmp_path / "library"))
    (tmp_path / "zips").mkdir()
    dbp = str(tmp_path / "library" / "harvest.db")
    assert import_zip.main([str(p) for p in zips(tmp_path / "zips").values()] + ["--db", dbp]) == 0
    assert embed.main(["--db", dbp]) == 0
    con = read.connect_ro(dbp)
    try:
        sid = con.execute("SELECT platform_session_id FROM sessions WHERE kind = 'code_session' "
                          "ORDER BY session_key LIMIT 1").fetchone()[0]
        chat = con.execute("SELECT platform_session_id FROM sessions WHERE kind = 'chat' "
                           "ORDER BY session_key LIMIT 1").fetchone()[0]
        got = sources.origins([sid, chat], conn=con)
        assert got[sid]["label"] == "Claude Code cloud" and got[sid]["platform"] == "claude"
        assert got[chat]["label"] == "Claude"
        mat = {"ids": {}}
        srcs = answer.sources(f"Made up [S:{sid}] and [S:{chat}].", mat, [], conn=con)
        assert [s["platform_label"] for s in srcs] == ["Claude Code cloud", "Claude"]
    finally:
        con.close()


# --- the source page's content (no Flask) ------------------------------------------------------------------------

def test_the_source_view_is_the_raw_message_or_the_whole_session(monkeypatch):
    cards = _cards()
    sid, mid = cards[0]["session_id"], cards[0]["message_ids"][0]
    con = read.connect_ro()
    try:
        stored = con.execute("SELECT m.text FROM messages m JOIN sessions s USING (session_key) "
                             "WHERE s.platform_session_id = ? AND m.platform_message_id = ?", (sid, mid)).fetchone()[0]
        total = con.execute("SELECT COUNT(*) FROM messages m JOIN sessions s USING (session_key) "
                            "WHERE s.platform_session_id = ?", (sid,)).fetchone()[0]
    finally:
        con.close()
    one = sources.view(sid, mid)
    assert not one.get("error") and [m["message_id"] for m in one["messages"]] == [mid]
    assert one["messages"][0]["text"] == stored                                 # nothing rewritten
    assert one["label"] in ("ChatGPT", "Claude") and one["whole"] == f"/source/{sid}"
    whole = sources.view(sid)
    assert whole["total"] == total and len(whole["messages"]) == min(total, sources.SESSION_PAGE)
    monkeypatch.setattr(sources, "SESSION_PAGE", 1)
    paged = sources.view(sid, page=2)
    assert paged["pages"] == total and paged["page"] == 2 and len(paged["messages"]) == 1
    assert "error" in sources.view(sid, "made-up-missing")
    assert "error" in sources.view("made-up-no-such-session")


def test_the_source_page_template_escapes_the_text():
    import jinja2
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(str(ROOT / "frontend" / "templates")), autoescape=True)
    env.globals["url_for"] = lambda endpoint, filename="": f"/static/{filename}"
    v = {"session_id": "s1", "title": "Made up <b>title</b>", "label": "ChatGPT", "message_id": "m1",
         "whole": "/source/s1", "page": 1, "pages": 1, "total": 1,
         "messages": [{"message_id": "m1", "role": "user", "created_at": "2026-01-01", "on_main_path": True,
                       "text": "Made up <script>alert(1)</script> words"}]}
    html = env.get_template("source.html").render(v=v)
    assert "<script>alert" not in html and "&lt;script&gt;" in html and "ChatGPT" in html
    assert 'href="/source/s1"' in html


# --- the page's script and layout (no browser here: the Mac run checks them by eye) -------------------------------

def test_the_page_draws_marks_as_links_and_puts_the_answer_beside_the_cards():
    js = (STATIC / "harvest.js").read_text()
    css = (STATIC / "harvest.css").read_text()
    assert "function sourceLink(src)" in js and "a.target = '_blank'" in js
    # Order 034 replaced order 029's two columns with three panels; the answer and cards bodies keep their names.
    assert "'answercol'" in js and "'cardcol'" in js and "(turn.steer || turn.cardcol || turn.results).append(box)" in js
    wide = re.search(r"@media \(min-width: 1100px\) \{(.*?)\n\}", css, re.DOTALL)
    assert wide and "grid-template-columns" in wide.group(1) and "overflow: auto" in wide.group(1)


# --- the page (needs Flask) ---------------------------------------------------------------------------------------

def _app(**kw):
    from frontend.demo_model import DemoClient
    from frontend.webapp import create_app
    from harness.agent import Harness
    return create_app(kw.pop("harness", None) or Harness(client=DemoClient(delay=0)), **kw)


@needs_flask
def test_the_source_route_shows_the_raw_message():
    cards = _cards()
    sid, mid = cards[0]["session_id"], cards[0]["message_ids"][0]
    c = _app().test_client()
    r = c.get(f"/source/{sid}?m={mid}")
    assert r.status_code == 200 and f"message {mid}" in r.get_data(as_text=True)
    assert c.get(f"/source/{sid}").status_code == 200
    assert c.get("/source/made-up-no-such-session").status_code == 404


@needs_flask
def test_the_source_route_needs_the_login():
    sid = _cards()[0]["session_id"]
    r = _app(password="made-up-password", sleep=lambda s: None).test_client().get(f"/source/{sid}")
    assert r.status_code in (302, 401)


def test_a_whole_session_source_writes_out_without_a_message_id():
    from frontend import export
    ans, cards, sid, *_ = _scripted_answer()
    lines = [t for kind, t in export._lines(export.document("made-up question", ans, cards)) if kind == "li"]
    assert f"Session {sid}, the whole session (result 1: {cards[0]['title']})" in lines
    assert not any("message None" in t for t in lines)
