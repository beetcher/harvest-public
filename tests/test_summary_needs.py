"""Order 017: what needs a summary, read from harvest.db, with no archive.db or old map anywhere. Made-up zips, the fake
model and a temp spend store; no network."""

import pytest

import config
from harvest_db import db, import_zip, read, spend
from harvest_db import summarize as sm
from harvest_db import summarize_input as si
from harvest_db import summary_needs as needs_
from scripts import summarize_sessions as runner
from tests.test_claude_import import make
from tests.test_harvest_db import node

WORDS = ["Plan a made up wombat feeder.", "Put it on a low post.", "What roof?", "A small tin roof.",
         "And the paint?", "Outdoor water based paint.", "How tall is the post?", "About knee height."]


def conv(sid, n, title="Made up feeder"):
    """One ChatGPT session with the first n of WORDS, alternating user and assistant."""
    m = {"root": {"id": "root", "message": None, "parent": None, "children": [f"{sid}-0"]}}
    prev = "root"
    for i in range(n):
        nid = f"{sid}-{i}"
        m[nid] = node(nid, prev, "user" if i % 2 == 0 else "assistant",
                      {"content_type": "text", "parts": [WORDS[i]]}, 1000.0 + i)
        if prev != "root":
            m[prev]["children"].append(nid)
        prev = nid
    return {"id": sid, "conversation_id": sid, "title": title, "create_time": 1000.0, "update_time": 1000.0 + n,
            "current_node": prev, "mapping": m}


@pytest.fixture
def lib(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(config, "MIN_FREE_GB", 0.0)
    monkeypatch.setattr(config, "SPEND_STORE", tmp_path / "spend" / "spend.db")
    monkeypatch.setattr(config, "ARCHIVE_PATH", tmp_path / "no-archive" / "archive.db")
    monkeypatch.setattr(config, "MAP_STORE", tmp_path / "no-map" / "map.db")
    dbp = tmp_path / "library" / "harvest.db"
    zips = [make(tmp_path / f"gpt-{k}.zip", {"conversations-000.json": [conv("s-grow", n), conv("s-old", 4)]})
            for k, n in (("first", 4), ("second", 6))]
    assert import_zip.main([str(zips[0]), "--db", str(dbp)]) == 0
    capsys.readouterr()
    return dbp, zips[1]


def test_the_estimate_runs_from_harvest_db_with_no_archive_or_map(lib, capsys):
    dbp, _ = lib
    assert not config.ARCHIVE_PATH.exists() and not config.MAP_STORE.exists()
    assert runner.main(["--db", str(dbp), "--log", str(dbp.parent / "log.jsonl")]) == 0
    out = capsys.readouterr().out
    assert "sessions" in out and "Nothing was called" not in out
    assert not config.ARCHIVE_PATH.exists() and not config.MAP_STORE.exists()


def test_grown_new_and_old_map_fingerprints(lib, capsys):
    dbp, second = lib
    con = db.connect(dbp)
    sp = spend.connect()
    # s-grow is summarized now; s-old has only a result the old map made (a fingerprint with no "h1:" prefix)
    model = sm.FakeSummaryModel()
    spend.ensure_campaign(sp, "c", 10)
    meter = spend.Meter(sp, spend.start_run(sp, "c", model.model_id, sm.RECIPE), "c", model.model_id)
    todo, empty = sm.prepare(con, ["s-grow"])
    assert sm.run(con, model, todo, empty, meter=meter, log_path=dbp.parent / "log.jsonl",
                  run_at="2026-12-13T00:00:00+00:00")["done"] == 1
    [r] = spend.results(sp)
    assert r["input_fingerprint"].startswith(si.FINGERPRINT_PREFIX)
    spend.store_result(sp, platform="chatgpt", account="main", session_export_id="s-old", recipe=sm.RECIPE,
                       model=model.model_id, input_fingerprint="0" * 64, prompt_sha256=None,
                       generated_at="2026-12-01T00:00:00+00:00", run_id=None, text="Made up old.", topics=[])
    found = {n.session_id: n for n in needs_.needs(con, sp, model.model_id)}
    assert found["s-grow"].need == "current"
    assert found["s-old"].need == "current" and found["s-old"].map_fingerprint
    con.close()

    assert import_zip.main([str(second), "--db", str(dbp)]) == 0          # s-grow gains two messages
    capsys.readouterr()
    con = read.connect_ro(dbp)
    grow = needs_.session_need(con, "s-grow", sp, model.model_id)
    assert (grow.need, grow.new_kept) == ("grown", 2)
    assert needs_.session_need(con, "s-grow", sp, model.model_id, min_new_messages=3).need == "grown_below_threshold"
    c = needs_.counts(needs_.needs(con, sp, model.model_id))
    assert (c["grown"], c["current"], c["current_map_fingerprint"]) == (1, 1, 1)
    con.close()
    sp.close()
