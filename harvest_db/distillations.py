"""The distillation store and search_distillations (stretch 12D). Order 017: moved from tools/distillations.py, and
re-keyed to the Harvest Library.

The distillations were made once, ahead of time, by the old scripts/distill_all.py over the old archive, keyed by the
archive's thread ids. `--rekey` copies them, with no model call, into a new store in the library
(~/HarvestLibrary/distillations.db, or HARVEST_LIBRARY_DISTILLATIONS) keyed by each session's platform id, the id
get_thread and the other library tools take. It matches an old thread id through the old map (data/map.db, read-only:
its sessions row holds the archive thread id, the platform and the export's own id) to a harvest.db session; what does
not match is counted and left in the old store. The old store and the map are only read. The vectors are copied as
they are (the embedder the old store names, config.EMBEDDER), so a query is embedded the same way.

    python -m harvest_db.distillations --rekey --map data/map.db [--from data/distillations.db] [--db PATH] [--to PATH]

search_distillations searches those distillations two ways and merges them:
  * by meaning: each distillation is chunked and embedded with the same
    embedder as the archive, so a question's vector lines up with them
  * by words: a full-text index over title and distillation
Results are merged with reciprocal rank fusion (each list contributes
1 / (60 + rank)), so a thread that ranks well either way comes first.

A distillation is a summary of a whole thread: what the idea was, what Todd
decided, open questions. It's the fastest way to answer "what did I conclude
about X" across many threads. It isn't his exact words; open the thread for that.
"""

import argparse
import datetime as dt
import os
import re
import sqlite3
import struct
import sys
from pathlib import Path
from urllib.parse import quote

import config
from common.embedder import embed
from common.errors import StoreError
from harvest_db import db

SCHEMA_VERSION = "1"
CHUNK_CHARS = 900
CHUNK_OVERLAP = 100
RRF_K = 60
SNIPPET_CHARS = 700

DDL = f"""
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS distillations (
    thread_id TEXT PRIMARY KEY,
    title TEXT, platform TEXT, account TEXT,
    date_start TEXT, date_end TEXT,
    message_count INTEGER, chars INTEGER,
    archive_last_ts TEXT,          -- newest message when distilled; a newer one means redo
    status TEXT NOT NULL,          -- done | too_short | refused | error
    distillation TEXT,
    model TEXT, prompt TEXT, focus TEXT,
    input_tokens INTEGER DEFAULT 0, output_tokens INTEGER DEFAULT 0, cost_usd REAL DEFAULT 0,
    error TEXT,
    created_at TEXT, updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_distill_status ON distillations(status);
CREATE VIRTUAL TABLE IF NOT EXISTS distill_fts USING fts5(thread_id UNINDEXED, title, distillation);
CREATE TABLE IF NOT EXISTS distill_chunks (
    chunk_id TEXT PRIMARY KEY, thread_id TEXT NOT NULL, chunk_index INTEGER NOT NULL, text TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_distill_chunks_thread ON distill_chunks(thread_id);
CREATE VIRTUAL TABLE IF NOT EXISTS distill_vec
    USING vec0(chunk_id TEXT PRIMARY KEY, embedding float[{config.EMBEDDING_DIM}] distance_metric=cosine);
CREATE TABLE IF NOT EXISTS rekeyed (     -- order 017: which old archive thread id each row came from
    old_thread_id TEXT PRIMARY KEY, thread_id TEXT NOT NULL, kept INTEGER NOT NULL  -- kept 0: a newer one won
);
CREATE TABLE IF NOT EXISTS runs (
    run_id INTEGER PRIMARY KEY AUTOINCREMENT,
    started TEXT, finished TEXT, mode TEXT, model TEXT, prompt TEXT,
    planned INTEGER, distilled INTEGER, skipped INTEGER, errors INTEGER,
    input_tokens INTEGER, output_tokens INTEGER, cost_usd REAL, cap_usd REAL, stopped TEXT
);
"""


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def _same_file(a: Path, b: Path) -> bool:
    try:
        return a.expanduser().resolve() == b.expanduser().resolve()
    except OSError:
        return False


def library_store() -> Path:
    """The re-keyed store: HARVEST_LIBRARY_DISTILLATIONS, else distillations.db in the Harvest Library."""
    env = os.environ.get("HARVEST_LIBRARY_DISTILLATIONS")
    return Path(env).expanduser() if env else db.library_dir() / "distillations.db"


def _vec(con: sqlite3.Connection) -> None:
    import sqlite_vec  # only the store needs it; importing this module does not

    con.enable_load_extension(True)
    sqlite_vec.load(con)
    con.enable_load_extension(False)


def connect(path: Path | None = None, create: bool = False, readonly: bool = False) -> sqlite3.Connection:
    """Open a store (default: the library's). create=True makes it (only --rekey does); searches never create."""
    path = Path(path or library_store())
    if _same_file(path, config.ARCHIVE_PATH) or path.name == Path(config.ARCHIVE_PATH).name == "archive.db":
        raise StoreError(f"Refusing to use {path} for distillations: that's the archive. "
                         "Distillations live in their own file.")
    if not path.exists() and not create:
        raise StoreError(f"No distillations yet at {path}. Run python -m harvest_db.distillations --rekey on the Mac.")
    if readonly:
        con = sqlite3.connect(f"file:{quote(str(path))}?mode=ro", uri=True)
        _vec(con)
        con.row_factory = sqlite3.Row
        return con
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    _vec(con)
    con.row_factory = sqlite3.Row
    if create:
        con.executescript(DDL)
        meta = dict(con.execute("SELECT key, value FROM meta").fetchall())
        want = {"schema_version": SCHEMA_VERSION, "embedder": config.EMBEDDER,
                "embedding_model": config.EMBEDDING_MODEL, "embedding_dim": str(config.EMBEDDING_DIM)}
        if meta.get("embedder") and meta["embedder"] != config.EMBEDDER:
            raise StoreError(f"{path} was embedded with the {meta['embedder']!r} embedder, but "
                             f"Harvest is set to {config.EMBEDDER!r}. Use another store file.")
        con.executemany("INSERT OR REPLACE INTO meta VALUES (?, ?)", want.items())
        con.commit()
    return con


def chunk(text: str) -> list[str]:
    if len(text) <= CHUNK_CHARS:
        return [text]
    out, start = [], 0
    while start < len(text):
        out.append(text[start: start + CHUNK_CHARS])
        start += CHUNK_CHARS - CHUNK_OVERLAP
    return out


def save(con: sqlite3.Connection, row: dict) -> None:
    """Insert or replace one thread's distillation, and re-index it."""
    tid = row["thread_id"]
    old = con.execute("SELECT created_at FROM distillations WHERE thread_id = ?", (tid,)).fetchone()
    cols = ["thread_id", "title", "platform", "account", "date_start", "date_end", "message_count",
            "chars", "archive_last_ts", "status", "distillation", "model", "prompt", "focus",
            "input_tokens", "output_tokens", "cost_usd", "error", "created_at", "updated_at"]
    vals = {c: row.get(c) for c in cols}
    vals["created_at"] = old[0] if old else now()
    vals["updated_at"] = now()
    con.execute(f"INSERT OR REPLACE INTO distillations ({', '.join(cols)}) "
                f"VALUES ({', '.join('?' * len(cols))})", [vals[c] for c in cols])
    con.execute("DELETE FROM distill_fts WHERE thread_id = ?", (tid,))
    old_chunks = [r[0] for r in con.execute("SELECT chunk_id FROM distill_chunks WHERE thread_id = ?", (tid,))]
    for cid in old_chunks:
        con.execute("DELETE FROM distill_vec WHERE chunk_id = ?", (cid,))
    con.execute("DELETE FROM distill_chunks WHERE thread_id = ?", (tid,))
    text = row.get("distillation") or ""
    if row.get("status") == "done" and text:
        con.execute("INSERT INTO distill_fts (thread_id, title, distillation) VALUES (?, ?, ?)",
                    (tid, row.get("title") or "", text))
        for i, piece in enumerate(chunk(f"{row.get('title') or ''}\n{text}")):
            cid = f"{tid}:{i}"
            vec = embed(piece)
            con.execute("INSERT INTO distill_chunks VALUES (?, ?, ?, ?)", (cid, tid, i, piece))
            con.execute("INSERT INTO distill_vec (chunk_id, embedding) VALUES (?, ?)",
                        (cid, struct.pack(f"{len(vec)}f", *vec)))
    con.commit()


def status_counts(con: sqlite3.Connection) -> dict:
    return dict(con.execute("SELECT status, COUNT(*) FROM distillations GROUP BY 1").fetchall())


def get(con: sqlite3.Connection, thread_id: str):
    return con.execute("SELECT * FROM distillations WHERE thread_id = ?", (thread_id,)).fetchone()


def _fts_expr(query: str) -> str:
    """Every word quoted, so punctuation and FTS operators match literally; any word (bm25 ranks threads with more of
    them higher)."""
    return " OR ".join('"' + w.replace('"', '""') + '"' for w in re.findall(r"[\w'\-]+", query or ""))


def search_distillations(query: str, limit: int = 5) -> dict:
    limit = max(1, min(int(limit), 20))
    try:
        con = connect(readonly=True)
    except StoreError as e:
        return {"query": query, "mode": "distillations", "results": [], "error": str(e)}
    try:
        counts = status_counts(con)
        done = counts.get("done", 0)
        rank_lists = []
        # by meaning
        qv = embed(query) if (query or "").strip() else None
        rows = con.execute(
            "SELECT c.thread_id, v.distance FROM distill_vec v JOIN distill_chunks c ON c.chunk_id = v.chunk_id "
            "WHERE v.embedding MATCH ? AND k = ? ORDER BY v.distance",
            (struct.pack(f"{len(qv)}f", *qv), limit * 6)).fetchall() if done and qv else []
        rank_lists.append(("meaning", list(dict.fromkeys(r[0] for r in rows if r[1] is not None))))
        # by words
        expr = _fts_expr(query)
        words = []
        if expr and done:
            words = [r[0] for r in con.execute(
                "SELECT thread_id FROM distill_fts WHERE distill_fts MATCH ? ORDER BY bm25(distill_fts) LIMIT ?",
                (expr, limit * 6))]
        rank_lists.append(("words", list(dict.fromkeys(words))))
        score, how = {}, {}
        for name, ids in rank_lists:
            for rank, tid in enumerate(ids, 1):
                score[tid] = score.get(tid, 0.0) + 1.0 / (RRF_K + rank)
                how.setdefault(tid, []).append(name)
        top = sorted(score, key=lambda t: -score[t])[:limit]
        results = []
        for tid in top:
            r = get(con, tid)
            text = r["distillation"] or ""
            results.append({
                "thread_id": tid, "title": r["title"] or "(untitled)", "date": r["date_start"],
                "date_end": r["date_end"], "platform": r["platform"],
                "distillation": text if len(text) <= SNIPPET_CHARS else text[:SNIPPET_CHARS] + "…",
                "matched_by": how[tid],
            })
        out = {"query": query, "mode": "distillations", "results": results,
               "coverage": f"{done} threads distilled"}
        if not done:
            out["note"] = "The store has no distillations yet; use search_semantic or search_keyword."
        return out
    finally:
        con.close()


# --- order 017: re-key the old store to library sessions ---------------------------------------------------------

TO_HARVEST = {"anthropic": "claude"}


def _ro(path: Path) -> sqlite3.Connection:
    path = Path(path).expanduser()
    if not path.exists():
        raise StoreError(f"{path} is not there.")
    c = sqlite3.connect(f"file:{quote(str(path))}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    return c


def match(old: sqlite3.Row, map_con: sqlite3.Connection, lib: sqlite3.Connection) -> tuple[str | None, str]:
    """(the library session id, how) for one old distillation; (None, why) when it does not match."""
    m = map_con.execute("SELECT platform, export_id FROM sessions WHERE session_id = ?", (old["thread_id"],)).fetchone()
    if m is None or not m["export_id"]:
        return None, "not_in_map"
    platform = TO_HARVEST.get(m["platform"], m["platform"])
    s = lib.execute("SELECT platform_session_id FROM sessions WHERE platform = ? AND platform_session_id = ?",
                    (platform, m["export_id"])).fetchone()
    return (s[0], "matched") if s else (None, "not_in_library")


def rekey(old_path: Path, map_path: Path, db_path: Path, new_path: Path) -> dict:
    """Copy every distillation that matches a library session into a new store at new_path. No model call."""
    new_path = Path(new_path).expanduser()
    if new_path.exists():
        raise StoreError(f"{new_path} is there already; --rekey writes a new file only. Move it aside to redo it.")
    old, map_con, lib = connect(old_path, readonly=True), _ro(map_path), _ro(db_path)
    out = {"distillations": 0, "matched": 0, "not_in_map": 0, "not_in_library": 0, "same_session_twice": 0,
           "copied": 0, "chunks": 0}
    try:
        meta = dict(old.execute("SELECT key, value FROM meta").fetchall())
        if meta.get("embedder") and meta["embedder"] != config.EMBEDDER:
            raise StoreError(f"{old_path} was embedded with the {meta['embedder']!r} embedder, but Harvest is set to "
                             f"{config.EMBEDDER!r}; the copied vectors would not match a query.")
        best: dict[str, sqlite3.Row] = {}
        pairs = []
        for r in old.execute("SELECT * FROM distillations ORDER BY thread_id"):
            out["distillations"] += 1
            new_id, how = match(r, map_con, lib)
            out[how] += 1
            if new_id is None:
                continue
            pairs.append((r["thread_id"], new_id))
            if new_id in best:
                out["same_session_twice"] += 1
                if (r["updated_at"] or "") <= (best[new_id]["updated_at"] or ""):
                    continue
            best[new_id] = r
        new = connect(new_path, create=True)
        try:
            cols = [c[1] for c in new.execute("PRAGMA table_info(distillations)")]
            for new_id, r in sorted(best.items()):
                have = set(r.keys())
                vals = {c: r[c] if c in have else None for c in cols}
                vals["thread_id"], vals["platform"] = new_id, TO_HARVEST.get(r["platform"], r["platform"])
                new.execute(f"INSERT INTO distillations ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                            [vals[c] for c in cols])
                if r["status"] == "done" and r["distillation"]:
                    new.execute("INSERT INTO distill_fts (thread_id, title, distillation) VALUES (?, ?, ?)",
                                (new_id, r["title"] or "", r["distillation"]))
                for c in old.execute("SELECT c.chunk_index, c.text, v.embedding FROM distill_chunks c "
                                     "JOIN distill_vec v ON v.chunk_id = c.chunk_id WHERE c.thread_id = ? "
                                     "ORDER BY c.chunk_index", (r["thread_id"],)):
                    cid = f"{new_id}:{c['chunk_index']}"
                    new.execute("INSERT INTO distill_chunks VALUES (?, ?, ?, ?)", (cid, new_id, c["chunk_index"], c["text"]))
                    new.execute("INSERT INTO distill_vec (chunk_id, embedding) VALUES (?, ?)", (cid, c["embedding"]))
                    out["chunks"] += 1
                out["copied"] += 1
            new.executemany("INSERT INTO rekeyed VALUES (?, ?, ?)",
                            [(o, n, int(best[n]["thread_id"] == o)) for o, n in pairs])
            new.commit()
        finally:
            new.close()
    finally:
        old.close()
        map_con.close()
        lib.close()
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Re-key the old distillations to library sessions (order 017).")
    ap.add_argument("--rekey", action="store_true", required=True)
    ap.add_argument("--map", type=Path, required=True, help="the old map, read-only (data/map.db)")
    ap.add_argument("--from", dest="old", type=Path, default=None,
                    help="the old store, read-only (default config.DISTILL_STORE, data/distillations.db)")
    ap.add_argument("--db", help="harvest.db, read-only (default the library's)")
    ap.add_argument("--to", type=Path, default=None, help="the new store (default the library's distillations.db)")
    a = ap.parse_args(argv)
    try:
        o = rekey(a.old or config.DISTILL_STORE, a.map, db.db_path(a.db), a.to or library_store())
    except StoreError as e:
        print(f"refused: {e}", file=sys.stderr)
        return 2
    print(f"distillations {o['distillations']:,}: {o['matched']:,} matched a library session, {o['not_in_map']:,} not "
          f"in the map, {o['not_in_library']:,} not in harvest.db, {o['same_session_twice']:,} a second one for the "
          f"same session (the newer kept); {o['copied']:,} copied with {o['chunks']:,} chunks")
    return 0


if __name__ == "__main__":
    sys.exit(main())
