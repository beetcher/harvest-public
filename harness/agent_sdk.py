"""Stretch 12C: the same Harvest, run on the Claude Agent SDK instead of the hand-written loop.

    python frontend/chat.py --harness sdk
    python tests/run_tests.py --harness sdk --label "agent sdk"
    python scripts/compare_harnesses.py runs/<hand-written run> runs/<sdk run>

The plan's question: is the SDK version shorter and does it score the same? The
SDK runs the loop itself (call model, run tools, repeat), so this file only
configures it and reads what comes back. Everything else is shared with
harness/agent.py: the MCP server (the SDK starts it as a stdio server), the
system prompt files, TurnResult, and how sources are picked.

Limited to Harvest's MCP tools only. The Agent SDK normally brings Claude Code's
built-in tools (files, shell, web); here:
  * allowed_tools lists only mcp__harvest__* (pre-approved)
  * disallowed_tools lists the built-ins by name
  * permission_mode stays "default", so anything else would need approval that
    no one can give in a script, and
  * after the run, any tool call outside mcp__harvest__ is reported in
    TurnResult.tool_calls with is_error and in the answer, so a leak can't hide.

TODO(mac): this is written from memory of the Agent SDK's Python API (package
claude-agent-sdk: query(), ClaudeAgentOptions, AssistantMessage, ResultMessage)
and has NOT run. Before trusting it: `pip install claude-agent-sdk` in Harvest's
venv, check the option names against code.claude.com/docs/en/agent-sdk (in
particular whether a `tools=[]` option now turns built-ins off more directly),
and run `python scripts/compare_harnesses.py --smoke`. The SDK uses the same
ANTHROPIC_API_KEY from .env. The tests drive this file with a scripted fake
query(), so its parsing is tested; the SDK's own behavior is not.

One difference to know: the SDK takes one prompt per query, so for follow-up
questions earlier turns are passed as a short transcript in the prompt. The test
runner always asks fresh questions, so scores compare fairly.
"""

import asyncio
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import config
from harness import trace
from harness.agent import (
    SERVER,
    Harness,
    TurnResult,
    _cap,
    _last_user_text,
    _result_count,
    _sources,
    _sources_method,
    load_prompt,
)
from harness.providers import field as bf

SERVER_NAME = "harvest"
PREFIX = f"mcp__{SERVER_NAME}__"
HARVEST_TOOLS = ["search_semantic", "search_keyword", "get_thread", "distill_thread",
                 "search_distillations",
                 "list_sessions", "get_session_map", "get_session_summary", "open_conversation", "find_artifacts",
                 "get_artifact", "deliver",
                 "list_all_sessions", "rank_sessions_by_meaning", "read_session_words", "list_summaries"]   # order 028
# Claude Code's built-in tools, named so the SDK can't offer them.
BUILTIN_TOOLS = ["Bash", "BashOutput", "KillShell", "Read", "Write", "Edit", "MultiEdit",
                 "Glob", "Grep", "LS", "NotebookEdit", "WebFetch", "WebSearch", "Task",
                 "TodoWrite", "ExitPlanMode", "Skill", "SlashCommand"]


def _load_sdk():
    try:
        import claude_agent_sdk as sdk
    except ImportError as e:
        from common.errors import ConfigError
        raise ConfigError("The Agent SDK harness needs `pip install claude-agent-sdk` "
                          "in Harvest's venv (see harness/agent_sdk.py).") from e
    return sdk


def options_kwargs(model: str, system: str, env: dict | None = None) -> dict:
    """Everything the SDK is told. Kept as a plain dict so tests can check it."""
    server_env = {k: v for k, v in os.environ.items()
                  if k.startswith("HARVEST_") or k in ("PATH", "HOME", "ANTHROPIC_API_KEY")}
    server_env.update(env or {})
    return {
        "system_prompt": system,
        "model": model,
        "max_turns": config.MAX_MODEL_CALLS,
        "mcp_servers": {SERVER_NAME: {"type": "stdio", "command": sys.executable,
                                      "args": [str(SERVER)], "env": server_env}},
        "allowed_tools": [PREFIX + t for t in HARVEST_TOOLS],
        "disallowed_tools": list(BUILTIN_TOOLS),
        "permission_mode": "default",
        "setting_sources": [],     # ignore any CLAUDE.md or user settings on the Mac
    }


def build_prompt(history: list) -> str:
    """Newest user message, with earlier turns as a plain transcript if any."""
    def as_text(content):
        if isinstance(content, str):
            return content
        return "".join(bf(b, "text", "") or "" for b in content or [] if bf(b, "type") == "text")

    *earlier, newest = history
    question = as_text(newest["content"])
    lines = []
    for m in earlier:
        t = as_text(m["content"]).strip()
        if t:
            lines.append(f"{'User' if m['role'] == 'user' else 'Harvest'}: {t}")
    if not lines:
        return question
    return "Earlier in this conversation:\n" + "\n".join(lines) + f"\n\nNew question: {question}"


def _result_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join((c.get("text", "") if isinstance(c, dict) else bf(c, "text", "")) or ""
                         for c in content)
    return "" if content is None else str(content)


STOPS = {"success": "end_turn", "error_max_turns": "call_limit"}


class SDKHarness:
    """Same run_turn() as harness.agent.Harness, so front ends and the test runner
    can use either. query_fn and options_cls are injectable for tests."""

    def __init__(self, query_fn=None, options_cls=None, env: dict | None = None, log=None):
        self.query_fn = query_fn
        self.options_cls = options_cls
        self.env = env
        self.log = log or (lambda msg: print(msg, file=sys.stderr))

    def _sdk(self):
        if self.query_fn is None or self.options_cls is None:
            sdk = _load_sdk()
            self.query_fn = self.query_fn or sdk.query
            self.options_cls = self.options_cls or sdk.ClaudeAgentOptions

    def run_turn(self, history: list, model: str | None = None, prompt: str | None = None,
                 verbose: bool = False) -> TurnResult:
        self._sdk()
        model = config.resolve_model(model)
        if config.provider_for(model) != "anthropic":
            from common.errors import ConfigError
            raise ConfigError("The Agent SDK harness runs Claude models only; use the "
                              "hand-written harness for OpenAI models.")
        prompt = prompt or config.ACTIVE_PROMPT
        tracer, temp = trace.get(), None
        if not tracer.active and verbose:
            temp = tracer = trace.Tracer("verbose", out=self.log, color=False)
        system = load_prompt(prompt)
        options = self.options_cls(**options_kwargs(model, system, self.env))
        r = TurnResult(answer="", model=model, prompt=prompt)
        t0 = time.monotonic()
        tracer.emit("turn_start", question=_last_user_text(history), model=model, provider="anthropic",
                    prompt=prompt, harness="sdk", partial=True, system=system if tracer.heavy else None)
        try:
            messages = asyncio.run(self._collect(build_prompt(history), options))
            answer = self._read(messages, r, tracer, time.monotonic() - t0)
        except Exception as e:
            tracer.emit("guard", text=f"turn failed: {type(e).__name__}: {e}")
            raise
        finally:
            if temp is not None:
                temp.set_switches(())
        history.append({"role": "assistant", "content": [{"type": "text", "text": answer}]})
        return r

    async def _collect(self, prompt_text: str, options) -> list:
        return [m async for m in self.query_fn(prompt=prompt_text, options=options)]

    def _read(self, messages: list, r: TurnResult, tracer, secs=None) -> str:
        """Read what the SDK returned. The SDK runs its own loop, so the trace is rebuilt from
        these messages afterward: the order is right, but per-call tokens and timings are
        not available (the turn_start event is marked partial)."""
        seen: dict = {}
        opened: list = []
        names: dict = {}               # tool_use id -> short tool name
        texts: list = []
        result = None
        for m in messages:
            kind = type(m).__name__
            if kind == "AssistantMessage":
                r.model_calls += 1
                step_text, calls, thinking = [], [], []
                for b in m.content or []:
                    if bf(b, "name") is not None and bf(b, "input") is not None:   # tool use
                        full = bf(b, "name")
                        short = full[len(PREFIX):] if full.startswith(PREFIX) else full
                        names[bf(b, "id")] = short
                        leak = not full.startswith(PREFIX)
                        r.tool_calls.append({"name": short, "input": bf(b, "input"),
                                             "is_error": leak, "chars": 0,
                                             **({"outside_harvest": True} if leak else {})})
                        calls.append((short, bf(b, "input")))
                    elif bf(b, "thinking") is not None:
                        thinking.append(bf(b, "thinking"))
                    elif bf(b, "text") is not None:
                        step_text.append(bf(b, "text"))
                if step_text:
                    texts.append("".join(step_text))
                self._trace_assistant(tracer, r, step_text, thinking, calls)
            elif kind == "UserMessage":
                for b in m.content if isinstance(m.content, list) else []:
                    if bf(b, "tool_use_id") is None:
                        continue
                    raw = _result_text(bf(b, "content"))
                    text = _cap(raw)
                    name = names.get(bf(b, "tool_use_id"), "")
                    tracer.absorb_server()
                    if len(raw) > config.TOOL_RESULT_MAX_CHARS:
                        tracer.emit("cap", where="harness", name=name, before=len(raw),
                                    after=config.TOOL_RESULT_MAX_CHARS)
                    Harness._note_threads(text, name, seen, opened, r)
                    tracer.emit("tool_result", name=name, secs=None, chars=len(text),
                                results=_result_count(text), is_error=bool(bf(b, "is_error")), text=text)
                    for t in reversed(r.tool_calls):
                        if t["name"] == name and not t["chars"]:
                            t["chars"] = len(text)
                            t["is_error"] = t["is_error"] or bool(bf(b, "is_error"))
                            break
            elif kind == "ResultMessage":
                result = m
        if result is not None:
            usage = bf(result, "usage") or {}
            r.input_tokens = (usage.get("input_tokens", 0) + usage.get("cache_read_input_tokens", 0)
                              + usage.get("cache_creation_input_tokens", 0))
            r.output_tokens = usage.get("output_tokens", 0)
            r.stop = STOPS.get(bf(result, "subtype"), bf(result, "subtype") or "error")
            answer = bf(result, "result") or (texts[-1] if texts else "")
        else:
            r.stop = "error"
            answer = texts[-1] if texts else ""
        if r.stop == "call_limit" and not answer:
            answer = (f"I stopped after {config.MAX_MODEL_CALLS} turns without a final answer. "
                      "Try a narrower question.")
        leaks = sorted({t["name"] for t in r.tool_calls if t.get("outside_harvest")})
        if leaks:
            answer += f"\n\n[harness warning: the SDK used tools outside Harvest: {', '.join(leaks)}]"
        r.answer = answer.strip()
        r.messages_sent = list(range(1, r.model_calls + 1))
        r.sources = _sources(r.answer, seen, opened)
        r.found = [{"thread_id": t, **v} for t, v in seen.items()]
        if r.stop == "call_limit":
            tracer.emit("guard", text=f"stopped after {config.MAX_MODEL_CALLS} turns without a final answer")
        elif r.stop == "end_turn":
            tracer.emit("decision", topic="stop", text="the SDK reported success (end_turn)")
        tracer.emit("decision", topic="sources",
                    text=f"{_sources_method(r.answer, seen, opened)}; listed {len(r.sources)}")
        tracer.emit("turn_end", answer=r.answer, stop=r.stop, calls=r.model_calls,
                    in_tokens=r.input_tokens, out_tokens=r.output_tokens, distill_in=0, distill_out=0,
                    cost=(bf(result, "total_cost_usd") if result is not None else None),
                    sources=[x["title"] for x in r.sources], secs=secs)
        return r.answer

    def _trace_assistant(self, tracer, r, step_text, thinking, calls):
        if not tracer.active:
            return
        tracer.emit("model_response", n=r.model_calls, stop="tool_use" if calls else "end_turn",
                    in_tokens=None, out_tokens=None, secs=None, text="".join(step_text),
                    thinking="\n".join(thinking),
                    tool_requests=[{"name": n, "input": a} for n, a in calls])
        if calls:
            tracer.emit("decision", topic="tools",
                        text=f"offered {len(HARVEST_TOOLS)}, chose " + trace.chosen_label([n for n, _ in calls]))
        for name, args in calls:
            tracer.emit("tool_call", name=name, input=args)


_default: SDKHarness | None = None


def run_turn(history: list, model: str | None = None, prompt: str | None = None,
             verbose: bool = False) -> TurnResult:
    global _default
    if _default is None:
        _default = SDKHarness()
    return _default.run_turn(history, model=model, prompt=prompt, verbose=verbose)
