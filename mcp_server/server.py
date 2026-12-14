"""Harvest's MCP server: registers the tools, holds no search logic of its own.

Runs over stdio. A client (Claude Code, the MCP Inspector, or Harvest's own
harness) starts this file as a subprocess, does the handshake, asks for the tool
list, then calls tools by name.

The tool descriptions below are written for the model, not for people: they are
a steering lever. The model only knows what a tool is for from these words.

Never print to stdout here; stdout is the MCP channel. Logs go to stderr.

Order 015: the tools read the Harvest Library (harvest.db with harvest-derived.db attached, both opened
read-only) through harvest_db/read.py. Order 016: the agent and the web app use these too. Order 017 (step 9) removed
the old archive.db and map.db path (HARVEST_MCP_SOURCE=archive); search_distillations reads the re-keyed store in the
library (harvest_db/distillations.py). Order 028 added
four read-only tools for research across the whole library (list_all_sessions, rank_sessions_by_meaning,
read_session_words, list_summaries). Every
result fits the 8,000-character cap as whole JSON (read.fit says what was left out). stdio only: no HTTP transport,
no listening port.

    python mcp_server/server.py                         # normally started by a client
    npx @modelcontextprotocol/inspector .venv/bin/python mcp_server/server.py
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mcp.server.fastmcp import FastMCP

import config
from common import tracelog
from harvest_db import read

mcp = FastMCP("harvest", log_level="WARNING")  # keep stderr quiet in the chat


# How to get the rest of a trimmed result, per tool (order 016).
MORE = {"get_thread": "Ask for fewer messages with max_messages, or read it with open_conversation in parts.",
        "open_conversation": "Ask for the next part with part.",
        "get_session_summary": "Open the topics' messages with open_conversation instead of reading every topic here.",
        "deliver": "Deliver fewer conversations at a time, or read them with open_conversation.",
        "get_artifact": "Ask for a smaller max_chars."}


def _out(obj: dict, name: str = "") -> str:
    """JSON text within the cap, always whole JSON: trimmed by read.fit, which says what was left out."""
    cap = config.TOOL_RESULT_MAX_CHARS
    text, cut = read.fit(obj, cap, MORE.get(name, ""))
    if cut:
        tracelog.emit("cap", where="server", name=name, before=len(json.dumps(obj, ensure_ascii=False)), after=len(text))
    return text


def _page_chars(max_chars: int) -> int:
    """A page of text must fit under the cap with its JSON around it (newlines and quotes double when escaped)."""
    return max(1000, min(int(max_chars), config.TOOL_RESULT_MAX_CHARS // 2))


def _safe(fn, *args, **kw):
    name = sys._getframe(1).f_code.co_name    # the tool's own name, for its "how to get more" hint
    try:
        return _out(fn(*args, **kw), name)
    except Exception as e:  # the model gets a readable error instead of a crash
        return _out({"error": f"{type(e).__name__}: {e}"}, name)


@mcp.tool()
def search_semantic(query: str, limit: int = 5) -> str:
    """Find past conversations about an idea, even when they used different words.
    Searches Todd's chat history by meaning. Use it for concepts, plans and topics
    ("a bus service for colleges", "ideas about senior living"). Returns up to
    `limit` sessions (one hit each, its best chunk) with title, date, platform,
    thread_id (the same value as session_id), a short snippet, the message ids
    the snippet came from and matched_summary (true when the session's summary
    matched). Snippets are partial: open a thread before stating details."""
    return _safe(read.search, query, limit, "meaning")


@mcp.tool()
def search_keyword(query: str, limit: int = 5) -> str:
    """Find exact names, phrases and rare words in Todd's chat history.
    Matches the words given in messages, titles and summaries, best matches first.
    Use it for people, products, places and project names ("Loop Outside", "BMW X3",
    "Chicago"). Returns up to `limit` sessions (one hit each) with title, date,
    platform, thread_id (the same value as session_id), a snippet, its message ids
    and matched_summary."""
    return _safe(read.search, query, limit, "keyword")


@mcp.tool()
def get_thread(thread_id: str, max_messages: int = 40) -> str:
    """Open one whole conversation by its thread_id, once a search has found it.
    Returns the title, dates and messages in order. Long threads are trimmed in
    the middle (the result says how many messages were omitted), and very long
    messages are cut. Use thread_id exactly as a search returned it. A thread id and
    a session id are the same thing: any session_id works here."""
    return _safe(read.get_thread, thread_id, max_messages)


@mcp.tool()
def distill_thread(thread_id: str, focus: str = "") -> str:
    """Read a whole conversation and get back a short distillation aimed at `focus`:
    the core idea, what Todd decided or concluded, open questions and next steps,
    people and projects named, and a few of his own words. Use it after a search
    finds a promising thread, to understand what was said and decided without
    reading the raw messages. Prefer it over get_thread for questions about ideas,
    decisions or conclusions; use get_thread when you need exact wording. thread_id
    is a session_id. Each call is one model call that costs money."""
    return _safe(_distill_library, thread_id, focus)


@mcp.tool()
def search_distillations(query: str, limit: int = 5) -> str:
    """Search precomputed distillations of whole conversations: for each thread, its
    core idea, what Todd decided, open questions, people and projects. Best first
    stop for questions about ideas, decisions, plans and conclusions, especially
    across many threads ("what have I decided about pricing?"). Matches by meaning
    and by words. Returns up to `limit` threads with title, date, thread_id and the
    distillation. Covers only threads distilled so far (the result says how many);
    if it's thin, use search_semantic or search_keyword. Distillations are
    summaries: use get_thread when you need Todd's exact words. A thread_id it returns
    is a session_id and opens with get_thread."""
    from harvest_db import distillations

    return _safe(distillations.search_distillations, query, limit)


def _distill_library(thread_id: str, focus: str = "") -> dict:
    """distill_thread over harvest.db (harvest_db/distill.py)."""
    from harvest_db import distill

    return distill.distill_thread(thread_id, focus)


# ---- Sessions, conversations, artifacts, summaries, clean delivery. ----
# All free: they read harvest.db, call no model.

@mcp.tool()
def list_sessions(title_contains: str = "", platform: str = "", date_from: str = "", date_to: str = "",
                  min_chars: int = 0, has_artifacts: bool = False, sort: str = "newest",
                  limit: int = 20) -> str:
    """Browse Todd's sessions (a session is everything under one title in ChatGPT or Claude)
    with no search query: by date, size, title or platform. Use it for "what did I work on in
    March" or "my biggest sessions". Returns session_id, title, platform, dates, message count,
    size and how many conversations and artifacts each holds. Dates are YYYY-MM-DD. `sort` is
    newest, oldest or biggest. `platform` is chatgpt or claude. Open one with get_session_map.
    A session_id is also a thread_id for get_thread."""
    return _safe(read.list_sessions, title_contains or None, platform or None, date_from or None,
                 date_to or None, min_chars or None, True if has_artifacts else None, sort, limit)


@mcp.tool()
def get_session_map(session_id: str) -> str:
    """See one session on a screen before reading it: its conversations in order (a conversation is
    a back-and-forth with no long silence inside it), each with a conv_id, dates, size,
    message count and its artifacts. Use it first when a session looks relevant, then read what
    matters with open_conversation. Shows structure only, not the content, plus a one-line summary
    when the session has one (get_session_summary has the whole of it). session_id and thread_id
    are the same value."""
    return _safe(read.get_session_map, session_id)


@mcp.tool()
def get_session_summary(session_id: str) -> str:
    """Read the summaries of one session: for each source (Claude's own export summary, or a model
    run), the current summary text and its topics, each topic with the message ids it covers, so
    you can open exactly those messages. Says plainly when a session has no summary yet. Use it to
    understand a long session before reading it; summaries are not Todd's own words, so open the
    messages before quoting him. session_id and thread_id are the same value."""
    return _safe(read.get_session_summary, session_id)


@mcp.tool()
def open_conversation(conv_id: str, view: str = "clean", part: int = 1,
                      max_chars: int = 4000) -> str:
    """Read one conversation, in pages, using a conv_id from get_session_map. `view` is
    clean (Todd's words with empty placeholders, bare confirmations and discarded retries left
    out) or raw (everything exactly as exported). Always says how much was returned and how much
    exists, and which part is next; a part is at most 4000 characters. Use this instead of dumping
    a whole session; use `part` to page on. Artifacts appear as one-line markers under their message."""
    return _safe(read.open_conversation, conv_id, view, part, _page_chars(max_chars))


@mcp.tool()
def find_artifacts(kind: str = "", name_contains: str = "", session_id: str = "",
                   direction: str = "", date_from: str = "", date_to: str = "",
                   limit: int = 20) -> str:
    """Find files, images and decks Todd uploaded or the assistant produced, by kind, name, date
    or session. Use it for "all my slide decks" or "the spreadsheet from last summer". `kind` is
    for example deck, document, spreadsheet, image, code; `direction` is uploaded or produced.
    Returns artifact_id, kind, name, session, date and whether the file text is held. Open one
    with get_artifact."""
    return _safe(read.find_artifacts, kind or None, name_contains or None, session_id or None,
                 direction or None, date_from or None, date_to or None, limit)


@mcp.tool()
def get_artifact(artifact_id: int, max_chars: int = 4000) -> str:
    """Open one artifact by its artifact_id from find_artifacts: its details, the session and
    message it belongs to, and the file text where the export holds it (Claude's created files).
    Says plainly when the file itself is not available."""
    return _safe(read.get_artifact, artifact_id, max_chars)


@mcp.tool()
def deliver(conversation_ids: list[str] | None = None, session_id: str = "", mode: str = "clean",
            include_artifacts: bool = True, max_chars: int = 4000) -> str:
    """Package what was found for whoever asked (a person, a model or another agent). Give
    conversation_ids (or a session_id for all of its conversations). `mode` is clean (default:
    Todd's own words with chaff removed, the best signal to noise) or full (everything, raw).
    Lists what is in the package, what was left out and why, and where each part came from
    (session, conversation, date). Written for the reader, not for you: no working notes. A
    distilled (model-written) version is not available yet."""
    return _safe(read.deliver, conversation_ids or None, session_id or None, mode, include_artifacts,
                 _page_chars(max_chars))


# --- order 028: research across the whole library (read-only, free: no model call) ------------------------------

@mcp.tool()
def list_all_sessions(part: int = 1, per_part: int = 40) -> str:
    """List every session in Todd's library, ChatGPT and Claude, a part at a time, oldest first: session_id, title,
    platform, kind, first and last dates, how many of his and the assistant's messages it has, their size in
    characters, and whether it has a stored summary. Use it to cover the whole library rather than one search's
    hits. Page on with `part`; each part holds up to `per_part` sessions (at most 100)."""
    return _safe(read.list_all_sessions, part, per_part)


@mcp.tool()
def rank_sessions_by_meaning(query: str, limit: int = 100) -> str:
    """Rank every session in the library by how close it is in meaning to `query`, best first, each by its best
    passage: session_id, title, platform, dates and score. Unlike search_semantic (one page of passages), this
    covers every session that has vectors, so use it to pick which chats to read for a question about the whole
    library. A passing mention in a chat about something else can rank low."""
    return _safe(read.rank_sessions, query, limit)


@mcp.tool()
def read_session_words(session_id: str, part: int = 1, max_chars: int = 4000) -> str:
    """Read one session's words in parts, as research reads them: every message by Todd or the assistant (clean
    view: no empty placeholders, bare confirmations, thinking or tool output), each with its message_id, who said it
    (Todd or Assistant) and when. Quote a message by its message_id. Page on with `part`."""
    return _safe(read.read_session_words, session_id, part, _page_chars(max_chars))


@mcp.tool()
def list_summaries(part: int = 1, max_chars: int = 4000) -> str:
    """Read the stored summaries of every session that has one, in parts, oldest session first, each under its
    session_id and title. Use it to decide which chats to open for a question about the whole library. Summaries
    are not Todd's own words and leave things out; open the chat with read_session_words before quoting him. Says
    how many sessions have no summary."""
    return _safe(read.list_summaries, part, _page_chars(max_chars))


if __name__ == "__main__":
    print(f"[harvest mcp] library={read.db.db_path()} embedder={config.EMBEDDER}", file=sys.stderr)
    mcp.run()  # stdio
