"""Search over harvest.db chunks: meaning and keyword, one result per session (orders 008 and 013).

    python -m harvest_db.search "question" [-n 10] [--mode meaning|keyword|both] [--mine] [--recipe PATH]
                                [--db PATH] [--json]

Meaning: embeds the question with the recipe's model (and its query prefix) and scans every chunk vector with numpy.
Keyword: the chunks_fts and titles_fts indexes; works without loading the model. Both (the default): the two rankings
combined by reciprocal rank fusion. Hits are grouped by session: each result is a session's best chunk, how many of
its chunks matched, its message ids, a snippet, linked files marked present or missing, and whether it was found by
meaning, keyword or both. -n counts sessions.

Order 014: the summary chunks (stream summary, made by embed from harvest.db's summaries) are searched with the
exchange stream, not with --mine. A session still counts once; matched_summary says a summary chunk matched.

Order 033: the harness chunks (stream harness: what the Claude Code channel harness fed a cloud session) are searched
with the exchange stream too, never with --mine. A hit whose shown chunk is harness text says so (harness_text).
"""

import argparse
import json
import re
import sqlite3
import sys

import numpy as np

from harvest_db import db, embed

MODES = ("meaning", "keyword", "both")
POOL = 200        # chunks taken from each ranking before grouping; "matched" counts a session's chunks in it
RRF_K = 60        # reciprocal rank fusion constant


def _in(streams) -> str:
    return ",".join("?" * len(streams))


def meaning_ranked(conn, recipe, question, streams, emb) -> list[tuple[int, int, float]]:
    """(chunk_key, session_key, cosine), best first, at most POOL."""
    rows = conn.execute(
        "SELECT c.chunk_key, c.session_key, e.vector FROM chunks c JOIN embeddings e USING (chunk_key) "
        f"WHERE c.recipe=? AND c.stream IN ({_in(streams)}) AND e.model_id=?",
        (recipe["name"], *streams, emb.model_id)).fetchall()
    if not rows:
        return []
    m = np.vstack([np.frombuffer(r[2], dtype="<f4") for r in rows])
    q = embed.normalize(emb.encode([emb.query_prefix + question]))[0]
    scores = m @ q
    top = np.argsort(-scores, kind="stable")[:POOL]
    return [(rows[i][0], rows[i][1], float(scores[i])) for i in top]


def fts_query(question: str) -> str | None:
    """Plain words only, each quoted, joined by OR: quotes, operators and odd marks can't break the query."""
    words = re.findall(r"[^\W_]+", question)
    return " OR ".join(f'"{w}"' for w in words) if words else None


def keyword_ranked(conn, recipe, question, streams) -> tuple[list[tuple[int, int, float]], list[int]]:
    """(chunk hits (chunk_key, session_key, bm25), title hits [session_key]), best first."""
    q = fts_query(question)
    if not q:
        return [], []
    try:
        chunks = conn.execute(
            "SELECT c.chunk_key, c.session_key, bm25(chunks_fts) AS r FROM chunks_fts "
            f"JOIN chunks c ON c.chunk_key = chunks_fts.rowid WHERE chunks_fts MATCH ? AND c.recipe=? "
            f"AND c.stream IN ({_in(streams)}) ORDER BY r, c.chunk_key LIMIT ?",
            (q, recipe["name"], *streams, POOL)).fetchall()
        titles = conn.execute("SELECT rowid FROM titles_fts WHERE titles_fts MATCH ? ORDER BY bm25(titles_fts), rowid "
                              "LIMIT ?", (q, POOL)).fetchall()
    except sqlite3.OperationalError:
        return [], []
    return [(r[0], r[1], float(r[2])) for r in chunks], [r[0] for r in titles]


def search(conn, recipe, question: str, n: int = 10, mine: bool = False, emb=None, mode: str = "both") -> list[dict]:
    if mode not in MODES:
        raise ValueError(f"mode must be one of {', '.join(MODES)}")
    stream = "mine" if mine else "exchange"
    # order 014: summaries are not his own words; order 033: nor is harness text
    streams = (stream,) if mine else (stream, "summary", "harness")
    meaning = keyword = []
    titles: list[int] = []
    if mode in ("meaning", "both"):
        meaning = meaning_ranked(conn, recipe, question, streams, emb or embed.embedder(recipe))
    if mode in ("keyword", "both"):
        keyword, titles = keyword_ranked(conn, recipe, question, streams)

    sessions: dict[int, dict] = {}

    def entry(skey):
        return sessions.setdefault(skey, {"score": 0.0, "by": set(), "best": None, "chunks": set(),
                                          "first_seen": len(sessions)})

    for label, ranked in (("meaning", meaning), ("keyword", keyword)):
        seen = set()
        for ck, skey, _ in ranked:
            e = entry(skey)
            e["chunks"].add(ck)
            e["by"].add(label)
            if skey in seen:
                continue
            seen.add(skey)
            srank = len(seen)          # the session's rank in this list: by its best chunk
            e["score"] += 1.0 / (RRF_K + srank)
            if e["best"] is None:      # meaning comes first, so its best chunk is shown when it has one
                e["best"] = ck
    for srank, skey in enumerate(titles, 1):
        e = entry(skey)
        e["by"].add("keyword")
        e["score"] += 1.0 / (RRF_K + srank)
    out = []
    for skey, e in sorted(sessions.items(), key=lambda kv: (-kv[1]["score"], kv[1]["first_seen"])):
        best = e["best"]
        if best is None:        # found by title only: the session's first chunk in this stream
            # order 033: a Claude Code session with only harness chunks shows its first harness chunk
            alt = (stream,) if mine else (stream, "harness")
            row = conn.execute(f"SELECT chunk_key FROM chunks WHERE session_key=? AND recipe=? AND stream IN "
                               f"({_in(alt)}) ORDER BY stream <> ?, chunk_key LIMIT 1",
                               (skey, recipe["name"], *alt, stream)).fetchone()
            if not row:
                continue
            best = row[0]
        h = hit(conn, best, e["score"])
        h["found_by"] = "both" if len(e["by"]) == 2 else next(iter(e["by"]))
        h["matched_chunks"] = len(e["chunks"])
        ck = sorted(e["chunks"])
        h["matched_summary"] = bool(ck) and conn.execute(
            f"SELECT 1 FROM chunks WHERE chunk_key IN ({_in(ck)}) AND stream='summary' LIMIT 1", ck).fetchone() is not None
        out.append(h)
        if len(out) >= n:
            break
    return out


def hit(conn, chunk_key: int, score: float) -> dict:
    c = conn.execute(
        "SELECT c.chunk_id, c.text, c.stream, s.platform, s.platform_session_id, s.title, s.created_at "
        "FROM chunks c JOIN sessions s USING (session_key) WHERE c.chunk_key=?", (chunk_key,)).fetchone()
    msgs = conn.execute(
        "SELECT m.message_key, m.platform_message_id, m.role, m.created_at FROM chunk_messages cm "
        "JOIN messages m USING (message_key) WHERE cm.chunk_key=? ORDER BY m.seq", (chunk_key,)).fetchall()
    keys = [r["message_key"] for r in msgs]
    files = conn.execute(
        f"SELECT DISTINCT a.platform_file_id, a.name, a.kind, a.status, l.link_kind FROM artifact_links l "
        f"JOIN artifacts a USING (artifact_key) WHERE l.message_key IN ({','.join('?' * len(keys))}) "
        f"ORDER BY a.artifact_key", keys).fetchall() if keys else []
    text = " ".join(c["text"].split())
    return {"score": round(score, 4), "chunk_id": c["chunk_id"], "stream": c["stream"],
            "harness_text": c["stream"] == "harness", "platform": c["platform"],
            "session_id": c["platform_session_id"], "title": c["title"],
            "date": (msgs[0]["created_at"] if msgs and msgs[0]["created_at"] else c["created_at"]),
            "message_ids": [r["platform_message_id"] for r in msgs],
            "snippet": text[:240] + ("..." if len(text) > 240 else ""),
            "files": [{"id": f["platform_file_id"], "name": f["name"], "kind": f["kind"], "status": f["status"],
                       "link": f["link_kind"]} for f in files]}


def show(hits: list[dict]) -> None:
    if not hits:
        print("no hits (has `python -m harvest_db.embed` run for this recipe and model?)")
    for i, h in enumerate(hits, 1):
        print(f"{i}. {h['score']:.4f}  {h['title'] or '(untitled)'}  [{h['session_id']}]  {h['date'] or ''}")
        print(f"   found by {h['found_by']}; {h['matched_chunks']} matching chunk(s)"
              f"{'; matched on the summary' if h.get('matched_summary') else ''}; "
              f"messages: {', '.join(h['message_ids'])}")
        print(f"   {'(harness text, not your words) ' if h.get('harness_text') else ''}{h['snippet']}")
        for f in h["files"]:
            print(f"   file: {f['name'] or f['id']} ({f['kind']}, {f['status']}, {f['link']})")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("question")
    ap.add_argument("-n", type=int, default=10, help="sessions to show")
    ap.add_argument("--mode", choices=MODES, default="both", help="meaning, keyword or both (default)")
    ap.add_argument("--mine", action="store_true", help="search only Todd's own words")
    ap.add_argument("--recipe", help="recipe file (default recipes/exchange-v1.toml)")
    ap.add_argument("--db", help="harvest.db (default ~/HarvestLibrary/harvest.db, or HARVEST_DB); the derived file sits beside it")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    recipe = db.load_recipe(a.recipe)
    conn = db.connect(db.db_path(a.db))
    try:
        hits = search(conn, recipe, a.question, a.n, a.mine, mode=a.mode)
    finally:
        conn.close()
    print(json.dumps(hits, indent=2, ensure_ascii=False)) if a.json else show(hits)
    return 0


if __name__ == "__main__":
    sys.exit(main())
