"""Order 035: find artifacts. The Artifacts sheet's list and search, on a copy of the made-up library with made-up
artifacts added: one held as bytes, one held only as text, one missing, one path only, one linked to no chat. No model,
no network. The page routes need Flask; where Flask is not installed (the cloud draft) those tests skip."""

import hashlib
import importlib.util
import os
import shutil
import sqlite3
import subprocess
from pathlib import Path

import pytest

from harvest_db import read

HAS_FLASK = importlib.util.find_spec("flask") is not None
needs_flask = pytest.mark.skipif(not HAS_FLASK, reason="Flask is not installed here")
ROOT = Path(__file__).resolve().parents[1]
BYTES = b"made-up deck bytes for order 035\n"
TEXT = "made-up text of a made-up Claude file\n<script>not run</script>\n"


def _session_with(conn, title):
    s = conn.execute("SELECT session_key, platform_session_id FROM sessions WHERE title = ?", (title,)).fetchone()
    m = conn.execute("SELECT message_key, platform_message_id FROM messages WHERE session_key = ? ORDER BY seq LIMIT 1",
                     (s[0],)).fetchone()
    return s[0], s[1], m[0], m[1]


@pytest.fixture(scope="module")
def lib(tmp_path_factory):
    src = Path(os.environ["HARVEST_LIBRARY"])
    d = tmp_path_factory.mktemp("lib035") / "library"
    shutil.copytree(src, d, ignore=shutil.ignore_patterns("files"))
    sha = hashlib.sha256(BYTES).hexdigest()
    conn = sqlite3.connect(d / "harvest.db")
    imp = conn.execute("SELECT MIN(import_id) FROM imports").fetchone()[0]
    deck = _session_with(conn, "Gemini account for Loop Outside images")
    dough = _session_with(conn, "Sourdough starter rescue")
    conn.execute("INSERT INTO blobs VALUES (?,?,?,?,?)", (sha, len(BYTES), "application/octet-stream", imp, "made/up"))
    rows = [  # file id, platform, kind, origin, name, sha, status, text, created, link (session, message) or None
        ("f035-deck", "chatgpt", "deck", "generated", "pitch deck final.pptx", sha, "present", None, "2026-03-02", deck),
        ("f035-text", "claude", "code", "claude_artifact", "loop planner.py", None, "text_only", TEXT, "2026-02-01", None),
        ("f035-photo", "chatgpt", "image", "uploaded", "photo-1.jpg", None, "missing", None, "2026-01-05", dough),
        ("f035-path", "chatgpt", "document", "generated", "notes.md", None, "path_only", None, "2025-12-01", dough),
        ("f035-feed", "chatgpt", "text", "generated", "feeding plan.txt", None, "text_only", "feed it twice a day\n",
         "2025-11-01", dough),
    ]
    keys = {}
    for fid, plat, kind, origin, name, s, status, text, created, link in rows:
        conn.execute("INSERT INTO artifacts (platform, platform_file_id, kind, origin, name, sha256, status, "
                     "text_content, created_at, first_import_id) VALUES (?,?,?,?,?,?,?,?,?,?)",
                     (plat, fid, kind, origin, name, s, status, text, created, imp))
        keys[fid] = conn.execute("SELECT artifact_key FROM artifacts WHERE platform_file_id = ?", (fid,)).fetchone()[0]
        if link:
            conn.execute("INSERT INTO artifact_links (artifact_key, message_key, session_key, link_kind) "
                         "VALUES (?,?,?,'attached')", (keys[fid], link[2], link[0]))
    conn.commit()
    conn.close()
    blob = d / "files" / sha[:2] / sha
    blob.parent.mkdir(parents=True)
    blob.write_bytes(BYTES)
    return {"dir": d, "store": d / "files", "keys": keys, "deck": deck, "dough": dough}


def _conn(lib):
    return read.connect_ro(lib["dir"] / "harvest.db")


def _digest(lib):
    return hashlib.sha256((lib["dir"] / "harvest.db").read_bytes()).hexdigest()


def test_the_list_is_every_artifact_newest_first_a_page_at_a_time(lib):
    conn = _conn(lib)
    try:
        r = read.list_artifacts(conn=conn, store_root=lib["store"])
        assert r["total"] == r["library_total"] == 5 and not r["more"]
        dates = [a["date"] for a in r["results"]]          # a linked file takes its message's date
        assert dates == sorted(dates, reverse=True) and len(set(a["name"] for a in r["results"])) == 5
        first = read.list_artifacts(conn=conn, store_root=lib["store"], limit=3)
        rest = read.list_artifacts(conn=conn, store_root=lib["store"], offset=3, limit=3)
        assert first["more"] and first["returned"] == 3 and not rest["more"]
        assert [a["name"] for a in rest["results"]] == [a["name"] for a in r["results"][3:]]
    finally:
        conn.close()


def test_each_row_says_what_it_is_whether_it_is_held_and_where_it_came_from(lib):
    conn = _conn(lib)
    try:
        rows = {a["name"]: a for a in read.list_artifacts(conn=conn, store_root=lib["store"])["results"]}
    finally:
        conn.close()
    deck = rows["pitch deck final.pptx"]
    assert deck["held"] == "file" and deck["href"] == f"/api/file/{lib['keys']['f035-deck']}" and not deck["open"]
    assert deck["kind"] == "deck" and deck["platform"] == "chatgpt" and deck["date"] and deck["direction"] == "uploaded"
    assert deck["session_id"] == lib["deck"][1] and deck["message_id"] == lib["deck"][3]
    assert deck["source"] == f"/source/{lib['deck'][1]}?m={lib['deck'][3]}" and deck["not_held"] is None
    text = rows["loop planner.py"]                       # held only as text: downloads and opens, linked to no chat
    assert text["held"] == "text" and text["href"] and text["open"] and text["not_held"] is None
    assert text["session_id"] is None and text["source"] is None and text["platform"] == "claude"
    assert text["direction"] == "produced"
    photo = rows["photo-1.jpg"]
    assert photo["held"] is None and photo["href"] is None and not photo["open"]
    assert "did not include it" in photo["not_held"] and photo["direction"] == "uploaded"
    assert "only where this file was" in rows["notes.md"]["not_held"]


def test_search_by_name_needs_every_word(lib):
    conn = _conn(lib)
    try:
        r = read.list_artifacts("Final DECK", conn=conn, store_root=lib["store"], mode="keyword")
        assert [a["name"] for a in r["results"]][:1] == ["pitch deck final.pptx"]
        assert r["results"][0]["matched_by"][0] == "name"
        r = read.list_artifacts("planner", conn=conn, store_root=lib["store"], mode="keyword")
        assert r["results"][0]["name"] == "loop planner.py" and "name" in r["results"][0]["matched_by"]   # then chat matches       # unlinked ones are found by name
        assert read.list_artifacts("zebra quokka", conn=conn, store_root=lib["store"], mode="keyword")["total"] == 0
    finally:
        conn.close()


@pytest.mark.parametrize("mode", ["keyword", "both"])
def test_search_by_what_the_chat_was_about(lib, mode):
    conn = _conn(lib)
    try:
        r = read.list_artifacts("sourdough starter grey liquid", conn=conn, store_root=lib["store"], mode=mode)
    finally:
        conn.close()
    found = {a["name"]: a for a in r["results"]}
    assert {"photo-1.jpg", "notes.md", "feeding plan.txt"} <= set(found)
    assert found["photo-1.jpg"]["matched_by"] == ["chat"]
    assert found["photo-1.jpg"]["session_id"] == lib["dough"][1]
    assert found["photo-1.jpg"]["session_title"] == "Sourdough starter rescue"


def test_empty_and_odd_queries_are_safe(lib):
    conn = _conn(lib)
    try:
        assert read.list_artifacts("   ", conn=conn)["total"] == 5
        for q in ('"; DROP TABLE artifacts; --', "%", "_", "C++ AND (x OR y)"):
            assert read.list_artifacts(q, conn=conn, mode="keyword")["library_total"] == 5
    finally:
        conn.close()


def test_open_gives_the_text_and_downloads_find_text_only_files(lib):
    conn = _conn(lib)
    try:
        t = read.artifact_text(lib["keys"]["f035-text"], conn=conn)
        assert t["text"] == TEXT and t["name"] == "loop planner.py"
        assert "no text" in read.artifact_text(lib["keys"]["f035-photo"], conn=conn)["error"]
        assert read.artifact_text("nope", conn=conn)["error"]
        f = read.held_file(lib["keys"]["f035-text"], lib["store"], conn=conn)
        assert f["path"] is None and f["text"] == TEXT
        f = read.held_file(lib["keys"]["f035-deck"], lib["store"], conn=conn)
        assert f["path"] is not None and f["text"] is None
        f = read.held_file(lib["keys"]["f035-photo"], lib["store"], conn=conn)
        assert f["path"] is None and f["text"] is None
    finally:
        conn.close()


def test_files_it_made_now_downloads_text_only_files_too(lib):
    from frontend import actions
    conn = _conn(lib)
    try:
        view, status = actions.run("files", {"session_id": lib["dough"][1]}, conn=conn, store_root=lib["store"])
    finally:
        conn.close()
    found = {f["name"]: f for f in view["blocks"][0]["files"]}
    assert status == 200 and found["feeding plan.txt"]["text"] and found["feeding plan.txt"]["href"]
    assert found["photo-1.jpg"]["href"] is None and found["notes.md"]["href"] is None
    assert "2 of 3 are not held" in " ".join(view["notes"])


def test_nothing_here_writes_harvest_db(lib):
    before = _digest(lib)
    conn = _conn(lib)
    try:
        read.list_artifacts(conn=conn, store_root=lib["store"])
        read.list_artifacts("sourdough", conn=conn, store_root=lib["store"])
        read.artifact_text(lib["keys"]["f035-text"], conn=conn)
        read.held_file(lib["keys"]["f035-text"], lib["store"], conn=conn)
    finally:
        conn.close()
    assert _digest(lib) == before


def test_the_page_script_parses_and_draws_text_as_text():
    js = (ROOT / "frontend" / "static" / "artifacts.js").read_text()
    assert "innerHTML" not in js and "view.textContent = r.error ? r.error : r.text" in js
    if shutil.which("node"):
        subprocess.run(["node", "--check", str(ROOT / "frontend" / "static" / "artifacts.js")], check=True)


def test_the_page_has_the_artifacts_sheet_but_the_static_demo_does_not():
    page = (ROOT / "frontend" / "templates" / "app.html").read_text()
    assert 'id="artbtn"' in page and 'id="artifacts"' in page and "artifacts.js" in page
    # inside the {% if not static_site %} blocks, like Research
    assert page.index('{% if not static_site %}<span class="headbtns"><button id="artbtn"') >= 0
    assert page.index('<div id="artifacts"') > page.index('{% if not static_site %}<div id="research"')


# --- the page routes (Flask) -------------------------------------------------------------------------------------

def _app(**kw):
    from frontend.demo_model import DemoClient
    from frontend.webapp import create_app
    from harness.agent import Harness
    return create_app(Harness(client=DemoClient(delay=0)), **kw)


@needs_flask
def test_routes_need_the_login():
    c = _app(password="made-up-password", sleep=lambda s: None).test_client()
    assert c.get("/api/artifacts").status_code == 401
    assert c.get("/api/artifact/1/text").status_code == 401


@needs_flask
def test_list_search_open_and_download_through_the_page(lib, monkeypatch):
    monkeypatch.setenv("HARVEST_LIBRARY", str(lib["dir"]))
    c = _app().test_client()
    page = c.get("/").get_data(as_text=True)
    assert 'id="artbtn"' in page and "artifacts.js" in page
    r = c.get("/api/artifacts").get_json()
    assert r["total"] == 5 and len(r["results"]) == 5
    r = c.get("/api/artifacts?q=planner").get_json()
    assert r["results"][0]["name"] == "loop planner.py" and "name" in r["results"][0]["matched_by"]   # then chat matches
    t = c.get(f"/api/artifact/{lib['keys']['f035-text']}/text")
    assert t.status_code == 200 and t.get_json()["text"] == TEXT
    assert c.get(f"/api/artifact/{lib['keys']['f035-photo']}/text").status_code == 404
    got = c.get(f"/api/file/{lib['keys']['f035-text']}")             # text only: the same sandboxed download
    assert got.status_code == 200 and got.data == TEXT.encode()
    assert got.headers["Content-Disposition"].startswith("attachment") and "loop planner.py" in got.headers[
        "Content-Disposition"]
    assert got.mimetype == "application/octet-stream" and got.headers["Content-Security-Policy"] == "sandbox"
    got = c.get(f"/api/file/{lib['keys']['f035-deck']}")
    assert got.status_code == 200 and got.data == BYTES
    gone = c.get(f"/api/file/{lib['keys']['f035-photo']}")
    assert gone.status_code == 404 and "Not held" in gone.get_json()["error"]
