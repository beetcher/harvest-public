"""Stretch 12C: compare the hand-written loop with the Agent SDK version.

    python scripts/compare_harnesses.py                          # code length only
    python scripts/compare_harnesses.py runs/A runs/B            # plus scores, per question
    python scripts/compare_harnesses.py --smoke                  # one real SDK question (Mac, costs cents)

The plan's two questions:
  1. How much code does each take? Counted as lines of code: no blank lines,
     comments or docstrings, so explanations don't count against either.
  2. Do they score the same? Run the test set once per harness:
         python tests/run_tests.py --label loop
         python tests/run_tests.py --harness sdk --label sdk
     then pass both runs/<stamp> folders here.

The SDK version shares the MCP server, prompts, TurnResult and source picking
with the loop, so the line count compares only what differs: the loop and its
guardrails against the SDK setup and message reading.
"""

import argparse
import ast
import io
import json
import sys
import tokenize
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts._cli import run_main  # noqa: E402

FILES = {
    "loop": ["harness/agent.py", "harness/providers.py"],
    "sdk": ["harness/agent_sdk.py"],
}
# The part of agent.py that only the hand-written harness needs (the SDK does
# these itself): the MCP session, call_tool, and run_turn.
LOOP_ONLY = {"Harness": ["start", "_own_session", "call_tool", "close", "run_turn", "_client_for"]}


def code_lines(source: str) -> int:
    """Lines holding code: not blank, not only a comment, not a docstring."""
    doc_lines = set()
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            body = getattr(node, "body", [])
            if body and isinstance(body[0], ast.Expr) and isinstance(
                    getattr(body[0], "value", None), ast.Constant) and isinstance(body[0].value.value, str):
                doc_lines.update(range(body[0].lineno, body[0].end_lineno + 1))
    code = set()
    for tok in tokenize.generate_tokens(io.StringIO(source).readline):
        if tok.type in (tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE, tokenize.INDENT,
                        tokenize.DEDENT, tokenize.ENDMARKER):
            continue
        for ln in range(tok.start[0], tok.end[0] + 1):
            if ln not in doc_lines:
                code.add(ln)
    return len(code)


def function_lines(source: str, cls: str, names: list[str]) -> int:
    tree = ast.parse(source)
    lines = source.splitlines()
    total = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == cls:
            for fn in node.body:
                if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and fn.name in names:
                    start = (fn.decorator_list[0].lineno if fn.decorator_list else fn.lineno)
                    chunk = "\n".join(lines[start - 1: fn.end_lineno])
                    total += code_lines(_dedent(chunk))
    return total


def _dedent(text: str) -> str:
    import textwrap
    return textwrap.dedent(text)


def code_report(root: Path = ROOT) -> dict:
    out = {}
    for name, files in FILES.items():
        out[name] = {f: code_lines((root / f).read_text()) for f in files}
    agent = (root / "harness/agent.py").read_text()
    out["loop_core"] = sum(function_lines(agent, c, n) for c, n in LOOP_ONLY.items())
    return out


def load_run(path: Path) -> dict:
    path = Path(path)
    f = path / "run.json" if path.is_dir() else path
    return json.loads(f.read_text())


def score_report(a: dict, b: dict) -> list[str]:
    qa = {q["id"]: q for q in a["questions"]}
    qb = {q["id"]: q for q in b["questions"]}
    name_a = a.get("label") or a.get("harness", "A")
    name_b = b.get("label") or b.get("harness", "B")
    lines = [f"{'':>4}  {name_a[:18]:18}  {name_b[:18]:18}",
             f"{'score':>4}  {a['passed']}/{a['scored']:<16}  {b['passed']}/{b['scored']}"]
    ta, tb = a["tokens"], b["tokens"]
    lines.append(f"{'tok':>4}  {ta['input'] + ta['output']:<18}  {tb['input'] + tb['output']}")
    lines.append("")
    lines.append(f"{'Q':>4}  {'verdict / calls / tokens':18}")
    differ = []
    for qid in sorted(set(qa) | set(qb)):
        x, y = qa.get(qid), qb.get(qid)
        fx = f"{x['verdict']} {x['model_calls']}c {x['tokens']}t" if x else "-"
        fy = f"{y['verdict']} {y['model_calls']}c {y['tokens']}t" if y else "-"
        lines.append(f"{qid:>4}  {fx:18}  {fy}")
        if x and y and x["verdict"] != y["verdict"]:
            differ.append(qid)
    if differ:
        lines.append(f"\nDifferent verdicts on: {', '.join(f'Q{q}' for q in differ)}. "
                     "Read those transcripts side by side in the two runs folders.")
    elif a["unscored"] or b["unscored"]:
        lines.append("\nSome questions are unscored (expected answers still 'unknown' in "
                     "tests/questions.md), so compare tool use and tokens for those.")
    return lines


def smoke(ask=print) -> int:
    """One real question through the SDK harness. Costs a few cents; Mac only."""
    from harness.agent_sdk import SDKHarness
    h = SDKHarness()
    history = [{"role": "user", "content": "What's the earliest conversation you can find?"}]
    r = h.run_turn(history, verbose=True)
    ask(f"\nstop={r.stop}  calls={r.model_calls}  tools={[t['name'] for t in r.tool_calls]}")
    ask(f"answer: {r.answer[:500]}")
    leaks = [t for t in r.tool_calls if t.get("outside_harvest")]
    if leaks:
        ask("PROBLEM: the SDK used tools outside Harvest. Fix options_kwargs in harness/agent_sdk.py.")
        return 1
    return 0


def main(argv=None, out=print) -> int:
    ap = argparse.ArgumentParser(description="Compare the hand-written harness with the Agent SDK one.")
    ap.add_argument("runs", nargs="*", type=Path, help="two runs/<stamp> folders (or run.json files)")
    ap.add_argument("--smoke", action="store_true", help="ask the SDK harness one real question")
    a = ap.parse_args(argv)
    if a.smoke:
        return smoke(out)
    c = code_report()
    loop_total = sum(c["loop"].values())
    sdk_total = sum(c["sdk"].values())
    out("Lines of code (no blanks, comments or docstrings):")
    for name in ("loop", "sdk"):
        for f, n in c[name].items():
            out(f"  {name:4}  {f:26} {n:>4}")
    out(f"  the loop itself (session, call_tool, run_turn): {c['loop_core']}")
    out(f"  hand-written total {loop_total}, Agent SDK {sdk_total} "
        f"(the SDK file also reuses TurnResult, prompts and source picking from agent.py)")
    if a.runs:
        if len(a.runs) != 2:
            out("Pass exactly two runs folders to compare scores.")
            return 2
        out("")
        for line in score_report(load_run(a.runs[0]), load_run(a.runs[1])):
            out(line)
    return 0


if __name__ == "__main__":
    run_main(main)
