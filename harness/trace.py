"""Trace switches: watch Harvest work (step 13, development mode).

The harness, the MCP server and the tools record small EVENTS as things happen.
A RENDERER turns events into screen lines, showing only the kinds you switched
on. A saved log keeps every event, so a past run can be shown again with any
switches (scripts/show_trace.py).

Switches (combine them with commas):

  flow       each hop between you, harness, MCP server, tool, library (harvest.db), model
  decisions  offered vs chosen, found vs opened, why it stopped, cut-off results
  tokens     per call, running totals, estimated cost (distill counted apart)
  say        text or reasoning the model writes, if it returns any
  data       short previews of what was sent and returned
  full       exact text at every step

Presets: judge (decisions + say + tokens), all, off. `verbose` is flow + tokens.

Nothing here talks to a model. When no switch is on and nothing is being saved,
every emit() call returns at once and nothing extra is built.
"""

import atexit
import json
import os
import shutil
import sys
import tempfile
import textwrap
import time
from contextlib import contextmanager
from pathlib import Path

from common import tracelog
from common.errors import ConfigError

VERSION = 1      # saved events carry this, so old logs stay readable
SWITCHES = ("flow", "decisions", "tokens", "say", "data", "full")
PRESETS = {
    "flow": ("flow",),
    "judge": ("decisions", "say", "tokens"),
    "all": SWITCHES,
    "verbose": ("flow", "tokens"),   # what --verbose always meant
    "off": (),
    "none": (),
}
TEXT_LOG_SWITCHES = ("flow", "decisions", "tokens", "say", "data")   # trace.txt: everything but full
PREVIEW_CHARS = 300


def parse_switches(spec) -> tuple:
    """"flow,decisions" / "judge" / ["flow"] -> ("flow", "decisions") in a fixed order."""
    if spec is None:
        return ()
    if isinstance(spec, (list, tuple, set, frozenset)):
        items = [str(s).strip().lower() for s in spec]
    else:
        items = [s.strip().lower() for s in str(spec).replace("+", ",").split(",") if s.strip()]
    chosen = set()
    for item in items:
        if item in PRESETS:
            chosen.update(PRESETS[item])
        elif item in SWITCHES:
            chosen.add(item)
        else:
            raise ConfigError(f"Unknown trace switch {item!r}. Use any of {', '.join(SWITCHES)}, "
                              "or a preset: judge, all, off.")
    return tuple(s for s in SWITCHES if s in chosen)


# --- the private working folder shared with the MCP server ------------------------------

_session_dir: Path | None = None


def session_dir() -> Path:
    """A private temp folder for this process: server events, server messages, the on/off flag."""
    global _session_dir
    if _session_dir is None:
        _session_dir = Path(tempfile.mkdtemp(prefix="harvest-trace-"))   # owner-only (0700)
        (_session_dir / "on").write_text("0")
        os.environ[tracelog.ENV] = str(_session_dir)
        atexit.register(_cleanup)
    return _session_dir


def _cleanup() -> None:
    if _session_dir is not None:
        shutil.rmtree(_session_dir, ignore_errors=True)   # only the folder this process made


def server_log_path() -> Path:
    return session_dir() / "server.log"


def tail_server_log(lines: int = 12) -> str:
    """The last lines the MCP server printed, for error messages."""
    try:
        text = server_log_path().read_text(errors="replace")
    except OSError:
        return ""
    return "\n".join(text.strip().splitlines()[-lines:])


# --- small formatting helpers ----------------------------------------------------------

def _dur(seconds) -> str:
    if seconds is None:
        return ""
    return f"{seconds * 1000:.0f} ms" if seconds < 1 else f"{seconds:.1f}s"


def _num(n) -> str:
    return f"{int(n or 0):,}"


def _prev(text, n: int = PREVIEW_CHARS) -> str:
    flat = " ".join(str(text or "").split())
    return flat if len(flat) <= n else flat[:n].rstrip() + f" … [+{len(flat) - n:,} chars]"


def _term_width() -> int:
    return max(70, min(shutil.get_terminal_size((110, 24)).columns, 120))


def _auto_color() -> bool:
    return sys.stderr.isatty() and "NO_COLOR" not in os.environ


def chosen_label(labels) -> str:
    """["a", "b", "b"] -> "a, b ×2" (keeps first-seen order)."""
    counts: dict[str, int] = {}
    for label in labels:
        counts[label] = counts.get(label, 0) + 1
    return ", ".join(l if n == 1 else f"{l} ×{n}" for l, n in counts.items())


STORE_FOR_TOOL = {"search_distillations": "distillations.db"}   # everything else reads harvest.db (order 016)

_STYLE = {"DECISION": "33;1", "GUARD": "31;1", "TOKENS": "36", "SAYS": "32", "THINKS": "32",
          "DATA": "2", "FULL": "2", "SERVER": "2"}


class Renderer:
    """Events -> screen lines, for the switches you chose. Keeps small per-turn state
    (running token totals), so feed it events in order. Live output and replay use
    this same class, which is why a replayed run looks like the live one."""

    def __init__(self, switches, color: bool = False, width: int | None = None):
        self.sw = set(switches)
        self.color = color
        self.width = width or _term_width()
        self.run_in = self.run_out = 0

    def on(self, *names) -> bool:
        return bool(self.sw.intersection(names))

    def lines(self, event: dict) -> list[str]:
        fn = getattr(self, "_" + str(event.get("kind")), None)
        return (fn(event) if fn else None) or []

    # -- pieces ---------------------------------------------------------------------

    def _paint(self, label: str, text: str) -> str:
        code = _STYLE.get(label.strip())
        return f"\x1b[{code}m{text}\x1b[0m" if (self.color and code) else text

    def _hop(self, a, b, text, secs=None) -> str:
        line = f"{a:<11} -> {b:<13} {text}"
        return line + (f"  ({_dur(secs)})" if secs is not None else "")

    def _tag(self, label: str, text: str) -> list[str]:
        prefix = f"  {label:<9} "
        pad = " " * len(prefix)
        out = []
        for para in str(text).split("\n") or [""]:
            wrapped = textwrap.wrap(para, width=max(30, self.width - len(prefix))) or [""]
            out.extend(wrapped)
        return [(self._paint(label, prefix) if i == 0 else pad) + line for i, line in enumerate(out)]

    def _block(self, label: str, title: str, text) -> list[str]:
        head = self._tag(label, title)
        body = [f"  |  {line}" for line in str(text if text is not None else "").splitlines()] or ["  |  "]
        return head + body

    # -- one method per event kind --------------------------------------------------

    def _turn_start(self, e):
        self.run_in = self.run_out = 0
        out = []
        if self.on("flow", "decisions", "tokens", "say", "data", "full"):
            out += ["", f"-- turn {e.get('turn', '?')} " + "-" * 44]
        if self.on("flow"):
            out.append(self._hop("you", "harness", "question received"))
        if self.on("decisions"):
            who = "" if e.get("provider") in (None, "anthropic") else f" ({e.get('provider')})"
            note = " (partial detail)" if e.get("partial") else ""
            mode = f" · {e['mode']} mode" if e.get("mode") else ""
            out += self._tag("DECISION", f"setup      {e.get('model')}{who} · {e.get('prompt')} · "
                                         f"{e.get('harness', 'loop')}{mode}{note}")
        if self.on("data"):
            out += self._tag("DATA", f"question   {_prev(e.get('question'))}")
        if self.on("full") and e.get("system"):
            out += self._block("FULL", "system prompt", e["system"])
        return out

    def _mcp_ready(self, e):
        out = []
        if self.on("flow"):
            out.append(self._hop("harness", "MCP server", "already running" if e.get("reused")
                                 else "start and handshake"))
            out.append(self._hop("MCP server", "harness", f"{len(e.get('tools', []))} tools listed", e.get("secs")))
        if self.on("data"):
            out += self._tag("DATA", "tools      " + ", ".join(e.get("tools", [])))
        if self.on("full") and e.get("descriptions"):
            for name, desc in e["descriptions"].items():
                out += self._block("FULL", f"tool description: {name}", desc)
        return out

    def _model_call(self, e):
        out = []
        if self.on("flow"):
            out.append(self._hop("harness", "model", f"call {e.get('n')}"))
        if self.on("data"):
            out += self._tag("DATA", f"sent       {e.get('messages_sent')} messages")
        if self.on("full") and e.get("messages") is not None:
            for i, m in enumerate(e["messages"], 1):
                out += self._block("FULL", f"message {i} ({m.get('role')})", _message_text(m))
        return out

    def _model_response(self, e):
        per_call = e.get("in_tokens") is not None     # the Agent SDK reports totals only
        self.run_in += e.get("in_tokens") or 0
        self.run_out += e.get("out_tokens") or 0
        tools = [t.get("name") for t in e.get("tool_requests") or []]
        stop = e.get("stop")
        if tools and stop == "max_tokens":
            what = "cut off at max_tokens while asking for tools"
        elif tools:
            what = "wants tools: " + ", ".join(tools)
        elif stop == "end_turn":
            what = "final answer"
        elif stop == "max_tokens":
            what = "answer cut off (max_tokens)"
        elif stop == "refusal":
            what = "declined to answer"
        else:
            what = f"stopped: {stop}"
        out = []
        if self.on("flow"):
            out.append(self._hop("model", "harness", what, e.get("secs")))
        if self.on("tokens") and per_call:
            out += self._tag("TOKENS", f"call {e.get('n')}     {_num(e.get('in_tokens'))} in / "
                                       f"{_num(e.get('out_tokens'))} out   running total "
                                       f"{_num(self.run_in)} / {_num(self.run_out)}")
        elif self.on("tokens"):
            out += self._tag("TOKENS", f"call {e.get('n')}     not reported per call (totals come at the end)")
        if self.on("say"):
            if e.get("thinking"):
                out += self._tag("THINKS", _prev(e["thinking"], 1200))
            if e.get("text") and tools:
                out += self._tag("SAYS", _prev(e["text"], 1200))
        if self.on("data") and e.get("tool_requests"):
            for t in e["tool_requests"]:
                out += self._tag("DATA", f"asked      {t.get('name')}({json.dumps(t.get('input'), ensure_ascii=False)})")
        if self.on("full"):
            if e.get("thinking"):
                out += self._block("FULL", "model thinking", e["thinking"])
            if e.get("text"):
                out += self._block("FULL", "model text", e["text"])
        return out

    def _tool_call(self, e):
        name = e.get("name")
        out = []
        if self.on("flow"):
            out.append(self._hop("harness", "MCP server", f"run {name}"))
            out.append(self._hop("MCP server", "tool", name))
            out.append(self._hop("tool", STORE_FOR_TOOL.get(name, "harvest.db"), "read"))
        if self.on("data"):
            out += self._tag("DATA", f"args       {json.dumps(e.get('input'), ensure_ascii=False)}")
        return out

    def _tool_result(self, e):
        out = []
        if self.on("flow"):
            if e.get("is_error"):
                summary = "error"
            else:
                summary = f"{_num(e.get('chars'))} chars"
                if e.get("results") is not None:
                    summary = f"{e['results']} results, " + summary
            out.append(self._hop("MCP server", "harness", f"{e.get('name')}: {summary}", e.get("secs")))
        if self.on("data") and e.get("text") is not None:
            out += self._tag("DATA", f"result     {_prev(e.get('text'))}")
        if self.on("full") and e.get("text") is not None:
            out += self._block("FULL", f"tool result: {e.get('name')}", e["text"])
        return out

    def _subcall(self, e):
        out = []
        if self.on("flow"):
            out.append(self._hop("tool", "sub-model", f"distill call ({e.get('model')})"))
            out.append(self._hop("sub-model", "tool", "done", e.get("secs")))
        if self.on("tokens"):
            out += self._tag("TOKENS", f"distill    {_num(e.get('in_tokens'))} in / "
                                       f"{_num(e.get('out_tokens'))} out   ({e.get('model')})")
        if self.on("decisions"):
            total = e.get("transcript_chars") or 0
            read = e.get("chars_read", total) or 0
            pct = f"{read / total:.0%}" if total else "n/a"
            line = (f"distill    '{e.get('title')}' · focus: {_prev(e.get('focus'), 90) or 'none given'} · "
                    f"read {_num(read)} of {_num(total)} chars ({pct})")
            if e.get("middle_omitted"):
                line += " · the middle was left out"
            out += self._tag("DECISION", line)
            if e.get("stop_reason") == "max_tokens":
                out += self._tag("GUARD", "distillation cut off at its max_tokens limit")
        if self.on("data"):
            out += self._tag("DATA", f"focus      {_prev(e.get('focus'))}")
            out += self._tag("DATA", f"distilled  {_prev(e.get('output'))}")
        if self.on("full"):
            out += self._block("FULL", "distill instructions", e.get("system"))
            out += self._block("FULL", "distill input", e.get("user"))
            out += self._block("FULL", "distill output", e.get("output"))
        return out

    def _embedder_load(self, e):
        if self.on("flow"):
            name = str(e.get("model", "")).split("/")[-1]
            detail = ""
            if e.get("import_secs") is not None and e.get("secs") is not None:
                detail = f": libraries {_dur(e['import_secs'])} + model {_dur(e['secs'] - e['import_secs'])}"
            return [self._hop("tool", "search model", f"loaded for first use ({name}){detail}", e.get("secs"))]

    def _cap(self, e):
        if self.on("decisions"):
            return self._tag("GUARD", f"result cut by the {e.get('where')}: "
                                      f"{_num(e.get('before'))} -> {_num(e.get('after'))} chars ({e.get('name')})")

    def _decision(self, e):
        if self.on("decisions"):
            return self._tag("DECISION", f"{str(e.get('topic')):<10} {e.get('text')}")

    def _route(self, e):
        out = []
        if self.on("decisions"):
            out += self._tag("DECISION", f"route      {e.get('route')} by {e.get('rule')}: {e.get('reason')}")
        if self.on("tokens") and (e.get("in_tokens") or e.get("out_tokens")):
            cost = e.get("cost")
            c = f" · est. ${cost:.4f}" if cost is not None else " · cost unknown"
            out += self._tag("TOKENS", f"router     classifier {_num(e.get('in_tokens'))} in / "
                                       f"{_num(e.get('out_tokens'))} out{c}")
        return out

    def _guard(self, e):
        if self.on("decisions"):
            return self._tag("GUARD", e.get("text", ""))

    def _server_log(self, e):
        text = (e.get("text") or "").strip()
        if not text:
            return None
        out = []
        if self.on("decisions") and any(w in text for w in ("Traceback", "Error", "error:")):
            out += self._tag("GUARD", "server printed an error (see full for the text)")
        if self.on("full"):
            out += self._block("SERVER", "server messages", text)
        return out

    def _turn_end(self, e):
        out = []
        if self.on("flow"):
            out.append(self._hop("harness", "you", "answer and sources", e.get("secs")))
        if self.on("tokens"):
            d = ""
            if e.get("distill_in") or e.get("distill_out"):
                d = f" · distill {_num(e.get('distill_in'))} / {_num(e.get('distill_out'))}"
            cost = e.get("cost")
            c = f" · est. ${cost:.4f}" if cost is not None else " · cost unknown (no price for this model)"
            out += self._tag("TOKENS", f"total      {e.get('calls')} calls · {_num(e.get('in_tokens'))} in / "
                                       f"{_num(e.get('out_tokens'))} out{d}{c}")
        if self.on("data"):
            out += self._tag("DATA", f"answer     {_prev(e.get('answer'))}")
        if self.on("full"):
            out += self._block("FULL", "answer", e.get("answer"))
        return out


def _message_text(m: dict) -> str:
    content = m.get("content")
    if isinstance(content, str):
        return content
    parts = []
    for b in content or []:
        kind = b.get("type")
        if kind == "text":
            parts.append(b.get("text", ""))
        elif kind == "tool_use":
            parts.append(f"[tool_use {b.get('name')} {json.dumps(b.get('input'), ensure_ascii=False)}]")
        elif kind == "tool_result":
            parts.append(f"[tool_result] {b.get('content')}")
        elif kind == "thinking":
            parts.append(f"[thinking] {b.get('thinking')}")
        else:
            parts.append(f"[{kind}]")
    return "\n".join(parts)


def render_events(events, switches, color: bool = False, width: int | None = None) -> list[str]:
    """Replay saved events with any switches. Used by scripts/show_trace.py and the tests."""
    r = Renderer(parse_switches(switches), color=color, width=width)
    out = []
    for e in events:
        out.extend(r.lines(e))
    return out


# --- the tracer: where events go ---------------------------------------------------------

class Tracer:
    """Collects events. Shows them for the chosen switches and, if save_dir is set,
    writes every one to save_dir/trace.jsonl (all detail) and trace.txt (readable)."""

    def __init__(self, switches=(), out=None, save_dir=None, color=None, width=None, save_if_on=None):
        """save_dir: always save. save_if_on: save only while some switch is on (used by chat,
        where /trace can turn tracing on and off)."""
        self.out = out or (lambda line: print(line, file=sys.stderr, flush=True))
        self.color = _auto_color() if color is None else color
        self.width = width
        self._fixed_dir = Path(save_dir) if save_dir else None
        self._if_on_dir = Path(save_if_on) if save_if_on else None
        self.switches = ()
        self._renderer = Renderer((), self.color, width)
        self._text = Renderer(TEXT_LOG_SWITCHES, False, width or 110)
        self.seq = 0
        self.turn = 0
        self._offsets: dict[str, int] = {}
        self.set_switches(switches)

    @property
    def save_dir(self) -> Path | None:
        return self._fixed_dir or (self._if_on_dir if self.switches else None)

    @property
    def active(self) -> bool:
        return bool(self.switches) or self._fixed_dir is not None

    @property
    def heavy(self) -> bool:
        """True when bulky detail (prompts, whole messages, full results) is worth building."""
        return self.save_dir is not None or "full" in self.switches

    def set_switches(self, spec) -> tuple:
        was_active = self.active
        self.switches = parse_switches(spec)
        self._renderer = Renderer(self.switches, self.color, self.width)
        if self.active and not was_active:
            self._skip_existing()
        self._sync_flag()
        return self.switches

    def _sync_flag(self) -> None:
        if self.active:
            session_dir()
        if _session_dir is not None:
            try:
                (_session_dir / "on").write_text("1" if self.active else "0")
            except OSError:
                pass

    def _skip_existing(self) -> None:
        """Start from now: don't replay server messages written before tracing began."""
        if _session_dir is None:
            return
        for name in ("server_events.jsonl", "server.log"):
            p = _session_dir / name
            self._offsets[name] = p.stat().st_size if p.exists() else 0

    def emit(self, kind: str, **fields):
        if not self.active:
            return None
        self.seq += 1
        if kind == "turn_start":
            self.turn += 1
        event = {"v": VERSION, "seq": self.seq, "turn": self.turn,
                 "t": fields.pop("t", None) or time.time(), "kind": kind,
                 **{k: tracelog.clip(v) for k, v in fields.items()}}
        self._save(event)
        for line in self._renderer.lines(event):
            self.out(line)
        return event

    def _save(self, event: dict) -> None:
        if self.save_dir is None:
            return
        try:
            self.save_dir.mkdir(parents=True, exist_ok=True)
            with open(self.save_dir / "trace.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps(event, ensure_ascii=False, default=str) + "\n")
            lines = self._text.lines(event)
            if lines:
                with open(self.save_dir / "trace.txt", "a", encoding="utf-8") as f:
                    f.write("\n".join(lines) + "\n")
        except OSError:
            pass

    def absorb_server(self) -> None:
        """Pull in what the MCP server wrote since the last call (its events and messages)."""
        if not self.active or _session_dir is None:
            return
        events, log = self._new_bytes("server_events.jsonl"), self._new_bytes("server.log")
        for raw in events.splitlines():
            try:
                ev = json.loads(raw)
            except ValueError:
                continue
            kind = ev.pop("kind", None)
            if kind:
                self.emit(kind, **ev)
        if log.strip():
            self.emit("server_log", src="server", text=log)

    def _new_bytes(self, name: str) -> str:
        p = _session_dir / name
        if not p.exists():
            return ""
        off = self._offsets.get(name, 0)
        with open(p, "rb") as f:
            f.seek(off)
            data = f.read()
        self._offsets[name] = off + len(data)
        return data.decode("utf-8", errors="replace")


_tracer = Tracer()   # inactive until a front end or the test runner configures one


def get() -> Tracer:
    return _tracer


def emit_route(route, tracer=None):
    """Record the router's decision (help | search | refuse) and the classifier's tokens, if it ran.
    It happens before any turn starts, so it is its own event; the turn totals don't include it."""
    import config
    t = tracer or get()
    tin, tout = (list(route.classifier_tokens) + [0, 0])[:2]
    cost = config.cost_usd(config.ROUTER_MODEL, tin, tout) if (tin or tout) else None
    return t.emit("route", route=route.kind, rule=route.rule, reason=route.reason, section=route.section,
                  in_tokens=tin, out_tokens=tout, cost=cost,
                  **({"skill": route.skill} if getattr(route, "skill", None) else {}))   # order 036


def configure(switches=(), out=None, save_dir=None, color=None, width=None, save_if_on=None) -> Tracer:
    global _tracer
    _tracer = Tracer(switches, out=out, save_dir=save_dir, color=color, width=width, save_if_on=save_if_on)
    return _tracer


@contextmanager
def recording(save_dir, switches=(), out=None):
    """Save a trace of everything inside the block, then put the old tracer back."""
    global _tracer
    previous = _tracer
    _tracer = Tracer(switches or previous.switches, out=out or previous.out,
                     save_dir=save_dir, color=previous.color, width=previous.width)
    try:
        yield _tracer
    finally:
        _tracer = previous


# --- a made-up run, for trying the layouts without calling anything ----------------------

def demo_events() -> list[dict]:
    """One invented question with a search, an open and a distill. No model, no archive."""
    seq = [0]
    t0 = 1_700_000_000.0

    def ev(kind, dt, **f):
        seq[0] += 1
        return {"v": VERSION, "seq": seq[0], "turn": 1, "t": t0 + dt, "kind": kind, **f}

    q = "Has Todd ever discussed a bus idea for colleges?"
    results = ('{"query": "bus idea for colleges", "mode": "semantic", "results": [{"thread_id": "t1", '
               '"title": "Campus shuttle network for colleges", "date": "2025-03-14"}, '
               '{"thread_id": "t2", "title": "Field trip logistics", "date": "2025-05-02"}, '
               '{"thread_id": "t3", "title": "Charter bus pricing", "date": "2025-06-30"}]}')
    return [
        ev("turn_start", 0.0, question=q, model="claude-haiku-5-5", provider="anthropic",
           prompt="system_v2", harness="loop", system="You answer questions from Todd's own archive..."),
        ev("mcp_ready", 0.1, tools=["search_semantic", "search_keyword", "get_thread",
                                    "distill_thread", "search_distillations"], secs=2.1,
           descriptions={"search_semantic": "Find past conversations about an idea..."}),
        ev("model_call", 2.3, n=1, messages_sent=1, model="claude-haiku-5-5",
           messages=[{"role": "user", "content": q}]),
        ev("model_response", 3.4, n=1, stop="tool_use", in_tokens=2156, out_tokens=177, secs=1.1,
           text="I'll search by meaning first.",
           tool_requests=[{"name": "search_semantic", "input": {"query": "bus idea for colleges", "limit": 5}}]),
        ev("decision", 3.4, topic="tools", text="offered 5, chose search_semantic"),
        ev("tool_call", 3.5, name="search_semantic", input={"query": "bus idea for colleges", "limit": 5}),
        ev("embedder_load", 3.6, src="server", model="sentence-transformers/all-MiniLM-L6-v2", secs=1.8,
           import_secs=1.3),
        ev("tool_result", 5.4, name="search_semantic", secs=1.9, chars=len(results), results=3,
           is_error=False, text=results),
        ev("model_call", 5.5, n=2, messages_sent=3, model="claude-haiku-5-5", messages=[]),
        ev("model_response", 6.2, n=2, stop="tool_use", in_tokens=3011, out_tokens=95, secs=0.7, text="",
           tool_requests=[{"name": "distill_thread", "input": {"thread_id": "t1", "focus": "the bus idea"}}]),
        ev("decision", 6.2, topic="tools",
           text="offered 5, chose distill_thread('Campus shuttle network for colleges')"),
        ev("decision", 6.2, topic="threads", text="3 found, opening 'Campus shuttle network for colleges' "
                                                   "(not opened: 'Field trip logistics', 'Charter bus pricing')"),
        ev("tool_call", 6.3, name="distill_thread", input={"thread_id": "t1", "focus": "the bus idea"}),
        ev("subcall", 8.9, src="server", model="claude-haiku-5-5", prompt="distill_v1",
           focus="the bus idea", title="Campus shuttle network for colleges", transcript_chars=184_000,
           chars_read=120_000, middle_omitted=True, system="You read one conversation and...", user="<thread>...</thread>",
           output="The core idea: a shuttle network linking two campuses...", stop_reason="end_turn",
           in_tokens=23_100, out_tokens=700, secs=2.6),
        ev("tool_result", 9.0, name="distill_thread", secs=2.7, chars=1450, results=None, is_error=False,
           text='{"title": "Campus shuttle network for colleges", "distillation": "The core idea..."}'),
        ev("model_call", 9.1, n=3, messages_sent=5, model="claude-haiku-5-5", messages=[]),
        ev("model_response", 10.2, n=3, stop="end_turn", in_tokens=4100, out_tokens=420, secs=1.1,
           text="Yes. In 'Campus shuttle network for colleges' (2025-03-14) you described..."),
        ev("decision", 10.2, topic="stop", text="the model finished (end_turn)"),
        ev("decision", 10.2, topic="sources", text="the answer named 1 thread title; listed 1"),
        ev("turn_end", 10.3, answer="Yes. In 'Campus shuttle network for colleges' (2025-03-14) you described...",
           stop="end_turn", calls=3, in_tokens=9267, out_tokens=692, distill_in=23_100, distill_out=700,
           cost=0.0017, sources=["Campus shuttle network for colleges"], secs=10.3),
    ]
