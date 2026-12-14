"""Order 027: the Claude Code cloud files and the frames artifact list, on made-up zips in the export's shapes.
No real chat content, no model calls, fake embedder.
"""

import pytest

from harvest_db import claude_cloud, db, embed, import_claude, import_zip, verify
from tests.test_claude_import import conversations, make

T0 = "2026-05-01T10:00:00Z"
T1 = "2026-05-01T10:00:05Z"
T2 = "2026-05-01T10:00:09Z"
T3 = "2026-05-01T10:01:00Z"
SAID = "Made up lantern answer about the orchard ladders and the blue rain barrels by the shed."
MINE = "Made up question from me about planting turnips beside the gravel path this spring season."
AGENT = "Made up agent reply about moving the hammock frame toward the quiet maple corner."
HARNESS = "made up wake envelope pelican words"


def cloud_records():
    turns = [
        {"session_id": "cse_1", "created_at": T0, "role": "user", "content": [{"type": "text", "text": HARNESS}]},
        {"session_id": "cse_1", "created_at": T1, "role": "assistant", "part": 1, "parts": 2,
         "content": [{"type": "thinking", "thinking": "made up hidden otter"},
                     {"type": "text", "text": SAID[:40]}]},
        {"session_id": "cse_1", "created_at": T1, "role": "assistant", "part": 2, "parts": 2,
         "content": [{"type": "text", "text": SAID[40:], "continues_previous_block": True},
                     {"type": "tool_use", "tool_use_id": "tu1", "name": "Bash", "input": {"command": "ls"}}]},
        {"session_id": "cse_1", "created_at": T2, "role": "user",
         "content": [{"type": "tool_result", "tool_use_id": "tu1", "content": "made up listing", "is_error": False}]},
        {"session_id": "cse_2", "created_at": T3, "role": "assistant", "content": "Made up second session words."},
    ]
    msgs = [
        {"message_id": "m1", "channel_id": "ch1", "in_timeline": True, "author_account_uuid": "acct",
         "body_format": "markdown", "text": MINE, "created_at": T0},
        {"message_id": "m2", "channel_id": "ch1", "in_timeline": True, "author_agent_id": "ag1",
         "text": AGENT, "created_at": T1, "reactions": [{"emoji": "+1"}]},
        {"message_id": "m3", "channel_id": "ch1", "thread_root_message_id": "m1", "in_timeline": False,
         "author_agent_id": "ag2", "text": AGENT + " In the thread.", "created_at": T2},
        {"message_id": "m4", "channel_id": "ch1", "in_timeline": True, "author_routine_id": "r1",
         "relayed_from_routine_id": "r1", "text": "Made up routine post about the weekly garden check.",
         "created_at": T3},
        {"message_id": "m5", "channel_id": "ch1", "in_timeline": True, "notice": "made up notice", "text": "",
         "created_at": T3},
    ]
    w = lambda x: {"claude_code_cloud": x}
    return {
        "claude_code_cloud/channel_session_transcripts.json": w(turns),
        "claude_code_cloud/channels/messages.json": w(msgs),
        "claude_code_cloud/channels/channels.json": w([{"channel_id": "ch1", "owner_account_uuid": "acct",
                                                        "visibility": "private",
                                                        "content": {"name": "Made up garden", "topic": "t"},
                                                        "agent": {"agent_id": "ag1", "instructions": "i"}}]),
        "claude_code_cloud/channels/memberships.json": w([{"channel_id": "ch1", "account_uuid": "acct"}]),
        "claude_code_cloud/channels/channel_groups.json": w([{"group_id": "g1", "name": "made up"}]),
        "claude_code_cloud/channels/channels_in_groups.json": w([{"group_id": "g1", "channel_id": "ch1"}]),
        "claude_code_cloud/channels/agents.json": w([{"agent_id": "ag1", "name": "made up"}]),
        "claude_code_cloud/channels/routines.json": w([{"routine_id": "r1", "name": "made up", "prompt": "p",
                                                        "schedule": "0 9 * * *"}]),
        "claude_code_cloud/channels/routine_runs.json": w([{"routine_id": "r1", "status": "done",
                                                            "session_id": "cse_2"}]),
        "claude_code_cloud/channels/channel_memory_files.json": w([{"channel": "ch1", "path": "/MEMORY.md",
                                                                    "content": "made up memory"}]),
        "claude_code_cloud/channels/project_files.json": w([{"project_id": "ch1", "path": "a.md",
                                                             "size_bytes": 3}]),
        "claude_code_cloud/brand_new.json": w([{"x": 1}]),
    }


def frames_members():
    art = {"id": "art-1", "kind": "html", "active_version": "v1", "versions": [{"id": "v1", "title": "First"}]}
    listing = {"artifacts": [
        {"id": "art-1", "link": "https://example.invalid/a1", "title": "First", "type": "html", "kind": "html",
         "created_at": T0, "visibility": "private", "view_count": 2},
        {"id": "art-9", "link": "https://example.invalid/a9", "title": "Listed only", "type": "html", "kind": "html",
         "created_at": T1, "visibility": "private", "view_count": 0}]}
    return {"artifacts/art-1/artifact.json": art,
            "artifacts/art-1/versions/v1.files.json": {"files": [{"exported_as": "pages/v1/index.html"}]},
            "artifacts/art-1/pages/v1/index.html": b"<html>one</html>",
            "artifacts/artifacts.json": listing}


@pytest.fixture
def lib(tmp_path, monkeypatch):
    monkeypatch.setenv("HARVEST_LIBRARY", str(tmp_path / "library"))
    (tmp_path / "zips").mkdir()
    return {"db": str(tmp_path / "library" / "harvest.db"), "dir": tmp_path / "zips"}


def zips(d):
    return {"conversations": make(d / "conversations-000.zip", {"conversations.json": conversations()}),
            "claude_code_cloud": make(d / "claude_code_cloud-000.zip", cloud_records()),
            "frames": make(d / "frames-000.zip", frames_members())}


def snapshot(c):
    out = {}
    for t in ("sessions", "messages", "message_parts", "side_records", "artifacts", "artifact_versions",
              "raw_versions", "import_records", "export_members", "shape_findings", "record_seen"):
        out[t] = [tuple(r) for r in c.execute(f"SELECT * FROM {t} ORDER BY 1, 2, 3")]
    return out


def test_turns_join_parts():
    recs = cloud_records()["claude_code_cloud/channel_session_transcripts.json"]["claude_code_cloud"]
    ts, problems = claude_cloud.turns(recs)
    assert not problems and len(ts) == 4
    a = ts[1]
    assert [b["type"] for b in a["blocks"]] == ["thinking", "text", "tool_use"]
    assert a["blocks"][1]["text"] == SAID and len(a["raw"]) == 2
    _, problems = claude_cloud.turns([{**recs[2]}])
    assert problems == ["part with no part before it"]


def test_command_reads_zips_already_imported(lib, capsys):
    z = zips(lib["dir"])
    # the importer before order 027: these files were kept as members only
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(import_claude.claude_cloud, "read", lambda imp: None)
        assert import_zip.main([str(p) for p in z.values()] + ["--db", lib["db"]]) == 0
    c = db.connect(db.db_path(lib["db"]))
    q = lambda sql, *a: c.execute(sql, a).fetchone()[0]
    assert q("SELECT COUNT(*) FROM sessions WHERE kind <> 'chat'") == 0
    c.close()

    assert claude_cloud.main(["--db", lib["db"]]) == 0
    c = db.connect(db.db_path(lib["db"]))
    q = lambda sql, *a: c.execute(sql, a).fetchone()[0]
    kinds = dict(c.execute("SELECT kind, COUNT(*) FROM sessions GROUP BY kind").fetchall())
    assert kinds == {"chat": 2, "code_session": 2, "channel": 1, "channel_thread": 1}

    # transcripts: parts joined, the harness's turns are not Todd's words
    s = c.execute("SELECT * FROM sessions WHERE platform_session_id='cse_1'").fetchone()
    rows = c.execute("SELECT seq, role, channel, text FROM messages WHERE session_key=? ORDER BY seq",
                     (s["session_key"],)).fetchall()
    assert [(r[1], r[2]) for r in rows] == [("system", "context"), ("assistant", "said"), ("tool", "tool")]
    assert rows[1][3] == SAID and s["title"] == SAID[:80]
    assert q("SELECT COUNT(*) FROM messages WHERE role='user' AND text LIKE '%pelican%'") == 0
    parts = [r[0] for r in c.execute("SELECT part_kind FROM message_parts JOIN messages USING (message_key) "
                                     "WHERE session_key=? AND seq=1 ORDER BY ordinal", (s["session_key"],))]
    assert parts == ["thinking", "text", "tool_use"]

    # channel messages: only the account's message is role user; agents and routines are assistant
    roles = dict(c.execute("SELECT platform_message_id, role FROM messages WHERE content_type <> 'cc_transcript' "
                           "AND session_key IN (SELECT session_key FROM sessions WHERE kind LIKE 'channel%')"))
    assert roles == {"m1": "user", "m2": "assistant", "m3": "assistant", "m4": "assistant", "m5": "system"}
    th = c.execute("SELECT * FROM sessions WHERE kind='channel_thread'").fetchone()
    assert th["platform_session_id"] == "thread:m1" and th["title"].startswith("Made up garden: ")
    assert q("SELECT parent_platform_id FROM messages WHERE platform_message_id='m3'") == "m1"

    # side records: every other file, whole; the routine run links its session
    side = dict(c.execute("SELECT record_type, COUNT(*) FROM side_records GROUP BY record_type").fetchall())
    for t in ("channel", "channel_membership", "channel_group", "channel_in_group", "agent", "routine",
              "routine_run", "channel_memory_file", "project_file", "cloud:brand_new", "artifact_listing"):
        assert side.get(t), t
    assert side["artifact_listing"] == 2
    assert q("SELECT session_key FROM side_records WHERE record_type='routine_run'") == \
        q("SELECT session_key FROM sessions WHERE platform_session_id='cse_2'")
    assert q("SELECT COUNT(*) FROM shape_findings WHERE path='claude_code_cloud/brand_new.json'") == 1

    # the artifact list: never a second row for an artifact the folders already made
    arts = dict(c.execute("SELECT platform_file_id, status FROM artifacts WHERE origin='claude_artifact'"))
    assert arts == {"art-1": "present", "art-9": "missing"}
    roles = dict(c.execute("SELECT member_path, role FROM export_members WHERE member_path LIKE "
                           "'claude_code_cloud/%' OR member_path='artifacts/artifacts.json'"))
    assert set(roles.values()) <= {"conversations", "side_file"} and len(roles) == 13
    before = snapshot(c)
    c.close()

    # a second run adds nothing
    capsys.readouterr()
    assert claude_cloud.main(["--db", lib["db"]]) == 0
    assert "added: nothing" in capsys.readouterr().out
    c = db.connect(db.db_path(lib["db"]))
    assert snapshot(c) == before
    c.close()

    # verify passes; embed chunks the new messages, and only the account's words are 'mine'
    assert verify.main(["--db", lib["db"]]) == 0
    assert embed.main(["--db", lib["db"]]) == 0
    c = db.connect(db.db_path(lib["db"]))
    chunked = {r[0] for r in c.execute("SELECT DISTINCT s.kind FROM derived.chunks k JOIN sessions s "
                                       "USING (session_key)")}
    assert {"code_session", "channel", "channel_thread"} <= chunked
    mine = " ".join(r[0] for r in c.execute("SELECT text FROM derived.chunks WHERE role='user'"))
    assert "turnips" in mine and "hammock" not in mine and "pelican" not in mine and "garden check" not in mine
    alltext = " ".join(r[0] for r in c.execute("SELECT text FROM derived.chunks WHERE stream <> 'harness'"))
    assert "lantern" in alltext and "hammock" in alltext and "otter" not in alltext and "pelican" not in alltext
    harness = " ".join(r[0] for r in c.execute("SELECT text FROM derived.chunks WHERE stream = 'harness'"))
    assert "pelican" in harness   # order 033: the harness turns get their own stream
    c.close()


def test_fresh_import_reads_them_and_conversations_never_mark_them_absent(lib):
    z = zips(lib["dir"])
    assert import_zip.main([str(p) for p in z.values()] + ["--db", lib["db"]]) == 0
    c = db.connect(db.db_path(lib["db"]))
    q = lambda sql, *a: c.execute(sql, a).fetchone()[0]
    assert q("SELECT COUNT(*) FROM sessions WHERE kind IN ('code_session','channel','channel_thread')") == 4
    assert q("SELECT COUNT(*) FROM export_members WHERE role='unknown'") == 0
    n = q("SELECT COUNT(*) FROM messages")
    c.close()
    assert claude_cloud.main(["--db", lib["db"]]) == 0   # the command after a full import adds nothing
    newer = conversations()[:1]
    newer[0]["updated_at"] = "2026-06-01T00:00:00Z"   # an export newer than the cloud zip
    later = make(lib["dir"] / "conversations-001.zip", {"conversations.json": newer})
    assert import_zip.main([str(later), "--db", lib["db"]]) == 0
    c = db.connect(db.db_path(lib["db"]))
    assert c.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == n
    absent = {r[0] for r in c.execute(
        "SELECT s.kind FROM record_seen r JOIN sessions s ON r.tbl='sessions' AND r.record_key=s.session_key "
        "WHERE r.absent_since_import_id IS NOT NULL")}
    assert absent == {"chat"}   # conv-2 only; the cloud sessions belong to claude_code_cloud
    c.close()


def test_a_zip_not_imported_is_refused(lib):
    p = make(lib["dir"] / "claude_code_cloud-000.zip", cloud_records())
    with pytest.raises(SystemExit, match="not imported yet"):
        claude_cloud.main([str(p), "--db", lib["db"]])
