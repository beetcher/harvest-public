"""Import a ChatGPT export zip into the library's harvest.db (order 008, moved by order 010).

    python -m harvest_db.import_zip [ZIP ...] [--db PATH] [--recipe PATH]

With no ZIP, takes the newest zip in the recipe's zip folder that holds conversations-*.json. The zip is
read in place: never moved or changed. Same zip twice is refused and changes nothing. Known shapes are imported;
anything unknown (key, value, content type, file) is stored raw and reported as a shape_findings row.
The import stops only when there are no conversation files or none can be parsed.

Order 011: a zip with a member path outside the folder is refused. Before anything is written, the files the zip
adds to the library's file store (new fingerprints only) are checked against free disk (harvest_db.files). After
the import, those files are stored and harvest_db.reconcile records what this export held.

Order 012: a Claude zip (any of the six category zips, or a flat one) goes to harvest_db.import_claude. Several zips
can be given; each is its own import.
"""

import argparse
import hashlib
import json
import re
import sys
import zipfile
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from harvest_db import db, files, reconcile


def _safe_member(name: str) -> bool:
    """A zip member name that stays inside the folder (was stn.ingest._safe_member)."""
    p = PurePosixPath(name)
    return bool(name) and not p.is_absolute() and ".." not in p.parts and not name.startswith("\\") \
        and ":" not in p.parts[0]

IMPORTER_VERSION = "harvest_db-012"
PLATFORM = "chatgpt"

# What the Dec 2026 export looks like (docs/reports/mac/schema-profile-chatgpt.md). Anything else is a finding.
KNOWN_CONV_KEYS = {"conversation_id", "conversation_template_id", "create_time", "current_node",
                   "default_model_slug", "id", "is_archived", "is_do_not_remember", "is_read_only", "is_starred",
                   "is_study_mode", "mapping", "memory_scope", "pinned_time", "plugin_ids", "title", "update_time",
                   "voice", "async_status", "disabled_tool_ids", "gizmo_id", "gizmo_type", "moderation_results",
                   "safe_urls", "blocked_urls", "conversation_origin", "sugar_item_id", "sugar_item_visible",
                   "owner", "context_scopes", "is_archived_at"}
KNOWN_NODE_KEYS = {"id", "message", "parent", "children"}
KNOWN_MSG_KEYS = {"author", "content", "create_time", "id", "metadata", "update_time", "end_turn", "weight",
                  "recipient", "status", "channel"}
KNOWN_CONTENT_KEYS = {"content", "content_type", "parts", "source_analysis_msg_id", "thoughts", "user_instructions",
                      "user_profile"}
SAID_TYPES = {"text", "multimodal_text"}
CHANNEL_BY_TYPE = {"text": "said", "multimodal_text": "said", "thoughts": "thinking",
                   "reasoning_recap": "thinking", "user_editable_context": "context"}
KNOWN_PART_TYPES = {"image_asset_pointer", "audio_transcription", "audio_asset_pointer",
                    "real_time_user_audio_video_asset_pointer"}
KNOWN_ROLES = {"user", "assistant", "system", "tool"}
SIDE_FILES = {"library_files.json": "library_file", "message_feedback.json": "feedback",
              "shared_conversations.json": "shared_link", "conversation_summaries.json": "conversation_summary",
              "user_settings.json": "user_settings", "user.json": "user", "sectioned_conversations.json":
              "sectioned_conversation"}
OTHER_KNOWN = {"conversation_asset_file_names.json", "export_manifest.json", "group_chats.json", "ads.json",
               "index.html", "sites/export_manifest.json"}
CONV_FILE = re.compile(r"^conversations(-\d+)?\.json$")
SANDBOX = re.compile(r"sandbox:(/[^\s)\]\"'>]+)")

MAGIC = [(b"\x89PNG", "image/png"), (b"\xff\xd8\xff", "image/jpeg"), (b"GIF8", "image/gif"),
         (b"%PDF", "application/pdf"), (b"PK\x03\x04", "application/zip"), (b"RIFF", "image/webp"),
         (b"ID3", "audio/mpeg")]


# --- finding the zip -----------------------------------------------------------------

def _prefix(names: list[str]) -> str:
    tops = {n.split("/", 1)[0] for n in names if n}
    if len(tops) == 1 and all("/" in n for n in names if n and not n.endswith("/")):
        return tops.pop() + "/"
    return ""


def _has_conversations(z: zipfile.ZipFile) -> bool:
    names = z.namelist()
    pre = _prefix(names)
    return any(CONV_FILE.match(n[len(pre):]) for n in names if n.startswith(pre))


def newest_zip(folder: Path) -> Path | None:
    for p in sorted(folder.glob("*.zip"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            with zipfile.ZipFile(p) as z:
                if _has_conversations(z):
                    return p
        except zipfile.BadZipFile:
            continue
    return None


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def lookup(conn, sha: str):
    """The register: the imports row for a zip's sha256, or None. Intake and the importer both ask here."""
    return conn.execute("SELECT import_id, status FROM imports WHERE source_sha256 = ?", (sha,)).fetchone()


def registered(sha: str, path: str | Path | None = None):
    """lookup() on the library's harvest.db opened read-only; None when there is no database yet."""
    p = db.db_path(path)
    if not p.exists():
        return None
    import sqlite3
    c = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
    try:
        return c.execute("SELECT import_id, status FROM imports WHERE source_sha256 = ?", (sha,)).fetchone()
    except sqlite3.OperationalError:
        return None
    finally:
        c.close()


def role_of(name: str) -> tuple[str, str | None]:
    """(role, parsed_into) for a member path, prefix stripped."""
    p = PurePosixPath(name)
    if CONV_FILE.match(name):
        return "conversations", "sessions,messages"
    if name in SIDE_FILES:
        return "side_file", "side_records"
    if name == "conversation_asset_file_names.json":
        return "side_file", "artifacts"
    if name == "group_chats.json":
        return "side_file", "sessions,messages"
    if name in {"export_manifest.json", "sites/export_manifest.json"}:
        return "manifest", None
    if name == "index.html" or name.startswith("sites/") or name == "ads.json":
        return "viewer", None
    if p.suffix == ".dat":
        return "blob", "blobs"
    return "unknown", None


def keeps_bytes(name: str, role: str) -> bool:
    """Members whose bytes get a fingerprint and a place in the file store."""
    return role in ("blob", "unknown") and PurePosixPath(name).suffix != ".json"


def sniff(head: bytes) -> str | None:
    for magic, mime in MAGIC:
        if head.startswith(magic):
            return mime
    if head[4:8] == b"ftyp":
        return "audio/mp4"
    return None


# --- the importer ----------------------------------------------------------------------

class Importer:
    platform = PLATFORM

    def __init__(self, conn, zpath: Path):
        self.conn = conn
        self.zpath = zpath
        self.findings: Counter = Counter()        # (path, finding, detail, severity) -> n
        self.counts: Counter = Counter()
        self.dat: dict[str, str] = {}             # file id -> sha256 of <id>.dat
        self.asset_names: dict[str, str] = {}
        self.hashes: dict[str, tuple[str, bytes]] = {}   # member -> (sha256, first bytes), from the disk check
        self.held: set[tuple[str, int]] = set()          # (table, key) of every record this export holds
        self.states: dict[int, tuple] = {}               # session_key -> (title, project_key) as this export has them
        self.newest = None                               # the newest update time in the export: its export_stamp

    # the hooks a platform's importer changes
    def prefix_of(self, names: list[str]) -> str:
        return _prefix(names)

    def role_of(self, name: str) -> tuple[str, str | None]:
        return role_of(name)

    def keeps_bytes(self, name: str, role: str) -> bool:
        return keeps_bytes(name, role)

    def find(self, path, finding, detail="", severity="info"):
        self.findings[(path, finding, str(detail), severity)] += 1

    # one row, insert-only; a changed record goes to raw_versions
    def _keep(self, tbl, ref, raw_js, sha, existing_sha):
        if existing_sha is not None and existing_sha != sha:
            self.conn.execute("INSERT OR IGNORE INTO raw_versions (tbl, record_ref, raw_json, raw_sha256, import_id) "
                              "VALUES (?,?,?,?,?)", (tbl, ref, raw_js, sha, self.import_id))
            self.counts[f"{tbl}_changed"] += 1

    def precheck(self) -> None:
        """Refuse unsafe member paths; hash the members whose bytes will be stored; stop if the disk is short.
        Runs before anything is written."""
        with zipfile.ZipFile(self.zpath) as z:
            infos = [i for i in z.infolist() if not i.is_dir()]
            bad = [i.filename for i in infos if not _safe_member(i.filename)]
            if bad:
                raise SystemExit(f"refused: {self.zpath.name} has {len(bad)} member path(s) outside the folder "
                                 f"(e.g. {bad[0]!r}); nothing was written")
            pre = self.prefix_of([i.filename for i in infos])
            sizes = {}
            for i in infos:
                name = i.filename[len(pre):]
                if self.keeps_bytes(name, self.role_of(name)[0]):
                    self.hashes[name] = self._hash_member_of(z, i)
                    sizes[self.hashes[name][0]] = i.file_size
        n_new, need = files.new_bytes(sizes)
        stop = files.disk_stop(need, f"{self.zpath.name}'s {n_new:,} new files") if n_new else None
        if stop:
            raise SystemExit(f"stop: {stop}")

    def run(self) -> int:
        sha = file_sha256(self.zpath)
        row = lookup(self.conn, sha)
        if row and row["status"] == "done":
            print(f"refused: {self.zpath.name} is already imported (import {row['import_id']}); nothing changed")
            return row["import_id"]
        self.precheck()
        if row:   # an earlier try that stopped part way: start it again under the same row
            self.import_id = row["import_id"]
            self.conn.execute("DELETE FROM shape_findings WHERE import_id = ?", (self.import_id,))
            self.conn.execute("DELETE FROM export_members WHERE import_id = ?", (self.import_id,))
            self.conn.execute("DELETE FROM import_records WHERE import_id = ?", (self.import_id,))
            self.conn.execute("DELETE FROM session_states WHERE import_id = ?", (self.import_id,))
            self.conn.execute("UPDATE imports SET status='started', started_at=? WHERE import_id=?",
                              (db.now(), self.import_id))
        else:
            cur = self.conn.execute(
                "INSERT INTO imports (platform, source_path, source_sha256, source_size, importer_version, status, "
                "started_at) VALUES (?,?,?,?,?,?,?)",
                (self.platform, str(self.zpath), sha, self.zpath.stat().st_size, IMPORTER_VERSION, "started", db.now()))
            self.import_id = cur.lastrowid
        self.conn.commit()
        with zipfile.ZipFile(self.zpath) as z:
            self.z = z
            infos = [i for i in z.infolist() if not i.is_dir()]
            self.pre = self.prefix_of([i.filename for i in infos])
            self.members = {i.filename[len(self.pre):]: i for i in infos}
            layout = self._members()
            self._read()
        db.rebuild_titles(self.conn)
        self._write_findings()
        self._write_held()
        verdict = "match" if not self.findings else "new-but-compatible"
        counts = self.totals()
        counts.update({k: v for k, v in self.counts.items()})
        self.conn.execute("UPDATE imports SET status='done', path_prefix=?, layout=?, shape_verdict=?, "
                          "finished_at=?, counts_json=?, export_stamp=? WHERE import_id=?",
                          (self.pre.rstrip("/"), layout, verdict, db.now(), db.dumps(counts), _iso(self.newest),
                           self.import_id))
        self.conn.commit()
        print_report(self.conn, self.import_id, counts)
        print("files:")
        files.store_import(self.conn, self.import_id, self.zpath, out=lambda s: print("  " + s))
        print("reconcile:")
        reconcile.reconcile(self.conn)
        if self.platform == "claude":   # order 014: the export's own summaries land with the import
            from harvest_db import summaries
            e = summaries.load_export(self.conn)
            print(f"export summaries: {e['new']:,} new")
        return self.import_id

    def _read(self) -> None:
        """Parse the export's records (ChatGPT). Refuses when no conversation file parses."""
        conv_files = sorted(n for n in self.members if CONV_FILE.match(n))
        self.asset_names = self._json("conversation_asset_file_names.json") or {}
        if not isinstance(self.asset_names, dict):
            self.asset_names = {}
        parsed = 0
        for n in conv_files:   # one file at a time, so a 229 MB export never sits in memory whole
            try:
                data = json.loads(self.z.read(self.members[n]))
            except (ValueError, UnicodeDecodeError) as e:
                self.find(n, "unparseable", type(e).__name__, "warn")
                continue
            parsed += 1
            for c in data if isinstance(data, list) else [data]:
                self._conversation(c)
            print(f"  {n}: read")
        if not parsed:
            self.conn.rollback()
            self.conn.execute("UPDATE imports SET status='refused', shape_verdict='refused', finished_at=? "
                              "WHERE import_id=?", (db.now(), self.import_id))
            self._write_findings()
            self.conn.commit()
            raise SystemExit(f"refused: {self.zpath.name} has no conversation files that parse")
        self._group_chats()
        self._side_files()
        self._manifest_check()

    def _write_held(self):
        self.conn.executemany("INSERT OR IGNORE INTO import_records VALUES (?,?,?)",
                              sorted((t, k, self.import_id) for t, k in self.held))
        self.conn.executemany("INSERT OR IGNORE INTO session_states VALUES (?,?,?,?)",
                              sorted((k, self.import_id, t, p) for k, (t, p) in self.states.items()))

    def _seen_time(self, x):
        e = _num(x)
        if e is not None and (self.newest is None or e > self.newest):
            self.newest = e

    def _json(self, name):
        info = self.members.get(name)
        if info is None:
            return None
        try:
            return json.loads(self.z.read(info))
        except (ValueError, UnicodeDecodeError):
            self.find(name, "unparseable", "", "warn")
            return None

    # --- export_members and blobs ---
    def _members(self) -> str:
        at_root = media = 0
        for name, info in self.members.items():
            p = PurePosixPath(name)
            role, parsed = self.role_of(name)
            if role == "unknown":   # never passed silently: reported under its pattern (order 011)
                self.find(name, "new_file", reconcile.member_pattern(name), "warn" if p.suffix == ".json" else "info")
            sha = None
            if self.keeps_bytes(name, role):
                sha, head = self._hash_member(info)
                self.conn.execute("INSERT OR IGNORE INTO blobs VALUES (?,?,?,?,?)",
                                  (sha, info.file_size, sniff(head), self.import_id, name))
                if p.suffix == ".dat":
                    self.dat[p.stem] = sha
                    if len(p.parts) == 1:
                        at_root += 1
                    elif p.parts[0] == "media":
                        media += 1
            self.conn.execute("INSERT OR IGNORE INTO export_members VALUES (?,?,?,?,?,?)",
                              (self.import_id, name, info.file_size, sha, role, parsed))
        if media and not at_root:
            return "chatgpt.media-folder"
        if at_root or not media:
            if media:
                self.find("layout", "layout_change", "dat files both at root and in media/", "warn")
            return "chatgpt.dat-at-root"
        return "chatgpt.dat-at-root"

    def _hash_member(self, info):
        name = info.filename[len(self.pre):]
        if name in self.hashes:
            return self.hashes[name]
        return self._hash_member_of(self.z, info)

    @staticmethod
    def _hash_member_of(z, info):
        h = hashlib.sha256()
        head = b""
        with z.open(info) as f:
            for block in iter(lambda: f.read(1 << 20), b""):
                if not head:
                    head = block[:16]
                h.update(block)
        return h.hexdigest(), head

    # --- projects, sessions, messages ---
    def _project(self, pid: str) -> int:
        self.conn.execute("INSERT OR IGNORE INTO projects (platform, platform_project_id, first_import_id) "
                          "VALUES (?,?,?)", (self.platform, pid, self.import_id))
        key = self.conn.execute("SELECT project_key FROM projects WHERE platform=? AND platform_project_id=?",
                                (self.platform, pid)).fetchone()[0]
        self.held.add(("projects", key))
        return key

    def _session(self, sid, kind, title, created_epoch, updated_epoch, created_at, updated_at, project_key,
                 model, archived, starred, memory_scope, leaf, raw, summary=None) -> int:
        raw_js = db.dumps(raw)
        sha = db.sha256_text(raw_js)
        self._seen_time(updated_epoch)
        row = self.conn.execute("SELECT session_key, raw_sha256 FROM sessions WHERE platform=? AND "
                                "platform_session_id=?", (self.platform, sid)).fetchone()
        if row:
            self._keep("sessions", f"{self.platform}:{sid}", raw_js, sha, row["raw_sha256"])
            self.held.add(("sessions", row["session_key"]))
            self.states[row["session_key"]] = (title, project_key)
            return row["session_key"]
        cur = self.conn.execute(
            "INSERT INTO sessions (platform, platform_session_id, kind, title, created_at, updated_at, created_epoch, "
            "updated_epoch, project_key, model, is_archived, is_starred, memory_scope, current_leaf_id, raw_json, "
            "raw_sha256, first_import_id, platform_summary) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (self.platform, sid, kind, title, created_at, updated_at, created_epoch, updated_epoch, project_key, model,
             archived, starred, memory_scope, leaf, raw_js, sha, self.import_id, summary))
        self.counts["sessions_new"] += 1
        self.held.add(("sessions", cur.lastrowid))
        self.states[cur.lastrowid] = (title, project_key)
        return cur.lastrowid

    def _conversation(self, c):
        if not isinstance(c, dict):
            self.find("CONV", "type_change", type(c).__name__, "warn")
            return
        for k in c:
            if k not in KNOWN_CONV_KEYS:
                self.find("CONV." + k, "new_key", k)
        sid = c.get("id") or c.get("conversation_id")
        if not sid:
            self.find("CONV.id", "missing_required", "", "warn")
            return
        mapping = c.get("mapping") if isinstance(c.get("mapping"), dict) else {}
        tpl = c.get("conversation_template_id")
        project_key = self._project(tpl) if isinstance(tpl, str) and tpl.startswith("g-p-") else None
        skeleton = {}
        for nid, node in mapping.items():
            m = node.get("message") if isinstance(node, dict) else None
            skeleton[nid] = {**node, "message": {"$harvest_message": m.get("id") or nid}} \
                if isinstance(m, dict) and m else node
            if isinstance(node, dict):
                for k in node:
                    if k not in KNOWN_NODE_KEYS:
                        self.find("CONV.mapping.<id>." + k, "new_key", k)
        raw = {**c, "mapping": skeleton}
        session_key = self._session(
            sid, "chat", c.get("title"), _num(c.get("create_time")), _num(c.get("update_time")),
            _iso(c.get("create_time")), _iso(c.get("update_time")), project_key, c.get("default_model_slug"),
            _flag(c.get("is_archived")), _flag(c.get("is_starred")), c.get("memory_scope"), c.get("current_node"),
            raw)
        # main path: current node back to the root
        main = []
        nid = c.get("current_node")
        seen = set()
        while nid and nid in mapping and nid not in seen:
            seen.add(nid)
            main.append(nid)
            nid = (mapping[nid] or {}).get("parent")
        main.reverse()
        order = {n: i for i, n in enumerate(main)}
        seq = 0
        nodes = sorted(mapping.items(), key=lambda kv: (kv[0] not in order, order.get(kv[0], 0)))
        for nid, node in nodes:
            m = node.get("message") if isinstance(node, dict) else None
            if not isinstance(m, dict) or not m:
                continue
            on_main = nid in order
            self._message(session_key, sid, m, node.get("parent"), seq if on_main else None, on_main)
            if on_main:
                seq += 1

    def _message(self, session_key, sid, m, parent, seq, on_main):
        for k in m:
            if k not in KNOWN_MSG_KEYS:
                self.find("MSG." + k, "new_key", k)
        mid = m.get("id")
        content = m.get("content") if isinstance(m.get("content"), dict) else {}
        meta = m.get("metadata") if isinstance(m.get("metadata"), dict) else {}
        author = m.get("author") if isinstance(m.get("author"), dict) else {}
        role = author.get("role") or ""
        if role not in KNOWN_ROLES:
            self.find("MSG.author.role", "new_enum", role, "warn")
        for k in content:
            if k not in KNOWN_CONTENT_KEYS:
                self.find("MSG.content." + k, "new_key", k)
        ctype = content.get("content_type") or ""
        channel = CHANNEL_BY_TYPE.get(ctype)
        if channel is None:
            channel = "unknown"
            self.find("MSG.content.content_type", "new_enum", ctype, "warn")
        if role == "tool" and channel == "said":
            channel = "tool"
        parts, texts, is_voice, pointers = [], [], 0, []
        if ctype == "thoughts":
            for t in content.get("thoughts") or []:
                if isinstance(t, dict):
                    txt = "\n".join(x for x in (t.get("summary"), t.get("content")) if isinstance(x, str) and x)
                    parts.append(("thinking", txt, None, {"summary": t.get("summary")}))
                    texts.append(txt)
        elif ctype == "reasoning_recap":
            txt = content.get("content") if isinstance(content.get("content"), str) else ""
            parts.append(("reasoning_recap", txt, None, None))
            texts.append(txt)
        elif ctype == "user_editable_context":
            for k in ("user_profile", "user_instructions"):
                if isinstance(content.get(k), str) and content[k]:
                    parts.append(("context", content[k], None, {"field": k}))
                    texts.append(content[k])
        else:
            for p in content.get("parts") or []:
                if isinstance(p, str):
                    parts.append(("text", p, None, None))
                    if p:
                        texts.append(p)
                    continue
                if not isinstance(p, dict):
                    parts.append(("other", None, None, {"type": type(p).__name__}))
                    continue
                pt = p.get("content_type")
                if pt not in KNOWN_PART_TYPES:
                    self.find("MSG.content.parts[].content_type", "new_enum", pt, "warn")
                    parts.append(("other", None, None, {"content_type": pt}))
                elif pt == "audio_transcription":
                    txt = p.get("text") or ""
                    parts.append(("voice_transcript", txt, None, {"direction": p.get("direction")}))
                    if txt:
                        texts.append(txt)
                    is_voice = 1
                elif pt == "image_asset_pointer":
                    ptr = p.get("asset_pointer")
                    parts.append(("image", None, ptr, {"width": p.get("width"), "height": p.get("height")}))
                    pointers.append((ptr, "image", "asset_pointer"))
                elif pt == "audio_asset_pointer":
                    ptr = p.get("asset_pointer")
                    parts.append(("audio", None, ptr, None))
                    pointers.append((ptr, "audio", "audio_pointer"))
                else:   # real_time_user_audio_video_asset_pointer
                    a = p.get("audio_asset_pointer") if isinstance(p.get("audio_asset_pointer"), dict) else {}
                    v = p.get("video_container_asset_pointer")
                    v = v if isinstance(v, dict) else {}
                    parts.append(("audio", None, a.get("asset_pointer"), {"real_time": True}))
                    pointers.append((a.get("asset_pointer"), "audio", "audio_pointer"))
                    if v.get("asset_pointer"):
                        parts.append(("video", None, v.get("asset_pointer"), {"real_time": True}))
                        pointers.append((v.get("asset_pointer"), "video", "video_pointer"))
        text = "\n\n".join(texts)
        raw_js = db.dumps(m)
        sha = db.sha256_text(raw_js)
        row = self.conn.execute("SELECT message_key, raw_sha256 FROM messages WHERE session_key=? AND "
                                "platform_message_id=?", (session_key, mid)).fetchone()
        if row:
            self._keep("messages", f"{self.platform}:{sid}:{mid}", raw_js, sha, row["raw_sha256"])
            self._hold_message(row["message_key"])
            return row["message_key"]
        cur = self.conn.execute(
            "INSERT INTO messages (session_key, platform_message_id, parent_platform_id, seq, on_main_path, role, "
            "channel, content_type, created_at, created_epoch, model, text, chars, is_voice, n_parts, raw_json, "
            "raw_sha256, first_import_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (session_key, mid, parent, seq, int(on_main), role, channel, ctype, _iso(m.get("create_time")),
             _num(m.get("create_time")), meta.get("model_slug"), text, len(text), is_voice, len(parts), raw_js, sha,
             self.import_id))
        mkey = cur.lastrowid
        self.held.add(("messages", mkey))
        self.counts["messages_new"] += 1
        for i, (kind, txt, ptr, pmeta) in enumerate(parts):
            self.conn.execute("INSERT INTO message_parts VALUES (?,?,?,?,?,?)",
                              (mkey, i, kind, txt, ptr, db.dumps(pmeta) if pmeta else None))
        n_art = 0
        for i, (ptr, kind, link) in enumerate(pointers):
            if isinstance(ptr, str) and ptr:
                fid = ptr.split("://", 1)[-1]
                akey = self._artifact(fid, kind, "uploaded" if role == "user" else "generated")
                self._link(akey, mkey, session_key, link, i)
                n_art += 1
        for i, a in enumerate(meta.get("attachments") or []):
            if isinstance(a, dict) and a.get("id"):
                akey = self._artifact(a["id"], _kind(a.get("mime_type"), a.get("name")), "uploaded",
                                      name=a.get("name"), mime=a.get("mime_type"), size=a.get("size"),
                                      raw=a)
                self._link(akey, mkey, session_key, "attached", i)
                n_art += 1
        if role == "assistant":
            for i, path in enumerate(dict.fromkeys(SANDBOX.findall(text))):
                fid = "h:" + hashlib.sha256(f"{sid}|{mid}|{path}".encode()).hexdigest()[:32]
                akey = self._artifact(fid, _kind(None, path), "sandbox_link", name=PurePosixPath(path).name,
                                      name_source="path", status="path_only")
                self._link(akey, mkey, session_key, "sandbox_link", i)
                n_art += 1
        if n_art:
            self.conn.execute("UPDATE messages SET n_artifacts=? WHERE message_key=?", (n_art, mkey))
        return mkey

    # --- artifacts ---
    def _artifact(self, fid, kind, origin, name=None, mime=None, size=None, raw=None, name_source=None,
                  status=None, project_key=None, created_at=None, text_content=None, sha=None) -> int:
        row = self.conn.execute("SELECT artifact_key, name FROM artifacts WHERE platform=? AND platform_file_id=?",
                                (self.platform, fid)).fetchone()
        if row:
            if not row["name"] and name:
                self.conn.execute("UPDATE artifacts SET name=?, name_source=? WHERE artifact_key=?",
                                  (name, name_source or "export", row["artifact_key"]))
            self.held.add(("artifacts", row["artifact_key"]))
            return row["artifact_key"]
        sha = sha or self.dat.get(fid)
        if not name and f"{fid}.dat" in self.asset_names:
            name, name_source = self.asset_names[f"{fid}.dat"], "asset_names"
        if status is None:
            status = "present" if sha else "missing"
        cur = self.conn.execute(
            "INSERT INTO artifacts (platform, platform_file_id, kind, origin, name, name_source, mime, size, sha256, "
            "status, project_key, created_at, raw_json, first_import_id, text_content) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (self.platform, fid, kind, origin, name, name_source or ("export" if name else None), mime, size, sha, status,
             project_key, created_at, db.dumps(raw) if raw else None, self.import_id, text_content))
        self.counts["artifacts_new"] += 1
        self.held.add(("artifacts", cur.lastrowid))
        return cur.lastrowid

    def _hold_message(self, mkey):
        """A message this export holds again, with the artifacts linked to it (order 012: they were left out)."""
        self.held.add(("messages", mkey))
        for (akey,) in self.conn.execute("SELECT DISTINCT artifact_key FROM artifact_links WHERE message_key=?",
                                         (mkey,)):
            self.held.add(("artifacts", akey))

    def _link(self, akey, mkey, skey, kind, ordinal):
        self.conn.execute("INSERT OR IGNORE INTO artifact_links VALUES (?,?,?,?,?)", (akey, mkey, skey, kind, ordinal))

    # --- group chats and side files ---
    def _group_chats(self):
        data = self._json("group_chats.json")
        chats = data.get("chats") if isinstance(data, dict) else data if isinstance(data, list) else []
        for ch in chats or []:
            if not isinstance(ch, dict) or not ch.get("id"):
                continue
            msgs = [m for m in ch.get("messages") or [] if isinstance(m, dict)]
            raw = {**ch, "messages": [{"$harvest_message": m.get("id")} for m in msgs]}
            skey = self._session(ch["id"], "group_chat", ch.get("name"), _num(ch.get("created_at")),
                                 _num(ch.get("updated_at")), _iso(ch.get("created_at")), _iso(ch.get("updated_at")),
                                 None, None, None, None, None, None, raw)
            for seq, m in enumerate(sorted(msgs, key=lambda m: str(m.get("created_at") or ""))):
                raw_js = db.dumps(m)
                sha = db.sha256_text(raw_js)
                row = self.conn.execute("SELECT raw_sha256, message_key FROM messages WHERE session_key=? AND "
                                        "platform_message_id=?", (skey, m.get("id"))).fetchone()
                if row:
                    self._keep("messages", f"{self.platform}:{ch['id']}:{m.get('id')}", raw_js, sha, row[0])
                    self.held.add(("messages", row[1]))
                    continue
                text = m.get("text") if isinstance(m.get("text"), str) else ""
                cur = self.conn.execute(
                    "INSERT INTO messages (session_key, platform_message_id, seq, role, channel, content_type, "
                    "created_at, created_epoch, text, chars, n_parts, raw_json, raw_sha256, first_import_id) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (skey, m.get("id"), seq, m.get("role") or "", "said", "group_chat_text", _iso(m.get("created_at")),
                     _num(m.get("created_at")), text, len(text), 1, raw_js, sha, self.import_id))
                self.conn.execute("INSERT INTO message_parts VALUES (?,?,?,?,?,?)",
                                  (cur.lastrowid, 0, "text", text, None, None))
                self.held.add(("messages", cur.lastrowid))
                self.counts["messages_new"] += 1

    def _side_files(self):
        for fname, rtype in SIDE_FILES.items():
            data = self._json(fname)
            if data is None:
                continue
            items = data if isinstance(data, list) else [data]
            for i, item in enumerate(items):
                rid = None
                if isinstance(item, dict):
                    rid = item.get("file_id") if rtype == "library_file" else None
                    rid = rid or (item.get("id") if isinstance(item.get("id"), str) else None)
                rid = rid or f"{fname}#{i}:" + db.sha256_text(db.dumps(item))[:16]
                sid = item.get("conversation_id") if isinstance(item, dict) else None
                skey = None
                if isinstance(sid, str):
                    r = self.conn.execute("SELECT session_key FROM sessions WHERE platform=? AND platform_session_id=?",
                                          (self.platform, sid)).fetchone()
                    skey = r[0] if r else None
                raw_js = db.dumps(item)
                sha = db.sha256_text(raw_js)
                row = self.conn.execute("SELECT raw_sha256 FROM side_records WHERE platform=? AND record_type=? AND "
                                        "record_id=?", (self.platform, rtype, rid)).fetchone()
                if row:
                    self._keep("side_records", f"{self.platform}:{rtype}:{rid}", raw_js, sha, row[0])
                else:
                    self.conn.execute("INSERT INTO side_records VALUES (?,?,?,?,?,?,?,?)",
                                      (self.platform, rtype, rid, skey, raw_js, sha, int(rtype == "user"), self.import_id))
                if rtype == "library_file" and isinstance(item, dict) and item.get("file_id"):
                    self._library_file(item)

    def _library_file(self, f):
        gizmo = f.get("gizmo_id")
        is_project = bool(f.get("is_project")) or (isinstance(gizmo, str) and gizmo.startswith("g-p-"))
        pkey = self._project(gizmo) if isinstance(gizmo, str) and gizmo.startswith("g-p-") else None
        akey = self._artifact(f["file_id"], _kind(f.get("mime_type"), f.get("file_name")),
                              "project_file" if is_project else "library", name=f.get("file_name"),
                              mime=f.get("mime_type"), size=f.get("file_size_bytes"), raw=f, name_source="library",
                              project_key=pkey, created_at=f.get("created_at"))
        tid, mid = f.get("origination_thread_id"), f.get("origination_message_id")
        if tid and mid:
            r = self.conn.execute("SELECT m.message_key, m.session_key FROM messages m JOIN sessions s USING "
                                  "(session_key) WHERE s.platform=? AND s.platform_session_id=? AND "
                                  "m.platform_message_id=?", (self.platform, tid, mid)).fetchone()
            if r:
                self._link(akey, r[0], r[1], "origin_message", 0)

    def _manifest_check(self):
        man = self._json("export_manifest.json")
        files = man.get("export_files") if isinstance(man, dict) else None
        if not isinstance(files, list):
            return
        listed = {f.get("path") for f in files if isinstance(f, dict)}
        for p in sorted(x for x in listed if isinstance(x, str)):
            if p not in self.members and p != "export_manifest.json":
                self.find(p, "missing_file", "listed in export_manifest.json, not in the zip", "warn")

    def _write_findings(self):
        for (path, finding, detail, severity), n in self.findings.items():
            self.conn.execute("INSERT OR REPLACE INTO shape_findings VALUES (?,?,?,?,?,?)",
                              (self.import_id, path, finding, detail, n, severity))

    def totals(self) -> dict:
        q = lambda sql, *a: self.conn.execute(sql, a).fetchone()[0]
        t = {
            "sessions_chat": q("SELECT COUNT(*) FROM sessions WHERE kind='chat'"),
            "sessions_group_chat": q("SELECT COUNT(*) FROM sessions WHERE kind='group_chat'"),
            "messages": q("SELECT COUNT(*) FROM messages m JOIN sessions s USING (session_key) WHERE s.kind='chat'"),
            "messages_group_chat": q("SELECT COUNT(*) FROM messages m JOIN sessions s USING (session_key) "
                                     "WHERE s.kind='group_chat'"),
            "projects": q("SELECT COUNT(*) FROM projects"),
            "sessions_in_project": q("SELECT COUNT(*) FROM sessions WHERE project_key IS NOT NULL"),
            "voice_messages": q("SELECT COUNT(*) FROM messages WHERE is_voice=1"),
            "voice_messages_empty_text": q("SELECT COUNT(*) FROM messages WHERE is_voice=1 AND text=''"),
            "export_members": q("SELECT COUNT(*) FROM export_members WHERE import_id=?", self.import_id),
            "export_members_dat": q("SELECT COUNT(*) FROM export_members WHERE import_id=? AND member_path LIKE "
                                    "'%.dat'", self.import_id),
            "library_records": q("SELECT COUNT(*) FROM side_records WHERE record_type='library_file'"),
            "artifacts": q("SELECT COUNT(*) FROM artifacts"),
            "artifacts_missing": q("SELECT COUNT(*) FROM artifacts WHERE status='missing'"),
            "unknown_channel_messages": q("SELECT COUNT(*) FROM messages WHERE channel='unknown'"),
        }
        for r in self.conn.execute("SELECT role, COUNT(*) FROM messages m JOIN sessions s USING (session_key) "
                                   "WHERE s.kind='chat' GROUP BY role"):
            t[f"messages_{r[0] or 'none'}"] = r[1]
        for r in self.conn.execute("SELECT channel, COUNT(*) FROM messages GROUP BY channel"):
            t[f"channel_{r[0]}"] = r[1]
        for label, kinds in (("asset_pointers", "'asset_pointer','audio_pointer','video_pointer'"),
                             ("attachment_ids", "'attached'")):
            r = self.conn.execute(
                f"SELECT COUNT(DISTINCT a.artifact_key), COUNT(DISTINCT CASE WHEN a.status='missing' THEN "
                f"a.artifact_key END) FROM artifacts a JOIN artifact_links l USING (artifact_key) "
                f"WHERE l.link_kind IN ({kinds})").fetchone()
            t[f"{label}_distinct"], t[f"{label}_missing"] = r[0], r[1]
        return t


def print_report(conn, import_id, counts):
    print(f"import {import_id}: done")
    for k in sorted(counts):
        print(f"  {k}: {counts[k]:,}" if isinstance(counts[k], int) else f"  {k}: {counts[k]}")
    rows = conn.execute("SELECT severity, finding, path, detail, n_seen FROM shape_findings WHERE import_id=? "
                        "ORDER BY severity DESC, finding, path", (import_id,)).fetchall()
    print(f"shape findings: {len(rows)}")
    for r in rows:
        print(f"  [{r['severity']}] {r['finding']} {r['path']} {r['detail']} (x{r['n_seen']})")


# --- small helpers ---------------------------------------------------------------------

def _num(x):
    if isinstance(x, (int, float)) and not isinstance(x, bool):
        return float(x)
    if isinstance(x, str):
        try:
            return datetime.fromisoformat(x.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def _iso(x):
    e = _num(x)
    return datetime.fromtimestamp(e, timezone.utc).isoformat(timespec="seconds") if e is not None else None


def _flag(x):
    return None if x is None else int(bool(x))


def _kind(mime, name):
    mime = mime or ""
    ext = PurePosixPath(name or "").suffix.lower()
    if mime.startswith("image/") or ext in {".png", ".jpg", ".jpeg", ".gif", ".webp"}:
        return "image"
    if mime.startswith("audio/"):
        return "audio"
    if mime.startswith("video/"):
        return "video"
    if mime == "application/pdf" or ext == ".pdf":
        return "pdf"
    if ext in {".ppt", ".pptx"}:
        return "deck"
    if ext in {".xls", ".xlsx", ".csv"}:
        return "spreadsheet"
    if ext in {".doc", ".docx"}:
        return "document"
    if ext in {".py", ".js", ".ts", ".sh", ".sql", ".json", ".html", ".css"}:
        return "code"
    if ext in {".zip", ".tar", ".gz"}:
        return "archive"
    if mime.startswith("text/") or ext in {".txt", ".md"}:
        return "text"
    return "other"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("zip", nargs="*", help="export zip(s), ChatGPT or Claude (default: the newest zip with "
                    "conversations in the recipe's zip folder)")
    ap.add_argument("--db", help="harvest.db (default ~/HarvestLibrary/harvest.db, or HARVEST_DB); the derived file sits beside it")
    ap.add_argument("--recipe", help="recipe file (for the zip folder)")
    a = ap.parse_args(argv)
    recipe = db.load_recipe(a.recipe)
    if a.zip:
        zpaths = [Path(z).expanduser() for z in a.zip]
    else:
        folder = db.zip_folder(recipe)
        zpath = newest_zip(folder)
        if zpath is None:
            print(f"no zip with conversations-*.json in {folder}", file=sys.stderr)
            return 1
        zpaths = [zpath]
    from harvest_db import import_claude
    conn = db.connect(db.db_path(a.db))
    try:
        for zpath in zpaths:   # one zip, one import (order 012)
            cls = import_claude.ClaudeImporter if import_claude.is_claude(zpath) else Importer
            print(f"reading {zpath} ({cls.platform})")
            cls(conn, zpath).run()
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
