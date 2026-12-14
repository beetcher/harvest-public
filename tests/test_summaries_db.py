"""Order 014: summaries into harvest.db. Made-up zips and a made-up spend store; fake embedder; no model calls."""

import hashlib

import config
from harvest_db import db, embed, import_zip, search, spend, summaries
from tests.test_claude_import import chatgpt_zip, conversations, make


def _sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def test_summaries_land_once_and_are_found(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HARVEST_LIBRARY", str(tmp_path / "library"))
    monkeypatch.setattr(config, "MIN_FREE_GB", 0.0)
    dbp = str(tmp_path / "library" / "harvest.db")
    assert import_zip.main([str(chatgpt_zip(tmp_path / "gpt.zip")), "--db", dbp]) == 0
    assert import_zip.main([str(make(tmp_path / "conversations-000.zip", {"conversations.json": conversations()})),
                            "--db", dbp]) == 0   # the Claude import lands conv-1's export summary itself

    sp = tmp_path / "spend" / "spend.db"
    sc = spend.connect(sp)
    common = {"account": "acct", "recipe": "structured-v1", "model": "claude-haiku-5-5", "input_fingerprint": "fp",
              "prompt_sha256": None, "generated_at": "2026-12-01T00:00:00+00:00", "run_id": None}
    spend.store_result(sc, platform="anthropic", session_export_id="conv-1", text="Made up wombat top line.",
                       topics=[{"title": "Beds", "text": "Raised boxes", "messages": ["h1", "a1", "h1", "gone"],
                                "subtopics": [{"title": "Drip", "text": "drip lines", "messages": ["a2"]}]}], **common)
    spend.store_result(sc, platform="chatgpt", session_export_id="g1", text="Made up quokka top line.",
                       topics=[{"title": "Quokka plans", "text": "a made up topic", "messages": ["u"]}], **common)
    spend.store_result(sc, platform="anthropic", session_export_id="not-here", text="x", topics=[], **common)
    sc.close()
    before = _sha(sp)

    assert summaries.main(["--db", dbp, "--spend", str(sp)]) == 0
    out = capsys.readouterr().out
    assert "3 results; 2 landed, 0 already there, 1 sessions not in harvest.db, 1 topic links dropped" in out
    c = db.connect(db.db_path(dbp))
    q = lambda sql, *a: [tuple(r) for r in c.execute(sql, a)]
    assert sorted(q("SELECT platform, source, recipe FROM session_summaries")) == [
        ("chatgpt", "claude-haiku-5-5", "structured-v1"), ("claude", "claude-export", "export"),
        ("claude", "claude-haiku-5-5", "structured-v1")]
    assert q("SELECT generated_at FROM session_summaries WHERE source='claude-export'") == \
        q("SELECT updated_at FROM sessions WHERE platform_session_id='conv-1'")
    assert q("SELECT COUNT(*) FROM summary_topics")[0][0] == 3
    assert q("SELECT COUNT(*) FROM summary_topic_messages")[0][0] == 4   # h1, a1, a2, u; "gone" dropped
    snap = [q(f"SELECT * FROM {t} ORDER BY 1") for t in ("session_summaries", "summary_topics", "summary_topic_messages")]
    c.close()

    assert summaries.main(["--db", dbp, "--spend", str(sp)]) == 0            # a second run adds nothing
    assert "0 landed, 2 already there" in capsys.readouterr().out
    assert _sha(sp) == before                                                 # the spend store file is unchanged
    c = db.connect(db.db_path(dbp))
    assert [[tuple(r) for r in c.execute(f"SELECT * FROM {t} ORDER BY 1")] for t in
            ("session_summaries", "summary_topics", "summary_topic_messages")] == snap
    cov = summaries.coverage(c)["platforms"]
    assert cov["claude"]["by_source"] == {"claude-export": 1, "claude-haiku-5-5": 1}
    assert cov["claude"]["without"] == 1 and cov["chatgpt"]["with_a_summary"] == 1
    c.close()

    assert embed.main(["--db", dbp]) == 0
    assert embed.main(["--db", dbp]) == 0
    assert "to embed: 0 chunks" in capsys.readouterr().out                    # summary chunks are not remade
    c = db.connect(db.db_path(dbp))
    recipe = db.load_recipe()
    for mode in ("keyword", "meaning", "both"):
        hits = search.search(c, recipe, "wombat", mode=mode)
        assert hits[0]["session_id"] == "conv-1" and hits[0]["matched_summary"], mode
        assert len({h["session_id"] for h in hits}) == len(hits)
    hits = search.search(c, recipe, "quokka", mode="keyword")
    assert [h["session_id"] for h in hits] == ["g1"] and hits[0]["matched_summary"]
    assert "u" in hits[0]["message_ids"] or hits[0]["message_ids"] == []
    assert search.search(c, recipe, "quokka", mode="keyword", mine=True) == []
    c.close()
