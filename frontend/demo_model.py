"""A scripted stand-in for the model, for `webapp.py --demo`.

It never calls any API. It behaves like a model in find mode: one semantic search, one
keyword search, then a numbered list in the format `prompts/system_find.md` asks for. The
searches are real (they run against whatever archive is configured, which in demo mode is the
made-up sample archive), so the page, the progress events and the cards are all genuine.
"""

import json
import re
import time
from types import SimpleNamespace

from anthropic.types import Message, TextBlock, ToolUseBlock, Usage

_STOP = set("a an and any are as at be been but by can did do does for from had has have how i "
            "if in is it me my of on or so that the then there these they this to was we were "
            "what when where which who why will with would you your ever about ideas idea".split())
_n = 0


def _id(prefix: str) -> str:
    global _n
    _n += 1
    return f"{prefix}_{_n:04d}"


def _message(content, stop, tin, tout) -> Message:
    return Message(id=_id("msg"), type="message", role="assistant", model="demo",
                   content=content, stop_reason=stop, stop_sequence=None,
                   usage=Usage(input_tokens=tin, output_tokens=tout))


def _tool(name: str, args: dict) -> Message:
    return _message([ToolUseBlock(type="tool_use", id=_id("toolu"), name=name, input=args)],
                    "tool_use", 220, 30)


def _text(t: str) -> Message:
    return _message([TextBlock(type="text", text=t)], "end_turn", 480, 160)


def _get(x, key, default=None):
    return x.get(key, default) if isinstance(x, dict) else getattr(x, key, default)


def _split_current_turn(messages: list):
    """(question, [tool result JSON texts since that question])."""
    last = max((i for i, m in enumerate(messages)
                if _get(m, "role") == "user" and isinstance(_get(m, "content"), str)), default=None)
    if last is None:
        return "", []
    texts = []
    for m in messages[last + 1:]:
        content = _get(m, "content")
        if _get(m, "role") == "user" and isinstance(content, list):
            texts += [str(_get(b, "content", "")) for b in content if _get(b, "type") == "tool_result"]
    return messages[last]["content"], texts


def _keywords(question: str) -> str:
    words = [w for w in re.findall(r"[A-Za-z][\w'\-]+", question) if w.lower() not in _STOP]
    return max(words, key=len) if words else question


def _list(texts: list) -> str:
    seen, rows = set(), []
    for t in texts:
        try:
            data = json.loads(t)
        except ValueError:
            continue
        for r in data.get("results", []) if isinstance(data, dict) else []:
            if r.get("thread_id") and r["thread_id"] not in seen:
                seen.add(r["thread_id"])
                rows.append(r)
    if not rows:
        return "No candidates found."
    lines = []
    for i, r in enumerate(rows[:10], 1):
        snippet = " ".join(str(r.get("snippet") or "").split())[:160]
        lines.append(f"{i}. {r.get('title')} | {r.get('date')} | {r.get('platform')} | "
                     f"id: {r['thread_id']}")
        lines.append(f'"{snippet}"')
    return "\n".join(lines)


def _answer(messages: list) -> str:
    """A scripted answer: names the first matched message of the material as its source. Made up; never a model."""
    text = str(_get(messages[-1], "content", "")) if messages else ""
    first = re.search(r"\[S:[\w\-]+ M:[\w\-]+\]", text)
    if not first:
        return "Settled: no\nThe matches don't settle this question: the material names no message."
    return ("Settled: yes\nThis is the demo's scripted answer, not a model's. The best match is this message "
            + first.group(0) + ".")


def _phrasings(messages: list) -> str:
    """Scripted phrasings: the longest words of the snippets sent. Made up; never a model."""
    text = str(_get(messages[-1], "content", "")) if messages else ""
    words = sorted({w.lower() for w in re.findall(r"[A-Za-z]{6,}", text) if w.lower() not in _STOP}, key=lambda w: (-len(w), w))
    return "\n".join(words[:3]) or "nothing to rephrase"


def _card(messages: list, system: str) -> str:
    """Order 023: a scripted summary or "what was decided" that names one message of the material. Made up; never a
    model."""
    text = str(_get(messages[-1], "content", "")) if messages else ""
    sid = re.search(r"Session id ([\w\-]+):", text)
    mid = (re.search(r"\[S:[\w\-]+ M:([\w\-]+)\]", text)
           or re.search(r"^\S+ ([\w\-]+)(?: · [^\n]*)?:$", text, re.MULTILINE))
    what = "what was decided" if "what was decided" in system.lower() else "summary"
    if not sid or not mid:
        return f"This is the demo's scripted {what}, not a model's. The material names no message."
    return (f"This is the demo's scripted {what}, not a model's. It starts at this message "
            f"[S:{sid.group(1)} M:{mid.group(1)}].")


def _research(messages: list, system: str) -> str:
    """Order 028: a scripted research reply. Reading chats: the first message by Todd and the first by the assistant
    in each chat whose words share a word with the question, as found items. Reading summaries: every session whose
    summary shares a word with the question. Made up; never a model."""
    import json
    text = str(_get(messages[-1], "content", "")) if messages else ""
    q = text.split("\n", 1)[0].lower()
    words = {w for w in re.findall(r"[a-z]{5,}", q) if w not in _STOP and w != "question"}
    out = []
    if "joining the same idea" in system:     # order 032: join the items that carry the very same name
        groups: dict[str, list] = {}
        for line in text.splitlines():
            m = re.match(r"#(\d+) \| [^|]* \| [^|]* \| ([^|]+) \|", line)
            if m:
                groups.setdefault(m.group(2).strip(), []).append(int(m.group(1)))
        for name, nums in groups.items():
            if len(nums) > 1:
                out.append(json.dumps({"same": nums, "what": name}))
        return "\n".join(out) or "NONE"
    if "choosing which" in system:
        for block in re.split(r"(?m)^(?===)", text):
            m = re.match(r"== Session id ([^ |]+)", block)
            if m and any(w in block.lower() for w in words):
                out.append(json.dumps({"session_id": m.group(1), "why": "the demo's scripted pick, not a model's"}))
        return "\n".join(out) or "NONE"
    for block in re.split(r"(?m)^(?=== Chat: )", text):
        m = re.match(r"== Chat: .*?\| session id ([^ |]+) \|", block)
        if not m or not any(w in block.lower() for w in words):
            continue
        for who in ("Todd", "Assistant"):
            hit = re.search(r"(?m)^\[M:([^\]]+)\] " + who + r"[^\n]*:\n(.+)", block)
            if hit:
                quote = " ".join(hit.group(2).split()[:12])
                out.append(json.dumps({"what": f"Demo item from {who} (scripted, not a model)",
                                       "session_id": m.group(1), "message_id": hit.group(1), "quote": quote}))
    return "\n".join(out) or "NONE"


class DemoClient:
    """Quacks like the Anthropic client: `.messages.create(**request)`."""

    def __init__(self, delay: float = 0.6):
        self.delay = delay            # a short pause per step so the progress is visible
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kw):
        if self.delay:
            time.sleep(self.delay)
        if "tools" not in kw and "research reader" in str(kw.get("system", "")):    # order 028: research
            return _text(_research(kw.get("messages", []), str(kw.get("system", ""))))
        if "tools" not in kw and "Hard Search" in str(kw.get("system", "")):    # order 022: other phrasings
            return _text(_phrasings(kw.get("messages", [])))
        if "tools" not in kw and "picked one result" in str(kw.get("system", "")):    # order 023: a card's result
            return _text(_card(kw.get("messages", []), str(kw.get("system", ""))))
        if "tools" not in kw:                     # order 021: the answer call (no tools)
            return _text(_answer(kw.get("messages", [])))
        question, results = _split_current_turn(kw.get("messages", []))
        if not results:
            return _tool("search_semantic", {"query": question, "limit": 10})
        if len(results) == 1:
            return _tool("search_keyword", {"query": _keywords(question), "limit": 10})
        return _text(_list(results))
