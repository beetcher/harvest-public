"""Retire a chunking recipe (order 013): remove its derived rows and reclaim the space.

    python -m harvest_db.recipes --retire exchange-v0 [--dry-run] [--force] [--db PATH] [--recipe PATH]

Refuses unless every chunk of the default recipe (--recipe, else recipes/exchange-v1.toml) has a vector, so search
keeps working; --force retires anyway, for when both recipes do not fit on disk at once. Removes the retired recipe's
exchanges, chunks, chunk_messages, embeddings, keyword rows and its recipes row, all in harvest-derived.db. Nothing in
harvest.db changes. Then compacts harvest-derived.db (VACUUM) if there is room to do it.
"""

import argparse
import sys

from harvest_db import db, embed, files

CHUNKS_OF = "chunk_key IN (SELECT chunk_key FROM derived.chunks WHERE recipe=?)"


def counts(conn, name: str) -> dict:
    q = lambda sql: conn.execute(sql, (name,)).fetchone()[0]
    return {"exchanges": q("SELECT COUNT(*) FROM derived.exchanges WHERE recipe=?"),
            "chunks": q("SELECT COUNT(*) FROM derived.chunks WHERE recipe=?"),
            "chunk_messages": q(f"SELECT COUNT(*) FROM derived.chunk_messages WHERE {CHUNKS_OF}"),
            "embeddings": q(f"SELECT COUNT(*) FROM derived.embeddings WHERE {CHUNKS_OF}"),
            "recipes": q("SELECT COUNT(*) FROM derived.recipes WHERE name=?")}


def missing_vectors(conn, recipe) -> tuple[int, int]:
    """(chunks of RECIPE, of them without a vector for its model)."""
    n = conn.execute("SELECT COUNT(*) FROM chunks WHERE recipe=?", (recipe["name"],)).fetchone()[0]
    miss = conn.execute("SELECT COUNT(*) FROM chunks c WHERE recipe=? AND NOT EXISTS (SELECT 1 FROM embeddings e "
                        "WHERE e.chunk_key=c.chunk_key AND e.model_id=?)",
                        (recipe["name"], embed.model_id(recipe))).fetchone()[0]
    return n, miss


def live_bytes(conn) -> int:
    page = conn.execute("PRAGMA derived.page_size").fetchone()[0]
    used = conn.execute("PRAGMA derived.page_count").fetchone()[0] - conn.execute(
        "PRAGMA derived.freelist_count").fetchone()[0]
    return page * used


def retire(conn, name: str, default: dict, dry_run=False, force=False) -> dict:
    if name == default["name"]:
        raise SystemExit(f"{name} is the default recipe; it can't be retired.")
    n = counts(conn, name)
    if not any(n.values()):
        raise SystemExit(f"no recipe {name} in {db.derived_file(conn)}: nothing to retire.")
    total, miss = missing_vectors(conn, default)
    if (not total or miss) and not force:
        raise SystemExit(f"refused: the default recipe {default['name']} has {total:,} chunks, {miss:,} without a "
                         f"vector. Run `python -m harvest_db.embed` until it finishes, then retire {name}. "
                         f"(--force retires anyway; search then has no vectors until the embed finishes.)")
    print(f"retire {name}: " + ", ".join(f"{k} {v:,}" for k, v in n.items()) + f", keyword rows {n['chunks']:,}")
    if dry_run:
        print("dry run: nothing removed")
        return n
    conn.execute(f"DELETE FROM derived.embeddings WHERE {CHUNKS_OF}", (name,))
    conn.execute(f"DELETE FROM derived.chunk_messages WHERE {CHUNKS_OF}", (name,))
    conn.execute("DELETE FROM derived.chunks WHERE recipe=?", (name,))
    conn.execute("DELETE FROM derived.exchanges WHERE recipe=?", (name,))
    conn.execute("DELETE FROM derived.recipes WHERE name=?", (name,))
    conn.execute("INSERT INTO chunks_fts(chunks_fts) VALUES ('rebuild')")   # keyword index from the chunks left
    conn.commit()
    print(f"removed {name}'s rows")
    compact(conn)
    return n


def compact(conn) -> bool:
    """VACUUM harvest-derived.db when there is room: it writes a copy, so it needs about twice the live size."""
    path = db.derived_file(conn)
    need = 2 * live_bytes(conn)
    stop = files.disk_stop(need, "compacting harvest-derived.db", path.parent)
    if stop:
        print(stop.replace("Nothing was written.", "The rows are removed; the space stays inside the file and is "
                           "reused by later writes.") + " Then run `python -m harvest_db.recipes --compact`.")
        return False
    before = path.stat().st_size
    conn.execute("VACUUM derived")
    print(f"compacted {path.name}: {files.gb(before)} -> {files.gb(path.stat().st_size)}")
    return True


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--retire", metavar="NAME", help="recipe to retire, e.g. exchange-v0")
    ap.add_argument("--compact", action="store_true", help="only compact harvest-derived.db")
    ap.add_argument("--dry-run", action="store_true", help="print what would be removed; remove nothing")
    ap.add_argument("--force", action="store_true", help="retire even while the default recipe lacks vectors")
    ap.add_argument("--recipe", help="the default recipe file (default recipes/exchange-v1.toml)")
    ap.add_argument("--db", help="harvest.db (default ~/HarvestLibrary/harvest.db, or HARVEST_DB)")
    a = ap.parse_args(argv)
    if not a.retire and not a.compact:
        ap.error("give --retire NAME or --compact")
    conn = db.connect(db.db_path(a.db))
    try:
        if a.retire:
            retire(conn, a.retire, db.load_recipe(a.recipe), a.dry_run, a.force)
        elif not a.dry_run:
            compact(conn)
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
