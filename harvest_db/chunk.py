"""Exchanges and chunks from a recipe (order 008). Called by `harvest_db.embed`; derived and rebuildable.

An exchange is Todd's message(s) plus the reply up to his next message. Each exchange gives chunks in two
streams: `exchange` (his words and the reply together) and `mine` (his words alone). Long text is split on
paragraphs, then sentences, then words, and packed up to max_words with overlap_words carried over.

Order 013: a recipe may set max_tokens. Then no chunk may be longer than that in the embedding model's tokens
(special tokens counted): a unit too long in tokens (code, URLs, one unbroken string) is cut by token count, packing
stops at the token budget too, and each finished chunk is counted again and cut if it is still over.

Order 033: the harness turns of Claude Code cloud transcripts (session kind code_session; role system, channel
context) are chunked too, in a stream of their own, `harness`, one turn at a time with the recipe's sizes. They are
never Todd's words: they are not in `mine`, and their chunks carry role system. Like the summary stream (order 014)
this is not a recipe value, so the recipe keeps its name; the next embed picks the new chunks up.
"""

import functools
import hashlib
import os
import re
import statistics
from dataclasses import dataclass, field

PARA = re.compile(r"\n\s*\n")
SENT = re.compile(r"(?<=[.!?])\s+")


@dataclass
class Unit:
    text: str
    message_key: int
    sep: str          # how it joins the unit before it: " " inside a paragraph, "\n\n" otherwise
    n: int = 0

    def __post_init__(self):
        self.n = len(self.text.split())


@dataclass
class Exchange:
    session_key: int
    idx: int
    messages: list = field(default_factory=list)   # sqlite rows, in seq order

    def words(self, role):
        return sum(len((m["text"] or "").split()) for m in self.messages if m["role"] == role)


class FakeTokens:
    """Tests only (HARVEST_EMBEDDER=fake): runs of up to 8 letters or digits, and each other mark, are tokens."""
    PIECE = re.compile(r"[^\W_]{1,8}|[^\w\s]|_")
    special = 2

    def spans(self, text):
        return [m.span() for m in self.PIECE.finditer(text)]


class ModelTokens:
    """The embedding model's own tokenizer (transformers, already installed with sentence-transformers)."""
    special = 2   # [CLS] and [SEP]

    def __init__(self, model):
        from transformers import (
            AutoTokenizer,  # heavy import, only when chunking for real
        )
        self.tok = AutoTokenizer.from_pretrained(model)

    def spans(self, text):
        return [tuple(o) for o in self.tok(text, add_special_tokens=False, return_offsets_mapping=True,
                                           truncation=False)["offset_mapping"]]


class Tokens:
    """Counts and cuts text by token count. count() includes the special tokens, as the model sees it."""

    def __init__(self, recipe):
        self.limit = int(recipe["chunk"].get("max_tokens") or 0)
        self.impl = None
        if self.limit:
            self.impl = FakeTokens() if os.environ.get("HARVEST_EMBEDDER") == "fake" else \
                ModelTokens(recipe["embed"]["model"])
        self.count = functools.lru_cache(maxsize=200_000)(self._count)

    def _count(self, text: str) -> int:
        return len(self.impl.spans(text)) + self.impl.special if self.impl else 0

    def over(self, text: str) -> bool:
        return bool(self.limit) and self.count(text) > self.limit

    def cut(self, text: str) -> list[str]:
        """Pieces of TEXT, each within the limit, cut at token boundaries."""
        if not self.over(text):
            return [text]
        spans = self.impl.spans(text)
        size = max(1, self.limit - self.impl.special - 8)   # a cut can tokenize a little differently: keep room
        out, i = [], 0
        while i < len(spans):
            j = min(len(spans), i + size)
            piece = text[spans[i][0]:spans[j - 1][1]].strip()
            while self.over(piece) and j - i > 1:    # still over after the cut: take fewer tokens
                j = i + max(1, (j - i) * 3 // 4)
                piece = text[spans[i][0]:spans[j - 1][1]].strip()
            if piece:
                out.append(piece)
            i = j
        return out


def channels(recipe) -> list[str]:
    c = recipe["chunk"]
    out = ["said"]
    out += ["thinking"] if c["include_thinking"] else []
    out += ["context"] if c["include_context"] else []
    out += ["tool"] if c["include_tool"] else []
    return out


def exchanges(conn, recipe, session_key) -> list[Exchange]:
    chans = channels(recipe)
    rows = conn.execute(
        f"SELECT message_key, platform_message_id, seq, role, channel, text, created_at, created_epoch "
        f"FROM messages WHERE session_key=? AND on_main_path=1 AND seq IS NOT NULL "
        f"AND channel IN ({','.join('?' * len(chans))}) ORDER BY seq", (session_key, *chans)).fetchall()
    out: list[Exchange] = []
    cur = None
    saw_reply = False
    for r in rows:
        if r["role"] not in ("user", "assistant") and r["channel"] == "said":
            continue
        if cur is None or (r["role"] == "user" and saw_reply):
            cur = Exchange(session_key, len(out))
            out.append(cur)
            saw_reply = False
        cur.messages.append(r)
        if r["role"] != "user":
            saw_reply = True
    return out


HARNESS_KINDS = ("code_session",)   # order 033: sessions whose harness turns are chunked
HARNESS_STREAM = "harness"


def harness_chunks(conn, recipe, session, tokens) -> list[dict]:
    """Order 033: chunks (stream harness) for one code_session's harness turns. Each turn is split and packed on its
    own, so a chunk never spans two turns. Writes nothing."""
    if session["kind"] not in HARNESS_KINDS:
        return []
    c = recipe["chunk"]
    out = []
    rows = conn.execute("SELECT message_key, platform_message_id, text FROM messages WHERE session_key=? AND "
                        "on_main_path=1 AND role='system' AND channel='context' ORDER BY seq, message_key",
                        (session["session_key"],)).fetchall()
    for m in rows:
        us = units(m["text"], m["message_key"], c["max_words"], tokens=tokens)
        ordinal = -1
        for group in pack(us, c["max_words"], c["overlap_words"], tokens):
            for text in tokens.cut(join(group)):
                ordinal += 1
                out.append({"chunk_id": chunk_id(session["platform"], session["platform_session_id"],
                                                 m["platform_message_id"], recipe["name"], HARNESS_STREAM, ordinal,
                                                 text),
                            "source_kind": HARNESS_STREAM, "source_ref": str(m["message_key"]),
                            "session_key": session["session_key"], "exchange_idx": None, "stream": HARNESS_STREAM,
                            "ordinal": ordinal, "text": text, "n_words": len(text.split()),
                            "message_keys": [m["message_key"]], "role": "system", "n_tokens": tokens.count(text)})
    return out


def units(text: str, message_key: int, max_words: int, first_sep: str = "\n\n", tokens=None) -> list[Unit]:
    out = _units(text, message_key, max_words, first_sep)
    if not tokens or not tokens.limit:
        return out
    cut = []
    for u in out:
        pieces = tokens.cut(u.text)
        cut += [Unit(p, u.message_key, u.sep if i == 0 else " ") for i, p in enumerate(pieces)]
    return cut


def _units(text: str, message_key: int, max_words: int, first_sep: str = "\n\n") -> list[Unit]:
    out = []
    for pi, para in enumerate(p for p in PARA.split(text or "") if p.strip()):
        sep = first_sep if pi == 0 else "\n\n"
        pieces = [para.strip()] if len(para.split()) <= max_words else [s for s in SENT.split(para.strip()) if s]
        for si, piece in enumerate(pieces):
            words = piece.split()
            if len(words) <= max_words:
                out.append(Unit(piece, message_key, sep if si == 0 else " "))
            else:
                for wi in range(0, len(words), max_words):
                    out.append(Unit(" ".join(words[wi:wi + max_words]), message_key,
                                    sep if (si == 0 and wi == 0) else " "))
    return out


def pack(us: list[Unit], max_words: int, overlap: int, tokens=None) -> list[list[Unit]]:
    budget = tokens.limit - tokens.impl.special if tokens and tokens.limit else 0
    t = (lambda u: tokens.count(u.text) - tokens.impl.special) if budget else (lambda u: 0)
    chunks, cur, n, nt = [], [], 0, 0
    for u in us:
        ut = t(u)
        if cur and (n + u.n > max_words or (budget and nt + ut > budget)):
            chunks.append(cur)
            cur = _tail(cur, min(overlap, max(0, max_words - u.n)))
            while budget and cur and sum(t(x) for x in cur) + ut > budget:   # overlap must fit the token budget
                cur = _tail(cur, sum(x.n for x in cur) // 2)
            n = sum(x.n for x in cur)
            nt = sum(t(x) for x in cur)
        cur.append(u)
        n += u.n
        nt += ut
    if cur:
        chunks.append(cur)
    return chunks


def _tail(cur: list[Unit], k: int) -> list[Unit]:
    out = []
    for u in reversed(cur):
        if k <= 0:
            break
        words = u.text.split()
        take = words[-k:]
        out.insert(0, Unit(" ".join(take), u.message_key, u.sep if len(take) == len(words) else " "))
        k -= len(take)
    return out


def join(us: list[Unit]) -> str:
    return "".join((u.sep if i else "") + u.text for i, u in enumerate(us))


def chunk_id(platform, session_id, first_message_id, recipe, stream, ordinal, text) -> str:
    text_sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
    key = f"{platform}|{session_id}|{first_message_id}|{recipe}|{stream}|{ordinal}|{text_sha}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def session_chunks(conn, recipe, session, tokens=None) -> tuple[list[Exchange], list[dict], int]:
    """(exchanges, chunks, filler exchanges skipped) for one session. Writes nothing."""
    c = recipe["chunk"]
    tokens = tokens or Tokens(recipe)
    exs = exchanges(conn, recipe, session["session_key"])
    out, filler = [], 0
    for ex in exs:
        keys = [m["message_key"] for m in ex.messages]
        n_art = conn.execute(f"SELECT COUNT(*) FROM artifact_links WHERE message_key IN "
                             f"({','.join('?' * len(keys))})", keys).fetchone()[0]
        ex.n_artifacts = n_art
        if not c["include_filler"] and ex.words("user") + ex.words("assistant") < c["min_words"] and not n_art:
            filler += 1
            continue
        first_id = ex.messages[0]["platform_message_id"]
        for stream in c["streams"]:
            msgs = ex.messages if stream == "exchange" else [m for m in ex.messages if m["role"] == "user"]
            us = []
            for m in msgs:
                us += units(m["text"], m["message_key"], c["max_words"], tokens=tokens)
            if not us:
                continue
            ordinal = -1
            for group in pack(us, c["max_words"], c["overlap_words"], tokens):
                mkeys = list(dict.fromkeys(u.message_key for u in group))
                for text in tokens.cut(join(group)):    # last check: the joined text, counted again
                    ordinal += 1
                    out.append({"chunk_id": chunk_id(session["platform"], session["platform_session_id"], first_id,
                                                     recipe["name"], stream, ordinal, text),
                                "session_key": session["session_key"], "exchange_idx": ex.idx, "stream": stream,
                                "ordinal": ordinal, "text": text, "n_words": len(text.split()),
                                "message_keys": mkeys, "role": "user" if stream == "mine" else None,
                                "n_tokens": tokens.count(text)})
    return exs, out, filler


def build(conn, recipe, write: bool = True, check=None) -> dict:
    """Chunk every session for the recipe. With write, store exchanges, chunks, chunk_messages and the keyword
    index; chunks a session no longer produces are removed with their vectors. Returns counts.

    Everything is chunked first and counted (order 013: chunks to add, their estimated bytes, chunks over the token
    limit); CHECK(stats) is then called and may stop the run before anything is written."""
    stats = {"sessions": 0, "sessions_chunked": 0, "sessions_no_text": 0, "exchanges": 0, "filler_skipped": 0,
             "chunks": {}, "words": {}, "new_chunks": 0, "removed_chunks": 0, "artifacts_linked": 0,
             "over_limit": 0, "max_tokens": 0, "to_add": 0, "est_bytes": 0, "to_remove": 0}
    tokens = Tokens(recipe)
    stats["max_tokens"] = tokens.limit
    have = {r[0] for r in conn.execute("SELECT chunk_id FROM chunks WHERE recipe=?", (recipe["name"],))}
    dim = 384 if os.environ.get("HARVEST_EMBEDDER") == "fake" else int(recipe["embed"].get("dim") or 768)
    sessions = conn.execute("SELECT session_key, platform, platform_session_id, kind FROM sessions "
                            "ORDER BY session_key")
    words: dict[str, list[int]] = {}
    linked: set[int] = set()
    plan = []
    for s in sessions.fetchall():
        exs, chunks, filler = session_chunks(conn, recipe, s, tokens)
        chunks += harness_chunks(conn, recipe, s, tokens)   # order 033
        stats["sessions"] += 1
        stats["sessions_chunked" if chunks else "sessions_no_text"] += 1
        stats["exchanges"] += len(exs)
        stats["filler_skipped"] += filler
        mkeys = sorted({mk for ch in chunks for mk in ch["message_keys"]})
        for i in range(0, len(mkeys), 500):
            part = mkeys[i:i + 500]
            linked.update(r[0] for r in conn.execute(
                f"SELECT DISTINCT artifact_key FROM artifact_links WHERE message_key IN ({','.join('?' * len(part))})",
                part))
        for ch in chunks:
            stats["chunks"][ch["stream"]] = stats["chunks"].get(ch["stream"], 0) + 1
            words.setdefault(ch["stream"], []).append(ch["n_words"])
            stats["over_limit"] += bool(tokens.limit) and ch["n_tokens"] > tokens.limit
            if ch["chunk_id"] not in have:
                stats["to_add"] += 1
                stats["est_bytes"] += est_bytes(ch, dim)
        plan.append((s, exs, chunks))
    for stream, ws in words.items():
        ws.sort()
        stats["words"][stream] = {"min": ws[0], "median": int(statistics.median(ws)),
                                  "p95": ws[min(len(ws) - 1, int(len(ws) * 0.95))], "max": ws[-1]}
    stats["artifacts_linked"] = len(linked)
    summ = summary_chunks(conn, recipe, tokens)     # order 014
    if summ:
        stats["chunks"]["summary"] = len(summ)
        ws = sorted(ch["n_words"] for ch in summ)
        stats["words"]["summary"] = {"min": ws[0], "median": int(statistics.median(ws)),
                                     "p95": ws[min(len(ws) - 1, int(len(ws) * 0.95))], "max": ws[-1]}
        for ch in summ:
            stats["over_limit"] += bool(tokens.limit) and tokens.count(ch["text"]) > tokens.limit
            if ch["chunk_id"] not in have:
                stats["to_add"] += 1
                stats["est_bytes"] += est_bytes(ch, dim)
    made = {ch["chunk_id"] for _, _, chunks in plan for ch in chunks} | {ch["chunk_id"] for ch in summ}
    stats["to_remove"] = len(have - made)    # order 039: held chunks this run would drop, with their vectors
    if check:
        check(stats)
    if write:
        for s, exs, chunks in plan:
            _write(conn, recipe, s, exs, chunks, stats)
        _write_summaries(conn, recipe, summ, stats)
        conn.execute("INSERT INTO chunks_fts(chunks_fts) VALUES ('rebuild')")
        conn.commit()
    return stats


# --- summary chunks (order 014) --------------------------------------------------------------

SUMMARY_CURRENT = """
SELECT ss.summary_id, ss.session_key, ss.text FROM session_summaries ss
WHERE NOT EXISTS (
    SELECT 1 FROM session_summaries o
    WHERE o.session_key = ss.session_key AND o.source = ss.source
      AND (COALESCE(o.generated_at, '') > COALESCE(ss.generated_at, '')
           OR (COALESCE(o.generated_at, '') = COALESCE(ss.generated_at, '') AND o.summary_id > ss.summary_id)))
ORDER BY ss.session_key, ss.summary_id
"""


def summary_chunks(conn, recipe, tokens) -> list[dict]:
    """Chunks (stream summary) for each session's current summary per source and for its topics. A summary's own text
    links to no message; a topic's chunk links to the messages the topic covers. Writes nothing."""
    out = []

    def add(ref, skey, text, mkeys):
        for ordinal, piece in enumerate(tokens.cut(text)):
            key = f"summary|{ref}|{recipe['name']}|{ordinal}|{hashlib.sha256(piece.encode('utf-8')).hexdigest()}"
            out.append({"chunk_id": hashlib.sha256(key.encode("utf-8")).hexdigest(), "source_ref": ref,
                        "session_key": skey, "ordinal": ordinal, "text": piece, "n_words": len(piece.split()),
                        "message_keys": mkeys, "stream": "summary"})

    for sid, skey, text in conn.execute(SUMMARY_CURRENT).fetchall():
        if text and text.strip():
            add(sid, skey, text.strip(), [])
        for tid, title, ttext in conn.execute("SELECT topic_id, title, text FROM summary_topics WHERE summary_id = ? "
                                              "ORDER BY topic_id", (sid,)).fetchall():
            body = "\n\n".join(x.strip() for x in (title, ttext) if x and x.strip())
            if body:
                mkeys = [r[0] for r in conn.execute(
                    "SELECT tm.message_key FROM summary_topic_messages tm JOIN messages m USING (message_key) "
                    "WHERE tm.topic_id = ? ORDER BY m.seq, tm.message_key", (tid,))]
                add(tid, skey, body, mkeys)
    return out


def _write_summaries(conn, recipe, summ, stats):
    """Store the summary chunks; summary chunks no longer produced go, with their vectors and links."""
    name = recipe["name"]
    keep = {ch["chunk_id"] for ch in summ}
    for ck, cid in conn.execute("SELECT chunk_key, chunk_id FROM chunks WHERE recipe=? AND source_kind='summary'",
                                (name,)).fetchall():
        if cid not in keep:
            conn.execute("DELETE FROM embeddings WHERE chunk_key=?", (ck,))
            conn.execute("DELETE FROM chunk_messages WHERE chunk_key=?", (ck,))
            conn.execute("DELETE FROM chunks WHERE chunk_key=?", (ck,))
            stats["removed_chunks"] += 1
    for ch in summ:
        cur = conn.execute(
            "INSERT OR IGNORE INTO chunks (chunk_id, source_kind, source_ref, session_key, message_key, role, ordinal, "
            "text, recipe, stream, n_words) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (ch["chunk_id"], "summary", ch["source_ref"], ch["session_key"],
             ch["message_keys"][0] if ch["message_keys"] else None, None, ch["ordinal"], ch["text"], name, "summary",
             ch["n_words"]))
        if cur.rowcount:
            stats["new_chunks"] += 1
            conn.executemany("INSERT OR IGNORE INTO chunk_messages VALUES (?,?)",
                             [(cur.lastrowid, mk) for mk in ch["message_keys"]])


def est_bytes(ch: dict, dim: int) -> int:
    """Rough bytes one new chunk adds to harvest-derived.db: its row and keyword index (about 3x its text), its
    vector, and its message links. On the high side on purpose."""
    return 3 * len(ch["text"].encode("utf-8")) + 4 * dim + 300 + 40 * len(ch["message_keys"])


def _write(conn, recipe, s, exs, chunks, stats):
    name = recipe["name"]
    skey = s["session_key"]
    ex_keys = {}
    for ex in exs:
        ms = ex.messages
        reply = next((m["seq"] for m in ms if m["role"] != "user"), None)
        uc = sum(len(m["text"] or "") for m in ms if m["role"] == "user")
        rc = sum(len(m["text"] or "") for m in ms if m["role"] != "user")
        conn.execute(
            "INSERT INTO exchanges (session_key, idx, first_seq, reply_seq, last_seq, started_at, started_epoch, "
            "user_chars, reply_chars, n_artifacts, recipe) VALUES (?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT (recipe, session_key, idx) DO UPDATE SET first_seq=excluded.first_seq, "
            "reply_seq=excluded.reply_seq, last_seq=excluded.last_seq, started_at=excluded.started_at, "
            "started_epoch=excluded.started_epoch, user_chars=excluded.user_chars, reply_chars=excluded.reply_chars, "
            "n_artifacts=excluded.n_artifacts",
            (skey, ex.idx, ms[0]["seq"], reply, ms[-1]["seq"], ms[0]["created_at"], ms[0]["created_epoch"], uc, rc,
             getattr(ex, "n_artifacts", 0), name))
        ex_keys[ex.idx] = conn.execute("SELECT exchange_key FROM exchanges WHERE recipe=? AND session_key=? AND idx=?",
                                       (name, skey, ex.idx)).fetchone()[0]
    conn.execute("DELETE FROM exchanges WHERE recipe=? AND session_key=? AND idx>=?", (name, skey, len(exs)))
    keep = {ch["chunk_id"] for ch in chunks}
    old = conn.execute("SELECT chunk_key, chunk_id FROM chunks WHERE recipe=? AND session_key=? AND "
                       "source_kind IN ('exchange', ?)", (name, skey, HARNESS_STREAM))
    for ck, cid in old.fetchall():
        if cid not in keep:
            conn.execute("DELETE FROM embeddings WHERE chunk_key=?", (ck,))
            conn.execute("DELETE FROM chunk_messages WHERE chunk_key=?", (ck,))
            conn.execute("DELETE FROM chunks WHERE chunk_key=?", (ck,))
            stats["removed_chunks"] += 1
    for ch in chunks:
        cur = conn.execute(
            "INSERT OR IGNORE INTO chunks (chunk_id, source_kind, source_ref, session_key, message_key, role, ordinal, "
            "text, recipe, stream, n_words) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (ch["chunk_id"], ch.get("source_kind", "exchange"),
             ch.get("source_ref") or str(ex_keys[ch["exchange_idx"]]), skey, ch["message_keys"][0], ch["role"],
             ch["ordinal"], ch["text"], name, ch["stream"], ch["n_words"]))
        if cur.rowcount:
            stats["new_chunks"] += 1
            ck = cur.lastrowid
            conn.executemany("INSERT OR IGNORE INTO chunk_messages VALUES (?,?)",
                             [(ck, mk) for mk in ch["message_keys"]])


def print_stats(stats: dict) -> None:
    print(f"sessions {stats['sessions']:,}, exchanges {stats['exchanges']:,}, "
          f"filler skipped {stats['filler_skipped']:,}")
    for stream, n in stats["chunks"].items():
        w = stats["words"].get(stream, {})
        print(f"  {stream}: {n:,} chunks; words min {w.get('min')}, median {w.get('median')}, "
              f"p95 {w.get('p95')}, max {w.get('max')}")
    print(f"  artifacts linked to chunks: {stats['artifacts_linked']:,}")
    print(f"  sessions chunked {stats['sessions_chunked']:,}; with no searchable text {stats['sessions_no_text']:,}")
    if stats["max_tokens"]:
        print(f"  chunks over the {stats['max_tokens']}-token limit: {stats['over_limit']:,}")
    print(f"  chunks to add {stats['to_add']:,}, about {stats['est_bytes'] / 1e9:.2f} GB")
    print(f"  chunks to remove {stats['to_remove']:,} (with their vectors)")



def recipe_bytes(conn, name: str, dim: int) -> int:
    """Rough bytes a recipe's chunks, links and vectors take, on the same terms as est_bytes."""
    n, text = conn.execute("SELECT COUNT(*), COALESCE(SUM(LENGTH(CAST(text AS BLOB))), 0) FROM chunks WHERE recipe=?",
                           (name,)).fetchone()
    links = conn.execute("SELECT COUNT(*) FROM chunk_messages cm JOIN chunks c USING (chunk_key) WHERE c.recipe=?",
                         (name,)).fetchone()[0]
    return 3 * text + n * (4 * dim + 300) + 40 * links
