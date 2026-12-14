"""The real MCP server subprocess + the harness loop, with a scripted model."""

import json

import config
from harness.agent import load_prompt
from harvest_db import read
from tests.fakes import FakeClient, last_tool_result_text, text, tool


def test_server_lists_its_tools(harness):
    names = sorted(t["name"] for t in harness.tools)
    assert names == ["deliver", "distill_thread", "find_artifacts", "get_artifact", "get_session_map",
                     "get_session_summary", "get_thread", "list_all_sessions", "list_sessions", "list_summaries",
                     "open_conversation", "rank_sessions_by_meaning", "read_session_words", "search_distillations",
                     "search_keyword", "search_semantic"]   # order 028 added the four research tools
    assert all(t["description"] and t["input_schema"] for t in harness.tools)


def test_full_loop_search_open_answer(harness):
    def open_first(req):
        hit = json.loads(last_tool_result_text(req))["results"][0]
        return tool("get_thread", {"thread_id": hit["thread_id"]})

    harness.client = FakeClient([
        tool("search_semantic", {"query": "bus service for colleges"}),
        open_first,
        text("Yes: Campus shuttle network for colleges (2025-03-14), linking two campuses and the airport."),
    ])
    history = [{"role": "user", "content": "Has Todd ever discussed a bus idea for colleges?"}]
    r = harness.run_turn(history, model="haiku", prompt="system_v1")
    assert r.stop == "end_turn"
    assert r.model_calls == 3
    assert r.messages_sent == [1, 3, 5]          # the whole history is resent each call
    assert [t["name"] for t in r.tool_calls] == ["search_semantic", "get_thread"]
    assert r.sources[0]["title"] == "Campus shuttle network for colleges"
    assert len(history) == 6
    req = harness.client.requests[0]
    assert req["model"] == config.MODELS["haiku"]
    assert req["max_tokens"] == config.MAX_TOKENS
    assert "Todd" in req["system"]


def test_parallel_tool_calls_come_back_in_one_message(harness):
    from anthropic.types import Message, ToolUseBlock, Usage
    both = Message(id="m", type="message", role="assistant", model="fake", stop_reason="tool_use",
                   stop_sequence=None, usage=Usage(input_tokens=1, output_tokens=1), content=[
                       ToolUseBlock(type="tool_use", id="a", name="search_keyword", input={"query": "Chicago"}),
                       ToolUseBlock(type="tool_use", id="b", name="search_semantic", input={"query": "trip"})])
    harness.client = FakeClient([both, text("Done.")])
    history = [{"role": "user", "content": "Chicago?"}]
    harness.run_turn(history)
    results = history[2]["content"]
    assert history[2]["role"] == "user"
    assert [b["tool_use_id"] for b in results] == ["a", "b"]


def test_call_cap_stops_a_runaway_loop(harness):
    harness.client = FakeClient([tool("search_keyword", {"query": "x"})] * config.MAX_MODEL_CALLS)
    history = [{"role": "user", "content": "loop forever"}]
    r = harness.run_turn(history)
    assert r.stop == "call_limit"
    assert r.model_calls == config.MAX_MODEL_CALLS
    assert history[-1]["role"] == "assistant"   # history stays valid for the next question


def test_max_tokens_with_a_cut_off_tool_call_isnt_run(harness):
    harness.client = FakeClient([tool("search_keyword", {"query": "Chi"}, stop="max_tokens"),
                                 text("Short answer.")])
    history = [{"role": "user", "content": "q"}]
    r = harness.run_turn(history)
    assert r.tool_calls[0]["is_error"] is True
    assert "max_tokens" in history[2]["content"][0]["content"]
    assert r.answer == "Short answer."


def test_max_tokens_on_text_is_flagged(harness):
    harness.client = FakeClient([text("A long answer that", stop="max_tokens")])
    r = harness.run_turn([{"role": "user", "content": "q"}])
    assert r.stop == "max_tokens" and "cut off" in r.answer


def test_tool_results_are_capped(harness):
    tid = read.search("senior living", 1, "keyword")["results"][0]["thread_id"]
    harness.client = FakeClient([tool("get_thread", {"thread_id": tid, "max_messages": 60}), text("ok")])
    harness.run_turn([{"role": "user", "content": "q"}])
    sent = last_tool_result_text(harness.client.requests[1])
    assert len(sent) <= config.TOOL_RESULT_MAX_CHARS
    assert json.loads(sent)["thread_id"] == tid           # order 016: whole JSON, never cut mid-way


def test_tool_error_reaches_the_model_as_an_error(harness):
    harness.client = FakeClient([tool("get_thread", {"thread_id": "nope-nope-nope"}), text("Not found.")])
    r = harness.run_turn([{"role": "user", "content": "q"}])
    assert r.tool_calls[0]["is_error"] is True


def test_no_answer_question_found_nothing(harness):
    harness.client = FakeClient([tool("search_keyword", {"query": "Antarctica"}),
                                 text("I couldn't find anything about Antarctica in your archive.")])
    r = harness.run_turn([{"role": "user", "content": "Antarctica?"}])
    assert r.found == [] and r.sources == []


def test_prompts_fill_the_archive_range():
    for name in config.list_system_prompts():
        p = load_prompt(name)
        assert "{{" not in p and config.ARCHIVE_DATE_RANGE in p
    assert "distill_thread" in load_prompt("system_v2")
