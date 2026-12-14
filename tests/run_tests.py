"""Run every test question through the harness and score the answers (step 8).

    python tests/run_tests.py
    python tests/run_tests.py --prompt system_v1 --model sonnet
    python tests/run_tests.py --only 1,7
    python tests/run_tests.py --model gpt-mini          # OpenAI (stretch 12B)
    python tests/run_tests.py --harness sdk             # Agent SDK (stretch 12C)

Each question gets a fresh history. Every run saves full transcripts (tool calls
included) to runs/<date-time>/ with a run.json naming the prompt and model, and
adds one line to tests/results.md, so prompt versions and models can be compared
by score instead of by feel.

Scoring (answers aren't word-for-word the same each run, so we check substance):
  PASS      a cited thread matches an expected title or id, and every key fact appears
  PASS      for a no-answer question: it says nothing was found
  FAIL      otherwise, with a hint at the likely cause (tools, descriptions, prompt)
  UNSCORED  the entry's expected answer is still "unknown" (fill it on the Mac)
"""

import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import config  # noqa: E402

QUESTIONS = ROOT / "tests" / "questions.md"
RESULTS = ROOT / "tests" / "results.md"
RUNS = ROOT / "runs"

UNKNOWN = {"", "unknown", "tbd", "?"}
NONE = {"none", "n/a", "-"}
NOT_FOUND = re.compile(
    r"(couldn'?t find|could not find|didn'?t find|did not find|no (record|mention|sign|"
    r"conversation|thread)s?|nothing (in|about|on)|not (in|found in) (the|your) archive|"
    r"found nothing|no results)", re.I)


# --- questions.md ----------------------------------------------------------------

def parse_questions(path: Path) -> list[dict]:
    entries, cur = [], None
    for line in path.read_text().splitlines():
        m = re.match(r"^##\s+Q(\d+)", line)
        if m:
            cur = {"id": int(m.group(1))}
            entries.append(cur)
            continue
        if cur is not None:
            kv = re.match(r"^([a-z_]+):\s*(.*)$", line.strip())
            if kv:
                cur[kv.group(1)] = kv.group(2).strip()
    for e in entries:
        for key in ("expected_threads", "expected_ids", "key_facts", "dates"):
            raw = e.get(key, "unknown")
            low = raw.lower()
            e[key] = None if low in UNKNOWN else [] if low in NONE else \
                [x.strip() for x in raw.split("|") if x.strip()]
        na = e.get("no_answer", "false").lower()
        e["no_answer"] = True if na == "true" else None if na not in ("false",) else False
    return [e for e in entries if e.get("question")]


# --- scoring ----------------------------------------------------------------------

def score(entry: dict, result) -> tuple[str, str]:
    """Return (PASS|FAIL|UNSCORED, reason)."""
    answer = result.answer or ""
    low = answer.lower()
    if entry["no_answer"] is None:
        return "UNSCORED", "no_answer not confirmed yet"
    if entry["no_answer"]:
        if NOT_FOUND.search(answer):
            return "PASS", "said nothing was found"
        return "FAIL", "should have said nothing was found; " + _hint(entry, result, found=False)
    if entry["expected_threads"] is None and entry["expected_ids"] is None:
        return "UNSCORED", "expected threads unknown"
    if entry["key_facts"] is None:
        return "UNSCORED", "key facts unknown"

    titles = [t.lower() for t in (entry["expected_threads"] or [])]
    ids = entry["expected_ids"] or []
    cited_titles = [s["title"].lower() for s in result.sources if s.get("title")]
    cited_ids = [s["thread_id"] for s in result.sources]
    thread_ok = (any(t in low or t in cited_titles for t in titles)
                 or any(i in answer or i in cited_ids for i in ids))
    missing = [f for f in entry["key_facts"] if f.lower() not in low]
    if thread_ok and not missing:
        return "PASS", "right thread, key facts present"
    problems = []
    if not thread_ok:
        problems.append("expected thread not cited")
    if missing:
        problems.append("missing facts: " + ", ".join(missing))
    return "FAIL", "; ".join(problems) + "; " + _hint(entry, result)


def _hint(entry, result, found=True) -> str:
    """Rough guess at where a failure came from, to decide what to change first."""
    if not result.tool_calls:
        return "likely cause: system prompt (it answered without searching)"
    if result.stop == "call_limit":
        return "likely cause: tools or prompt (it ran out of calls; searches kept missing)"
    if not found:
        return "likely cause: system prompt (it guessed instead of admitting nothing was found)"
    want = [t.lower() for t in (entry["expected_threads"] or [])]
    want_ids = entry["expected_ids"] or []
    surfaced = any(f["title"].lower() in want or f["thread_id"] in want_ids for f in result.found)
    if not surfaced:
        return "likely cause: tools or tool descriptions (no search surfaced the right thread)"
    return "likely cause: system prompt (the thread was found but not used or cited)"


# --- running -------------------------------------------------------------------------

def run(questions: list[dict], run_turn, model: str, prompt: str,
        runs_dir: Path = RUNS, results_md: Path = RESULTS, label: str = "",
        harness: str = "loop") -> dict:
    from harness import trace
    from harness.agent import history_to_json

    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir = runs_dir / stamp
    out_dir.mkdir(parents=True, exist_ok=True)
    rows, totals = [], {"input": 0, "output": 0, "distill_in": 0, "distill_out": 0}
    for e in questions:
        history = [{"role": "user", "content": e["question"]}]
        try:
            # Every question's steps are saved beside its transcript (runs/<time>/qNN-trace/),
            # whatever the on-screen switches are, so a failure can be traced afterward.
            with trace.recording(out_dir / f"q{e['id']:02d}-trace"):
                r = run_turn(history, model=model, prompt=prompt)
            verdict, reason = score(e, r)
        except Exception as ex:  # one broken question shouldn't stop the run
            from harness.agent import TurnResult
            r = TurnResult(answer=f"[error] {type(ex).__name__}: {ex}", model=model, prompt=prompt)
            verdict, reason = "FAIL", f"harness error: {ex}"
        totals["input"] += r.input_tokens
        totals["output"] += r.output_tokens
        totals["distill_in"] += r.distill_input_tokens
        totals["distill_out"] += r.distill_output_tokens
        tools = [t["name"] for t in r.tool_calls]
        rows.append({"id": e["id"], "type": e.get("type", ""), "question": e["question"],
                     "verdict": verdict, "reason": reason, "tools": tools,
                     "model_calls": r.model_calls, "stop": r.stop,
                     "tokens": r.input_tokens + r.output_tokens})
        (out_dir / f"q{e['id']:02d}.json").write_text(json.dumps({
            "question": e, "verdict": verdict, "reason": reason, "answer": r.answer,
            "sources": r.sources, "found": r.found, "tool_calls": r.tool_calls,
            "stats": {"model_calls": r.model_calls, "messages_sent": r.messages_sent,
                      "input_tokens": r.input_tokens, "output_tokens": r.output_tokens,
                      "distill_input_tokens": r.distill_input_tokens,
                      "distill_output_tokens": r.distill_output_tokens, "stop": r.stop},
            "transcript": history_to_json(history),
        }, indent=2, default=str))

    passed = sum(r["verdict"] == "PASS" for r in rows)
    scored = sum(r["verdict"] != "UNSCORED" for r in rows)
    unscored = len(rows) - scored
    summary = {
        "when": stamp, "model": model, "prompt": prompt, "label": label, "harness": harness,
        "passed": passed, "scored": scored, "unscored": unscored, "tokens": totals,
        "questions": rows,
    }
    (out_dir / "run.json").write_text(json.dumps(summary, indent=2))
    _log(results_md, summary)
    summary["dir"] = str(out_dir)
    return summary


def _log(results_md: Path, s: dict) -> None:
    if not results_md.exists():
        results_md.write_text(
            "# Test results\n\nOne line per run of tests/run_tests.py.\n\n"
            "| when | prompt | model | score | unscored | tokens (main) | tokens (distill) | note |\n"
            "|---|---|---|---|---|---|---|---|\n")
    t = s["tokens"]
    with results_md.open("a") as f:
        f.write(f"| {s['when']} | {s['prompt']} | {s['model']} | {s['passed']}/{s['scored']} | "
                f"{s['unscored']} | {t['input'] + t['output']} | {t['distill_in'] + t['distill_out']} "
                f"| {(s['label'] + (' [sdk]' if s.get('harness') == 'sdk' else '')).strip()} |\n")


def print_table(s: dict) -> None:
    print(f"\nprompt {s['prompt']} | model {s['model']}")
    print(f"{'Q':>3}  {'result':8}  {'calls':>5}  {'tokens':>7}  tools")
    for r in s["questions"]:
        print(f"{r['id']:>3}  {r['verdict']:8}  {r['model_calls']:>5}  {r['tokens']:>7}  "
              f"{', '.join(r['tools']) or '-'}")
    for r in s["questions"]:
        if r["verdict"] == "FAIL":
            print(f"  Q{r['id']}: {r['reason']}")
    t = s["tokens"]
    print(f"\nscore {s['passed']}/{s['scored']} scored ({s['unscored']} unscored), "
          f"tokens {t['input']} in / {t['output']} out, distill {t['distill_in']} / {t['distill_out']}")
    print(f"transcripts: {s['dir']}")
    print(f"step-by-step traces: {s['dir']}/qNN-trace/  (python scripts/show_trace.py <that folder>)")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Score Harvest against tests/questions.md.")
    ap.add_argument("--prompt", default=config.ACTIVE_PROMPT, choices=config.list_system_prompts())
    ap.add_argument("--model", default=None, help=f"one of {list(config.MODELS)} or a model ID")
    ap.add_argument("--questions", type=Path, default=QUESTIONS)
    ap.add_argument("--only", help="comma-separated question numbers, e.g. 1,7")
    ap.add_argument("--label", default="", help="a note for the results.md line")
    ap.add_argument("--harness", default="loop", choices=["loop", "sdk"],
                    help="loop: hand-written (default); sdk: Claude Agent SDK (stretch 12C)")
    ap.add_argument("--trace", default=None, metavar="SWITCHES",
                    help="also show the steps on screen while running (flow, decisions, tokens, "
                         "say, data, full). They are saved either way.")
    a = ap.parse_args(argv)
    qs = parse_questions(a.questions)
    if a.only:
        keep = {int(x) for x in a.only.split(",")}
        qs = [q for q in qs if q["id"] in keep]
    from harness import trace
    from harness.agent import run_turn_for

    trace.configure(a.trace)     # a bad switch name stops here with a plain message
    s = run(qs, run_turn_for(a.harness), config.resolve_model(a.model), a.prompt,
            label=a.label, harness=a.harness)
    print_table(s)
    return 0


if __name__ == "__main__":
    from scripts._cli import run_main
    run_main(main)
