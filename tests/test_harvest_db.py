"""Order 008: harvest_db on a made-up ChatGPT zip in the export's shape. Fake embedder, no model calls.

The sample has root .dat files, a voice part, thoughts and a reasoning recap, a missing file, a project, a
group chat, a library file, an unknown content type and an unknown side file. All text is invented.
"""

import json
import os
import zipfile
from pathlib import Path

import pytest

from harvest_db import db, embed, import_zip, search

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
LONG = "\n\n".join(
    f"Paragraph {i} about hut trips. Pack a stove, a map and warm layers for the cold nights in the high "
    f"country. Check the snow report and the avalanche forecast before every trip. Leave a plan with a "
    f"friend and carry a beacon, a probe and a shovel at all times when crossing open slopes in winter."
    for i in range(1, 9))   # ~60 words a paragraph, ~480 words: splits into chunks with overlap


def node(nid, parent, role, content, t, meta=None):
    return {"id": nid, "parent": parent, "children": [],
            "message": {"id": nid, "author": {"role": role, "name": None}, "content": content,
                        "create_time": t, "metadata": meta or {}}}


def conv_a():
    m = {"root": {"id": "root", "message": None, "parent": None, "children": ["ctx"]}}
    chain = [
        node("ctx", "root", "user", {"content_type": "user_editable_context", "user_profile": "Made-up profile.",
                                     "user_instructions": "Be brief."}, 1.0),
        node("u1", "ctx", "user", {"content_type": "multimodal_text", "parts": [
            {"content_type": "image_asset_pointer", "asset_pointer": "file-service://file-img1", "width": 4,
             "height": 4}, "How do I plan a backcountry hut trip with a trail map?"]}, 2.0,
            {"attachments": [{"id": "file-img1", "name": "trailmap.png", "size": 40, "mime_type": "image/png"},
                             {"id": "file-gone", "name": "permit.pdf", "size": 900, "mime_type": "application/pdf"}]}),
        node("t1", "u1", "assistant", {"content_type": "thoughts", "thoughts": [
            {"summary": "Thinking about huts", "content": "Secret thinking words zebra.", "chunks": [],
             "finished": True}]}, 3.0),
        node("r1", "t1", "assistant", {"content_type": "reasoning_recap", "content": "Thought for 2 seconds"}, 4.0),
        node("a1", "r1", "assistant", {"content_type": "text", "parts": [
            LONG + "\n\nYour packing list is at sandbox:/mnt/data/packing_list.csv"]}, 5.0),
        node("u2", "a1", "user", {"content_type": "text", "parts": ["okay"]}, 6.0),
        node("a2", "u2", "assistant", {"content_type": "text", "parts": ["Great, have fun out there."]}, 7.0),
        node("u3", "a2", "user", {"content_type": "multimodal_text", "parts": [
            {"content_type": "audio_transcription", "text": "What about bringing my dog on the glacier hike?",
             "direction": "in"},
            {"content_type": "audio_asset_pointer", "asset_pointer": "sediment://file_voice1", "size_bytes": 10}]},
            8.0),
        node("a3", "u3", "assistant", {"content_type": "text", "parts": [
            "Dogs need booties on the glacier and a leash near crevasses."]}, 9.0),
    ]
    for n in chain:
        m[n["id"]] = n
    return {"id": "conv-a", "conversation_id": "conv-a", "title": "Hut trip planning", "create_time": 1.0,
            "update_time": 9.0, "current_node": "a3", "conversation_template_id": "g-p-trips",
            "default_model_slug": "gpt-test", "is_archived": False, "mapping": m}


def conv_b():
    m = {"root": {"id": "root", "message": None, "parent": None, "children": ["b1"]},
         "b1": node("b1", "root", "user", {"content_type": "text", "parts": ["ok"]}, 10.0),
         "b2": node("b2", "b1", "assistant", {"content_type": "text", "parts": ["Sure."]}, 11.0),
         "b3": node("b3", "b2", "assistant", {"content_type": "weird_widget", "widget": {"x": 1}}, 12.0)}
    return {"id": "conv-b", "conversation_id": "conv-b", "title": "Short one", "create_time": 10.0,
            "update_time": 12.0, "current_node": "b3", "conversation_template_id": None, "mapping": m,
            "brand_new_flag": True}


def make_zip(path):
    files = {
        "conversations-000.json": json.dumps([conv_a()]),
        "conversations-001.json": json.dumps([conv_b()]),
        "file-img1.dat": PNG,
        "file-lib1.dat": b"%PDF-1.4 made up",
        "conversation_asset_file_names.json": json.dumps({"file-img1.dat": "trailmap.png"}),
        "library_files.json": json.dumps([{"file_id": "file-lib1", "file_name": "gear.pdf", "mime_type":
                                           "application/pdf", "gizmo_id": "g-p-trips", "is_project": True,
                                           "origination_thread_id": "conv-a", "origination_message_id": "a1",
                                           "id": {"id": "x", "partition_key": "y"}}]),
        "group_chats.json": json.dumps({"chats": [{"id": "gc-1", "name": "Trip crew", "created_at":
                                                   "2026-01-01T00:00:00Z", "messages": [
            {"id": "g1", "role": "user", "text": "Who brings the stove?", "created_at": "2026-01-01T00:01:00Z"},
            {"id": "g2", "role": "assistant", "text": "I can list stoves.", "created_at": "2026-01-01T00:02:00Z"}]}]}),
        "user.json": json.dumps({"id": "user-1", "email": "someone@example.invalid"}),
        "mystery.json": json.dumps({"surprise": 1}),
        "index.html": "<html></html>",
    }
    files["export_manifest.json"] = json.dumps({"export_files": [{"path": p, "size_bytes": 1} for p in files]})
    with zipfile.ZipFile(path, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    d = tmp_path_factory.mktemp("hdb")
    zips = d / "zips"
    zips.mkdir()
    make_zip(zips / "chatgpt-export.zip")
    (zips / "other.zip").write_bytes(b"not a zip")
    old = os.path.getmtime(zips / "chatgpt-export.zip") - 100
    with zipfile.ZipFile(zips / "older.zip", "w") as z:
        z.writestr("conversations-000.json", "[]")
    os.utime(zips / "older.zip", (old, old))
    os.environ["HARVEST_ZIP_DIR"] = str(zips)
    os.environ["HARVEST_EMBEDDER"] = "fake"
    return {"db": str(d / "harvest.db"), "zips": zips, "dir": d}


def counts(path):
    c = db.connect(Path(path))   # order 010: chunks and vectors are in the attached harvest-derived.db
    tables = ["imports", "sessions", "messages", "message_parts", "artifacts", "artifact_links", "side_records",
              "blobs", "export_members", "shape_findings", "raw_versions", "chunks", "chunk_messages", "embeddings",
              "exchanges"]
    return {t: c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables}


def test_import_known_and_report_unknown(env, capsys):
    assert import_zip.newest_zip(env["zips"]).name == "chatgpt-export.zip"
    assert import_zip.main(["--db", env["db"]]) == 0
    out = capsys.readouterr().out
    assert "sessions_chat: 2" in out and "shape findings:" in out
    c = db.connect(db.db_path(env["db"]))
    msg = {r["platform_message_id"]: r for r in c.execute("SELECT * FROM messages")}
    assert msg["u3"]["is_voice"] == 1 and "dog" in msg["u3"]["text"]
    assert msg["t1"]["channel"] == "thinking" and msg["r1"]["channel"] == "thinking"
    assert msg["ctx"]["channel"] == "context"
    assert msg["b3"]["channel"] == "unknown" and "weird_widget" in msg["b3"]["raw_json"]
    assert [msg[k]["seq"] for k in ("ctx", "u1", "a3")] == [0, 1, 8]
    found = {(r["finding"], r["detail"]) for r in c.execute("SELECT * FROM shape_findings")}
    assert ("new_enum", "weird_widget") in found and ("new_file", "*.json") in found
    assert ("new_key", "brand_new_flag") in found
    art = {r["platform_file_id"]: r for r in c.execute("SELECT * FROM artifacts")}
    assert art["file-img1"]["status"] == "present" and art["file-img1"]["sha256"]
    assert art["file-gone"]["status"] == "missing" and art["file_voice1"]["status"] == "missing"
    assert art["file-lib1"]["origin"] == "project_file" and art["file-lib1"]["project_key"]
    sandbox = [a for a in art.values() if a["origin"] == "sandbox_link"]
    assert sandbox and sandbox[0]["status"] == "path_only" and sandbox[0]["name"] == "packing_list.csv"
    links = {(r["platform_file_id"], r["link_kind"]) for r in c.execute(
        "SELECT a.platform_file_id, l.link_kind FROM artifact_links l JOIN artifacts a USING (artifact_key)")}
    assert ("file-gone", "attached") in links and ("file-lib1", "origin_message") in links
    s = {r["platform_session_id"]: r for r in c.execute("SELECT * FROM sessions")}
    assert s["conv-a"]["project_key"] and s["gc-1"]["kind"] == "group_chat"
    assert c.execute("SELECT sensitive FROM side_records WHERE record_type='user'").fetchone()[0] == 1
    imp = c.execute("SELECT * FROM imports").fetchone()
    assert imp["layout"] == "chatgpt.dat-at-root" and imp["shape_verdict"] == "new-but-compatible"


def test_second_import_changes_nothing(env, capsys):
    before = counts(env["db"])
    import_zip.main([str(env["zips"] / "chatgpt-export.zip"), "--db", env["db"]])
    assert "already imported" in capsys.readouterr().out
    assert counts(env["db"]) == before


def test_dry_run_writes_nothing(env, capsys):
    before = counts(env["db"])
    embed.main(["--db", env["db"], "--dry-run"])
    out = capsys.readouterr().out
    assert "exchange:" in out and "mine:" in out and "dry run" in out
    assert counts(env["db"]) == before


def test_embed_chunks_and_resumes(env, capsys):
    embed.main(["--db", env["db"]])
    c = db.connect(db.db_path(env["db"]))
    n = counts(env["db"])
    assert n["chunks"] > 0 and n["embeddings"] == n["chunks"]
    texts = [r[0] for r in c.execute("SELECT text FROM chunks")]
    assert not any("zebra" in t for t in texts)           # thinking left out
    assert not any(t.strip() in ("ok\n\nSure.", "ok Sure.") for t in texts)   # filler left out
    long = c.execute("SELECT text, n_words FROM chunks WHERE stream='exchange' AND session_key=(SELECT "
                     "session_key FROM sessions WHERE platform_session_id='conv-a') ORDER BY chunk_key").fetchall()
    assert len(long) >= 3 and max(r[1] for r in long) <= 170      # order 013: exchange-v1, 170 words
    assert long[1][0].split()[:5] == long[0][0].split()[-27:][:5]   # 27 words carried over
    assert not any(t.startswith("okay") for t in texts)   # "okay" + a 5-word reply is under 8 words: filler
    assert c.execute("SELECT COUNT(*) FROM chunks WHERE stream='mine' AND text LIKE '%glacier%'").fetchone()[0] == 1
    capsys.readouterr()
    embed.main(["--db", env["db"]])
    out = capsys.readouterr().out
    assert "to embed: 0 chunks" in out and "new chunks 0" in out
    assert counts(env["db"]) == n


def test_search_leads_back_to_session_messages_files(env, capsys):
    c = db.connect(db.db_path(env["db"]))
    recipe = db.load_recipe(None)
    hits = search.search(c, recipe, "backcountry hut trip trail map", n=3)
    top = hits[0]
    assert top["session_id"] == "conv-a" and top["title"] == "Hut trip planning"
    assert "u1" in top["message_ids"]
    files = {f["id"]: f["status"] for f in top["files"]}
    assert files.get("file-img1") == "present" and files.get("file-gone") == "missing"
    mine = search.search(c, recipe, "dog glacier", n=1, mine=True)
    assert mine[0]["message_ids"] == ["u3"]
    search.main(["backcountry hut trip trail map", "--db", env["db"], "-n", "1"])
    out = capsys.readouterr().out
    assert "[conv-a]" in out and "file: trailmap.png (image, present, " in out
    assert c.execute("SELECT COUNT(*) FROM chunks_fts WHERE chunks_fts MATCH 'glacier'").fetchone()[0] >= 1
    assert c.execute("SELECT COUNT(*) FROM titles_fts WHERE titles_fts MATCH 'hut'").fetchone()[0] == 1


def test_recipe_values_need_a_new_name(env, tmp_path):
    r = tmp_path / "r.toml"
    r.write_text(db.DEFAULT_RECIPE.read_text().replace("max_words = 170", "max_words = 100"))
    with pytest.raises(SystemExit, match="new name"):
        embed.main(["--db", env["db"], "--recipe", str(r), "--dry-run"])


def test_no_conversations_is_refused(env, tmp_path):
    z = tmp_path / "bad.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("conversations-000.json", "{not json")
    with pytest.raises(SystemExit, match="refused"):
        import_zip.main([str(z), "--db", str(tmp_path / "x.db")])
