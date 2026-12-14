"""Summaries in harvest.db (order 014): the free Claude export summaries and the paid ones in the spend store.

    python -m harvest_db.summaries [--db PATH] [--spend PATH] [--no-spend]
    python -m harvest_db.summaries --coverage [--db PATH]

The first form adds one summary per Claude session whose platform_summary is not empty (source claude-export, recipe
export, generated_at the session's updated_at), then lands every spend-store result harvest.db lacks (summary, topics,
topic messages), matched by platform and the export's own ids. The spend store is opened read-only and never changed.
Insert-only and repeatable: a second run adds nothing. Ids are made as the old map's stn/summaries.py made them, with the
old map's platform names, so a summary has the same id it had in map.db.

A topic message harvest.db lacks is dropped from the topic and counted; a session it lacks is counted. Search sees the
summaries once `python -m harvest_db.embed` has made their chunks (stream summary, source_kind summary).
--coverage prints counts only: sessions with a summary by source, and without, per platform.
"""

import argparse
import hashlib
import json
import sqlite3
import sys
from pathlib import Path

import config
from harvest_db import db

EXPORT_SOURCE = "claude-export"
EXPORT_RECIPE = "export"
# The old map and the spend store say anthropic where harvest.db says claude.
TO_HARVEST = {"anthropic": "claude", "claude": "claude", "chatgpt": "chatgpt"}
TO_MAP = {"claude": "anthropic"}

# The newest summary per session and source (the same rule as stn/summaries.py's CURRENT_SQL).
CURRENT_SQL = """
SELECT ss.* FROM session_summaries ss
WHERE NOT EXISTS (
    SELECT 1 FROM session_summaries o
    WHERE o.session_key = ss.session_key AND o.source = ss.source
      AND (COALESCE(o.generated_at, '') > COALESCE(ss.generated_at, '')
           OR (COALESCE(o.generated_at, '') = COALESCE(ss.generated_at, '') AND o.summary_id > ss.summary_id)))
"""


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def summary_id_for(platform: str, session_export_id: str, source: str, recipe: str, text_sha: str) -> str:
    """The same id stn/summaries.py gave (order 017 moved it here): platform is the old map's name (anthropic)."""
    key = "\x1f".join((platform or "", session_export_id or "", source, recipe, text_sha))
    return "sum_" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]


def _store_topics(conn, summary_id, skey, topics, parent_id, have) -> tuple[int, int]:
    """(topics written, message links dropped because harvest.db lacks the message)."""
    n = dropped = 0
    for i, t in enumerate(topics or []):
        tid = f"{parent_id}.{i}" if parent_id else f"{summary_id}:t{i}"
        conn.execute("INSERT INTO summary_topics (topic_id, summary_id, ordinal, parent_topic_id, title, text) "
                     "VALUES (?, ?, ?, ?, ?, ?)", (tid, summary_id, i, parent_id, t.get("title"), t.get("text")))
        n += 1
        for mid in dict.fromkeys(t.get("messages") or []):
            mk = have.get(mid)
            if mk is None:
                dropped += 1
                continue
            conn.execute("INSERT OR IGNORE INTO summary_topic_messages (topic_id, message_key) VALUES (?, ?)",
                         (tid, mk))
        sn, sd = _store_topics(conn, summary_id, skey, t.get("subtopics"), tid, have)
        n, dropped = n + sn, dropped + sd
    return n, dropped


def add_summary(conn, session_key: int, source: str, recipe: str, generated_at: str | None, text: str,
                topics: list[dict] | None = None) -> tuple[str, bool, int]:
    """Store one summary, insert-only. Returns (summary id, True if new, topic links dropped). Not committed."""
    if not text or not text.strip():
        raise ValueError("An empty summary is not stored.")
    s = conn.execute("SELECT platform, platform_session_id FROM sessions WHERE session_key = ?",
                     (session_key,)).fetchone()
    if s is None:
        raise ValueError(f"No session {session_key}.")
    tsha = sha256_text(text)
    row = conn.execute("SELECT summary_id FROM session_summaries WHERE session_key = ? AND source = ? AND recipe = ? "
                       "AND text_sha256 = ?", (session_key, source, recipe, tsha)).fetchone()
    if row:
        return row[0], False, 0
    sid = summary_id_for(TO_MAP.get(s[0], s[0]), s[1], source, recipe, tsha)
    have = {m: k for m, k in conn.execute("SELECT platform_message_id, message_key FROM messages WHERE session_key = ?",
                                          (session_key,))}
    conn.execute("INSERT INTO session_summaries (summary_id, session_key, platform, platform_session_id, source, "
                 "recipe, generated_at, text, text_sha256) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                 (sid, session_key, s[0], s[1], source, recipe, generated_at, text, tsha))
    _n, dropped = _store_topics(conn, sid, session_key, topics, None, have)
    return sid, True, dropped


def topics_of(conn, summary_id: str) -> list[dict]:
    """A summary's topics as a tree: title, text, messages (platform message ids, in seq order), subtopics."""
    rows = conn.execute("SELECT * FROM summary_topics WHERE summary_id = ? ORDER BY topic_id", (summary_id,)).fetchall()
    mids: dict[str, list[str]] = {}
    for tid, mid in conn.execute(
            "SELECT tm.topic_id, m.platform_message_id FROM summary_topic_messages tm JOIN summary_topics t "
            "USING (topic_id) JOIN messages m USING (message_key) WHERE t.summary_id = ? "
            "ORDER BY tm.topic_id, m.seq IS NULL, m.seq, m.message_key", (summary_id,)):
        mids.setdefault(tid, []).append(mid)
    nodes = {r["topic_id"]: {"title": r["title"], "text": r["text"], "messages": mids.get(r["topic_id"], []),
                             "subtopics": []} for r in rows}
    roots: list[dict] = []
    for r in sorted(rows, key=lambda r: (r["parent_topic_id"] or "", r["ordinal"])):
        (nodes[r["parent_topic_id"]]["subtopics"] if r["parent_topic_id"] in nodes else roots).append(nodes[r["topic_id"]])
    return roots


def load_export(conn) -> dict:
    """One summary per Claude session whose platform_summary is not empty. Commits."""
    out = {"claude_sessions": 0, "with_export_summary": 0, "new": 0}
    for r in conn.execute("SELECT session_key, updated_at, platform_summary FROM sessions WHERE platform = 'claude' "
                          "ORDER BY session_key").fetchall():
        out["claude_sessions"] += 1
        text = r[2]
        if not text or not text.strip():
            continue
        out["with_export_summary"] += 1
        out["new"] += int(add_summary(conn, r[0], EXPORT_SOURCE, EXPORT_RECIPE, r[1], text)[1])
    conn.commit()
    return out


def open_spend(path: Path) -> sqlite3.Connection | None:
    """The spend store, read-only (mode=ro): never created, never written. None when it is not there."""
    path = Path(path).expanduser()
    if not path.exists():
        return None
    c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    return c


def land_spend(conn, spend_con) -> dict:
    """Every spend-store result harvest.db lacks, in result_id order. Commits."""
    out = {"results": 0, "landed": 0, "already_there": 0, "sessions_missing": 0, "links_dropped": 0,
           "unknown_platform": 0}
    for r in spend_con.execute("SELECT * FROM results ORDER BY result_id"):
        out["results"] += 1
        platform = TO_HARVEST.get(r["platform"])
        if platform is None:
            out["unknown_platform"] += 1
            continue
        s = conn.execute("SELECT session_key FROM sessions WHERE platform = ? AND platform_session_id = ?",
                         (platform, r["session_export_id"])).fetchone()
        if s is None:
            out["sessions_missing"] += 1
            continue
        _sid, new, dropped = add_summary(conn, s[0], r["model"], r["recipe"], r["generated_at"], r["text"],
                                         json.loads(r["topics_json"] or "[]"))
        out["landed" if new else "already_there"] += 1
        out["links_dropped"] += dropped
    conn.commit()
    return out


def coverage(conn) -> dict:
    """Counts only: per platform, sessions, with a summary (by source), without, and without that have no messages."""
    out = {}
    for platform, n, with_, empty in conn.execute(
            "SELECT s.platform, COUNT(*), "
            "SUM(EXISTS (SELECT 1 FROM session_summaries ss WHERE ss.session_key = s.session_key)), "
            "SUM(NOT EXISTS (SELECT 1 FROM session_summaries ss WHERE ss.session_key = s.session_key) "
            "    AND NOT EXISTS (SELECT 1 FROM messages m WHERE m.session_key = s.session_key)) "
            "FROM sessions s GROUP BY 1 ORDER BY 1"):
        out[platform] = {"sessions": n, "with_a_summary": with_, "without": n - with_, "without_no_messages": empty,
                         "by_source": dict(conn.execute(
                             "SELECT source, COUNT(DISTINCT session_key) FROM session_summaries WHERE platform = ? "
                             "GROUP BY 1 ORDER BY 1", (platform,)).fetchall())}
    totals = conn.execute("SELECT (SELECT COUNT(*) FROM session_summaries), (SELECT COUNT(*) FROM summary_topics), "
                          "(SELECT COUNT(*) FROM summary_topic_messages)").fetchone()
    return {"platforms": out, "summaries": totals[0], "topics": totals[1], "topic_messages": totals[2]}


def print_coverage(cov: dict) -> None:
    print(f"summaries {cov['summaries']:,}, topics {cov['topics']:,}, topic messages {cov['topic_messages']:,}")
    for p, c in cov["platforms"].items():
        srcs = ", ".join(f"{s} {n:,}" for s, n in c["by_source"].items()) or "none"
        print(f"  {p}: {c['sessions']:,} sessions, {c['with_a_summary']:,} with a summary ({srcs}), "
              f"{c['without']:,} without ({c['without_no_messages']:,} of them have no messages)")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--db", help="harvest.db (default ~/HarvestLibrary/harvest.db, or HARVEST_DB)")
    ap.add_argument("--spend", help="spend store, read-only (default ~/.harvest/spend.db, or HARVEST_SPEND_STORE)")
    ap.add_argument("--no-spend", action="store_true", help="only the Claude export summaries")
    ap.add_argument("--coverage", action="store_true", help="print counts only; change nothing")
    a = ap.parse_args(argv)
    conn = db.connect(db.db_path(a.db))
    try:
        if not a.coverage:
            e = load_export(conn)
            print(f"export summaries: {e['with_export_summary']:,} of {e['claude_sessions']:,} Claude sessions "
                  f"have one; {e['new']:,} new")
            if not a.no_spend:
                path = Path(a.spend).expanduser() if a.spend else config.SPEND_STORE
                sc = open_spend(path)
                if sc is None:
                    print(f"spend store: none at {path}; nothing landed")
                else:
                    try:
                        o = land_spend(conn, sc)
                    finally:
                        sc.close()
                    print(f"spend store: {o['results']:,} results; {o['landed']:,} landed, "
                          f"{o['already_there']:,} already there, {o['sessions_missing']:,} sessions not in harvest.db, "
                          f"{o['links_dropped']:,} topic links dropped, {o['unknown_platform']:,} unknown platform")
        print_coverage(coverage(conn))
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
