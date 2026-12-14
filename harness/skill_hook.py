"""The skill improvement hook (order 037).

Todd, Dec 13: "At end of every agentic service offering we should ask if improvements to skills are identified.
Essentially a hook at end for self improvement." Then: "Each probe by a user will suggest something on how to provide
Better results and responses".

So when the agentic loop finishes something for him (an answer, a search, a Go, a card result, a Hard Search step, a
research run), `ask()` puts one more model call: what ran, what he asked, the skill it used and what it gave him, with
every skill file as it is now, asking whether improvements to skills are identified (prompts/skill_hook_v1.md). What it
proposes is written to the spend store (skill_hooks, skill_proposals), each proposal with its skill (or a new one),
what would change, and the run it came from. He can add a remark of his own (`remark()`), with no model call.

A skill file changes only when he approves that one proposal (`approve()`): the change is written to the file in
skills/, and the text before and after is kept (skill_changes), so he can see it and undo it (`undo()`). Skills are read
from their files every time, so an approved change is used from the next question on. `decline()` changes nothing.

The call is a paid call: its cost is in the run's estimate (`estimate()`), it is logged to page_calls like every page
call, and where the run has a cap (a Hard Search limit, a research cap) it is made only when its worst case fits what
is left (`room`); otherwise it is skipped and says so. A run with no model call is never asked. The switch
(`enabled()`, `set_enabled()`) turns it off; it is kept in the page's settings file.

`ask()` never raises: a hook problem must never lose the result it follows.

Builder's working choices, open for Todd (docs/reports/037-skill-hook.md): the model asked is the run's own model;
REPLY_MAX_TOKENS, RESULT_CHARS, QUESTION_CHARS and SKILLS_CHARS; the switch starts on; a change replaces one whole part
of a skill (label, match words, Search or Answer); undo is refused when the file was changed after the change it undoes.
"""

import json
import math
import os
import re
from pathlib import Path

import config
from harness import skills

PROMPT = "skill_hook_v1"
PURPOSE = "skill_hook"             # its purpose in page_calls (a Hard Search's is "<chase purpose> skill_hook")
SETTING = "skill_hook"             # its key in the page's settings file
DEFAULT_ON = True                  # builder's choice, open for Todd: on until he switches it off (tests set False)
REPLY_MAX_TOKENS = 128_000         # the model maximum, on Todd's "Raise it" (Dec 13); thinking counts against it
ABOUT_REPLY_TOKENS = 1500          # the reply assumed by the "about" figure of an estimate, not a cap
RESULT_CHARS = 8000                # builder's choice, open for Todd: how much of the result it reads
QUESTION_CHARS = 2000              # builder's choice, open for Todd: how much of the question it reads
SKILLS_CHARS = 20000               # builder's choice, open for Todd: how much of the skill files it reads

KINDS = {
    "answer": "the written answer to a search (with the results it was written from)",
    "search": "a search that found no results to write an answer from",
    "go": "a Go from the results grid (the boxes he ticked, then the agentic loop)",
    "card": "a card result (a summary from the agent, or what was decided) on one search result",
    "hardsearch": "a paid Hard Search step (other phrasings of his topic, then a search with them)",
    "research": "a research run across the whole library",
}


class SkillError(Exception):
    """Something he can fix or should know: said on the page as it is."""


# --- the switch -----------------------------------------------------------------------------------------------------

def _settings(path) -> dict:
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def enabled(path) -> bool:
    """Whether the hook runs. Kept in the page's settings file; on until he switches it off."""
    v = _settings(path).get(SETTING) if path is not None else None
    return DEFAULT_ON if v is None else bool(v)


def set_enabled(path, on: bool) -> bool:
    data = _settings(path)
    data[SETTING] = bool(on)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(path).with_name(Path(path).name + ".tmp")
    tmp.write_text(json.dumps(data))
    os.replace(tmp, path)
    return bool(on)


# --- what the model is sent -------------------------------------------------------------------------------------------

def skills_text(folder=None) -> str:
    """Every skill file as it is now, each under its name; cut at SKILLS_CHARS."""
    parts = []
    for s in skills.load(folder):
        try:
            raw = Path(s.path).read_text()
        except OSError:
            continue
        parts.append(f"### Skill file: {s.name}\n\n{raw.strip()}")
    text = "\n\n".join(parts) or "(No skills yet.)"
    if len(text) > SKILLS_CHARS:
        text = text[:SKILLS_CHARS] + "\n(The rest of the skill files was left out: over the limit.)"
    return text


def system_prompt(folder=None) -> str:
    return (config.prompt_path(PROMPT).read_text().rstrip() + "\n\n## The skills Harvest has now\n\n"
            + skills_text(folder) + "\n")


def _cut(text: str, n: int) -> tuple[str, bool]:
    text = (text or "").strip()
    return (text[:n], True) if len(text) > n else (text, False)


def material(kind: str, question: str, result_text: str, skill: str | None = None) -> dict:
    """The user message: what ran, his question, the skill used and what it gave him (cut to the limits)."""
    q, q_cut = _cut(question, QUESTION_CHARS)
    r, r_cut = _cut(result_text, RESULT_CHARS)
    sk = skills.get(skill) if skill else None
    lines = [f"What ran: {KINDS.get(kind, kind)}.",
             f"Skill it used: {sk.name if sk else (skill or 'none')}.",
             "", "What Todd asked:", q or "(nothing typed)", "", "What it gave him:", r or "(nothing)"]
    if q_cut or r_cut:
        lines += ["", "(Cut to fit: " + " and ".join(x for x, c in (("the question", q_cut), ("the result", r_cut))
                                                      if c) + ".)"]
    text = "\n".join(lines)
    return {"text": text, "chars": len(text), "cut": q_cut or r_cut}


# --- cost ------------------------------------------------------------------------------------------------------------

def _most_user_chars(question: str = "") -> int:
    head = len(material("research", "", "")["text"]) + 200
    return head + min(len(question or ""), QUESTION_CHARS) + RESULT_CHARS


def _price(con, model: str):
    from harvest_db import spend
    return spend.price_in_effect(con, model) if con is not None else None


def worst(con, model: str, prompt_chars: int) -> int | None:
    """The most one hook call could cost: one token per two characters and a full reply (None: no price)."""
    from harvest_db import spend
    price = _price(con, model)
    if price is None:
        return None
    r = spend.rates(price)
    tokens = spend.worst_prompt_tokens(prompt_chars)
    return spend.cost_microusd(spend.long_prompt_rates(model, r, tokens) or r, tokens, REPLY_MAX_TOKENS)


def estimate(con, model: str, question: str = "", on: bool = True, folder=None) -> dict:
    """What the hook adds to a run, before it runs: about (four characters a token) and at most (two), each with a
    full reply. The result is not known yet, so it counts the most of it the hook reads."""
    from harvest_db import spend
    if not on:
        return {"on": False, "note": "The skill improvement hook is switched off, so it adds nothing."}
    chars = len(system_prompt(folder)) + _most_user_chars(question)
    price = _price(con, model)
    if price is None:
        return {"on": True, "priced": False, "model": model,
                "note": f"There is no price for {model}, so what the skill improvement hook adds can't be estimated."}
    about = spend.cost_microusd(spend.rates(price), math.ceil(chars / 4), ABOUT_REPLY_TOKENS)
    most = worst(con, model, chars)
    return {"on": True, "priced": True, "model": model, "calls": 1, "prompt_chars_most": chars,
            "reply_tokens_max": REPLY_MAX_TOKENS, "about_microusd": about, "about_usd": spend.usd(about),
            "most_microusd": most, "most_usd": spend.usd(most),
            "note": (f"Plus one call at the end that asks whether improvements to skills are identified: about "
                     f"{spend.usd(about)}, at most {spend.usd(most)}. It can be switched off under Skills.")}


# --- the reply -------------------------------------------------------------------------------------------------------

def parse(text: str, folder=None) -> tuple[list[dict], list[dict]]:
    """(proposals, rejected lines) from the reply: one JSON object per line, or NONE."""
    have = {s.name for s in skills.load(folder)}
    good, bad = [], []
    for raw in (text or "").splitlines():
        line = raw.strip().strip(",")
        if not line or line.upper() == "NONE" or line.startswith("```"):
            continue
        try:
            o = json.loads(line)
        except json.JSONDecodeError:
            bad.append({"line": raw[:300], "why": "not one JSON object"})
            continue
        if not isinstance(o, dict):
            bad.append({"line": raw[:300], "why": "not one JSON object"})
            continue
        name = str(o.get("skill") or "").strip()
        why = str(o.get("why") or "").strip()
        if o.get("new") is True:
            if not skills.valid_name(name):
                bad.append({"line": raw[:300], "why": "a new skill's name must be lower-case letters, digits and hyphens"})
                continue
            if name in have:
                bad.append({"line": raw[:300], "why": f"there is already a skill named {name}"})
                continue
            label = str(o.get("label") or "").strip() or name.replace("-", " ").title()
            match = str(o.get("match") or "").strip()
            if not match:
                bad.append({"line": raw[:300], "why": "a new skill needs match words"})
                continue
            good.append({"skill": name, "is_new": True, "section": "file", "why": why,
                         "text": skills.render(name, label, match, str(o.get("search") or ""),
                                               str(o.get("answer") or ""))})
            continue
        section = str(o.get("section") or "").strip().lower()
        if name not in have:
            bad.append({"line": raw[:300], "why": f"no skill named {name or '(none)'}"})
            continue
        if section not in skills.SECTIONS:
            bad.append({"line": raw[:300], "why": "the part must be label, match, search or answer"})
            continue
        new = str(o.get("text") or "").strip()
        if not new:
            bad.append({"line": raw[:300], "why": "no new text"})
            continue
        good.append({"skill": name, "is_new": False, "section": section, "text": new, "why": why})
    return good, bad


def response_text(response) -> str:
    from harness.providers import field as bf
    return "\n".join(bf(b, "text") or "" for b in (bf(response, "content") or []) if bf(b, "type") == "text").strip()


# --- asking ----------------------------------------------------------------------------------------------------------

def _hook_row(con, *, run, kind, purpose, model, question, skill, status, cost=0, tin=None, tout=None, stop=None,
              note=None, reply=None) -> int:
    from harvest_db import spend
    with con:
        cur = con.execute("INSERT INTO skill_hooks (at, page_run, kind, purpose, model, question, skill, status, "
                          "cost_microusd, input_tokens, output_tokens, stop_reason, note, reply_text) "
                          "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                          (spend.now_utc(), run or "", kind, purpose, model, (question or "")[:QUESTION_CHARS], skill,
                           status, cost, tin, tout, stop, note, reply))
    return cur.lastrowid


def ask(con, *, kind: str, run: str, model: str, question: str, result_text: str, client, provider: str,
        skill: str | None = None, purpose: str = PURPOSE, room: int | None = None, folder=None) -> dict:
    """The hook at the end of a run: one call, logged to page_calls and kept with what it proposed. `room`: what is
    left under the run's cap (None: the run has no cap); the call is made only when its worst case fits. Never raises:
    a problem is said in the result."""
    from harvest_db import spend
    from harness import providers
    try:
        mat = material(kind, question, result_text, skill)
        system = system_prompt(folder)
        if room is not None:
            most = worst(con, model, len(system) + mat["chars"])
            if most is None or most > room:
                why = (f"There is no price for {model}, so it could not be kept under this run's cap."
                       if most is None else
                       f"Not asked: the call could cost up to {spend.usd(most)}, more than the {spend.usd(max(room, 0))} "
                       "left under this run's cap.")
                return view_hook(con, _hook_row(con, run=run, kind=kind, purpose=purpose, model=model,
                                                question=question, skill=skill, status="skipped", note=why))
        try:
            resp = providers.call_plain(provider, client, model=model, system=system, user=mat["text"],
                                        max_tokens=REPLY_MAX_TOKENS)
        except Exception as e:     # noqa: BLE001  the run's result is already his; say what broke
            return view_hook(con, _hook_row(con, run=run, kind=kind, purpose=purpose, model=model, question=question,
                                            skill=skill, status="error",
                                            note=f"The skill improvement call failed: {type(e).__name__}: {e}"[:500]))
        from harness.providers import field as bf
        usage = bf(resp, "usage")
        note = None
        try:
            cost = spend.log_page_call(con, page_run=run, purpose=purpose, model=model, usage=usage)
        except Exception as e:     # noqa: BLE001  the call is already paid for; say so rather than drop it
            cost, note = 0, f"Could not write this call to the spend store: {type(e).__name__}"
        text = response_text(resp)
        found, rejected = parse(text, folder)
        if rejected:
            note = ((note + " ") if note else "") + f"{len(rejected)} lines of the reply were not kept: " + \
                "; ".join(r["why"] for r in rejected[:5]) + "."
        if bf(resp, "stop_reason") == "max_tokens":
            note = ((note + " ") if note else "") + (f"The reply reached its length cap ({REPLY_MAX_TOKENS} tokens), "
                                                     "so a proposal at its end may be missing.")
        hook_id = _hook_row(con, run=run, kind=kind, purpose=purpose, model=model, question=question, skill=skill,
                            status="asked", cost=cost, tin=spend._tokens(usage, "input_tokens"),
                            tout=spend._tokens(usage, "output_tokens"), stop=bf(resp, "stop_reason"), note=note,
                            reply=text)
        with con:
            for p in found:
                con.execute("INSERT INTO skill_proposals (hook_id, at, skill, is_new, section, text, why) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?)",
                            (hook_id, spend.now_utc(), p["skill"], int(p["is_new"]), p["section"], p["text"], p["why"]))
        return view_hook(con, hook_id, folder)
    except Exception as e:         # noqa: BLE001  never lose the result it follows
        return {"asked": False, "status": "error", "kind": kind, "run": run, "proposals": [],
                "note": f"The skill improvement hook broke: {type(e).__name__}: {e}"[:500]}


def after(settings_path, connect, *, client_for, model: str, **kw) -> dict | None:
    """`ask()` for a page route: None when the switch is off; opens and closes its own store connection. Never raises."""
    if not enabled(settings_path):
        return None
    try:
        con = connect()
    except Exception as e:         # noqa: BLE001
        return {"asked": False, "status": "error", "proposals": [],
                "note": f"The skill improvement hook could not open the spend store: {type(e).__name__}"}
    try:
        provider = config.provider_for(model)
        return ask(con, model=model, client=client_for(provider), provider=provider, **kw)
    except Exception as e:         # noqa: BLE001
        return {"asked": False, "status": "error", "proposals": [],
                "note": f"The skill improvement hook broke: {type(e).__name__}: {e}"[:500]}
    finally:
        con.close()


# --- his own remark --------------------------------------------------------------------------------------------------

def remark(con, text: str, run: str | None = None, kind: str | None = None, skill: str | None = None) -> dict:
    """Todd's own remark on a run or a skill. Written down as he typed it; no model call, no skill changed."""
    from harvest_db import spend
    text = (text or "").strip()
    if not text:
        raise SkillError("Type the remark first.")
    with con:
        cur = con.execute("INSERT INTO skill_remarks (at, page_run, kind, skill, text) VALUES (?, ?, ?, ?, ?)",
                          (spend.now_utc(), run or None, kind or None, skill or None, text))
    row = con.execute("SELECT * FROM skill_remarks WHERE remark_id = ?", (cur.lastrowid,)).fetchone()
    return dict(row)


# --- his yes or no, and undo -----------------------------------------------------------------------------------------

def _proposal(con, proposal_id):
    row = con.execute("SELECT p.*, h.page_run, h.kind, h.question, h.at AS run_at, h.model "
                      "FROM skill_proposals p JOIN skill_hooks h USING (hook_id) WHERE p.proposal_id = ?",
                      (int(proposal_id),)).fetchone()
    if row is None:
        raise SkillError("No such proposal.")
    return row


def status(con, proposal_id: int) -> tuple[str, int | None]:
    """(waiting | approved | declined | undone, the change id when one was made)."""
    d = con.execute("SELECT decision FROM skill_decisions WHERE proposal_id = ? ORDER BY decision_id DESC LIMIT 1",
                    (proposal_id,)).fetchone()
    if d is None:
        return "waiting", None
    if d["decision"] == "declined":
        return "declined", None
    ch = con.execute("SELECT change_id FROM skill_changes WHERE proposal_id = ? ORDER BY change_id DESC LIMIT 1",
                     (proposal_id,)).fetchone()
    if ch is None:
        return "approved", None
    undone = con.execute("SELECT 1 FROM skill_undos WHERE change_id = ?", (ch["change_id"],)).fetchone()
    return ("undone" if undone else "approved"), ch["change_id"]


def _write(path: Path, text: str | None) -> None:
    if text is None:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("." + path.name + ".tmp")
    tmp.write_text(text)
    os.replace(tmp, path)


def approve(con, proposal_id: int, folder=None) -> dict:
    """His yes to one proposal: the skill file changes now, and the change is kept so it can be seen and undone."""
    from harvest_db import spend
    p = _proposal(con, proposal_id)
    st, _ = status(con, p["proposal_id"])
    if st != "waiting":
        raise SkillError(f"This proposal is {st} already.")
    folder = Path(folder) if folder else skills.SKILLS_DIR
    if p["is_new"]:
        if not skills.valid_name(p["skill"]):
            raise SkillError("This new skill's name can't be a file name.")
        if skills.get(p["skill"], folder) is not None or (folder / f"{p['skill']}.md").exists():
            raise SkillError(f"There is a skill named {p['skill']} already, so this new one was not added.")
        path, before, after_text = folder / f"{p['skill']}.md", None, p["text"]
    else:
        if skills.get(p["skill"], folder) is None:
            raise SkillError(f"There is no skill named {p['skill']} any more, so nothing was changed.")
        path = skills.file_for(p["skill"], folder)
        before = path.read_text()
        after_text = skills.replace_section(before, p["section"], p["text"])
    _write(path, after_text)
    try:
        at = spend.now_utc()
        with con:
            con.execute("INSERT INTO skill_decisions (proposal_id, at, decision) VALUES (?, ?, 'approved')",
                        (p["proposal_id"], at))
            con.execute("INSERT INTO skill_changes (proposal_id, at, skill, path, before_text, after_text) "
                        "VALUES (?, ?, ?, ?, ?, ?)", (p["proposal_id"], at, p["skill"], str(path), before, after_text))
    except Exception:
        _write(path, before)          # no record of it, so no change either
        raise
    return proposal_view(con, p["proposal_id"], folder)


def decline(con, proposal_id: int, folder=None) -> dict:
    """His no: kept as a no; nothing changes."""
    from harvest_db import spend
    p = _proposal(con, proposal_id)
    st, _ = status(con, p["proposal_id"])
    if st != "waiting":
        raise SkillError(f"This proposal is {st} already.")
    with con:
        con.execute("INSERT INTO skill_decisions (proposal_id, at, decision) VALUES (?, ?, 'declined')",
                    (p["proposal_id"], spend.now_utc()))
    return proposal_view(con, p["proposal_id"], folder)


def undo(con, change_id: int, folder=None) -> dict:
    """Put a skill file back as it was before one approved change (a new skill's file is taken away). Refused when the
    file was changed after it, so a later change is never lost."""
    from harvest_db import spend
    ch = con.execute("SELECT * FROM skill_changes WHERE change_id = ?", (int(change_id),)).fetchone()
    if ch is None:
        raise SkillError("No such change.")
    if con.execute("SELECT 1 FROM skill_undos WHERE change_id = ?", (ch["change_id"],)).fetchone():
        raise SkillError("This change is undone already.")
    path = Path(ch["path"])
    try:
        now = path.read_text()
    except OSError:
        now = None
    if now != ch["after_text"]:
        raise SkillError(f"The {ch['skill']} skill file was changed after this change (by a later change or by "
                         "hand), so undoing it here could lose that. Undo the later change first, or edit the file.")
    _write(path, ch["before_text"])
    try:
        with con:
            con.execute("INSERT INTO skill_undos (change_id, at) VALUES (?, ?)", (ch["change_id"], spend.now_utc()))
    except Exception:
        _write(path, ch["after_text"])
        raise
    return proposal_view(con, ch["proposal_id"], folder)


# --- what the page shows ---------------------------------------------------------------------------------------------

def proposal_view(con, proposal_id: int, folder=None) -> dict:
    p = _proposal(con, proposal_id)
    st, change_id = status(con, p["proposal_id"])
    now = None if p["is_new"] else skills.section_text(skills.get(p["skill"], folder), p["section"])
    return {"proposal_id": p["proposal_id"], "skill": p["skill"], "is_new": bool(p["is_new"]),
            "section": p["section"], "text": p["text"], "now": now, "why": p["why"], "at": p["at"],
            "status": st, "change_id": change_id,
            "from": {"run": p["page_run"], "kind": p["kind"], "what": KINDS.get(p["kind"], p["kind"]),
                     "question": p["question"], "at": p["run_at"], "model": p["model"]}}


def view_hook(con, hook_id: int, folder=None) -> dict:
    from harvest_db import spend
    h = con.execute("SELECT * FROM skill_hooks WHERE hook_id = ?", (hook_id,)).fetchone()
    ids = [r["proposal_id"] for r in con.execute("SELECT proposal_id FROM skill_proposals WHERE hook_id = ? "
                                                 "ORDER BY proposal_id", (hook_id,))]
    return {"hook_id": h["hook_id"], "asked": h["status"] == "asked", "status": h["status"], "kind": h["kind"],
            "run": h["page_run"], "model": h["model"], "cost_microusd": h["cost_microusd"],
            "cost_usd": spend.usd(h["cost_microusd"]), "note": h["note"],
            "proposals": [proposal_view(con, i, folder) for i in ids]}


def for_run(con, run: str, folder=None) -> list[dict]:
    """Every hook of one run (a research run's id, a search's page run)."""
    return [view_hook(con, r["hook_id"], folder) for r in
            con.execute("SELECT hook_id FROM skill_hooks WHERE page_run = ? ORDER BY hook_id", (run,))]


def spent_in(con, run: str, purpose: str = PURPOSE) -> int:
    return con.execute("SELECT COALESCE(SUM(cost_microusd), 0) FROM skill_hooks WHERE page_run = ? AND purpose = ?",
                       (run, purpose)).fetchone()[0]


def listing(con, folder=None, limit: int = 50) -> dict:
    """The Skills sheet: every skill now, the newest proposals with their state, his remarks, and the changes made."""
    from harvest_db import spend
    sk = [{"name": s.name, "label": s.label, "match": s.match, "search": s.search, "answer": s.answer}
          for s in skills.load(folder)]
    props = [proposal_view(con, r["proposal_id"], folder) for r in
             con.execute("SELECT proposal_id FROM skill_proposals ORDER BY proposal_id DESC LIMIT ?", (int(limit),))]
    remarks = [dict(r) for r in con.execute("SELECT * FROM skill_remarks ORDER BY remark_id DESC LIMIT ?",
                                            (int(limit),))]
    changes = []
    for r in con.execute("SELECT * FROM skill_changes ORDER BY change_id DESC LIMIT ?", (int(limit),)):
        u = con.execute("SELECT at FROM skill_undos WHERE change_id = ?", (r["change_id"],)).fetchone()
        changes.append({"change_id": r["change_id"], "proposal_id": r["proposal_id"], "at": r["at"],
                        "skill": r["skill"], "file": Path(r["path"]).name, "before": r["before_text"],
                        "after": r["after_text"], "undone_at": u["at"] if u else None})
    hooks = con.execute("SELECT COUNT(*) AS n, COALESCE(SUM(cost_microusd), 0) AS c FROM skill_hooks").fetchone()
    return {"skills": sk, "proposals": props, "remarks": remarks, "changes": changes,
            "asked": hooks["n"], "spent_usd": spend.usd(hooks["c"])}


def result_lines(*parts) -> str:
    """Join the pieces of a result for the hook's material, leaving out empty ones."""
    return "\n\n".join(p.strip() for p in parts if p and str(p).strip())


def strip_marks(text: str) -> str:
    """The result without its [S:.. M:..] source marks (the hook needs the words, not the ids)."""
    return re.sub(r"\[S:[^\]]*\]", "", text or "")
