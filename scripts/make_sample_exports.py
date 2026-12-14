"""Write fake ChatGPT and Claude export files, for trying Sweep and the refresh script.

    python scripts/make_sample_exports.py              # fills ./sample_inbox
    python scripts/make_sample_exports.py --out /tmp/inbox

The files have the same shapes as real exports (ChatGPT's conversations.json
with its "mapping" tree, Claude's with "chat_messages"), zipped the way the
sites send them. Against the sample threads they contain a mix of:

  * conversations already archived (the sample threads themselves)
  * a thread that grew (an archived conversation with a new message)
  * brand-new conversations, in two accounts ("main" and "work")
  * an empty conversation (no messages), which the importer skips and the map keeps

Each object carries the fields real exports carry beside the text (ChatGPT's author, status,
metadata and session flags; Claude's content blocks, files, attachments and parent links),
with invented values, so tests can prove the map keeps every field.

Order 007: --second also writes a first and a second download of the same invented sessions, as a ChatGPT zip and a
Claude zip each (see build_downloads), to rehearse taking in a newer download. Every message and title in them holds the
marker string MARKER, so tests can prove none of it reaches the screen or a file.

All invented. Nothing here is Todd's real history.
"""

import argparse
import datetime
import json
import sys
import uuid
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.sample_threads import THREADS
from scripts.sample_threads_extra import EXTRA_THREADS

DEFAULT_OUT = ROOT / "sample_inbox"
# The old importer's platform and account names, which the sample threads use (order 017: kept here when the old
# importer mirror and the sample archive builder were retired).
CHATGPT = "chatgpt"
CLAUDE = "anthropic"
DEFAULT_ACCOUNT = "main"


def epoch(ts_iso: str) -> float:
    return datetime.datetime.fromisoformat(ts_iso).timestamp()


def all_threads():
    """(title, platform, msgs, account) for every invented sample thread."""
    for item in THREADS + EXTRA_THREADS:
        title, platform, msgs = item[:3]
        yield title, platform, msgs, (item[3] if len(item) > 3 else DEFAULT_ACCOUNT)

# Invented conversations that are NOT in the sample archive.
NEW_THREADS = [
    ("Woodstove chimney sweep schedule", CLAUDE, [
        ("2026-11-10T16:00:00+00:00", "user",
         "How often should a woodstove chimney be swept if we burn about three cords a winter?"),
        ("2026-11-10T16:00:30+00:00", "assistant",
         "At three cords a season, plan on a sweep every fall and an inspection mid-winter for "
         "creosote buildup, especially if the wood isn't fully seasoned."),
    ]),
    ("Garage shelving layout", CLAUDE, [
        ("2026-11-12T19:20:00+00:00", "user",
         "Sketch a garage shelving layout: two walls, bikes on hooks, camping gear in labeled bins."),
        ("2026-11-12T19:20:40+00:00", "assistant",
         "Put the bins on the back wall at eye level, heaviest on the bottom shelf, and the bike hooks "
         "on the side wall staggered high and low so handlebars don't clash."),
    ]),
]
WORK_THREADS = [
    ("Quarterly volunteer roster", CHATGPT, [
        ("2026-11-14T14:00:00+00:00", "user",
         "Draft a volunteer roster for the trail crew: four Saturdays, six people, nobody twice in a row."),
        ("2026-11-14T14:00:25+00:00", "assistant",
         "Here's a rotation that keeps everyone to two Saturdays with a gap between them."),
    ]),
]
GROWN_TITLE = "Salmon spice rub"
GROWN_EXTRA = ("2026-11-15T23:00:00+00:00", "user",
               "Made it again with smoked paprika instead of sweet. Better. Keep that version.")


def _stable_uuid(*parts) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "harvest-sample|" + "|".join(parts)))


def chatgpt_conversation(title: str, msgs: list) -> dict:
    """One ChatGPT conversation: a "mapping" tree of nodes, parent -> children."""
    first_ts = msgs[0][0] if msgs else ""
    cid = _stable_uuid("chatgpt", title, first_ts)
    mapping = {"root": {"id": "root", "message": None, "parent": None, "children": []}}
    parent = "root"
    for i, (ts, role, text) in enumerate(msgs):
        nid = _stable_uuid("chatgpt", title, first_ts, str(i))
        mapping[nid] = {"id": nid, "parent": parent, "children": [], "message": {
            "id": nid, "author": {"role": role, "name": None, "metadata": {}},
            "create_time": epoch(ts), "update_time": None,
            "content": {"content_type": "text", "parts": [text]},
            "status": "finished_successfully", "end_turn": True if role == "assistant" else None,
            "weight": 1.0, "recipient": "all", "channel": None,
            "metadata": ({"model_slug": "gpt-4o", "default_model_slug": "gpt-4o",
                          "finish_details": {"type": "stop", "stop_tokens": [200002]},
                          "request_id": _stable_uuid("req", nid), "timestamp_": "absolute"}
                         if role == "assistant" else {"serialization_metadata": {"custom_symbol_offsets": []},
                                                       "selected_github_repos": []})}}
        mapping[parent]["children"].append(nid)
        parent = nid
    first = epoch(msgs[0][0]) if msgs else 0
    # The session-level fields a real export carries beside the mapping (invented values).
    return {"id": cid, "conversation_id": cid, "title": title, "create_time": first,
            "update_time": epoch(msgs[-1][0]) if msgs else 0, "mapping": mapping,
            "moderation_results": [], "current_node": parent, "plugin_ids": None,
            "gizmo_id": None, "gizmo_type": None, "is_archived": False, "is_starred": None,
            "safe_urls": [], "blocked_urls": [], "default_model_slug": "gpt-4o",
            "conversation_origin": None, "voice": None, "async_status": None,
            "disabled_tool_ids": [], "is_do_not_remember": False, "memory_scope": "global_enabled",
            "sugar_item_id": None}


def _claude_ts(ts: str) -> str:
    d = datetime.datetime.fromisoformat(ts).astimezone(datetime.timezone.utc)
    return d.strftime("%Y-%m-%dT%H:%M:%S.000000Z")


def claude_conversation(title: str, msgs: list) -> dict:
    first_ts = msgs[0][0] if msgs else ""
    ids = [_stable_uuid("claude", title, first_ts, str(i)) for i in range(len(msgs))]
    root = "00000000-0000-4000-8000-000000000000"
    return {"uuid": _stable_uuid("claude", title, first_ts), "name": title, "summary": "",
            "created_at": _claude_ts(msgs[0][0]) if msgs else "2026-11-01T00:00:00.000000Z",
            "updated_at": _claude_ts(msgs[-1][0]) if msgs else "2026-11-01T00:00:00.000000Z",
            "account": {"uuid": _stable_uuid("claude-account")},
            "chat_messages": [{
                "uuid": ids[i], "text": text,
                "content": [{"start_timestamp": _claude_ts(ts), "stop_timestamp": _claude_ts(ts),
                             "type": "text", "text": text, "citations": []}],
                "sender": "human" if role == "user" else role,
                "created_at": _claude_ts(ts), "updated_at": _claude_ts(ts),
                "attachments": [], "files": [],
                "parent_message_uuid": ids[i - 1] if i else root}
                for i, (ts, role, text) in enumerate(msgs)]}


def write_zip(path: Path, members: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zf.writestr(name, data if isinstance(data, str) else json.dumps(data))
    return path


def build_inbox(out: Path = DEFAULT_OUT) -> dict:
    """Write the sample exports. Returns {name: path}."""
    sample = [t for t in all_threads() if t[3] == DEFAULT_ACCOUNT]
    gpt = [chatgpt_conversation(t, m) for t, p, m, _a in sample if p == CHATGPT]
    claude = []
    for t, p, m, _a in sample:
        if p != CLAUDE:
            continue
        claude.append(claude_conversation(t, m + [GROWN_EXTRA] if t == GROWN_TITLE else m))
    claude += [claude_conversation(t, m) for t, _p, m in NEW_THREADS]
    claude.append({"uuid": _stable_uuid("claude", "empty"), "name": "Untitled",
                   "created_at": "2026-11-16T00:00:00.000000Z", "chat_messages": []})
    files = {
        # A ChatGPT zip holds more than conversations; Sweep reads only conversations.json.
        "chatgpt": write_zip(out / "chatgpt-export-2026-11-20.zip", {
            "conversations.json": gpt, "user.json": {"id": "user-sample"},
            "chat.html": "<html>sample</html>"}),
        "claude": write_zip(out / "claude-export-2026-11-20.zip", {
            "conversations.json": claude, "users.json": [{"uuid": "u-sample"}], "projects.json": []}),
        "work": out / "work" / "conversations.json",
    }
    files["work"].parent.mkdir(parents=True, exist_ok=True)
    files["work"].write_text(json.dumps([chatgpt_conversation(t, m) for t, _p, m in WORK_THREADS]))
    return files


# --- order 007: a first and a second download ------------------------------------------------------------------

MARKER = "ZEBRAMARKER"      # the same marker as tests/catalog_samples.MARKER
FIRST_DAY = 1_700_000_000.0  # ChatGPT times are epoch seconds; Claude's are ISO strings made from the same numbers


def _iso(t: float) -> str:
    return datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000000Z")


def _gpt_node(sid: str, nid: str, parent: str, role: str, t: float, text: str) -> dict:
    return {"id": nid, "parent": parent, "children": [], "message": {
        "id": nid, "author": {"role": role, "name": None, "metadata": {}}, "create_time": t, "update_time": None,
        "content": {"content_type": "text", "parts": [text]}, "status": "finished_successfully",
        "end_turn": True if role == "assistant" else None, "weight": 1.0, "recipient": "all", "channel": None,
        "metadata": {}}}


def _gpt_session(sid: str, title: str, turns: list, current: str, update_time: float | None = None) -> dict:
    """turns: (node id, parent id, role, time, text), parents before children."""
    mapping = {"root": {"id": "root", "message": None, "parent": None, "children": []}}
    for nid, parent, role, t, text in turns:
        mapping[nid] = _gpt_node(sid, nid, parent, role, t, text)
        mapping[parent]["children"].append(nid)
    times = [t[3] for t in turns] or [FIRST_DAY]
    return {"id": sid, "conversation_id": sid, "title": title, "create_time": min(times),
            "update_time": update_time if update_time is not None else max(times), "mapping": mapping,
            "current_node": current, "conversation_template_id": None, "is_archived": False,
            "default_model_slug": "gpt-4o"}


def _chain(sid: str, start: float, texts: list[str], parent: str = "root", first: int = 1) -> list:
    """A straight run of user / assistant turns, node ids <sid>-<n>."""
    out = []
    for i, text in enumerate(texts):
        n = first + i
        out.append((f"{sid}-{n}", parent, "user" if n % 2 else "assistant", start + 60 * n, text))
        parent = f"{sid}-{n}"
    return out


def _claude_session(sid: str, name: str, start: float, texts: list[str], updated: float | None = None,
                    summary: str = "") -> dict:
    msgs, parent = [], "00000000-0000-4000-8000-000000000000"
    for i, text in enumerate(texts, 1):
        t = _iso(start + 60 * i)
        mid = f"{sid}-m{i}"
        msgs.append({"uuid": mid, "text": text, "sender": "human" if i % 2 else "assistant",
                     "content": [{"type": "text", "text": text, "citations": [], "start_timestamp": t}],
                     "created_at": t, "updated_at": t, "attachments": [], "files": [],
                     "parent_message_uuid": parent})
        parent = mid
    last = start + 60 * len(texts) if texts else start
    return {"uuid": sid, "name": name, "summary": summary, "created_at": _iso(start),
            "updated_at": _iso(updated if updated is not None else last), "account": {"uuid": "sample-account"},
            "chat_messages": msgs}


def _says(topic: str, n: int) -> list[str]:
    return [f"{MARKER} {topic}, turn {i}" for i in range(1, n + 1)]


def download_sessions(which: str) -> dict:
    """{"chatgpt": [...], "claude": [...]} for the "first" or the "second" download.

    The second differs from the first in exactly these ways:
      2 new        g-new (ChatGPT) and c-new (Claude)
      2 grown      g-branch: new messages on a new branch from its second turn, so its current node moves and two
                   of its old messages leave the main path; c-grown: one message added at its end
      1 changed    g-edit: one message's text differs, same ids
      1 renamed    g-rename: only its title differs
      1 update     g-touch: only its update time differs
      1 removed    g-gone: not in the second download
      1 gained     c-empty: no messages in the first, two in the second
    g-same and c-same are the same in both."""
    second = which == "second"
    t = FIRST_DAY
    gpt = [
        _gpt_session("g-same", f"{MARKER} shed roof pitch", _chain("g-same", t, _says("roof pitch", 4)), "g-same-4"),
        _gpt_session("g-rename", f"{MARKER} {'compost bins, two bays' if second else 'compost bins'}",
                     _chain("g-rename", t + 1000, _says("compost", 2)), "g-rename-2"),
        _gpt_session("g-touch", f"{MARKER} fence posts", _chain("g-touch", t + 2000, _says("fence posts", 2)),
                     "g-touch-2", update_time=(t + 2000 + 9000) if second else None),
        _gpt_session("g-edit", f"{MARKER} canning tomatoes",
                     _chain("g-edit", t + 3000, _says("canning", 3)[:2]
                            + [f"{MARKER} canning, turn 3{', with the corrected time' if second else ''}"]),
                     "g-edit-3"),
    ]
    branch = _chain("g-branch", t + 4000, _says("chainsaw chain", 4))
    if second:
        branch += [("g-branch-b3", "g-branch-2", "user", t + 4000 + 900, f"{MARKER} chainsaw, asked another way"),
                   ("g-branch-b4", "g-branch-b3", "assistant", t + 4000 + 960, f"{MARKER} chainsaw, other answer"),
                   ("g-branch-b5", "g-branch-b4", "user", t + 4000 + 1020, f"{MARKER} chainsaw, follow-up")]
    gpt.append(_gpt_session("g-branch", f"{MARKER} chainsaw chain", branch,
                            "g-branch-b5" if second else "g-branch-4"))
    if not second:
        gpt.append(_gpt_session("g-gone", f"{MARKER} old seed order", _chain("g-gone", t + 5000, _says("seeds", 2)),
                                "g-gone-2"))
    else:
        gpt.append(_gpt_session("g-new", f"{MARKER} snow tire swap", _chain("g-new", t + 90_000, _says("snow tires", 2)),
                                "g-new-2"))
    claude = [
        _claude_session("c-same", f"{MARKER} cabin wiring", t + 6000, _says("wiring", 4)),
        _claude_session("c-grown", f"{MARKER} well pump", t + 7000, _says("well pump", 5 if second else 4)),
        _claude_session("c-empty", f"{MARKER} untitled", t + 8000, _says("dock repair", 2) if second else []),
    ]
    if second:
        claude.append(_claude_session("c-new", f"{MARKER} ice fishing gear", t + 95_000, _says("ice fishing", 2)))
    return {"chatgpt": gpt, "claude": claude}


def build_downloads(out: Path = DEFAULT_OUT) -> dict:
    """Write out/downloads/{first,second}/{chatgpt,claude}-export.zip. Returns {which: {kind: zip path}}."""
    files = {}
    for which in ("first", "second"):
        got = download_sessions(which)
        base = Path(out) / "downloads" / which
        files[which] = {
            "chatgpt": write_zip(base / "chatgpt-export.zip", {
                "conversations-000.json": got["chatgpt"], "user.json": {"id": "user-sample"},
                "chat.html": "<html>sample</html>"}),
            "claude": write_zip(base / "claude-export.zip", {
                "conversations.json": got["claude"], "users.json": [{"uuid": "u-sample"}], "projects.json": []}),
        }
    return files


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--second", action="store_true",
                    help="also write a first and a second download of the same sessions (order 007)")
    args = ap.parse_args()
    for name, path in build_inbox(args.out).items():
        print(f"{name:8} {path}")
    if args.second:
        for which, kinds in build_downloads(args.out).items():
            for kind, path in kinds.items():
                print(f"{which} {kind:8} {path}")
