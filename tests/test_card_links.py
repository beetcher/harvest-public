"""Order 031: the "Summary from agent" and "What was decided" results show their [S:.. M:..] marks as the order 029
"source" links, platform named, ids not in the material marked; stored results get the same when shown; written-out
files keep the ids. And a phone-width window shows the turn as a series of panels. Made-up library, scripted model
only; no real model, no network."""

import re
from pathlib import Path

import config
from frontend import card_results, export, sources
from harvest_db import spend
from tests.test_actions import (  # noqa: F401  (library is a fixture used below)
    _session,
    library,
)

STATIC = Path(__file__).resolve().parents[1] / "frontend" / "static"
HAIKU = config.MODELS["haiku"]


def _result(sid, ids):
    """A scripted result naming a message in the material and one that was not."""
    mat = card_results.material("agent_summary", "message", sid, [ids[1]])
    text = f"It was about this [S:{sid} M:{ids[1]}].\n\nAnd that [S:{sid} M:{ids[0]}]."
    return mat, text, card_results.sources(text, mat["session_id"], mat["ids"])


def test_a_new_result_shows_its_marks_as_source_links_with_the_platform():
    sid, ids = _session("claude")
    _, text, srcs = _result(sid, ids)
    view = card_results.linked({"text": text, "sources": srcs})
    a, b = view["sources"]
    assert a["href"] == sources.href(sid, ids[1]) and a["in_material"] and a["platform_label"] == "Claude"
    assert not b["in_material"] and b["platform_label"] == "Claude"      # not in the material: still a link, marked
    assert view["paragraphs"] == [[{"text": "It was about this "}, {"source": 0}, {"text": "."}],
                                  [{"text": "And that "}, {"source": 1}, {"text": "."}]]
    assert "platform_label" not in srcs[0]           # what is stored keeps the plain ids


def test_a_stored_result_gets_the_same_links_when_shown(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "SPEND_STORE", tmp_path / "spend.db")
    sid, ids = _session("chatgpt")
    mat, text, srcs = _result(sid, ids)
    con = spend.connect()
    try:
        spend.store_page_result(con, action="agent_summary", scope="message", session_id=sid,
                                material_sha256=mat["sha256"], message_ids=mat["ids"], left_out=[],
                                prompt="agent_summary_v1", model=HAIKU, page_run="r", cost=10, text=text, sources=srcs)
        row = spend.stored_page_result(con, "agent_summary", "message", sid, mat["sha256"])
        view = card_results.result_view(row, stored=True)
    finally:
        con.close()
    assert view["stored"] and view["paragraphs"][0][1] == {"source": 0}
    assert [s["platform_label"] for s in view["sources"]] == ["ChatGPT", "ChatGPT"]
    assert view["sources"][0]["href"].startswith("/source/")


def test_an_unknown_session_says_platform_unknown():
    view = card_results.linked({"text": "x [S:made-up-nowhere M:m1]",
                                "sources": [{"session_id": "made-up-nowhere", "message_id": "m1", "in_material": False}]})
    assert view["sources"][0]["platform_label"] == sources.UNKNOWN and view["paragraphs"][0][1] == {"source": 0}


def test_written_out_files_keep_the_ids():
    sid, ids = _session("claude")
    _, text, srcs = _result(sid, ids)
    view = card_results.linked({"text": text, "sources": srcs})
    doc = export.card_document("made-up question", {
        "heading": "Summary from agent", "stem": "harvest-agent-summary", "text": view["text"],
        "sources": view["sources"], "model": HAIKU, "session_id": sid, "title": "made up", "platform": "claude",
        "message_ids": [ids[1]], "notes": []})
    md = export.to_markdown(doc).decode("utf-8")
    assert f"[S:{sid} M:{ids[1]}]" in md and f"Session {sid}, message {ids[0]}" in md
    assert "/source/" not in md and "platform_label" not in md


def test_the_card_result_draws_with_the_answers_links_and_the_phone_is_panels():
    js = (STATIC / "harvest.js").read_text()
    css = (STATIC / "harvest.css").read_text()
    res = js[js.index("function result(v, docId, scope, sp)"):js.index("function spendStrip")]
    assert "drawText(b, v)" in res and "sourceItem(src" in res       # order 036: named by title, date, platform
    item = js[js.index("function sourceItem"):js.index("function drawText")]
    assert "src.platform_label" in item and "src.href" in item and "src.title" in item and "src.date" in item
    narrow = re.search(r"@media \(max-width: 1099\.98px\) \{(.*?)\n\}", css, re.DOTALL)
    assert narrow and ".hardsearch" in narrow.group(1) and ".answerbox .bubble" in narrow.group(1)
    assert re.search(r"@media \(min-width: 1100px\)", css)       # the wide window stays as order 029 has it
