"""Look through every commit on every branch for things that shouldn't go public (order 040).

    python scripts/repo_safety_scan.py                          # this repo, all branches, all history
    python scripts/repo_safety_scan.py --names ~/private-names.txt   # also count names listed there
    python scripts/repo_safety_scan.py --library ~/HarvestLibrary/harvest.db   # Mac: library titles and file names
    python scripts/repo_safety_scan.py --out /tmp/scan.md       # write the table to a file

It reads every file version and every commit message reachable from any branch, and prints what kind of
thing it found, in which file (or commit), the first commit that holds it, and how many times. It never prints
the value it found: no address, no name, no title, no key. The names file and the library are only read.

Pattern kinds are rough on purpose: a hit means "look here", not "this is private". Keys and tokens are
better checked with a real scanner too (the report for order 040 used gitleaks over all history).
"""

import argparse
import re
import sqlite3
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts._cli import run_main

PATTERNS = [
    ("key or token", re.compile(r"(?:sk-ant-|sk-proj-|ghp_|gho_|ghs_|github_pat_|AKIA|xox[abp]-)[A-Za-z0-9_\-]{10,}")),
    ("key or password set in text", re.compile(
        r"(?i)\b(?:api[_-]?key|secret|token|passw(?:or)?d)\b\s*[:=]\s*['\"][^'\"\s]{8,}['\"]")),
    ("email address", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
    ("phone number", re.compile(r"(?<![\w-])(?:\(\d{3}\)\s?|\d{3}[-.])\d{3}[-.]\d{4}(?![\w-])")),
    ("street address", re.compile(
        r"\b\d{2,5}\s+(?:[A-Z][a-z]+\s+){1,3}(?:Street|St|Avenue|Ave|Road|Rd|Drive|Dr|Lane|Ln|Court|Ct|Way|"
        r"Boulevard|Blvd|Place|Pl|Circle|Cir|Trail)\b\.?")),
    ("IP address", re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")),
    ("home folder with a user name", re.compile(r"/(?:Users|home)/(?!user\b|runner\b|ubuntu\b|root\b|<)[A-Za-z][\w.-]+")),
    ("home network host name", re.compile(r"\b[\w-]+\.lan\b")),
    ("link to a private page", re.compile(
        r"(?:claude\.ai/(?:artifact|chat|project|code|public)|docs\.google\.com|drive\.google\.com|ntfy\.sh/"
        r"|trycloudflare\.com)\S*")),
    ("Claude session or message id", re.compile(r"\b(?:session_01|cse_01|cmsg_01)[A-Za-z0-9]{10,}")),
    ("mention of family", re.compile(
        r"(?i)\b(?:dad|father|mom|mother|wife|husband|daughters?|sons?|sister|brother|grandkids?)\b")),
    ("health, money or legal word", re.compile(
        r"(?i)\b(?:diagnos\w*|medical|therapy|prescription|salary|debt|lawsuit|divorce|attorney)\b")),
]

SAFE_EMAIL = re.compile(r"(?i)(?:noreply@anthropic\.com|@example\.(?:com|org|net)|@users\.noreply\.github\.com"
                        r"|^git@github\.com|\.(?:test|invalid|local|example)$)")
SAFE_IP = {"127.0.0.1", "0.0.0.0", "255.255.255.255"}

BINARY_EXT = {".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".docx", ".xlsx", ".pptx", ".zip", ".db", ".sqlite"}

MIN_TITLE = 12      # a library title shorter than this is too generic to count ("New chat")
MIN_FILE_NAME = 8   # likewise for file names


def git(repo: Path, *args: str) -> bytes:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True).stdout


def all_blobs(repo: Path) -> dict[str, str]:
    """blob id -> one path it was stored under, across every branch."""
    blobs: dict[str, str] = {}
    out = git(repo, "rev-list", "--all", "--objects").decode("utf-8", "replace")
    ids = {}
    for line in out.splitlines():
        parts = line.split(" ", 1)
        if len(parts) == 2:
            ids[parts[0]] = parts[1]
    if not ids:
        return blobs
    types = subprocess.run(["git", "-C", str(repo), "cat-file", "--batch-check=%(objectname) %(objecttype)"],
                           input="\n".join(ids).encode(), capture_output=True, check=True).stdout.decode()
    for line in types.splitlines():
        oid, kind = line.split()
        if kind == "blob":
            blobs[oid] = ids[oid]
    return blobs


def read_blob(repo: Path, oid: str) -> bytes:
    return git(repo, "cat-file", "blob", oid)


def first_commit(repo: Path, oid: str) -> str:
    out = git(repo, "log", "--all", "--format=%h", f"--find-object={oid}").decode().split()
    return out[-1] if out else "?"


def commit_messages(repo: Path) -> list[tuple[str, str]]:
    out = git(repo, "log", "--all", "--format=%h%x00%B%x1e").decode("utf-8", "replace")
    rows = []
    for rec in out.split("\x1e"):
        rec = rec.strip("\n")
        if "\x00" in rec:
            h, body = rec.split("\x00", 1)
            rows.append((h, body))
    return rows


def pattern_hits(text: str) -> dict[str, int]:
    hits: dict[str, int] = defaultdict(int)
    for kind, rx in PATTERNS:
        for m in rx.finditer(text):
            v = m.group(0)
            if kind == "email address" and SAFE_EMAIL.search(v):
                continue
            if kind == "IP address" and (v in SAFE_IP or any(int(p) > 255 for p in v.split("."))):
                continue
            hits[kind] += 1
    return hits


def literal_hits(text: str, needles: list[str], kind: str) -> dict[str, int]:
    if not needles:
        return {}
    n = sum(text.count(x) for x in needles if x in text)
    return {kind: n} if n else {}


def load_names(path: Path) -> list[str]:
    return [ln.strip() for ln in path.expanduser().read_text().splitlines() if ln.strip() and not ln.startswith("#")]


def load_library(path: Path) -> tuple[list[str], list[str]]:
    """Session, artifact and project titles, and file names, from harvest.db, opened read-only."""
    conn = sqlite3.connect(f"file:{path.expanduser()}?mode=ro", uri=True)
    titles: set[str] = set()
    files: set[str] = set()

    def col(sql: str) -> list[str]:
        try:
            return [r[0] for r in conn.execute(sql) if r[0]]
        except sqlite3.Error:
            return []

    for sql in ("SELECT title FROM sessions", "SELECT title FROM artifact_versions", "SELECT name FROM projects"):
        titles.update(t.strip() for t in col(sql))
    for sql in ("SELECT name FROM artifacts", "SELECT member_path FROM export_members"):
        files.update(Path(p).name for p in col(sql))
    conn.close()
    titles = {t for t in titles if len(t) >= MIN_TITLE}
    files = {f for f in files if len(f) >= MIN_FILE_NAME and "." in f}
    return sorted(titles), sorted(files)


def scan(repo: Path, names: list[str] = (), titles: list[str] = (), files: list[str] = ()) -> dict:
    """{'files': [(kind, path, first commit, count)], 'commits': [(kind, commit, count)], 'binary': [path],
    'counts': {...}}. Values are never kept, only counts."""
    blobs = all_blobs(repo)
    rows, binary = [], []
    title_set_hit: set[int] = set()
    file_set_hit: set[int] = set()
    for oid, path in sorted(blobs.items(), key=lambda kv: kv[1]):
        data = read_blob(repo, oid)
        if b"\x00" in data[:8000] or Path(path).suffix.lower() in BINARY_EXT:
            binary.append(path)
            continue
        text = data.decode("utf-8", "replace")
        hits = pattern_hits(text)
        hits.update(literal_hits(text, list(names), "name from the private list"))
        for i, t in enumerate(titles):
            if t in text:
                title_set_hit.add(i)
                hits["library title"] = hits.get("library title", 0) + text.count(t)
        for i, f in enumerate(files):
            if f in text:
                file_set_hit.add(i)
                hits["library file name"] = hits.get("library file name", 0) + text.count(f)
        if hits:
            fc = first_commit(repo, oid)
            rows.extend((k, path, fc, c) for k, c in sorted(hits.items()))
    crow = []
    for h, body in commit_messages(repo):
        hits = pattern_hits(body)
        hits.update(literal_hits(body, list(names), "name from the private list"))
        crow.extend((k, h, c) for k, c in sorted(hits.items()))
    authors = git(repo, "log", "--all", "--format=%ae").decode().split()
    author_kinds = defaultdict(int)
    for a in authors:
        author_kinds["placeholder (noreply)" if SAFE_EMAIL.search(a) else "personal address"] += 1
    commits = int(git(repo, "rev-list", "--all", "--count").decode().strip())
    branches = len([b for b in git(repo, "for-each-ref", "--format=%(refname)", "refs/heads", "refs/remotes")
                    .decode().split() if not b.endswith("/HEAD")])
    return {
        "files": dedupe(rows), "commits": crow, "binary": sorted(set(binary)),
        "counts": {"commits": commits, "branches": branches, "file versions": len(blobs),
                   "library titles checked": len(titles), "library titles found": len(title_set_hit),
                   "library file names checked": len(files), "library file names found": len(file_set_hit)},
        "authors": dict(author_kinds),
    }


def dedupe(rows):
    """Several versions of one file: keep one row per (kind, path), the most hits, the earliest first commit seen."""
    best: dict[tuple[str, str], tuple] = {}
    for k, p, c, n in rows:
        cur = best.get((k, p))
        if cur is None or n > cur[3]:
            best[(k, p)] = (k, p, c, n)
    return sorted(best.values())


def render(res: dict) -> str:
    out = ["# Repo safety scan", "", "Counts only. No found value is printed.", ""]
    for k, v in res["counts"].items():
        out.append(f"- {k}: {v}")
    out.append("- commit author emails: " + ", ".join(f"{n} {k}" for k, n in sorted(res["authors"].items())))
    out += ["", "## By kind", "", "| Kind | Files | Hits |", "|---|---|---|"]
    by = defaultdict(lambda: [0, 0])
    for k, _p, _c, n in res["files"]:
        by[k][0] += 1
        by[k][1] += n
    for k, (f, n) in sorted(by.items()):
        out.append(f"| {k} | {f} | {n} |")
    out += ["", "## Files", "", "| Kind | File | First commit | Hits (most in one version) |", "|---|---|---|---|"]
    out += [f"| {k} | `{p}` | {c} | {n} |" for k, p, c, n in res["files"]]
    out += ["", "## Commit messages", "", "| Kind | Commit | Hits |", "|---|---|---|"]
    out += [f"| {k} | {h} | {n} |" for k, h, n in res["commits"]]
    out += ["", "## Binary files (not read; check by eye)", ""]
    out += [f"- `{p}`" for p in res["binary"]] or ["- none"]
    return "\n".join(out) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1])
    ap.add_argument("--names", type=Path, help="a file of names, one per line, to count (never printed)")
    ap.add_argument("--library", type=Path, help="harvest.db: count its titles and file names in the repo")
    ap.add_argument("--out", type=Path, help="write the table here instead of printing it")
    a = ap.parse_args(argv)
    names = load_names(a.names) if a.names else []
    titles, files = load_library(a.library) if a.library else ([], [])
    text = render(scan(a.repo, names, titles, files))
    if a.out:
        a.out.write_text(text)
        print(f"wrote {a.out}")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    run_main(main)
