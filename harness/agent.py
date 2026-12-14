"""Harvest's own harness: the loop that calls the model, runs tools, and guards.

The model decides; the harness only executes and guards. One turn goes:

  1. Send the whole conversation, the system prompt and the tool list to the model.
  2. If the model asks for tools (stop_reason "tool_use"), run every requested
     call through the MCP server, send all the results back in ONE user message,
     and go to 1.
  3. When the model stops asking (stop_reason "end_turn"), that text is the answer.

The model is stateless: the full history is resent on every call, which is why
--verbose shows the message count growing. Each turn appends the model's whole
response content (text, tool calls, thinking), not just its text, so the next
call sees exactly what happened.

Guardrails live here, not in the prompt: at most MAX_MODEL_CALLS model calls per
question, a max_tokens cap per call, a size cap on every tool result, and
handling for a response cut off at max_tokens.

This uses the plain anthropic SDK and a hand-written loop on purpose (plan
decision), so every part of the harness is visible. The front ends only call
run_turn(); nothing in here knows about terminals or web pages.
"""

import asyncio
import atexit
import json
import os
import re
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import config
from common import tracelog
from harness import providers, skills, trace
from harness.providers import (
    field as bf,
)

SERVER = ROOT / "mcp_server" / "server.py"


@dataclass
class TurnResult:
    answer: str
    sources: list = field(default_factory=list)   # [{title, date, thread_id}]
    found: list = field(default_factory=list)     # every thread any tool surfaced
    model: str = ""
    prompt: str = ""
    stop: str = ""                    # end_turn | call_limit | max_tokens | refusal
    model_calls: int = 0
    messages_sent: list = field(default_factory=list)  # history length sent on each call
    tool_calls: list = field(default_factory=list)     # [{name, input, is_error, chars}]
    input_tokens: int = 0
    output_tokens: int = 0
    distill_input_tokens: int = 0
    distill_output_tokens: int = 0


def load_prompt(name: str | None = None) -> str:
    name = name or config.ACTIVE_PROMPT
    text = config.prompt_path(name).read_text()
    return text.replace("{{ARCHIVE_DATE_RANGE}}", config.ARCHIVE_DATE_RANGE)


def default_client():
    return providers.anthropic_client()


class Harness:
    """Owns one MCP connection and one model client for a whole session."""

    def __init__(self, client=None, env: dict | None = None, log=None, openai_client=None):
        self.client = client                # Anthropic (or a test fake)
        self.openai_client = openai_client  # OpenAI, made on first use (stretch 12B)
        self.env = env
        self.log = log or (lambda msg: print(msg, file=sys.stderr))
        self.tools: list[dict] = []
        self._loop = None
        self._session = None
        self._ready = threading.Event()
        self._error = None
        self._stop = None
        self._reported_to = None   # the tracer that has been told what the server offers
        # Order 020: when set, usage_sink(model, usage) is called once after every model call, with the API's own
        # usage, so a front end can write each call to the spend store. A failing sink never loses the turn.
        self.usage_sink = None

    # --- MCP connection (runs on a background event loop) ----------------------

    def start(self) -> "Harness":
        if self._loop:
            return self
        self._loop = asyncio.new_event_loop()
        threading.Thread(target=self._loop.run_forever, daemon=True).start()
        asyncio.run_coroutine_threadsafe(self._own_session(), self._loop)
        if not self._ready.wait(timeout=120):
            raise RuntimeError("MCP server didn't start within 120 s")
        if self._error:
            tail = trace.tail_server_log()
            raise RuntimeError(f"MCP server failed to start: {self._error}"
                               + (f"\nThe server said:\n{tail}" if tail else ""))
        return self

    async def _own_session(self):
        # The MCP client's context managers must open and close in the same task,
        # so one long-lived task owns the session and waits here until close().
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        self._stop = asyncio.Event()
        folder = trace.session_dir()
        env = dict(os.environ)
        env.update(self.env or {})
        env[tracelog.ENV] = str(folder)   # lets the server write trace events when tracing is on
        params = StdioServerParameters(command=sys.executable, args=[str(SERVER)], env=env)
        # The server's own messages (model-loading chatter, warnings) go to a file, not the
        # screen. `--trace full` shows them, and a failed start quotes the end of the file.
        errlog = open(trace.server_log_path(), "a", encoding="utf-8")
        try:
            async with stdio_client(params, errlog=errlog) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()                 # the handshake
                    listed = await session.list_tools()        # what can I call?
                    self.tools = [
                        {"name": t.name, "description": t.description or "",
                         "input_schema": t.inputSchema}
                        for t in listed.tools
                    ]
                    self._session = session
                    self._ready.set()
                    await self._stop.wait()
        except Exception as e:
            self._error = e
            self._ready.set()
        finally:
            errlog.close()

    def call_tool(self, name: str, args: dict) -> tuple[str, bool]:
        async def _call():
            return await self._session.call_tool(name, args)

        try:
            result = asyncio.run_coroutine_threadsafe(_call(), self._loop).result(timeout=300)
        except Exception as e:
            return json.dumps({"error": f"{type(e).__name__}: {e}"}), True
        text = "\n".join(getattr(c, "text", "") for c in result.content)
        is_error = bool(result.isError)
        try:
            is_error = is_error or "error" in json.loads(text)
        except (ValueError, TypeError):
            pass
        return text, is_error

    def close(self):
        if self._loop and self._stop:
            self._loop.call_soon_threadsafe(self._stop.set)
        self._loop = None

    # --- the loop ---------------------------------------------------------------

    def run_turn(self, history: list, model: str | None = None, prompt: str | None = None,
                 verbose: bool = False, mode: str | None = None, skill: str | None = None) -> TurnResult:
        """Answer the newest user message in `history`. Appends to `history` in place.

        What happens is recorded as trace events (harness/trace.py), shown for the
        switches you chose. `verbose=True` is the old flag: it means flow + tokens.

        `mode` (config.MODES, e.g. "find") picks the system prompt and limits the tools
        the model is offered. Without a mode nothing changes from normal chat.

        `skill` (order 036): the name of a skill in skills/ that the question matched; its Search text is added to the
        system prompt. An unknown name adds nothing.
        """
        model = config.resolve_model(model)
        provider = config.provider_for(model)
        mode_cfg = None
        if mode:
            if mode not in config.MODES:
                from common.errors import ConfigError
                raise ConfigError(f"Unknown mode {mode!r}. Modes: {', '.join(config.MODES)}.")
            mode_cfg = config.MODES[mode]
        prompt = mode_cfg["prompt"] if mode_cfg else (prompt or config.ACTIVE_PROMPT)
        extra = skills.addition(skills.get(skill), "search")
        system = load_prompt(prompt) + extra
        tracer, temp = self._tracer_for(verbose)
        t_turn = time.monotonic()
        tracer.emit("turn_start", question=_last_user_text(history), model=model, provider=provider,
                    prompt=prompt, harness="loop", mode=mode, system=system if tracer.heavy else None,
                    **({"skill": skill} if extra else {}))
        try:
            return self._run_turn(history, model, provider, prompt, tracer, t_turn, mode_cfg, extra)
        except Exception as e:
            tracer.emit("guard", text=f"turn failed: {type(e).__name__}: {e}")
            raise
        finally:
            if temp is not None:
                temp.set_switches(())      # switch the server's recording back off

    def _tracer_for(self, verbose: bool):
        tracer = trace.get()
        if tracer.active or not verbose:
            return tracer, None
        temp = trace.Tracer("verbose", out=self.log, color=False)
        return temp, temp

    def _run_turn(self, history, model, provider, prompt, tracer, t_turn, mode_cfg=None, extra="") -> TurnResult:
        was_running = self._loop is not None
        t_start = time.monotonic()
        self.start()
        self._report_mcp(tracer, time.monotonic() - t_start, was_running)
        # The server lists every tool it has. In a mode, the harness offers the model only the
        # allowed ones (deny by default: a tool added to the server later stays hidden), and
        # refuses a call to anything else.
        allowed = None
        offered = self.tools
        if mode_cfg:
            allowed = set(mode_cfg["tools"])
            offered = [t for t in self.tools if t["name"] in allowed]
            on_server = {t["name"] for t in self.tools}
            for name in mode_cfg["tools"]:
                if name not in on_server:
                    tracer.emit("guard", text=f"allowed tool {name} is not offered by the server; skipped")
        client = self._client_for(provider)
        system = load_prompt(prompt) + (extra or "")
        r = TurnResult(answer="", model=model, prompt=prompt)
        seen: dict[str, dict] = {}     # thread_id -> {title, date}
        opened: list[str] = []         # threads the model actually read

        response = None
        for _ in range(config.MAX_MODEL_CALLS):
            r.model_calls += 1
            r.messages_sent.append(len(history))
            tracer.emit("model_call", n=r.model_calls, messages_sent=len(history), model=model,
                        messages=history_to_json(history) if tracer.heavy else None)
            t_call = time.monotonic()
            response = providers.call(provider, client, model=model, system=system,
                                      tools=offered, history=history,
                                      max_tokens=config.MAX_TOKENS)
            r.input_tokens += response.usage.input_tokens
            r.output_tokens += response.usage.output_tokens
            if self.usage_sink is not None:
                try:
                    self.usage_sink(model, response.usage)
                except Exception as e:      # the call is already paid for; say so rather than drop the answer
                    tracer.emit("guard", text=f"could not write this model call to the spend store: "
                                              f"{type(e).__name__}: {e}")

            # Keep everything the model produced, not just its text.
            history.append({"role": "assistant", "content": response.content})
            tool_uses = [b for b in response.content if bf(b, "type") == "tool_use"]
            self._trace_response(tracer, r, response, tool_uses, time.monotonic() - t_call, seen,
                                 len(offered))

            if tool_uses and response.stop_reason in ("tool_use", "max_tokens"):
                results = []
                for tu in tool_uses:
                    name, args, tu_id = bf(tu, "name"), bf(tu, "input") or {}, bf(tu, "id")
                    skipped = response.stop_reason == "max_tokens"
                    refused = not skipped and allowed is not None and name not in allowed
                    secs = None
                    if refused:
                        # Guardrail: the model asked for a tool it wasn't offered. Never call the server.
                        text, is_err = (f"{name} isn't available in this mode. Use only: "
                                        f"{', '.join(mode_cfg['tools'])}."), True
                        tracer.emit("guard", text=f"the model asked for {name}, which wasn't offered; refused")
                    elif skipped:
                        # The call itself may be cut off mid-arguments; don't run it.
                        text, is_err = ("Your response hit max_tokens before this call was "
                                        "complete. Try again with a shorter request."), True
                        tracer.emit("guard", text=f"{name} was not run: the response hit max_tokens "
                                                  "before the call was complete")
                    else:
                        if name in ("get_thread", "distill_thread"):
                            self._trace_opening(tracer, args, seen, opened)
                        tracer.emit("tool_call", name=name, input=args)
                        t_tool = time.monotonic()
                        text, is_err = self.call_tool(name, args)
                        secs = time.monotonic() - t_tool
                        tracer.absorb_server()     # what the server did inside that call
                    raw_len = len(text)
                    text = _cap(text)
                    if raw_len > config.TOOL_RESULT_MAX_CHARS:
                        tracer.emit("cap", where="harness", name=name, before=raw_len,
                                    after=config.TOOL_RESULT_MAX_CHARS)
                    self._note_threads(text, name, seen, opened, r)
                    if not (skipped or refused):
                        tracer.emit("tool_result", name=name, secs=secs, chars=len(text),
                                    results=_result_count(text), is_error=is_err, text=text)
                    r.tool_calls.append({"name": name, "input": args,
                                         "is_error": is_err, "chars": len(text),
                                         **({"refused": True} if refused else {})})
                    results.append({"type": "tool_result", "tool_use_id": tu_id,
                                    "content": text, "is_error": is_err})
                history.append({"role": "user", "content": results})  # all results, one message
                continue

            text = "".join(bf(b, "text", "") or "" for b in response.content
                           if bf(b, "type") == "text").strip()
            if response.stop_reason == "refusal":
                r.stop = "refusal"
                r.answer = text or "The model declined to answer this one."
                tracer.emit("guard", text="the model declined to answer (refusal)")
            elif response.stop_reason == "max_tokens":
                r.stop = "max_tokens"
                r.answer = (text + "\n\n[Answer cut off at the max_tokens limit.]").strip()
                tracer.emit("guard", text="the answer was cut off at the max_tokens limit")
            else:
                r.stop = "end_turn"
                r.answer = text
                tracer.emit("decision", topic="stop", text="the model finished (end_turn)")
            break
        else:
            # Out of calls while the model still wanted tools. The history ends with
            # tool results, so close it with a short assistant note to keep it valid
            # for the next question.
            r.stop = "call_limit"
            r.answer = (f"I stopped after {config.MAX_MODEL_CALLS} model calls without a final "
                        f"answer. Try a narrower question.")
            history.append({"role": "assistant", "content": [{"type": "text", "text": r.answer}]})
            tracer.emit("guard", text=f"stopped after {config.MAX_MODEL_CALLS} model calls; "
                                      "the model was still asking for tools")

        r.sources = _sources(r.answer, seen, opened)
        r.found = [{"thread_id": t, **v} for t, v in seen.items()]
        self._trace_end(tracer, r, seen, opened, t_turn)
        return r

    # --- trace helpers (do nothing unless tracing is on) ------------------------------

    def _report_mcp(self, tracer, secs, was_running):
        if not tracer.active or self._reported_to is tracer:
            return
        self._reported_to = tracer
        tracer.emit("mcp_ready", tools=[t["name"] for t in self.tools],
                    secs=None if was_running else secs, reused=was_running,
                    descriptions={t["name"]: t["description"] for t in self.tools}
                    if tracer.heavy else None)

    def _trace_response(self, tracer, r, response, tool_uses, secs, seen, n_offered=None):
        if not tracer.active:
            return
        text = "".join(bf(b, "text", "") or "" for b in response.content if bf(b, "type") == "text")
        thinking = "\n".join(bf(b, "thinking", "") or "" for b in response.content
                             if bf(b, "type") == "thinking")
        requests = [{"name": bf(b, "name"), "input": bf(b, "input") or {}} for b in tool_uses]
        tracer.emit("model_response", n=r.model_calls, stop=response.stop_reason,
                    in_tokens=response.usage.input_tokens, out_tokens=response.usage.output_tokens,
                    secs=secs, text=text, thinking=thinking, tool_requests=requests)
        if requests:
            labels = []
            for t in requests:     # thread tools say which conversation they target
                title = (seen.get(str((t["input"] or {}).get("thread_id", ""))) or {}).get("title")
                short = (title[:38] + "…") if title and len(title) > 39 else title
                labels.append(f"{t['name']}('{short}')" if t["name"] in ("get_thread", "distill_thread") and short
                              else t["name"])
            tracer.emit("decision", topic="tools",
                        text=f"offered {len(self.tools) if n_offered is None else n_offered}, "
                             f"chose {trace.chosen_label(labels)}")

    def _trace_opening(self, tracer, args, seen, opened):
        if not tracer.active:
            return
        tid = str((args or {}).get("thread_id", ""))
        title = (seen.get(tid) or {}).get("title")
        skip = set(opened) | {tid}
        others = [v["title"] for k, v in seen.items() if k not in skip and v.get("title")]
        short = lambda t: t if len(t) <= 36 else t[:35] + "…"
        shown = ", ".join(f"'{short(t)}'" for t in others[:3]) + (f" and {len(others) - 3} more" if len(others) > 3 else "")
        if title:
            text = f"{len(seen)} found, opening '{title}'" + (f" (not opened: {shown})" if others else "")
        else:
            text = f"opening a thread no search had shown (id {tid[:12]}); {len(seen)} found so far"
        tracer.emit("decision", topic="threads", text=text)

    def _trace_end(self, tracer, r, seen, opened, t_turn):
        if not tracer.active:
            return
        tracer.emit("decision", topic="sources",
                    text=f"{_sources_method(r.answer, seen, opened)}; listed {len(r.sources)}")
        cost = config.cost_usd(r.model, r.input_tokens, r.output_tokens)
        dcost = (config.cost_usd(config.DISTILL_MODEL, r.distill_input_tokens, r.distill_output_tokens)
                 if (r.distill_input_tokens or r.distill_output_tokens) else 0.0)
        tracer.emit("turn_end", answer=r.answer, stop=r.stop, calls=r.model_calls,
                    in_tokens=r.input_tokens, out_tokens=r.output_tokens,
                    distill_in=r.distill_input_tokens, distill_out=r.distill_output_tokens,
                    cost=None if cost is None or dcost is None else cost + dcost,
                    sources=[x["title"] for x in r.sources], secs=time.monotonic() - t_turn)

    def _client_for(self, provider: str):
        if provider == "openai":
            if self.openai_client is None:
                self.openai_client = providers.openai_client()
            return self.openai_client
        if self.client is None:
            self.client = default_client()
        return self.client

    @staticmethod
    def _note_threads(text, tool_name, seen, opened, r):
        try:
            data = json.loads(text)
        except (ValueError, TypeError):
            data = None
        if isinstance(data, dict):
            items = data.get("results") if isinstance(data.get("results"), list) else [data]
            for it in items:
                if isinstance(it, dict) and it.get("thread_id") and it.get("title"):
                    entry = seen.setdefault(it["thread_id"], {
                        "title": it["title"], "date": it.get("date") or it.get("date_start")})
                    if it.get("platform") and not entry.get("platform"):
                        entry["platform"] = it["platform"]
            if tool_name in ("get_thread", "distill_thread") and data.get("thread_id"):
                opened.append(data["thread_id"])
            usage = data.get("distill_usage")
            if usage:
                r.distill_input_tokens += usage.get("input_tokens", 0)
                r.distill_output_tokens += usage.get("output_tokens", 0)
        else:  # capped (truncated) JSON: pull ids and titles out with a regex
            for tid, title in re.findall(r'"thread_id": "([^"]+)", "title": "([^"]*)"', text or ""):
                seen.setdefault(tid, {"title": title, "date": None})


def _cap(text: str) -> str:
    """Within the cap. JSON stays whole JSON (trimmed by harvest_db.read.fit, which says what was left out);
    only text that isn't JSON is cut at the cap (order 016)."""
    cap = config.TOOL_RESULT_MAX_CHARS
    if len(text) <= cap:
        return text
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return text[:cap - 40] + f" … [cut by harness at {cap} chars]"
    from harvest_db.read import fit
    return fit(data, cap)[0]


def _sources(answer: str, seen: dict, opened: list) -> list:
    """Threads the answer names by title; failing that, the ones the model opened."""
    low = answer.lower()
    named = [tid for tid, v in seen.items() if v["title"] and v["title"].lower() in low]
    picked = named or [t for t in dict.fromkeys(opened) if t in seen]
    return [{"thread_id": t, **seen[t]} for t in picked]


def _last_user_text(history: list) -> str:
    for m in reversed(history):
        if bf(m, "role") == "user" and isinstance(bf(m, "content"), str):
            return bf(m, "content")
    return ""


def _result_count(text: str):
    """How many results a search tool returned, or None if this isn't a search result."""
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return None
    if isinstance(data, dict) and isinstance(data.get("results"), list):
        return len(data["results"])
    return None


def _sources_method(answer: str, seen: dict, opened: list) -> str:
    low = answer.lower()
    named = [t for t, v in seen.items() if v["title"] and v["title"].lower() in low]
    if named:
        return f"the answer named {len(named)} thread title{'s' if len(named) != 1 else ''}"
    picked = [t for t in dict.fromkeys(opened) if t in seen]
    if picked:
        return f"no title appeared in the answer, so it fell back to the {len(picked)} thread(s) opened"
    return "no title appeared in the answer and none was opened, so no sources"


def history_to_json(history: list) -> list:
    """SDK objects -> plain dicts, for saving transcripts."""
    def conv(x):
        if hasattr(x, "model_dump"):
            return x.model_dump(exclude_none=True)
        if isinstance(x, list):
            return [conv(i) for i in x]
        if isinstance(x, dict):
            return {k: conv(v) for k, v in x.items()}
        return x
    return conv(history)


# --- module-level convenience: one shared harness ------------------------------

_default: Harness | None = None


def run_turn(history: list, model: str | None = None, prompt: str | None = None,
             verbose: bool = False, mode: str | None = None, skill: str | None = None) -> TurnResult:
    global _default
    if _default is None:
        _default = Harness()
        atexit.register(_default.close)
    return _default.run_turn(history, model=model, prompt=prompt, verbose=verbose, mode=mode, skill=skill)


HARNESSES = ("loop", "sdk")   # loop: this file; sdk: harness/agent_sdk.py (stretch 12C)


def run_turn_for(harness: str = "loop"):
    """The run_turn function for a harness name, for front ends and the test runner."""
    if harness == "sdk":
        from harness.agent_sdk import run_turn as sdk_run_turn
        return sdk_run_turn
    if harness != "loop":
        raise ValueError(f"unknown harness {harness!r}; pick one of {HARNESSES}")
    return run_turn
