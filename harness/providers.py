"""Model providers for the harness: Anthropic (the default) and OpenAI (stretch 12B).

The harness loop speaks one shape, Anthropic's: a history of
{"role", "content": [blocks]} with text, tool_use and tool_result blocks, and a
response with .content, .stop_reason and .usage.input_tokens/output_tokens.

The OpenAI adapter translates in both directions, so the loop, the transcripts
and the test runner don't change, and you can even switch models mid-chat:

  history (Anthropic shape)  ->  chat.completions messages
      system prompt          ->  a "system" message first
      assistant tool_use     ->  assistant "tool_calls" (arguments as a JSON string)
      user tool_result       ->  one "tool" message per result, by tool_call_id
      thinking blocks        ->  dropped (OpenAI can't read Anthropic's)
  tools (MCP list)           ->  [{"type": "function", "function": {name, description, parameters}}]

  response                   ->  Anthropic shape
      finish_reason "tool_calls" -> stop_reason "tool_use"
      finish_reason "stop"       -> "end_turn"
      finish_reason "length"     -> "max_tokens"
      "content_filter" / a refusal -> "refusal"
      usage prompt_tokens / completion_tokens -> input_tokens / output_tokens

That's the comparison the plan wanted: the same loop, two vocabularies for
"the model wants a tool" and "the model is done".

TODO(mac): `pip install openai`, add OPENAI_API_KEY to .env yourself, check the
model ID with `python scripts/check_model.py --openai`. Nothing here has run
against the real OpenAI API; the tests use a scripted fake client.
"""

import json
import os
from pathlib import Path
from types import SimpleNamespace

import config
from common.errors import ConfigError

ROOT = Path(__file__).resolve().parents[1]

FINISH_TO_STOP = {
    "tool_calls": "tool_use",
    "function_call": "tool_use",   # older name, same meaning
    "stop": "end_turn",
    "length": "max_tokens",
    "content_filter": "refusal",
}


def field(block, key, default=None):
    """Read a content block's field whether it's an SDK object or a plain dict."""
    if isinstance(block, dict):
        return block.get(key, default)
    return getattr(block, key, default)


# --- clients -----------------------------------------------------------------

def _load_env():
    from dotenv import load_dotenv
    load_dotenv(config.ENV_FILE)


def anthropic_client():
    _load_env()
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise ConfigError("ANTHROPIC_API_KEY isn't set. Add it to .env yourself "
                          "(never paste it into a chat).")
    import anthropic
    return anthropic.Anthropic()


def openai_client():
    _load_env()
    if not os.environ.get("OPENAI_API_KEY"):
        raise ConfigError("OPENAI_API_KEY isn't set. Add it to .env yourself "
                          "(never paste it into a chat).")
    try:
        import openai
    except ImportError as e:
        raise ConfigError("The OpenAI models need the openai package: "
                          "`pip install openai` in Harvest's venv.") from e
    return openai.OpenAI()


# --- one call, either provider ---------------------------------------------------

def call(provider: str, client, *, model: str, system: str, tools: list, history: list,
         max_tokens: int):
    """One model call. Returns an Anthropic-shaped response."""
    if provider == "openai":
        return call_openai(client, model=model, system=system, tools=tools,
                           history=history, max_tokens=max_tokens)
    return client.messages.create(model=model, max_tokens=max_tokens, system=system,
                                  tools=tools, messages=history)


STREAM_OVER = 21_000


def call_plain(provider: str, client, *, model: str, system: str, user: str, max_tokens: int):
    """One model call with no tools: one user message in, an Anthropic-shaped response out (order 021's answer)."""
    history = [{"role": "user", "content": user}]
    if provider == "openai":
        return call_openai(client, model=model, system=system, tools=[], history=history, max_tokens=max_tokens)
    if max_tokens > STREAM_OVER and hasattr(client.messages, "stream"):    # the SDK refuses these unless streamed
        with client.messages.stream(model=model, max_tokens=max_tokens, system=system, messages=history) as s:
            return s.get_final_message()
    return client.messages.create(model=model, max_tokens=max_tokens, system=system, messages=history)


def call_openai(client, *, model, system, tools, history, max_tokens):
    kwargs = {"model": model, "messages": to_openai_messages(system, history),
              "max_completion_tokens": max_tokens}
    if tools:
        kwargs["tools"] = to_openai_tools(tools)
    return from_openai_response(client.chat.completions.create(**kwargs))


# --- translation -------------------------------------------------------------------

def to_openai_tools(tools: list) -> list:
    return [{"type": "function", "function": {
        "name": t["name"], "description": t.get("description", ""),
        "parameters": t.get("input_schema") or {"type": "object", "properties": {}}}}
        for t in tools]


def _result_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(field(b, "text", "") or "" for b in content)
    return "" if content is None else str(content)


def to_openai_messages(system: str, history: list) -> list:
    out = [{"role": "system", "content": system}]
    for m in history:
        role, content = field(m, "role"), field(m, "content")
        if isinstance(content, str):
            out.append({"role": role, "content": content})
            continue
        if role == "user":
            texts = []
            for b in content or []:
                kind = field(b, "type")
                if kind == "tool_result":
                    text = _result_text(field(b, "content"))
                    if field(b, "is_error"):
                        text = "[tool error] " + text
                    out.append({"role": "tool", "tool_call_id": field(b, "tool_use_id"),
                                "content": text})
                elif kind == "text":
                    texts.append(field(b, "text", ""))
            if texts:
                out.append({"role": "user", "content": "\n".join(texts)})
        else:
            text = "".join(field(b, "text", "") or "" for b in content or []
                           if field(b, "type") == "text")
            calls = [{"id": field(b, "id"), "type": "function", "function": {
                "name": field(b, "name"), "arguments": json.dumps(field(b, "input") or {})}}
                for b in content or [] if field(b, "type") == "tool_use"]
            msg = {"role": "assistant", "content": text or None}
            if calls:
                msg["tool_calls"] = calls
            if text or calls:
                out.append(msg)
    return out


def _args(raw: str) -> dict:
    try:
        parsed = json.loads(raw or "{}")
    except ValueError:
        # Bad JSON from the model: pass it through so the tool returns a clear
        # validation error and the model can retry, rather than crashing the loop.
        return {"_invalid_json_arguments": raw}
    return parsed if isinstance(parsed, dict) else {"_invalid_json_arguments": raw}


def from_openai_response(resp):
    choice = resp.choices[0]
    msg = choice.message
    content = []
    refusal = getattr(msg, "refusal", None)
    text = msg.content or refusal or ""
    if text:
        content.append({"type": "text", "text": text})
    for tc in getattr(msg, "tool_calls", None) or []:
        content.append({"type": "tool_use", "id": tc.id, "name": tc.function.name,
                        "input": _args(tc.function.arguments)})
    finish = choice.finish_reason or "stop"
    stop = FINISH_TO_STOP.get(finish, "end_turn")
    if refusal:
        stop = "refusal"
    elif stop == "end_turn" and any(b["type"] == "tool_use" for b in content):
        stop = "tool_use"   # some models say "stop" even when they called tools
    usage = getattr(resp, "usage", None)
    return SimpleNamespace(
        content=content, stop_reason=stop, finish_reason=finish,
        usage=SimpleNamespace(input_tokens=getattr(usage, "prompt_tokens", 0) or 0,
                              output_tokens=getattr(usage, "completion_tokens", 0) or 0))


def provider_of(model_id: str) -> str:
    return config.provider_for(model_id)
