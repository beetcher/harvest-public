"""Which export last held each record, what moved, what went missing (order 011).

    python -m harvest_db.reconcile [--db PATH] [--versions]

Rebuilds record_seen and session_moves from import_records, session_states and each import's export_stamp.
"Newest" goes by the export's own date (export_stamp), then import_id, so an older export imported afterwards
never moves anything backwards. Order 033: an import with no export date is not the oldest: it is ordered after
every dated import of its platform, then by import_id (the order it was imported in). A record an earlier export held and a newer one lacks is marked absent since that
newer import; nothing is removed and search does not look at the mark. Order 012: only a newer import that carries
the record's kind can mark it absent (a Claude projects zip never marks a session absent; platforms never mix).

Backfill for imports made before order 011 (import 1 on the Mac): what they held is taken from first_import_id,
their export_stamp from the newest session update they carried, and every member with no role gets its finding.
Same input, same rows: no wall-clock stamps. The importer runs this after every import.
"""

import argparse
import sys
from pathlib import PurePosixPath

from harvest_db import db

CLASSES = ("new", "grown", "changed", "same")   # was stn.ingest.CLASSES

TABLES = {"sessions": "session_key", "messages": "message_key", "artifacts": "artifact_key",
          "projects": "project_key"}


def member_pattern(name: str) -> str:
    """The pattern a member is reported under: its top folder (if any) and its extension, e.g. notes/*.txt."""
    p = PurePosixPath(name)
    folder = p.parts[0] + "/" if len(p.parts) > 1 else ""
    return f"{folder}*{p.suffix.lower() or '(no extension)'}"


def backfill(conn) -> dict:
    out = {"imports_backfilled": 0, "findings_added": 0, "stamps_filled": 0}
    for (iid,) in conn.execute("SELECT import_id FROM imports WHERE status='done' ORDER BY import_id").fetchall():
        if conn.execute("SELECT 1 FROM import_records WHERE import_id=? LIMIT 1", (iid,)).fetchone() is None:
            before = conn.total_changes
            for tbl, key in TABLES.items():
                conn.execute(f"INSERT OR IGNORE INTO import_records SELECT ?, {key}, ? FROM {tbl} "
                             "WHERE first_import_id=?", (tbl, iid, iid))
            conn.execute("INSERT OR IGNORE INTO session_states SELECT session_key, ?, title, project_key FROM sessions "
                         "WHERE first_import_id=?", (iid, iid))
            if conn.total_changes > before:   # order 012: a Claude zip that holds no records is not counted
                out["imports_backfilled"] += 1
        stamp = conn.execute("SELECT export_stamp FROM imports WHERE import_id=?", (iid,)).fetchone()[0]
        if stamp is None:
            e = conn.execute("SELECT MAX(s.updated_epoch) FROM sessions s JOIN import_records r ON r.tbl='sessions' "
                             "AND r.record_key=s.session_key WHERE r.import_id=?", (iid,)).fetchone()[0]
            if e is not None:
                from harvest_db.import_zip import _iso
                conn.execute("UPDATE imports SET export_stamp=? WHERE import_id=?", (_iso(e), iid))
                out["stamps_filled"] += 1
        for (name,) in conn.execute(
                "SELECT member_path FROM export_members m WHERE import_id=? AND role='unknown' AND NOT EXISTS "
                "(SELECT 1 FROM shape_findings f WHERE f.import_id=m.import_id AND f.path=m.member_path)",
                (iid,)).fetchall():
            sev = "warn" if name.endswith(".json") else "info"
            conn.execute("INSERT OR IGNORE INTO shape_findings VALUES (?,?,?,?,?,?)",
                         (iid, name, "new_file", member_pattern(name), 1, sev))
            out["findings_added"] += 1
    return out


def ranked(conn) -> list[tuple[int, str]]:
    """(import_id, platform) of every finished import, oldest export first within each platform. Order 033: an
    import with no export date goes after the dated ones, by import_id, never first."""
    return [(r[0], r[1]) for r in conn.execute(
        "SELECT import_id, platform FROM imports WHERE status='done' "
        "ORDER BY platform, export_stamp IS NULL OR export_stamp = '', export_stamp, import_id")]


def categories(platform: str, layout: str | None) -> list[str]:
    """What kinds of record an import carries (order 012). A ChatGPT export carries everything, as one kind. A Claude
    zip carries the categories its layout names (claude.conversations, claude.projects, claude.conversations+...)."""
    if platform != "claude":
        return [platform]
    return (layout or "").split(".", 1)[-1].split("+")


# The kind a record belongs to: only a later import that carries that kind can mark it absent. Order 027: the
# sessions read from Claude Code cloud files (harvest_db.claude_cloud.KINDS) belong to claude_code_cloud.
RECORD_KIND = """CASE WHEN b.platform <> 'claude' THEN b.platform
     WHEN g.tbl = 'sessions' THEN (SELECT CASE WHEN kind IN ('code_session', 'channel', 'channel_thread')
                  THEN 'claude_code_cloud' ELSE 'conversations' END FROM sessions WHERE session_key = g.record_key)
     WHEN g.tbl = 'messages' THEN (SELECT CASE WHEN s.kind IN ('code_session', 'channel', 'channel_thread')
                  THEN 'claude_code_cloud' ELSE 'conversations' END FROM messages m JOIN sessions s
                  USING (session_key) WHERE m.message_key = g.record_key)
     WHEN g.tbl = 'projects' THEN 'projects'
     ELSE (SELECT CASE origin WHEN 'project_file' THEN 'projects' WHEN 'claude_artifact' THEN 'frames'
                  ELSE 'conversations' END FROM artifacts WHERE artifact_key = g.record_key) END"""


def rebuild(conn) -> None:
    order = ranked(conn)
    conn.execute("DROP TABLE IF EXISTS temp.rank")
    conn.execute("DROP TABLE IF EXISTS temp.carries")
    conn.execute("CREATE TEMP TABLE rank (import_id INTEGER PRIMARY KEY, platform TEXT, pos INTEGER)")
    conn.execute("CREATE TEMP TABLE carries (import_id INTEGER, kind TEXT, pos INTEGER, platform TEXT, "
                 "PRIMARY KEY (kind, pos))")
    for i, (iid, plat) in enumerate(order):
        conn.execute("INSERT INTO temp.rank VALUES (?,?,?)", (iid, plat, i))
        layout = conn.execute("SELECT layout FROM imports WHERE import_id=?", (iid,)).fetchone()[0]
        for kind in categories(plat, layout):
            conn.execute("INSERT OR IGNORE INTO temp.carries VALUES (?,?,?,?)", (iid, kind, i, plat))
    conn.execute("DELETE FROM record_seen")
    conn.execute(f"""
        INSERT INTO record_seen
        WITH g AS (SELECT r.tbl, r.record_key, MIN(k.pos) mn, MAX(k.pos) mx
                   FROM import_records r JOIN temp.rank k USING (import_id) GROUP BY r.tbl, r.record_key),
             w AS (SELECT g.tbl, g.record_key, a.import_id first_id, b.import_id last_id, b.pos last_pos,
                          b.platform, {RECORD_KIND} kind
                   FROM g JOIN temp.rank a ON a.pos = g.mn JOIN temp.rank b ON b.pos = g.mx)
        SELECT w.tbl, w.record_key, w.first_id, w.last_id,
               (SELECT c.import_id FROM temp.carries c WHERE c.kind = w.kind AND c.platform = w.platform
                AND c.pos > w.last_pos ORDER BY c.pos LIMIT 1)
        FROM w ORDER BY w.tbl, w.record_key""")
    conn.execute("DELETE FROM session_moves")
    pos = {iid: i for i, (iid, _) in enumerate(order)}
    pid = dict(conn.execute("SELECT project_key, platform_project_id FROM projects").fetchall())
    prev: dict[int, tuple] = {}
    states = conn.execute("SELECT session_key, import_id, title, project_key FROM session_states").fetchall()
    for skey, iid, title, pkey in sorted((s for s in states if s[1] in pos), key=lambda s: (s[0], pos[s[1]])):
        if skey in prev:
            old_title, old_p = prev[skey]
            if (old_title or "") != (title or ""):
                conn.execute("INSERT INTO session_moves VALUES (?,?,?,?,?)", (skey, iid, "title", old_title, title))
            if old_p != pkey:
                conn.execute("INSERT INTO session_moves VALUES (?,?,?,?,?)",
                             (skey, iid, "project", pid.get(old_p), pid.get(pkey)))
        prev[skey] = (title, pkey)
    conn.execute("DROP TABLE temp.rank")
    conn.execute("DROP TABLE temp.carries")


def classes(conn, import_id: int) -> dict:
    """new / grown / changed / same for the sessions one import held, against the exports older than it."""
    out = dict.fromkeys(CLASSES, 0)
    rows = conn.execute("SELECT s.session_key, s.platform || ':' || s.platform_session_id, rs.first_import_id "
                        "FROM import_records r JOIN sessions s ON s.session_key=r.record_key "
                        "JOIN record_seen rs ON rs.tbl='sessions' AND rs.record_key=r.record_key "
                        "WHERE r.tbl='sessions' AND r.import_id=?", (import_id,)).fetchall()
    grown = {r[0] for r in conn.execute(
        "SELECT DISTINCT m.session_key FROM import_records r JOIN messages m ON m.message_key=r.record_key "
        "JOIN record_seen rs ON rs.tbl='messages' AND rs.record_key=r.record_key "
        "WHERE r.tbl='messages' AND r.import_id=? AND rs.first_import_id=?", (import_id, import_id))}
    refs = [r[0] for r in conn.execute("SELECT record_ref FROM raw_versions WHERE import_id=? AND tbl IN "
                                       "('sessions', 'messages')", (import_id,))]
    changed = {":".join(ref.split(":")[:2]) for ref in refs}
    for skey, ref, first in rows:
        if first == import_id:
            out["new"] += 1
        elif skey in grown:
            out["grown"] += 1
        elif ref in changed:
            out["changed"] += 1
        else:
            out["same"] += 1
    return out


def reconcile(conn, out=print) -> dict:
    b = backfill(conn)
    rebuild(conn)
    conn.commit()
    q = lambda sql: conn.execute(sql).fetchone()[0]
    summary = {**b,
               **{f"{t}_seen": q(f"SELECT COUNT(*) FROM record_seen WHERE tbl='{t}'") for t in TABLES},
               **{f"{t}_absent": q(f"SELECT COUNT(*) FROM record_seen WHERE tbl='{t}' AND absent_since_import_id "
                                   "IS NOT NULL") for t in TABLES},
               "session_moves": q("SELECT COUNT(*) FROM session_moves"),
               "sessions_with_versions": q("SELECT COUNT(*) FROM session_versions WHERE session_versions > 1 "
                                           "OR message_versions > 0")}
    for k, v in summary.items():
        out(f"  {k}: {v:,}")
    for iid, plat in ranked(conn):
        stamp = conn.execute("SELECT export_stamp FROM imports WHERE import_id=?", (iid,)).fetchone()[0]
        c = classes(conn, iid)
        out(f"  import {iid} ({plat}, export {stamp}): " + ", ".join(f"{k} {v:,}" for k, v in c.items()))
    return summary


def print_versions(conn, out=print) -> None:
    rows = conn.execute("SELECT session_key, platform_session_id, session_versions, message_versions FROM "
                        "session_versions WHERE session_versions > 1 OR message_versions > 0 "
                        "ORDER BY session_key").fetchall()
    out(f"sessions with more than one version: {len(rows):,}")
    for r in rows:
        out(f"  session {r[0]}: {r[2]} session version(s), {r[3]} changed message version(s)")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m harvest_db.reconcile", description=__doc__.split("\n")[0])
    ap.add_argument("--db", help="harvest.db (default ~/HarvestLibrary/harvest.db, or HARVEST_DB)")
    ap.add_argument("--versions", action="store_true", help="also list each session that has more than one version")
    a = ap.parse_args(argv)
    conn = db.connect(db.db_path(a.db))
    try:
        print("reconcile:")
        reconcile(conn)
        if a.versions:
            print_versions(conn)
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
