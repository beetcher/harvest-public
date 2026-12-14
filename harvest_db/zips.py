"""List the export zips on this computer, and delete one only on Todd's typed yes (order 011).

    python -m harvest_db.zips [--delete NAME]

Looks in the importer's zip folder, the intake inbox and the folder of every zip an import read. For each zip:
whether it is imported, whether that import's files are in the library's file store, and whether verify passes.
With --delete NAME, and only when that zip is imported, its files are stored and verify passes, it asks at a
terminal and deletes that one zip on a typed y. No terminal means no. A Google Drive copy is never touched.
"""

import argparse
import sys
from pathlib import Path

from harvest_db import db, files, intake, verify
from harvest_db.import_zip import file_sha256, registered


def on_drive(path: Path) -> bool:
    return "CloudStorage" in Path(path).resolve().parts or "GoogleDrive" in str(path)


def folders(conn) -> list[Path]:
    out = [db.zip_folder(db.load_recipe()), intake.settings()["inbox"]]
    for (src,) in conn.execute("SELECT DISTINCT source_path FROM imports ORDER BY source_path"):
        out.append(Path(src).expanduser().parent)
    seen, keep = set(), []
    for f in out:
        r = Path(f).resolve()
        if r not in seen and r.is_dir() and not on_drive(r):
            seen.add(r)
            keep.append(r)
    return keep


def local_zips(conn, db_file: Path | None = None) -> list[dict]:
    rows = []
    for folder in folders(conn):
        for p in sorted(folder.glob("*.zip")):
            if not p.is_file() or on_drive(p):
                continue
            sha = file_sha256(p)
            reg = registered(sha, db_file)
            iid = reg[0] if reg and reg[1] == "done" else None
            stored = iid is not None and conn.execute(
                "SELECT 1 FROM import_files WHERE import_id=? AND status='stored'", (iid,)).fetchone() is not None
            rows.append({"path": p, "size": p.stat().st_size, "import_id": iid, "stored": stored})
    return rows


def ask_typed_y(prompt: str) -> bool:
    if not sys.stdin.isatty():
        return False
    try:
        return input(prompt).strip() == "y"
    except EOFError:
        return False


def main(argv=None, ask=ask_typed_y) -> int:
    ap = argparse.ArgumentParser(prog="python -m harvest_db.zips", description=__doc__.split("\n")[0])
    ap.add_argument("--delete", metavar="NAME", help="delete this one zip (file name as listed), after checks and a typed y")
    ap.add_argument("--db", help="harvest.db (default ~/HarvestLibrary/harvest.db, or HARVEST_DB)")
    a = ap.parse_args(argv)
    path = db.db_path(a.db)
    if not path.exists():
        print(f"stop: no database at {path}", file=sys.stderr)
        return 1
    conn = verify.open_ro(path)
    try:
        zips = local_zips(conn, path)
        problems = verify.check(conn, out=lambda s: None)
    finally:
        conn.close()
    ok = not problems
    print(f"verify: {'passes' if ok else f'fails ({len(problems)} problem(s); run python -m harvest_db.verify)'}")
    for z in zips:
        imp = f"import {z['import_id']}" if z["import_id"] else "not imported"
        print(f"  {z['path'].name}  {files.gb(z['size'])}  {imp}  files {'stored' if z['stored'] else 'not stored'}"
              f"  {'verified' if z['import_id'] and z['stored'] and ok else 'not verified'}  in {z['path'].parent}")
    if not zips:
        print("  no export zips found")
    if not a.delete:
        return 0
    match = [z for z in zips if a.delete in (z["path"].name, str(z["path"]))]
    if len(match) != 1:
        print(f"stop: {'no' if not match else 'more than one'} listed zip named {a.delete}; nothing deleted")
        return 1
    z = match[0]
    why = ("it is not imported" if not z["import_id"] else "its files are not in the file store" if not z["stored"]
           else "verify does not pass" if not ok else None)
    if why or on_drive(z["path"]):
        print(f"stop: {z['path'].name} is kept because {why or 'it is on Google Drive'}; nothing deleted")
        return 1
    if not ask(f"Delete {z['path']} ({files.gb(z['size'])})? The Google Drive copy is not touched. Type y to delete: "):
        print("not deleted (deleting needs a typed y at a terminal)")
        return 1
    z["path"].unlink()
    print(f"deleted {z['path']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
