"""Order 006, part 4: the free audit of model summaries, and the review files. No model, no tokens. Order 017: over
harvest.db (moved from stn/summary_audit.py).

For one model summary in harvest.db, mechanical checks against its session:
- the top line is non-empty and at most config.SUMMARY_TOP_MAX_CHARS characters;
- the top-level topic count is 1 to sp.MAX_TOPICS (a merged summary over that is counted apart, not failed: order 004
  keeps a window topic the merge left out as a topic of its own);
- every topic and subtopic cites at least one message, and every cited message exists in the session, is on its main
  path and is not chaff (harvest_db.chaff, chaff-v1);
- coverage: the share of the session's kept messages cited by at least one topic;
- ungrounded terms: numbers, and capitalized words of four letters or more that do not start a sentence, in the top
  line and the topic titles and texts, that appear nowhere in the session's kept messages. A heuristic that flags; it
  does not judge.

audit_all() returns counts per summary; distributions() turns them into min, median, max and how many flagged. The
ungrounded terms themselves are only ever written to the review files (data/review/, git-ignored), never printed.
"""

import random
import re
import sqlite3
from pathlib import Path

import config
from harvest_db import chaff, summaries
from harvest_db import summarize_input as si
from harvest_db import summarize_prompt as sp

NUMBER_RE = re.compile(r"\d+(?:[.,:/]\d+)*")
WORD_RE = re.compile(r"[A-Za-z][A-Za-z'\-]*")
SENTENCE_END = re.compile(r"[.!?:;]\s*$")
EXCERPT_CHARS = 300
EXCERPTS_PER_TOPIC = 12


def model_summaries(con: sqlite3.Connection, recipe: str = sp.RECIPE) -> list[sqlite3.Row]:
    """The current model summaries (not export ones) under this recipe. session_id and session_export_id are the
    session's platform id; spend_platform is the platform as the spend store names it (anthropic for Claude)."""
    return con.execute(f"SELECT c.*, c.platform_session_id AS session_id, c.platform_session_id AS session_export_id, "
                       f"CASE c.platform WHEN 'claude' THEN 'anthropic' ELSE c.platform END AS spend_platform "
                       f"FROM ({summaries.CURRENT_SQL}) c "
                       "WHERE c.source != ? AND c.recipe = ? ORDER BY c.platform_session_id, c.source",
                       (summaries.EXPORT_SOURCE, recipe)).fetchall()


def _kept(con, session_key: int) -> list[tuple[int, str, str, str]]:
    """(seq, role, text, platform message id) of the kept messages."""
    return [(r[0], r[1], r[2] or "", r[3]) for r in si.kept_rows(con, session_key, si.CHAFF_RECIPE)]


def _walk(topics, depth=0):
    for t in topics:
        yield t, depth
        yield from _walk(t["subtopics"], depth + 1)


def candidate_terms(text: str) -> list[str]:
    """Numbers, and capitalized words of four letters or more that do not open a sentence, in order, once each."""
    out = []
    for line in (text or "").splitlines():
        for m in NUMBER_RE.finditer(line):
            out.append(m.group())
        for m in WORD_RE.finditer(line):
            w = m.group()
            letters = sum(c.isalpha() for c in w)
            if not w[0].isupper() or letters < 4:
                continue
            before = line[:m.start()]
            if not before.strip() or SENTENCE_END.search(before):
                continue
            out.append(w)
    seen, uniq = set(), []
    for t in out:
        if t not in seen:
            seen.add(t)
            uniq.append(t)
    return uniq


def _grounded(term: str, corpus: str, words: set[str]) -> bool:
    if term[0].isdigit():
        return term in corpus or term.replace(",", "") in corpus.replace(",", "")
    return term.lower() in words


def ungrounded_terms(texts: list[str], kept_text: str) -> list[str]:
    words = {w.lower() for w in WORD_RE.findall(kept_text)}
    out = []
    for text in texts:
        for t in candidate_terms(text):
            if t not in out and not _grounded(t, kept_text, words):
                out.append(t)
    return out


def audit(con: sqlite3.Connection, summary: sqlite3.Row) -> dict:
    """The mechanical checks for one stored model summary. Counts, plus the ungrounded terms (for the review files
    only)."""
    sid, key = summary["session_id"], summary["session_key"]
    topics = summaries.topics_of(con, summary["summary_id"])
    kept = _kept(con, key)
    kept_ids = {e for _s, _r, _t, e in kept}
    windows = len(si.session_input(con, sid).windows)
    msgs, flagged = {}, set()
    for r in con.execute("SELECT m.platform_message_id, m.on_main_path, m.seq, m.role, m.content_type, m.text, "
                         "EXISTS (SELECT 1 FROM artifact_links l WHERE l.message_key = m.message_key) "
                         "FROM messages m WHERE m.session_key = ?", (key,)):
        msgs[r[0]] = (r[1], r[2])
        if chaff.classify(r[3], r[4] or "", r[5] or "", bool(r[6]), bool(r[1])):
            flagged.add(r[0])
    uncited = bad = 0
    cited: set[str] = set()
    for t, _d in _walk(topics):
        if not t["messages"]:
            uncited += 1
        for m in t["messages"]:
            if m not in msgs or not msgs[m][0] or m in flagged:
                bad += 1
            else:
                cited.add(m)
    n_top = len(topics)
    top = summary["text"] or ""
    texts = [top] + [x for t, _d in _walk(topics) for x in (t["title"] or "", t["text"] or "")]
    terms = ungrounded_terms(texts, "\n".join(t for _s, _r, t, _e in kept))
    over_merged = n_top > sp.MAX_TOPICS and windows > 1
    out = {"summary_id": summary["summary_id"], "session_id": sid, "windows": windows,
           "top_chars": len(top), "top_ok": bool(top.strip()) and len(top) <= config.SUMMARY_TOP_MAX_CHARS,
           "topics": n_top, "all_topics": sum(1 for _ in _walk(topics)),
           "topic_count_ok": 1 <= n_top <= sp.MAX_TOPICS or over_merged, "merged_over_cap": over_merged,
           "uncited_topics": uncited, "bad_citations": bad, "kept_messages": len(kept),
           "cited_kept": len(cited & kept_ids),
           "coverage": (len(cited & kept_ids) / len(kept_ids)) if kept_ids else 0.0,
           "ungrounded": len(terms), "ungrounded_terms": terms}
    out["flags"] = [name for name, bad_ in (("top line", not out["top_ok"]), ("topic count", not out["topic_count_ok"]),
                                           ("uncited topic", uncited), ("bad citation", bad),
                                           ("ungrounded terms", terms)) if bad_]
    return out


def audit_all(con: sqlite3.Connection, recipe: str = sp.RECIPE) -> list[dict]:
    return [audit(con, s) for s in model_summaries(con, recipe)]


def _dist(values: list) -> dict:
    v = sorted(values)
    n = len(v)
    return {"min": v[0] if n else 0, "median": v[n // 2] if n else 0, "max": v[-1] if n else 0}


def distributions(audits: list[dict]) -> dict:
    """What the screen may show: distributions and how many were flagged. No term, no text."""
    out = {"summaries": len(audits), "multi_window": sum(a["windows"] > 1 for a in audits),
           "merged_over_cap": sum(a["merged_over_cap"] for a in audits),
           "flagged": sum(bool(a["flags"]) for a in audits)}
    for k in ("top_chars", "topics", "all_topics", "uncited_topics", "bad_citations", "coverage", "ungrounded"):
        out[k] = _dist([a[k] for a in audits])
    for name in ("top line", "topic count", "uncited topic", "bad citation", "ungrounded terms"):
        out[f"flagged: {name}"] = sum(name in a["flags"] for a in audits)
    return out


# --- the review sample and its files (part 5) -----------------------------------------------------------------

def short_id(session_id: str) -> str:
    return session_id[:12]


def draw(con: sqlite3.Connection, n: int, seed: str, min_multi: int = 2,
         recipe: str = sp.RECIPE) -> list[sqlite3.Row]:
    """n current model summaries at random with this seed, at least min_multi of them from sessions read in more than
    one window when there are that many. The same library and seed give the same draw."""
    pool = model_summaries(con, recipe)
    multi = [s for s in pool if len(si.session_input(con, s["session_id"]).windows) > 1]
    rng = random.Random(str(seed))
    first = rng.sample(multi, min(min_multi, len(multi), n))
    taken = {s["summary_id"] for s in first}
    rest = [s for s in pool if s["summary_id"] not in taken]
    return first + rng.sample(rest, min(n - len(first), len(rest)))


def review_text(con: sqlite3.Connection, summary: sqlite3.Row, a: dict) -> str:
    """One review file: the summary, the cited messages (first 300 characters of up to 12 per topic), the audit."""
    texts = {r[0]: (r[1], r[2], r[3] or "") for r in con.execute(
        "SELECT platform_message_id, seq, role, text FROM messages WHERE session_key = ?", (summary["session_key"],))}
    lines = [f"Session {short_id(summary['session_id'])} ({summary['platform']}), model {summary['source']}, "
             f"recipe {summary['recipe']}, {a['windows']} window(s)", "", "TOP LINE", summary["text"], "", "TOPICS"]
    for t, d in _walk(summaries.topics_of(con, summary["summary_id"])):
        pad = "  " * d
        lines += [f"{pad}- {t['title']}", f"{pad}  {t['text']}"]
        for m in t["messages"][:EXCERPTS_PER_TOPIC]:
            seq, role, text = texts.get(m, (None, "?", ""))
            excerpt = " ".join(text[:EXCERPT_CHARS].split())
            lines.append(f"{pad}    [{seq}] {role}: {excerpt}")
        if len(t["messages"]) > EXCERPTS_PER_TOPIC:
            lines.append(f"{pad}    ... {len(t['messages']) - EXCERPTS_PER_TOPIC} more cited")
    lines += ["", "AUDIT",
              f"top line {a['top_chars']} chars ({'ok' if a['top_ok'] else 'flagged'}); topics {a['topics']} "
              f"({a['all_topics']} with subtopics); uncited topics {a['uncited_topics']}; bad citations "
              f"{a['bad_citations']}; coverage {a['cited_kept']} of {a['kept_messages']} kept messages "
              f"({a['coverage']:.0%})",
              "ungrounded terms: " + (", ".join(a["ungrounded_terms"]) if a["ungrounded_terms"] else "none"),
              "", "VERDICT (in the verdicts file: right, minor or wrong)"]
    return "\n".join(lines) + "\n"


def write_review(con: sqlite3.Connection, picked: list[sqlite3.Row], folder: Path) -> list[dict]:
    """One file per session and a verdicts template in folder. Returns the audits (counts for the screen)."""
    folder.mkdir(parents=True, exist_ok=True)
    out, template = [], ["# One line per session: <session id> <right|minor|wrong>", ""]
    for s in picked:
        a = audit(con, s)
        (folder / f"{short_id(s['session_id'])}.txt").write_text(review_text(con, s, a), encoding="utf-8")
        template.append(f"{short_id(s['session_id'])} ")
        out.append(a)
    (folder / "verdicts-template.txt").write_text("\n".join(template) + "\n", encoding="utf-8")
    return out
