"""Step 13, phase 3: /trace in chat, saved traces in test runs, the replay script."""

import json

import pytest

from common.errors import ConfigError
from frontend import chat as chat_mod
from harness import trace
from harness.agent import TurnResult
from scripts import show_trace


@pytest.fixture(autouse=True)
def _restore_tracer():
    yield
    trace.configure(())


def _chat(inputs, tracer, run_turn=None):
    out, calls = [], []

    def default_turn(history, model=None, prompt=None, verbose=False):
        calls.append({"verbose": verbose})
        tracer.emit("turn_start", question=history[-1]["content"], model="m", provider="p", prompt="x")
        tracer.emit("decision", topic="tools", text="offered 5, chose search_keyword")
        history.append({"role": "assistant", "content": [{"type": "text", "text": "ok"}]})
        return TurnResult(answer="ok", model=model, prompt=prompt)

    it = iter(inputs)
    prompts = []
    chat_mod.chat(run_turn or default_turn, "claude-haiku-5-5", "system_v2", True,
                  ask=lambda p: (prompts.append(p), next(it))[1], out=out.append, tracer=tracer)
    return out, calls, prompts


def test_trace_command_changes_what_you_see_between_questions():
    shown = []
    tracer = trace.Tracer("", out=shown.append, color=False, width=100)
    out, calls, prompts = _chat(
        ["first", "/trace flow,decisions", "second", "/trace", "/trace off", "third", "quit"], tracer)
    assert shown.count("you         -> harness       question received") == 1      # only the second question
    assert any("DECISION" in ln for ln in shown)
    assert any("trace is on: flow,decisions" in str(o) for o in out)
    assert any("flow       each hop" in str(o) for o in out)                    # /trace lists the switches
    assert any("trace is off" in str(o) for o in out)
    assert any("trace flow,decisions] you>" in p for p in prompts)                 # the prompt shows it
    assert prompts[0].startswith("[haiku · system_v2] you>")
    assert [c["verbose"] for c in calls] == [False, False, False]                  # /trace owns the output


def test_a_bad_trace_switch_is_a_plain_message_and_chat_goes_on():
    tracer = trace.Tracer("flow", out=lambda _l: None, color=False)
    out, _, _ = _chat(["/trace loud", "/trace", "quit"], tracer)
    assert any("[harvest]" in str(o) and "loud" in str(o) for o in out)
    assert tracer.switches == ("flow",)                                            # unchanged


def test_chat_without_a_tracer_keeps_the_old_flag_and_says_so():
    seen = []

    def run_turn(history, model=None, prompt=None, verbose=False):
        seen.append(verbose)
        history.append({"role": "assistant", "content": [{"type": "text", "text": "ok"}]})
        return TurnResult(answer="ok")

    out = []
    it = iter(["q", "/trace flow", "quit"])
    chat_mod.chat(run_turn, "m", "system_v2", True, ask=lambda p: next(it), out=out.append)
    assert seen == [True]
    assert any("isn't available" in str(o) for o in out)


def test_chat_saves_only_while_tracing_is_on(tmp_path):
    tracer = trace.Tracer("", out=lambda _l: None, color=False, save_if_on=tmp_path / "chat-x")
    assert tracer.save_dir is None and not tracer.active
    tracer.set_switches("flow")
    assert tracer.save_dir == tmp_path / "chat-x" and tracer.active
    tracer.emit("turn_start", question="hello", model="m", provider="p", prompt="x")
    tracer.set_switches("off")
    tracer.emit("turn_start", question="ignored", model="m", provider="p", prompt="x")
    rows = (tmp_path / "chat-x" / "trace.jsonl").read_text().splitlines()
    assert len(rows) == 1 and json.loads(rows[0])["question"] == "hello"


def test_run_tests_saves_a_trace_per_question_and_restores_the_tracer(tmp_path):
    from tests import run_tests
    before = trace.get()

    def run_turn(history, model=None, prompt=None):
        t = trace.get()
        t.emit("turn_start", question=history[0]["content"], model=model, provider="p", prompt=prompt)
        t.emit("turn_end", answer="Nothing found.", stop="end_turn", calls=1, in_tokens=1, out_tokens=1,
               cost=None, sources=[], secs=0.1)
        history.append({"role": "assistant", "content": [{"type": "text", "text": "Nothing found."}]})
        return TurnResult(answer="Nothing found.", model=model, prompt=prompt)

    qs = [{"id": 1, "question": "What was the first thing?", "type": "x", "expected_threads": [],
           "expected_ids": [], "dates": [], "key_facts": [], "no_answer": True},
          {"id": 2, "question": "And the second?", "type": "x", "expected_threads": [],
           "expected_ids": [], "dates": [], "key_facts": [], "no_answer": True}]
    s = run_tests.run(qs, run_turn, "m", "system_v2", runs_dir=tmp_path / "runs",
                      results_md=tmp_path / "results.md")
    for n, q in ((1, "What was the first thing?"), (2, "And the second?")):
        events = show_trace.load_events(tmp_path / "runs" / s["dir"].split("/")[-1] / f"q{n:02d}-trace")
        assert events[0]["question"] == q and events[-1]["kind"] == "turn_end"
    assert trace.get() is before


def test_replay_script_matches_the_live_view_and_takes_any_switches(tmp_path, capsys):
    shown = []
    t = trace.Tracer("flow,decisions", out=shown.append, save_dir=tmp_path / "r", color=False, width=110)
    for e in trace.demo_events():
        e = dict(e)
        t.emit(e.pop("kind"), **{k: v for k, v in e.items() if k not in ("v", "seq", "turn")})
    show_trace.main([str(tmp_path / "r"), "--show", "flow,decisions", "--no-color"])
    replay = capsys.readouterr().out.splitlines()
    assert [ln for ln in replay if ln.strip()] == [ln for ln in shown if ln.strip()]
    show_trace.main([str(tmp_path / "r" / "trace.jsonl"), "--show", "judge", "--no-color"])
    judge = capsys.readouterr().out
    assert "TOKENS" in judge and "harness     ->" not in judge
    show_trace.main([str(tmp_path / "r"), "--list"])
    listing = capsys.readouterr().out
    assert "turn  1" in listing and "3 calls" in listing and "bus idea" in listing
    show_trace.main([str(tmp_path / "r"), "--turn", "1", "--show", "full", "--no-color"])
    assert "distill instructions" in capsys.readouterr().out


def test_replay_script_errors_are_plain(tmp_path):
    with pytest.raises(ConfigError, match="No saved trace"):
        show_trace.main([str(tmp_path / "nothing")])
    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / "trace.jsonl").write_text("not json\n")
    with pytest.raises(ConfigError, match="line 1"):
        show_trace.main([str(bad)])
    newer = tmp_path / "newer"
    newer.mkdir()
    (newer / "trace.jsonl").write_text(json.dumps({"v": 99, "kind": "turn_start"}) + "\n")
    with pytest.raises(ConfigError, match="newer Harvest"):
        show_trace.main([str(newer)])
    with pytest.raises(ConfigError, match="No turn 7"):
        show_trace.main(["--demo", "--turn", "7"])


def test_demo_runs_without_files(capsys):
    show_trace.main(["--demo", "--show", "all", "--no-color"])
    out = capsys.readouterr().out
    assert "DECISION" in out and "FULL" in out and "question received" in out
