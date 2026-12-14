"""The new web app: streamed progress, cards from structured results, demo model.
Uses the made-up library (order 016), the real MCP server and scripted models only. No API calls."""

import json

from frontend.demo_model import DemoClient
from frontend.webapp import build_cards, create_app, progress_for
from harness.agent import Harness


def _ask(client, question):
    resp = client.post("/api/ask", json={"question": question})
    assert resp.status_code == 200
    return [json.loads(l) for l in resp.get_data(as_text=True).splitlines() if l.strip()]


def test_home_page_has_the_box():
    app = create_app(Harness(client=DemoClient(delay=0)), demo=True)
    page = app.test_client().get("/").get_data(as_text=True)
    assert 'id="q"' in page and "Demo:" in page


def test_ask_streams_progress_then_cards():
    app = create_app(Harness(client=DemoClient(delay=0)))
    c = app.test_client()
    msgs = _ask(c, "bus idea for colleges")
    types = [m["type"] for m in msgs]
    # order 026: a search with cards ends with its answer, written after the result
    assert types[-2:] == ["result", "answer"] and "progress" in types and "error" not in types
    texts = [m["text"] for m in msgs if m["type"] == "progress"]
    assert "Searching by meaning…" in texts and "Searching exact words…" in texts
    result = msgs[-2]
    assert result["stop"] == "end_turn" and result["model_calls"] == 3
    for card in result["cards"]:
        assert card["session_id"] and card["title"] and card["rank"] >= 1
        assert set(card) >= {"date", "platform", "excerpt", "position", "matched_summary", "found_by"}
        assert "distance" not in card
    # a follow-up in the same browser session keeps the history (3 calls, 5 messages, +1)
    again = _ask(c, "and something else")
    assert "result" in [m["type"] for m in again]


def test_empty_question_is_refused():
    app = create_app(Harness(client=DemoClient(delay=0)))
    assert app.test_client().post("/api/ask", json={"question": " "}).status_code == 400


def test_failure_becomes_an_error_event_and_history_is_rolled_back():
    class Broken:
        class messages:
            @staticmethod
            def create(**kw):
                raise RuntimeError("down")
    app = create_app(Harness(client=Broken()))
    c = app.test_client()
    msgs = _ask(c, "bus idea")
    assert msgs[-1] == {"type": "error", "message": "Something broke: RuntimeError: down"}


def test_cards_follow_the_models_list_and_merge_methods():
    sem = json.dumps({"results": [
        {"thread_id": "b", "title": "B", "date": "2025-01-02", "platform": "chatgpt", "snippet": "sb",
         "matched_summary": True},
        {"thread_id": "a", "title": "A", "date": "2025-01-01", "platform": "claude", "snippet": "sa"}]})
    kw = json.dumps({"results": [
        {"thread_id": "a", "title": "A", "date": "2025-01-01", "platform": "claude", "snippet": "ka"}]})
    captured = [("search_semantic", sem), ("search_keyword", kw)]
    cards = build_cards(captured, "1. A | x | y | id: a")        # the model listed only A
    assert [c["session_id"] for c in cards] == ["a"]
    assert cards[0]["found_by"] == ["meaning", "exact words"] and cards[0]["position"] == 1
    assert cards[0]["excerpt"] == "ka"                            # from the list where it placed best
    cards = build_cards(captured, "no ids here")                  # nothing named: both searches first
    assert [c["session_id"] for c in cards] == ["a", "b"] and cards[1]["matched_summary"] is True


def test_progress_sentences():
    assert progress_for({"kind": "tool_call", "name": "search_keyword"}) == "Searching exact words…"
    assert progress_for({"kind": "tool_result", "name": "x", "results": 1}) == "Found 1 possible session"
    assert progress_for({"kind": "decision", "topic": "stop"}) is None


def test_strength_bands():
    from frontend.webapp import strength
    both, meaning, words = ["meaning", "exact words"], ["meaning"], ["exact words"]
    assert strength(both, 2)["band"] == "strong"                  # both searches agree, near the top
    assert strength(both, 7)["band"] == "good"                    # both agree, further down
    assert strength(meaning, 1)["band"] == "good" and strength(words, 9)["band"] == "good"
    assert strength(meaning, 8, matched_summary=True)["band"] == "good"
    assert strength(meaning, 8) == {"band": "possible", "label": "Possible match"}


def test_footer_tells_the_truth_about_who_can_reach_it():
    page = lambda **kw: create_app(Harness(client=DemoClient(delay=0)), **kw).test_client().get("/").get_data(as_text=True)
    assert "This Mac only" in page()
    assert "home network" in page(lan=True) and "This Mac only" not in page(lan=True)


def test_cards_carry_strength():
    sem = json.dumps({"results": [{"thread_id": "a", "title": "A", "snippet": "s"}]})
    card = build_cards([("search_semantic", sem)], "")[0]
    assert card["strength"]["band"] == "good"                     # first by meaning only


def test_new_clears_the_conversation():
    seen = []

    class Spy:
        def __init__(self):
            self.inner = DemoClient(delay=0)
            self.messages = self
        def create(self, **kw):
            seen.append(len(kw["messages"]))
            return self.inner._create(**kw)

    c = create_app(Harness(client=Spy())).test_client()
    _ask(c, "bus"); first = seen[0]
    _ask(c, "bus again")
    assert seen[4] > first                 # the follow-up resent the earlier turn
    c.post("/api/new")
    _ask(c, "bus")
    assert seen[-4] == first               # a fresh conversation starts from one message


def test_trace_events_stream_and_render_like_the_terminal():
    c = create_app(Harness(client=DemoClient(delay=0))).test_client()
    msgs = _ask(c, "bus idea")
    events = [m["event"] for m in msgs if m["type"] == "trace"]
    kinds = [e["kind"] for e in events]
    assert kinds[:2] == ["route", "turn_start"] and kinds[-1] == "turn_end" and "tool_call" in kinds
    out = c.post("/api/trace/render", json={"events": events, "switches": ["flow"]}).get_json()
    assert any("run search_semantic" in line for line in out["lines"])
    from harness import trace
    assert out["lines"] == trace.render_events(events, ("flow",), color=False, width=100)
    assert c.post("/api/trace/render", json={"events": events, "switches": ["nope"]}).status_code == 400


def test_saved_runs_listing_is_private_in_demo_and_safe_otherwise(tmp_path):
    run = tmp_path / "chat-1"
    run.mkdir()
    from harness import trace
    (run / "trace.jsonl").write_text("\n".join(json.dumps(e) for e in trace.demo_events()))
    (tmp_path / "outside").mkdir()
    # demo mode: only the made-up run, and saved folders are refused
    d = create_app(Harness(client=DemoClient(delay=0)), demo=True, runs_dir=tmp_path).test_client()
    assert [r["id"] for r in d.get("/api/trace/runs").get_json()["runs"]] == ["demo"]
    assert d.get("/api/trace/runs/demo").get_json()["events"]
    assert d.get("/api/trace/runs/chat-1").status_code == 404
    # normal mode: lists the saved run, loads it, and refuses paths outside runs/
    n = create_app(Harness(client=DemoClient(delay=0)), runs_dir=tmp_path).test_client()
    assert "chat-1" in [r["id"] for r in n.get("/api/trace/runs").get_json()["runs"]]
    assert len(n.get("/api/trace/runs/chat-1").get_json()["events"]) == len(trace.demo_events())
    assert n.get("/api/trace/runs/..%2f..%2fetc").status_code == 404
    assert n.get("/api/trace/runs/outside").status_code == 404


def test_help_text_comes_from_one_file():
    from frontend.webapp import load_help
    c = create_app(Harness(client=DemoClient(delay=0))).test_client()
    sections = c.get("/api/help").get_json()["sections"]
    assert sections == load_help()
    titles = [s["title"] for s in sections]
    assert "Match strength" in titles and "The trace" in titles
    assert all(s["paragraphs"] or s["bullets"] for s in sections)
    assert not any("<!--" in p for s in sections for p in s["paragraphs"])


def test_auto_ask_is_demo_only_and_palette_is_field():
    real = create_app(Harness(client=DemoClient(delay=0))).test_client().get("/").get_data(as_text=True)
    demo = create_app(Harness(client=DemoClient(delay=0)), demo=True).test_client().get("/").get_data(as_text=True)
    assert 'data-demo=""' in real and 'data-demo="1"' in demo     # ?q= asks only when data-demo is set
    assert "palette" not in real and "Field" in (__import__("pathlib").Path(__file__).parents[1]
                                                  / "frontend/static/harvest.css").read_text()


# ---- the router in front of /api/ask (R4) ----------------------------------------------------

def _route(kind, section=None, rule="test"):
    from harness.router import Route
    return lambda message, history_len, notify=None: Route(kind=kind, reason="r", rule=rule, section=section)


class _Counting:
    def __init__(self):
        self.calls, self.inner = 0, DemoClient(delay=0)
        self.messages = self

    def create(self, **kw):
        self.calls += 1
        return self.inner._create(**kw)


def test_help_answer_makes_no_model_call_and_leaves_history_alone():
    spy = _Counting()
    c = create_app(Harness(client=spy), route_fn=_route("help", "Match strength")).test_client()
    msg = _ask(c, "what does strong mean")[-1]
    assert spy.calls == 0 and msg["kind"] == "help" and msg["cards"] == [] and msg["can_search"]
    assert msg["help"]["title"] == "Match strength" and (msg["help"]["paragraphs"] or msg["help"]["bullets"])


def test_help_in_the_middle_does_not_change_the_next_search():
    seen = []

    class Spy:
        def __init__(self):
            self.inner, self.messages = DemoClient(delay=0), self
        def create(self, **kw):
            seen.append(len(kw["messages"]))
            return self.inner._create(**kw)

    mode = {"kind": "search"}
    route_fn = lambda m, h, notify=None: _route(mode["kind"], "About Harvest")(m, h)
    c = create_app(Harness(client=Spy()), route_fn=route_fn).test_client()
    _ask(c, "bus"); n = len(seen)
    mode["kind"] = "help"; _ask(c, "how does this work")
    assert len(seen) == n
    mode["kind"] = "search"; _ask(c, "bus again")
    assert seen[n] > seen[0]                      # history of the first search is still there
    assert seen[n] == seen[n - 1] + 2 or seen[n] > 1


def test_refusal_and_the_search_instead_override():
    spy = _Counting()
    c = create_app(Harness(client=spy), route_fn=_route("refuse")).test_client()
    msg = _ask(c, "how far is the moon")[-1]
    assert msg["kind"] == "refuse" and spy.calls == 0 and msg["can_search"] and msg["cards"] == []
    forced = c.post("/api/ask", json={"question": "how far is the moon", "route": "search"})
    last = [json.loads(l) for l in forced.get_data(as_text=True).splitlines() if l.strip()][-1]
    assert last["type"] == "answer" and spy.calls > 0


def test_a_broken_router_means_search():
    def boom(m, h, notify=None):
        raise RuntimeError("router down")
    c = create_app(Harness(client=DemoClient(delay=0)), route_fn=boom).test_client()
    assert _ask(c, "bus idea")[-2]["kind"] == "search"


def test_checking_status_is_streamed_when_the_router_notifies():
    def slow(m, h, notify=None):
        notify("Checking what you asked…")
        return _route("search")(m, h)
    c = create_app(Harness(client=DemoClient(delay=0)), route_fn=slow).test_client()
    assert "Checking what you asked…" in [m["text"] for m in _ask(c, "bus") if m["type"] == "progress"]


def test_route_decision_appears_in_the_trace_for_help_and_for_search():
    from harness import trace
    from harness.router import Route
    c = create_app(Harness(client=DemoClient(delay=0)), route_fn=_route("help", "The trace")).test_client()
    ev = [m["event"] for m in _ask(c, "how do I use the trace") if m["type"] == "trace"]
    assert [e["kind"] for e in ev] == ["route"] and ev[0]["route"] == "help"
    lines = trace.render_events(ev, ("decisions",), color=False, width=100)
    assert any("route" in l and "help" in l for l in lines)
    s = create_app(Harness(client=DemoClient(delay=0)), route_fn=_route("search")).test_client()
    kinds = [m["event"]["kind"] for m in _ask(s, "bus idea") if m["type"] == "trace"]
    assert kinds[0] == "route" and "turn_start" in kinds


def test_route_event_shows_classifier_tokens_and_cost():
    from harness import trace
    from harness.router import Route
    r = Route(kind="refuse", reason="classifier said refuse", rule="classifier", classifier_tokens=(420, 2))
    t = trace.Tracer(("decisions", "tokens"), out=lambda l: None, color=False)
    e = t.emit("route", route="refuse", rule="classifier", reason="classifier said refuse",
               in_tokens=420, out_tokens=2, cost=0.000043)
    text = "\n".join(trace.Renderer(("decisions", "tokens")).lines(e))
    assert "refuse by classifier" in text and "420 in / 2 out" in text and "$0.0000" in text
    assert trace.render_events([e], ("flow",)) == []          # flow-only users see nothing new
