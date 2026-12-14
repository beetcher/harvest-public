"""Import a Claude export zip into the library's harvest.db (order 012). Called by `python -m harvest_db.import_zip`.

A Claude export is six zips, one per category: conversations, projects, memories, frames (artifacts/), light_metadata
(users, login history) and claude_code_cloud (Claude Code transcripts, channels, routines; read by
harvest_db.claude_cloud, order 027). Each zip is its own import, under platform `claude`, registered and refused like
a ChatGPT zip. A flat one-zip export (conversations.json with users.json beside it) works
too. The category is read from the member paths before any wrapper folder is stripped: projects/, memories/,
artifacts/ and claude_code_cloud/ are real folders, never stripped.

Conversations are read with harvest_db.claude_reader.read_claude; every raw object is kept. human becomes user, summary goes to
platform_summary, parent_message_uuid gives the tree and the path to the newest leaf is on_main_path. Text blocks are
the said words (messages.text); thinking, tool and injected prompt blocks are parts only. What an import holds is
recorded per category, so a projects zip never marks a session absent (harvest_db.reconcile).
"""

import hashlib
import mimetypes
import re
import zipfile
from pathlib import Path, PurePosixPath

from harvest_db import artifact_refs, claude_cloud, db, reconcile
from harvest_db.claude_reader import read_claude
from harvest_db.import_zip import Importer, _iso, sniff

PLATFORM = "claude"
FOLDERS = {"projects", "memories", "artifacts", "claude_code_cloud"}   # real category folders, never a wrapper
CATEGORIES = ("conversations", "projects", "memories", "frames", "light_metadata", "claude_code_cloud")
KNOWN_CONV_KEYS = {"uuid", "name", "summary", "created_at", "updated_at", "account", "chat_messages"}
KNOWN_MSG_KEYS = {"uuid", "parent_message_uuid", "sender", "created_at", "updated_at", "text", "content",
                  "attachments", "files"}
CHANNEL_BY_BLOCK = {"text": "said", "thinking": "thinking", "tool_use": "tool", "tool_result": "tool",
                    "injected_prompt_block": "context"}
KNOWN_BLOCKS = set(CHANNEL_BY_BLOCK) | {"image", "document", "token_budget", "flag"}
CHATGPT_MARKS = {"chat.html", "user.json", "export_manifest.json", "conversation_asset_file_names.json",
                 "message_feedback.json"}
MARK = "$harvest_ref"
RE_CLAUDE = re.compile(rb'"chat_messages"\s*:')
RE_CHATGPT = re.compile(rb'"mapping"\s*:')


# --- recognizing a Claude zip -------------------------------------------------------------

def prefix_of(names: list[str]) -> str:
    """A wrapper folder to strip: one top folder holding everything, unless it is a category folder."""
    names = [n for n in names if n and not n.endswith("/")]
    tops = {n.split("/", 1)[0] for n in names}
    if len(tops) == 1 and all("/" in n for n in names) and next(iter(tops)) not in FOLDERS:
        return tops.pop() + "/"
    return ""


def category_of(name: str) -> str | None:
    top = name.split("/", 1)[0]
    if name == "conversations.json":
        return "conversations"
    if top == "projects" or name == "projects.json":
        return "projects"
    if top == "memories" or name == "memories.json":
        return "memories"
    if top == "artifacts":
        return "frames"
    if name in ("users.json", "login_history.json"):
        return "light_metadata"
    if top == "claude_code_cloud":
        return "claude_code_cloud"
    return None


def is_claude(zpath: Path) -> bool:
    try:
        with zipfile.ZipFile(zpath) as z:
            infos = [i for i in z.infolist() if not i.is_dir()]
            pre = prefix_of([i.filename for i in infos])
            names = {i.filename[len(pre):]: i for i in infos}
            if any(category_of(n) not in (None, "conversations") for n in names):
                return True
            if "conversations.json" not in names or CHATGPT_MARKS & set(names) \
                    or any(n.endswith(".dat") for n in names):
                return False
            with z.open(names["conversations.json"]) as f:   # conversations.json alone: look at its first keys
                head = f.read(1 << 16)
            c, g = RE_CLAUDE.search(head), RE_CHATGPT.search(head)
            return bool(c) and (g is None or c.start() < g.start())
    except zipfile.BadZipFile:
        return False


def _text_of(x) -> str:
    if isinstance(x, str):
        return x
    if isinstance(x, dict):
        for k in ("text", "thinking", "content"):
            if x.get(k):
                return _text_of(x[k])
        return ""
    if isinstance(x, list):
        return "\n".join(t for t in (_text_of(i) for i in x) if t)
    return ""


def _h(*parts) -> str:
    return "h:" + hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()[:32]


# --- the importer --------------------------------------------------------------------------

class ClaudeImporter(Importer):
    platform = PLATFORM

    def __init__(self, conn, zpath: Path):
        super().__init__(conn, zpath)
        self.member_sha: dict[str, str] = {}
        self.categories: set[str] = set()

    def prefix_of(self, names):
        return prefix_of(names)

    def role_of(self, name):
        cloud = claude_cloud.role_of(name)   # order 027
        if cloud:
            return cloud
        p = PurePosixPath(name)
        parts = p.parts
        if name == "conversations.json":
            return "conversations", "sessions,messages,artifacts"
        if name == "projects.json" or (len(parts) == 2 and parts[0] == "projects" and p.suffix == ".json"):
            return "side_file", "projects,artifacts"
        if name == "memories.json" or (len(parts) == 2 and parts[0] == "memories" and p.suffix == ".json"):
            return "side_file", "side_records"
        if name in ("users.json", "login_history.json"):
            return "side_file", "side_records"
        if parts and parts[0] == "artifacts" and len(parts) >= 3:
            if len(parts) == 3 and parts[2] == "artifact.json":
                return "side_file", "artifacts,artifact_versions"
            if len(parts) == 3 and parts[2] == "comments.json":
                return "side_file", "side_records"
            if len(parts) == 4 and parts[2] == "versions" and name.endswith(".files.json"):
                return "side_file", "artifact_versions"
            return "blob", "blobs"   # the artifact's page files: stored by fingerprint
        return "unknown", None

    def keeps_bytes(self, name, role):
        return role == "blob" or (role == "unknown" and PurePosixPath(name).suffix != ".json")

    # --- export_members and blobs ---
    def _members(self) -> str:
        for name, info in self.members.items():
            role, parsed = self.role_of(name)
            cat = category_of(name)
            if cat:
                self.categories.add(cat)
            if role == "unknown":
                self.find(name, "new_file", reconcile.member_pattern(name),
                          "warn" if name.endswith(".json") else "info")
            sha = None
            if self.keeps_bytes(name, role):
                sha, head = self._hash_member(info)
                mime = sniff(head) or mimetypes.guess_type(name)[0]
                self.conn.execute("INSERT OR IGNORE INTO blobs VALUES (?,?,?,?,?)",
                                  (sha, info.file_size, mime, self.import_id, name))
                self.member_sha[name] = sha
            self.conn.execute("INSERT OR IGNORE INTO export_members VALUES (?,?,?,?,?,?)",
                              (self.import_id, name, info.file_size, sha, role, parsed))
        return "claude." + "+".join(c for c in CATEGORIES if c in self.categories)

    def _refuse(self, why: str):
        self.conn.rollback()
        self.conn.execute("UPDATE imports SET status='refused', shape_verdict='refused', finished_at=? "
                          "WHERE import_id=?", (db.now(), self.import_id))
        self._write_findings()
        self.conn.commit()
        raise SystemExit(f"refused: {self.zpath.name} {why}")

    def _read(self) -> None:
        if not self.categories:
            self._refuse("holds no Claude export file")
        if "conversations" in self.categories:
            data = self._json("conversations.json")
            try:
                sessions = read_claude(data, "conversations.json")
            except ValueError:
                self._refuse("has a conversations.json that does not parse as a list")
            for s in sessions:
                self._conversation(s)
            print(f"  conversations.json: read {len(sessions):,} conversations")
        for name in sorted(self.members):
            p = PurePosixPath(name)
            if name == "projects.json" or (p.parts[0] == "projects" and len(p.parts) == 2 and p.suffix == ".json"):
                data = self._json(name)
                for proj in data if isinstance(data, list) else [data]:
                    self._claude_project(proj, name)
            elif name == "memories.json" or (p.parts[0] == "memories" and len(p.parts) == 2 and p.suffix == ".json"):
                data = self._json(name)
                items = data if isinstance(data, list) else [data]
                for i, m in enumerate(items):
                    rid = p.stem if len(items) == 1 and name != "memories.json" else f"{name}#{i}"
                    self._side("memory", rid, m)
            elif name in ("users.json", "login_history.json"):
                data = self._json(name)
                rtype = "user" if name == "users.json" else "login_history"
                for i, item in enumerate(data if isinstance(data, list) else [data]):
                    rid = item.get("uuid") if isinstance(item, dict) and isinstance(item.get("uuid"), str) else None
                    self._side(rtype, rid or f"{name}#{i}:" + db.sha256_text(db.dumps(item))[:16], item, 1)
            elif len(p.parts) == 3 and p.parts[0] == "artifacts" and p.parts[2] == "artifact.json":
                self._frame(p.parts[1])
            elif len(p.parts) == 3 and p.parts[0] == "artifacts" and p.parts[2] == "comments.json":
                data = self._json(name)
                for ti, t in enumerate(data if isinstance(data, list) else [data]):
                    self._side("artifact_comment", f"{p.parts[1]}#{ti}", t)
        claude_cloud.read(self)   # order 027: Claude Code cloud files and the frames artifact list

    # --- conversations ---
    def _conversation(self, s) -> None:
        for k in s.raw:
            if k not in KNOWN_CONV_KEYS:
                self.find("CONV." + k, "new_key", k)
        sid = s.export_id
        if not sid:
            self.find("CONV.uuid", "missing_required", "", "warn")
            return
        msgs = s.messages
        by_id = {m.export_msg_id: m for m in msgs}
        parents = {m.parent_export_msg_id for m in msgs if m.parent_export_msg_id in by_id}
        if parents:   # a tree: the path to the newest leaf is the main path
            leaves = [m for m in msgs if m.export_msg_id not in parents]
            leaf = max(leaves, key=lambda m: (m.epoch if m.epoch is not None else float("-inf"), m.export_pos))
            main, seen, cur = [], set(), leaf
            while cur is not None and cur.export_msg_id not in seen:
                seen.add(cur.export_msg_id)
                main.append(cur.export_msg_id)
                cur = by_id.get(cur.parent_export_msg_id)
            main.reverse()
        else:         # no links: the list is the conversation
            main = [m.export_msg_id for m in msgs]
        leaf_id = main[-1] if main else None
        raw = s.raw
        skey = self._session(sid, "chat", raw.get("name"), s.created_epoch, s.updated_epoch,
                             _iso(raw.get("created_at")), _iso(raw.get("updated_at")), None,
                             raw.get("model"), None, None, None, leaf_id, raw, summary=raw.get("summary"))
        order = {mid: i for i, mid in enumerate(main)}
        for m in sorted(msgs, key=lambda m: (m.export_msg_id not in order, order.get(m.export_msg_id, 0),
                                             m.export_pos)):
            on_main = m.export_msg_id in order
            self._message(skey, sid, m, order.get(m.export_msg_id), on_main)

    def _parts(self, blocks, text):
        parts, chans = [], []
        for b in blocks:
            if not isinstance(b, dict):
                parts.append(("other", None, None, {"type": type(b).__name__}))
                continue
            t = b.get("type")
            chans.append(CHANNEL_BY_BLOCK.get(t))
            if t == "text":
                parts.append(("text", b.get("text") or "", None, None))
            elif t == "thinking":
                parts.append(("thinking", _text_of(b.get("thinking") or b.get("text")), None, None))
            elif t == "tool_use":
                parts.append(("tool_use", db.dumps(b.get("input")) if b.get("input") is not None else None, None,
                              {"name": b.get("name"), "id": b.get("id")}))
            elif t == "tool_result":
                parts.append(("tool_result", _text_of(b.get("content")), None,
                              {"name": b.get("name"), "is_error": b.get("is_error")}))
            elif t == "injected_prompt_block":
                parts.append(("context", _text_of(b), None, None))
            elif t == "image":
                parts.append(("image", None, b.get("file_uuid"), None))
            elif t == "document":
                parts.append(("document", _text_of(b.get("content") or b.get("text")) or None, None,
                              {"title": b.get("title")}))
            else:
                if t not in KNOWN_BLOCKS:
                    self.find("MSG.content[].type", "new_enum", t, "warn")
                parts.append(("other", None, None, {"type": t}))
        if not blocks and text:
            parts.append(("text", text, None, None))
        types = {b.get("type") for b in blocks if isinstance(b, dict)}
        if text or not blocks or types & {"image", "document"}:
            channel = "said"
        else:
            channel = next((c for c in chans if c), None)
            if channel is None:
                channel = "context" if types <= KNOWN_BLOCKS else "unknown"
        return parts, channel

    def _message(self, skey, sid, m, seq, on_main):
        raw = m.raw
        for k in raw:
            if k not in KNOWN_MSG_KEYS:
                self.find("MSG." + k, "new_key", k)
        if m.role not in ("user", "assistant"):
            self.find("MSG.sender", "new_enum", raw.get("sender"), "warn")
        blocks = raw.get("content") if isinstance(raw.get("content"), list) else []
        parts, channel = self._parts(blocks, m.text)
        text = m.text or ""
        raw_js = db.dumps(raw)
        sha = db.sha256_text(raw_js)
        mid = m.export_msg_id
        row = self.conn.execute("SELECT message_key, raw_sha256 FROM messages WHERE session_key=? AND "
                                "platform_message_id=?", (skey, mid)).fetchone()
        if row:
            self._keep("messages", f"{PLATFORM}:{sid}:{mid}", raw_js, sha, row["raw_sha256"])
            self._hold_message(row["message_key"])
            return row["message_key"]
        cur = self.conn.execute(
            "INSERT INTO messages (session_key, platform_message_id, parent_platform_id, seq, on_main_path, role, "
            "channel, content_type, created_at, created_epoch, model, text, chars, is_voice, n_parts, raw_json, "
            "raw_sha256, first_import_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (skey, mid, m.parent_export_msg_id, seq, int(on_main), m.role, channel, m.content_type,
             _iso(raw.get("created_at")), m.epoch, None, text, len(text), 0, len(parts), raw_js, sha,
             self.import_id))
        mkey = cur.lastrowid
        self.held.add(("messages", mkey))
        self.counts["messages_new"] += 1
        for i, (kind, txt, ptr, pmeta) in enumerate(parts):
            self.conn.execute("INSERT INTO message_parts VALUES (?,?,?,?,?,?)",
                              (mkey, i, kind, txt, ptr, db.dumps(pmeta) if pmeta else None))
        n_art = 0
        for i, r in enumerate(m.refs):
            src = r["source"]
            kind = artifact_refs.kind_of(r["name"], r["mime"], r["kind_hint"])
            if src in ("create_file", "present_files") and r["path"]:
                fid, link = _h(sid, "path", r["path"]), "created" if src == "create_file" else "presented"
                origin = "generated" if src == "create_file" else "presented"
                status = "text_only" if r["text"] else "path_only"
                name_source = "path"
            else:
                fid = r["file_ref"] or _h(sid, mid, src, i, r["name"])
                link, name_source = "attached", None
                origin = "uploaded" if m.role == "user" else "generated"
                status = "text_only" if r["text"] else "missing"
            akey = self._artifact(fid, kind, origin, name=r["name"], mime=r["mime"], size=r["size"],
                                  name_source=name_source, status=status, text_content=r["text"])
            self._link(akey, mkey, skey, link, i)
            n_art += 1
        if n_art:
            self.conn.execute("UPDATE messages SET n_artifacts=? WHERE message_key=?", (n_art, mkey))
        return mkey

    # --- projects ---
    def _claude_project(self, p, source):
        if not isinstance(p, dict) or not p.get("uuid"):
            self.find(source, "missing_required", "project uuid", "warn")
            return
        docs = p.get("docs") if isinstance(p.get("docs"), list) else []
        raw_js = db.dumps({**p, "docs": [{MARK: d.get("uuid")} if isinstance(d, dict) else d for d in docs]})
        self._seen_time(p.get("updated_at"))
        row = self.conn.execute("SELECT project_key, raw_json FROM projects WHERE platform=? AND platform_project_id=?",
                                (PLATFORM, p["uuid"])).fetchone()
        if row and row["raw_json"] is not None:
            self._keep("projects", f"{PLATFORM}:{p['uuid']}", raw_js, db.sha256_text(raw_js),
                       db.sha256_text(row["raw_json"]))
            key = row["project_key"]
        elif row:   # known only as an id until now: fill it in
            key = row["project_key"]
            self.conn.execute("UPDATE projects SET name=?, description=?, instructions=?, raw_json=? "
                              "WHERE project_key=?", (p.get("name"), p.get("description"),
                                                      p.get("prompt_template"), raw_js, key))
        else:
            key = self.conn.execute(
                "INSERT INTO projects (platform, platform_project_id, name, description, instructions, raw_json, "
                "first_import_id) VALUES (?,?,?,?,?,?,?)", (PLATFORM, p["uuid"], p.get("name"),
                                                            p.get("description"), p.get("prompt_template"), raw_js,
                                                            self.import_id)).lastrowid
            self.counts["projects_new"] += 1
        self.held.add(("projects", key))
        for i, d in enumerate(docs):
            if not isinstance(d, dict):
                continue
            name = d.get("filename")
            self._artifact(d.get("uuid") or _h(p["uuid"], "doc", i, name), artifact_refs.kind_of(name, None),
                           "project_file", name=name, raw=d, status="text_only" if d.get("content") else "missing",
                           project_key=key, created_at=_iso(d.get("created_at")), text_content=d.get("content"))

    # --- frames: Claude artifacts and their versions ---
    def _frame(self, folder):
        base = f"artifacts/{folder}/"
        a = self._json(base + "artifact.json")
        if not isinstance(a, dict):
            self.find(base + "artifact.json", "type_change", type(a).__name__, "warn")
            return
        self._seen_time(a.get("updated_at"))
        versions = [v for v in a.get("versions") or [] if isinstance(v, dict) and v.get("id")]
        files_of, sha_of = {}, {}
        for v in versions:
            fl = self._json(f"{base}versions/{v['id']}.files.json")
            fl = fl.get("files") if isinstance(fl, dict) else fl
            files_of[v["id"]] = fl if isinstance(fl, list) else None
            sha_of[v["id"]] = self._version_sha(base, fl if isinstance(fl, list) else [])
        active = a.get("active_version")
        pick = next((v for v in versions if v["id"] == active), versions[-1] if versions else {})
        sha = sha_of.get(pick.get("id")) if pick else None
        if sha is None:   # no files list: any page file of the artifact
            sha = next((self.member_sha[n] for n in sorted(self.member_sha) if n.startswith(base)), None)
        kind = artifact_refs.kind_of(f"x.{a['kind']}" if isinstance(a.get("kind"), str) else None, None, "web")
        akey = self._artifact(a.get("id") or folder, kind, "claude_artifact", name=pick.get("title"), raw=a,
                              name_source="export", status="present" if sha else "missing", sha=sha,
                              created_at=_iso(a.get("created_at")))
        for v in versions:
            self.conn.execute("INSERT OR IGNORE INTO artifact_versions VALUES (?,?,?,?,?,?)",
                              (akey, v["id"], v.get("title"), _iso(v.get("created_at")), sha_of.get(v["id"]),
                               db.dumps({**v, "files": files_of.get(v["id"])})))

    def _version_sha(self, base, files):
        for f in files:
            if not isinstance(f, dict):
                continue
            exp = f.get("exported_as") or f.get("original_path")
            if not isinstance(exp, str) or not exp:
                continue
            exp = exp.lstrip("/")
            for name in (exp, base + exp):
                if name in self.member_sha:
                    return self.member_sha[name]
            hit = next((n for n in sorted(self.member_sha) if n.startswith(base) and n.endswith("/" + exp)), None)
            if hit:
                return self.member_sha[hit]
        return None

    # --- side records ---
    def _side(self, rtype, rid, item, sensitive=0):
        if isinstance(item, dict):
            for k in ("updated_at", "created_at"):
                self._seen_time(item.get(k))
        raw_js = db.dumps(item)
        sha = db.sha256_text(raw_js)
        row = self.conn.execute("SELECT raw_sha256 FROM side_records WHERE platform=? AND record_type=? AND "
                                "record_id=?", (PLATFORM, rtype, rid)).fetchone()
        if row:
            self._keep("side_records", f"{PLATFORM}:{rtype}:{rid}", raw_js, sha, row[0])
        else:
            self.conn.execute("INSERT INTO side_records VALUES (?,?,?,?,?,?,?,?)",
                              (PLATFORM, rtype, rid, None, raw_js, sha, sensitive, self.import_id))
            self.counts[f"{rtype}_new"] += 1

