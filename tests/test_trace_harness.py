"""Step 13, phase 2: the harness loop, the real MCP server and the trace, with a scripted model."""

import json

import pytest

import config
from common import tracelog
from harness import trace
from harness.agent import Harness
from tests.fakes import FakeClient, last_tool_result_text, text, tool


@pytest.fixture
def live():
    """A fresh harness (own server process) plus a tracer that collects what it would print."""
    h = Harness(log=lambda _m: None)
    seen: list[str] = []
    yield h, seen
    h.close()
    trace.configure(())


def _ask(h, steps, q="Has Todd ever discussed a bus idea for colleges?"):
    h.client = FakeClient(steps)
    history = [{"role": "user", "content": q}]
    r = h.run_turn(history, model="haiku", prompt="system_v1")
    return r, history


def _open_first(req):
    hit = json.loads(last_tool_result_text(req))["results"][0]
    return tool("get_thread", {"thread_id": hit["thread_id"]})


def test_server_messages_go_to_a_file_not_the_screen(live, capfd):
    h, _ = live
    h.start()
    assert "[harvest mcp] library=" in trace.server_log_path().read_text()
    out = capfd.readouterr()
    assert "[harvest mcp]" not in out.err and "[harvest mcp]" not in out.out


def test_a_failed_start_quotes_what_the_server_said(monkeypatch):
    monkeypatch.setattr("harness.agent.SERVER", config.ROOT / "tests" / "no_such_server.py")
    h = Harness(log=lambda _m: None)
    with pytest.raises(RuntimeError) as e:
        h.start()
    assert "MCP server failed to start" in str(e.value) or "didn't start" in str(e.value)
    h.close()


def test_normal_mode_prints_and_saves_nothing(live, capfd, tmp_path):
    h, _ = live
    trace.configure(())
    events = trace.session_dir() / "server_events.jsonl"
    size_before = events.stat().st_size if events.exists() else 0     # earlier tests may have written some
    _ask(h, [tool("search_semantic", {"query": "bus"}), text("Done.")])
    out = capfd.readouterr()
    assert out.err == "" and out.out == ""
    assert (events.stat().st_size if events.exists() else 0) == size_before   # the server wrote nothing


def test_old_verbose_flag_means_flow_and_tokens():
    lines = []
    h = Harness(log=lines.append)
    try:
        trace.configure(())
        h.client = FakeClient([tool("search_semantic", {"query": "bus"}), text("Done.")])
        h.run_turn([{"role": "user", "content": "q"}], verbose=True)
    finally:
        h.close()
    joined = "\n".join(lines)
    assert "harness     -> model" in joined and "TOKENS" in joined
    assert "DECISION" not in joined and "DATA" not in joined
    assert (trace.session_dir() / "on").read_text() == "0"        # the server's recording is off again


def test_flow_and_decisions_for_a_full_search_open_answer_turn(live, tmp_path):
    h, seen = live
    t = trace.configure("flow,decisions,tokens,say", out=seen.append, save_dir=tmp_path / "run",
                        color=False, width=110)
    r, _ = _ask(h, [
        tool("search_semantic", {"query": "bus service for colleges"}, say="I'll search by meaning.",
             tin=500, tout=40),
        _open_first,
        text("Yes: Campus shuttle network for colleges (2025-03-14).", tin=900, tout=60),
    ])
    assert r.stop == "end_turn" and r.model_calls == 3
    out = "\n".join(seen)
    assert "you         -> harness       question received" in out
    assert "harness     -> MCP server    run search_semantic" in out
    assert "tool        -> harvest.db    read" in out
    assert "harness     -> MCP server    run get_thread" in out
    assert "DECISION  tools      offered 16, chose search_semantic" in out   # order 028: 12 + 4
    assert "DECISION  tools      offered 16, chose get_thread" in out
    assert "opening 'Campus shuttle network for colleges'" in out
    assert "DECISION  sources    the answer named 1 thread title; listed 1" in out
    assert "DECISION  stop       the model finished (end_turn)" in out
    assert "SAYS      I'll search by meaning." in out
    assert "est. $" in out and "3 calls" in out
    assert r.input_tokens == 500 + 100 + 900 and "1,500 in" in out     # the three scripted calls
    # events saved with every detail, and a replay matches the live screen
    saved = [json.loads(ln) for ln in (tmp_path / "run" / "trace.jsonl").read_text().splitlines()]
    kinds = [e["kind"] for e in saved]
    assert kinds.count("model_call") == 3 and kinds.count("tool_result") == 2
    assert kinds[0] == "turn_start" and kinds[-1] == "turn_end"
    assert saved[0]["system"]                                   # exact system prompt, saved
    assert any(e["kind"] == "mcp_ready" and e["descriptions"] for e in saved)
    again = trace.render_events(saved, "flow,decisions,tokens,say", width=110)
    assert [ln for ln in again if ln.strip()] == [ln for ln in seen if ln.strip()]


def test_switches_can_change_between_questions(live):
    h, seen = live
    t = trace.configure("flow", out=seen.append, color=False, width=110)
    _ask(h, [text("One.")], "first")
    n_flow_only = len(seen)
    assert not any("DECISION" in ln for ln in seen)
    t.set_switches("flow,decisions")
    _ask(h, [text("Two.")], "second")
    assert any("DECISION" in ln for ln in seen[n_flow_only:])
    t.set_switches("off")
    n = len(seen)
    _ask(h, [text("Three.")], "third")
    assert len(seen) == n


def test_results_cut_by_the_harness_are_visible_as_a_guard(live, monkeypatch):
    h, seen = live
    trace.configure("decisions", out=seen.append, color=False, width=110)
    monkeypatch.setattr(config, "TOOL_RESULT_MAX_CHARS", 300)
    _ask(h, [tool("search_semantic", {"query": "bus", "limit": 10}), text("ok")])
    assert any("GUARD" in ln and "cut by the harness" in ln for ln in seen)


def test_call_cap_and_max_tokens_show_as_guards(live):
    h, seen = live
    trace.configure("decisions", out=seen.append, color=False, width=110)
    r, _ = _ask(h, [tool("search_keyword", {"query": "x"})] * config.MAX_MODEL_CALLS)
    assert r.stop == "call_limit"
    assert any("stopped after" in ln and "model calls" in ln for ln in seen)
    seen.clear()
    r, _ = _ask(h, [tool("search_keyword", {"query": "x"}, stop="max_tokens"), text("fine")])
    assert any("was not run" in ln and "max_tokens" in ln for ln in seen)


def test_thinking_blocks_show_under_say_when_a_model_returns_them(live):
    from anthropic.types import Message, TextBlock, ThinkingBlock, Usage
    h, seen = live
    trace.configure("say", out=seen.append, color=False, width=110)
    msg = Message(id="m", type="message", role="assistant", model="fake", stop_reason="tool_use",
                  stop_sequence=None, usage=Usage(input_tokens=1, output_tokens=1), content=[
                      ThinkingBlock(type="thinking", thinking="Weighing a keyword search.", signature="s"),
                      TextBlock(type="text", text="Searching."),
                      *tool("search_keyword", {"query": "x"}).content[-1:]])
    _ask(h, [msg, text("done")])
    assert any(ln.strip().startswith("THINKS") and "Weighing a keyword search." in ln for ln in seen)


def test_server_events_reach_the_trace_from_a_real_server_call(live, tmp_path):
    h, seen = live
    trace.configure("flow,decisions,full", out=seen.append, color=False, width=110)
    h.start()
    d = trace.session_dir()
    # What the server's tools write while tracing is on lands in the trace, in order.
    original = h.call_tool

    def call_and_write(name, args):
        tracelog.emit("embedder_load", model="test-model", secs=0.5)
        return original(name, args)

    h.call_tool = call_and_write
    _ask(h, [tool("search_keyword", {"query": "bus"}), text("ok")])
    out = "\n".join(seen)
    assert "loaded for first use (test-model)" in out
    assert out.index("run search_keyword") < out.index("loaded for first use") < out.index("search_keyword:")
    assert (d / "on").read_text() == "1"


def test_distill_subcall_is_recorded_with_its_prompt_and_tokens(tmp_path, monkeypatch):
    from harvest_db import distill, read
    from tests.fakes import FakeClient
    from tests.fakes import text as fake_text
    monkeypatch.setenv(tracelog.ENV, str(tmp_path))
    (tmp_path / "on").write_text("1")
    hit = read.search("campground", 1, "keyword")["results"][0]
    thread = read.get_thread(hit["thread_id"], max_messages=400, max_chars_per_message=6000)
    client = FakeClient([fake_text("A distillation.", tin=321, tout=45)])
    d = distill.distill_messages(thread, focus="the campground idea", client=client)
    ev = json.loads((tmp_path / "server_events.jsonl").read_text().splitlines()[-1])
    assert ev["kind"] == "subcall" and ev["focus"] == "the campground idea"
    assert ev["in_tokens"] == 321 and ev["out_tokens"] == 45 and ev["output"] == "A distillation."
    assert ev["prompt"] == config.DISTILL_PROMPT and ev["middle_omitted"] is False
    assert ev["system"] and "<thread>" in ev["user"] and d["distillation"] == "A distillation."


def test_long_threads_note_that_the_middle_was_left_out(tmp_path, monkeypatch):
    from harvest_db import distill
    from tests.fakes import FakeClient
    from tests.fakes import text as fake_text
    monkeypatch.setenv(tracelog.ENV, str(tmp_path))
    (tmp_path / "on").write_text("1")
    monkeypatch.setattr(config, "DISTILL_MAX_INPUT_CHARS", 400)
    thread = {"title": "Long", "date_start": "2025-01-01", "date_end": "2025-01-02",
              "messages": [{"role": "user", "ts": "2025-01-01T00:00:00", "text": "word " * 300}]}
    distill.distill_messages(thread, client=FakeClient([fake_text("x")]))
    ev = json.loads((tmp_path / "server_events.jsonl").read_text().splitlines()[-1])
    assert ev["middle_omitted"] is True and ev["transcript_chars"] > 400


def test_server_side_cap_is_recorded(tmp_path, monkeypatch):
    from mcp_server import server
    monkeypatch.setenv(tracelog.ENV, str(tmp_path))
    (tmp_path / "on").write_text("1")
    out = server._out({"x": "a" * (config.TOOL_RESULT_MAX_CHARS + 500)}, "get_thread")
    assert json.loads(out)["cut"] and len(out) <= config.TOOL_RESULT_MAX_CHARS   # whole JSON (order 016)
    ev = json.loads((tmp_path / "server_events.jsonl").read_text().splitlines()[-1])
    assert ev["kind"] == "cap" and ev["where"] == "server" and ev["name"] == "get_thread"
    assert ev["before"] > ev["after"] == len(out)
