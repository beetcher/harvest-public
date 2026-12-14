"""What the summarizing model reads for one session, from harvest.db (order 017; was stn/summarize_input.py over the
old map). No model, no tokens.

For one session, in seq order, a message is kept when it is on the session's main path, its channel is said, its role
is user or assistant, and harvest_db.chaff.classify (chaff-v1) does not call it chaff. Nothing is deleted: the rest is
simply not shown. The text is harvest.db's messages.text, as search and read.py show it.

Each kept message renders as one block, "[<seq>] <User|Assistant>: <text>", where <seq> is harvest.db's messages.seq
(order on the main path, from 0) and is what the model cites. A message longer than MSG_CAP characters keeps its first
HEAD and last TAIL characters, joined by "[... N characters omitted ...]" with N exact. The title and dates go in a
short header, not in a block. Blocks are joined by a blank line; when they come to more than WINDOW_CHARS they are split
into consecutive windows, never inside a message.

A session is named by its platform id (sessions.platform_session_id), the same value the MCP tools call session_id
and the spend store calls session_export_id. Its platform is given in the spend store's names (anthropic for Claude),
so results and samples made from the old map still match, and its account is always main (harvest.db keeps none).

The fingerprint (input_fingerprint) starts with FINGERPRINT_PREFIX, so a result made from harvest.db is never compared
with one made from the old map: the map counted seq over every branch and read text another way, so the same session
rendered differently there (harvest_db/summary_needs.py says what that means).

Everything here is deterministic: the same session always renders the same text.
"""

import hashlib
import sqlite3
from dataclasses import dataclass, field

from harvest_db import chaff

# The constants, in one place. The estimate prints them.
MSG_CAP = 2000              # characters of one message the model reads
HEAD = 1500                 # kept from the start of a longer message
TAIL = 500                  # kept from its end
WINDOW_CHARS = 120_000      # rendered message text per model call (about 30k tokens)
CHARS_PER_TOKEN = 4         # rough: tokens are estimated as characters / 4
OUT_TOKENS_WINDOW = 1_200   # assumed output tokens of one window call
OUT_TOKENS_MERGE = 800      # assumed output tokens of one merge call
CHAFF_RECIPE = "chaff-v1"
FINGERPRINT_PREFIX = "h1:"    # harvest.db render, version 1 (the old map's fingerprints have none)
TO_SPEND = {"claude": "anthropic"}   # harvest.db platform -> the spend store's (and old map's) name
TO_HARVEST = {"anthropic": "claude"}
ACCOUNT = "main"

SEPARATOR = "\n\n"
ROLE_LABEL = {"user": "User", "assistant": "Assistant"}
NO_TEXT = "(no text)"       # a kept message with no text (it carries an artifact, so it is not chaff)


def constants() -> dict:
    return {"MSG_CAP": MSG_CAP, "HEAD": HEAD, "TAIL": TAIL, "WINDOW_CHARS": WINDOW_CHARS,
            "CHARS_PER_TOKEN": CHARS_PER_TOKEN, "OUT_TOKENS_WINDOW": OUT_TOKENS_WINDOW,
            "OUT_TOKENS_MERGE": OUT_TOKENS_MERGE}


def cap_text(text: str) -> str:
    """The text the model reads: whole up to MSG_CAP, else the first HEAD and last TAIL characters."""
    text = text or ""
    if len(text) <= MSG_CAP:
        return text
    omitted = len(text) - HEAD - TAIL
    return f"{text[:HEAD]}[... {omitted} characters omitted ...]{text[-TAIL:]}"


def render_message(seq: int, role: str, text: str) -> str:
    return f"[{seq}] {ROLE_LABEL[role]}: {cap_text(text) if (text or '').strip() else NO_TEXT}"


@dataclass
class Window:
    seqs: list[int]
    text: str

    @property
    def chars(self) -> int:
        return len(self.text)


@dataclass
class SessionInput:
    session_id: str
    platform: str
    title: str
    first_date: str
    last_date: str
    last_ts: str = ""
    export_id: str = ""     # the export's own conversation id (spend rows and locked samples use it)
    account: str = ACCOUNT  # spend store results are keyed by it
    session_key: int = 0    # harvest.db's own key
    seq_to_export_id: dict[int, str] = field(default_factory=dict)
    windows: list[Window] = field(default_factory=list)
    capped_messages: int = 0

    @property
    def messages(self) -> int:
        return len(self.seq_to_export_id)

    @property
    def chars(self) -> int:
        return sum(w.chars for w in self.windows)

    @property
    def empty(self) -> bool:
        return not self.windows

    @property
    def needs_merge(self) -> bool:
        return len(self.windows) > 1

    def header(self) -> str:
        return (f"Session title: {self.title or '(untitled)'}\n"
                f"Dates: {self.first_date or 'unknown'} to {self.last_date or 'unknown'}")


KEPT_SQL = """
SELECT m.seq, m.role, m.text, m.platform_message_id, m.content_type, m.on_main_path,
       EXISTS (SELECT 1 FROM artifact_links l WHERE l.message_key = m.message_key) AS has_artifact
FROM messages m
WHERE m.session_key = ? AND m.on_main_path = 1 AND m.seq IS NOT NULL AND m.channel = 'said'
  AND m.role IN ('user', 'assistant')
ORDER BY m.seq
"""


def session_row(con: sqlite3.Connection, session_id: str):
    """The sessions row for a platform session id, or None."""
    return con.execute("SELECT * FROM sessions WHERE platform_session_id = ? ORDER BY session_key LIMIT 1",
                       (session_id,)).fetchone()


def kept_rows(con: sqlite3.Connection, session_key: int, chaff_recipe: str = CHAFF_RECIPE) -> list[tuple]:
    """(seq, role, text, platform_message_id) of the kept messages, in seq order."""
    if chaff_recipe not in chaff.RECIPES:
        raise ValueError(f"Unknown chaff recipe {chaff_recipe!r}.")
    out = []
    for seq, role, text, mid, ctype, main, art in con.execute(KEPT_SQL, (session_key,)):
        if chaff.classify(role, ctype or "", text or "", bool(art), bool(main)) is None:
            out.append((seq, role, text or "", mid))
    return out


def split_windows(blocks: list[tuple[int, str]], window_chars: int = WINDOW_CHARS) -> list[Window]:
    """Consecutive windows of whole blocks, each at most window_chars (joined by SEPARATOR), never empty.

    A single block longer than window_chars still gets a window of its own (it cannot be split); with the
    real constants that cannot happen, since a capped block is far below WINDOW_CHARS."""
    windows, cur, size = [], [], 0
    for seq, block in blocks:
        add = len(block) + (len(SEPARATOR) if cur else 0)
        if cur and size + add > window_chars:
            windows.append(Window([s for s, _ in cur], SEPARATOR.join(b for _, b in cur)))
            cur, size, add = [], 0, len(block)
        cur.append((seq, block))
        size += add
    if cur:
        windows.append(Window([s for s, _ in cur], SEPARATOR.join(b for _, b in cur)))
    return windows


def session_input(con: sqlite3.Connection, session_id: str, window_chars: int = WINDOW_CHARS,
                  chaff_recipe: str = CHAFF_RECIPE) -> SessionInput:
    s = session_row(con, session_id)
    if s is None:
        raise ValueError(f"No session {session_id}.")
    out = SessionInput(session_id=s["platform_session_id"], platform=TO_SPEND.get(s["platform"], s["platform"]),
                       title=s["title"] or "", first_date=(s["created_at"] or "")[:10],
                       last_date=(s["updated_at"] or "")[:10], last_ts=s["updated_at"] or "",
                       export_id=s["platform_session_id"], session_key=s["session_key"])
    blocks = []
    for seq, role, text, mid in kept_rows(con, s["session_key"], chaff_recipe):
        blocks.append((seq, render_message(seq, role, text)))
        out.seq_to_export_id[seq] = mid
        out.capped_messages += int(len(text or "") > MSG_CAP)
    out.windows = split_windows(blocks, window_chars)
    return out


def input_fingerprint(s: SessionInput) -> str:
    """FINGERPRINT_PREFIX and the sha256 of the session's kept messages as rendered for the model, in order, joined as
    the windows join them. The title and dates are not in it, so a rename or a changed update time never changes it; a
    changed, added or newly chaff message does. Never printed except as a count."""
    return FINGERPRINT_PREFIX + hashlib.sha256(SEPARATOR.join(w.text for w in s.windows).encode("utf-8")).hexdigest()
