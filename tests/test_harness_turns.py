"""Order 033: Claude Code cloud harness turns are searchable but never Todd's words; an import with no export date
is not treated as the oldest. Made-up zips, fake embedder, no model calls.
"""

import pytest

from harvest_db import (
    claude_cloud,
    db,
    embed,
    import_claude,
    import_zip,
    read,
    reconcile,
    search,
)
from tests.test_claude_cloud import cloud_records, frames_members
from tests.test_claude_import import conversations, make

OLD = "2026-11-02T09:00:00Z"
NEW = "2026-12-13T09:00:00Z"


@pytest.fixture
def lib(tmp_path, monkeypatch):
    monkeypatch.setenv("HARVEST_LIBRARY", str(tmp_path / "library"))
    (tmp_path / "zips").mkdir()
    return {"db": str(tmp_path / "library" / "harvest.db"), "dir": tmp_path / "zips"}


def built(lib):
    d = lib["dir"]
    zs = [make(d / "conversations-000.zip", {"conversations.json": conversations()}),
          make(d / "claude_code_cloud-000.zip", cloud_records())]
    assert import_zip.main([str(p) for p in zs] + ["--db", lib["db"]]) == 0
    assert embed.main(["--db", lib["db"]]) == 0
    return db.connect(db.db_path(lib["db"]))


def test_harness_turns_are_chunked_in_their_own_stream(lib):
    c = built(lib)
    rows = c.execute("SELECT k.stream, k.role, k.source_kind, k.text, s.kind FROM derived.chunks k "
                     "JOIN sessions s USING (session_key) WHERE k.text LIKE '%pelican%'").fetchall()
    assert rows and {(r[0], r[1], r[2], r[4]) for r in rows} == {("harness", "system", "harness", "code_session")}
    assert c.execute("SELECT COUNT(*) FROM derived.chunks WHERE stream='mine' AND text LIKE '%pelican%'"
                     ).fetchone()[0] == 0
    # each harness chunk links to the one turn it came from, a system/context message
    links = c.execute("SELECT m.role, m.channel FROM derived.chunks k JOIN derived.chunk_messages cm USING "
                      "(chunk_key) JOIN messages m USING (message_key) WHERE k.stream='harness'").fetchall()
    assert links and {tuple(r) for r in links} == {("system", "context")}
    n = c.execute("SELECT COUNT(*) FROM derived.chunks WHERE stream='harness'").fetchone()[0]
    c.close()
    assert embed.main(["--db", lib["db"]]) == 0   # a second run adds nothing, removes nothing
    c = db.connect(db.db_path(lib["db"]))
    assert c.execute("SELECT COUNT(*) FROM derived.chunks WHERE stream='harness'").fetchone()[0] == n
    assert c.execute("SELECT COUNT(*) FROM derived.chunks k LEFT JOIN derived.embeddings e USING (chunk_key) "
                     "WHERE k.stream='harness' AND e.chunk_key IS NULL").fetchone()[0] == 0
    c.close()


@pytest.mark.parametrize("mode", ["keyword", "meaning"])
def test_search_finds_harness_text_and_labels_it(lib, mode):
    c = built(lib)
    rec = db.load_recipe()
    emb = embed.embedder(rec) if mode == "meaning" else None
    hits = search.search(c, rec, "pelican wake envelope", n=20, mode=mode, emb=emb)
    hit = next((h for h in hits if h["session_id"] == "cse_1"), None)
    assert hit is not None and hit["harness_text"] and hit["stream"] == "harness"
    mine = search.search(c, rec, "pelican wake envelope", n=20, mine=True, mode=mode, emb=emb)
    assert all(h["session_id"] != "cse_1" for h in mine)   # never Todd's words
    shown = read.matched_messages("cse_1", hit["message_ids"], conn=c)
    assert [m["who"] for m in shown["messages"]] == ["harness"]
    page = read.session_messages("cse_1", conn=c)
    assert [m["who"] for m in page["messages"]] == ["harness", "assistant", "tool"]
    c.close()


def test_who_keeps_every_other_role():
    assert read.who("system", "context", "code_session") == "harness"
    assert read.who("system", "context", "chat") == "system"
    assert read.who("user", "said", "code_session") == "user"
    assert read.who("assistant", "said", None) == "assistant"


# --- an import with no export date -------------------------------------------------------------

def frames_zip(d, name, ids, when):
    listing = {"artifacts": [{"id": i, "title": f"Made up {i}", "type": "html", "kind": "html", "created_at": when,
                              "updated_at": when} for i in ids]}
    return make(d / name, {"artifacts/artifacts.json": listing})


def absent_artifacts(c):
    return {r[0] for r in c.execute(
        "SELECT a.platform_file_id FROM record_seen r JOIN artifacts a ON r.tbl='artifacts' AND "
        "r.record_key=a.artifact_key WHERE r.absent_since_import_id IS NOT NULL")}


def test_undated_import_is_not_the_oldest(lib):
    old = frames_zip(lib["dir"], "frames-000.zip", ["art-a"], OLD)
    new = frames_zip(lib["dir"], "frames-001.zip", ["art-a", "art-new"], NEW)
    assert import_zip.main([str(old), str(new), "--db", lib["db"]]) == 0
    c = db.connect(db.db_path(lib["db"]))
    c.execute("UPDATE imports SET export_stamp=NULL WHERE import_id=2")   # the newer zip lost its date
    c.commit()
    reconcile.reconcile(c, out=lambda s: None)
    assert [i for i, _ in reconcile.ranked(c)] == [1, 2]   # dated first; the undated one after it
    assert absent_artifacts(c) == set()
    c.close()


def test_undated_imports_go_after_dated_ones_in_import_order(lib):
    zs = [frames_zip(lib["dir"], f"frames-00{i}.zip", [f"art-{i}"], OLD) for i in range(3)]
    assert import_zip.main([str(p) for p in zs] + ["--db", lib["db"]]) == 0
    c = db.connect(db.db_path(lib["db"]))
    c.execute("UPDATE imports SET export_stamp=NULL WHERE import_id IN (1, 2)")
    c.execute("UPDATE imports SET export_stamp='' WHERE import_id=2")
    c.commit()
    assert [i for i, _ in reconcile.ranked(c)] == [3, 1, 2]
    c.close()


def test_command_gives_an_undated_import_its_date(lib):
    old = make(lib["dir"] / "frames-000.zip", frames_members())
    new = frames_zip(lib["dir"], "frames-001.zip", ["art-1", "art-9", "art-new"], NEW)
    with pytest.MonkeyPatch.context() as mp:   # the importer before order 027 never read artifacts.json
        mp.setattr(import_claude.claude_cloud, "read", lambda imp: None)
        assert import_zip.main([str(old), str(new), "--db", lib["db"]]) == 0
    c = db.connect(db.db_path(lib["db"]))
    assert c.execute("SELECT export_stamp FROM imports WHERE import_id=2").fetchone()[0] is None
    c.close()
    assert claude_cloud.main(["--db", lib["db"]]) == 0
    c = db.connect(db.db_path(lib["db"]))
    assert c.execute("SELECT export_stamp FROM imports WHERE import_id=2").fetchone()[0].startswith("2026-12-13")
    assert [i for i, _ in reconcile.ranked(c)] == [1, 2] and absent_artifacts(c) == set()
    c.close()
