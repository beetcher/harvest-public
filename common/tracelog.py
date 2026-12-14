"""Trace events written from inside the MCP server process (step 13).

The harness and the MCP server are separate processes, so details that only the
server knows (what the hidden distill call was asked, when the search model
loaded, a result the server cut short) travel by file. The harness picks a
private temp folder, puts its path in HARVEST_TRACE_DIR, and writes "1" or "0"
into a file called `on` there to switch recording on and off while it runs.

emit() does nothing unless that folder exists and `on` says 1, so the server and
the tools behave exactly as before when nobody is tracing. No secrets go in:
callers pass only text the model already saw or that the user already typed.
"""

import json
import os
import time
from pathlib import Path

ENV = "HARVEST_TRACE_DIR"
MAX_FIELD = 200_000   # characters kept per field, so one event can't flood the log


def trace_dir() -> Path | None:
    d = os.environ.get(ENV)
    return Path(d) if d else None


def enabled() -> bool:
    d = trace_dir()
    if d is None:
        return False
    try:
        return (d / "on").read_text().strip() == "1"
    except OSError:
        return False


def clip(value):
    if isinstance(value, str) and len(value) > MAX_FIELD:
        return value[:MAX_FIELD] + f" … [cut, {len(value):,} chars in all]"
    return value


def emit(kind: str, **fields) -> None:
    """Append one event line, if tracing is on. Never raises."""
    if not enabled():
        return
    event = {"src": "server", "t": time.time(), "kind": kind,
             **{k: clip(v) for k, v in fields.items()}}
    try:
        with open(trace_dir() / "server_events.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(event, ensure_ascii=False, default=str) + "\n")
    except OSError:
        pass
