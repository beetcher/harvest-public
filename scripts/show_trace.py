"""Show a saved trace again, with any switches (step 13).

    python scripts/show_trace.py runs/chat-20261201-130000/              # flow + decisions + tokens
    python scripts/show_trace.py runs/20261201-130500/q03-trace/ --show judge
    python scripts/show_trace.py runs/chat-.../trace.jsonl --show flow --turn 2
    python scripts/show_trace.py runs/chat-.../ --list                   # one line per question
    python scripts/show_trace.py --demo --show all                       # a made-up run, no files

The saved log keeps every detail whatever was on screen at the time, so you can
look at the same run as just the flow, then again with decisions, then in full.
Nothing here calls a model.
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from common.errors import ConfigError
from harness import trace


def load_events(path: Path) -> list[dict]:
    p = Path(path)
    if p.is_dir():
        p = p / "trace.jsonl"
    if not p.exists():
        raise ConfigError(f"No saved trace at {p}. Point at a folder or trace.jsonl under runs/.")
    events = []
    for n, raw in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
        if not raw.strip():
            continue
        try:
            events.append(json.loads(raw))
        except ValueError:
            raise ConfigError(f"{p} line {n} isn't a trace event. Was the file edited?") from None
    newer = [e for e in events if isinstance(e.get("v"), int) and e["v"] > trace.VERSION]
    if newer:
        raise ConfigError(f"{p} was written by a newer Harvest (trace format {newer[0]['v']}); "
                          "update Harvest to read it.")
    return events


def list_turns(events: list[dict]) -> list[str]:
    rows = []
    ends = {e.get("turn"): e for e in events if e.get("kind") == "turn_end"}
    for e in events:
        if e.get("kind") != "turn_start":
            continue
        end = ends.get(e.get("turn"), {})
        q = " ".join(str(e.get("question", "")).split())
        q = q if len(q) <= 70 else q[:69] + "…"
        tail = (f"{end.get('calls')} calls, {int(end.get('in_tokens') or 0):,} in / "
                f"{int(end.get('out_tokens') or 0):,} out, {end.get('stop')}") if end else "no end recorded"
        rows.append(f"turn {e.get('turn'):>2}  {q}   [{tail}]")
    return rows


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Show a saved Harvest trace with chosen switches.")
    ap.add_argument("path", nargs="?", help="a run folder or trace.jsonl under runs/")
    ap.add_argument("--show", default="flow,decisions,tokens", metavar="SWITCHES",
                    help="flow, decisions, tokens, say, data, full, or judge / all (default: "
                         "flow,decisions,tokens)")
    ap.add_argument("--turn", type=int, help="only this turn (question) number")
    ap.add_argument("--list", action="store_true", help="list the turns instead of showing them")
    ap.add_argument("--demo", action="store_true", help="show a made-up run, to see the layout")
    ap.add_argument("--no-color", action="store_true")
    a = ap.parse_args(argv)
    if a.demo:
        events = trace.demo_events()
    elif a.path:
        events = load_events(Path(a.path))
    else:
        ap.error("give a run folder, or --demo")
    if a.turn is not None:
        events = [e for e in events if e.get("turn") == a.turn]
        if not events:
            raise ConfigError(f"No turn {a.turn} in this trace. Use --list to see the turns.")
    if a.list:
        print("\n".join(list_turns(events)) or "No turns recorded.")
        return 0
    color = False if a.no_color else (sys.stdout.isatty() and "NO_COLOR" not in __import__("os").environ)
    print("\n".join(trace.render_events(events, a.show, color=color)))
    return 0


if __name__ == "__main__":
    from scripts._cli import run_main
    run_main(main)
