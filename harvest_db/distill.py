"""distill_thread: a tool that calls a model itself (step 9). Order 017: reads harvest.db (read.get_thread); moved from
tools/distill.py.

Instead of pasting a whole raw thread into the main conversation, this reads the
thread in a separate model call and hands back a short distillation. The main
loop stays lean, and the heavy reading can use a cheap model. It's a sub-agent
dressed up as a tool, with its own versioned prompt (prompts/distill_v1.md).

The model client is created lazily, so the search tools and the MCP server still
start without an API key. Tests swap in a fake client with set_client().

distill_messages() is the core; distill_thread() is the MCP tool around it.
"""

import os
import time

import config
from common import tracelog
from common.errors import ConfigError
from harvest_db import read

_client = None


def set_client(client) -> None:
    """Swap the model client (tests use a fake one)."""
    global _client
    _client = client


def _get_client():
    global _client
    if _client is None:
        import anthropic
        from dotenv import load_dotenv

        load_dotenv(config.ENV_FILE)
        if not os.environ.get("ANTHROPIC_API_KEY"):
            raise ConfigError("ANTHROPIC_API_KEY is not set in .env, so distill_thread can't call a model.")
        _client = anthropic.Anthropic()
    return _client


def _transcript(thread: dict) -> str:
    return _transcript_info(thread)[0]


def _transcript_info(thread: dict) -> tuple[str, int, bool]:
    """The text the distiller reads, how long it was before trimming, and whether it was trimmed."""
    lines = []
    for m in thread["messages"]:
        who = {"user": "Todd", "assistant": "Assistant"}.get(m["role"], m["role"])
        lines.append(f"[{m.get('ts', '')[:10]}] {who}: {m['text']}")
    text = "\n\n".join(lines)
    raw_len = len(text)
    cap = config.DISTILL_MAX_INPUT_CHARS
    if raw_len > cap:  # keep the start and the end, where questions and decisions sit
        text = text[: cap // 2] + "\n\n[... middle of thread omitted ...]\n\n" + text[-cap // 2:]
    return text, raw_len, raw_len > cap


def distill_messages(thread: dict, focus: str = "", client=None, model: str | None = None,
                     prompt: str | None = None) -> dict:
    """Distill a thread dict (as get_thread returns it). One model call.

    Returns the distillation, the stop reason and token usage. The batch job
    stores these; distill_thread hands them to the main model.
    """
    model = model or config.DISTILL_MODEL
    prompt = prompt or config.DISTILL_PROMPT
    system = config.prompt_path(prompt).read_text()
    transcript, raw_len, omitted = _transcript_info(thread)
    user = (
        f"Focus: {focus or 'the main ideas and decisions'}\n\n"
        f"Thread title: {thread['title']}\n"
        f"Dates: {thread['date_start']} to {thread['date_end']}\n\n"
        f"<thread>\n{transcript}\n</thread>"
    )
    kwargs = {}
    if config.DISTILL_EFFORT:
        # Low effort: fewer thinking tokens for what is reading, not reasoning.
        kwargs["output_config"] = {"effort": config.DISTILL_EFFORT}
    t0 = time.monotonic()
    response = (client or _get_client()).messages.create(
        model=model,
        max_tokens=config.DISTILL_MAX_TOKENS,
        system=system,
        messages=[{"role": "user", "content": user}],
        **kwargs,
    )
    text = "".join(b.text for b in response.content if getattr(b, "type", None) == "text").strip()
    if response.stop_reason == "refusal":
        text = "The distiller declined to summarize this thread."
    elif response.stop_reason == "max_tokens":
        text = (text + "\n[Distillation cut off at the max_tokens limit.]").strip()
    tracelog.emit("subcall", model=model, prompt=prompt, focus=focus, title=thread["title"],
                  transcript_chars=raw_len, chars_read=min(raw_len, config.DISTILL_MAX_INPUT_CHARS),
                  middle_omitted=omitted, system=system, user=user,
                  output=text, stop_reason=response.stop_reason,
                  in_tokens=response.usage.input_tokens, out_tokens=response.usage.output_tokens,
                  secs=time.monotonic() - t0)
    return {
        "distillation": text,
        "stop_reason": response.stop_reason,
        "model": model,
        "prompt": prompt,
        "input_tokens": response.usage.input_tokens,
        "output_tokens": response.usage.output_tokens,
    }


def distill_thread(thread_id: str, focus: str = "") -> dict:
    """distill_thread over harvest.db: the session's said messages on the final path, up to 400 of them."""
    thread = read.get_thread(thread_id, max_messages=400, max_chars_per_message=6000)
    if "error" in thread:
        return thread
    d = distill_messages(thread, focus)
    return {"thread_id": thread["thread_id"], "session_id": thread["session_id"], "title": thread["title"],
            "date_start": thread["date_start"], "date_end": thread["date_end"],
            "message_count": thread["message_count"], "focus": focus, "distillation": d["distillation"],
            # Reported separately so --verbose can show what the distiller cost.
            "distill_usage": {"model": d["model"], "input_tokens": d["input_tokens"],
                              "output_tokens": d["output_tokens"]}}
