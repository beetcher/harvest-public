"""Order 039: a later export chunks and embeds only what is new. Made-up exports, fake embedder, no model calls.

For each platform: export A (three chats) is imported and embedded. Export B holds A's chats unchanged, one of them
grown by new messages, and one new chat. Then a partial export leaves chats out. The real importer, chunker and embed
code run; only the exports and the embedder are made up.
"""

import json
import zipfile

import pytest

import config
from harvest_db import db, embed, import_zip

ROOT = "00000000-0000-4000-8000-000000000000"


def say(topic, i):
    return f"Made up note {i} about the {topic}: plan the steps, list the parts and check the order twice."


# --- ChatGPT exports -------------------------------------------------------------------------------------------

def gpt_conv(cid, turns, t):
    m = {"root": {"id": "root", "message": None, "parent": None, "children": []}}
    parent = "root"
    for i, text in enumerate(turns):
        mid = f"{cid}-m{i}"
        m[mid] = {"id": mid, "parent": parent, "children": [],
                  "message": {"id": mid, "author": {"role": "user" if i % 2 == 0 else "assistant"},
                              "content": {"content_type": "text", "parts": [text]}, "create_time": 1.0 + i,
                              "metadata": {}}}
        parent = mid
    return {"id": cid, "conversation_id": cid, "title": cid, "create_time": 1.0, "update_time": t,
            "current_node": parent, "mapping": m}


def gpt_zip(path, convs):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("conversations-000.json", json.dumps(convs))
        z.writestr("user.json", json.dumps({"id": "made-up"}))
    return path


# --- Claude exports --------------------------------------------------------------------------------------------

def claude_conv(cid, turns, updated):
    msgs, parent = [], ROOT
    for i, text in enumerate(turns):
        mid = f"{cid}-m{i}"
        t = f"2026-01-01T10:{i:02d}:00Z"
        msgs.append({"uuid": mid, "parent_message_uuid": parent, "sender": "human" if i % 2 == 0 else "assistant",
                     "created_at": t, "updated_at": t, "text": "", "content": [{"type": "text", "text": text}],
                     "attachments": [], "files": []})
        parent = mid
    return {"uuid": cid, "name": cid, "summary": "", "created_at": "2026-01-01T10:00:00Z", "updated_at": updated,
            "account": {"uuid": "acct"}, "chat_messages": msgs}


def claude_zip(path, convs):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("conversations.json", json.dumps(convs))
    return path


def turns(topic, n):
    return [say(topic, i) for i in range(n)]


def exports(platform, d):
    """(A, B, partial, B's file name) for one platform."""
    if platform == "chatgpt":
        conv, write = gpt_conv, gpt_zip
        stamp = lambda k: 100.0 * k
    else:
        conv, write = claude_conv, claude_zip
        stamp = lambda k: f"2026-0{k}-01T00:00:00Z"
    a = [conv("keep", turns("fence", 4), stamp(1)), conv("grow", turns("garden", 4), stamp(1)),
         conv("left", turns("canoe", 4), stamp(1))]
    b = [a[0], conv("grow", turns("garden", 8), stamp(2)), a[2], conv("fresh", turns("stove", 4), stamp(2))]
    partial = [b[1], b[3]]          # leaves "keep" and "left" out, holds nothing new
    names = [f"{platform}-{x}-000.zip" if platform == "chatgpt" else f"conversations-{x}.zip"
             for x in ("a", "b", "c")]
    return (write(d / names[0], a), write(d / names[1], b), write(d / names[2], partial))


@pytest.fixture
def lib(tmp_path, monkeypatch):
    monkeypatch.setenv("HARVEST_LIBRARY", str(tmp_path / "library"))
    monkeypatch.setattr(config, "MIN_FREE_GB", 0.0)
    (tmp_path / "zips").mkdir()
    return {"db": str(tmp_path / "library" / "harvest.db"), "dir": tmp_path / "zips"}


def state(dbp, platform):
    """{session id: {chunk_id: (chunk_key, vector bytes)}} for the platform, under the default recipe."""
    c = db.connect(db.db_path(dbp))
    out = {}
    for sid, cid, ck, vec in c.execute(
            "SELECT s.platform_session_id, k.chunk_id, k.chunk_key, e.vector FROM derived.chunks k "
            "JOIN sessions s USING (session_key) LEFT JOIN derived.embeddings e ON e.chunk_key = k.chunk_key "
            "WHERE s.platform = ?", (platform,)):
        out.setdefault(sid, {})[cid] = (ck, vec)
    c.close()
    return out


def run_embed(dbp, dry=False):
    conn = db.connect(db.db_path(dbp))
    try:
        return embed.run(conn, db.load_recipe(None), dry_run=dry)
    finally:
        conn.close()


@pytest.mark.parametrize("platform", ["chatgpt", "claude"])
def test_later_export_embeds_only_new(lib, platform):
    a, b, partial = exports(platform, lib["dir"])
    assert import_zip.main([str(a), "--db", lib["db"]]) == 0
    first = run_embed(lib["db"])
    assert first["embedded"] == first["new_chunks"] > 0
    s1 = state(lib["db"], platform)
    assert set(s1) == {"keep", "grow", "left"} and all(v[1] for ch in s1.values() for v in ch.values())

    # B: the dry run counts the work before it is done
    assert import_zip.main([str(b), "--db", lib["db"]]) == 0
    dry = run_embed(lib["db"], dry=True)
    assert state(lib["db"], platform) == s1                      # the dry run wrote nothing
    second = run_embed(lib["db"])
    s2 = state(lib["db"], platform)
    added = {sid: set(s2[sid]) - set(s1.get(sid, {})) for sid in s2}
    assert added["keep"] == set() and added["left"] == set()     # unchanged chats are not chunked again
    assert s2["keep"] == s1["keep"] and s2["left"] == s1["left"]   # same chunk rows, same vectors
    assert added["grow"] and added["fresh"] == set(s2["fresh"])
    for cid, row in s1["grow"].items():                          # the grown chat keeps every chunk it had
        assert s2["grow"][cid] == row
    new = sum(len(x) for x in added.values())
    assert second["new_chunks"] == second["embedded"] == new == dry["to_add"] == dry["vectors_to_make"]
    assert second["removed_chunks"] == dry["to_remove"] == 0

    # the partial export: chats it leaves out stay, with their chunks and vectors
    assert import_zip.main([str(partial), "--db", lib["db"]]) == 0
    c = db.connect(db.db_path(lib["db"]))
    absent = {r[0] for r in c.execute(
        "SELECT s.platform_session_id FROM record_seen r JOIN sessions s ON s.session_key = r.record_key "
        "WHERE r.tbl = 'sessions' AND r.absent_since_import_id IS NOT NULL AND s.platform = ?", (platform,))}
    c.close()
    assert absent == {"keep", "left"}                             # marked, not removed
    dry = run_embed(lib["db"], dry=True)
    assert dry["to_add"] == dry["to_remove"] == dry["vectors_to_make"] == 0
    third = run_embed(lib["db"])
    assert third["new_chunks"] == third["embedded"] == third["removed_chunks"] == 0
    assert state(lib["db"], platform) == s2

    # B a second time: the importer refuses the repeat, and embed adds nothing
    import_zip.main([str(b), "--db", lib["db"]])
    again = run_embed(lib["db"])
    assert again["new_chunks"] == again["embedded"] == again["removed_chunks"] == 0
    assert state(lib["db"], platform) == s2


def test_dry_run_counts_held_chunks_without_a_vector(lib, capsys):
    a, _, _ = exports("chatgpt", lib["dir"])
    import_zip.main([str(a), "--db", lib["db"]])
    run_embed(lib["db"])
    c = db.connect(db.db_path(lib["db"]))
    c.execute("DELETE FROM derived.embeddings WHERE chunk_key IN (SELECT chunk_key FROM derived.chunks LIMIT 2)")
    c.commit()
    c.close()
    capsys.readouterr()
    assert embed.main(["--db", lib["db"], "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "chunks to add 0," in out and "chunks to remove 0" in out
    assert "vectors to make with fake:word-hash-384: 2 (0 new chunks, 2 held chunks still without one)" in out
