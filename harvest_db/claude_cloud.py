"""Read the Claude Code cloud files and the frames artifact list into harvest.db (order 027).

    python -m harvest_db.claude_cloud [ZIP ...] [--db PATH]

Todd: "build a set of instructions to process them and embed them in our harvest.db.  all tables."

The importer (harvest_db.import_claude) calls read() on every new Claude zip, so a fresh export is read whole. This
command reads the same files from a zip that is already imported (the Dec 13 export on the Mac): with no ZIP it takes
every finished Claude import whose layout carries claude_code_cloud or frames and opens its zip where it was imported
from; a ZIP given must be one already imported (same bytes). Rows land under that import. Insert-only and repeatable:
a second run adds nothing.

- claude_code_cloud/**/channel_session_transcripts.json: one session per session_id, kind code_session. A turn split
  into parts is joined in order; a block marked continues_previous_block (or _item) is joined onto the one before.
  The user side of these transcripts is what the channel harness fed the session (wake notes, relays, tool results),
  not Todd typing: it is stored with role system (channel context) or tool, never as his words.
- claude_code_cloud/**/messages.json: channel messages. The timeline of a channel is one session (kind channel); the
  replies under one thread root are another (kind channel_thread). A message by an account is role user; by an agent
  or a routine (or relayed from one) role assistant; with no author, role system.
- Every other cloud file (channels, memberships, groups, agents, routines, routine runs, memory files, project files,
  and any new one) is kept whole as side records.
- frames artifacts/artifacts.json: each entry is a side record (artifact_listing), and an artifacts row when the
  artifact is not there yet (an artifact.json folder already made it: never a second row).
"""

import argparse
import hashlib
import sys
import zipfile
from collections import Counter
from pathlib import Path, PurePosixPath

from harvest_db import artifact_refs, db
from harvest_db.import_zip import _iso, _num, file_sha256

PLATFORM = "claude"
KINDS = ("code_session", "channel", "channel_thread")   # session kinds these files make (reconcile reads them)
TRANSCRIPTS = "channel_session_transcripts.json"
MESSAGES = "messages.json"
ARTIFACT_LIST = "artifacts/artifacts.json"

TURN_KEYS = {"session_id", "created_at", "role", "content", "part", "parts"}
BLOCK_KEYS = {"type", "text", "tool_use_id", "name", "input", "content", "is_error", "continues_previous_block",
              "continues_previous_item", "id", "thinking"}
MESSAGE_KEYS = {"message_id", "channel_id", "thread_root_message_id", "in_reply_to_message_id", "in_timeline",
                "author_account_uuid", "author_agent_id", "author_routine_id", "relayed_from_routine_id",
                "body_format", "text", "notice", "created_at", "edited_at", "resolved_at", "attachments", "mentions",
                "reactions"}
ARTIFACT_KEYS = {"id", "link", "title", "type", "kind", "description", "created_at", "updated_at", "last_used_on",
                 "visibility", "owner_account"}

# file name -> (record_type, the id fields to try in order; a record with none gets a stable hash id)
SIDE = {
    "channels.json": ("channel", [("channel_id",)]),
    "memberships.json": ("channel_membership", [("membership_id",), ("channel_id", "account_uuid"),
                                                ("channel_id", "agent_id")]),
    "channel_groups.json": ("channel_group", [("group_id",), ("channel_group_id",)]),
    "channels_in_groups.json": ("channel_in_group", [("group_id", "channel_id"), ("channel_group_id", "channel_id")]),
    "agents.json": ("agent", [("agent_id",)]),
    "routines.json": ("routine", [("routine_id",)]),
    "routine_runs.json": ("routine_run", [("session_id",)]),
    "channel_memory_files.json": ("channel_memory_file", [("channel", "path"), ("channel_id", "path")]),
    "project_files.json": ("project_file", [("project_id", "path")]),
}


# --- which members are ours ----------------------------------------------------------------

def is_cloud(name: str) -> bool:
    return name.split("/", 1)[0] == "claude_code_cloud" and name.endswith(".json")


def role_of(name: str):
    """(role, parsed_into) for a member this module reads, else None."""
    if name == ARTIFACT_LIST:
        return "side_file", "artifacts,side_records"
    if not is_cloud(name):
        return None
    base = PurePosixPath(name).name
    if base in (TRANSCRIPTS, MESSAGES):
        return "conversations", "sessions,messages"
    return "side_file", "side_records"


def _items(data):
    if isinstance(data, dict):
        for k in ("claude_code_cloud", "artifacts"):
            if k in data:
                data = data[k]
                break
    return data if isinstance(data, list) else [data]


def _h(*parts) -> str:
    return "h:" + hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()[:32]


def _idstr(v):
    if isinstance(v, dict):
        for k in ("channel_id", "id", "uuid"):
            if isinstance(v.get(k), str) and v[k]:
                return v[k]
        return None
    return v if isinstance(v, (str, int)) and not isinstance(v, bool) and str(v) else None


def _rid(item, fields_list, name, i):
    if isinstance(item, dict):
        for fields in fields_list:
            vals = [_idstr(item.get(f)) for f in fields]
            if all(v is not None for v in vals):
                return ":".join(str(v) for v in vals)
    return f"{name}#{i}:" + db.sha256_text(db.dumps(item))[:16]


# --- reading -------------------------------------------------------------------------------

def read(imp) -> Counter:
    """Read every cloud member and the artifact list that IMP's zip holds. IMP is a ClaudeImporter with its zip open
    (z, members, import_id). Returns what was added."""
    before = Counter(imp.counts)
    names = sorted(n for n in imp.members if role_of(n))
    for name in names:   # transcripts first, so a routine run can name its session
        if PurePosixPath(name).name == TRANSCRIPTS:
            _transcripts(imp, name)
    channels = {}
    for name in names:   # then the side files: channel names title the channel sessions
        base = PurePosixPath(name).name
        if name == ARTIFACT_LIST or base in (TRANSCRIPTS, MESSAGES):
            continue
        data = imp._json(name)
        if data is None:
            continue
        rtype, fields = SIDE.get(base, ("cloud:" + PurePosixPath(name).stem, [("id",)]))
        if base not in SIDE:
            imp.find(name, "new_file", "kept whole as side records", "info")
        for i, item in enumerate(_items(data)):
            skey = None
            if rtype == "routine_run" and isinstance(item, dict) and isinstance(item.get("session_id"), str):
                skey = _session_key(imp, item["session_id"])
            _side(imp, rtype, _rid(item, fields, name, i), item, skey)
            if rtype == "channel" and isinstance(item, dict) and item.get("channel_id"):
                content = item.get("content") if isinstance(item.get("content"), dict) else {}
                channels[item["channel_id"]] = content.get("name")
    for name in names:
        if PurePosixPath(name).name == MESSAGES:
            _channel_messages(imp, name, channels)
        elif name == ARTIFACT_LIST:
            _artifact_list(imp, name)
    return Counter({k: v - before.get(k, 0) for k, v in imp.counts.items() if v - before.get(k, 0)})


def _session_key(imp, sid):
    r = imp.conn.execute("SELECT session_key FROM sessions WHERE platform=? AND platform_session_id=?",
                         (PLATFORM, sid)).fetchone()
    return r[0] if r else None


def _side(imp, rtype, rid, item, skey=None):
    if isinstance(item, dict):
        for k in ("updated_at", "created_at"):
            imp._seen_time(item.get(k))
    raw_js = db.dumps(item)
    sha = db.sha256_text(raw_js)
    row = imp.conn.execute("SELECT raw_sha256 FROM side_records WHERE platform=? AND record_type=? AND record_id=?",
                           (PLATFORM, rtype, rid)).fetchone()
    if row:
        imp._keep("side_records", f"{PLATFORM}:{rtype}:{rid}", raw_js, sha, row[0])
    else:
        imp.conn.execute("INSERT INTO side_records VALUES (?,?,?,?,?,?,?,?)",
                         (PLATFORM, rtype, rid, skey, raw_js, sha, 0, imp.import_id))
        imp.counts[f"{rtype}_new"] += 1


def _message(imp, skey, sid, mid, parent, seq, role, channel, ctype, created, text, parts, raw):
    raw_js = db.dumps(raw)
    sha = db.sha256_text(raw_js)
    row = imp.conn.execute("SELECT message_key, raw_sha256 FROM messages WHERE session_key=? AND "
                           "platform_message_id=?", (skey, mid)).fetchone()
    if row:
        imp._keep("messages", f"{PLATFORM}:{sid}:{mid}", raw_js, sha, row["raw_sha256"])
        imp._hold_message(row["message_key"])
        return row["message_key"]
    cur = imp.conn.execute(
        "INSERT INTO messages (session_key, platform_message_id, parent_platform_id, seq, on_main_path, role, "
        "channel, content_type, created_at, created_epoch, model, text, chars, is_voice, n_parts, raw_json, "
        "raw_sha256, first_import_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (skey, mid, parent, seq, 1, role, channel, ctype, _iso(created), _num(created), None, text,
         len(text), 0, len(parts), raw_js, sha, imp.import_id))
    mkey = cur.lastrowid
    imp.held.add(("messages", mkey))
    imp.counts["messages_new"] += 1
    for i, (kind, txt, ptr, pmeta) in enumerate(parts):
        imp.conn.execute("INSERT INTO message_parts VALUES (?,?,?,?,?,?)",
                         (mkey, i, kind, txt, ptr, db.dumps(pmeta) if pmeta else None))
    return mkey


def _new_session(imp, sid, kind, title, times, raw):
    times = [t for t in times if _num(t) is not None]
    first = min(times, key=_num) if times else None
    last = max(times, key=_num) if times else None
    return imp._session(sid, kind, title, _num(first), _num(last), _iso(first), _iso(last), None,
                        None, None, None, None, None, raw)


# --- transcripts ---------------------------------------------------------------------------

def _joined(prev: dict, cur: dict) -> dict:
    """Join a block marked as continuing onto the block before it."""
    out = dict(prev)
    for k in ("text", "thinking", "content", "input"):
        a, b = prev.get(k), cur.get(k)
        if b is None:
            continue
        if isinstance(a, str) and isinstance(b, str):
            out[k] = a + b
        elif isinstance(a, list) and isinstance(b, list):
            if cur.get("continues_previous_item") and a and b and isinstance(a[-1], dict) and isinstance(b[0], dict):
                out[k] = a[:-1] + [_joined(a[-1], b[0])] + b[1:]
            else:
                out[k] = a + b
        elif a is None:
            out[k] = b
    return out


def _blocks(content) -> list:
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    return [b for b in content] if isinstance(content, list) else []


def turns(records: list) -> tuple[list[dict], list[str]]:
    """Join records split into parts. Returns turns ({session_id, created_at, role, blocks, raw}) in file order, and
    the problems seen (a part with no part before it)."""
    out, problems = [], []
    for r in records:
        if not isinstance(r, dict):
            problems.append("record is not an object")
            continue
        part, parts = r.get("part"), r.get("parts")
        prev = out[-1] if out else None
        cont = (isinstance(part, int) and part > 1 and prev is not None and prev["session_id"] == r.get("session_id")
                and prev["role"] == r.get("role") and prev["created_at"] == r.get("created_at")
                and prev["last_part"] == part - 1)
        if isinstance(part, int) and part > 1 and not cont:
            problems.append("part with no part before it")
        if cont:
            for b in _blocks(r.get("content")):
                if isinstance(b, dict) and (b.get("continues_previous_block") or b.get("continues_previous_item")) \
                        and prev["blocks"] and isinstance(prev["blocks"][-1], dict):
                    prev["blocks"][-1] = _joined(prev["blocks"][-1], b)
                else:
                    prev["blocks"].append(b)
            prev["last_part"] = part
            prev["raw"].append(r)
            continue
        out.append({"session_id": r.get("session_id"), "created_at": r.get("created_at"), "role": r.get("role"),
                    "blocks": _blocks(r.get("content")), "raw": [r], "last_part": part if isinstance(part, int) else 1,
                    "parts": parts})
    return out, problems


def _transcripts(imp, name):
    data = imp._json(name)
    if data is None:
        return
    records = _items(data)
    for r in records:
        if isinstance(r, dict):
            for k in r:
                if k not in TURN_KEYS:
                    imp.find("CC_TURN." + k, "new_key", k)
            for b in _blocks(r.get("content")):
                for k in (b if isinstance(b, dict) else {}):
                    if k not in BLOCK_KEYS:
                        imp.find("CC_TURN.content[]." + k, "new_key", k)
    ts, problems = turns(records)
    for p in problems:
        imp.find(name, "type_change" if "object" in p else "missing_required", p, "warn")
    by_session: dict[str, list] = {}
    for t in ts:
        if not isinstance(t["session_id"], str) or not t["session_id"]:
            imp.find("CC_TURN.session_id", "missing_required", "", "warn")
            continue
        by_session.setdefault(t["session_id"], []).append(t)
    n_msgs = 0
    for sid, tlist in by_session.items():
        order = sorted(range(len(tlist)), key=lambda i: (_num(tlist[i]["created_at"]) or 0.0, i))
        tlist = [tlist[i] for i in order]
        built, title = [], None
        seen = Counter()
        for t in tlist:
            blocks = [{**b, "id": b.get("id") or b.get("tool_use_id")} if isinstance(b, dict) else b
                      for b in t["blocks"]]
            text = "\n\n".join(b["text"] for b in blocks if isinstance(b, dict) and b.get("type") == "text"
                                 and isinstance(b.get("text"), str) and b["text"])
            parts, channel = imp._parts(blocks, text)
            role = t["role"] if t["role"] in ("user", "assistant") else (t["role"] or "")
            if t["role"] not in ("user", "assistant"):
                imp.find("CC_TURN.role", "new_enum", t["role"], "warn")
            if role == "user":   # the harness's input to the session, not Todd typing
                kinds = {p[0] for p in parts}
                role, channel = ("tool", "tool") if kinds and kinds <= {"tool_result"} else ("system", "context")
            if title is None and role == "assistant" and channel == "said" and text.strip():
                title = text.strip().splitlines()[0][:80]
            key = (t["created_at"], t["role"])
            mid = _h(sid, t["created_at"], t["role"], seen[key])
            seen[key] += 1
            raw = t["raw"][0] if len(t["raw"]) == 1 else {"$harvest_parts": t["raw"]}
            built.append((mid, role, channel, t["created_at"], text, parts, raw))
        skey = _new_session(imp, sid, "code_session", title or "Claude Code session",
                            [t["created_at"] for t in tlist], {"session_id": sid})
        prev = None
        for seq, (mid, role, channel, created, text, parts, raw) in enumerate(built):
            _message(imp, skey, sid, mid, prev, seq, role, channel, "cc_transcript", created, text, parts, raw)
            prev = mid
            n_msgs += 1
    print(f"  {name}: {len(by_session):,} sessions, {n_msgs:,} turns ({len(records):,} records)")


# --- channel messages ----------------------------------------------------------------------

def author_of(m: dict) -> tuple[str, str]:
    """(role, author kind) for a channel message. Only an account's own message is role user."""
    if m.get("author_agent_id") or m.get("author_routine_id") or m.get("relayed_from_routine_id"):
        kind = "agent" if m.get("author_agent_id") else "routine"
        return "assistant", kind
    if m.get("author_account_uuid"):
        return "user", "account"
    return "system", "none"


def _channel_messages(imp, name, channels):
    data = imp._json(name)
    if data is None:
        return
    msgs = [m for m in _items(data) if isinstance(m, dict)]
    for m in msgs:
        for k in m:
            if k not in MESSAGE_KEYS:
                imp.find("CH_MSG." + k, "new_key", k)
    by_id = {m.get("message_id"): m for m in msgs if m.get("message_id")}
    groups: dict[tuple, list] = {}
    for i, m in enumerate(msgs):
        if not m.get("message_id") or not m.get("channel_id"):
            imp.find("CH_MSG.message_id" if not m.get("message_id") else "CH_MSG.channel_id", "missing_required",
                     "", "warn")
            continue
        root = m.get("thread_root_message_id")
        timeline = m.get("in_timeline")
        if timeline is None:
            timeline = not root or root == m["message_id"]
        key = ("channel", m["channel_id"]) if timeline else ("channel_thread", root)
        groups.setdefault(key, []).append((i, m))
    n_msgs = 0
    for (kind, ref), items in groups.items():
        items.sort(key=lambda im: (_num(im[1].get("created_at")) or 0.0, im[0]))
        cid = items[0][1]["channel_id"]
        cname = channels.get(cid)
        if kind == "channel":
            sid, title = f"channel:{cid}", cname or f"Channel {cid}"
            raw = {"channel_id": cid}
        else:
            sid = f"thread:{ref}"
            root_text = ((by_id.get(ref) or {}).get("text") or "").strip()
            title = (f"{cname}: " if cname else "") + (root_text.splitlines()[0][:60] if root_text else "thread")
            raw = {"channel_id": cid, "thread_root_message_id": ref}
        skey = _new_session(imp, sid, kind, title, [m.get("created_at") for _, m in items], raw)
        for seq, (_, m) in enumerate(items):
            role, author = author_of(m)
            text = m.get("text") if isinstance(m.get("text"), str) else ""
            meta = {"author": author}
            for k in ("author_agent_id", "author_routine_id", "relayed_from_routine_id"):
                if m.get(k):
                    meta[k] = m[k]
            parts = [("text", text, None, meta)]
            if isinstance(m.get("notice"), str) and m["notice"]:
                parts.append(("context", m["notice"], None, {"field": "notice"}))
            elif m.get("notice"):
                parts.append(("context", None, None, {"field": "notice"}))
            channel = "said" if text else "context"
            parent = m.get("in_reply_to_message_id") or (m.get("thread_root_message_id")
                                                         if m.get("thread_root_message_id") != m["message_id"] else None)
            _message(imp, skey, sid, m["message_id"], parent, seq, role, channel,
                     m.get("body_format") or "channel_message", m.get("created_at"), text, parts, m)
            n_msgs += 1
    print(f"  {name}: {len(groups):,} sessions, {n_msgs:,} messages")


# --- the frames artifact list --------------------------------------------------------------

def _artifact_list(imp, name):
    data = imp._json(name)
    if data is None:
        return
    items = _items(data)
    n = 0
    for i, a in enumerate(items):
        if not isinstance(a, dict) or not a.get("id"):
            imp.find(name, "missing_required", "artifact id", "warn")
            continue
        for k in a:
            if k not in ARTIFACT_KEYS and not k.endswith("_count") and not k.endswith("_views"):
                imp.find("ARTIFACT_LIST." + k, "new_key", k)
        _side(imp, "artifact_listing", str(a["id"]), a)
        k = a.get("kind") if isinstance(a.get("kind"), str) else a.get("type")
        kind = artifact_refs.kind_of(f"x.{k}" if isinstance(k, str) else None, None, "web")
        imp._artifact(str(a["id"]), kind, "claude_artifact", name=a.get("title"), name_source="export",
                      status="missing", created_at=_iso(a.get("created_at")))
        n += 1
    print(f"  {name}: {n:,} artifacts listed")


# --- the command: read from a zip already imported -----------------------------------------

def run_import(conn, row, zpath: Path) -> Counter:
    from harvest_db.import_claude import ClaudeImporter
    imp = ClaudeImporter(conn, zpath)
    imp.import_id = row["import_id"]
    with zipfile.ZipFile(zpath) as z:
        imp.z = z
        infos = [i for i in z.infolist() if not i.is_dir()]
        imp.pre = imp.prefix_of([i.filename for i in infos])
        imp.members = {i.filename[len(imp.pre):]: i for i in infos}
        imp.member_sha = dict(conn.execute("SELECT member_path, sha256 FROM export_members WHERE import_id=? AND "
                                           "sha256 IS NOT NULL", (imp.import_id,)).fetchall())
        added = read(imp)
    for name in imp.members:
        r = role_of(name)
        if r:   # what was done with the member, now that it is read
            conn.execute("UPDATE export_members SET role=?, parsed_into=? WHERE import_id=? AND member_path=?",
                         (r[0], r[1], imp.import_id, name))
    for (path, finding, detail, severity), n in imp.findings.items():
        conn.execute("INSERT OR IGNORE INTO shape_findings VALUES (?,?,?,?,?,?)",
                     (imp.import_id, path, finding, detail, n, severity))
    imp._write_held()
    if imp.newest is not None and not row["export_stamp"]:
        # order 033: a zip imported before order 027 read its files has no export date; the newest time read now
        # gives it one, so reconcile orders it where it belongs
        conn.execute("UPDATE imports SET export_stamp=? WHERE import_id=? AND (export_stamp IS NULL OR "
                     "export_stamp = '')", (_iso(imp.newest), imp.import_id))
    db.rebuild_titles(conn)
    conn.commit()
    return added


def targets(conn, zips: list[str]) -> list[tuple]:
    out = []
    if zips:
        for z in zips:
            p = Path(z).expanduser()
            row = conn.execute("SELECT * FROM imports WHERE source_sha256=? AND status='done'",
                               (file_sha256(p),)).fetchone()
            if row is None:
                raise SystemExit(f"stop: {p.name} is not imported yet (python -m harvest_db.import_zip {p})")
            out.append((row, p))
        return out
    for row in conn.execute("SELECT * FROM imports WHERE platform='claude' AND status='done' AND "
                            "(layout LIKE '%claude_code_cloud%' OR layout LIKE '%frames%') ORDER BY import_id"):
        p = Path(row["source_path"]).expanduser()
        if not p.exists():
            raise SystemExit(f"stop: import {row['import_id']}'s zip is not at {p}; give its path as ZIP")
        out.append((row, p))
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m harvest_db.claude_cloud", description=__doc__.split("\n")[0])
    ap.add_argument("zip", nargs="*", help="claude_code_cloud or frames zip(s) already imported (default: every "
                    "imported one, from where it was imported)")
    ap.add_argument("--db", help="harvest.db (default ~/HarvestLibrary/harvest.db, or HARVEST_DB)")
    a = ap.parse_args(argv)
    from harvest_db import reconcile
    conn = db.connect(db.db_path(a.db))
    try:
        todo = targets(conn, a.zip)
        if not todo:
            print("no imported claude_code_cloud or frames zip")
            return 0
        for row, p in todo:
            print(f"reading {p} (import {row['import_id']})")
            added = run_import(conn, row, p)
            print("  added: " + (", ".join(f"{k} {v:,}" for k, v in sorted(added.items())) or "nothing"))
        print("reconcile:")
        reconcile.reconcile(conn)
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
