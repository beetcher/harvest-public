"""The answer's source marks as links, and the platform each one comes from (order 029). No web framework here, so the
tests run without Flask.

Todd, on the raw [S:.. M:..] ids after nearly every sentence: "I would say you would make them highlighted as
"source" and just let them be links to the raw sessions or messages." So each mark in the answer becomes a "source"
link. It opens the raw message (or the whole session, where the mark names only a session) on a page of its own, in a
new tab, so the answer and the cards stay where they are. A mark whose id was not in the material the answer read is
still a link, and is marked as such. The Sources list and the written-out files keep the ids.

Platform: taken from the library's records (sessions.platform and sessions.kind), never from the model's text. Claude
Code cloud transcripts and channel messages are stored with platform claude and a kind of their own (order 027), so
they are named by kind.

Builder's working choices, not Todd's (open for him): the names in KIND_NAMES, that a source opens in a new tab, and
SESSION_PAGE (how many messages one page of a whole session shows).
"""

import re
from urllib.parse import quote

from harvest_db import read

# [S:session M:message], or [S:session] alone (a mark that names only a session).
MARK = re.compile(r"\[S:\s*([\w\-]+)(?:\s+M:\s*([\w\-]+))?\]")
# Order 036: a mark the model began and never closed (cut off at its length cap, or written badly): "[S:" up to the end
# of the line, the text or the next "[", with no "]"; or a lone "[" or "[S" at the very end. Never shown.
BROKEN = re.compile(r"\[S(?::[^\]\[\n]*)?(?=\[|\n|$)|\[\s*$")
PLATFORM_NAMES = {"chatgpt": "ChatGPT", "claude": "Claude", "anthropic": "Claude"}
KIND_NAMES = {          # builder's names for the kinds in the library today; open for Todd
    ("claude", "code_session"): "Claude Code cloud",
    ("claude", "channel"): "Claude Code cloud channel",
    ("claude", "channel_thread"): "Claude Code cloud channel thread",
    ("chatgpt", "group_chat"): "ChatGPT group chat",
}
SESSION_PAGE = 200      # messages on one page of a whole session; builder's choice, open for Todd
UNKNOWN = "platform unknown"


def label(platform: str | None, kind: str | None) -> str:
    """The name shown for where a session came from. A kind with no name here shows as the platform and the kind."""
    if not platform:
        return UNKNOWN
    p = "claude" if platform == "anthropic" else platform
    k = kind or "chat"
    if (p, k) in KIND_NAMES:
        return KIND_NAMES[(p, k)]
    name = PLATFORM_NAMES.get(p, p)
    return name if k == "chat" else f"{name} ({k.replace('_', ' ')})"


def href(session_id: str, message_id: str | None = None) -> str:
    """The page that shows a raw message, or the whole session when no message is named."""
    url = "/source/" + quote(session_id, safe="")
    return url + ("?m=" + quote(message_id, safe="") if message_id else "")


def drop_broken(text: str) -> tuple[str, int]:
    """Order 036: the text with every unclosed source mark taken out, and how many there were. Closed marks stay."""
    out, n = [], 0
    at = 0
    for m in MARK.finditer(text or ""):                  # closed marks are kept whole; only the text between is cleaned
        piece, k = BROKEN.subn("", (text or "")[at:m.start()])
        out.append(piece)
        out.append(m.group(0))
        n += k
        at = m.end()
    piece, k = BROKEN.subn("", (text or "")[at:])
    out.append(piece)
    n += k
    cleaned = "".join(out)
    if n:
        cleaned = re.sub(r"[ \t]+(\n|$)", r"\1", cleaned).rstrip()
    return cleaned, n


def name(s: dict) -> str:
    """Order 036: a source as Todd can recognize it: the chat's title, its date and where it came from. The ids stay
    on the source (and in written-out files), out of the way."""
    return " · ".join(x for x in (s.get("title") or "(untitled)", s.get("date"), s.get("platform_label")) if x)


def origins(session_ids, conn=None) -> dict:
    """{session_id as written: {platform, kind, label, found, title, date}} for each id, from the library's records."""
    own = conn is None
    conn = conn or read.connect_ro()
    try:
        out = {}
        for sid in dict.fromkeys(session_ids):
            o = read.session_origin(sid, conn=conn)
            out[sid] = ({"platform": None, "kind": None, "label": UNKNOWN, "found": False, "title": None,
                         "date": None} if o is None else
                        {"platform": o["platform"], "kind": o["kind"], "label": label(o["platform"], o["kind"]),
                         "found": True, "title": o["title"], "date": o.get("date")})
        return out
    finally:
        if own:
            conn.close()


def paragraphs(text: str, srcs: list[dict]) -> list[list[dict]]:
    """The answer cut into paragraphs (on blank lines, as the page always did), each a list of parts: {"text": ...}
    for plain words, {"source": i} for a mark, where i is its place in `srcs` (from answer.sources)."""
    index = {(s["session_id"], s.get("message_id")): i for i, s in enumerate(srcs)}
    out = []
    text, _ = drop_broken(text)                          # order 036: an unclosed mark is never shown
    for para in re.split(r"\n\s*\n", text or ""):
        if not para.strip():
            continue
        parts, at = [], 0
        for m in MARK.finditer(para):
            if m.start() > at:
                parts.append({"text": para[at:m.start()]})
            i = index.get((m.group(1), m.group(2) or None))
            parts.append({"source": i} if i is not None else {"text": m.group(0)})
            at = m.end()
        if at < len(para):
            parts.append({"text": para[at:]})
        out.append(parts)
    return out


def view(session_id: str, message_id: str | None = None, page: int = 1, conn=None) -> dict:
    """What the source page shows: the raw message (with nothing rewritten), or the whole session a page at a time.

    {"session_id", "title", "label", "message_id", "messages": [...], "page", "pages", "total", "error"?, "note"?}"""
    own = conn is None
    conn = conn or read.connect_ro()
    try:
        o = read.session_origin(session_id, conn=conn)
        if o is None:
            return {"error": f"The library holds no session {session_id}.", "session_id": session_id,
                    "message_id": message_id}
        base = {"session_id": o["session_id"], "title": o["title"], "label": label(o["platform"], o["kind"]),
                "message_id": message_id, "whole": href(o["session_id"])}
        if message_id:
            d = read.matched_messages(o["session_id"], [message_id], conn=conn)
            if d.get("error"):
                return {**base, "error": d["error"]}
            if not d["messages"]:
                return {**base, "messages": [], "page": 1, "pages": 1, "total": 0,
                        "error": f"The session holds no message {message_id}."}
            return {**base, "messages": d["messages"], "page": 1, "pages": 1, "total": 1}
        d = read.session_messages(o["session_id"], page=page, per_page=SESSION_PAGE, conn=conn)
        if d.get("error"):
            return {**base, "error": d["error"]}
        return {**base, "messages": d["messages"], "page": d["page"], "pages": d["pages"], "total": d["total"]}
    finally:
        if own:
            conn.close()
