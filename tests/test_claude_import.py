"""Order 012: the Claude importer on made-up zips in the shape of the six-zip Claude export. No real chat content,
no model calls, fake embedder.
"""

import json
import zipfile

import pytest

import config
from harvest_db import db, embed, import_claude, import_zip, verify

PNG = b"\x89PNG\r\n\x1a\n" + b"\x02" * 40
ROOT = "00000000-0000-4000-8000-000000000000"
WORDS = "Plan the made up garden beds with raised boxes, drip lines and a compost corner by the fence."


def cmsg(uuid, parent, sender, t, content, **kw):
    return {"uuid": uuid, "parent_message_uuid": parent, "sender": sender, "created_at": t, "updated_at": t,
            "text": "", "content": content, "attachments": kw.get("attachments", []), "files": kw.get("files", [])}


def conversations():
    a = [
        cmsg("h1", ROOT, "human", "2026-01-01T10:00:00Z", [{"type": "text", "text": WORDS}],
             attachments=[{"file_name": "notes.txt", "file_type": "text/plain", "file_size": 12,
                           "extracted_content": "made up notes"}],
             files=[{"file_name": "photo.png", "file_uuid": "file-uuid-1"}]),
        cmsg("a1", "h1", "assistant", "2026-01-01T10:00:05Z", [
            {"type": "thinking", "thinking": "secret zebra thinking"},
            {"type": "tool_use", "name": "create_file", "input": {"path": "/mnt/out/plan.md",
                                                                 "file_text": "made up plan"}},
            {"type": "tool_result", "name": "create_file", "content": [{"type": "text", "text": "tool walrus ok"}]},
            {"type": "tool_use", "name": "present_files", "input": {"filepaths": ["/mnt/out/plan.md"]}},
            {"type": "text", "text": WORDS + " Here is the plan."}]),
        cmsg("h2", "a1", "human", "2026-01-01T10:01:00Z", [{"type": "text", "text": "first try, edited away"}]),
        cmsg("h2b", "a1", "human", "2026-01-01T10:02:00Z", [{"type": "text", "text": WORDS + " Second try."}]),
        cmsg("a2", "h2b", "assistant", "2026-01-01T10:02:05Z", [
            {"type": "injected_prompt_block", "text": "injected heron words"},
            {"type": "token_budget"}, {"type": "brand_new_block"},
            {"type": "text", "text": WORDS + " Final answer."}]),
    ]
    b = [cmsg("x1", ROOT, "human", "2026-02-01T09:00:00Z", [{"type": "text", "text": "hello there"}]),
         cmsg("x2", "x1", "assistant", "2026-02-01T09:00:03Z", [{"type": "thinking", "thinking": "only thinking"}])]
    return [{"uuid": "conv-1", "name": "Garden plan", "summary": "A made up summary.", "created_at":
             "2026-01-01T10:00:00Z", "updated_at": "2026-01-01T10:02:05Z", "account": {"uuid": "acct"},
             "chat_messages": a},
            {"uuid": "conv-2", "name": "Hello", "summary": "", "created_at": "2026-02-01T09:00:00Z",
             "updated_at": "2026-02-01T09:00:03Z", "account": {"uuid": "acct"}, "chat_messages": b}]


def make(path, members):
    with zipfile.ZipFile(path, "w") as z:
        for name, data in members.items():
            z.writestr(name, data if isinstance(data, bytes) else json.dumps(data))
    return path


def six(d, conv=None):
    proj = {"uuid": "proj-1", "name": "Made up project", "description": "desc", "prompt_template": "be kind",
            "updated_at": "2026-03-01T00:00:00Z",
            "docs": [{"uuid": "doc-1", "filename": "brief.md", "content": "made up doc", "created_at":
                      "2026-03-01T00:00:00Z"}]}
    art = {"id": "art-1", "kind": "html", "active_version": "v2", "updated_at": "2026-03-02T00:00:00Z",
           "versions": [{"id": "v1", "title": "First"}, {"id": "v2", "title": "Second"}]}
    return {
        "conversations": make(d / "conversations-000.zip", {"conversations.json": conv or conversations()}),
        "projects": make(d / "projects-000.zip", {"projects/proj-1.json": proj,
                                                  "projects/proj-2.json": {**proj, "uuid": "proj-2", "docs": []}}),
        "memories": make(d / "memories-000.zip", {"memories/mem-1.json": {"account_uuid": "acct",
                                                                         "conversations_memory": "made up"}}),
        "frames": make(d / "frames-000.zip", {
            "artifacts/art-1/artifact.json": art,
            "artifacts/art-1/comments.json": [{"comments": [{"body": "made up comment"}]}],
            "artifacts/art-1/versions/v1.files.json": {"files": [{"exported_as": "pages/v1/index.html"}]},
            "artifacts/art-1/versions/v2.files.json": {"files": [{"exported_as": "pages/v2/index.html"}]},
            "artifacts/art-1/pages/v1/index.html": b"<html>one</html>",
            "artifacts/art-1/pages/v2/index.html": b"<html>two</html>",
            "artifacts/art-1/pages/v2/font.woff2": b"wOF2made up"}),
        "light_metadata": make(d / "light_metadata-000.zip", {"users.json": [{"uuid": "acct", "email": "x@y.z"}],
                                                              "login_history.json": [{"ip": "0.0.0.0"}]}),
        "claude_code_cloud": make(d / "claude_code_cloud-000.zip", {
            "claude_code_cloud/routines.json": [{"routine_id": "r1", "name": "made up"}],
            "claude_code_cloud/routine_runs.json": [{"routine_id": "r1", "session_id": "s1"}]}),
    }


def chatgpt_zip(path):
    m = {"root": {"id": "root", "message": None, "parent": None, "children": ["u"]},
         "u": {"id": "u", "parent": "root", "children": [], "message": {
             "id": "u", "author": {"role": "user"}, "content": {"content_type": "text", "parts": [WORDS]},
             "create_time": 1.0, "metadata": {}}}}
    c = [{"id": "g1", "title": "Gpt", "create_time": 1.0, "update_time": 2.0, "current_node": "u", "mapping": m}]
    return make(path, {"conversations-000.json": c, "file-a.dat": PNG, "user.json": {"id": "made-up"}})


@pytest.fixture
def lib(tmp_path, monkeypatch):
    monkeypatch.setenv("HARVEST_LIBRARY", str(tmp_path / "library"))
    monkeypatch.setattr(config, "MIN_FREE_GB", 0.0)
    (tmp_path / "zips").mkdir()
    return {"db": str(tmp_path / "library" / "harvest.db"), "dir": tmp_path / "zips"}


def snap(c, platform):
    rows = {}
    for t, key in (("sessions", "session_key"), ("messages", "message_key"), ("artifacts", "artifact_key"),
                   ("projects", "project_key")):
        plat = "(SELECT platform FROM sessions WHERE session_key = x.session_key)" if t == "messages" else "x.platform"
        rows[t] = c.execute(f"SELECT x.*, r.first_import_id, r.last_import_id, r.absent_since_import_id FROM {t} x "
                            f"LEFT JOIN record_seen r ON r.tbl='{t}' AND r.record_key = x.{key} "
                            f"WHERE {plat} = ? ORDER BY x.{key}", (platform,)).fetchall()
        rows[t] = [tuple(r) for r in rows[t]]
    return rows


def test_detects_categories_and_chatgpt(lib):
    z = six(lib["dir"])
    assert all(import_claude.is_claude(p) for p in z.values())
    assert not import_claude.is_claude(chatgpt_zip(lib["dir"] / "gpt.zip"))
    flat = make(lib["dir"] / "flat.zip", {"export/conversations.json": conversations(), "export/users.json": []})
    assert import_claude.is_claude(flat)
    assert import_claude.prefix_of(["projects/a.json", "projects/b.json"]) == ""   # a real folder is kept


def test_six_zips_import_safely(lib, capsys):
    gpt = chatgpt_zip(lib["dir"] / "gpt.zip")
    assert import_zip.main([str(gpt), "--db", lib["db"]]) == 0
    c = db.connect(db.db_path(lib["db"]))
    before = snap(c, "chatgpt")
    c.close()

    z = six(lib["dir"])
    # projects first: a projects zip, then conversations, in one call; the rest after
    assert import_zip.main([str(z["projects"]), str(z["conversations"]), "--db", lib["db"]]) == 0
    assert import_zip.main([str(p) for k, p in z.items() if k not in ("projects", "conversations")]
                           + ["--db", lib["db"]]) == 0
    c = db.connect(db.db_path(lib["db"]))
    q = lambda sql, *a: c.execute(sql, a).fetchone()[0]
    assert q("SELECT COUNT(*) FROM imports WHERE platform='claude' AND status='done'") == 6
    layouts = {r[0] for r in c.execute("SELECT layout FROM imports WHERE platform='claude'")}
    assert layouts == {f"claude.{k}" for k in z}
    assert q("SELECT COUNT(*) FROM sessions WHERE platform='claude'") == 2
    assert q("SELECT COUNT(*) FROM messages m JOIN sessions s USING (session_key) WHERE s.platform='claude'") == 7
    assert q("SELECT COUNT(*) FROM projects WHERE platform='claude' AND name IS NOT NULL") == 2

    # nothing marked absent, though the projects zip came before the conversations zip and others after
    assert q("SELECT COUNT(*) FROM record_seen WHERE absent_since_import_id IS NOT NULL") == 0
    assert snap(c, "chatgpt") == before

    # roles: every member has one, none unknown
    roles = dict(c.execute("SELECT m.role, COUNT(*) FROM export_members m JOIN imports i USING (import_id) "
                           "WHERE i.platform='claude' GROUP BY m.role").fetchall())
    assert roles == {"conversations": 1, "side_file": 11, "blob": 3}

    # the tree: h2 is an edit off the main path; summary, human -> user
    s = c.execute("SELECT * FROM sessions WHERE platform_session_id='conv-1'").fetchone()
    assert s["platform_summary"] == "A made up summary." and s["current_leaf_id"] == "a2"
    rows = c.execute("SELECT platform_message_id, seq, on_main_path, role, channel, text FROM messages "
                     "WHERE session_key=? ORDER BY message_key", (s["session_key"],)).fetchall()
    assert [(r[0], r[1], r[2]) for r in rows] == [("h1", 0, 1), ("a1", 1, 1), ("h2b", 2, 1), ("a2", 3, 1),
                                                   ("h2", None, 0)]
    assert {r[3] for r in rows} == {"user", "assistant"}

    # thinking, tool and injected text never reach messages.text; they are parts
    texts = " ".join(r[0] for r in c.execute("SELECT text FROM messages"))
    for word in ("zebra", "walrus", "heron", "made up plan"):
        assert word not in texts
    kinds = [r[0] for r in c.execute("SELECT part_kind FROM message_parts p JOIN messages m USING (message_key) "
                                     "WHERE m.platform_message_id='a1' ORDER BY ordinal")]
    assert kinds == ["thinking", "tool_use", "tool_result", "tool_use", "text"]
    assert q("SELECT channel FROM messages WHERE platform_message_id='x2'") == "thinking"
    assert q("SELECT n_seen FROM shape_findings WHERE finding='new_enum' AND detail='brand_new_block'") == 1

    # files and artifacts
    art = {r["platform_file_id"]: r for r in c.execute("SELECT * FROM artifacts WHERE platform='claude'")}
    created = [r for r in art.values() if r["name"] == "plan.md"]
    assert len(created) == 1 and created[0]["text_content"] == "made up plan"
    assert q("SELECT COUNT(*) FROM artifact_links l JOIN artifacts a USING (artifact_key) WHERE a.name='plan.md'") == 2
    assert art["file-uuid-1"]["status"] == "missing"
    assert next(r for r in art.values() if r["name"] == "notes.txt")["text_content"] == "made up notes"
    assert art["doc-1"]["origin"] == "project_file" and art["doc-1"]["text_content"] == "made up doc"
    assert art["art-1"]["origin"] == "claude_artifact" and art["art-1"]["status"] == "present"
    v = c.execute("SELECT version_id, sha256 FROM artifact_versions ORDER BY version_id").fetchall()
    assert [r[0] for r in v] == ["v1", "v2"] and all(r[1] for r in v) and v[0][1] != v[1][1]

    # side records; users and login history are sensitive
    side = dict(c.execute("SELECT record_type, SUM(sensitive) || '/' || COUNT(*) FROM side_records "
                          "WHERE platform='claude' GROUP BY record_type").fetchall())
    assert side == {"memory": "0/1", "user": "1/1", "login_history": "1/1", "routine": "0/1",
                    "routine_run": "0/1", "artifact_comment": "0/1"}
    c.close()

    # a second run of each zip is refused and changes nothing
    capsys.readouterr()
    for p in z.values():
        import_zip.main([str(p), "--db", lib["db"]])
    assert capsys.readouterr().out.count("already imported") == 6

    # a ChatGPT import afterwards leaves Claude alone
    c = db.connect(db.db_path(lib["db"]))
    claude_before = snap(c, "claude")
    c.close()
    gpt2 = chatgpt_zip(lib["dir"] / "gpt2.zip")
    with zipfile.ZipFile(gpt2, "a") as zz:
        zz.writestr("notes.json", "{}")   # different bytes, a new import
    import_zip.main([str(gpt2), "--db", lib["db"]])
    c = db.connect(db.db_path(lib["db"]))
    assert snap(c, "claude") == claude_before

    # verify passes, and embed chunks the Claude sessions with the existing recipe
    c.close()
    assert verify.main(["--db", lib["db"]]) == 0
    assert embed.main(["--db", lib["db"]]) == 0
    c = db.connect(db.db_path(lib["db"]))
    n = c.execute("SELECT COUNT(*) FROM derived.chunks k JOIN sessions s USING (session_key) "
                  "WHERE s.platform='claude'").fetchone()[0]
    assert n > 0
    chunk_text = " ".join(r[0] for r in c.execute("SELECT text FROM derived.chunks"))
    assert "zebra" not in chunk_text and "first try" not in chunk_text
    c.close()


def test_newer_conversations_zip_marks_only_conversations(lib):
    z = six(lib["dir"])
    for p in z.values():
        import_zip.main([str(p), "--db", lib["db"]])
    newer = conversations()[:1]
    newer[0]["updated_at"] = "2026-04-01T00:00:00Z"
    later = make(lib["dir"] / "conversations-001.zip", {"conversations.json": newer})
    import_zip.main([str(later), "--db", lib["db"]])
    c = db.connect(db.db_path(lib["db"]))
    absent = c.execute("SELECT tbl, COUNT(*) FROM record_seen WHERE absent_since_import_id IS NOT NULL "
                       "GROUP BY tbl").fetchall()
    assert dict(absent) == {"sessions": 1, "messages": 2}   # conv-2 and its two messages; projects, frames kept
    c.close()
