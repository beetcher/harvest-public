"""Order 010: the Harvest Library. A made-up one-file harvest.db (the pre-010 layout) moves into a temporary
library split in two, and a deleted harvest-derived.db is rebuilt. Fake embedder, invented text only."""

import hashlib
import os
import sqlite3

import pytest

from harvest_db import db, embed, import_zip, library, search
from tests.test_harvest_db import make_zip

QUESTION = "backcountry hut trip trail map"


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def old_one_file(split_main, split_derived, out):
    """The layout order 008 left on the Mac: every table in one file, titles_fts over sessions."""
    c = sqlite3.connect(out)
    c.executescript(db.SCHEMA_SQL.read_text())
    c.executescript(db.DERIVED_SQL.read_text().replace(
        "USING fts5(title);", "USING fts5(title, content='sessions', content_rowid='session_key');"))
    c.execute("PRAGMA foreign_keys=OFF")
    for alias, path in (("a", split_main), ("b", split_derived)):
        c.execute(f"ATTACH DATABASE ? AS {alias}", (str(path),))
        for t in library.tables(c, alias):
            if t not in db.DERIVED_FTS:
                c.execute(f'INSERT OR REPLACE INTO main."{t}" SELECT * FROM {alias}."{t}"')
    c.execute("INSERT INTO chunks_fts(chunks_fts) VALUES ('rebuild')")
    c.execute("INSERT INTO titles_fts(titles_fts) VALUES ('rebuild')")
    c.commit()
    c.close()


def hits(conn):
    return search.search(conn, db.load_recipe(None), QUESTION, n=5)


@pytest.fixture(scope="module")
def lib(tmp_path_factory):
    d = tmp_path_factory.mktemp("lib010")
    make_zip(d / "export.zip")
    split = d / "split" / "harvest.db"
    import_zip.main([str(d / "export.zip"), "--db", str(split)])
    embed.main(["--db", str(split)])
    old = d / "data" / "harvest.db"
    old.parent.mkdir()
    old_one_file(split, db.derived_path(split), old)
    saved = os.environ.get("HARVEST_LIBRARY")
    os.environ["HARVEST_LIBRARY"] = str(d / "HarvestLibrary")
    yield {"dir": d, "old": old, "lib": d / "HarvestLibrary"}
    if saved is None:
        os.environ.pop("HARVEST_LIBRARY", None)
    else:
        os.environ["HARVEST_LIBRARY"] = saved


def test_move_into_library(lib, capsys):
    old, lib_dir = lib["old"], lib["lib"]
    c = db.connect(old, derived=lib["dir"] / "throwaway.db")   # unqualified names find the old file's own tables
    before = hits(c)
    c.close()
    assert before and before[0]["session_id"] == "conv-a"
    want = sqlite3.connect(old)
    src = {t: want.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in library.tables(want)}
    want.close()
    digest, mtime = sha(old), old.stat().st_mtime_ns

    assert library.main(["--from", str(old), "--dry-run"]) == 0
    assert not lib_dir.exists()
    assert library.main(["--from", str(old)]) == 0
    out = capsys.readouterr().out
    assert "unchanged" in out and "remove it by hand" in out

    assert sorted(p.name for p in lib_dir.iterdir()) == ["harvest-derived.db", "harvest.db"]
    m = sqlite3.connect(lib_dir / "harvest.db")
    main_tables = set(library.tables(m))
    assert not main_tables & set(db.DERIVED_TABLES + db.DERIVED_FTS)          # derived tables dropped
    assert "session_summaries" in main_tables
    c = db.connect(lib_dir / "harvest.db")
    for t, n in src.items():
        schema = "derived" if t in db.DERIVED_TABLES + db.DERIVED_FTS else "main"
        assert c.execute(f'SELECT COUNT(*) FROM {schema}."{t}"').fetchone()[0] == n, t
    assert c.execute("SELECT COUNT(*) FROM titles_fts WHERE titles_fts MATCH 'hut'").fetchone()[0] == 1
    assert hits(c) == before
    c.close()
    assert sha(old) == digest and old.stat().st_mtime_ns == mtime           # source untouched

    assert library.main(["--from", str(old)]) == 1                          # library already there: stop
    assert "already has" in capsys.readouterr().err


def test_failed_move_leaves_nothing(lib, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HARVEST_LIBRARY", str(tmp_path / "lib"))
    real = library.count
    monkeypatch.setattr(library, "count",
                        lambda conn, schema, t: real(conn, schema, t) + (schema == "derived" and t == "embeddings"))
    assert library.main(["--from", str(lib["old"])]) == 1
    assert "embeddings" in capsys.readouterr().err
    assert list((tmp_path / "lib").iterdir()) == []


def test_delete_derived_and_rebuild(lib, capsys):
    main = lib["lib"] / "harvest.db"
    derived = db.derived_path(main)
    c = db.connect(main)
    before = hits(c)
    n = {t: c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("chunks", "embeddings", "exchanges")}
    c.close()
    derived.unlink()
    assert embed.main(["--db", str(main)]) == 0
    c = db.connect(main)
    assert {t: c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in n} == n
    sessions = c.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
    assert c.execute("SELECT COUNT(*) FROM titles_fts").fetchone()[0] == sessions
    assert [h["chunk_id"] for h in hits(c)] == [h["chunk_id"] for h in before]
