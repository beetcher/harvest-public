"""Step 13: trace switches, renderer, tracer, saved log. No model, no archive."""

import json

import pytest

from common import tracelog
from common.errors import ConfigError
from harness import trace

FLOW_EXPECTED = """
-- turn 1 --------------------------------------------
you         -> harness       question received
harness     -> MCP server    start and handshake
MCP server  -> harness       5 tools listed  (2.1s)
harness     -> model         call 1
model       -> harness       wants tools: search_semantic  (1.1s)
harness     -> MCP server    run search_semantic
MCP server  -> tool          search_semantic
tool        -> harvest.db    read
tool        -> search model  loaded for first use (all-MiniLM-L6-v2): libraries 1.3s + model 500 ms  (1.8s)
MCP server  -> harness       search_semantic: 3 results, 309 chars  (1.9s)
harness     -> model         call 2
model       -> harness       wants tools: distill_thread  (700 ms)
harness     -> MCP server    run distill_thread
MCP server  -> tool          distill_thread
tool        -> harvest.db    read
tool        -> sub-model     distill call (claude-haiku-5-5)
sub-model   -> tool          done  (2.6s)
MCP server  -> harness       distill_thread: 1,450 chars  (2.7s)
harness     -> model         call 3
model       -> harness       final answer  (1.1s)
harness     -> you           answer and sources  (10.3s)
""".rstrip("\n").split("\n")


def test_parse_switches():
    assert trace.parse_switches("flow") == ("flow",)
    assert trace.parse_switches("decisions,flow") == ("flow", "decisions")   # fixed order
    assert trace.parse_switches("judge") == ("decisions", "tokens", "say")
    assert set(trace.parse_switches("all")) == set(trace.SWITCHES)
    assert trace.parse_switches("off") == () and trace.parse_switches(None) == ()
    assert trace.parse_switches("flow+tokens") == ("flow", "tokens")
    assert trace.parse_switches("verbose") == ("flow", "tokens")
    with pytest.raises(ConfigError) as e:
        trace.parse_switches("flow,loud")
    assert "loud" in str(e.value)


def test_flow_only_is_hops_and_nothing_else():
    lines = trace.render_events(trace.demo_events(), "flow", width=100)
    assert lines == FLOW_EXPECTED
    text = "\n".join(lines)
    for noise in ("DECISION", "TOKENS", "SAYS", "DATA", "FULL", "Campus shuttle"):
        assert noise not in text


def test_decisions_interleave_with_flow_in_order():
    lines = trace.render_events(trace.demo_events(), "flow,decisions", width=100)
    flow_only = [ln for ln in lines if not ln.startswith("  ") and not ln.startswith("            ")]
    assert flow_only == FLOW_EXPECTED                  # adding a switch never changes the flow lines
    joined = "\n".join(lines)
    assert joined.index("DECISION  tools      offered 5, chose search_semantic") < joined.index("run search_semantic")
    assert "not opened: 'Field" in joined and "Charter bus pricing" in joined
    assert "the middle was left out" in joined
    flat = " ".join(joined.split())                      # long lines wrap on screen
    assert "read 120,000 of 184,000 chars (65%)" in flat and "focus: the bus idea" in flat
    assert "distill_thread('Campus shuttle network for colleges')" in flat
    assert "DECISION  setup      claude-haiku-5-5 · system_v2 · loop" in joined


def test_judge_preset_shows_choices_text_and_tokens_but_no_hops():
    text = "\n".join(trace.render_events(trace.demo_events(), "judge", width=100))
    assert "DECISION" in text and "TOKENS" in text and "SAYS" in text
    assert "harness     ->" not in text
    assert "running total 9,267 / 692" in text
    assert "est. $0.0017" in text and "distill 23,100 / 700" in text


def test_data_previews_and_full_detail():
    data = "\n".join(trace.render_events(trace.demo_events(), "data", width=100))
    assert "DATA" in data and "FULL" not in data
    assert "args       " in data and "Campus shuttle network" in data
    full = "\n".join(trace.render_events(trace.demo_events(), "full", width=100))
    assert "system prompt" in full and "distill instructions" in full
    assert "  |  You read one conversation and..." in full
    assert "tool description: search_semantic" in full


def test_long_text_is_trimmed_in_data_but_kept_in_full():
    big = "word " * 400
    ev = [{"kind": "tool_result", "name": "get_thread", "secs": 0.1, "chars": len(big), "results": None,
           "is_error": False, "text": big}]
    d = "\n".join(trace.render_events(ev, "data", width=100))
    assert "[+" in d and len(d) < 700
    f = "\n".join(trace.render_events(ev, "full", width=100))
    assert f.count("word") == 400


def test_no_color_codes_unless_asked():
    plain = "\n".join(trace.render_events(trace.demo_events(), "all", color=False, width=100))
    assert "\x1b[" not in plain
    colored = "\n".join(trace.render_events(trace.demo_events(), "all", color=True, width=100))
    assert "\x1b[" in colored


def test_inactive_tracer_does_nothing(tmp_path):
    seen = []
    t = trace.Tracer(switches=(), out=seen.append)
    assert not t.active and not t.heavy
    assert t.emit("turn_start", question="x") is None
    assert seen == [] and list(tmp_path.iterdir()) == []


def test_tracer_shows_chosen_switches_and_saves_everything(tmp_path):
    seen = []
    t = trace.Tracer(switches="flow", out=seen.append, save_dir=tmp_path / "run", color=False, width=100)
    assert t.active and t.heavy                       # saving makes it worth building detail
    for e in trace.demo_events():
        e = dict(e)
        t.emit(e.pop("kind"), **{k: v for k, v in e.items() if k not in ("v", "seq", "turn")})
    assert [ln for ln in seen if ln.strip()] == [ln for ln in FLOW_EXPECTED if ln.strip()]
    saved = [json.loads(ln) for ln in (tmp_path / "run" / "trace.jsonl").read_text().splitlines()]
    assert len(saved) == len(trace.demo_events())     # every event, whatever the switches
    assert all(e["v"] == trace.VERSION for e in saved)
    assert any(e["kind"] == "subcall" for e in saved)
    # a past run can be shown again with other switches, and matches what the live view showed
    again = trace.render_events(saved, "flow", width=100)
    assert [ln for ln in again if ln.strip()] == [ln for ln in seen if ln.strip()]
    assert "DECISION" in "\n".join(trace.render_events(saved, "decisions", width=100))
    txt = (tmp_path / "run" / "trace.txt").read_text()
    assert "DECISION" in txt and "FULL" not in txt


def test_switch_change_takes_effect_and_flag_file_follows(tmp_path):
    seen = []
    t = trace.Tracer(switches=(), out=seen.append, width=100)
    assert not t.active
    t.set_switches("flow")
    assert t.active and (trace.session_dir() / "on").read_text() == "1"
    t.emit("turn_start", question="q", model="m", provider="p", prompt="x")
    assert any("question received" in ln for ln in seen)
    t.set_switches("off")
    assert (trace.session_dir() / "on").read_text() == "0"
    n = len(seen)
    t.emit("turn_start", question="q")
    assert len(seen) == n


def test_server_events_only_written_when_flag_is_on(tmp_path, monkeypatch):
    monkeypatch.setenv(tracelog.ENV, str(tmp_path))
    tracelog.emit("subcall", model="m")
    assert not (tmp_path / "server_events.jsonl").exists()      # no flag file: silent
    (tmp_path / "on").write_text("0")
    tracelog.emit("subcall", model="m")
    assert not (tmp_path / "server_events.jsonl").exists()
    (tmp_path / "on").write_text("1")
    tracelog.emit("subcall", model="m", output="x" * (tracelog.MAX_FIELD + 50))
    row = json.loads((tmp_path / "server_events.jsonl").read_text())
    assert row["src"] == "server" and row["kind"] == "subcall"
    assert "cut" in row["output"] and len(row["output"]) < tracelog.MAX_FIELD + 100


def test_absorb_server_merges_events_and_log_lines(tmp_path):
    seen = []
    t = trace.Tracer(switches="flow,decisions,full", out=seen.append, width=100)
    d = trace.session_dir()
    with open(d / "server_events.jsonl", "a") as f:
        f.write(json.dumps({"src": "server", "t": 1.0, "kind": "embedder_load", "model": "m", "secs": 1.5}) + "\n")
        f.write("not json\n")
    with open(d / "server.log", "a") as f:
        f.write("Traceback (most recent call last): boom\n")
    t.absorb_server()
    text = "\n".join(seen)
    assert "loaded for first use" in text and "server printed an error" in text and "boom" in text
    n = len(seen)
    t.absorb_server()                                   # nothing new: nothing repeated
    assert len(seen) == n


def test_tracing_off_hides_old_server_noise_when_switched_on():
    d = trace.session_dir()
    with open(d / "server.log", "a") as f:
        f.write("old warning from before tracing\n")
    seen = []
    t = trace.Tracer(switches=(), out=seen.append)
    t.set_switches("full")
    t.absorb_server()
    assert not any("old warning" in ln for ln in seen)


def test_recording_context_saves_then_restores(tmp_path):
    before = trace.get()
    with trace.recording(tmp_path / "q1", switches=()) as t:
        assert trace.get() is t
        t.emit("turn_start", question="hello", model="m", provider="p", prompt="x")
    assert trace.get() is before
    assert (tmp_path / "q1" / "trace.jsonl").exists()


def test_a_planted_key_never_reaches_the_trace(tmp_path, monkeypatch):
    key = "sk-" + "ant-api03-" + "PLANTED-FOR-THE-TEST-0123456789"   # built in pieces so the repo scan stays clean
    monkeypatch.setenv("ANTHROPIC_API_KEY", key)
    t = trace.Tracer(switches="all", out=lambda _l: None, save_dir=tmp_path / "r")
    for e in trace.demo_events():
        e = dict(e)
        t.emit(e.pop("kind"), **{k: v for k, v in e.items() if k not in ("v", "seq", "turn")})
    blob = "".join(p.read_text() for p in (tmp_path / "r").iterdir())
    assert key not in blob and "PLANTED-FOR-THE-TEST" not in blob


def test_demo_events_cover_every_kind_the_renderer_knows():
    kinds = {e["kind"] for e in trace.demo_events()}
    handled = {n[1:] for n in dir(trace.Renderer) if n.startswith("_") and not n.startswith("__")}
    for k in kinds:
        assert k in handled, k
