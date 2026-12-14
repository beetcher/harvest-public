"""Order 023: on each result card, a summary from the agent (of the matched message or of the whole bundle), what was
decided (over the bundle), and carry it forward (a context pack, free). No web framework here, so the tests run
without Flask.

The two paid ones are one model call each, two steps like the answer (order 021): the first builds the material and
answers with an estimate and a token, and calls nothing; only the second, with the user's yes, makes the call, with
the dropdown's model, logged to the spend store under the search's page run and the bundle's session id. A result is
kept in the spend store (page_results) under the sha256 of the material it was made from; asking again for the same
material shows that stored result first, with no call and no cost, and offers to make a new one.

Every result names its source session and message ids ([S:session_id M:message_id]); `sources()` checks each one
against the material. A bundle too long for one call is not cut silently: the material says which messages were left
out, and so does the page.

Carry it forward is put together from what is already stored: the session's stored summaries (harvest.db), any
stored card results (the spend store), the matched messages, the file names, the session and message ids. No model.

Builder's working choices, open for Todd: MATERIAL_CHARS, REPLY_MAX_TOKENS, PACK_CHARS and PACK_MESSAGE_CHARS below;
a stored result is found by its material whatever model made it.
"""

import hashlib
import json
import math
import re
import sqlite3

import config
from harvest_db import read

PROMPTS = {"agent_summary": "agent_summary_v1", "decided": "decided_v1"}
LABELS = {"agent_summary": "Summary from agent", "decided": "What was decided"}
SCOPES = ("message", "bundle")
MATERIAL_CHARS = 600_000     # about 150,000 tokens: what one call reads at most; builder's choice, open for Todd
REPLY_MAX_TOKENS = 1500      # the reply's cap; builder's choice, open for Todd
PACK_CHARS = 4000            # carry it forward: about 1,000 tokens at most; builder's choice, open for Todd
PACK_MESSAGE_CHARS = 600     # carry it forward: each matched message cut to this; builder's choice, open for Todd
PACK_SUMMARY_CHARS = 1200    # carry it forward: each stored summary or result cut to this
CHARS_PER_TOKEN = 4          # the spend store's estimate (the worst case is 2)
CITE = re.compile(r"\[S:\s*([\w\-]+)\s+M:\s*([\w\-]+)\]")

TASKS = {("agent_summary", "message"): "Summarize the matched message(s) of this session.",
         ("agent_summary", "bundle"): "Summarize the whole bundle of this session.",
         ("decided", "bundle"): "Say what was decided in the bundle of this session."}


class Refused(Exception):
    """Nothing was built or called; the message says why."""


def system_prompt(action: str) -> str:
    return config.prompt_path(PROMPTS[action]).read_text()


def check(action: str, scope: str | None) -> str:
    """The scope this action runs over. What was decided is always over the bundle (order 023)."""
    if action not in PROMPTS:
        raise Refused("No such paid action.")
    if action == "decided":
        return "bundle"
    if scope not in SCOPES:
        raise Refused("Pick what to summarize: the matched message or the whole bundle.")
    return scope


def _ids(value) -> list[str]:
    if isinstance(value, str):
        value = [value]
    return list(dict.fromkeys(str(v) for v in (value or []) if v))


def _has_header(text: str, mid: str) -> bool:
    """True when the bundle text holds the speaker line of message `mid` (read.render with ids)."""
    return re.search(rf"^[^\n]* {re.escape(mid)}(?: · [^\n]*)?:$", text, re.MULTILINE) is not None


def material(action: str, scope: str | None, session_id: str, message_ids=None, conn=None,
             max_chars: int = MATERIAL_CHARS) -> dict:
    """What the model gets, and what went into it: {action, scope, session_id, title, platform, text, chars, sha256,
    ids (message ids in it, in order), left_out (message ids that did not fit), notes}."""
    scope = check(action, scope)
    asked = _ids(message_ids)
    own = conn is None
    conn = conn or read.connect_ro()
    try:
        s = read.session(conn, session_id or "")
        if s is None:
            raise Refused(f"No session {session_id}.")
        sid = s["platform_session_id"]
        head = [TASKS[(action, scope)],
                f"Session id {sid}: {s['title'] or '(untitled)'} ({s['platform']}).",
                f"Name sources as [S:{sid} M:<message id>], with the message id as the material shows it."]
        ids, left_out, notes = [], [], []
        if scope == "message":
            d = read.matched_messages(sid, asked, conn=conn)
            if not d["messages"]:
                raise Refused("This result names no matched message (it may have matched on its summary), so there "
                              "is no message to summarize. Summarize the bundle instead.")
            if d["not_found"]:
                notes.append(f"{len(d['not_found'])} matched message id(s) are not in this session: "
                             + ", ".join(d["not_found"]))
            blocks, used = [], len("\n".join(head)) + 40
            for m in d["messages"]:
                block = (f"[S:{sid} M:{m['message_id']}] {m.get('who') or m['role'] or '?'} · {m['created_at'] or ''}:\n"
                         f"{(m['text'] or '').strip() or '(no text)'}")
                if used + len(block) + 2 > max_chars:
                    left_out.append(m["message_id"])
                    continue
                blocks.append(block)
                used += len(block) + 2
                ids.append(m["message_id"])
            if not blocks:
                raise Refused("The matched message is longer than one call can read, so nothing was built.")
            body = "== The matched message(s)\n\n" + "\n\n".join(blocks)
            if left_out:
                notes.append(f"{len(left_out)} matched message(s) did not fit one call and were left out: "
                             + ", ".join(left_out))
        else:
            room = max(1000, max_chars - len("\n".join(head)) - 200)
            b = read.bundle(sid, asked, mode="clean", page=1, page_chars=room, conn=conn)
            if b.get("error"):
                raise Refused(b["error"])
            if not b["message_ids"]:
                raise Refused("This session has no messages, so there is no bundle to read.")
            text = b["text"]
            ids = [m for m in b["message_ids"] if _has_header(text, m)]
            left_out = [m for m in b["message_ids"] if m not in ids]
            if b["pages"] > 1:
                nxt = read.bundle(sid, asked, mode="clean", page=2, page_chars=room, conn=conn)
                first = (nxt.get("text") or "").split("\n", 1)[0]
                new_block = first.startswith(("---", "Session: ")) or any(_has_header(first, m)
                                                                         for m in b["message_ids"])
                if ids and not new_block:
                    notes.append(f"Message {ids[-1]} is longer than the room left and was cut part way.")
            if left_out:
                notes.append(f"The bundle is too long for one call: {len(left_out)} of {len(b['message_ids'])} "
                             f"messages were left out, from message {left_out[0]} to message {left_out[-1]}.")
            body = (f"== The bundle ({b['basis']}). Each message's id follows the speaker's name.\n\n{text}")
            if left_out:
                body += (f"\n\n== Left out: {len(left_out)} later messages of this bundle did not fit and are not "
                         "above. Do not guess what they say.")
        full = "\n".join(head) + "\n\n" + body
        return {"action": action, "scope": scope, "session_id": sid, "title": s["title"] or "(untitled)",
                "platform": s["platform"], "asked": asked, "text": full, "chars": len(full),
                "sha256": hashlib.sha256(full.encode("utf-8")).hexdigest(),
                "ids": ids, "left_out": left_out, "notes": notes}
    finally:
        if own:
            conn.close()


def estimate(con, model: str, mat: dict) -> dict:
    """What the one call could cost, from the price book: the prompt at four characters a token and a full reply. A
    prompt past the model's long-prompt size (Haiku over 100,000 tokens) is priced at its higher price, and says so."""
    from harvest_db import spend
    chars = len(system_prompt(mat["action"])) + mat["chars"]
    tokens_in = math.ceil(chars / CHARS_PER_TOKEN)
    price = spend.price_in_effect(con, model)
    long_rates, cost, notes = None, None, []
    tier = spend.LONG_PROMPT_PRICES.get(model)
    if price is not None:
        r = spend.rates(price)
        long_rates = spend.long_prompt_rates(model, r, tokens_in)
        cost = spend.cost_microusd(long_rates or r, tokens_in, REPLY_MAX_TOKENS)
    if tier and long_rates:
        notes.append(f"This material puts {model} over {tier[0]:,} tokens, where its price is higher (${tier[1]:.2f} "
                     f"in and ${tier[2]:.2f} out per 1M tokens); the estimate uses that price.")
    elif tier and spend.worst_prompt_tokens(chars) > tier[0]:
        notes.append(f"This material could put {model} over {tier[0]:,} tokens, where its price is higher "
                     f"(${tier[1]:.2f} in and ${tier[2]:.2f} out per 1M tokens); the estimate assumes it stays under.")
    return {"model": model, "prompt_tokens": tokens_in, "reply_tokens_max": REPLY_MAX_TOKENS, "calls": 1,
            "max_calls": 1, "first_call_microusd": cost, "first_call_usd": spend.usd(cost) if cost is not None else None,
            "priced": price is not None, "long_prompt": bool(long_rates), "notes": notes,
            "covers": "This estimate covers the one call that writes it. No other calls follow."}


def call(client, provider: str, model: str, mat: dict):
    """The one model call, no tools. Returns the response (its .usage goes to the spend store)."""
    from harness import providers
    return providers.call_plain(provider, client, model=model, system=system_prompt(mat["action"]),
                                user=mat["text"], max_tokens=REPLY_MAX_TOKENS)


def response_text(response) -> str:
    from harness.providers import field as bf
    return "\n".join(bf(b, "text") or "" for b in (bf(response, "content") or []) if bf(b, "type") == "text").strip()


def sources(text: str, mat_session_id: str, mat_ids) -> list[dict]:
    """Every [S:.. M:..] the result names, once, in order, each checked against the material."""
    have = set(mat_ids or [])
    out, seen = [], set()
    for sid, mid in CITE.findall(text or ""):
        if (sid, mid) not in seen:
            seen.add((sid, mid))
            out.append({"session_id": sid, "message_id": mid, "in_material": sid == mat_session_id and mid in have})
    return out


def linked(view: dict, conn=None) -> dict:
    """Order 031: the result's [S:.. M:..] marks as the answer's "source" links (order 029). Each source gains the
    platform it comes from (read from the library's records, never from the model's text) and the href of the page
    that shows it raw, and the text is cut into paragraphs whose marks point at those sources. A stored result gets
    the same when shown, since this runs on every view. The stored row and written-out files keep the plain ids.
    When the library cannot be read, the sources show "platform unknown" and the links still work."""
    from frontend import sources as sources_mod
    srcs = [dict(s) for s in view.get("sources") or []]
    try:
        where = sources_mod.origins([s["session_id"] for s in srcs], conn=conn) if srcs else {}
    except (OSError, sqlite3.Error):
        where = {}
    for s in srcs:
        o = where.get(s["session_id"]) or {"platform": None, "kind": None, "label": sources_mod.UNKNOWN}
        s.update(platform=o["platform"], kind=o["kind"], platform_label=o["label"],
                 href=sources_mod.href(s["session_id"], s.get("message_id")),
                 title=s.get("title") or o.get("title"), date=s.get("date") or o.get("date"))   # order 036
        s["name"] = sources_mod.name(s)
    return {**view, "sources": srcs, "paragraphs": sources_mod.paragraphs(view.get("text") or "", srcs)}


def result_view(row, stored: bool, conn=None) -> dict:
    """A stored or new result as the page draws it, its source marks as links (order 031)."""
    from harvest_db import spend
    left = json.loads(row["left_out_json"])
    notes = []
    if left:
        what = "the bundle" if row["scope"] == "bundle" else "the matched messages"
        notes.append(f"Made from part of {what}: {len(left)} messages did not fit one call and were left out, "
                     f"from message {left[0]} to message {left[-1]}.")
    view = {"result_id": row["result_id"], "action": row["action"], "scope": row["scope"],
            "title": LABELS[row["action"]] + (" (the matched message)" if row["scope"] == "message" else
                                               " (the whole bundle)" if row["action"] == "agent_summary" else ""),
            "session_id": row["session_id"], "message_ids": json.loads(row["message_ids_json"]), "left_out": left,
            "text": row["text"], "sources": json.loads(row["sources_json"]), "model": row["model"], "at": row["at"],
            "cost_usd": spend.usd(row["cost_microusd"]), "stored": stored, "notes": notes}
    return linked(view, conn=conn)


# --- carry it forward: free, from what is already stored --------------------------------------------------------

def _cut(text: str, n: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def carry_forward(session_id: str, message_ids=None, conn=None, stored_results=None) -> dict:
    """A short context pack to paste into a new chat. `stored_results`: the session's stored card results (rows of
    the spend store's page_results, newest first), or None. No model call."""
    own = conn is None
    conn = conn or read.connect_ro()
    try:
        s = read.session(conn, session_id or "")
        if s is None:
            raise Refused(f"No session {session_id}.")
        sid = s["platform_session_id"]
        smap = read.get_session_map(sid, conn=conn)
        summ = read.get_session_summary(sid, conn=conn)
        matched = read.matched_messages(sid, _ids(message_ids), conn=conn)
        files = read.session_files(sid, conn=conn)
    finally:
        if own:
            conn.close()
    first, last = (smap.get("first") or "")[:10], (smap.get("last") or "")[:10]
    lines = [f"Context from my earlier {s['platform']} chat \"{s['title'] or '(untitled)'}\""
             + (f" ({first} to {last})" if first else "") + f", session id {sid}."]
    used_from = []
    for x in (summ.get("summaries") or [])[:1]:
        lines += ["", f"Stored summary ({x['source']}):", _cut(x["text"], PACK_SUMMARY_CHARS)]
        used_from.append(f"stored summary ({x['source']})")
    seen = set()
    for r in stored_results or []:
        key = (r["action"], r["scope"])
        if key in seen:
            continue
        seen.add(key)
        name = LABELS[r["action"]] + (" of the matched message" if r["scope"] == "message" else
                                      " of the bundle" if r["action"] == "agent_summary" else "")
        text = CITE.sub("", r["text"])
        lines += ["", f"{name} (stored {r['at'][:10]}, {r['model']}):", _cut(text, PACK_SUMMARY_CHARS)]
        used_from.append(f"{name.lower()} (stored)")
    head_len = len("\n".join(lines))
    tail = []
    names = [f["name"] or "(no name)" for f in files.get("files") or []]
    if names:
        shown = names[:10]
        tail += ["", "Files in that chat: " + ", ".join(shown) + (f" (and {len(names) - 10} more)" if len(names) > 10
                                                                  else "")]
    ids = [m["message_id"] for m in matched.get("messages") or []]
    tail += ["", f"Session id: {sid}" + (f". Matched message ids: {', '.join(ids)}" if ids else "")]
    room = PACK_CHARS - head_len - len("\n".join(tail)) - 30
    msg_lines, left = [], 0
    for m in matched.get("messages") or []:
        line = f"- {m.get('who') or m['role'] or '?'}, {(m['created_at'] or '')[:10]} (message {m['message_id']}): " \
               f"{_cut(m['text'], PACK_MESSAGE_CHARS)}"
        if len("\n".join(msg_lines)) + len(line) + 1 > room:
            left += 1
            continue
        msg_lines.append(line)
    if msg_lines:
        lines += ["", "Matched messages:"] + msg_lines
        used_from.append("matched messages")
    notes = []
    if left:
        notes.append(f"{left} matched message(s) left out to keep the pack short.")
    if not used_from:
        notes.append("This session has no stored summary and the result names no matched message, so the pack holds "
                     "only its title, dates, files and ids.")
    text = "\n".join(lines + tail).strip()
    return {"session_id": sid, "title": s["title"] or "(untitled)", "platform": s["platform"], "text": text,
            "chars": len(text), "message_ids": ids, "files": names, "from": used_from, "notes": notes}


def stored_results_for(session_id: str) -> list:
    """The session's stored card results, newest first, read-only; [] when the spend store or its table is not there
    yet. Opening read-only never creates or migrates the store."""
    import sqlite3

    from harvest_db import spend
    path = spend.store_path()
    if not path.is_file():
        return []
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        try:
            return spend.page_results_for(con, session_id)
        finally:
            con.close()
    except sqlite3.Error:
        return []
