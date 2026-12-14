"""Answer the question asked in the chat window (order 021). No web framework here, so the tests run without Flask.

After a search returns cards, the page offers the answer. Writing it is one model call, so it is two steps, like Go:
the first builds the material and answers with an estimate and calls nothing; only the second, with the user's yes,
makes the call. The call is logged to the spend store under the search's page run.

The answer is written from the matched material: each result's matched messages, then the conversations holding them,
read from harvest.db (read-only). It names its sources as [S:session_id M:message_id]; `sources()` checks every one
against the material, so the page links only ids that exist.

Order 026, Todd: typing a question counts as approval to pay for its answer. `write()` is the answer a search writes on
its own, with no cost box: exactly one call, logged by the caller's sink and returned with its cost. Help and
refusals never reach it, and a search with no cards does not call it.

Order 036: the answer brings each found thing forward with its source (answer_v3); a question that matched a skill
(skills/, harness/skills.py) gets the skill's Answer text added to the prompt, so the estimate counts it and the one
call is logged as before. An answer cut off at its length cap says so (`cut_off`), and an unclosed source mark is never
shown (frontend/sources.py drop_broken). Each source also carries the chat's title and date for the page.

Builder's working choices, not Todd's (order 021, "Open, do not decide"): how much material the answer reads
(MATERIAL_CHARS, matched messages first, then conversations, best result first) and the reply cap (REPLY_MAX_TOKENS).
"""

import json
import re
from pathlib import Path

import config
from frontend import sources as sources_mod
from harvest_db import read

PROMPT = "answer_v3"            # order 036: found things brought forward, each with its source (v2: yes/no logic, 026)
MATERIAL_CHARS = 60000        # about 15,000 tokens of material; builder's choice, open for Todd
REPLY_MAX_TOKENS = 2000       # the reply's cap until Todd sets his own on the page; builder's choice
MODEL_MAX_TOKENS = 128_000    # the most Haiku 5.5 and Sonnet 5.5 can write (Models API)
STREAM_OVER = 21_000          # the SDK refuses a longer reply unless it is streamed
MIN_PART_CHARS = 1000         # a conversation part shorter than this is not worth sending
CITE = sources_mod.MARK                    # order 029: [S:.. M:..], or [S:..] alone for a whole session
SETTLED = re.compile(r"^\s*Settled:\s*(yes|no)\b", re.IGNORECASE)
NOT_SETTLED = "The matches don't settle this question."


def reply_limit(path=None) -> int:
    """Todd's answer length limit in tokens, from the settings file the page writes; else the starting value."""
    try:
        n = int(json.loads(Path(path).read_text())["answer_max_tokens"])
    except (OSError, TypeError, ValueError, KeyError):
        return REPLY_MAX_TOKENS
    return n if 1 <= n <= MODEL_MAX_TOKENS else REPLY_MAX_TOKENS


def set_reply_limit(path, n) -> int:
    n = int(n)
    if not 1 <= n <= MODEL_MAX_TOKENS:
        raise ValueError(f"Pick a number from 1 to {MODEL_MAX_TOKENS:,}.")
    try:                                   # order 037: the file also holds the skill hook's switch; keep it
        data = json.loads(Path(path).read_text())
        data = data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        data = {}
    data["answer_max_tokens"] = n
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(data))
    return n


def system_prompt(skill: str | None = None) -> str:
    """The answer prompt, with the Answer text of `skill` (a skill's name) added when there is one."""
    from harness import skills
    return config.prompt_path(PROMPT).read_text() + skills.addition(skills.get(skill), "answer")


def material(question: str, cards: list[dict], max_chars: int = MATERIAL_CHARS, conn=None) -> dict:
    """The user message the model gets, and what went into it.

    cards: [{session_id, title, message_ids, ...}] in rank order. Returns {text, chars, sessions, left_out, notes,
    ids: {session_id: [message ids in the material]}}."""
    own = conn is None
    conn = conn or read.connect_ro()
    try:
        parts = [f"Question: {question}", ""]
        ids: dict[str, set] = {}
        notes: list[str] = []
        used = len(parts[0])
        hits = []
        for c in cards:                                  # 1. every result's matched messages, in full
            sid = c.get("session_id") or ""
            d = read.matched_messages(sid, c.get("message_ids") or [], conn=conn)
            if d.get("error"):
                notes.append(d["error"])
                continue
            block = [f"== Matched messages, session id {d['session_id']}: {d['title']} ({d['platform']})"]
            for m in d["messages"]:
                block.append(f"[S:{d['session_id']} M:{m['message_id']}] {m.get('who') or m['role'] or '?'} · {m['created_at'] or ''}:"
                             f"\n{(m['text'] or '').strip() or '(no text)'}")
            if not d["messages"]:
                block.append("(This result names no matched message; it may have matched on its summary.)")
            text = "\n\n".join(block)
            if used + len(text) > max_chars:
                notes.append(f"Matched messages of session {sid} left out: over the material budget.")
                continue
            hits.append(sid)
            parts.append(text)
            used += len(text)
            ids.setdefault(d["session_id"], set()).update(m["message_id"] for m in d["messages"])
        sessions, left_out = [], []
        for c in cards:                                  # 2. the conversations holding them, while the budget lasts
            sid = c.get("session_id") or ""
            room = max_chars - used
            if room < MIN_PART_CHARS or sid not in hits:
                left_out.append(sid)
                continue
            b = read.bundle(sid, c.get("message_ids") or [], mode="clean", page=1, page_chars=room, conn=conn)
            if b.get("error"):
                notes.append(b["error"])
                left_out.append(sid)
                continue
            text = f"== Conversations, session id {b['session_id']} ({b['basis']}), message ids shown after the " \
                   f"speaker:\n{b['text']}"
            if len(text) > room:
                text = text[:room]
            if b["pages"] > 1:
                notes.append(f"Session {sid}: only the first part of its conversations was sent "
                             f"(1 of {b['pages']} parts).")
            parts.append(text)
            used += len(text)
            sessions.append(sid)
            ids.setdefault(b["session_id"], set()).update(b["message_ids"])
        body = "\n\n".join(parts)
        return {"text": body, "chars": len(body), "sessions": sessions, "left_out": left_out, "notes": notes,
                "ids": {k: sorted(v) for k, v in ids.items()}}
    finally:
        if own:
            conn.close()


def estimate(con, model: str, mat: dict, skill: str | None = None, limit: int = REPLY_MAX_TOKENS) -> dict:
    """What the one answer call could cost. The answer is exactly one call; no more follow."""
    from frontend import grid
    est = grid.estimate(con, model, len(system_prompt(skill)) + mat["chars"], limit, 1)
    est["calls"] = 1
    est["covers"] = "This estimate covers the one call that writes the answer. No other calls follow."
    return est


def response_text(response) -> str:
    from harness.providers import field as bf
    return "\n".join(bf(b, "text") or "" for b in (bf(response, "content") or []) if bf(b, "type") == "text").strip()


def settled(text: str) -> bool | None:
    m = SETTLED.match(text or "")
    return None if m is None else m.group(1).lower() == "yes"


def skill_label(skill: str | None) -> str | None:
    """The page's name for a skill, or None."""
    from harness import skills
    sk = skills.get(skill)
    return sk.label if sk else None


def cut_off(response) -> bool:
    """Order 036: True when the reply stopped at its length cap (REPLY_MAX_TOKENS), so its end is missing."""
    from harness.providers import field as bf
    return bf(response, "stop_reason") == "max_tokens"


CUT_NOTE = ("This answer reached its length cap ({n} tokens) and was cut off, so its end is missing. "
            "An unfinished source mark at the end was left out.")
BROKEN_NOTE = "An unfinished source mark in the answer was left out."


def body(text: str) -> str:
    """The answer without its Settled line and without unclosed source marks; when the model says the matches don't
    settle it, the text says so."""
    text, _ = sources_mod.drop_broken(text or "")
    lines = (text or "").splitlines()
    if lines and SETTLED.match(lines[0]):
        lines = lines[1:]
    out = "\n".join(lines).strip()
    if settled(text) is False and NOT_SETTLED.lower().rstrip(".") not in out.lower():
        out = NOT_SETTLED + ("\n\n" + out if out else "")
    return out


def sources(text: str, mat: dict, cards: list[dict], conn=None) -> list[dict]:
    """Every [S:.. M:..] (or [S:..]) the answer names, once, in order, each checked against the material.

    Order 029: each also carries where it came from, read from the library's records (platform, kind, platform_label),
    and the href of the page that shows it raw. A mark naming only a session has message_id None and counts as in the
    material when that session was."""
    rank = {c.get("session_id"): i for i, c in enumerate(cards, 1)}
    title = {c.get("session_id"): c.get("title") for c in cards}
    date = {c.get("session_id"): c.get("date") for c in cards}
    out, seen = [], set()
    for sid, mid in CITE.findall(text or ""):
        mid = mid or None
        if (sid, mid) in seen:
            continue
        seen.add((sid, mid))
        have = mat["ids"].get(sid)
        out.append({"session_id": sid, "message_id": mid,
                    "in_material": (have is not None) if mid is None else mid in (have or []),
                    "card": rank.get(sid), "title": title.get(sid), "date": date.get(sid)})
    where = sources_mod.origins([s["session_id"] for s in out], conn=conn) if out else {}
    for s in out:
        o = where[s["session_id"]]
        s.update(platform=o["platform"], kind=o["kind"], platform_label=o["label"],
                 href=sources_mod.href(s["session_id"], s["message_id"]))
        s["title"] = s["title"] or o.get("title")           # order 036: named by title, date and platform
        s["date"] = (s["date"] or o.get("date") or None)
        s["date"] = s["date"][:10] if s["date"] else None
        s["name"] = sources_mod.name(s)
    return out


def shaped(text: str, mat: dict, cards: list[dict], conn=None, was_cut: bool = False,
           limit: int = REPLY_MAX_TOKENS) -> dict:
    """The answer as the page draws it: its text without the Settled line, whether it settles the question, its sources
    and (order 029) the text cut into paragraphs whose marks point at those sources. Order 036: `was_cut` (the reply hit
    its length cap) and any unclosed mark that was left out are said in `cut_note`."""
    b = body(text)
    srcs = sources(text, mat, cards, conn=conn)
    _, broken = sources_mod.drop_broken(text or "")
    note = CUT_NOTE.format(n=limit) if was_cut else (BROKEN_NOTE if broken else None)
    return {"text": b, "settled": settled(text), "sources": srcs, "paragraphs": sources_mod.paragraphs(b, srcs),
            "cut_off": bool(was_cut), "broken_marks": broken, "cut_note": note}


def call(client, provider: str, model: str, mat: dict, skill: str | None = None, limit: int = REPLY_MAX_TOKENS):
    """The one model call. Returns the response (its .usage goes to the spend store)."""
    from harness import providers
    if limit > STREAM_OVER and provider != "openai":
        with client.messages.stream(model=model, max_tokens=limit, system=system_prompt(skill),
                                    messages=[{"role": "user", "content": mat["text"]}]) as s:
            return s.get_final_message()
    return providers.call_plain(provider, client, model=model, system=system_prompt(skill), user=mat["text"],
                                max_tokens=limit)


def write(question: str, cards: list[dict], model: str, client_for, sink=None, conn=None,
          skill: str | None = None, limit: int = REPLY_MAX_TOKENS) -> dict:
    """Order 026: the answer a search writes on its own. Exactly one model call, no approval step (Todd: typing the
    question is the approval). `client_for(provider)` gives the client; `sink(model, usage)` logs the call and returns
    its cost in micro-dollars. A search with no cards calls nothing and returns None."""
    if not cards:
        return None
    mat = material(question, cards, conn=conn)
    provider = config.provider_for(model)
    resp = call(client_for(provider), provider, model, mat, skill=skill, limit=limit)
    cost, note = None, None
    if sink is not None:
        try:
            cost = sink(model, resp.usage)
        except Exception as e:       # noqa: BLE001  the call is already paid for; say so rather than drop the answer
            note = f"Could not write this call to the spend store: {type(e).__name__}"
    return {**shaped(response_text(resp), mat, cards, conn=conn, was_cut=cut_off(resp), limit=limit), "model": model,
            "skill": skill, "skill_label": skill_label(skill), "cost_microusd": cost, "left_out": mat["left_out"], "notes": mat["notes"], "note": note}
