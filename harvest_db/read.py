"""Read functions over harvest.db for the MCP server (order 015). Read-only, no model, no tokens.

Both files are opened with mode=ro, so nothing here can write harvest.db or harvest-derived.db.

A session id is the platform's own conversation id (sessions.platform_session_id). The old tools called the same
thing a thread id: here thread_id and session_id are the same value.

Conversations: harvest.db has no conversation table. A session is split on silences, as the old map did it
(harvest_db.conversations.split_times with the gap of config.CONVERSATION_RECIPE), and a conversation id is the
session id's first 12 characters plus the epoch of its first message. Same messages, same ids, on every rebuild.

clean leaves out what chaff-v1 leaves out (harvest_db.chaff.classify): placeholders by content_type, empty messages,
bare confirmations from Todd, and messages off the final path. A message that carries an artifact is never left out.
"""

import copy
import json
import os
import re
import sqlite3
from pathlib import Path
from urllib.parse import quote

import config
from harvest_db import chaff, conversations, db
from harvest_db.summaries import CURRENT_SQL

PLATFORM_ALIASES = {"anthropic": "claude"}
LABEL = {"user": "You", "assistant": "Assistant"}
CLEAN_RECIPE = "chaff-v1"
_embedders: dict = {}


# --- opening ----------------------------------------------------------------------

def _uri(p: Path) -> str:
    return f"file:{quote(str(p))}?mode=ro"


def connect_ro(path: str | Path | None = None) -> sqlite3.Connection:
    """harvest.db with harvest-derived.db attached, both read-only. A missing file is an error, never created."""
    main = db.db_path(str(path) if path else None)
    derived = db.derived_path(main)
    for p in (main, derived):
        if not p.exists():
            raise FileNotFoundError(f"{p} is not there. Build the Harvest Library first.")
    conn = sqlite3.connect(_uri(main), uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("ATTACH DATABASE ? AS derived", (_uri(derived),))
    return conn


def recipe() -> dict:
    return db.load_recipe(os.environ.get("HARVEST_RECIPE") or None)


def embedder(rec: dict):
    """One embedder per recipe for the server's life: the local model loads once."""
    from harvest_db import embed
    key = (rec["name"], embed.model_id(rec))
    if key not in _embedders:
        _embedders[key] = embed.embedder(rec)
    return _embedders[key]


def _gap() -> tuple[str, float]:
    r = config.CONVERSATION_RECIPE
    if r not in conversations.RECIPES:
        raise ValueError(f"Unknown conversation recipe {r!r}; choose one of {', '.join(conversations.RECIPES)}.")
    return r, conversations.RECIPES[r]


def _platform(p: str | None) -> str | None:
    return PLATFORM_ALIASES.get(p, p) if p else None


def session(conn, session_id: str):
    """The session row for an id: exact, else a unique prefix of at least 8 characters (models shorten ids)."""
    sid = (session_id or "").strip()
    if not sid:
        return None
    rows = conn.execute("SELECT * FROM sessions WHERE platform_session_id = ? ORDER BY session_key", (sid,)).fetchall()
    if not rows and len(sid) >= 8:
        rows = conn.execute("SELECT * FROM sessions WHERE substr(platform_session_id, 1, ?) = ? "
                            "ORDER BY session_key LIMIT 2", (len(sid), sid)).fetchall()
        rows = rows if len(rows) == 1 else []
    return rows[0] if rows else None


# --- search -------------------------------------------------------------------------

def search(query: str, limit: int = 5, mode: str = "meaning", conn=None) -> dict:
    from harvest_db import search as hsearch
    limit = max(1, min(int(limit), 20))
    label = {"meaning": "semantic", "keyword": "keyword"}[mode]
    if not (query or "").strip():
        return {"query": query, "mode": label, "results": [], "note": "empty query"}
    own = conn is None
    conn = conn or connect_ro()
    try:
        rec = recipe()
        hits = hsearch.search(conn, rec, query, n=limit, mode=mode,
                              emb=embedder(rec) if mode == "meaning" else None)
    finally:
        if own:
            conn.close()
    out = {"query": query, "mode": label, "recipe": rec["name"], "results": [{
        "thread_id": h["session_id"], "session_id": h["session_id"], "title": h["title"] or "(untitled)",
        "date": (h["date"] or "")[:10] or None, "platform": h["platform"], "snippet": h["snippet"],
        "matched_chunks": h["matched_chunks"], "matched_summary": h["matched_summary"],
        "harness_text": h.get("harness_text", False),
        "message_ids": h["message_ids"], "files": h["files"]} for h in hits]}
    if not hits and mode == "meaning":
        out["note"] = "No hits. If this keeps happening, the library may have no vectors for this recipe yet."
    return out


# --- messages and conversations -------------------------------------------------------

def _messages(conn, session_key: int) -> list[sqlite3.Row]:
    """Every message of a session in reading order: the main path by seq, then the rest in export order."""
    return conn.execute(
        "SELECT m.message_key, m.platform_message_id, m.seq, m.on_main_path, m.role, m.channel, m.content_type, "
        "m.created_at, m.created_epoch, m.text, m.chars, "
        "EXISTS (SELECT 1 FROM artifact_links l WHERE l.message_key = m.message_key) AS has_artifact "
        "FROM messages m WHERE m.session_key = ? ORDER BY m.seq IS NULL, m.seq, m.message_key",
        (session_key,)).fetchall()


def split(conn, s) -> list[dict]:
    """The session's conversations, in time order, with their message rows."""
    _r, gap = _gap()
    rows = _messages(conn, s["session_key"])
    items = [(i, r["created_epoch"]) for i, r in enumerate(rows)]
    out, prev_last = [], None
    for idx, group in enumerate(conversations.split_times(items, gap)):
        ms = [rows[i] for i in group]
        times = [m["created_epoch"] for m in ms if m["created_epoch"] is not None]
        first, last = (min(times), max(times)) if times else (None, None)
        timed = sorted((m for m in ms if m["created_epoch"] is not None), key=lambda m: m["created_epoch"])
        out.append({"conv_id": conversations.conv_id(s["platform_session_id"], first, idx), "idx": idx,
                    "first_epoch": first, "last_epoch": last,
                    "start": timed[0]["created_at"] if timed else None,
                    "end": timed[-1]["created_at"] if timed else None,
                    "gap_before_s": (first - prev_last) if first is not None and prev_last is not None else None,
                    "rows": ms})
        if last is not None:
            prev_last = last
    return out


def conversation(conn, conv_id: str):
    """(session row, conversation dict) for a conv_id, or (None, None)."""
    cid = (conv_id or "").strip()
    prefix = cid.rsplit("-", 1)[0] if "-" in cid else ""
    if not prefix:
        return None, None
    for s in conn.execute("SELECT * FROM sessions WHERE substr(platform_session_id, 1, 12) = ? ORDER BY session_key",
                          (prefix,)).fetchall():
        for c in split(conn, s):
            if c["conv_id"] == cid:
                return s, c
    return None, None


def pack(blocks: list[str], max_chars: int) -> list[str]:
    """Greedy parts of at most max_chars, split between blocks; an oversize block splits by length (was stn.views.pack)."""
    parts, cur, size = [], [], 0
    for b in blocks:
        pieces = [b] if len(b) <= max_chars else [b[i:i + max_chars] for i in range(0, len(b), max_chars)]
        for piece in pieces:
            add = len(piece) + (2 if cur else 0)
            if cur and size + add > max_chars:
                parts.append("\n\n".join(cur))
                cur, size, add = [], 0, len(piece)
            cur.append(piece)
            size += add
    if cur:
        parts.append("\n\n".join(cur))
    return parts or [""]


def chaff_reason(r) -> str | None:
    return chaff.classify(r["role"], r["content_type"] or "", r["text"] or "", bool(r["has_artifact"]),
                          bool(r["on_main_path"]))


def _minutes(seconds):
    return None if seconds is None else round(seconds / 60, 1)


def get_thread(thread_id: str, max_messages: int | None = None, max_chars_per_message: int | None = None,
               conn=None) -> dict:
    """The session's said messages on the final path, in order; long threads keep 60% head and 40% tail."""
    max_messages = max(2, int(max_messages or config.THREAD_MAX_MESSAGES))
    per_msg = int(max_chars_per_message or config.THREAD_MESSAGE_CHARS)
    own = conn is None
    conn = conn or connect_ro()
    try:
        s = session(conn, thread_id)
        if s is None:
            return {"thread_id": thread_id, "error": "No thread with that id. Use an id from a search result."}
        rows = [r for r in _messages(conn, s["session_key"]) if r["on_main_path"] and r["channel"] == "said"]
    finally:
        if own:
            conn.close()
    total, omitted, omit_at = len(rows), 0, None
    if total > max_messages:
        head = int(max_messages * 0.6)
        omitted = total - max_messages
        rows, omit_at = rows[:head] + rows[-(max_messages - head):], head
    msgs = []
    for i, r in enumerate(rows):
        if i == omit_at:
            msgs.append({"role": "note", "text": f"[{omitted} messages omitted here]"})
        t = r["text"] or ""
        if len(t) > per_msg:
            t = t[:per_msg] + f"… [cut, {len(r['text'])} chars total]"
        msgs.append({"role": r["role"], "ts": r["created_at"] or "", "message_id": r["platform_message_id"],
                     "text": t})
    dates = [r["created_at"] for r in rows if r["created_at"]]
    return {"thread_id": s["platform_session_id"], "session_id": s["platform_session_id"],
            "title": s["title"] or "(untitled)", "platform": s["platform"],
            "date_start": (min(dates) if dates else s["created_at"] or "")[:10] or None,
            "date_end": (max(dates) if dates else s["updated_at"] or "")[:10] or None,
            "message_count": total, "omitted": omitted, "messages": msgs}


# --- sessions ------------------------------------------------------------------------

_STATS = ("SELECT s.*, st.first_at, st.last_at, COALESCE(st.n, 0) AS n_messages, COALESCE(st.chars, 0) AS chars, "
          "(SELECT COUNT(DISTINCT l.artifact_key) FROM artifact_links l WHERE l.session_key = s.session_key) "
          "AS n_artifacts FROM sessions s LEFT JOIN (SELECT session_key, MIN(created_at) AS first_at, "
          "MAX(created_at) AS last_at, COUNT(*) AS n, SUM(chars) AS chars FROM messages GROUP BY session_key) st "
          "ON st.session_key = s.session_key")


def list_sessions(title_contains=None, platform=None, date_from=None, date_to=None, min_chars=None,
                  has_artifacts=None, sort="newest", limit=20, conn=None) -> dict:
    own = conn is None
    conn = conn or connect_ro()
    try:
        limit = max(1, min(int(limit), 100))
        where, args = ["1=1"], []
        if title_contains:
            where.append("LOWER(title) LIKE ?"); args.append(f"%{title_contains.lower()}%")
        if platform:
            where.append("platform = ?"); args.append(_platform(platform))
        if date_from:
            where.append("COALESCE(last_at, updated_at) >= ?"); args.append(date_from)
        if date_to:
            where.append("COALESCE(first_at, created_at) <= ?")
            args.append(date_to + "~" if len(date_to) == 10 else date_to)
        if min_chars:
            where.append("chars >= ?"); args.append(int(min_chars))
        if has_artifacts is not None:
            where.append("n_artifacts > 0" if has_artifacts else "n_artifacts = 0")
        newest, oldest = "COALESCE(last_at, updated_at, created_at)", "COALESCE(first_at, created_at, updated_at)"
        order = {"newest": f"{newest} IS NULL, {newest} DESC", "oldest": f"{oldest} IS NULL, {oldest} ASC",
                 "biggest": "chars DESC", "largest": "chars DESC"}.get(sort, f"{newest} IS NULL, {newest} DESC")
        base = f"SELECT * FROM ({_STATS}) WHERE {' AND '.join(where)}"
        total = conn.execute(f"SELECT COUNT(*) FROM ({base})", args).fetchone()[0]
        rows = conn.execute(f"{base} ORDER BY {order}, platform_session_id LIMIT ?", args + [limit]).fetchall()
        return {"recipe": _gap()[0], "total": total, "returned": len(rows), "results": [{
            "session_id": r["platform_session_id"], "thread_id": r["platform_session_id"],
            "title": r["title"] or "(untitled)", "platform": r["platform"],
            "first": (r["first_at"] or r["created_at"] or "")[:10], "last": (r["last_at"] or r["updated_at"] or "")[:10],
            "date": (r["first_at"] or r["created_at"] or "")[:10] or None,
            "messages": r["n_messages"], "chars": r["chars"], "conversations": len(split(conn, r)),
            "artifacts": r["n_artifacts"]} for r in rows]}
    finally:
        if own:
            conn.close()


def _summaries(conn, session_key: int) -> list[sqlite3.Row]:
    """Current summary per source; model-written sources before the platform's own, then newest first."""
    return conn.execute(f"SELECT * FROM ({CURRENT_SQL}) WHERE session_key = ? "
                        "ORDER BY source = 'claude-export', generated_at DESC, summary_id", (session_key,)).fetchall()


# --- order 036: a snippet as plain text, for display only ---------------------------------------------------------

# ChatGPT writes its inline tools (image_group, cite, entity, ...) between private-use characters: U+E200 opens a block,
# U+E202 separates its name from its data, U+E201 closes it. A snippet cut mid-block has no close.
_PUA_BLOCK = re.compile("\ue200[^\ue201]*(?:\ue201|$)", re.S)
_PUA = re.compile("[\ue000-\uf8ff\U000f0000-\U0010ffff]")
_TOOL_START = re.compile(r"\b[a-z][a-z_]*_?[a-z]*\s*\{(?=\s*[\"\[{])")     # image_group{"query": [...]} and the like
_LINK = re.compile(r"!?\[([^\]\n]*)\]\([^)\n]*\)?")
_HEADING = re.compile(r"(^|\n)[ \t]*#{1,6}[ \t]+")
_QUOTE = re.compile(r"(^|\n)[ \t]*>[ \t]?")
_BULLET = re.compile(r"(^|\n)[ \t]*(?:[-*+]|\d+[.)])[ \t]+")
_RULE = re.compile(r"(^|\n)[ \t]*([-*_])(?:[ \t]*\2){2,}[ \t]*(?=\n|$)")
_EMPH = re.compile(r"(\*\*|__)(.+?)\1|(?<![\w*])\*(?!\s)([^*\n]+?)(?<!\s)\*(?![\w*])", re.S)


def _drop_tool_blocks(text: str) -> str:
    """Take out name{...} blocks with their (balanced) braces; a block cut off before its close goes to the end."""
    out, at = [], 0
    for m in _TOOL_START.finditer(text):
        if m.start() < at:
            continue
        out.append(text[at:m.start()])
        depth, i, in_str, esc = 0, m.end() - 1, False, False
        while i < len(text):
            ch = text[i]
            if in_str:
                esc, in_str = (False, in_str) if esc else (ch == "\\", ch != '"')
            elif ch == '"':
                in_str = True
            elif ch in "{[":
                depth += 1
            elif ch in "}]":
                depth -= 1
                if depth == 0:
                    break
            i += 1
        at = i + 1
    out.append(text[at:])
    return "".join(out)


def plain_snippet(text: str) -> str:
    """Order 036: a search snippet as plain text for a card. Markdown marks (headings, bold, links, bullets, code
    marks) are taken out, keeping their words; inline tool blocks such as image_group{...} and private-use characters
    are left out; spaces are tidied. Display only: harvest.db and the search results are not changed."""
    t = text or ""
    t = _PUA_BLOCK.sub(" ", t)
    t = _PUA.sub("", t)
    t = _drop_tool_blocks(t)
    t = _LINK.sub(lambda m: m.group(1), t)
    t = _RULE.sub(r"\1", t)
    t = _HEADING.sub(r"\1", t)
    t = _QUOTE.sub(r"\1", t)
    t = _BULLET.sub(r"\1", t)
    for _ in range(2):                                   # nested emphasis, e.g. ***word***
        t = _EMPH.sub(lambda m: m.group(2) if m.group(2) is not None else m.group(3), t)
    t = t.replace("`", "")
    t = re.sub(r"\*{2,}|_{2,}", "", t)                   # marks left unpaired where the snippet was cut
    t = re.sub(r"\s+", " ", t).strip()
    return t


def _one_line(text: str, n: int = 240) -> str:
    line = next((x.strip() for x in (text or "").splitlines() if x.strip()), "")
    return line if len(line) <= n else line[: n - 1].rstrip() + "…"


def get_session_map(session_id: str, conn=None) -> dict:
    own = conn is None
    conn = conn or connect_ro()
    try:
        s = session(conn, session_id)
        if s is None:
            return {"error": f"No session {session_id}."}
        convs = split(conn, s)
        links = conn.execute("SELECT l.message_key, l.artifact_key, a.kind FROM artifact_links l JOIN artifacts a "
                             "USING (artifact_key) WHERE l.session_key = ?", (s["session_key"],)).fetchall()
        kinds: dict[str, set] = {}
        for x in links:
            kinds.setdefault(x["kind"] or "other", set()).add(x["artifact_key"])
        summ = _summaries(conn, s["session_key"])
        all_rows = [r for c in convs for r in c["rows"]]
        out = {"recipe": _gap()[0], "session_id": s["platform_session_id"], "thread_id": s["platform_session_id"],
               "title": s["title"] or "(untitled)", "platform": s["platform"],
               "first": convs[0]["start"] if convs else s["created_at"],
               "last": convs[-1]["end"] if convs else s["updated_at"],
               "messages": len(all_rows), "chars": sum(r["chars"] or 0 for r in all_rows),
               "artifacts_by_kind": dict(sorted(((k, len(v)) for k, v in kinds.items()), key=lambda kv: -kv[1])),
               "export_summary": s["platform_summary"],
               "summary": _one_line(summ[0]["text"]) if summ else None,
               "summary_source": summ[0]["source"] if summ else None,
               "conversations": []}
        for c in convs:
            keys = {r["message_key"] for r in c["rows"]}
            out["conversations"].append({
                "conv_id": c["conv_id"], "n": c["idx"] + 1, "start": c["start"], "end": c["end"],
                "minutes": _minutes(c["last_epoch"] - c["first_epoch"]) if c["last_epoch"] is not None else None,
                "silence_before_minutes": _minutes(c["gap_before_s"]), "messages": len(c["rows"]),
                "from_you": sum(r["role"] == "user" for r in c["rows"]),
                "from_assistant": sum(r["role"] != "user" for r in c["rows"]),
                "chars": sum(r["chars"] or 0 for r in c["rows"]),
                "artifacts": len({x["artifact_key"] for x in links if x["message_key"] in keys})})
        if not all_rows:
            out["note"] = "This session has no messages: the export holds it empty, so there is nothing to open."
        return out
    finally:
        if own:
            conn.close()


def get_session_summary(session_id: str, conn=None) -> dict:
    own = conn is None
    conn = conn or connect_ro()
    try:
        s = session(conn, session_id)
        if s is None:
            return {"error": f"No session {session_id}."}
        out = {"session_id": s["platform_session_id"], "thread_id": s["platform_session_id"],
               "title": s["title"] or "(untitled)", "platform": s["platform"], "summaries": []}
        for r in _summaries(conn, s["session_key"]):
            topics = conn.execute("SELECT * FROM summary_topics WHERE summary_id = ? ORDER BY topic_id",
                                  (r["summary_id"],)).fetchall()
            mids: dict[str, list[str]] = {}
            for t, m in conn.execute(
                    "SELECT tm.topic_id, m.platform_message_id FROM summary_topic_messages tm JOIN summary_topics t "
                    "USING (topic_id) JOIN messages m USING (message_key) WHERE t.summary_id = ? "
                    "ORDER BY tm.topic_id, m.seq IS NULL, m.seq, m.message_key", (r["summary_id"],)):
                mids.setdefault(t, []).append(m)
            nodes = {t["topic_id"]: {"title": t["title"], "text": t["text"], "message_ids": mids.get(t["topic_id"], []),
                                     "subtopics": []} for t in topics}
            roots = []
            for t in sorted(topics, key=lambda t: (t["parent_topic_id"] or "", t["ordinal"])):
                (nodes[t["parent_topic_id"]]["subtopics"] if t["parent_topic_id"] in nodes else roots).append(
                    nodes[t["topic_id"]])
            out["summaries"].append({"summary_id": r["summary_id"], "source": r["source"], "recipe": r["recipe"],
                                     "generated_at": r["generated_at"], "text": r["text"], "topics": roots})
        if not out["summaries"]:
            out["note"] = "This session has no summary yet."
        return out
    finally:
        if own:
            conn.close()


# --- reading a conversation ---------------------------------------------------------------

def _direction(origin: str, role: str | None) -> str:
    if origin == "uploaded" or (origin not in ("library", "project_file") and role == "user"):
        return "uploaded"
    return "library" if origin in ("library", "project_file") else "produced"


def _artifact_lines(conn, keys: list[int]) -> dict[int, list[str]]:
    out: dict[int, list[str]] = {}
    if not keys:
        return out
    seen = set()
    for r in conn.execute(
            f"SELECT l.message_key, a.artifact_key, a.kind, a.origin, a.name, m.role FROM artifact_links l "
            f"JOIN artifacts a USING (artifact_key) JOIN messages m USING (message_key) "
            f"WHERE l.message_key IN ({','.join('?' * len(keys))}) ORDER BY l.message_key, a.artifact_key", keys):
        if (r["message_key"], r["artifact_key"]) in seen:
            continue
        seen.add((r["message_key"], r["artifact_key"]))
        what = r["name"] or ("an image" if r["kind"] == "image" else "a file")
        out.setdefault(r["message_key"], []).append(f"[{r['kind'] or 'file'} {_direction(r['origin'], r['role'])}: {what}]")
    return out


def render(conn, rows, view: str, with_ids: bool = False) -> tuple[list[str], dict]:
    arts = _artifact_lines(conn, [r["message_key"] for r in rows])
    blocks, hidden, shown, chars_shown = [], {}, 0, 0
    for r in rows:
        why = chaff_reason(r) if view == "clean" else None
        if why:
            hidden[why] = hidden.get(why, 0) + 1
            continue
        stamp = (r["created_at"] or "")[:16].replace("T", " ")
        head = LABEL.get(r["role"], r["role"] or "?") + (f" {r['platform_message_id']}" if with_ids else "") \
            + (f" · {stamp} UTC" if stamp else "")
        block = f"{head}:\n{(r['text'] or '').strip() or '(no text)'}"
        if arts.get(r["message_key"]):
            block += "\n" + "\n".join(arts[r["message_key"]])
        blocks.append(block)
        chars_shown += r["chars"] or 0
        shown += 1
    return blocks, {"messages_total": len(rows), "messages_shown": shown, "messages_hidden": hidden,
                    "chars_raw": sum(r["chars"] or 0 for r in rows), "chars_shown": chars_shown}


def _header(s, c) -> str:
    return (f"Session: {s['title'] or '(untitled)'} ({s['platform']}), session id {s['platform_session_id']}\n"
            f"Conversation {c['conv_id']}: {c['start']} to {c['end']} UTC, {len(c['rows'])} messages")


def open_conversation(conv_id: str, view: str = "clean", part: int = 1, max_chars: int = 20000,
                      with_ids: bool = False, conn=None) -> dict:
    if view not in ("clean", "raw"):
        return {"error": "view must be one of clean, raw."}
    own = conn is None
    conn = conn or connect_ro()
    try:
        s, c = conversation(conn, conv_id)
        if c is None:
            return {"error": f"No conversation {conv_id}. Use a conv_id from get_session_map."}
        blocks, stats = render(conn, c["rows"], view, with_ids)
        parts = pack(blocks, max(1000, int(max_chars)))
        part = max(1, int(part))
        if part > len(parts):
            return {"error": f"Part {part} doesn't exist; there are {len(parts)}."}
        return {"conv_id": c["conv_id"], "session_id": s["platform_session_id"], "thread_id": s["platform_session_id"],
                "session_title": s["title"], "platform": s["platform"], "start": c["start"], "end": c["end"],
                "view": view, "recipe": _gap()[0], "chaff_recipe": CLEAN_RECIPE if view == "clean" else None,
                "part": part, "parts": len(parts), **stats, "chars_returned": len(parts[part - 1]),
                "text": parts[part - 1], "more": part < len(parts)}
    finally:
        if own:
            conn.close()


# --- artifacts ---------------------------------------------------------------------------

_ARTS = ("SELECT a.artifact_key, a.kind, a.origin, a.name, a.status, a.size, a.mime, a.created_at, "
         "a.text_content IS NOT NULL AS has_text, a.project_key, l.session_key, s.platform_session_id, s.title, "
         "COALESCE(s.platform, a.platform) AS platform, m.platform_message_id, m.role, "
         "COALESCE(m.created_at, a.created_at) AS date, "
         "(SELECT COUNT(*) FROM artifact_links x WHERE x.artifact_key = a.artifact_key) AS n_refs "
         "FROM artifacts a LEFT JOIN artifact_links l ON l.rowid = (SELECT y.rowid FROM artifact_links y "
         "WHERE y.artifact_key = a.artifact_key ORDER BY y.message_key, y.link_kind LIMIT 1) "
         "LEFT JOIN sessions s ON s.session_key = l.session_key LEFT JOIN messages m ON m.message_key = l.message_key")


def _art(r) -> dict:
    return {"artifact_id": r["artifact_key"], "kind": r["kind"], "name": r["name"],
            "direction": _direction(r["origin"], r["role"]), "origin": r["origin"],
            "date": (r["date"] or "")[:10] or None, "session_id": r["platform_session_id"],
            "session_title": r["title"], "platform": r["platform"], "message_id": r["platform_message_id"],
            "size": r["size"], "mentions": r["n_refs"], "status": r["status"],
            "file_text_available": bool(r["has_text"]), "file_on_disk": r["status"] == "present",
            "project_file": r["origin"] == "project_file"}


def find_artifacts(kind=None, name_contains=None, session_id=None, direction=None, date_from=None, date_to=None,
                   limit=20, conn=None) -> dict:
    own = conn is None
    conn = conn or connect_ro()
    try:
        limit = max(1, min(int(limit), 100))
        where, args = ["1=1"], []
        if kind:
            where.append("kind = ?"); args.append(kind)
        if name_contains:
            where.append("LOWER(COALESCE(name, '')) LIKE ?"); args.append(f"%{name_contains.lower()}%")
        if session_id:
            s = session(conn, session_id)
            if s is None:
                return {"error": f"No session {session_id}."}
            where.append("EXISTS (SELECT 1 FROM artifact_links z WHERE z.artifact_key = q.artifact_key "
                         "AND z.session_key = ?)"); args.append(s["session_key"])
        if date_from:
            where.append("date >= ?"); args.append(date_from)
        if date_to:
            where.append("date <= ?"); args.append(date_to + "~" if len(date_to) == 10 else date_to)
        rows = [r for r in conn.execute(f"SELECT * FROM ({_ARTS}) q WHERE {' AND '.join(where)} "
                                        "ORDER BY date IS NULL, date DESC, artifact_key DESC", args)
                if not direction or _direction(r["origin"], r["role"]) == direction]
        return {"total": len(rows), "returned": min(limit, len(rows)), "results": [_art(r) for r in rows[:limit]]}
    finally:
        if own:
            conn.close()


def get_artifact(artifact_id: int, max_chars: int = 4000, conn=None) -> dict:
    own = conn is None
    conn = conn or connect_ro()
    try:
        r = conn.execute(f"SELECT * FROM ({_ARTS}) WHERE artifact_key = ?", (int(artifact_id),)).fetchone()
        if r is None:
            return {"error": f"No artifact {artifact_id}."}
        text = conn.execute("SELECT text_content FROM artifacts WHERE artifact_key = ?",
                            (r["artifact_key"],)).fetchone()[0] or ""
        refs = conn.execute("SELECT s.platform_session_id, m.platform_message_id, l.link_kind FROM artifact_links l "
                            "JOIN sessions s USING (session_key) JOIN messages m USING (message_key) "
                            "WHERE l.artifact_key = ? ORDER BY l.message_key, l.link_kind, l.ordinal",
                            (r["artifact_key"],)).fetchall()
        out = _art(r)
        out.update({"mime": r["mime"], "date": r["date"],
                    "links": [{"session_id": x[0], "message_id": x[1], "link": x[2]} for x in refs],
                    "file_text": text[:max_chars] if text else None, "file_text_chars": len(text),
                    "file_text_truncated": len(text) > max_chars,
                    "note": None if text or r["status"] == "present" else
                    "The export holds no copy of this file's contents; only that it existed."})
        return out
    finally:
        if own:
            conn.close()


# --- delivery -------------------------------------------------------------------------------

def deliver(conversation_ids=None, session_id=None, mode="clean", include_artifacts=True, max_chars=40000,
            with_ids=False, conn=None) -> dict:
    if mode not in ("clean", "full"):
        return {"error": "mode must be one of clean, full."}
    own = conn is None
    conn = conn or connect_ro()
    try:
        ids = list(conversation_ids or [])
        if session_id:
            s = session(conn, session_id)
            if s is None:
                return {"error": f"No session {session_id}."}
            ids += [c["conv_id"] for c in split(conn, s)]
        ids = list(dict.fromkeys(ids))[:50]
        if not ids:
            if session_id:
                return {"mode": mode, "delivered": [], "left_out": [], "artifacts": [], "chars": 0, "text": "",
                        "notes": [f"Session {session_id} has no messages, so there is nothing to deliver."]}
            return {"error": "Give conversation_ids or a session_id."}
        view = "clean" if mode == "clean" else "raw"
        budget = max(2000, int(max_chars))
        delivered, left_out, texts, notes, artifacts, used, seen = [], [], [], [], [], 0, set()
        for cid in ids:
            s, c = conversation(conn, cid)
            if c is None:
                left_out.append({"conv_id": cid, "reason": "not found"})
                continue
            blocks, stats = render(conn, c["rows"], view, with_ids)
            head, body = _header(s, c), "\n\n".join(blocks)
            truncated = None
            if used + len(head) + len(body) + 4 > budget:
                if delivered:
                    left_out.append({"conv_id": cid, "reason": "size limit", "chars": len(body),
                                     "session_title": s["title"], "start": c["start"]})
                    continue
                kept, room = [], budget - len(head) - 4
                for b in blocks:
                    if sum(len(x) + 2 for x in kept) + len(b) > room:
                        break
                    kept.append(b)
                truncated = {"messages_shown": len(kept), "messages_available": len(blocks)}
                body = "\n\n".join(kept)
            used += len(head) + len(body) + 4
            texts.append(head + "\n\n" + body)
            delivered.append({"conv_id": cid, "session_id": s["platform_session_id"], "session_title": s["title"],
                              "platform": s["platform"], "start": c["start"], "end": c["end"],
                              "messages_shown": stats["messages_shown"], "messages_hidden": stats["messages_hidden"],
                              "chars_raw": stats["chars_raw"], "chars_delivered": len(body), "truncated": truncated})
            if include_artifacts and c["rows"]:
                keys = [r["message_key"] for r in c["rows"]]
                for a in conn.execute(
                        f"SELECT DISTINCT a.artifact_key, a.kind, a.origin, a.name, m.role, m.platform_message_id "
                        f"FROM artifact_links l JOIN artifacts a USING (artifact_key) JOIN messages m "
                        f"USING (message_key) WHERE l.message_key IN ({','.join('?' * len(keys))}) "
                        f"ORDER BY l.message_key, a.artifact_key", keys):
                    if a["artifact_key"] in seen:
                        continue
                    seen.add(a["artifact_key"])
                    artifacts.append({"artifact_id": a["artifact_key"], "kind": a["kind"], "name": a["name"],
                                      "direction": _direction(a["origin"], a["role"]), "conv_id": cid,
                                      "message_id": a["platform_message_id"]})
        if any(d["truncated"] for d in delivered):
            notes.append("The first conversation was cut at a message boundary to fit max_chars; "
                         "use open_conversation to read it in parts.")
        if left_out:
            notes.append("Some conversations were left out; see left_out.")
        return {"mode": mode, "recipe": _gap()[0], "chaff_recipe": CLEAN_RECIPE if mode == "clean" else None,
                "delivered": delivered, "left_out": left_out, "artifacts": artifacts, "chars": used,
                "notes": notes, "text": "\n\n---\n\n".join(texts)}
    finally:
        if own:
            conn.close()


# --- the tool result cap (order 016) ------------------------------------------------------

NOTE_ROOM = 600   # characters kept free for the note that says what was left out


def _path(parts) -> str:
    out = ""
    for p in parts:
        out += f"[{p}]" if isinstance(p, int) else (f".{p}" if out else str(p))
    return out or "(result)"


def _spots(x, parts=()):
    """(container, key, path) for every list with more than one item and every string over 200 chars."""
    items = x.items() if isinstance(x, dict) else enumerate(x) if isinstance(x, list) else ()
    for k, v in items:
        if (isinstance(v, list) and len(v) > 1) or (isinstance(v, str) and len(v) > 200):
            yield x, k, parts + (k,)
        if isinstance(v, (dict, list)):
            yield from _spots(v, parts + (k,))


def fit(obj, cap: int, more: str = "") -> tuple[str, bool]:
    """JSON text of `obj` in at most `cap` characters, always whole JSON (never cut mid-way).

    When it is too long, the biggest list loses items from its end, or the biggest text is shortened, until it fits;
    a top-level "cut" says what was left out and `more` says how to get the rest. Returns (text, was_cut)."""
    text = json.dumps(obj, ensure_ascii=False)
    if len(text) <= cap:
        return text, False
    obj = copy.deepcopy(obj) if isinstance(obj, dict) else {"results": copy.deepcopy(obj)}
    target = max(200, cap - min(NOTE_ROOM, cap // 3))
    lists: dict[str, list[int]] = {}
    texts: dict[str, int] = {}
    for _ in range(500):
        size = len(json.dumps(obj, ensure_ascii=False))
        if size <= target:
            break
        spots = list(_spots(obj))
        if not spots:
            break
        box, key, parts = max(spots, key=lambda s: len(json.dumps(s[0][s[1]], ensure_ascii=False)))
        val, excess, name = box[key], size - target, _path(parts)
        if isinstance(val, list):
            each = max(1, len(json.dumps(val, ensure_ascii=False)) // len(val))
            drop = min(len(val) - 1, max(1, -(-excess // each)))
            lists.setdefault(name, [len(val), 0])[1] = len(val) - drop
            box[key] = val[: len(val) - drop]
        else:
            jl = len(json.dumps(val, ensure_ascii=False))     # escapes make the JSON longer than the text
            keep = max(100, int(len(val) * (jl - excess) / jl) - 60)
            texts.setdefault(name, len(val))
            box[key] = val[:keep] + f"… [cut, {len(val)} chars before trimming]"
    note = {"note": f"This result was trimmed to fit {cap} characters; it is still whole JSON."}
    if lists:
        note["lists"] = {k: f"kept the first {v[1]} of {v[0]}" for k, v in lists.items()}
    if texts:
        note["texts_shortened"] = sorted(texts)
    note["to_get_more"] = more or "Ask for fewer results, or a smaller part, and page on."
    obj["cut"] = note
    text = json.dumps(obj, ensure_ascii=False)
    if len(text) > cap:   # nothing left to trim (a cap far too small): say so, as JSON
        text = json.dumps({"error": f"This result is too big for the {cap}-character cap even after trimming.",
                           "cut": {"to_get_more": note["to_get_more"]}}, ensure_ascii=False)[:cap]
    return text, True


# --- result actions (order 019): free, read-only, no model ----------------------------------------------------------

HARNESS_LABEL = "harness"


def who(role, channel, kind=None) -> str | None:
    """Who said a message, for display. Order 033: a Claude Code session's harness turn (role system, channel
    context) is labelled harness, so it is never read as Todd's words. Every other message keeps its role."""
    if kind == "code_session" and role == "system" and channel == "context":
        return HARNESS_LABEL
    return role


def matched_messages(session_id: str, message_ids, conn=None) -> dict:
    """The matched messages exactly as harvest.db holds them, each with its message id. Nothing rewritten.

    ChatGPT repeats message ids across sessions, so ids are looked up inside the one session."""
    own = conn is None
    conn = conn or connect_ro()
    try:
        s = session(conn, session_id)
        if s is None:
            return {"error": f"No session {session_id}."}
        ids = list(dict.fromkeys(str(m) for m in (message_ids or []) if m))
        rows = {}
        if ids:
            for r in conn.execute(
                    f"SELECT platform_message_id, role, channel, content_type, created_at, seq, on_main_path, text "
                    f"FROM messages WHERE session_key = ? AND platform_message_id IN ({','.join('?' * len(ids))}) "
                    f"ORDER BY seq IS NULL, seq, message_key", [s["session_key"]] + ids):
                rows.setdefault(r["platform_message_id"], r)
        found = [{"message_id": r["platform_message_id"], "role": r["role"], "channel": r["channel"],
                  "who": who(r["role"], r["channel"], s["kind"]),
                  "content_type": r["content_type"], "created_at": r["created_at"], "seq": r["seq"],
                  "on_main_path": bool(r["on_main_path"]), "text": r["text"]} for r in rows.values()]
        return {"session_id": s["platform_session_id"], "title": s["title"] or "(untitled)", "platform": s["platform"],
                "asked": ids, "messages": found, "not_found": [m for m in ids if m not in rows]}
    finally:
        if own:
            conn.close()


def session_origin(session_id: str, conn=None) -> dict | None:
    """Order 029: where a session came from, from the library's own records: {session_id, title, platform, kind}.
    None when the library holds no such session. Never read from a model's text."""
    own = conn is None
    conn = conn or connect_ro()
    try:
        s = session(conn, session_id)
        if s is None:
            return None
        return {"session_id": s["platform_session_id"], "title": s["title"] or "(untitled)",
                "platform": _platform(s["platform"]), "kind": s["kind"] or "chat",
                "date": (s["created_at"] or "")[:10] or None}           # order 036: the Sources list names it
    finally:
        if own:
            conn.close()


def session_messages(session_id: str, page: int = 1, per_page: int = 200, conn=None) -> dict:
    """Order 029: every message of one session exactly as harvest.db holds it, in order, a page at a time. Nothing
    rewritten and nothing left out (chaff included, off-path messages included and marked)."""
    own = conn is None
    conn = conn or connect_ro()
    try:
        s = session(conn, session_id)
        if s is None:
            return {"error": f"No session {session_id}."}
        per_page = max(1, int(per_page))
        total = conn.execute("SELECT COUNT(*) FROM messages WHERE session_key = ?", (s["session_key"],)).fetchone()[0]
        pages = max(1, -(-total // per_page))
        page = max(1, int(page))
        if page > pages:
            return {"error": f"Page {page} doesn't exist; there are {pages}."}
        rows = conn.execute(
            "SELECT platform_message_id, role, channel, content_type, created_at, seq, on_main_path, text "
            "FROM messages WHERE session_key = ? ORDER BY seq IS NULL, seq, message_key LIMIT ? OFFSET ?",
            (s["session_key"], per_page, (page - 1) * per_page)).fetchall()
        found = [{"message_id": r["platform_message_id"], "role": r["role"], "channel": r["channel"],
                  "who": who(r["role"], r["channel"], s["kind"]),
                  "content_type": r["content_type"], "created_at": r["created_at"], "seq": r["seq"],
                  "on_main_path": bool(r["on_main_path"]), "text": r["text"]} for r in rows]
        return {"session_id": s["platform_session_id"], "title": s["title"] or "(untitled)",
                "platform": _platform(s["platform"]), "kind": s["kind"] or "chat", "messages": found,
                "total": total, "page": page, "pages": pages}
    finally:
        if own:
            conn.close()


NO_LIMIT = 10 ** 12   # deliver's budget for a bundle: everything fits, so nothing is cut or left out


def bundle(session_id: str, message_ids=None, mode: str = "clean", page: int = 1, page_chars: int = 20000,
           conn=None) -> dict:
    """One result's bundle: the conversation(s) behind the hit plus their linked artifacts, through `deliver`.

    The conversations are the ones holding the matched messages; a hit that names no message found in the session
    (a summary match, say) takes every conversation of the session, and `basis` says which. Nothing is dropped:
    deliver is asked for everything, and the text is cut into pages of at most `page_chars` between blocks."""
    if mode not in ("clean", "full"):
        return {"error": "mode must be one of clean, full."}
    own = conn is None
    conn = conn or connect_ro()
    try:
        s = session(conn, session_id)
        if s is None:
            return {"error": f"No session {session_id}."}
        convs = split(conn, s)
        wanted = {str(m) for m in (message_ids or []) if m}
        ids = [c["conv_id"] for c in convs if wanted & {r["platform_message_id"] for r in c["rows"]}]
        basis = "conversations holding the matched messages"
        if not ids:
            ids = [c["conv_id"] for c in convs]
            basis = "every conversation of the session (the hit names no message found in it)"
        if not ids:
            return {"session_id": s["platform_session_id"], "mode": mode, "basis": basis, "conversations": [],
                    "artifacts": [], "page": 1, "pages": 1, "text": "",
                    "notes": ["This session has no messages, so there is nothing to bundle."]}
        d = deliver(conversation_ids=ids, mode=mode, include_artifacts=True, max_chars=NO_LIMIT, with_ids=True,
                    conn=conn)
        if d.get("error"):
            return d
        shown = [r["platform_message_id"] for c in convs if c["conv_id"] in ids for r in c["rows"]
                 if mode == "full" or chaff_reason(r) is None]
        parts = pack(d["text"].split("\n\n"), max(1000, int(page_chars)))
        page = max(1, int(page))
        if page > len(parts):
            return {"error": f"Page {page} doesn't exist; there are {len(parts)}."}
        return {"session_id": s["platform_session_id"], "title": s["title"] or "(untitled)", "platform": s["platform"],
                "mode": mode, "basis": basis, "conversations": d["delivered"], "left_out": d["left_out"],
                "message_ids": shown,
                "artifacts": d["artifacts"], "chars": d["chars"], "page": page, "pages": len(parts),
                "text": parts[page - 1], "notes": d["notes"]}
    finally:
        if own:
            conn.close()


def session_files(session_id: str, store_root: Path | None = None, conn=None) -> dict:
    """Every artifact linked to the session, each marked held (its bytes are in the file store) or not held."""
    from harvest_db import files
    own = conn is None
    conn = conn or connect_ro()
    try:
        s = session(conn, session_id)
        if s is None:
            return {"error": f"No session {session_id}."}
        out = []
        for r in conn.execute(
                "SELECT a.artifact_key, a.kind, a.origin, a.name, a.size, a.status, a.sha256, "
                "a.text_content IS NOT NULL AS has_text, MIN(m.platform_message_id) AS message_id, MIN(m.role) AS role FROM artifact_links l "
                "JOIN artifacts a USING (artifact_key) JOIN messages m USING (message_key) WHERE l.session_key = ? "
                "GROUP BY a.artifact_key ORDER BY MIN(m.seq IS NULL), MIN(m.seq), a.artifact_key",
                (s["session_key"],)):
            held = bool(r["sha256"]) and files.blob_path(r["sha256"], store_root).is_file()
            out.append({"artifact_id": r["artifact_key"], "kind": r["kind"], "name": r["name"], "size": r["size"],
                        "direction": _direction(r["origin"], r["role"]), "status": r["status"],
                        "message_id": r["message_id"], "held": held,
                        "text": not held and bool(r["has_text"])})   # order 035: text-only files download too
        return {"session_id": s["platform_session_id"], "title": s["title"] or "(untitled)", "platform": s["platform"],
                "kind": s["kind"], "files": out}
    finally:
        if own:
            conn.close()


def held_file(artifact_id, store_root: Path | None = None, conn=None) -> dict:
    """Where an artifact's bytes are, found only by the sha256 the database stores for it. `path` is None when the
    store does not hold them."""
    import re as _re

    from harvest_db import files
    own = conn is None
    conn = conn or connect_ro()
    try:
        try:
            key = int(artifact_id)
        except (TypeError, ValueError):
            return {"error": "No such file."}
        r = conn.execute("SELECT artifact_key, name, sha256, text_content FROM artifacts WHERE artifact_key = ?",
                         (key,)).fetchone()
        if r is None:
            return {"error": "No such file."}
        sha = r["sha256"] or ""
        path = files.blob_path(sha, store_root) if _re.fullmatch(r"[0-9a-f]{64}", sha) else None
        path = path if path is not None and path.is_file() else None
        # Order 035: a file the export holds only as text (Claude's create_file, project docs) is served from that
        # text, read from harvest.db as it is. Only when the store has no bytes for it.
        return {"artifact_id": key, "name": r["name"], "sha256": sha or None, "path": path,
                "text": r["text_content"] if path is None and r["text_content"] is not None else None}
    finally:
        if own:
            conn.close()


# --- finding artifacts (order 035): free, read-only, no model call -------------------------------------------------
# The page's Artifacts sheet: every artifact as a scrollable list, newest first, and a search over them by name and by
# what the chat around them was about. Choices open for Todd: ARTIFACT_PAGE (rows per load) and ARTIFACT_CHATS (how
# many chats a search's chat match looks in) are the builder's simplest picks, not his.

ARTIFACT_PAGE = 100
ARTIFACT_CHATS = 50
NOT_HELD = {"missing": "The export says this file existed but did not include it.",
            "path_only": "The export gives only where this file was, not the file.",
            "text_only": "The export holds no copy of this file's contents.",
            "present": "The file store does not have this file's bytes."}


def _artifact_row(conn, r, store_root=None, session_key=None) -> dict:
    """One artifact as the page shows it. With session_key, its link is the one into that chat (a chat match)."""
    from harvest_db import files
    out = _art(r)
    sha = r["sha256"] or ""
    held = bool(sha) and files.blob_path(sha, store_root).is_file()
    sid, mid, title, platform = r["platform_session_id"], r["platform_message_id"], r["title"], r["platform"]
    if session_key is not None and session_key != r["session_key"]:
        x = conn.execute("SELECT s.platform_session_id, s.title, s.platform, m.platform_message_id, m.role "
                         "FROM artifact_links l JOIN sessions s USING (session_key) JOIN messages m USING (message_key) "
                         "WHERE l.artifact_key = ? AND l.session_key = ? ORDER BY m.seq IS NULL, m.seq LIMIT 1",
                         (r["artifact_key"], session_key)).fetchone()
        if x is not None:
            sid, mid, title, platform = x["platform_session_id"], x["platform_message_id"], x["title"], x["platform"]
            out["direction"] = _direction(r["origin"], x["role"])
    out.update({"session_id": sid, "message_id": mid, "session_title": (title or "(untitled)") if sid else None,
                "platform": platform,
                "held": "file" if held else ("text" if r["has_text"] else None),
                "href": f"/api/file/{r['artifact_key']}" if held or r["has_text"] else None,
                "open": bool(r["has_text"]),
                "source": (f"/source/{quote(sid, safe='')}" + (f"?m={quote(mid, safe='')}" if mid else ""))
                if sid else None,
                "not_held": None if held or r["has_text"] else NOT_HELD.get(r["status"], NOT_HELD["present"])})
    return out


_ART_ROWS = f"SELECT q.*, a.sha256 FROM ({_ARTS}) q JOIN artifacts a USING (artifact_key)"
_NEWEST = "ORDER BY q.date IS NULL, q.date DESC, q.artifact_key DESC"


def list_artifacts(query: str | None = None, offset: int = 0, limit: int = ARTIFACT_PAGE, store_root=None,
                   conn=None, emb=None, mode: str = "both") -> dict:
    """Every artifact, newest first, a page at a time; or, with a query, the artifacts that match it.

    A query matches an artifact's name (every word of the query in the name) and the chats around it: the library's
    own search (meaning and keyword, the same as the page's) picks the chats that match, and each one's artifacts
    follow, those on the matched messages first. Name matches come first, then chat matches in search order. Each
    result says what it matched by. Free: local vectors, no model call."""
    from harvest_db import search as hsearch
    own = conn is None
    conn = conn or connect_ro()
    try:
        offset = max(0, int(offset or 0))
        limit = max(1, min(int(limit or ARTIFACT_PAGE), 500))
        total_all = conn.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0]
        q = (query or "").strip()
        if not q:
            rows = conn.execute(f"{_ART_ROWS} {_NEWEST} LIMIT ? OFFSET ?", (limit, offset)).fetchall()
            res = [_artifact_row(conn, r, store_root) for r in rows]
            return {"query": "", "total": total_all, "library_total": total_all, "offset": offset,
                    "returned": len(res), "more": offset + len(res) < total_all, "results": res, "notes": []}
        notes = []
        found: dict[int, dict] = {}       # artifact_key -> {"by": [...], "session_key": ...}
        order: list[int] = []
        words = re.findall(r"[^\W_]+", q.lower())
        if words:
            where = " AND ".join("LOWER(COALESCE(q.name, '')) LIKE ?" for _ in words)
            for r in conn.execute(f"{_ART_ROWS} WHERE {where} {_NEWEST}", [f"%{w}%" for w in words]):
                found[r["artifact_key"]] = {"by": ["name"], "session_key": None}
                order.append(r["artifact_key"])
        rec = recipe()
        try:
            hits = hsearch.search(conn, rec, q, n=ARTIFACT_CHATS, mode=mode,
                                  emb=(emb or embedder(rec)) if mode != "keyword" else None)
        except Exception as e:        # the local model would not load: words still work
            hits = hsearch.search(conn, rec, q, n=ARTIFACT_CHATS, mode="keyword")
            notes.append(f"Chats were matched by their words only: the meaning search could not run ({e}).")
        for h in hits:
            s = session(conn, h["session_id"])
            if s is None:
                continue
            ids = h.get("message_ids") or []
            near = ",".join("?" * len(ids))
            for r in conn.execute(
                    "SELECT l.artifact_key, MAX(" + (f"m.platform_message_id IN ({near})" if ids else "0") + ") AS near, "
                    "MIN(m.seq) AS seq FROM artifact_links l JOIN messages m USING (message_key) "
                    "WHERE l.session_key = ? GROUP BY l.artifact_key ORDER BY near DESC, seq IS NULL, seq, l.artifact_key",
                    [*ids, s["session_key"]]):
                k = r["artifact_key"]
                if k in found:
                    if "chat" not in found[k]["by"]:
                        found[k]["by"].append("chat")
                        found[k]["session_key"] = found[k]["session_key"] or s["session_key"]
                    continue
                found[k] = {"by": ["chat"], "session_key": s["session_key"]}
                order.append(k)
        page = order[offset:offset + limit]
        rows = {r["artifact_key"]: r for r in conn.execute(
            f"{_ART_ROWS} WHERE q.artifact_key IN ({','.join('?' * len(page))})", page)} if page else {}
        res = []
        for k in page:
            x = _artifact_row(conn, rows[k], store_root, found[k]["session_key"])
            x["matched_by"] = found[k]["by"]
            res.append(x)
        return {"query": q, "total": len(order), "library_total": total_all, "offset": offset, "returned": len(res),
                "more": offset + len(res) < len(order), "results": res, "notes": notes}
    finally:
        if own:
            conn.close()


def artifact_text(artifact_id, conn=None) -> dict:
    """The text the export holds for one artifact, whole, as harvest.db has it. For the page's Open."""
    own = conn is None
    conn = conn or connect_ro()
    try:
        try:
            key = int(artifact_id)
        except (TypeError, ValueError):
            return {"error": "No such file."}
        r = conn.execute("SELECT artifact_key, name, kind, text_content FROM artifacts WHERE artifact_key = ?",
                         (key,)).fetchone()
        if r is None:
            return {"error": "No such file."}
        if r["text_content"] is None:
            return {"error": "The library holds no text for this file."}
        return {"artifact_id": key, "name": r["name"], "kind": r["kind"], "text": r["text_content"],
                "chars": len(r["text_content"])}
    finally:
        if own:
            conn.close()


# --- research over the whole library (order 028): free, read-only, no model -------------------------------------------
# The research loop (harness/research.py) and the MCP tools list_all_sessions, rank_sessions_by_meaning,
# read_session_words and list_summaries read through these, so the loop and any MCP client see the same text.

WHO = {"user": "Todd", "assistant": "Assistant"}   # who said it, from the message's role in harvest.db
RESEARCH_ROLES = ("user", "assistant")             # his words and the assistant's; system and tool messages are not read
RESEARCH_CHANNEL = "said"                          # the conversation itself: not thinking, context or tool output


def research_sizes(conn) -> list[dict]:
    """Every session with the size of what research reads in it: his and the assistant's said messages (before the
    clean rules; the clean view is a little smaller). Oldest first. Free; reads harvest.db only."""
    rows = conn.execute(
        "SELECT s.session_key, s.platform_session_id, s.title, s.platform, s.kind, "
        "MIN(m.created_at) AS first_at, MAX(m.created_at) AS last_at, COUNT(m.message_key) AS n, "
        "COALESCE(SUM(LENGTH(m.text)), 0) AS chars, "
        "EXISTS (SELECT 1 FROM session_summaries x WHERE x.session_key = s.session_key) AS has_summary "
        "FROM sessions s LEFT JOIN messages m ON m.session_key = s.session_key AND m.role IN (?, ?) "
        "AND m.channel = ? GROUP BY s.session_key "
        "ORDER BY COALESCE(MIN(m.created_at), s.created_at) IS NULL, COALESCE(MIN(m.created_at), s.created_at), "
        "s.session_key", (*RESEARCH_ROLES, RESEARCH_CHANNEL)).fetchall()
    return [{"session_key": r["session_key"], "session_id": r["platform_session_id"],
             "title": r["title"] or "(untitled)", "platform": r["platform"], "kind": r["kind"],
             "first": (r["first_at"] or "")[:10] or None, "last": (r["last_at"] or "")[:10] or None,
             "messages": r["n"], "chars": r["chars"], "has_summary": bool(r["has_summary"])} for r in rows]


def list_all_sessions(part: int = 1, per_part: int = 40, conn=None) -> dict:
    """Every session in the library, a part at a time, with what research would read in it."""
    own = conn is None
    conn = conn or connect_ro()
    try:
        rows = research_sizes(conn)
    finally:
        if own:
            conn.close()
    per_part = max(1, min(int(per_part), 100))
    parts = max(1, -(-len(rows) // per_part))
    part = max(1, int(part))
    if part > parts:
        return {"error": f"Part {part} doesn't exist; there are {parts}."}
    chunk = rows[(part - 1) * per_part: part * per_part]
    for r in chunk:
        r.pop("session_key", None)
    return {"sessions_total": len(rows), "chars_total": sum(r["chars"] for r in rows),
            "with_summary": sum(r["has_summary"] for r in rows), "part": part, "parts": parts,
            "more": part < parts, "sessions": chunk,
            "note": "chars counts his and the assistant's said messages (not thinking, tool output or system text)."}


def rank_sessions(query: str, limit: int = 100, conn=None, rec=None, emb=None) -> dict:
    """Sessions ranked by meaning against `query`: each session by its best exchange chunk, best first. Unlike the
    search tools (one page of hits), this ranks every session that has vectors. Free: local vectors, no model."""
    import numpy as np

    from harvest_db import embed as hembed
    if not (query or "").strip():
        return {"query": query, "results": [], "note": "empty query"}
    own = conn is None
    conn = conn or connect_ro()
    try:
        rec = rec or recipe()
        emb = emb or embedder(rec)
        rows = conn.execute(
            "SELECT c.session_key, e.vector FROM chunks c JOIN embeddings e ON e.chunk_key = c.chunk_key "
            "AND e.model_id = ? WHERE c.recipe = ? AND c.stream = 'exchange'", (emb.model_id, rec["name"])).fetchall()
        total = conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
        if not rows:
            return {"query": query, "results": [], "sessions_ranked": 0, "sessions_total": total,
                    "note": "No vectors for this recipe yet, so nothing can be ranked by meaning."}
        q = hembed.normalize(emb.encode([emb.query_prefix + query]))[0]
        mat = np.vstack([np.frombuffer(r["vector"], dtype="<f4") for r in rows])
        scores = mat @ q
        best: dict[int, float] = {}
        for skey, sc in zip((r["session_key"] for r in rows), scores.tolist()):
            if sc > best.get(skey, -9.0):
                best[skey] = sc
        order = sorted(best.items(), key=lambda kv: (-kv[1], kv[0]))
        limit = max(1, int(limit))
        keys = [k for k, _ in order[:limit]]
        info = {r["session_key"]: r for r in conn.execute(
            f"SELECT session_key, platform_session_id, title, platform FROM sessions WHERE session_key IN "
            f"({','.join('?' * len(keys))})", keys)} if keys else {}
        return {"query": query, "recipe": rec["name"], "sessions_ranked": len(order), "sessions_total": total,
                "results": [{"rank": i, "session_id": info[k]["platform_session_id"],
                             "title": info[k]["title"] or "(untitled)", "platform": info[k]["platform"],
                             "score": round(best[k], 4)} for i, k in enumerate(keys, 1)]}
    finally:
        if own:
            conn.close()


def research_messages(conn, s) -> list[dict]:
    """What research reads of one session, in reading order: his and the assistant's said messages in the clean view
    (chaff-v1 leaves out placeholders, empty messages, bare confirmations and discarded retries). Each with its id,
    who said it, its time and its text."""
    out = []
    for r in _messages(conn, s["session_key"]):
        if r["role"] not in RESEARCH_ROLES or (r["channel"] or "said") != RESEARCH_CHANNEL or chaff_reason(r):
            continue
        out.append({"message_id": r["platform_message_id"], "role": r["role"], "who": WHO[r["role"]],
                    "created_at": r["created_at"], "text": (r["text"] or "").strip()})
    return out


def research_header(s, first=None, last=None) -> str:
    when = f", {first[:10]} to {last[:10]}" if first and last else ""
    return (f"== Chat: {s['title'] or '(untitled)'} | session id {s['platform_session_id']} | "
            f"{PLATFORM_ALIASES.get(s['platform'], s['platform'])}{when}")


def message_line(m: dict, piece: str = "") -> str:
    """The speaker line before a message's text in research material: its id, who said it and when."""
    stamp = (m["created_at"] or "")[:16].replace("T", " ")
    return f"[M:{m['message_id']}] {m['who']}" + (f" · {stamp} UTC" if stamp else "") + (f" ({piece})" if piece else "") + ":"


def read_session_words(session_id: str, part: int = 1, max_chars: int = 4000, conn=None) -> dict:
    """One session's words as research reads them, in parts: each message with its id and who said it (Todd or the
    Assistant). Free."""
    own = conn is None
    conn = conn or connect_ro()
    try:
        s = session(conn, session_id or "")
        if s is None:
            return {"error": f"No session {session_id}."}
        ms = research_messages(conn, s)
        blocks = [message_line(m) + "\n" + (m["text"] or "(no text)") for m in ms]
        parts = pack(blocks, max(1000, int(max_chars)))
        part = max(1, int(part))
        if part > len(parts):
            return {"error": f"Part {part} doesn't exist; there are {len(parts)}."}
        return {"session_id": s["platform_session_id"], "title": s["title"] or "(untitled)", "platform": s["platform"],
                "messages": len(ms), "from_todd": sum(m["role"] == "user" for m in ms),
                "from_assistant": sum(m["role"] == "assistant" for m in ms),
                "chars": sum(len(b) for b in blocks), "part": part, "parts": len(parts), "more": part < len(parts),
                "text": parts[part - 1]}
    finally:
        if own:
            conn.close()


def summary_blocks(conn) -> list[dict]:
    """Every session's stored summaries (the current one per source), one block per session, oldest session first."""
    out = []
    for r in research_sizes(conn):
        summ = _summaries(conn, r["session_key"])
        if not summ:
            continue
        text = "\n".join(f"Summary ({x['source']}): {(x['text'] or '').strip()}" for x in summ)
        out.append({"session_id": r["session_id"], "title": r["title"], "platform": r["platform"],
                    "first": r["first"], "last": r["last"], "chars": r["chars"],
                    "text": f"== Session id {r['session_id']} | {r['title']} | "
                            f"{PLATFORM_ALIASES.get(r['platform'], r['platform'])}"
                            + (f", {r['first']} to {r['last']}" if r["first"] else "") + "\n" + text})
    return out


def list_summaries(part: int = 1, max_chars: int = 4000, conn=None) -> dict:
    """Every stored session summary in the library, in parts. Summaries are not Todd's own words. Free."""
    own = conn is None
    conn = conn or connect_ro()
    try:
        blocks = summary_blocks(conn)
        total = conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
    finally:
        if own:
            conn.close()
    parts = pack([b["text"] for b in blocks], max(1000, int(max_chars))) if blocks else [""]
    part = max(1, int(part))
    if part > len(parts):
        return {"error": f"Part {part} doesn't exist; there are {len(parts)}."}
    return {"sessions_with_summary": len(blocks), "sessions_total": total, "part": part, "parts": len(parts),
            "more": part < len(parts), "text": parts[part - 1],
            "note": "Summaries are not Todd's own words and can leave out a passing mention. Open the session with "
                    "read_session_words before quoting him."}
