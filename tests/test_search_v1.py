"""Order 013: recipe exchange-v1 (token cap), the disk check, hits grouped by session, keyword beside meaning, and
retiring exchange-v0. Fake embedder and fake token counter, made-up text only."""

import json
import os
import zipfile

import pytest

import config
from harvest_db import chunk, db, embed, import_zip, recipes, search
from tests.test_harvest_db import conv_a, node

V0 = str(db.ROOT / "recipes" / "exchange-v0.toml")
MAIN_TABLES = ("imports", "sessions", "messages", "message_parts", "artifacts", "artifact_links", "side_records")


def conv(cid, title, pairs, t0):
    m = {"root": {"id": "root", "message": None, "parent": None, "children": []}}
    parent, t = "root", t0
    for i, (role, text) in enumerate(pairs):
        nid = f"{cid}-{i}"
        m[nid] = node(nid, parent, role, {"content_type": "text", "parts": [text]}, t)
        parent, t = nid, t + 1
    return {"id": cid, "conversation_id": cid, "title": title, "create_time": t0, "update_time": t,
            "current_node": parent, "conversation_template_id": None, "mapping": m}


UNBROKEN = "q" * 6000                                     # one "word", far over 512 tokens
CODE = " ".join(["cfg.set(a[i],b.get(k));"] * 400)         # many tokens per word


@pytest.fixture(scope="module")
def lib(tmp_path_factory):
    d = tmp_path_factory.mktemp("v1")
    os.environ["HARVEST_EMBEDDER"] = "fake"
    convs = [conv_a(),
             conv("long-1", "Pasted logs", [("user", "Why does this fail? " + UNBROKEN),
                                            ("assistant", "The config line breaks here:\n\n" + CODE)], 20.0),
             conv("quokka-1", "Quokka photo ideas", [("user", "What lens should I take to the island this spring?"),
                                                     ("assistant", "A short zoom is light and covers most shots.")],
                  40.0)]
    z = d / "export.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("conversations-000.json", json.dumps(convs))
    main = d / "harvest.db"
    import_zip.main([str(z), "--db", str(main)])
    return {"db": str(main), "dir": d}


def main_counts(conn):
    return {t: conn.execute(f"SELECT COUNT(*) FROM main.{t}").fetchone()[0] for t in MAIN_TABLES}


def test_dry_run_counts_tokens_and_bytes(lib, capsys):
    embed.main(["--db", lib["db"], "--dry-run"])
    out = capsys.readouterr().out
    assert "chunks over the 512-token limit: 0" in out and "chunks to add" in out and "dry run" in out
    c = db.connect(db.db_path(lib["db"]))
    assert c.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] == 0


def test_disk_floor_stops_before_writing(lib, monkeypatch):
    monkeypatch.setattr(config, "MIN_FREE_GB", 10 ** 9)
    with pytest.raises(SystemExit, match="floor"):
        embed.main(["--db", lib["db"]])
    c = db.connect(db.db_path(lib["db"]))
    assert c.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] == 0


def test_no_chunk_over_the_token_limit(lib, capsys):
    embed.main(["--db", lib["db"], "--recipe", V0])          # recipe A first, as on the Mac
    embed.main(["--db", lib["db"]])                          # then the default, exchange-v1
    capsys.readouterr()
    c = db.connect(db.db_path(lib["db"]))
    recipe = db.load_recipe(None)
    assert recipe["name"] == "exchange-v1"
    tok = chunk.Tokens(recipe)
    rows = c.execute("SELECT c.text, s.platform_session_id FROM chunks c JOIN sessions s USING (session_key) "
                     "WHERE recipe='exchange-v1'").fetchall()
    assert rows and max(tok.count(r[0]) for r in rows) <= 512
    long_rows = [r[0] for r in rows if r[1] == "long-1"]
    assert len(long_rows) > 3 and "".join(long_rows).count("q") >= 6000    # the unbroken text is all kept
    n = c.execute("SELECT COUNT(*) FROM chunks WHERE recipe='exchange-v1'").fetchone()[0]
    assert c.execute("SELECT COUNT(*) FROM embeddings e JOIN chunks USING (chunk_key) "
                     "WHERE recipe='exchange-v1'").fetchone()[0] == n
    assert c.execute("SELECT COUNT(*) FROM chunks c WHERE recipe='exchange-v1' AND NOT EXISTS "
                     "(SELECT 1 FROM chunk_messages m WHERE m.chunk_key=c.chunk_key)").fetchone()[0] == 0


def test_one_result_per_session(lib):
    c = db.connect(db.db_path(lib["db"]))
    hits = search.search(c, db.load_recipe(None), "hut trip avalanche beacon stove", n=10)
    ids = [h["session_id"] for h in hits]
    assert len(ids) == len(set(ids)) and ids[0] == "conv-a"
    assert hits[0]["matched_chunks"] > 1 and hits[0]["found_by"] == "both" and hits[0]["message_ids"]
    assert len(search.search(c, db.load_recipe(None), "hut trip", n=1)) == 1


class NoModel:
    def __init__(self, *a):
        raise AssertionError("keyword mode loaded the model")


def test_keyword_only_match(lib, monkeypatch):
    c = db.connect(db.db_path(lib["db"]))
    recipe = db.load_recipe(None)
    monkeypatch.setattr(embed, "embedder", NoModel)
    hits = search.search(c, recipe, "quokka", mode="keyword")      # in the title only
    assert [h["session_id"] for h in hits] == ["quokka-1"] and hits[0]["found_by"] == "keyword"
    monkeypatch.undo()
    monkeypatch.setattr(search, "POOL", 1)                          # meaning keeps one chunk: another session's
    both = search.search(c, recipe, "quokka", n=5)
    assert {h["session_id"]: h["found_by"] for h in both}["quokka-1"] == "keyword"


@pytest.mark.parametrize("q", ['"unbalanced', "AND OR NOT", "*", "NEAR(", "", "title:hut", "'); DROP TABLE chunks;--",
                               "c++ -x ^2 {a}"])
def test_odd_input_does_not_raise(lib, q):
    c = db.connect(db.db_path(lib["db"]))
    for mode in search.MODES:
        assert isinstance(search.search(c, db.load_recipe(None), q, mode=mode), list)


def test_retire_removes_only_recipe_a(lib, capsys):
    c = db.connect(db.db_path(lib["db"]))
    default = db.load_recipe(None)
    v1 = recipes.counts(c, "exchange-v1")
    before = main_counts(c)
    gone = c.execute("SELECT chunk_key FROM chunks WHERE recipe='exchange-v1' LIMIT 1").fetchone()[0]
    vec = c.execute("SELECT model_id, vector FROM embeddings WHERE chunk_key=?", (gone,)).fetchone()
    c.execute("DELETE FROM embeddings WHERE chunk_key=?", (gone,))
    c.commit()
    with pytest.raises(SystemExit, match="refused"):                  # the new recipe is incomplete
        recipes.retire(c, "exchange-v0", default)
    c.execute("INSERT INTO embeddings VALUES (?,?,?)", (gone, vec[0], vec[1]))
    c.commit()
    with pytest.raises(SystemExit, match="default"):
        recipes.retire(c, "exchange-v1", default)
    recipes.main(["--retire", "exchange-v0", "--db", lib["db"], "--dry-run"])
    assert recipes.counts(c, "exchange-v0")["chunks"] > 0
    recipes.main(["--retire", "exchange-v0", "--db", lib["db"]])
    assert "compacted" in capsys.readouterr().out
    c = db.connect(db.db_path(lib["db"]))
    assert not any(recipes.counts(c, "exchange-v0").values())
    assert recipes.counts(c, "exchange-v1") == v1 and main_counts(c) == before
    assert c.execute("SELECT COUNT(*) FROM chunks_fts WHERE chunks_fts MATCH 'hut'").fetchone()[0] == \
        c.execute("SELECT COUNT(*) FROM chunks WHERE text LIKE '%hut%'").fetchone()[0]
    assert search.search(c, default, "hut trip", n=1)[0]["session_id"] == "conv-a"
