"""Order 017: the old distillations re-keyed to library sessions, with no model call. Made-up data, fake embedder.
The store needs sqlite_vec; the tests that open one skip where it is missing (the cloud build box)."""

import sqlite3

import pytest

import config
from harvest_db import distillations as dz
from harvest_db import import_zip
from tests.test_claude_import import make
from tests.test_summary_needs import conv


def old_map(path, rows):
    """A stand-in for the old map's sessions table: (archive thread id, map platform, export id)."""
    c = sqlite3.connect(path)
    c.execute("CREATE TABLE sessions (session_id TEXT PRIMARY KEY, platform TEXT, export_id TEXT)")
    c.executemany("INSERT INTO sessions VALUES (?, ?, ?)", rows)
    c.commit()
    c.close()
    return path


@pytest.fixture
def world(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(config, "MIN_FREE_GB", 0.0)
    dbp = tmp_path / "library" / "harvest.db"
    z = make(tmp_path / "gpt.zip", {"conversations-000.json": [conv("s-a", 2, "Made up wombat feeder"),
                                                               conv("s-b", 2, "Made up quokka path")]})
    assert import_zip.main([str(z), "--db", str(dbp)]) == 0
    capsys.readouterr()
    mp = old_map(tmp_path / "map.db", [("sha-a", "chatgpt", "s-a"), ("sha-b", "chatgpt", "s-b"),
                                       ("sha-a2", "chatgpt", "s-a"), ("sha-gone", "chatgpt", "s-gone")])
    return dbp, mp


def test_an_old_thread_id_matches_through_the_map(world):
    dbp, mp = world
    m, lib = sqlite3.connect(mp), sqlite3.connect(dbp)
    m.row_factory = sqlite3.Row
    got = {t: dz.match({"thread_id": t}, m, lib) for t in ("sha-a", "sha-gone", "sha-none")}
    assert got == {"sha-a": ("s-a", "matched"), "sha-gone": (None, "not_in_library"), "sha-none": (None, "not_in_map")}
    m.close()
    lib.close()


def test_search_without_a_store_says_how_to_make_one(tmp_path, monkeypatch):
    monkeypatch.setenv("HARVEST_LIBRARY_DISTILLATIONS", str(tmp_path / "none.db"))
    out = dz.search_distillations("wombat")
    assert out["results"] == [] and "--rekey" in out["error"]


def test_rekey_copies_matches_counts_the_rest_and_only_reads_the_old_files(world, tmp_path, monkeypatch):
    if not hasattr(pytest.importorskip("sqlite_vec"), "load"):    # tests/test_mcp_library.py's bare stand-in
        pytest.skip("sqlite_vec is a stand-in here")
    dbp, mp = world
    old = tmp_path / "data" / "distillations.db"
    c = dz.connect(old, create=True)
    for tid, title, words, when in (("sha-a", "Made up wombat feeder", "Wombat feeder on a post.", "a"),
                                    ("sha-a2", "Made up wombat feeder", "Newer wombat feeder notes.", "b"),
                                    ("sha-b", "Made up quokka path", "Quokka path by the fence.", "a"),
                                    ("sha-gone", "Gone", "Gone words.", "a"), ("sha-none", "None", "No map.", "a")):
        dz.save(c, {"thread_id": tid, "title": title, "platform": "chatgpt", "status": "done", "distillation": words})
        c.execute("UPDATE distillations SET updated_at = ? WHERE thread_id = ?", (when, tid))
    c.commit()
    c.close()
    before = {p: p.read_bytes() for p in (old, mp, dbp)}
    new = tmp_path / "library" / "distillations.db"
    o = dz.rekey(old, mp, dbp, new)
    assert (o["distillations"], o["matched"], o["not_in_map"], o["not_in_library"]) == (5, 3, 1, 1)
    assert (o["same_session_twice"], o["copied"]) == (1, 2)
    assert {p: p.read_bytes() for p in (old, mp, dbp)} == before                # the old files are only read
    with pytest.raises(dz.StoreError, match="new file only"):
        dz.rekey(old, mp, dbp, new)
    monkeypatch.setenv("HARVEST_LIBRARY_DISTILLATIONS", str(new))
    hits = dz.search_distillations("wombat feeder")["results"]
    assert hits[0]["thread_id"] == "s-a" and "Newer" in hits[0]["distillation"]   # the newer of the two kept
    n = sqlite3.connect(new)
    assert sorted(n.execute("SELECT old_thread_id, thread_id, kept FROM rekeyed")) == [
        ("sha-a", "s-a", 0), ("sha-a2", "s-a", 1), ("sha-b", "s-b", 1)]
    n.close()
