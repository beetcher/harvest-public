"""Stretch 12C: the Agent SDK harness, driven by a scripted stand-in for the SDK's
query(). This tests our setup and message reading; the SDK itself is a Mac check."""

import json

import pytest

import config
from harness import agent_sdk
from harness.agent_sdk import PREFIX, SDKHarness
from harvest_db import read
from scripts import compare_harnesses


# Stand-ins named like the SDK's message and block classes (the harness reads by name/fields).
class AssistantMessage:
    def __init__(self, content, model="fake"):
        self.content, self.model = content, model


class UserMessage:
    def __init__(self, content):
        self.content = content


class ResultMessage:
    def __init__(self, result, subtype="success", usage=None, num_turns=1, total_cost_usd=0.001):
        self.result, self.subtype, self.num_turns = result, subtype, num_turns
        self.usage = usage or {"input_tokens": 100, "output_tokens": 20}
        self.total_cost_usd = total_cost_usd


class TextBlock:
    def __init__(self, text):
        self.text = text


class ThinkingBlock:
    def __init__(self, thinking):
        self.thinking, self.signature = thinking, "sig"


class ToolUseBlock:
    def __init__(self, id, name, input):
        self.id, self.name, self.input = id, name, input


class ToolResultBlock:
    def __init__(self, tool_use_id, content, is_error=None):
        self.tool_use_id, self.content, self.is_error = tool_use_id, content, is_error


def scripted(messages):
    calls = []

    async def query(prompt, options):
        calls.append({"prompt": prompt, "options": options})
        for m in messages:
            yield m
    return query, calls


def make(messages):
    q, calls = scripted(messages)
    return SDKHarness(query_fn=q, options_cls=dict, log=lambda _m: None), calls


def test_options_limit_the_sdk_to_harvest_tools():
    kw = agent_sdk.options_kwargs("claude-haiku-5-5", "SYS")
    assert kw["system_prompt"] == "SYS" and kw["model"] == "claude-haiku-5-5"
    assert kw["max_turns"] == config.MAX_MODEL_CALLS
    assert all(t.startswith(PREFIX) for t in kw["allowed_tools"])
    assert {"Bash", "Read", "Write", "WebFetch", "WebSearch"} <= set(kw["disallowed_tools"])
    srv = kw["mcp_servers"]["harvest"]
    assert srv["type"] == "stdio" and srv["args"][0].endswith("mcp_server/server.py")
    assert kw["setting_sources"] == []
    assert "OPENAI_API_KEY" not in srv["env"]


def test_full_turn_reads_tools_sources_and_usage():
    hit = read.search("bus service for colleges", 5, "meaning")["results"][0]
    h, calls = make([
        AssistantMessage([ThinkingBlock("plan"), TextBlock("Let me look."),
                          ToolUseBlock("u1", PREFIX + "search_semantic", {"query": "bus"})]),
        UserMessage([ToolResultBlock("u1", [{"type": "text", "text": json.dumps({"results": [hit]})}])]),
        AssistantMessage([ToolUseBlock("u2", PREFIX + "get_thread", {"thread_id": hit["thread_id"]})]),
        UserMessage([ToolResultBlock("u2", json.dumps({"thread_id": hit["thread_id"], "title": hit["title"]}))]),
        AssistantMessage([TextBlock("Yes: Campus shuttle network for colleges.")]),
        ResultMessage("Yes: Campus shuttle network for colleges.", num_turns=3,
                      usage={"input_tokens": 300, "output_tokens": 60, "cache_read_input_tokens": 50}),
    ])
    history = [{"role": "user", "content": "Bus idea?"}]
    r = h.run_turn(history, model="haiku", prompt="system_v2")
    assert r.stop == "end_turn" and r.model_calls == 3
    assert [t["name"] for t in r.tool_calls] == ["search_semantic", "get_thread"]
    assert all(t["chars"] > 0 and not t["is_error"] for t in r.tool_calls)
    assert r.sources[0]["title"] == "Campus shuttle network for colleges"
    assert r.input_tokens == 350 and r.output_tokens == 60
    assert history[-1]["role"] == "assistant"
    assert calls[0]["prompt"] == "Bus idea?"
    assert "Todd" in calls[0]["options"]["system_prompt"]


def test_max_turns_maps_to_call_limit():
    h, _ = make([AssistantMessage([ToolUseBlock("u", PREFIX + "search_keyword", {"query": "x"})]),
                 ResultMessage(None, subtype="error_max_turns")])
    r = h.run_turn([{"role": "user", "content": "loop"}])
    assert r.stop == "call_limit" and "stopped after" in r.answer


def test_tools_outside_harvest_are_flagged():
    h, _ = make([AssistantMessage([ToolUseBlock("u", "Bash", {"command": "ls"})]),
                 UserMessage([ToolResultBlock("u", "denied", is_error=True)]),
                 ResultMessage("done")])
    r = h.run_turn([{"role": "user", "content": "x"}])
    assert r.tool_calls[0]["outside_harvest"] and r.tool_calls[0]["is_error"]
    assert "outside Harvest: Bash" in r.answer


def test_tool_errors_are_recorded():
    h, _ = make([AssistantMessage([ToolUseBlock("u", PREFIX + "get_thread", {"thread_id": "nope"})]),
                 UserMessage([ToolResultBlock("u", json.dumps({"error": "no such thread"}), is_error=True)]),
                 ResultMessage("I couldn't find that thread.")])
    r = h.run_turn([{"role": "user", "content": "x"}])
    assert r.tool_calls[0]["is_error"]


def test_no_result_message_falls_back_to_last_text():
    h, _ = make([AssistantMessage([TextBlock("partial answer")])])
    r = h.run_turn([{"role": "user", "content": "x"}])
    assert r.stop == "error" and r.answer == "partial answer"


def test_follow_ups_carry_a_short_transcript():
    history = [{"role": "user", "content": "Chicago?"},
               {"role": "assistant", "content": [{"type": "tool_use", "id": "x", "name": "n", "input": {}},
                                                 {"type": "text", "text": "Chicago trip planning."}]},
               {"role": "user", "content": "When?"}]
    p = agent_sdk.build_prompt(history)
    assert p.startswith("Earlier in this conversation:")
    assert "Harvest: Chicago trip planning." in p and p.endswith("New question: When?")


def test_openai_models_are_refused():
    from common.errors import ConfigError
    h, _ = make([])
    with pytest.raises(ConfigError):
        h.run_turn([{"role": "user", "content": "x"}], model="gpt-mini")


def test_missing_sdk_is_a_plain_config_error(monkeypatch):
    import builtins

    from common.errors import ConfigError
    real = builtins.__import__

    def no_sdk(name, *a, **k):
        if name == "claude_agent_sdk":
            raise ImportError("no")
        return real(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", no_sdk)
    with pytest.raises(ConfigError, match="claude-agent-sdk"):
        SDKHarness().run_turn([{"role": "user", "content": "x"}])


def test_run_turn_for_picks_harness():
    from harness.agent import run_turn, run_turn_for
    assert run_turn_for("loop") is run_turn
    assert run_turn_for("sdk") is agent_sdk.run_turn
    with pytest.raises(ValueError):
        run_turn_for("other")


def test_code_lines_ignores_docs_comments_blanks():
    src = '"""Module doc."""\n\n# comment\ndef f():\n    """Doc\n    more."""\n    return 1  # trailing\n'
    assert compare_harnesses.code_lines(src) == 2


def test_compare_reports_code_and_scores(tmp_path):
    def run(label, verdicts, harness):
        qs = [{"id": i + 1, "verdict": v, "model_calls": 2, "tokens": 500} for i, v in enumerate(verdicts)]
        d = tmp_path / label
        d.mkdir()
        (d / "run.json").write_text(json.dumps({
            "label": label, "harness": harness, "passed": verdicts.count("PASS"),
            "scored": sum(v != "UNSCORED" for v in verdicts), "unscored": verdicts.count("UNSCORED"),
            "tokens": {"input": 900, "output": 100}, "questions": qs}))
        return d
    a = run("loop", ["PASS", "FAIL"], "loop")
    b = run("sdk", ["PASS", "PASS"], "sdk")
    lines = []
    assert compare_harnesses.main([str(a), str(b)], out=lines.append) == 0
    text = "\n".join(lines)
    assert "harness/agent_sdk.py" in text and "the loop itself" in text
    assert "Different verdicts on: Q2" in text
    c = compare_harnesses.code_report()
    assert 0 < c["loop_core"] < sum(c["loop"].values())


def test_sdk_run_can_be_traced_with_partial_detail(tmp_path):
    from harness import trace
    hit = read.search("campground", 1, "keyword")["results"][0]
    result_text = json.dumps({"results": [hit]})
    h, _ = make([
        AssistantMessage([ThinkingBlock("Keyword first."), TextBlock("Searching."),
                          ToolUseBlock("a", PREFIX + "search_keyword", {"query": "campground"})]),
        UserMessage([ToolResultBlock("a", result_text)]),
        AssistantMessage([TextBlock("Yes: " + hit["title"])]),
        ResultMessage("Yes: " + hit["title"], num_turns=2, total_cost_usd=0.0042),
    ])
    shown = []
    trace.configure("flow,decisions,tokens,say", out=shown.append, save_dir=tmp_path / "t", color=False, width=100)
    try:
        r = h.run_turn([{"role": "user", "content": "campground?"}], model="haiku", prompt="system_v1")
    finally:
        trace.configure(())
    out = "\n".join(shown)
    assert r.sources and r.sources[0]["title"] == hit["title"]
    assert "partial detail" in out                                     # the trace says what it can't show
    assert "harness     -> MCP server    run search_keyword" in out
    assert "DECISION  tools      offered 16, chose search_keyword" in out   # order 028: 12 + 4 research tools
    assert "THINKS    Keyword first." in out and "SAYS      Searching." in out
    assert "not reported per call" in out                              # the SDK gives totals only
    assert "est. $0.0042" in out and "listed 1" in out
    assert "harness     -> model" not in out                           # no per-call hops to show
    saved = [json.loads(ln) for ln in (tmp_path / "t" / "trace.jsonl").read_text().splitlines()]
    assert saved[0]["partial"] is True and saved[0]["harness"] == "sdk" and saved[-1]["kind"] == "turn_end"
