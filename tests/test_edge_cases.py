"""Round two hardening: the MCP protocol itself, the harness loop and the front ends. Order 017: the edge cases of the
old archive's search tools retired with them (the library's own are in tests/test_search_v1.py)."""

import asyncio
import json
import os
import sys

import pytest

import config
from harness.agent import SERVER, Harness, TurnResult, _cap, _sources, history_to_json
from tests.fakes import FakeClient, text, tool

# --- the MCP protocol, spoken directly ------------------------------------------------

def _mcp(calls):
    """Start the server, run (name, args) calls, return (tools, results)."""
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    async def go():
        params = StdioServerParameters(command=sys.executable, args=[str(SERVER)], env=dict(os.environ))
        async with stdio_client(params) as (r, w):
            async with ClientSession(r, w) as s:
                init = await s.initialize()
                listed = await s.list_tools()
                out = []
                for name, args in calls:
                    res = await s.call_tool(name, args)
                    out.append((res.isError, "\n".join(getattr(c, "text", "") for c in res.content)))
                return init, listed.tools, out
    return asyncio.run(go())


def test_mcp_handshake_schemas_and_calls():
    init, tools, out = _mcp([
        ("search_keyword", {"query": "Loop Outside", "limit": 2}),
        ("get_thread", {"thread_id": "nope-nope"}),
        ("search_semantic", {"query": "x" * 5000}),
        ("search_distillations", {"query": "anything"}),
    ])
    assert init.serverInfo.name == "harvest"
    by = {t.name: t for t in tools}
    assert by["search_keyword"].inputSchema["required"] == ["query"]
    assert by["get_thread"].inputSchema["properties"]["max_messages"]["default"] == 40
    ok, body = out[0]
    assert not ok and len(json.loads(body)["results"]) <= 2
    assert "error" in json.loads(out[1][1])                  # a tool error is a readable result
    assert "results" in json.loads(out[2][1])                # a huge query doesn't break anything
    assert "error" in json.loads(out[3][1]) or "results" in json.loads(out[3][1])


def test_mcp_bad_arguments_and_unknown_tool():
    _init, _tools, out = _mcp([("get_thread", {}), ("no_such_tool", {}),
                               ("search_keyword", {"query": "x", "limit": "lots"})])
    for is_error, body in out:
        assert is_error or "error" in body.lower()


def test_mcp_results_are_capped_server_side():
    from harvest_db import read
    tid = read.search("senior living", 1, "keyword")["results"][0]["thread_id"]
    _i, _t, out = _mcp([("get_thread", {"thread_id": tid, "max_messages": 60})])
    assert len(out[0][1]) <= config.TOOL_RESULT_MAX_CHARS and json.loads(out[0][1])["thread_id"] == tid


# --- harness loop edges ----------------------------------------------------------------

def test_refusal_is_reported(harness):
    harness.client = FakeClient([text("", stop="refusal")])
    r = harness.run_turn([{"role": "user", "content": "q"}])
    assert r.stop == "refusal" and "declined" in r.answer


def test_text_before_tool_call_is_kept_in_history(harness):
    harness.client = FakeClient([tool("search_keyword", {"query": "Chicago"}, say="Let me check."),
                                 text("Chicago trip planning, 2025-09-18.")])
    history = [{"role": "user", "content": "Chicago?"}]
    harness.run_turn(history)
    assert history[1]["content"][0].text == "Let me check."
    assert history[2]["content"][0]["type"] == "tool_result"


def test_bad_tool_name_from_the_model_is_an_error_not_a_crash(harness):
    harness.client = FakeClient([tool("rm_rf", {"path": "/"}), text("Sorry.")])
    r = harness.run_turn([{"role": "user", "content": "q"}])
    assert r.tool_calls[0]["is_error"] is True and r.stop == "end_turn"


def test_follow_up_question_resends_everything(harness):
    harness.client = FakeClient([text("First."), text("Second.")])
    history = [{"role": "user", "content": "one"}]
    harness.run_turn(history)
    history.append({"role": "user", "content": "two"})
    r = harness.run_turn(history)
    assert r.messages_sent == [3]
    assert [m["role"] for m in harness.client.requests[1]["messages"]] == ["user", "assistant", "user"]


def test_after_call_limit_the_next_question_still_works(harness):
    harness.client = FakeClient([tool("search_keyword", {"query": "x"})] * config.MAX_MODEL_CALLS
                                + [text("Fine now.")])
    history = [{"role": "user", "content": "loop"}]
    harness.run_turn(history)
    history.append({"role": "user", "content": "again"})
    assert harness.run_turn(history).answer == "Fine now."


def test_sources_prefer_named_titles_then_opened():
    seen = {"a": {"title": "Alpha plan", "date": "2025-01-01"}, "b": {"title": "Beta", "date": None}}
    assert [s["thread_id"] for s in _sources("See Alpha plan.", seen, ["b"])] == ["a"]
    assert [s["thread_id"] for s in _sources("No titles here.", seen, ["b", "b"])] == ["b"]
    assert _sources("Nothing.", seen, []) == []


def test_sources_carry_the_platform(harness):
    harness.client = FakeClient([tool("search_keyword", {"query": "crêpes"}),
                                 text("Café menu ✨ for the open house (2024-04-20).")])
    r = harness.run_turn([{"role": "user", "content": "menu?"}])
    assert r.sources[0]["platform"] == "claude"            # the library's name for it (order 016)


def test_cap_and_truncated_json_still_yield_threads():
    big = json.dumps({"results": [{"thread_id": f"t{i}", "title": f"T{i}", "snippet": "x" * 500}
                                  for i in range(40)]})
    capped = _cap(big)
    assert len(capped) <= config.TOOL_RESULT_MAX_CHARS and json.loads(capped)["cut"]   # whole JSON (order 016)
    seen, r = {}, TurnResult(answer="")
    Harness._note_threads(capped, "search_keyword", seen, [], r)
    assert "t0" in seen and seen["t0"]["title"] == "T0"


def test_history_to_json_handles_sdk_objects_and_dicts():
    m = tool("search_keyword", {"query": "x"}, say="hi")
    out = history_to_json([{"role": "assistant", "content": m.content},
                           {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "1", "content": "ok"}]}])
    json.dumps(out)
    assert out[0]["content"][1]["type"] == "tool_use"


def test_missing_anthropic_key_is_a_config_error(monkeypatch, tmp_path):
    from common.errors import ConfigError
    from harness import providers
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(config, "ENV_FILE", tmp_path / ".env")
    with pytest.raises(ConfigError, match="ANTHROPIC_API_KEY"):
        providers.anthropic_client()


def test_no_key_in_the_repo():
    """The rule: keys live only in .env, which git ignores. Nothing key-shaped in tracked files."""
    import re
    import subprocess
    files = subprocess.run(["git", "ls-files"], capture_output=True, text=True,
                           cwd=config.ROOT).stdout.split()
    pat = re.compile(r"sk-ant-[A-Za-z0-9_-]{20,}|sk-(proj-)?[A-Za-z0-9]{32,}")
    for f in files:
        p = config.ROOT / f
        if p.suffix in {".py", ".md", ".txt", ".html", ".json", ".toml", ".cfg", ".env", ""} and p.is_file():
            assert not pat.search(p.read_text(errors="ignore")), f
    assert ".env" in (config.ROOT / ".gitignore").read_text().split()


# --- front ends ------------------------------------------------------------------------------

def test_web_config_errors_are_plain_and_history_is_kept_clean():
    from common.errors import ConfigError
    from frontend.web import create_app
    calls = []

    def run_turn(history, model=None, prompt=None, verbose=False):
        calls.append(len(history))
        raise ConfigError("ANTHROPIC_API_KEY isn't set.")
    c = create_app(run_turn).test_client()
    r = c.post("/ask", json={"question": "hi"})
    assert r.status_code == 503 and r.get_json()["error"] == "ANTHROPIC_API_KEY isn't set."
    c.post("/ask", json={"question": "hi again"})
    assert calls == [1, 1]


def test_web_page_has_the_new_controls():
    from frontend.web import create_app
    page = create_app(lambda *a, **k: None).test_client().get("/").get_data(as_text=True)
    assert 'value="gpt-mini"' in page and "system_v3" in page
    assert "Shift+Enter" in page and "askBtn.disabled = true" in page


def test_chat_lists_the_openai_model_and_harness_flag():
    from frontend import chat as chat_mod
    out, inputs = [], iter(["/model", "3", "quit"])
    chat_mod.chat(lambda *a, **k: None, "claude-haiku-5-5", "system_v2", False,
                  ask=lambda p: (out.append(p), next(inputs))[1], out=out.append)
    assert any("gpt-mini" in str(o) for o in out)
    assert any(str(o).startswith("[gpt-mini") for o in out)
