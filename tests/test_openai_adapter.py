"""Stretch 12B: the OpenAI adapter, with a scripted OpenAI client (no real calls)."""

import json

import pytest

import config
from harness import providers
from tests.fakes import FakeClient, FakeOpenAIClient, oa_text, oa_tools, text, tool

GPT = config.MODELS["gpt-mini"]


def test_provider_routing():
    assert config.provider_for(GPT) == "openai"
    assert config.provider_for("o4-mini") == "openai"
    assert config.provider_for(config.MODELS["haiku"]) == "anthropic"
    assert config.provider_for("claude-sonnet-5-5") == "anthropic"


def test_tools_translate_to_functions():
    out = providers.to_openai_tools([{"name": "get_thread", "description": "Read one",
                                      "input_schema": {"type": "object", "properties": {"thread_id": {"type": "string"}}}}])
    assert out == [{"type": "function", "function": {
        "name": "get_thread", "description": "Read one",
        "parameters": {"type": "object", "properties": {"thread_id": {"type": "string"}}}}}]


def test_history_translation_both_ways():
    history = [
        {"role": "user", "content": "bus idea?"},
        {"role": "assistant", "content": [
            {"type": "thinking", "thinking": "hmm", "signature": "x"},
            {"type": "text", "text": "Searching."},
            {"type": "tool_use", "id": "t1", "name": "search_keyword", "input": {"query": "bus"}},
            {"type": "tool_use", "id": "t2", "name": "search_semantic", "input": {"query": "shuttle"}}]},
        {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "t1", "content": "{\"results\": []}", "is_error": False},
            {"type": "tool_result", "tool_use_id": "t2", "content": "boom", "is_error": True}]},
    ]
    msgs = providers.to_openai_messages("SYS", history)
    assert msgs[0] == {"role": "system", "content": "SYS"}
    assert msgs[1] == {"role": "user", "content": "bus idea?"}
    a = msgs[2]
    assert a["role"] == "assistant" and a["content"] == "Searching."   # thinking dropped
    assert [c["id"] for c in a["tool_calls"]] == ["t1", "t2"]
    assert json.loads(a["tool_calls"][0]["function"]["arguments"]) == {"query": "bus"}
    assert msgs[3] == {"role": "tool", "tool_call_id": "t1", "content": "{\"results\": []}"}
    assert msgs[4]["content"].startswith("[tool error] ")


def test_anthropic_sdk_objects_translate_too():
    # A chat that started on Claude (SDK blocks in history) can switch to GPT.
    m = tool("search_keyword", {"query": "bus"}, say="Looking")
    msgs = providers.to_openai_messages("S", [{"role": "user", "content": "q"},
                                              {"role": "assistant", "content": m.content}])
    assert msgs[2]["tool_calls"][0]["function"]["name"] == "search_keyword"
    assert msgs[2]["content"] == "Looking"


@pytest.mark.parametrize("finish,expected", [
    ("stop", "end_turn"), ("length", "max_tokens"), ("content_filter", "refusal"),
    ("something_new", "end_turn")])
def test_finish_reason_mapping(finish, expected):
    r = providers.from_openai_response(oa_text("hi", finish=finish))
    assert r.stop_reason == expected
    assert r.usage.input_tokens == 90 and r.usage.output_tokens == 15


def test_tool_calls_map_to_tool_use_even_when_finish_says_stop():
    r = providers.from_openai_response(oa_tools(("get_thread", {"thread_id": "x"}), finish="stop"))
    assert r.stop_reason == "tool_use"
    assert r.content[0] == {"type": "tool_use", "id": r.content[0]["id"], "name": "get_thread",
                            "input": {"thread_id": "x"}}


def test_refusal_field_becomes_refusal():
    r = providers.from_openai_response(oa_text(None, refusal="I can't help with that."))
    assert r.stop_reason == "refusal"
    assert r.content == [{"type": "text", "text": "I can't help with that."}]


def test_bad_json_arguments_pass_through_for_a_clear_tool_error():
    r = providers.from_openai_response(oa_tools(("get_thread", "{not json")))
    assert r.content[0]["input"] == {"_invalid_json_arguments": "{not json"}


def test_full_loop_on_openai(harness):
    def open_first(req):
        hit = json.loads(req["messages"][-1]["content"])["results"][0]
        return oa_tools(("get_thread", {"thread_id": hit["thread_id"]}))

    harness.openai_client = FakeOpenAIClient([
        oa_tools(("search_semantic", {"query": "bus service for colleges"})),
        open_first,
        oa_text("Yes: Campus shuttle network for colleges (2025-03-14)."),
    ])
    history = [{"role": "user", "content": "Bus idea for colleges?"}]
    r = harness.run_turn(history, model="gpt-mini", prompt="system_v2")
    assert r.stop == "end_turn" and r.model_calls == 3
    assert [t["name"] for t in r.tool_calls] == ["search_semantic", "get_thread"]
    assert r.sources[0]["title"] == "Campus shuttle network for colleges"
    assert r.input_tokens == 270
    req = harness.openai_client.requests[0]
    assert req["model"] == GPT
    assert req["max_completion_tokens"] == config.MAX_TOKENS
    assert req["tools"][0]["type"] == "function"
    assert req["messages"][0]["role"] == "system"
    second = harness.openai_client.requests[1]["messages"]
    assert second[-1]["role"] == "tool"          # tool results go back as tool messages


def test_switching_providers_mid_chat(harness):
    harness.client = FakeClient([tool("search_keyword", {"query": "Chicago"}), text("Chicago trip planning.")])
    history = [{"role": "user", "content": "Chicago?"}]
    harness.run_turn(history, model="haiku")
    harness.openai_client = FakeOpenAIClient([oa_text("Still the Chicago trip.")])
    history.append({"role": "user", "content": "And on GPT?"})
    r = harness.run_turn(history, model="gpt-mini")
    assert r.answer == "Still the Chicago trip."
    sent = harness.openai_client.requests[0]["messages"]
    assert [m["role"] for m in sent] == ["system", "user", "assistant", "tool", "assistant", "user"]


def test_openai_length_and_call_cap(harness):
    harness.openai_client = FakeOpenAIClient([oa_text("partial", finish="length")])
    r = harness.run_turn([{"role": "user", "content": "x"}], model="gpt-mini")
    assert r.stop == "max_tokens" and "cut off" in r.answer
    harness.openai_client = FakeOpenAIClient(
        [oa_tools(("search_keyword", {"query": "x"}))] * config.MAX_MODEL_CALLS)
    r = harness.run_turn([{"role": "user", "content": "loop"}], model="gpt-mini")
    assert r.stop == "call_limit"


def test_missing_openai_key_is_a_plain_config_error(monkeypatch, tmp_path):
    from common.errors import ConfigError
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(providers, "ROOT", tmp_path)   # no .env there
    with pytest.raises(ConfigError, match="OPENAI_API_KEY"):
        providers.openai_client()
