"""distill_thread (order 017: harvest_db/distill.py over the made-up library)."""

import json

import config
from harvest_db import distill, read
from tests.fakes import FakeClient, text, tool


def _campground():
    return read.search("campground", 1, "keyword")["results"][0]["thread_id"]


def test_distill_uses_its_own_model_and_prompt():
    fake = FakeClient([text("Core idea: a campground. Decided: start in Colorado.", tin=900, tout=60)])
    distill.set_client(fake)
    try:
        r = distill.distill_thread(_campground(), focus="what was decided")
    finally:
        distill.set_client(None)
    req = fake.requests[0]
    assert req["model"] == config.DISTILL_MODEL
    assert "Never invent" in req["system"] or "never invent" in req["system"].lower()
    assert "what was decided" in req["messages"][0]["content"]
    assert r["distillation"].startswith("Core idea")
    assert r["distill_usage"] == {"model": config.DISTILL_MODEL, "input_tokens": 900, "output_tokens": 60}


def test_distill_unknown_thread_doesnt_call_model():
    fake = FakeClient([])
    distill.set_client(fake)
    try:
        assert "error" in distill.distill_thread("nope-nope-nope")
    finally:
        distill.set_client(None)
    assert fake.requests == []


def test_distill_tokens_are_counted_separately():
    # The distill call happens inside the MCP subprocess, which has no fake
    # client and no key, so here we check the harness side: distill_usage in a
    # tool result is added to the turn's distill counters.
    from harness.agent import Harness, TurnResult
    r = TurnResult(answer="")
    payload = json.dumps({"thread_id": "t1", "title": "T", "distill_usage": {"input_tokens": 5, "output_tokens": 7}})
    Harness._note_threads(payload, "distill_thread", {}, [], r)
    assert (r.distill_input_tokens, r.distill_output_tokens) == (5, 7)


def test_distill_without_a_key_is_a_readable_tool_error(harness):
    tid = read.search("campground", 1, "keyword")["results"][0]["thread_id"]
    harness.client = FakeClient([tool("distill_thread", {"thread_id": tid}), text("ok")])
    r = harness.run_turn([{"role": "user", "content": "q"}])
    assert r.tool_calls[0]["is_error"] is True
    assert "ANTHROPIC_API_KEY" in harness.client.requests[1]["messages"][-1]["content"][0]["content"]
