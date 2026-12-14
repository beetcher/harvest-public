"""Terminal chat with Harvest. Just a window: no model or tool logic in here.

    python frontend/chat.py
    python frontend/chat.py --verbose --model sonnet --prompt system_v1
    python frontend/chat.py --model gpt-mini        # OpenAI (stretch 12B)
    python frontend/chat.py --harness sdk           # Claude Agent SDK (stretch 12C)
    python frontend/chat.py --trace flow,decisions  # development mode (step 13)

Commands while chatting:
    /model    pick a model from config.MODELS
    /prompt   pick a system prompt version from prompts/system_v*.md
    /trace    show or change the trace switches, e.g. /trace flow,decisions or /trace off
    /find     /find <what you remember>: list candidate sessions for that one question, then stop
    /new      start a fresh conversation
    /help     show the help; typing a help question (how do I turn on the trace?) works too
    /search   /search <text>: search your chats even if it looks like a help question
    quit      leave

Trace output goes to stderr and the answer to stdout, so `2> trace.txt` keeps them apart.
"""

import argparse
import datetime as dt
import inspect
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import config
from common.errors import HarvestError
from harness import trace

TRACE_HELP = """Trace switches (combine with commas, e.g. /trace flow,decisions):
  flow       each hop: you, harness, MCP server, tool, library (harvest.db), model
  decisions  offered vs chosen, found vs opened, why it stopped, cut-off results
  tokens     tokens per call, running totals, estimated cost
  say        text the model writes while working
  data       short previews of what was sent and returned
  full       exact text at every step
Presets: judge (decisions + say + tokens), all, off."""


def short_model(model_id: str) -> str:
    for name, mid in config.MODELS.items():
        if mid == model_id:
            return name
    return model_id


def pick(title: str, options: list[str], current: str, ask=input, out=print) -> str:
    out(title)
    for i, opt in enumerate(options, 1):
        out(f"  {i}. {opt}{'  (current)' if opt == current else ''}")
    choice = ask("number> ").strip()
    if choice.isdigit() and 1 <= int(choice) <= len(options):
        return options[int(choice) - 1]
    out("No change.")
    return current


def format_sources(sources: list) -> str:
    if not sources:
        return ""
    return "\nSources:\n" + "\n".join(f"  - {s['title']} ({s.get('date') or 'no date'})" for s in sources)


def accepts_mode(run_turn) -> bool:
    """Does this run_turn take a `mode` argument? (The Agent SDK version doesn't.)"""
    params = inspect.signature(run_turn).parameters
    return "mode" in params or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())


def trace_status(tracer) -> str:
    if tracer is None or not tracer.switches:
        return "trace is off"
    where = f", saving to {tracer.save_dir}" if tracer.save_dir else ""
    return f"trace is on: {','.join(tracer.switches)}{where}"


def make_router():
    """The terminal's router: `route_fn(line, history_len) -> Route`. Rules always; the free local
    match with the real embedder; the Haiku classifier (a small paid call) for unclear messages."""
    from harness import router
    index = None
    if config.EMBEDDER != "fake":
        import threading

        from common.embedder import embed
        index = router.HelpIndex(embed, surface="terminal")

        def warm():
            try:
                index.warm()
            except Exception:
                pass            # carry on without the local match
        threading.Thread(target=warm, daemon=True).start()
    from harness.classifier import make_classifier
    classify = make_classifier(None)
    return lambda line, history_len: router.route(
        line, history_len=history_len, help_index=index, classifier=classify)


def help_text(section: str | None = None) -> str:
    """The terminal help as plain text: one section, or all of it."""
    from harness import helptext
    sections = helptext.load_help("terminal")
    one = helptext.find_section(sections, section) if section else None
    return helptext.render_plain([one] if one else sections)


def chat(run_turn, model: str, prompt: str, verbose: bool, ask=input, out=print, tracer=None,
         router=None) -> None:
    """`router`: optional `route_fn(line, history_len) -> Route`. Without one, every line is a question."""
    history: list = []
    out("Harvest: ask about your chat history. /find, /search, /help, /model, /prompt, /trace, /new, quit.")
    while True:
        try:
            tag = f" · trace {','.join(tracer.switches)}" if tracer is not None and tracer.switches else ""
            line = ask(f"[{short_model(model)} · {prompt}{tag}] you> ").strip()
        except (EOFError, KeyboardInterrupt):
            out("")
            return
        if not line:
            continue
        if line.lower() in ("quit", "exit", "/quit"):
            return
        if line == "/model":
            names = list(config.MODELS)
            model = config.MODELS[pick("Models:", names, short_model(model), ask, out)]
            continue
        if line == "/prompt":
            prompt = pick("System prompts:", config.list_system_prompts(), prompt, ask, out)
            continue
        if line == "/trace" or line.startswith("/trace "):
            spec = line[len("/trace"):].strip()
            if tracer is None:
                out("Tracing isn't available in this window.")
            elif not spec:
                out(trace_status(tracer))
                out(TRACE_HELP)
            else:
                try:
                    tracer.set_switches(spec)
                except HarvestError as e:
                    out(f"[harvest] {e}")
                else:
                    out(trace_status(tracer))
            continue
        if line == "/help":
            out(help_text())
            continue
        if line == "/search" or line.startswith("/search "):
            line = line[len("/search"):].strip()
            if not line:
                out("Usage: /search <text>. It searches your chats without checking if it is a help question.")
                continue
            pass            # forced search: skip the router
        elif router is not None and not line.startswith("/"):
            try:
                r = router(line, sum(1 for m in history if m["role"] == "user" and isinstance(m["content"], str)))
            except Exception:
                r = None            # a broken router means a normal question
            if r is not None:
                trace.emit_route(r)
            if r is not None and r.kind == "help":
                out("\n" + help_text(r.section).rstrip() + "\n")
                continue
            if r is not None and r.kind == "refuse":
                out("That doesn't look like a question about your chats. "
                    "To search anyway, type /search followed by your question.")
                continue
        mode = None
        if line == "/find" or line.startswith("/find "):
            question = line[len("/find"):].strip()
            if not question:
                out("Usage: /find <what you remember>. It lists candidate sessions for that one "
                    "question and stops.")
                continue
            if not accepts_mode(run_turn):
                out("Find mode needs the hand-written harness (not --harness sdk).")
                continue
            mode, line = "find", question
        if line == "/new":
            history = []
            out("Started a new conversation.")
            continue
        start = len(history)
        history.append({"role": "user", "content": line})
        try:
            # With a tracer, /trace owns the output; the old flag would switch it back on.
            result = run_turn(history, model=model, prompt=prompt,
                              verbose=verbose if tracer is None else False,
                              **({"mode": mode} if mode else {}))
        except HarvestError as e:   # something to fix: a missing key, the archive's path
            del history[start:]
            out(f"[harvest] {e}")
            continue
        except Exception as e:
            del history[start:]  # drop the half-finished turn so the next question works
            out(f"[error] {type(e).__name__}: {e}")
            continue
        if mode == "find":          # the list is the answer; a Sources block would only repeat it
            out(f"\nharvest (find)>\n{result.answer}\n")
        else:
            out(f"\nharvest> {result.answer}{format_sources(result.sources)}\n")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Chat with Harvest in the terminal.")
    ap.add_argument("--verbose", action="store_true",
                    help="same as --trace flow,tokens (older flag)")
    ap.add_argument("--trace", nargs="?", const="flow", default=None, metavar="SWITCHES",
                    help="development mode: flow, decisions, tokens, say, data, full, or a preset "
                         "(judge, all, off), comma separated. Also set by HARVEST_TRACE.")
    ap.add_argument("--no-color", action="store_true", help="no colors in trace output")
    ap.add_argument("--model", default=None, help=f"one of {list(config.MODELS)} or a model ID")
    ap.add_argument("--prompt", default=config.ACTIVE_PROMPT, choices=config.list_system_prompts())
    ap.add_argument("--harness", default="loop", choices=["loop", "sdk"],
                    help="loop: the hand-written loop (default); sdk: the Claude Agent SDK version")
    a = ap.parse_args(argv)
    import os

    from harness.agent import run_turn_for

    spec = a.trace if a.trace is not None else os.environ.get("HARVEST_TRACE") or ("verbose" if a.verbose else "")
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    trace.session_dir()        # before the server starts, so /trace works from the first question
    tracer = trace.configure(
        "", save_if_on=config.ROOT / "runs" / f"chat-{stamp}", color=False if a.no_color else None)
    tracer.set_switches(spec)  # a bad switch name is a plain error (exit 2), before anything starts
    if tracer.switches:
        print(f"[harvest] {trace_status(tracer)}", file=sys.stderr)
    chat(run_turn_for(a.harness), config.resolve_model(a.model), a.prompt, a.verbose, tracer=tracer,
         router=make_router())
    return 0


if __name__ == "__main__":
    from scripts._cli import run_main
    run_main(main)
