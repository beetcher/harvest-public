"""Order 040: the history scan finds kinds and counts, and never prints a found value."""

import sqlite3
import subprocess

from scripts import repo_safety_scan as scan

EMAIL = "someone.private@realmail.io"
NAME = "Zebulon Quarterfield"
TITLE = "Planning the lake cabin roof repair"


def make_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*a):
        subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    git("config", "user.email", "tester@example.com")
    git("config", "user.name", "Tester")
    (repo / "notes.md").write_text(f"write to {EMAIL}\nask {NAME}\nsee chat '{TITLE}'\n")
    git("add", ".")
    git("commit", "-q", "-m", "first")
    (repo / "notes.md").write_text("cleaned\n")   # the value lives on only in history
    (repo / "pic.pdf").write_bytes(b"%PDF-1.4 no nul here")
    git("add", ".")
    git("commit", "-q", "-m", f"tidy, thanks {NAME}")
    return repo


def make_library(tmp_path):
    db = tmp_path / "harvest.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE sessions (title TEXT)")
    conn.execute("CREATE TABLE artifacts (name TEXT)")
    conn.execute("INSERT INTO sessions VALUES (?), ('short')", (TITLE,))
    conn.execute("INSERT INTO artifacts VALUES ('roof-quote-final.pdf')")
    conn.commit()
    conn.close()
    return db


def test_scan_finds_history_and_prints_no_value(tmp_path):
    repo = make_repo(tmp_path)
    names_file = tmp_path / "names.txt"
    names_file.write_text(f"# people\n{NAME}\n")
    titles, files = scan.load_library(make_library(tmp_path))
    assert titles == [TITLE] and files == ["roof-quote-final.pdf"]

    res = scan.scan(repo, scan.load_names(names_file), titles, files)
    kinds = {(k, p) for k, p, _c, _n in res["files"]}
    assert ("email address", "notes.md") in kinds
    assert ("name from the private list", "notes.md") in kinds
    assert ("library title", "notes.md") in kinds
    assert ("name from the private list") in {k for k, _h, _n in res["commits"]}
    assert res["binary"] == ["pic.pdf"]
    assert res["counts"]["library titles found"] == 1
    assert res["authors"] == {"placeholder (noreply)": 2}

    text = scan.render(res)
    for value in (EMAIL, NAME, TITLE, "lake cabin"):
        assert value not in text


def test_safe_addresses_are_not_counted():
    assert scan.pattern_hits("noreply@anthropic.com bob@example.com 127.0.0.1") == {}
    assert scan.pattern_hits("call 303-555-0142")["phone number"] == 1
