"""Step 14: /find mode. Allow-list of tools, the guardrail, the prompt, the chat command.
All with the scripted model and the real MCP server on the sample archive. No API calls."""

import pytest

import config
from common.errors import ConfigError
from frontend import chat as chat_mod
from harness import trace
from harness.agent import Harness, TurnResult, load_prompt
from tests.fakes import FakeClient, text, tool

ALL_FIVE = ["search_semantic", "search_keyword", "get_thread", "distill_thread", "search_distillations",
            "list_sessions", "get_session_map", "get_session_summary", "open_conversation", "find_artifacts", "get_artifact", "deliver",
            "list_all_sessions", "rank_sessions_by_meaning", "read_session_words", "list_summaries"]   # order 028
FIND_TWO = ["search_semantic", "search_keyword"]


@pytest.fixture
def live():
    h = Harness(log=lambda _m: None)
    yield h
    h.close()
    trace.configure(())


def _run(h, steps, mode=None, q="Did I ever discuss a bus idea for colleges?"):
    h.client = FakeClient(steps)
    history = [{"role": "user", "content": q}]
    r = h.run_turn(history, model="haiku", mode=mode)
    return r, history


def test_a_skill_adds_its_search_text_to_every_find_call(live):
    """Order 036: a question that matched a skill (skills/) gets the skill's Search text in find mode; none otherwise."""
    live.client = FakeClient([tool("search_keyword", {"query": "recipe"}), text("1. A | d | p | id: x")])
    live.run_turn([{"role": "user", "content": "a vegetarian recipe"}], model="haiku", mode="find", skill="recipes")
    for req in live.client.requests:
        assert req["system"].startswith(load_prompt(config.MODES["find"]["prompt"]))
        assert "Skill: Recipes" in req["system"] and "This is a recipe request" in req["system"]
    live.client = FakeClient([text("1. A | d | p | id: x")])
    live.run_turn([{"role": "user", "content": "q"}], model="haiku", mode="find", skill="no-such-skill")
    assert live.client.requests[0]["system"] == load_prompt(config.MODES["find"]["prompt"])


def _tool_names(request):
    return [t["name"] for t in request["tools"]]


def test_find_mode_offers_only_the_search_tools_and_uses_the_find_prompt(live):
    r, _ = _run(live, [tool("search_semantic", {"query": "bus service for colleges", "limit": 10}),
                       tool("search_keyword", {"query": "shuttle"}),
                       text("1. Campus shuttle network for colleges | 2025-03-14 | chatgpt | id: x")], mode="find")
    assert r.stop == "end_turn" and r.model_calls == 3
    for req in live.client.requests:                       # every call in the turn
        assert _tool_names(req) == FIND_TWO
        assert req["system"] == load_prompt(config.MODES["find"]["prompt"])
    assert "find mode" in live.client.requests[0]["system"]
    assert config.ARCHIVE_DATE_RANGE in live.client.requests[0]["system"]
    assert [t["name"] for t in r.tool_calls] == FIND_TWO and not any(t.get("refused") for t in r.tool_calls)


def test_the_server_lists_every_tool_and_normal_chat_is_unchanged(live):
    r, _ = _run(live, [text("Nothing to search.")])
    assert sorted(t["name"] for t in live.tools) == sorted(ALL_FIVE)        # the server offers everything
    req = live.client.requests[0]
    assert _tool_names(req) == ALL_FIVE
    assert req["system"] == load_prompt(config.ACTIVE_PROMPT)


def test_a_call_to_a_tool_that_was_not_offered_is_refused_and_never_reaches_the_server(live):
    called = []
    original = live.call_tool
    live.call_tool = lambda name, args: (called.append(name), original(name, args))[1]
    seen = []
    trace.configure("decisions", out=seen.append, color=False, width=120)
    r, history = _run(live, [tool("distill_thread", {"thread_id": "x", "focus": "anything"}),
                             text("1. Nothing | n/a | n/a | id: x")], mode="find")
    assert called == []                                                     # the server never saw it
    assert r.tool_calls[0]["name"] == "distill_thread" and r.tool_calls[0]["refused"] is True
    assert r.tool_calls[0]["is_error"] is True
    result = history[2]["content"][0]                                       # what the model was told
    assert result["is_error"] is True and "isn't available in this mode" in result["content"]
    assert "search_semantic, search_keyword" in result["content"]
    assert any("GUARD" in ln and "asked for distill_thread" in ln and "refused" in ln for ln in seen)
    assert r.stop == "end_turn"                                             # the turn carries on


def test_the_guardrail_does_not_touch_normal_chat(live):
    called = []
    original = live.call_tool
    live.call_tool = lambda name, args: (called.append(name), original(name, args))[1]
    r, _ = _run(live, [tool("search_keyword", {"query": "bus"}), text("ok")])
    assert called == ["search_keyword"] and not any(t.get("refused") for t in r.tool_calls)


def test_an_allowed_tool_the_server_does_not_have_is_reported_and_skipped(live, monkeypatch):
    monkeypatch.setitem(config.MODES, "find", {"prompt": "system_find",
                                               "tools": ("search_semantic", "search_keyword", "find_sessions")})
    seen = []
    trace.configure("decisions", out=seen.append, color=False, width=120)
    _run(live, [text("1. Nothing")], mode="find")
    assert _tool_names(live.client.requests[0]) == FIND_TWO
    assert any("find_sessions is not offered by the server" in ln for ln in seen)


def test_a_new_server_tool_stays_hidden_in_find_mode(live):
    live.start()
    live.tools = live.tools + [{"name": "brand_new_tool", "description": "added later",
                                "input_schema": {"type": "object", "properties": {}}}]
    _run(live, [text("1. Nothing")], mode="find")
    assert "brand_new_tool" not in _tool_names(live.client.requests[0])
    _run(live, [text("hi")])
    assert "brand_new_tool" in _tool_names(live.client.requests[0])         # normal mode offers it


def test_unknown_mode_is_a_plain_error(live):
    with pytest.raises(ConfigError, match="Unknown mode 'nope'"):
        live.run_turn([{"role": "user", "content": "q"}], mode="nope")


def test_trace_says_find_mode_and_how_many_tools_were_offered(live):
    seen = []
    trace.configure("flow,decisions", out=seen.append, color=False, width=120)
    _run(live, [tool("search_semantic", {"query": "bus"}), text("1. A | d | p | id: x")], mode="find")
    out = "\n".join(seen)
    assert config.MODES["find"]["prompt"] + " · loop · find mode" in out
    assert "offered 2, chose search_semantic" in out
    assert "distill" not in out


def test_the_find_prompt_is_not_in_the_prompt_menu():
    assert not any(n.startswith("system_find") for n in config.list_system_prompts())
    p = (config.ROOT / "prompts" / (config.MODES["find"]["prompt"] + ".md")).read_text()
    for rule in ("numbered list", "No summaries", "stop", "limit 10", "No candidates found"):
        assert rule in p


# --- the /find command in chat ----------------------------------------------------------

def _chat(inputs, run_turn):
    out, it = [], iter(inputs)
    chat_mod.chat(run_turn, "claude-haiku-5-5", "system_v2", False, ask=lambda p: next(it), out=out.append)
    return out


def _fake(calls):
    def run_turn(history, model=None, prompt=None, verbose=False, mode=None):
        calls.append({"question": history[-1]["content"], "mode": mode, "len": len(history)})
        history.append({"role": "assistant", "content": [{"type": "text", "text": "1. Campus | 2025 | chatgpt | id: x"}]})
        return TurnResult(answer="1. Campus | 2025 | chatgpt | id: x", sources=[{"title": "Campus", "date": "2025", "thread_id": "x"}])
    return run_turn


def test_find_command_runs_that_one_question_in_find_mode_and_prints_the_list_only():
    calls = []
    out = _chat(["/find buses and colleges", "a normal question", "quit"], _fake(calls))
    assert calls[0] == {"question": "buses and colleges", "mode": "find", "len": 1}
    assert calls[1]["mode"] is None and calls[1]["question"] == "a normal question"   # one-shot
    text_out = "\n".join(str(o) for o in out)
    assert "harvest (find)>" in text_out and "1. Campus | 2025 | chatgpt | id: x" in text_out
    find_block = text_out.split("harvest (find)>")[1].split("harvest>")[0]
    assert "Sources:" not in find_block                                         # no repeat of the list
    assert "Sources:" in text_out.split("harvest>")[1]                          # normal answers still have them


def test_find_with_no_question_prints_usage_and_does_nothing():
    calls = []
    out = _chat(["/find", "/find   ", "quit"], _fake(calls))
    assert calls == [] and sum("Usage: /find" in str(o) for o in out) == 2


def test_find_is_refused_politely_for_a_harness_without_modes():
    def sdk_like(history, model=None, prompt=None, verbose=False):
        raise AssertionError("must not be called")
    out = _chat(["/find buses", "quit"], sdk_like)
    assert any("hand-written harness" in str(o) for o in out)


def test_find_questions_join_the_conversation_so_you_can_follow_up():
    calls = []
    _chat(["/find buses", "tell me more about number 1", "quit"], _fake(calls))
    assert calls[1]["len"] == 3                                                 # question, list, follow-up


def test_help_and_intro_mention_find():
    assert "/find" in (chat_mod.__doc__ or "")
    out = _chat(["quit"], _fake([]))
    assert "/find" in str(out[0])
