"""The terminal window with the router in front. Scripted: no model, no archive."""

from types import SimpleNamespace

from frontend import chat as chat_mod
from harness.router import Route


def _run(inputs, router):
    it, out, asked = iter(inputs), [], []

    def run_turn(history, **kw):
        asked.append(history[-1]["content"])
        history.append({"role": "assistant", "content": "ok"})
        return SimpleNamespace(answer="an answer", sources=[])

    chat_mod.chat(run_turn, "claude-haiku-5-5", "system_v2", False,
                  ask=lambda p: next(it, "quit"), out=out.append, router=router)
    return "\n".join(out), asked


def _fixed(kind, section=None):
    return lambda line, n: Route(kind=kind, reason="r", rule="t", section=section)


def test_help_is_answered_in_plain_text_with_no_turn():
    out, asked = _run(["how do I use the trace"], _fixed("help", "The trace"))
    assert asked == [] and "THE TRACE" in out


def test_refusal_names_the_way_out_and_search_bypasses_the_router():
    out, asked = _run(["capital of France", "/search capital of France"], _fixed("refuse"))
    assert "/search" in out and asked == ["capital of France"]


def test_slash_help_prints_everything_and_slash_commands_skip_the_router():
    out, asked = _run(["/help", "/find bus idea"], _fixed("refuse"))
    assert "ABOUT HARVEST" in out and "Commands".upper() in out and len(asked) == 1


def test_search_route_and_a_broken_router_both_ask_normally():
    def boom(line, n):
        raise RuntimeError("down")
    assert _run(["bus idea"], _fixed("search"))[1] == ["bus idea"]
    assert _run(["bus idea"], boom)[1] == ["bus idea"]


def test_no_router_means_every_line_is_a_question():
    assert _run(["how does harvest work"], None)[1] == ["how does harvest work"]


def test_terminal_records_the_route_in_the_trace(tmp_path):
    from harness import trace
    t = trace.Tracer(("decisions",), out=lambda l: None, save_dir=tmp_path, color=False)
    old, trace._tracer = trace._tracer, t
    try:
        _run(["how do I use the trace"], _fixed("help", "The trace"))
    finally:
        trace._tracer = old
    saved = (tmp_path / "trace.jsonl").read_text()
    assert '"kind": "route"' in saved and '"route": "help"' in saved


def test_show_trace_replays_a_run_that_has_a_route_event(tmp_path):
    import json
    from harness import trace
    from scripts import show_trace
    route = {"v": trace.VERSION, "seq": 0, "turn": 0, "t": 0, "kind": "route", "route": "search",
             "rule": "default", "reason": "no rule matched", "in_tokens": 0, "out_tokens": 0, "cost": None}
    (tmp_path / "trace.jsonl").write_text("\n".join(json.dumps(e) for e in [route] + trace.demo_events()))
    events = show_trace.load_events(tmp_path)
    lines = trace.render_events(events, ("decisions",), color=False, width=100)
    assert any("route" in l and "no rule matched" in l for l in lines) and len(events) == len(trace.demo_events()) + 1
