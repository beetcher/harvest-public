from harness.agent import TurnResult
from frontend import chat as chat_mod
from frontend.web import create_app


def _turn(answers):
    calls = []

    def run_turn(history, model=None, prompt=None, verbose=False):
        calls.append({"model": model, "prompt": prompt, "len": len(history)})
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        history.append({"role": "assistant", "content": [{"type": "text", "text": a}]})
        return TurnResult(answer=a, sources=[{"title": "T", "date": "2025-01-01", "thread_id": "x"}],
                          model=model, prompt=prompt)
    return run_turn, calls


def test_chat_commands_and_history():
    run_turn, calls = _turn(["first", RuntimeError("down"), "second", "third"])
    inputs = iter(["hello", "/model", "2", "/prompt", "1", "again", "retry", "/new", "fresh", "quit"])
    out = []
    chat_mod.chat(run_turn, "claude-haiku-5-5", "system_v2", False,
                  ask=lambda p: (out.append(p), next(inputs))[1], out=out.append)
    assert calls[0] == {"model": "claude-haiku-5-5", "prompt": "system_v2", "len": 1}
    assert calls[1]["model"] == "claude-sonnet-5-5" and calls[1]["prompt"] == "system_v1"
    assert calls[2]["len"] == 3            # the failed turn was dropped from history
    assert calls[3]["len"] == 1            # /new cleared it
    assert any(p.startswith("[sonnet · system_v1] you>") for p in out if isinstance(p, str))
    assert any("[error] RuntimeError" in str(o) for o in out)
    assert any("Sources:" in str(o) for o in out)


def test_web_page_and_ask():
    run_turn, calls = _turn(["hi there", "again"])
    app = create_app(run_turn)
    c = app.test_client()
    page = c.get("/").get_data(as_text=True)
    assert "No login" in page and 'value="sonnet"' in page
    r = c.post("/ask", json={"question": "hello", "model": "sonnet", "prompt": "system_v1"}).get_json()
    assert r["answer"] == "hi there" and r["model"] == "claude-sonnet-5-5"
    c.post("/ask", json={"question": "more"})
    assert calls[1]["len"] == 3            # same browser session keeps its history
    assert c.post("/ask", json={"question": ""}).status_code == 400
    assert c.post("/ask", json={"question": "x", "prompt": "evil"}).status_code == 400
    c.post("/new")
