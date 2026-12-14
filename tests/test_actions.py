"""Order 019: the action registry and the free result actions, on the made-up library. No model, no network.

The page routes need Flask; where Flask is not installed (the cloud draft) those tests skip and the rest still run."""

import hashlib
import importlib.util
import json
import os
import shutil
import sqlite3
from pathlib import Path

import pytest

from frontend import actions
from harvest_db import read

HAS_FLASK = importlib.util.find_spec("flask") is not None
needs_flask = pytest.mark.skipif(not HAS_FLASK, reason="Flask is not installed here")
FILE_BYTES = b"made-up file bytes for order 019\n"


def _session(platform):
    """A made-up session with messages, and its message ids in reading order."""
    conn = read.connect_ro()
    try:
        for s in conn.execute("SELECT * FROM sessions WHERE platform = ? ORDER BY session_key", (platform,)):
            ids = [r["platform_message_id"] for r in read._messages(conn, s["session_key"])]
            if len(ids) >= 3:
                return s["platform_session_id"], ids
    finally:
        conn.close()
    raise AssertionError(f"no {platform} session with messages in the made-up library")


@pytest.fixture(scope="module")
def library(tmp_path_factory):
    """A copy of the made-up library with two made-up artifacts on one session: one held, one not held."""
    src = Path(os.environ["HARVEST_LIBRARY"])
    lib = tmp_path_factory.mktemp("lib019") / "library"
    shutil.copytree(src, lib, ignore=shutil.ignore_patterns("files"))
    sid, _ids = _session("claude")
    sha = hashlib.sha256(FILE_BYTES).hexdigest()
    conn = sqlite3.connect(lib / "harvest.db")
    imp = conn.execute("SELECT MIN(import_id) FROM imports").fetchone()[0]
    skey, mkey = conn.execute("SELECT s.session_key, MIN(m.message_key) FROM sessions s JOIN messages m "
                              "USING (session_key) WHERE s.platform_session_id = ?", (sid,)).fetchone()
    conn.execute("INSERT INTO blobs VALUES (?,?,?,?,?)", (sha, len(FILE_BYTES), "text/plain", imp, "made/up.txt"))
    for fid, name, s in (("f019-held", "held notes.txt", sha), ("f019-gone", "gone.png", None)):
        conn.execute("INSERT INTO artifacts (platform, platform_file_id, kind, origin, name, sha256, status, "
                     "first_import_id) VALUES ('claude', ?, 'text', 'generated', ?, ?, ?, ?)",
                     (fid, name, s, "present" if s else "missing", imp))
        akey = conn.execute("SELECT artifact_key FROM artifacts WHERE platform_file_id = ?", (fid,)).fetchone()[0]
        conn.execute("INSERT INTO artifact_links (artifact_key, message_key, session_key, link_kind) "
                     "VALUES (?,?,?,'created')", (akey, mkey, skey))
    conn.commit()
    conn.close()
    blob = lib / "files" / sha[:2] / sha
    blob.parent.mkdir(parents=True)
    blob.write_bytes(FILE_BYTES)
    return {"dir": lib, "session_id": sid, "sha": sha}


def test_registry_lists_every_action_with_cost_and_built():
    reg = actions.registry()
    assert [a["id"] for a in actions.card_actions() if a["built"]] == ["raw", "bundle", "original", "files",
                                                                         "agent_summary", "decided", "carry_forward"]
    assert all(set(a) == {"id", "label", "group", "paid", "built"} for a in reg)   # order 020 adds the group
    # Order 023: the two paid ones are built, with their own two-step route; carry it forward is free.
    assert [a["id"] for a in reg if a["built"] and a["paid"] is not False] == ["agent_summary", "decided"]
    assert all(a["paid"] is True for a in reg if a["id"] in ("agent_summary", "decided"))
    assert {a["id"] for a in reg if not a["built"]} >= {"timeline", "related"}
    assert set(actions.HANDLERS) == {a["id"] for a in actions.card_actions() if a["built"] and a["paid"] is False}


def test_run_refuses_unknown_unbuilt_and_missing_session():
    assert actions.run("nope", {"session_id": "x"})[1] == 404
    assert actions.run("timeline", {"session_id": "x"})[1] == 404
    assert actions.run("agent_summary", {"session_id": "x"})[1] == 403          # order 023: paid, asks first elsewhere
    assert actions.run("raw", {})[1] == 400


def test_raw_returns_the_matched_messages_as_held(monkeypatch):
    from harness import providers
    monkeypatch.setattr(providers, "call", lambda *a, **k: pytest.fail("a model was called"))
    sid, ids = _session("chatgpt")
    asked = [ids[2], ids[0], "no-such-id"]
    view, status = actions.run("raw", {"session_id": sid, "message_ids": asked})
    assert status == 200 and sorted(view["message_ids"]) == sorted(ids[:1] + ids[2:3])
    conn = read.connect_ro()
    held = {r[0]: r[1] for r in conn.execute("SELECT platform_message_id, text FROM messages WHERE "
                                             "platform_message_id IN (?, ?)", (ids[0], ids[2]))}
    conn.close()
    for m in view["blocks"][0]["messages"]:
        assert m["text"] == held[m["message_id"]]                      # nothing rewritten
    assert any("no-such-id" in n for n in view["notes"])
    empty, _ = actions.run("raw", {"session_id": sid, "message_ids": []})
    assert empty["blocks"] == [] and empty["notes"]


def test_bundle_holds_the_hit_and_drops_nothing_across_pages(monkeypatch):
    from harness import providers
    monkeypatch.setattr(providers, "call", lambda *a, **k: pytest.fail("a model was called"))
    sid, ids = _session("claude")
    view, status = actions.run("bundle", {"session_id": sid, "message_ids": [ids[1]], "mode": "full"})
    assert status == 200 and ids[1] in view["message_ids"] and view["mode"] == "full"
    whole = read.bundle(sid, [ids[1]], mode="full", page_chars=10 ** 9)
    small = read.bundle(sid, [ids[1]], mode="full", page_chars=1000)
    pages = [read.bundle(sid, [ids[1]], mode="full", page=n, page_chars=1000)["text"]
             for n in range(1, small["pages"] + 1)]
    joined = "\n\n".join(pages)
    assert whole["pages"] == 1 and all(f" {m} " in joined or f" {m}:" in joined for m in whole["message_ids"])
    assert len(joined) >= len(whole["text"])
    assert read.bundle(sid, None)["basis"].startswith("every conversation")


def test_open_the_original_builds_the_platform_link():
    for platform, start in (("chatgpt", "https://chatgpt.com/c/"), ("claude", "https://claude.ai/chat/")):
        sid, _ = _session(platform)
        view, status = actions.run("original", {"session_id": sid})
        assert status == 200 and view["blocks"][0]["href"] == start + sid
    view, status = actions.run("original", {"session_id": "not-a-session-anywhere"})
    assert status == 400 and view["error"]


def test_files_mark_held_and_not_held(library):
    conn = read.connect_ro(library["dir"] / "harvest.db")
    try:
        view, status = actions.run("files", {"session_id": library["session_id"]}, conn=conn,
                                   store_root=library["dir"] / "files")
        found = {f["name"]: f for f in view["blocks"][0]["files"]}
        assert status == 200 and found["held notes.txt"]["held"] and found["held notes.txt"]["href"]
        assert not found["gone.png"]["held"] and found["gone.png"]["href"] is None
        f = read.held_file(found["held notes.txt"]["artifact_id"], library["dir"] / "files", conn=conn)
        assert f["path"].read_bytes() == FILE_BYTES and f["sha256"] == library["sha"]
        assert read.held_file(found["gone.png"]["artifact_id"], library["dir"] / "files", conn=conn)["path"] is None
    finally:
        conn.close()


def test_cards_keep_the_matched_message_ids(monkeypatch):
    import sys
    import types
    if not HAS_FLASK and "flask" not in sys.modules:   # build_cards needs no Flask; the module imports it
        monkeypatch.setitem(sys.modules, "flask", types.SimpleNamespace(**{k: None for k in (
            "Flask", "Response", "jsonify", "render_template", "request", "send_file", "session",
            "stream_with_context")}))
    from frontend.webapp import build_cards
    sem = json.dumps({"results": [{"thread_id": "a", "title": "A", "snippet": "s", "message_ids": ["m1", "m2"]}]})
    kw = json.dumps({"results": [{"thread_id": "a", "title": "A", "snippet": "k", "message_ids": ["m2", "m3"]}]})
    assert build_cards([("search_semantic", sem), ("search_keyword", kw)], "")[0]["message_ids"] == ["m1", "m2", "m3"]


# --- the page (needs Flask) -------------------------------------------------------------------------------------

def _app(**kw):
    from frontend.demo_model import DemoClient
    from frontend.webapp import create_app
    from harness.agent import Harness
    return create_app(kw.pop("harness", None) or Harness(client=DemoClient(delay=0)), **kw)


@needs_flask
def test_page_has_the_registry_and_the_model_dropdown():
    import config
    page = _app().test_client().get("/").get_data(as_text=True)
    assert 'id="actions"' in page and '"Open the original"' in page
    for name, mid in config.MODELS.items():
        assert f'value="{mid}"' in page
    assert f'value="{config.resolve_model(None)}" selected' in page


@needs_flask
def test_every_new_route_needs_the_login():
    c = _app(password="made-up-password", sleep=lambda s: None).test_client()
    assert c.get("/api/actions").status_code == 401
    assert c.post("/api/action/raw", json={"session_id": "x"}).status_code == 401
    assert c.get("/api/file/1").status_code == 401


@needs_flask
def test_actions_and_downloads_through_the_page(library, monkeypatch):
    monkeypatch.setenv("HARVEST_LIBRARY", str(library["dir"]))
    c = _app().test_client()
    assert [a["id"] for a in c.get("/api/actions").get_json()["actions"]][:4] == ["raw", "bundle", "original", "files"]
    files = c.post("/api/action/files", json={"session_id": library["session_id"]}).get_json()
    found = {f["name"]: f for f in files["blocks"][0]["files"]}
    got = c.get(found["held notes.txt"]["href"])
    assert got.status_code == 200 and got.data == FILE_BYTES
    assert got.headers["Content-Disposition"].startswith("attachment")
    assert got.mimetype == "application/octet-stream"
    gone = c.get(f"/api/file/{found['gone.png']['artifact_id']}")
    assert gone.status_code == 404 and "Not held" in gone.get_json()["error"]


@needs_flask
def test_the_chosen_model_reaches_the_harness():
    from frontend.demo_model import DemoClient
    from harness.agent import Harness
    import config
    seen = []

    class Spy(Harness):
        captured: list = []
        def run_turn(self, history, model=None, **kw):
            seen.append(model)
            return super().run_turn(history, model=model, **kw)

    c = _app(harness=Spy(client=DemoClient(delay=0))).test_client()
    c.post("/api/ask", json={"question": "bus idea", "model": config.MODELS["sonnet"]}).get_data()
    assert seen == [config.MODELS["sonnet"]]
    assert c.post("/api/ask", json={"question": "bus", "model": "made-up-model"}).status_code == 400
