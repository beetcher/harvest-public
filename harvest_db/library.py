"""Move an old one-file harvest.db into the Harvest Library, split in two (order 010). One time.

    python -m harvest_db.library --from data/harvest.db [--dry-run]

Writes the library's harvest.db (everything that cannot be rebuilt, summaries included) and harvest-derived.db
(chunks, exchanges, recipes, both keyword indexes, vectors). The library is ~/HarvestLibrary, or HARVEST_LIBRARY;
HARVEST_DB and HARVEST_DERIVED_DB override each file. Vectors are copied, never re-embedded.

The source file is opened read-only and never changed or deleted. Both new files are built under .partial names
and renamed only after every table's row count matches the source; any failure removes the .partial files.
"""

import argparse
import shutil
import sqlite3
import sys
from pathlib import Path

from harvest_db import db

HEADROOM = 1 << 30   # 1 GB left over after the move's peak, on top of two copies of the source


def tables(conn: sqlite3.Connection, schema: str = "main") -> list[str]:
    """Plain and virtual tables, without SQLite's own and without FTS shadow tables."""
    rows = conn.execute(f"SELECT name FROM {schema}.sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' "
                        "ORDER BY name").fetchall()
    names = [r[0] for r in rows]
    fts = [n for n in names if n in db.DERIVED_FTS]
    return [n for n in names if not any(n.startswith(f + "_") for f in fts)]


def count(conn, schema: str, table: str) -> int:
    return conn.execute(f'SELECT COUNT(*) FROM {schema}."{table}"').fetchone()[0]


def columns(conn, schema: str, table: str) -> list[str]:
    return [r[1] for r in conn.execute(f'PRAGMA {schema}.table_info("{table}")')]


def free_bytes(path: Path) -> int:
    p = path
    while not p.exists():
        p = p.parent
    return shutil.disk_usage(p).free


def gb(n: float) -> str:
    return f"{n / (1 << 30):.2f} GB"


def plan(src: Path, main: Path, derived: Path) -> tuple[dict, list[str]]:
    """Source row counts, and the reasons to stop (empty when the move may go ahead)."""
    stop = []
    if not src.is_file():
        return {}, [f"no file at {src}"]
    if src.resolve() in (main.resolve(), derived.resolve()):
        stop.append(f"{src} is already the library file")
    for p in (main, derived):
        if p.exists():
            stop.append(f"the library already has {p}; nothing was changed")
    size = src.stat().st_size
    need = 2 * size + HEADROOM
    free = free_bytes(main.parent)
    if free < need:
        stop.append(f"not enough disk: {gb(free)} free, the move needs about {gb(need)} "
                    f"(two copies of {gb(size)} plus 1 GB)")
    c = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    try:
        counts = {t: count(c, "main", t) for t in tables(c)}
    finally:
        c.close()
    if "sessions" not in counts:
        stop.append(f"{src} has no sessions table: not a harvest.db")
    return counts, stop


def move(src: Path, main: Path, derived: Path) -> dict:
    """Build both files under .partial names, check counts, then rename. Returns the library's row counts."""
    main_tmp = main.with_name(main.name + ".partial")
    der_tmp = derived.with_name(derived.name + ".partial")
    main.parent.mkdir(parents=True, exist_ok=True)
    derived.parent.mkdir(parents=True, exist_ok=True)
    made = [main_tmp, der_tmp]
    for p in made:
        if p.exists():
            raise SystemExit(f"{p} is left from an earlier try; look at it, remove it by hand, then run again")
    d = None
    try:
        s = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
        d = sqlite3.connect(main_tmp)
        try:
            s.backup(d)
        finally:
            s.close()
        d.execute("PRAGMA journal_mode=DELETE")
        db.create_derived(der_tmp)
        d.execute("ATTACH DATABASE ? AS derived", (str(der_tmp),))
        src_tables = set(tables(d, "main"))
        for t in db.DERIVED_TABLES:   # dependency order: chunks before chunk_messages, models before vectors
            if t not in src_tables:
                continue
            cols = [c for c in columns(d, "derived", t) if c in set(columns(d, "main", t))]
            cl = ", ".join(f'"{c}"' for c in cols)
            d.execute(f'INSERT INTO derived."{t}" ({cl}) SELECT {cl} FROM main."{t}"')
        d.execute("INSERT INTO derived.chunks_fts(chunks_fts) VALUES ('rebuild')")
        d.execute("DELETE FROM derived.titles_fts")
        d.execute("INSERT INTO derived.titles_fts(rowid, title) SELECT session_key, title FROM main.sessions "
                  "ORDER BY session_key")
        d.commit()

        s = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
        try:
            want = {t: count(s, "main", t) for t in tables(s)}
        finally:
            s.close()
        # The keyword indexes are rebuilt, not copied: one row per chunk, one per session.
        want["chunks_fts"], want["titles_fts"] = want.get("chunks", 0), want.get("sessions", 0)
        got, bad = {}, []
        for t, n in want.items():
            schema = "derived" if t in db.DERIVED_TABLES + db.DERIVED_FTS else "main"
            got[t] = count(d, schema, t)
            if got[t] != n:
                bad.append(f"{t}: source {n:,}, library {got[t]:,}")
        if bad:
            raise RuntimeError("row counts differ, nothing kept:\n  " + "\n  ".join(bad))

        for t in db.DERIVED_FTS + tuple(reversed(db.DERIVED_TABLES)):
            d.execute(f'DROP TABLE IF EXISTS main."{t}"')
        d.commit()
        d.execute("DETACH DATABASE derived")
        d.execute("VACUUM")
        d.close()
        der_tmp.rename(derived)
        made.remove(der_tmp)
        made.append(derived)
        main_tmp.rename(main)
        return got
    except BaseException:
        if d is not None:
            d.close()
        for p in made:
            for q in (p, p.with_name(p.name + "-journal")):
                if q.exists():
                    q.unlink()
        raise


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m harvest_db.library", description=__doc__.split("\n")[0])
    ap.add_argument("--from", dest="src", required=True, help="the old one-file harvest.db (e.g. data/harvest.db)")
    ap.add_argument("--dry-run", action="store_true", help="check and print what would happen; write nothing")
    a = ap.parse_args(argv)
    src = Path(a.src).expanduser()
    main_db = db.db_path(None)
    derived = db.derived_path(main_db)
    print(f"from     {src}")
    print(f"library  {main_db}")
    print(f"derived  {derived}")
    counts, stop = plan(src, main_db, derived)
    for t, n in counts.items():
        where = "derived" if t in db.DERIVED_TABLES + db.DERIVED_FTS else "library"
        print(f"  {t:<22} {n:>10,}  -> {where}")
    if stop:
        for r in stop:
            print(f"stop: {r}", file=sys.stderr)
        return 1
    if a.dry_run:
        print("dry run: checks passed, nothing written")
        return 0
    try:
        move(src, main_db, derived)
    except RuntimeError as e:
        print(f"stop: {e}", file=sys.stderr)
        return 1
    print("moved: every table's row count matches the source")
    print(f"{src} is unchanged. Once you have checked the library, you can remove it by hand.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
