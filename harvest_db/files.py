"""Keep every file an export carries in the library's file store, once, by fingerprint (order 011).

    python -m harvest_db.files --import N [--zip PATH] [--dry-run]

Each distinct file (a blobs row) is written once to <library>/files/<first 2 of sha256>/<sha256>: copied out of
the zip under a temporary name in the same folder, hashed, and renamed only when the hash matches its name. A file
already there is skipped, so a second run writes nothing. Before writing, the bytes to add (new fingerprints only)
are checked against free disk: the run stops if less than config.MIN_FREE_GB would be left. New imports do this
as part of the import; this command does it for an import already done (import 1 on the Mac). Nothing is deleted.
"""

import argparse
import hashlib
import os
import shutil
import sqlite3
import sys
import zipfile
from pathlib import Path

import config
from harvest_db import db

GB = 1e9


def store_dir() -> Path:
    return db.library_dir() / "files"


def blob_path(sha: str, root: Path | None = None) -> Path:
    return (root or store_dir()) / sha[:2] / sha


def free_bytes(path: Path) -> int:
    p = Path(path)
    while not p.exists():
        p = p.parent
    return shutil.disk_usage(p).free


def gb(n: float) -> str:
    return f"{n / GB:.2f} GB"


def disk_stop(need: int, what: str, root: Path | None = None) -> str | None:
    """None when NEED bytes leave at least MIN_FREE_GB free; otherwise the message that stops the step."""
    free = free_bytes(root or store_dir())
    floor = config.MIN_FREE_GB * GB
    if free - need < floor:
        return (f"not enough disk for {what}: it needs {gb(need)}, {gb(free)} is free, which would leave "
                f"{gb(free - need)}, under the {config.MIN_FREE_GB:g} GB floor. Nothing was written. "
                f"Free about {gb(need + floor - free)} and run again.")
    return None


def new_bytes(sizes: dict[str, int], root: Path | None = None) -> tuple[int, int]:
    """(files, bytes) of the fingerprints in SIZES (sha -> size) that the store does not have yet."""
    todo = {s: n for s, n in sizes.items() if not blob_path(s, root).exists()}
    return len(todo), sum(todo.values())


def write_blob(z: zipfile.ZipFile, info: zipfile.ZipInfo, sha: str, root: Path | None = None) -> bool:
    """Copy one member into the store under its sha256. False if it was there already."""
    dest = blob_path(sha, root)
    if dest.exists():
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{sha}.partial")
    h = hashlib.sha256()
    try:
        with z.open(info) as src, open(tmp, "wb") as out:
            for block in iter(lambda: src.read(1 << 20), b""):
                h.update(block)
                out.write(block)
            out.flush()
            os.fsync(out.fileno())
        if h.hexdigest() != sha:
            raise OSError(f"{info.filename}: bytes hash to {h.hexdigest()[:12]}, expected {sha[:12]}")
        got = hashlib.sha256()
        with open(tmp, "rb") as f:   # checked by hashing after writing
            for block in iter(lambda: f.read(1 << 20), b""):
                got.update(block)
        if got.hexdigest() != sha:
            raise OSError(f"{info.filename}: the written copy does not hash to its name")
        os.chmod(tmp, 0o444)
        os.replace(tmp, dest)
    finally:
        if tmp.exists():
            tmp.chmod(0o644)
            tmp.unlink()
    return True


def import_files(conn: sqlite3.Connection, import_id: int) -> dict[str, tuple[str, int]]:
    """sha256 -> (first member path, size) for every member of an import that has a fingerprint."""
    out = {}
    for r in conn.execute("SELECT sha256, member_path, size FROM export_members WHERE import_id=? AND sha256 IS "
                          "NOT NULL ORDER BY sha256, member_path", (import_id,)):
        out.setdefault(r[0], (r[1], r[2]))
    return out


def store_import(conn: sqlite3.Connection, import_id: int, zpath: Path, dry_run: bool = False, out=print,
                 root: Path | None = None) -> int:
    """Store an import's files. Returns 0 when done (or nothing to do), 1 when stopped. Raises on a bad copy."""
    imp = conn.execute("SELECT status, path_prefix, source_sha256 FROM imports WHERE import_id=?",
                       (import_id,)).fetchone()
    if imp is None or imp[0] != "done":
        out(f"stop: import {import_id} is not a finished import")
        return 1
    files = import_files(conn, import_id)
    total = sum(n for _, n in files.values())
    n_new, need = new_bytes({s: n for s, (_, n) in files.items()}, root)
    out(f"import {import_id}: {len(files):,} distinct files, {total:,} bytes; {n_new:,} not stored yet "
        f"({need:,} bytes)")
    stop = disk_stop(need, f"import {import_id}'s files", root) if n_new else None
    if stop:
        out(f"stop: {stop}")
        return 1
    if dry_run:
        out(f"dry run: {gb(free_bytes(root or store_dir()))} free; nothing written")
        return 0
    pre = (imp[1] + "/") if imp[1] else ""
    written = 0
    with zipfile.ZipFile(zpath) as z:
        for sha, (member, _) in files.items():
            if blob_path(sha, root).exists():
                continue
            written += write_blob(z, z.getinfo(pre + member), sha, root)
    conn.execute("INSERT OR REPLACE INTO import_files VALUES (?,?,?,?)", (import_id, len(files), total, "stored"))
    conn.commit()
    out(f"stored: {written:,} files written, {len(files) - written:,} already there")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m harvest_db.files", description=__doc__.split("\n")[0])
    ap.add_argument("--import", dest="import_id", type=int, required=True, help="the import whose files to store")
    ap.add_argument("--zip", help="the export zip, if it is no longer where the import read it")
    ap.add_argument("--db", help="harvest.db (default ~/HarvestLibrary/harvest.db, or HARVEST_DB)")
    ap.add_argument("--dry-run", action="store_true", help="show the counts and the disk check; write nothing")
    a = ap.parse_args(argv)
    conn = db.connect(db.db_path(a.db))
    try:
        row = conn.execute("SELECT source_path, source_sha256 FROM imports WHERE import_id=?",
                           (a.import_id,)).fetchone()
        if row is None:
            print(f"stop: no import {a.import_id}", file=sys.stderr)
            return 1
        zpath = Path(a.zip or row[0]).expanduser()
        if not zpath.is_file():
            print(f"stop: the zip is not at {zpath}; give it with --zip", file=sys.stderr)
            return 1
        from harvest_db.import_zip import file_sha256
        if file_sha256(zpath) != row[1]:
            print(f"stop: {zpath.name} is not the zip import {a.import_id} read (sha256 differs)", file=sys.stderr)
            return 1
        print(f"store    {store_dir()}")
        return store_import(conn, a.import_id, zpath, a.dry_run)
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
