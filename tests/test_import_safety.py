"""Order 011: the import safety layer on made-up ChatGPT zips. No real chat content, no model calls.

An older export and a newer one: the newer renames and moves a session, edits and adds a message, drops a session
and a message, and adds a session. Files repeat across members, so the store keeps fewer files than members.
"""

import json
import os
import sqlite3
import zipfile

import pytest

import config
from harvest_db import db, files, import_zip, reconcile, verify, zips

PNG = b"\x89PNG\r\n\x1a\n" + b"\x01" * 40
PDF = b"%PDF-1.4 made up bytes"


def msg(mid, parent, role, text, t):
    return {"id": mid, "parent": parent, "children": [],
            "message": {"id": mid, "author": {"role": role}, "content": {"content_type": "text", "parts": [text]},
                        "create_time": t, "metadata": {}}}


def conv(cid, title, project, msgs, t):
    m = {"root": {"id": "root", "message": None, "parent": None, "children": []}}
    parent = "root"
    for i, (mid, role, text) in enumerate(msgs):
        m[mid] = msg(mid, parent, role, text, 1.0 + i)
        parent = mid
    return {"id": cid, "conversation_id": cid, "title": title, "create_time": 1.0, "update_time": t,
            "current_node": parent, "conversation_template_id": project, "mapping": m}


def old_export():
    return [conv("c1", "Alpha", "g-p-one", [("m1", "user", "made up question"), ("m2", "assistant", "first answer")],
                 50.0),
            conv("c2", "Beta", None, [("n1", "user", "another"), ("n2", "assistant", "reply"),
                                      ("n3", "user", "later dropped")], 60.0),
            conv("c3", "Gamma", None, [("g1", "user", "this session is dropped later")], 100.0)]


def new_export():
    return [conv("c1", "Alpha renamed", "g-p-two", [("m1", "user", "made up question"),
                                                    ("m2", "assistant", "edited answer"),
                                                    ("m3", "user", "a new follow up")], 150.0),
            conv("c2", "Beta", None, [("n1", "user", "another"), ("n2", "assistant", "reply")], 60.0),
            conv("c4", "Delta", None, [("d1", "user", "brand new session")], 200.0)]


def make_zip(path, convs, extra=None):
    members = {"conversations-000.json": json.dumps(convs), "file-a.dat": PNG, "file-b.dat": PDF,
               "media/file-c.dat": PNG, "notes/readme.txt": b"made up note",
               "export_manifest.json": json.dumps({"export_files": []})}
    members.update(extra or {})
    with zipfile.ZipFile(path, "w") as z:
        for name, data in members.items():
            z.writestr(name, data)
    return path


@pytest.fixture
def lib(tmp_path, monkeypatch):
    monkeypatch.setenv("HARVEST_LIBRARY", str(tmp_path / "library"))
    monkeypatch.setenv("HARVEST_ZIP_DIR", str(tmp_path / "zips"))
    monkeypatch.setenv("HARVEST_INTAKE_INBOX", str(tmp_path / "inbox"))
    monkeypatch.setattr(config, "MIN_FREE_GB", 0.0)
    (tmp_path / "zips").mkdir()
    old = make_zip(tmp_path / "zips" / "old.zip", old_export())
    new = make_zip(tmp_path / "zips" / "new.zip", new_export())
    return {"db": str(tmp_path / "library" / "harvest.db"), "old": old, "new": new, "dir": tmp_path}


def run(lib, z):
    return import_zip.main([str(z), "--db", lib["db"]])


def conn(lib):
    return db.connect(db.db_path(lib["db"]))


def store_files(lib):
    root = files.store_dir()
    return sorted(p for p in root.rglob("*") if p.is_file()) if root.exists() else []


def seen(c, tbl, sid_col, sid, table):
    return c.execute(f"SELECT r.first_import_id, r.last_import_id, r.absent_since_import_id FROM record_seen r "
                     f"JOIN {table} t ON t.{sid_col}=r.record_key WHERE r.tbl=? AND t.platform_session_id=?",
                     (tbl, sid)).fetchone()[:]


def test_repeat_refused_and_files_stored_once(lib, capsys):
    assert run(lib, lib["old"]) == 0
    stored = store_files(lib)
    assert len(stored) == 3   # png (twice in the zip), pdf, the note: one file each
    assert all(p.name == import_zip.file_sha256(p) and p.parent.name == p.name[:2] for p in stored)
    c = conn(lib)
    assert c.execute("SELECT COUNT(*) FROM export_members").fetchone()[0] == 6
    finding = c.execute("SELECT detail FROM shape_findings WHERE path='notes/readme.txt'").fetchone()
    assert finding[0] == "notes/*.txt"   # a member with no role is reported by its pattern
    before = {t: c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
              for t in ("imports", "sessions", "messages", "import_records", "blobs")}
    sha = import_zip.file_sha256(lib["old"])
    assert tuple(import_zip.registered(sha, lib["db"])) == (1, "done")
    capsys.readouterr()
    run(lib, lib["old"])
    assert "refused" in capsys.readouterr().out
    assert before == {t: c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in before}
    mtimes = [p.stat().st_mtime_ns for p in stored]
    assert files.main(["--import", "1", "--db", lib["db"]]) == 0
    assert "0 files written" in capsys.readouterr().out
    assert [p.stat().st_mtime_ns for p in store_files(lib)] == mtimes


def test_disk_check_stops_before_writing(lib, monkeypatch):
    monkeypatch.setattr(config, "MIN_FREE_GB", 1e9)   # no disk is that big
    with pytest.raises(SystemExit, match="not enough disk.*needs.*free"):
        run(lib, lib["old"])
    c = conn(lib)
    assert c.execute("SELECT COUNT(*) FROM imports").fetchone()[0] == 0
    assert store_files(lib) == []


def test_unsafe_member_refused(lib):
    bad = make_zip(lib["dir"] / "bad.zip", old_export(), {"../escape.dat": b"x"})
    with pytest.raises(SystemExit, match="outside the folder"):
        run(lib, bad)
    assert conn(lib).execute("SELECT COUNT(*) FROM imports").fetchone()[0] == 0


def check_newer_recorded(c, old_id, new_id):
    assert c.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 4   # nothing lost
    assert seen(c, "sessions", "session_key", "c3", "sessions") == (old_id, old_id, new_id)
    assert seen(c, "sessions", "session_key", "c1", "sessions")[1:] == (new_id, None)
    assert seen(c, "sessions", "session_key", "c4", "sessions")[2] is None
    n3 = c.execute("SELECT r.absent_since_import_id FROM record_seen r JOIN messages m ON m.message_key=r.record_key "
                   "WHERE r.tbl='messages' AND m.platform_message_id='n3'").fetchone()
    assert n3[0] == new_id
    moves = {(r[0], r[1], r[2], r[3]) for r in c.execute(
        "SELECT field, old_value, new_value, import_id FROM session_moves")}
    assert moves == {("title", "Alpha", "Alpha renamed", new_id), ("project", "g-p-one", "g-p-two", new_id)}
    latest = c.execute("SELECT l.title FROM sessions_latest l JOIN sessions s USING (session_key) "
                       "WHERE s.platform_session_id='c1'").fetchone()
    assert latest[0] == "Alpha renamed"
    v = c.execute("SELECT session_versions, message_versions FROM session_versions "
                  "WHERE platform_session_id='c1'").fetchone()
    assert tuple(v) == (2, 1)   # the session came back different, and so did one message
    assert c.execute("SELECT COUNT(*) FROM messages WHERE platform_message_id IN ('m2','n3','g1')").fetchone()[0] == 3


def test_newer_zip_recorded_nothing_lost(lib, capsys):
    run(lib, lib["old"])
    run(lib, lib["new"])
    c = conn(lib)
    check_newer_recorded(c, 1, 2)
    assert "import 2 (chatgpt, export 1970-01-01T00:03:20+00:00): new 1, grown 1, changed 1, same 0" \
        in capsys.readouterr().out
    reconcile.main(["--db", lib["db"], "--versions"])
    assert "session 1: 2 session version(s), 1 changed message version(s)" in capsys.readouterr().out


def test_older_zip_afterwards_moves_nothing_back(lib):
    run(lib, lib["new"])
    run(lib, lib["old"])   # import 2 is the older export
    check_newer_recorded(conn(lib), 2, 1)


def test_backfill_import_made_before_011(lib):
    run(lib, lib["old"])
    c = conn(lib)
    want = c.execute("SELECT * FROM record_seen ORDER BY tbl, record_key").fetchall()
    stamp = c.execute("SELECT export_stamp FROM imports").fetchone()[0]
    for t in ("import_records", "session_states", "record_seen"):
        c.execute(f"DELETE FROM {t}")
    c.execute("UPDATE imports SET export_stamp=NULL")
    c.execute("DELETE FROM shape_findings")
    c.commit()
    out = reconcile.reconcile(c, out=lambda s: None)
    assert out["imports_backfilled"] == 1 and out["findings_added"] == 1
    assert [tuple(r) for r in c.execute("SELECT * FROM record_seen ORDER BY tbl, record_key")] == \
        [tuple(r) for r in want]
    assert c.execute("SELECT export_stamp FROM imports").fetchone()[0] == stamp


def test_verify_fails_on_damaged_file(lib, capsys):
    run(lib, lib["old"])
    assert verify.main(["--db", lib["db"]]) == 0
    assert "passed" in capsys.readouterr().out
    victim = store_files(lib)[0]
    os.chmod(victim, 0o644)
    victim.write_bytes(b"damaged")
    before = os.path.getmtime(lib["db"])
    assert verify.main(["--db", lib["db"]]) == 1
    out = capsys.readouterr().out
    assert "does not hash to its name" in out and "FAILED" in out
    assert os.path.getmtime(lib["db"]) == before   # changes nothing


def test_zip_delete_needs_typed_yes(lib, capsys, monkeypatch):
    run(lib, lib["old"])
    assert zips.main(["--db", lib["db"]]) == 0
    out = capsys.readouterr().out
    assert "verify: passes" in out and "old.zip" in out and "import 1" in out and "new.zip" in out
    # not imported: kept whatever the answer
    assert zips.main(["--db", lib["db"], "--delete", "new.zip"], ask=lambda p: True) == 1
    assert lib["new"].exists()
    # no terminal means no (the real prompt)
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    assert zips.main(["--db", lib["db"], "--delete", "old.zip"]) == 1
    assert zips.main(["--db", lib["db"], "--delete", "old.zip"], ask=lambda p: False) == 1
    assert lib["old"].exists()
    assert zips.main(["--db", lib["db"], "--delete", "old.zip"], ask=lambda p: True) == 0
    assert not lib["old"].exists()
    assert "deleted" in capsys.readouterr().out
    assert sqlite3.connect(lib["db"]).execute("SELECT COUNT(*) FROM imports").fetchone()[0] == 1
