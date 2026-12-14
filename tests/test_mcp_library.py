"""Order 015: every MCP tool through the server module, reading a made-up Harvest Library. Fake embedder, no model."""

import hashlib
import importlib.util
import json
import sqlite3
import sys
import types

import pytest

# The cloud build box has no sqlite_vec. The library tools never use it; a bare stand-in lets any module that imports
# it load there. On the Mac the real one is used.
REAL_VEC = importlib.util.find_spec("sqlite_vec") is not None
if not REAL_VEC:
    sys.modules.setdefault("sqlite_vec", types.ModuleType("sqlite_vec"))
# Same for mcp 1.x's FastMCP (the cloud box has mcp 2.x): its tool() decorator returns the function unchanged.
try:
    from mcp.server.fastmcp import FastMCP  # noqa: F401
except ImportError:
    class _FastMCP:
        def __init__(self, *a, **kw):
            pass

        def tool(self, *a, **kw):
            return lambda fn: fn
    sys.modules["mcp.server.fastmcp"] = types.SimpleNamespace(FastMCP=_FastMCP)

import config
from harvest_db import embed, import_zip, spend, summaries
from tests.test_claude_import import conversations, make
from tests.test_harvest_db import conv_a, node

HOUR = 3600.0


def conv_gap():
    """Two talks in one session, three hours apart: two conversations under time-2h."""
    m = {"root": {"id": "root", "message": None, "parent": None, "children": ["g1"]}}
    for nid, parent, role, words, t in [
            ("g1", "root", "user", "Sketch a made up wombat feeder for the yard.", 1000.0),
            ("g2", "g1", "assistant", "A wombat feeder on a low post with a roof.", 1001.0),
            ("g3", "g2", "user", "Back again: what paint for the wombat feeder?", 1000.0 + 3 * HOUR),
            ("g4", "g3", "assistant", "Use a water based outdoor paint.", 1001.0 + 3 * HOUR)]:
        m[nid] = node(nid, parent, role, {"content_type": "text", "parts": [words]}, t)
    return {"id": "gap-1", "conversation_id": "gap-1", "title": "Wombat feeder", "create_time": 1000.0,
            "update_time": 1001.0 + 3 * HOUR, "current_node": "g4", "mapping": m}


class FakeModel:
    """One canned reply; no anthropic package needed."""
    def __init__(self, words):
        reply = types.SimpleNamespace(content=[types.SimpleNamespace(type="text", text=words)], stop_reason="end_turn",
                                      usage=types.SimpleNamespace(input_tokens=10, output_tokens=5))
        self.messages = types.SimpleNamespace(create=lambda **kw: reply)


def call(fn, *a, **kw):
    return json.loads(fn(*a, **kw))


@pytest.fixture
def lib(tmp_path, monkeypatch):
    monkeypatch.setenv("HARVEST_LIBRARY", str(tmp_path / "library"))
    monkeypatch.setenv("HARVEST_EMBEDDER", "fake")
    monkeypatch.setattr(config, "MIN_FREE_GB", 0.0)
    dbp = str(tmp_path / "library" / "harvest.db")
    gpt = make(tmp_path / "gpt.zip", {"conversations-000.json": [conv_a(), conv_gap()]})
    assert import_zip.main([str(gpt), "--db", dbp]) == 0
    assert import_zip.main([str(make(tmp_path / "conversations-000.zip", {"conversations.json": conversations()})),
                            "--db", dbp]) == 0
    sp = tmp_path / "spend" / "spend.db"
    sc = spend.connect(sp)
    spend.store_result(sc, platform="anthropic", session_export_id="conv-1", text="Made up quokka garden summary.",
                       topics=[{"title": "Beds", "text": "raised boxes", "messages": ["h1", "a1"]}],
                       account="acct", recipe="structured-v1", model="claude-haiku-5-5", input_fingerprint="fp",
                       prompt_sha256=None, generated_at="2026-12-01T00:00:00+00:00", run_id=None)
    sc.close()
    assert summaries.main(["--db", dbp, "--spend", str(sp)]) == 0
    assert embed.main(["--db", dbp]) == 0
    return tmp_path / "library"


def _hashes(d):
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(d.glob("*.db"))}


def test_every_tool_reads_the_library(lib):
    from harvest_db import distill, read
    from mcp_server import server as srv

    before = _hashes(lib)
    assert set(before) == {"harvest.db", "harvest-derived.db"}

    hits = call(srv.search_semantic, "wombat feeder paint", 5)
    assert hits["results"][0]["thread_id"] == hits["results"][0]["session_id"] == "gap-1"
    assert len({h["thread_id"] for h in hits["results"]}) == len(hits["results"])
    kw = call(srv.search_keyword, "quokka", 5)
    assert [h["session_id"] for h in kw["results"]] == ["conv-1"] and kw["results"][0]["matched_summary"]

    th = call(srv.get_thread, "gap-1", 40)
    assert th["thread_id"] == "gap-1" and th["message_count"] == 4 and th["messages"][0]["message_id"] == "g1"
    m = call(srv.get_session_map, "gap-1")
    assert [c["messages"] for c in m["conversations"]] == [2, 2]
    assert m["conversations"][1]["silence_before_minutes"] == 180.0
    ids = [c["conv_id"] for c in m["conversations"]]
    assert [c["conv_id"] for c in call(srv.get_session_map, "gap-1")["conversations"]] == ids   # stable
    assert call(srv.get_session_map, "conv-1")["summary"] == "Made up quokka garden summary."

    ls = call(srv.list_sessions, platform="claude")
    assert {r["session_id"] for r in ls["results"]} == {"conv-1", "conv-2"}
    assert call(srv.list_sessions, title_contains="wombat")["results"][0]["conversations"] == 2

    su = call(srv.get_session_summary, "conv-1")
    assert {s["source"] for s in su["summaries"]} == {"claude-export", "claude-haiku-5-5"}
    model = next(s for s in su["summaries"] if s["source"] == "claude-haiku-5-5")
    assert model["topics"][0]["message_ids"] == ["h1", "a1"]
    assert "no summary" in call(srv.get_session_summary, "gap-1")["note"]

    # Clean leaves out what stn leaves out: the bare "okay", the thoughts and recap placeholders.
    hut = call(srv.get_session_map, "conv-a")["conversations"][0]["conv_id"]
    clean, raw = call(srv.open_conversation, hut, "clean"), call(srv.open_conversation, hut, "raw")
    assert clean["messages_hidden"].get("confirmation") == 1 and clean["messages_hidden"].get("placeholder") == 2
    assert "okay" not in clean["text"].split() and raw["messages_shown"] == raw["messages_total"]
    assert "[image uploaded: trailmap.png]" in clean["text"]
    c1 = call(srv.open_conversation, call(srv.get_session_map, "conv-1")["conversations"][0]["conv_id"], "clean")
    assert c1["messages_hidden"].get("retry") == 1 and "first try, edited away" not in c1["text"]

    arts = call(srv.find_artifacts, session_id="conv-1")
    assert arts["total"] >= 1 and all(a["session_id"] for a in arts["results"])
    plan = next(a for a in call(srv.find_artifacts, name_contains="plan")["results"])
    got = call(srv.get_artifact, plan["artifact_id"])
    assert got["file_text"] == "made up plan" and got["links"]

    d = call(srv.deliver, session_id="gap-1")
    assert [x["conv_id"] for x in d["delivered"]] == ids and "water based" in d["text"]
    assert call(srv.deliver, conversation_ids=[ids[0]])["delivered"][0]["conv_id"] == ids[0]

    distill.set_client(FakeModel("Core idea: a wombat feeder."))
    try:
        dt = call(srv.distill_thread, "gap-1", "paint")
    finally:
        distill.set_client(None)
    assert dt["thread_id"] == "gap-1" and dt["message_count"] == 4 and "wombat" in dt["distillation"]
    dz = call(srv.search_distillations, "wombat")      # order 017: the library's store; none here until --rekey
    assert dz["results"] == [] and "--rekey" in dz["error"]

    assert "error" in call(srv.get_thread, "no-such-session")
    with pytest.raises(sqlite3.OperationalError):   # read-only: the connection refuses writes
        read.connect_ro().execute("DELETE FROM sessions")
    assert _hashes(lib) == before                                    # the database files are unchanged


# --- order 016: the cap, the agent and the cards on the library ---------------------------------------------------

def test_every_tool_result_is_whole_json_under_the_cap(lib, monkeypatch):
    from mcp_server import server as srv
    ids = [c["conv_id"] for c in call(srv.get_session_map, "gap-1")["conversations"]]
    monkeypatch.setattr(config, "TOOL_RESULT_MAX_CHARS", 700)
    outs = [srv.search_semantic("wombat feeder paint", 20), srv.search_keyword("wombat", 20), srv.get_thread("gap-1"),
            srv.list_sessions(limit=50), srv.get_session_map("conv-1"), srv.get_session_summary("conv-1"),
            srv.open_conversation(ids[0], "raw"), srv.find_artifacts(), srv.deliver(session_id="gap-1"),
            srv.get_thread("no-such-session")]
    for text in outs:
        assert len(text) <= 700
        json.loads(text)                                 # never cut mid-way
    assert any("cut" in json.loads(t) for t in outs)


def test_fit_says_what_was_left_out():
    from harvest_db.read import fit
    text, cut = fit({"messages": [{"text": "w" * 900} for _ in range(40)], "title": "t"}, 8000, "page on")
    d = json.loads(text)
    assert cut and len(text) <= 8000 and d["title"] == "t"
    assert d["cut"]["lists"]["messages"] == f"kept the first {len(d['messages'])} of 40"
    assert d["cut"]["to_get_more"] == "page on"
    text, cut = fit({"text": "é\n" * 20000}, 8000)
    assert cut and 4000 < len(text) <= 8000 and json.loads(text)["cut"]["texts_shortened"] == ["text"]
    assert fit({"a": 1}, 8000) == ('{"a": 1}', False)


def _reply(*blocks, stop="tool_use"):
    return types.SimpleNamespace(content=list(blocks), stop_reason=stop,
                                 usage=types.SimpleNamespace(input_tokens=10, output_tokens=5))


def _use(name, args):
    return types.SimpleNamespace(type="tool_use", id=f"tu-{name}", name=name, input=args)


def test_agent_runs_a_scripted_turn_over_the_library_and_cards_build_from_it(lib):
    """The harness loop with the server's tools called in-process (the cloud box has mcp 2.x; on the Mac the
    subprocess tests in test_mcp_and_harness.py do the same through stdio)."""
    from harness.agent import Harness
    from mcp_server import server as srv

    class InProcess(Harness):
        def start(self):
            self.captured = []
            self.tools = [{"name": n, "description": getattr(srv, n).__doc__, "input_schema": {}}
                          for n in ("search_semantic", "search_keyword", "get_session_summary", "get_thread")]
            return self

        def call_tool(self, name, args):
            text = getattr(srv, name)(**args)
            if name.startswith("search_"):
                self.captured.append((name, text))
            return text, "error" in json.loads(text)

    def answer(_req):
        return _reply(types.SimpleNamespace(type="text", text="Wombat feeder (1970-01-01): water based paint. id: gap-1"),
                      stop="end_turn")

    steps = [_reply(_use("search_semantic", {"query": "wombat feeder paint", "limit": 5})),
             _reply(_use("search_keyword", {"query": "wombat"})),
             _reply(_use("get_session_summary", {"session_id": "gap-1"})), answer]
    client = types.SimpleNamespace(messages=types.SimpleNamespace(create=lambda **kw: (
        steps.pop(0)(kw) if callable(steps[0]) else steps.pop(0))))
    h = InProcess(client=client, log=lambda _m: None)
    r = h.run_turn([{"role": "user", "content": "What paint for the wombat feeder?"}], model="haiku")
    assert r.stop == "end_turn" and r.model_calls == 4
    assert [t["name"] for t in r.tool_calls] == ["search_semantic", "search_keyword", "get_session_summary"]
    assert not any(t["is_error"] for t in r.tool_calls)
    assert r.sources[0]["thread_id"] == "gap-1" and r.sources[0]["title"] == "Wombat feeder"

    if importlib.util.find_spec("flask") is None:      # build_cards needs no Flask; the module imports it
        sys.modules.setdefault("flask", types.SimpleNamespace(**{k: None for k in (
            "Flask", "Response", "jsonify", "render_template", "request", "send_file", "session",
            "stream_with_context")}))
    from frontend.webapp import build_cards
    cards = build_cards(h.captured, r.answer)
    assert [c["session_id"] for c in cards] == ["gap-1"]
    c = cards[0]
    assert "distance" not in c and c["found_by"] == ["meaning", "exact words"] and c["position"] == 1
    assert c["matched_summary"] is False and c["strength"]["band"] == "strong"
