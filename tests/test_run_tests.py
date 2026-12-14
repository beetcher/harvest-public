import json
from pathlib import Path

from harness.agent import TurnResult
from tests import run_tests

ROOT = Path(__file__).resolve().parents[1]


def test_real_questions_parse_and_are_all_unscored():
    qs = run_tests.parse_questions(ROOT / "tests" / "questions.md")
    assert [q["id"] for q in qs] == list(range(1, 11))
    assert qs[0]["question"].startswith("Has Todd ever discussed a bus")
    assert all(q["expected_threads"] is None for q in qs if q["id"] != 8)
    for q in qs:
        assert run_tests.score(q, TurnResult(answer="anything"))[0] == "UNSCORED"


def _r(answer, sources=(), found=(), tools=("search_keyword",), stop="end_turn"):
    return TurnResult(answer=answer, sources=list(sources), found=list(found), stop=stop,
                      tool_calls=[{"name": t} for t in tools])


def test_scoring():
    qs = {q["id"]: q for q in run_tests.parse_questions(ROOT / "tests" / "sample_questions.md")}
    src = [{"thread_id": "x", "title": "Campus shuttle network for colleges", "date": "2025-03-14"}]
    assert run_tests.score(qs[1], _r("It linked two campuses and the airport.", src))[0] == "PASS"
    v, why = run_tests.score(qs[1], _r("It linked two campuses.", src))
    assert v == "FAIL" and "airport" in why
    v, why = run_tests.score(qs[1], _r("No idea.", tools=()))
    assert v == "FAIL" and "without searching" in why
    v, why = run_tests.score(qs[1], _r("Something else.", found=[{"thread_id": "y", "title": "Chicago"}]))
    assert "no search surfaced" in why
    v, why = run_tests.score(qs[1], _r("Something else.", found=src))
    assert "found but not used" in why
    assert run_tests.score(qs[4], _r("I couldn't find anything about Antarctica."))[0] == "PASS"
    assert run_tests.score(qs[4], _r("Yes, in 2025 you planned it."))[0] == "FAIL"


def test_run_saves_transcripts_and_logs(tmp_path):
    qs = run_tests.parse_questions(ROOT / "tests" / "sample_questions.md")

    def fake_turn(history, model, prompt):
        history.append({"role": "assistant", "content": [{"type": "text", "text": "no"}]})
        if "Antarctica" in history[0]["content"]:
            raise RuntimeError("boom")
        return TurnResult(answer="Two campuses and the airport: Campus shuttle network for colleges",
                          sources=[{"thread_id": "x", "title": "Campus shuttle network for colleges"}],
                          model=model, prompt=prompt, input_tokens=10, output_tokens=2,
                          tool_calls=[{"name": "search_semantic"}], model_calls=2)

    s = run_tests.run(qs, fake_turn, "claude-haiku-5-5", "system_v2",
                      runs_dir=tmp_path / "runs", results_md=tmp_path / "results.md", label="t")
    out = Path(s["dir"])
    meta = json.loads((out / "run.json").read_text())
    assert meta["model"] == "claude-haiku-5-5" and meta["prompt"] == "system_v2"
    assert (out / "q01.json").exists() and len(list(out.glob("q*.json"))) == 4
    assert s["passed"] == 1 and s["scored"] == 4      # Q1 passes, an error fails Q4
    assert "harness error" in s["questions"][3]["reason"]
    log = (tmp_path / "results.md").read_text()
    assert "| system_v2 | claude-haiku-5-5 | 1/4 |" in log
