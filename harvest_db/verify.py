"""Check the Harvest Library without changing it (order 011).

    python -m harvest_db.verify [--db PATH]

Checks that every stored file hashes to its name, every blobs row has its file, every import's members are all
accounted for, no message is without its session, and the derived counts agree with the faithful tables. Prints
counts, exits 1 on any failure. Opens both database files read-only; writes nothing.
"""

import argparse
import hashlib
import json
import os
import sqlite3
import sys
from pathlib import Path

from harvest_db import db, files


def walk(root_path: Path):
    """Every file under a root, as (relpath, Path), sorted. Hidden files included (was stn.catalog.walk)."""
    root_path = Path(root_path)
    out = []
    for dirpath, dirnames, filenames in os.walk(root_path):
        dirnames.sort()
        for n in sorted(filenames):
            p = Path(dirpath, n)
            if p.is_file():
                out.append((p.relative_to(root_path).as_posix(), p))
    return out


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()

KNOWN_ROLES = {"conversations", "side_file", "blob", "viewer", "manifest", "unknown"}


def open_ro(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    derived = db.derived_path(path)
    if derived.exists():
        conn.execute("ATTACH DATABASE ? AS derived", (f"file:{derived}?mode=ro",))
    return conn


def has(conn, table: str, schema: str = "main") -> bool:
    try:
        return conn.execute(f"SELECT 1 FROM {schema}.sqlite_master WHERE name=?", (table,)).fetchone() is not None
    except sqlite3.OperationalError:
        return False


def check(conn, root: Path | None = None, out=print) -> list[str]:
    """Every failure, as a line. Empty means the library passed."""
    fail: list[str] = []
    q = lambda sql, *a: conn.execute(sql, a).fetchone()[0]
    root = root or files.store_dir()

    # 1. every stored file hashes to its name
    stored, bad, partial = 0, 0, 0
    names = set()
    if root.exists():
        for rel, path in walk(root):
            name = Path(rel).name
            if name.endswith(".partial"):
                partial += 1
                fail.append(f"left-over partial file in the store: {rel}")
                continue
            stored += 1
            names.add(name)
            if Path(rel).parent.name != name[:2] or sha256_of(path) != name:
                bad += 1
                fail.append(f"stored file does not hash to its name: {rel}")
    out(f"  stored files: {stored:,} (bad {bad:,}, partial {partial:,})")

    # 2. every blobs row has its file
    blobs = conn.execute("SELECT sha256, size, first_import_id FROM blobs").fetchall()
    missing: dict[int, int] = {}
    for sha, size, iid in blobs:
        p = files.blob_path(sha, root)
        if sha not in names or not p.exists():
            missing[iid] = missing.get(iid, 0) + 1
        elif p.stat().st_size != size:
            fail.append(f"stored file {sha[:12]} is {p.stat().st_size:,} bytes, blobs says {size:,}")
    out(f"  blobs: {len(blobs):,}, without a stored file {sum(missing.values()):,}")
    for iid, n in sorted(missing.items()):
        fail.append(f"{n:,} blobs first seen in import {iid} are not in the file store "
                    f"(python -m harvest_db.files --import {iid})")

    # 3. every import's members accounted for
    for iid, counts_js in conn.execute("SELECT import_id, counts_json FROM imports WHERE status='done' "
                                       "ORDER BY import_id").fetchall():
        n = q("SELECT COUNT(*) FROM export_members WHERE import_id=?", iid)
        want = (json.loads(counts_js) if counts_js else {}).get("export_members")
        roles = dict(conn.execute("SELECT role, COUNT(*) FROM export_members WHERE import_id=? GROUP BY role",
                                  (iid,)).fetchall())
        out(f"  import {iid}: {n:,} members " + ", ".join(f"{k} {v:,}" for k, v in sorted(roles.items())))
        if want is not None and want != n:
            fail.append(f"import {iid}: {n:,} members recorded, the import counted {want:,}")
        odd = sorted(set(roles) - KNOWN_ROLES)
        if odd:
            fail.append(f"import {iid}: members with no known role: {', '.join(map(str, odd))}")
        unreported = q("SELECT COUNT(*) FROM export_members m WHERE import_id=? AND role='unknown' AND NOT EXISTS "
                       "(SELECT 1 FROM shape_findings f WHERE f.import_id=m.import_id AND f.path=m.member_path)", iid)
        if unreported:
            fail.append(f"import {iid}: {unreported:,} members with role unknown and no finding "
                        "(python -m harvest_db.reconcile reports them)")
        noblob = q("SELECT COUNT(*) FROM export_members m WHERE import_id=? AND role='blob' AND (sha256 IS NULL OR "
                   "NOT EXISTS (SELECT 1 FROM blobs b WHERE b.sha256=m.sha256))", iid)
        if noblob:
            fail.append(f"import {iid}: {noblob:,} blob members without a blobs row")

    # 4. no message without its session (and no link without its turn)
    for label, sql in (
            ("messages without their session", ("SELECT COUNT(*) FROM messages m LEFT JOIN sessions s USING "
                                               "(session_key) WHERE s.session_key IS NULL")),
            ("message parts without their message", ("SELECT COUNT(*) FROM message_parts p LEFT JOIN messages m "
                                                   "USING (message_key) WHERE m.message_key IS NULL")),
            ("artifact links without their message", ("SELECT COUNT(*) FROM artifact_links l LEFT JOIN messages m "
                                                    "USING (message_key) WHERE m.message_key IS NULL"))):
        n = q(sql)
        out(f"  {label}: {n:,}")
        if n:
            fail.append(f"{n:,} {label}")

    # 5. derived counts against the faithful tables
    faithful = {t: q(f"SELECT COUNT(*) FROM {t}") for t in ("sessions", "messages", "artifacts", "projects")}
    out("  faithful: " + ", ".join(f"{k} {v:,}" for k, v in faithful.items()))
    if has(conn, "record_seen"):
        for t, n in faithful.items():
            seen = q("SELECT COUNT(*) FROM record_seen WHERE tbl=?", t)
            absent = q("SELECT COUNT(*) FROM record_seen WHERE tbl=? AND absent_since_import_id IS NOT NULL", t)
            out(f"  record_seen {t}: {seen:,} (absent {absent:,})")
            if seen != n:
                fail.append(f"record_seen has {seen:,} {t}, the faithful table {n:,} (run python -m harvest_db.reconcile)")
    else:
        fail.append("record_seen is missing: run python -m harvest_db.reconcile")
    if has(conn, "titles_fts", "derived"):
        checks = (("titles_fts rows", "SELECT COUNT(*) FROM derived.titles_fts", faithful["sessions"]),
                  ("chunks whose session is gone", ("SELECT COUNT(*) FROM derived.chunks c WHERE c.session_key IS NOT "
                   "NULL AND NOT EXISTS (SELECT 1 FROM sessions s WHERE s.session_key=c.session_key)"), 0),
                  ("chunk_messages whose message is gone", ("SELECT COUNT(*) FROM derived.chunk_messages c WHERE NOT "
                   "EXISTS (SELECT 1 FROM messages m WHERE m.message_key=c.message_key)"), 0),
                  ("exchanges whose session is gone", ("SELECT COUNT(*) FROM derived.exchanges e WHERE NOT EXISTS "
                   "(SELECT 1 FROM sessions s WHERE s.session_key=e.session_key)"), 0))
        for label, sql, want in checks:
            n = q(sql)
            out(f"  {label}: {n:,}")
            if n != want:
                fail.append(f"{label}: {n:,}, expected {want:,}")
    else:
        out("  derived file: not there (it can be rebuilt with python -m harvest_db.embed)")
    return fail


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m harvest_db.verify", description=__doc__.split("\n")[0])
    ap.add_argument("--db", help="harvest.db (default ~/HarvestLibrary/harvest.db, or HARVEST_DB)")
    a = ap.parse_args(argv)
    path = db.db_path(a.db)
    if not path.exists():
        print(f"stop: no database at {path}", file=sys.stderr)
        return 1
    print(f"verify   {path}")
    print(f"store    {files.store_dir()}")
    conn = open_ro(path)
    try:
        fail = check(conn)
    finally:
        conn.close()
    if fail:
        print(f"FAILED: {len(fail)} problem(s)")
        for f in fail[:50]:
            print(f"  {f}")
        if len(fail) > 50:
            print(f"  ... and {len(fail) - 50:,} more")
        return 1
    print("passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
