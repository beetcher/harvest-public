"""The actions on a search result (order 019). No web framework here, so the tests run without Flask.

ACTIONS is the one list of what actions exist: id, label, group, whether it costs money, whether it is built. The page
draws a card's buttons from the built entries, in this order; the steering grid (order 020) reads the whole list,
the entries not built yet included. To add an action: add its entry here and, once built, a handler in HANDLERS.
The page needs no change, because every handler answers in the same shape (a "view", see below).

Every action with a handler here is free: it reads harvest.db and the file store, read-only, and calls no model.
Order 023: the two paid ones (agent_summary, decided) are built in frontend/card_results.py and run through their
own two-step route (an estimate first, the call only with the user's yes); run() here refuses them. Carry it forward
is free: it also reads the spend store's stored card results, read-only.

`paid` is True, False, or None where whether it costs money is not decided yet (a question for Todd, order 018).

A view, which the page draws without knowing which action made it:
    {"action": id, "title": "...", "blocks": [...], "notes": ["..."],
     "page": n, "pages": n,                       (optional: the page shows Previous / Next)
     "choices": [{"param": "mode", "value": "clean", "options": [["clean", "Clean"], ["full", "Full"]]}]}
Blocks: {"type": "text", "text"}, {"type": "messages", "messages": [{"message_id", "role", "created_at", "text", ...}]},
{"type": "link", "href", "label"}, {"type": "files", "files": [{"name", "kind", "held", "href" or None, ...}]},
{"type": "list", "items": ["..."]}, {"type": "copy", "text"} (order 023: drawn with a Copy button).
A view may carry "document" (order 023): what a format and destination tick writes out; the page keeps it and sends
back only its id.
"""

import re

from harvest_db import read

# Order of the buttons: the order of order 019's parts, until Todd says otherwise. The entries after the first four
# are order 018's other actions, not built yet. Labels are order 018's names.
#
# Order 020: every entry carries a group (GROUPS). The cards' buttons are the built entries of the "action" group; the
# steering grid shows every entry of every group, built or not. The entries after the actions are only the ones Todd
# named (order 020), with his words as labels; their cost is not decided (None) where nobody has said. Order 021 built
# the formats and the two destinations Todd named.
GROUPS = ["action", "format", "destination", "search behaviour", "option"]
ACTIONS = [
    {"id": "raw", "label": "Raw message", "group": "action", "paid": False, "built": True},
    {"id": "bundle", "label": "Bundle", "group": "action", "paid": False, "built": True},
    {"id": "original", "label": "Open the original", "group": "action", "paid": False, "built": True},
    {"id": "files", "label": "Files it made", "group": "action", "paid": False, "built": True},
    {"id": "agent_summary", "label": "Summary from agent", "group": "action", "paid": True, "built": True},
    {"id": "timeline", "label": "Timeline", "group": "action", "paid": None, "built": False},
    {"id": "decided", "label": "What was decided", "group": "action", "paid": True, "built": True},
    # Order 023, Todd: "Free from stored". Put together from what is already stored, with no model call.
    {"id": "carry_forward", "label": "Carry it forward", "group": "action", "paid": False, "built": True},
    {"id": "related", "label": "Related chats", "group": "action", "paid": None, "built": False},
    # Order 021, Todd's words: "word, pdf, md into /downloads a directory selected through finder." Writing a file
    # calls no model, so these are free (frontend/export.py).
    {"id": "fmt_docx", "label": "Word (.docx)", "group": "format", "paid": False, "built": True},
    {"id": "fmt_pdf", "label": "PDF", "group": "format", "paid": False, "built": True},
    {"id": "fmt_md", "label": "Markdown", "group": "format", "paid": False, "built": True},
    {"id": "dest_downloads", "label": "Downloads", "group": "destination", "paid": False, "built": True},
    {"id": "dest_folder", "label": "A folder I choose", "group": "destination", "paid": False, "built": True},
    {"id": "dest_email", "label": "Email", "group": "destination", "paid": None, "built": False},
    {"id": "chase_hard", "label": "How hard to chase", "group": "search behaviour", "paid": None, "built": False},
    {"id": "side_threads", "label": "Follow side threads", "group": "search behaviour", "paid": None, "built": False},
    {"id": "remember", "label": "Remember choices", "group": "option", "paid": False, "built": True},
]

# Where a chat opens on its platform, built from the platform's own session id.
ORIGINAL_URL = {"chatgpt": "https://chatgpt.com/c/{id}", "claude": "https://claude.ai/chat/{id}"}
PLATFORM_NAME = {"chatgpt": "ChatGPT", "claude": "Claude", "anthropic": "Claude"}
SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9\-]{7,127}")


def registry() -> list[dict]:
    """The whole list, every group, built or not, as the steering grid reads it."""
    return [dict(a) for a in ACTIONS]


def card_actions() -> list[dict]:
    """The entries a result card draws as buttons: the "action" group (the page shows only the built ones)."""
    return [dict(a) for a in ACTIONS if a.get("group") == "action"]


def _ids(value) -> list[str]:
    if isinstance(value, str):
        value = [value]
    return [str(v) for v in (value or []) if v]


def _error(action: str, text: str) -> dict:
    return {"action": action, "error": text}


def raw(args: dict, conn=None, store_root=None) -> dict:
    ids = _ids(args.get("message_ids"))
    if not ids:
        return {"action": "raw", "title": "Raw message", "blocks": [],
                "notes": ["This result names no matched message (it may have matched on its summary), "
                          "so there is no raw message to show."]}
    d = read.matched_messages(args.get("session_id") or "", ids, conn=conn)
    if d.get("error"):
        return _error("raw", d["error"])
    notes = []
    if d["not_found"]:
        notes.append(f"{len(d['not_found'])} matched message id(s) are not in this session: "
                     + ", ".join(d["not_found"]))
    return {"action": "raw", "title": "Raw message", "session_id": d["session_id"],
            "message_ids": [m["message_id"] for m in d["messages"]],
            "blocks": [{"type": "messages", "messages": d["messages"]}], "notes": notes}


def bundle(args: dict, conn=None, store_root=None) -> dict:
    mode = args.get("mode") or "clean"
    try:
        page = int(args.get("page") or 1)
    except (TypeError, ValueError):
        return _error("bundle", "page must be a number.")
    d = read.bundle(args.get("session_id") or "", _ids(args.get("message_ids")), mode=mode, page=page, conn=conn)
    if d.get("error"):
        return _error("bundle", d["error"])
    blocks = []
    if d["conversations"]:
        blocks.append({"type": "list", "items": [
            f"Conversation {c['conv_id']}: {c['start']} to {c['end']} UTC, {c['messages_shown']} messages"
            for c in d["conversations"]]})
    blocks.append({"type": "text", "text": d["text"]})
    if d["artifacts"]:
        blocks.append({"type": "list", "items": [
            f"{a['kind'] or 'file'} {a['direction']}: {a['name'] or '(no name)'} (message {a['message_id']})"
            for a in d["artifacts"]]})
    return {"action": "bundle", "title": "Bundle", "session_id": d["session_id"], "mode": d["mode"],
            "conversations": [c["conv_id"] for c in d["conversations"]],
            "message_ids": d["message_ids"],
            "blocks": blocks, "notes": [f"Taken from {d['basis']}."] + d["notes"],
            "page": d["page"], "pages": d["pages"],
            "choices": [{"param": "mode", "value": d["mode"], "options": [["clean", "Clean"], ["full", "Full"]]}]}


def original(args: dict, conn=None, store_root=None) -> dict:
    sid = args.get("session_id") or ""
    own = conn is None
    conn = conn or read.connect_ro()
    try:
        s = read.session(conn, sid)
    finally:
        if own:
            conn.close()
    if s is None:
        return _error("original", f"No session {sid}.")
    platform, pid = s["platform"], s["platform_session_id"]
    where = PLATFORM_NAME.get(platform, platform)
    template = ORIGINAL_URL.get(platform)
    kind = s["kind"] or "chat"
    why = (f"a {where} {kind.replace('_', ' ')}" if kind != "chat" else f"{where} sessions" if template is None
           else "this session's id" if not SAFE_ID.fullmatch(pid or "") else None)
    if why:
        return {"action": "original", "title": "Open the original", "session_id": pid, "blocks": [],
                "notes": [f"No link can be built for {why}."]}
    return {"action": "original", "title": "Open the original", "session_id": pid,
            "blocks": [{"type": "link", "href": template.format(id=pid), "label": f"Open in {where}"}],
            "notes": [f"It opens only if the chat still exists in your {where} account."]}


def files(args: dict, conn=None, store_root=None) -> dict:
    d = read.session_files(args.get("session_id") or "", store_root=store_root, conn=conn)
    if d.get("error"):
        return _error("files", d["error"])
    for f in d["files"]:
        # Order 035: a file the export holds only as text downloads from that text.
        f["href"] = f"/api/file/{f['artifact_id']}" if f["held"] or f.get("text") else None
    notes = [] if d["files"] else ["This session has no files."]
    missing = sum(not (f["held"] or f.get("text")) for f in d["files"])
    if missing:
        notes.append(f"{missing} of {len(d['files'])} are not held in the file store.")
    return {"action": "files", "title": "Files it made", "session_id": d["session_id"],
            "blocks": [{"type": "files", "files": d["files"]}] if d["files"] else [], "notes": notes}


def carry_forward(args: dict, conn=None, store_root=None) -> dict:
    """Order 023: a short context pack to paste into a new chat, from what is already stored. No model, no cost."""
    from frontend import card_results
    sid = args.get("session_id") or ""
    try:
        d = card_results.carry_forward(sid, args.get("message_ids"), conn=conn,
                                       stored_results=card_results.stored_results_for(sid))
    except card_results.Refused as e:
        return _error("carry_forward", str(e))
    notes = [("Put together from " + ", ".join(d["from"]) + ", the file names and the ids. ") if d["from"] else ""]
    notes[0] += f"No model call, no cost. {d['chars']:,} characters."
    return {"action": "carry_forward", "title": "Carry it forward", "session_id": d["session_id"],
            "message_ids": d["message_ids"], "blocks": [{"type": "copy", "text": d["text"]}],
            "notes": notes + d["notes"],
            "document": {"heading": "Carry it forward", "stem": "harvest-carry-forward", "text": d["text"],
                         "sources": [], "session_id": d["session_id"], "title": d["title"],
                         "platform": d["platform"], "message_ids": d["message_ids"]}}


HANDLERS = {"raw": raw, "bundle": bundle, "original": original, "files": files, "carry_forward": carry_forward}


def run(action: str, args: dict, conn=None, store_root=None) -> tuple[dict, int]:
    """(view, HTTP status) for one action on one result. Unknown, unbuilt and paid actions are refused here."""
    entry = next((a for a in ACTIONS if a["id"] == action and a.get("group") == "action"), None)
    if entry is None:
        return _error(action, "No such action."), 404
    if not entry["built"]:
        return _error(action, f"{entry['label']} is not built yet."), 404
    if entry["paid"] is not False or action not in HANDLERS:
        return _error(action, f"{entry['label']} costs money and needs your approval first."), 403
    if not (args.get("session_id") or "").strip():
        return _error(action, "Give the session_id of a result."), 400
    view = HANDLERS[action](args, conn=conn, store_root=store_root)
    return view, (400 if view.get("error") else 200)
