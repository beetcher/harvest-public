"""Invented export folders for the order 002 catalog tests. Shapes mirror docs/build-orders/002-export-inventory.md.

build_tree(base) writes three roots under base and returns their paths:

  chatgpt/  two conversation files, media/ with a byte-identical copy, an orphan and a file only the
            library knows; library, asset names, manifest, feedback, shared, group chats, account, ads
  claude/   six categories each unzipped beside its zip: conversations, projects (one empty),
            memories, routines, account and login history, frames
  mca/      MyChatArchive copies: the Claude file byte-identical, the ChatGPT one laid out differently

Session gA and gB both hold a message with id "m1", each with a different attachment (rule 1). gA has a
retried branch whose off-path message carries an attachment (rule 2). gA also points at file_missing,
which is not on disk. Everything is invented.
"""

import json
import zipfile
from pathlib import Path


def _write(path: Path, obj, indent=None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=indent), encoding="utf-8")
    return path


def _node(nid, parent, role, t, parts, meta=None, children=()):
    return {"id": nid, "parent": parent, "children": list(children), "message": {
        "id": nid, "author": {"role": role, "name": None}, "create_time": t,
        "content": {"content_type": "multimodal_text" if any(isinstance(p, dict) for p in parts) else "text",
                    "parts": parts},
        "metadata": meta or {}, "status": "finished_successfully", "recipient": "all"}}


def chatgpt_sessions() -> list[dict]:
    a = {
        "root": {"id": "root", "message": None, "parent": None, "children": ["m1"]},
        "m1": _node("m1", "root", "user", 1000.0, ["here is the receipt"],
                    {"attachments": [{"id": "file_aaa", "name": "receipt.png", "library_file_id": "lib_aaa"}]},
                    ["m2", "m2b"]),
        "m2": _node("m2", "m1", "assistant", 1001.0,
                    [{"content_type": "image_asset_pointer", "asset_pointer": "sediment://file_bbb", "size_bytes": 4},
                     "a drawing"],
                    {"content_references": [{"id": "file_missing", "type": "file"}, {"id": "turn0search0"}]},
                    ["m3"]),
        "m2b": _node("m2b", "m1", "user", 1001.5, ["try again with this one"],
                     {"attachments": [{"id": "file_eee", "name": "draft.pdf"}]}),
        "m3": _node("m3", "m2", "user", 1002.0,
                    [{"content_type": "audio_transcription", "text": "hello"},
                     {"content_type": "real_time_user_audio_video_asset_pointer",
                      "audio_asset_pointer": {"asset_pointer": "file-service://file-ccc"}}]),
    }
    b = {
        "root": {"id": "root", "message": None, "parent": None, "children": ["m1"]},
        "m1": _node("m1", "root", "user", 2000.0, ["second chat, same message id"],
                    {"attachments": [{"id": "file_fff", "name": "notes.txt"}]}),
    }
    return [
        {"id": "gA", "conversation_id": "gA", "title": "Receipts", "create_time": 1000.0, "update_time": 1002.0,
         "current_node": "m3", "conversation_template_id": "g-p-abc123", "mapping": a},
        {"id": "gB", "conversation_id": "gB", "title": "Notes", "create_time": 2000.0, "update_time": 2000.0,
         "current_node": "m1", "conversation_template_id": None, "mapping": b},
    ]


MEDIA = {
    "file_aaa": b"\x89PNG\r\n\x1a\n receipt",
    "file_bbb": b"\xff\xd8\xff drawing",
    "file-ccc": b"OggS audio",
    "file_eee": b"%PDF draft",
    "file_fff": b"plain notes",
    "file_dup": b"\x89PNG\r\n\x1a\n receipt",   # byte-identical to file_aaa, known only to the library
    "file_lib": b"library only",
    "file_orphan": b"nobody points at me",
}


def claude_sessions() -> list[dict]:
    def m(uid, sender, text, parent, files=(), atts=(), extra_block=None):
        content = [{"type": "text", "text": text, "start_timestamp": "2026-03-01T10:00:00Z", "citations": []}]
        if extra_block:
            content.append(extra_block)
        return {"uuid": uid, "text": text, "content": content, "sender": sender,
                "created_at": "2026-03-01T10:00:00Z", "updated_at": "2026-03-01T10:00:00Z",
                "attachments": list(atts), "files": list(files), "parent_message_uuid": parent}
    return [{
        "uuid": "c1", "name": "Shelf plans", "summary": "", "created_at": "2026-03-01T10:00:00Z",
        "updated_at": "2026-03-01T10:01:00Z", "account": {"uuid": "acct-1"},
        "chat_messages": [
            m("cm1", "human", "plans attached", "00000000-0000-4000-8000-000000000000",
              files=[{"file_uuid": "fu-1", "file_name": "shelf.jpg"}],
              atts=[{"file_name": "cut-list.txt", "file_size": 12, "file_type": "txt",
                     "extracted_content": "2x4 x 6"}]),
            m("cm2", "assistant", "here is the page", "cm1",
              extra_block={"type": "tool_result", "name": "publish", "content": [],
                           "display_content": {"published_artifact_id": "frame-1"}}),
        ]}]


def _zip(path: Path, base: Path, members: list[Path]) -> None:
    with zipfile.ZipFile(path, "w") as z:
        for p in members:
            z.write(p, p.relative_to(base).as_posix())


def build_tree(base: Path) -> dict[str, Path]:
    base = Path(base)
    gpt = base / "chatgpt"
    sessions = chatgpt_sessions()
    _write(gpt / "conversations-000.json", sessions[:1])
    _write(gpt / "conversations-001.json", sessions[1:])
    for fid, data in MEDIA.items():
        (gpt / "media").mkdir(parents=True, exist_ok=True)
        (gpt / "media" / f"{fid}.dat").write_bytes(data)
    _write(gpt / "library_files.json", [
        {"id": {"id": "lib_aaa", "partition_key": "p"}, "file_id": "file_aaa", "file_name": "receipt.png",
         "mime_type": "image/png", "file_size_bytes": 16, "is_project": False,
         "origination_thread_id": "gA", "origination_message_id": "m1"},
        # rule 1 for the library: message id m1 is in gA and gB; this entry belongs to gB
        {"id": {"id": "lib_dup", "partition_key": "p"}, "file_id": "file_dup", "file_name": "copy.png",
         "mime_type": "image/png", "file_size_bytes": 16, "is_project": True, "gizmo_id": "g-p-abc123",
         "origination_thread_id": "gB", "origination_message_id": "m1"},
        {"id": {"id": "lib_lib", "partition_key": "p"}, "file_id": "file_lib", "file_name": "kept.txt",
         "mime_type": "text/plain", "file_size_bytes": 12},
        {"id": {"id": "lib_gone", "partition_key": "p"}, "file_id": "file_gone", "file_name": "expired.txt"},
    ])
    _write(gpt / "conversation_asset_file_names.json",
           {"file_aaa.dat": "receipt.png", "file_bbb.dat": "drawing.jpg", "file_eee.dat": "draft.pdf"})
    _write(gpt / "export_manifest.json", {
        "export_files": [{"path": f"{fid}.dat", "size_bytes": len(d)} for fid, d in MEDIA.items()]
                        + [{"path": "conversations-000.json", "size_bytes": None},
                           {"path": "conversations-001.json", "size_bytes": None}],
        "logical_files": {"media": {"files": [f"{fid}.dat" for fid in MEDIA], "sharded": False}},
        "manifest_file": "export_manifest.json", "version": 1})
    _write(gpt / "message_feedback.json", [
        {"id": "m2", "conversation_id": "gA", "rating": "thumbsUp", "content": "{}",
         "create_time": "2026-01-01", "update_time": "2026-01-01", "user_id": "user-x", "workspace_id": None}])
    _write(gpt / "shared_conversations.json", [
        {"id": "share-1", "conversation_id": "gA", "title": "Receipts", "is_anonymous": True}])
    _write(gpt / "group_chats.json", {"chats": [
        {"id": "gc1", "name": "Trip", "created_at": "2026-01-02", "members": [{"id": "user-x"}],
         "messages": [{"id": "gm1", "role": "user", "text": "hi all", "created_at": "2026-01-02",
                       "attachments": []}]}]})
    _write(gpt / "user.json", {"id": "user-x", "email": "someone@example.invalid", "chatgpt_plus_user": True,
                               "birth_year": 1900})
    _write(gpt / "user_settings.json", [{"user_id": "user-x", "settings": {"theme": "dark"}}])
    _write(gpt / "ads.json", {"ads_profile": [{"profile_version": 1}], "ad_hides": [], "reported_ads": [],
                              "ad_history": []})
    _write(gpt / "sectioned_conversations.json", [])

    cl = base / "claude"
    convo = _write(cl / "conversations" / "conversations.json", claude_sessions())
    _zip(cl / "conversations" / "conversations-1.zip", cl / "conversations", [convo])
    projects = [
        _write(cl / "projects" / "projects" / "p-1.json", {
            "uuid": "p-1", "name": "Garage", "description": "", "is_private": True, "is_starter_project": False,
            "prompt_template": "Keep answers short.", "created_at": "2026-01-01", "updated_at": "2026-01-02",
            "creator": {"uuid": "acct-1", "full_name": "Sample Person"},
            "docs": [{"uuid": "d-1", "filename": "notes/plan.md", "content": "# plan", "created_at": "2026-01-01"}]}),
        _write(cl / "projects" / "projects" / "p-2.json", {
            "uuid": "p-2", "name": "Empty", "description": "", "is_private": True, "is_starter_project": True,
            "prompt_template": "", "created_at": "2026-01-01", "updated_at": "2026-01-01",
            "creator": {"uuid": "acct-1", "full_name": "Sample Person"}, "docs": []}),
    ]
    _zip(cl / "projects" / "projects-1.zip", cl / "projects", projects)
    mem = _write(cl / "memories" / "memories" / "acct-1.json", {
        "conversations_memory": "likes short answers", "project_memories": {"p-1": "garage is 20x22"},
        "memory_files": [{"path": "/memories/x/notes.md", "content": "n", "updated_at": "2026-01-01"}],
        "account_uuid": "acct-1"})
    _zip(cl / "memories" / "memories-1.zip", cl / "memories", [mem])
    ccc = [
        _write(cl / "claude_code_cloud" / "claude_code_cloud" / "routines.json", {"claude_code_cloud": [
            {"routine_id": "rt_1", "agent_id": None, "name": "Weekly", "prompt": "check", "prompt_withheld": False,
             "enabled": False, "schedule": {"cron": None, "run_once_at": "2026-01-03"},
             "created_at": "2026-01-01", "updated_at": "2026-01-01", "ended_at": "2026-01-04"}]}),
        _write(cl / "claude_code_cloud" / "claude_code_cloud" / "routine_runs.json", {"claude_code_cloud": [
            {"routine_id": "rt_1", "scheduled_for": "2026-01-03", "started_at": "2026-01-03",
             "finished_at": "2026-01-03", "status": "ok", "session_id": "session_1"}]}),
    ]
    _zip(cl / "claude_code_cloud" / "claude_code_cloud-1.zip", cl / "claude_code_cloud", ccc)
    lm = [
        _write(cl / "light_metadata" / "users.json", [{"uuid": "acct-1", "full_name": "Sample Person",
                                                        "email_address": "sample@example.invalid",
                                                        "verified_phone_number": None}]),
        _write(cl / "light_metadata" / "login_history.json", {"login_events": [
            {"account_uuid": "acct-1", "timestamp": "2026-01-01", "ip_address": "192.0.2.1",
             "user_agent": {}, "method": "email", "location_info": {"country": "XX"}}]}),
    ]
    _zip(cl / "light_metadata" / "light_metadata-1.zip", cl / "light_metadata", lm)
    fr = cl / "frames" / "artifacts" / "frame-1"
    frames = [
        _write(fr / "artifact.json", {"id": "frame-1", "kind": "page", "visibility": "private",
                                      "versions": [{"id": "1-v1", "title": "Shelves", "created_at": "2026-03-01"}],
                                      "owner_account": "acct-1", "updated_at": "2026-03-01",
                                      "active_version": "1-v1"}),
        _write(fr / "comments.json", [{"resolved": False, "tab": "main", "quoted_text": "x",
                                       "comments": [{"body": "nice", "created_at": "2026-03-02"}]}]),
    ]
    page = fr / "versions" / "1-v1" / "page.md"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text("# Shelves\n", encoding="utf-8")
    font = fr / "versions" / "1-v1" / "artifact-type" / "fonts" / "inter.woff2"
    font.parent.mkdir(parents=True, exist_ok=True)
    font.write_bytes(b"wOF2font")
    ref = _write(fr / "versions" / "1-v1" / "artifact-type" / "reference" / "google-fonts-families.json", ["Inter"])
    import hashlib
    files_json = _write(fr / "versions" / "1-v1.files.json", {"files": [
        {"original_path": "a/b/page.md", "exported_as": "versions/1-v1/page.md",
         "sha256": hashlib.sha256(page.read_bytes()).hexdigest(), "size_bytes": page.stat().st_size,
         "mime_type": "text/markdown"}]})
    frames += [page, font, ref, files_json]
    _zip(cl / "frames" / "frames-1.zip", cl / "frames", frames)

    mca = base / "mca"
    (mca / "claude").mkdir(parents=True, exist_ok=True)
    (mca / "claude" / "conversations.json").write_bytes(convo.read_bytes())
    _write(mca / "chatgpt" / "conversations.json", sessions, indent=1)
    return {"chatgpt": gpt, "claude": cl, "mca": mca}


# --- order 003 ------------------------------------------------------------------------
# build_tree_003 builds the tree above and adds to it, so the order 002 tests keep their own tree.

def chatgpt_session_c() -> dict:
    """gC: a message whose file mentions sit where order 002 did not read (order 003, leftover 1)."""
    mapping = {
        "root": {"id": "root", "message": None, "parent": None, "children": ["n0"]},
        # an uploaded image shows twice on its message, as a named attachment and as an unnamed image pointer:
        # the image's name comes from the asset names even though a pointer to the same file has a name
        "n0": _node("n0", "root", "user", 2999.0,
                    [{"content_type": "image_asset_pointer", "asset_pointer": "sediment://file_aaa", "size_bytes": 16},
                     "the receipt again"],
                    {"attachments": [{"id": "file_aaa", "name": "receipt.png"}],
                     # one item that resolves both directly and through the library: counted once
                     "content_references": [{"type": "grouped_files", "items": [
                         {"id": "file_itemlib0001", "library_file_id": "lib_itemlib"}]}]},
                    ["n1"]),
        "n1": _node("n1", "n0", "assistant", 3000.0, ["see the spec and the cited file"], {
            "content_references": [
                {"type": "grouped_files", "items": [
                    {"id": "file_item0000000001", "title": "spec.pdf"},
                    {"id": "turn0news3", "title": "not a file"},
                    {"library_file_id": "lib_itemlib", "title": "from the library"}]}],
            "conversation_context_citation_metadata": [
                {"citation": {"url": "internal://citations/file-cite0000000001?part=2", "title": "notes"}},
                {"citation": {"url": "https://example.invalid/file-service/page"}}]}),
    }
    return {"id": "gC", "conversation_id": "gC", "title": "Spec", "create_time": 3000.0, "update_time": 3000.0,
            "current_node": "n1", "conversation_template_id": None, "mapping": mapping}


MEDIA_003 = {
    "file_item0000000001": b"%PDF spec",
    "file-cite0000000001": b"cited notes",
    "file_itemlib0001": b"library item",
}

CLAUDE_SUMMARY = ("We planned the garage shelving: cedar boards, sixteen inch spacing, and a router "
                  "for the dados.")


def claude_sessions_003() -> list[dict]:
    base = claude_sessions()

    def m(uid, sender, text, parent, t):
        return {"uuid": uid, "text": text, "content": [{"type": "text", "text": text, "citations": [],
                                                         "start_timestamp": t}],
                "sender": sender, "created_at": t, "updated_at": t, "attachments": [], "files": [],
                "parent_message_uuid": parent}
    c2 = {"uuid": "c2", "name": "Garage shelving", "summary": CLAUDE_SUMMARY, "created_at": "2026-04-01T09:00:00Z",
          "updated_at": "2026-04-01T09:30:00Z", "account": {"uuid": "acct-1"}, "chat_messages": [
              m("c2m1", "human", "what wood for garage shelves", "00000000-0000-4000-8000-000000000000",
                "2026-04-01T09:00:00Z"),
              m("c2m2", "assistant", "cedar holds up in a damp garage", "c2m1", "2026-04-01T09:01:00Z"),
              m("c2m3", "human", "and how far apart", "c2m2", "2026-04-01T09:02:00Z"),
              m("c2m4", "assistant", "sixteen inches, on the studs", "c2m3", "2026-04-01T09:03:00Z")]}
    c3 = {"uuid": "c3", "name": "Blank summary", "summary": "   ", "created_at": "2026-04-02T09:00:00Z",
          "updated_at": "2026-04-02T09:01:00Z", "account": {"uuid": "acct-1"}, "chat_messages": [
              m("c3m1", "human", "hello", "00000000-0000-4000-8000-000000000000", "2026-04-02T09:00:00Z")]}
    c4 = {"uuid": "c4", "name": "Empty chat", "summary": "", "created_at": "2026-04-03T09:00:00Z",
          "updated_at": "2026-04-03T09:00:00Z", "account": {"uuid": "acct-1"}, "chat_messages": []}
    return base + [c2, c3, c4]


def build_tree_003(base: Path) -> dict[str, Path]:
    roots = build_tree(base)
    gpt, cl, mca = roots["chatgpt"], roots["claude"], roots["mca"]
    _write(gpt / "conversations-002.json", [chatgpt_session_c()])
    for fid, data in MEDIA_003.items():
        (gpt / "media" / f"{fid}.dat").write_bytes(data)
    lib = json.loads((gpt / "library_files.json").read_text(encoding="utf-8"))
    lib += [
        # leftover 2: gA's m1 again, a different file; m1 is also in gB, which was stored last
        {"id": {"id": "lib_a2"}, "file_id": "file_a2", "file_name": "second.txt",
         "origination_thread_id": "gA", "origination_message_id": "m1"},
        {"id": {"id": "lib_item"}, "file_id": "file_item0000000001", "file_name": "spec.pdf"},
        {"id": {"id": "lib_cite"}, "file_id": "file-cite0000000001", "file_name": "notes.txt"},
        {"id": {"id": "lib_itemlib"}, "file_id": "file_itemlib0001", "file_name": "item.txt"},
    ]
    _write(gpt / "library_files.json", lib)
    # the manifest lists every file at its exact path (media without the media/ prefix) except itself,
    # plus a same-named file at a path that is not on disk (leftover 4)
    listed = []
    for p in sorted(gpt.rglob("*")):
        rel = p.relative_to(gpt).as_posix()
        if p.is_file() and rel != "export_manifest.json":
            listed.append({"path": rel[len("media/"):] if rel.startswith("media/") else rel,
                           "size_bytes": p.stat().st_size})
    listed.append({"path": "sites/library_files.json", "size_bytes": 7})
    _write(gpt / "export_manifest.json", {"export_files": listed, "logical_files": {
        e["path"]: {"files": [e["path"]], "sharded": False} for e in listed},
        "manifest_file": "export_manifest.json", "version": 1})
    sessions = chatgpt_sessions() + [chatgpt_session_c()]
    _write(mca / "chatgpt" / "conversations.json", sessions, indent=1)
    convo = _write(cl / "conversations" / "conversations.json", claude_sessions_003())
    (cl / "conversations" / "conversations-1.zip").unlink()
    _zip(cl / "conversations" / "conversations-1.zip", cl / "conversations", [convo])
    (mca / "claude" / "conversations.json").write_bytes(convo.read_bytes())
    return roots


# --- Order 004: sessions for the summarizer ---------------------------------------------------------------

MARKER = "ZEBRAMARKER"   # in every message and title below: it must never show on screen or in a log
LONG_CHARS = 2500        # one gD message, over the 2,000-character cap
C5_MESSAGES = 70         # c5: 70 messages of 1,900 characters, more than one 120,000-character window
C5_CHARS = 1900


def _pad(head: str, n: int) -> str:
    return (head + " " + "lorem ipsum dolor " * (n // 18 + 1))[:n]


def chatgpt_sessions_004() -> list[dict]:
    """gD: a car repair and then tire sizes, with a long message, a system and a tool message, a retried
    branch and a confirmation. gE: only a system message, so nothing to summarize."""
    long_text = _pad(f"{MARKER} the caliper bolts take 30 newton metres", LONG_CHARS)
    d = {
        "root": {"id": "root", "message": None, "parent": None, "children": ["d1"]},
        "d1": _node("d1", "root", "user", 4000.0, [f"{MARKER} how do I fix the brake caliper"], children=["d2"]),
        "d2": _node("d2", "d1", "assistant", 4001.0, [long_text], children=["d3", "d3b"]),
        "d3b": _node("d3b", "d2", "user", 4001.5, [f"{MARKER} the retried question"]),
        "d3": _node("d3", "d2", "system", 4002.0, [f"{MARKER} system note"], children=["d4"]),
        "d4": _node("d4", "d3", "tool", 4003.0, [f"{MARKER} tool output"], children=["d5"]),
        "d5": _node("d5", "d4", "user", 4004.0, ["ok thanks"], children=["d6"]),
        "d6": _node("d6", "d5", "user", 4005.0, [f"{MARKER} and what tire size fits"], children=["d7"]),
        "d7": _node("d7", "d6", "assistant", 4006.0, [f"{MARKER} 225/45R17 fits that rim"]),
    }
    e = {
        "root": {"id": "root", "message": None, "parent": None, "children": ["e1"]},
        "e1": _node("e1", "root", "system", 5000.0, [f"{MARKER} system only"]),
    }
    return [
        {"id": "gD", "conversation_id": "gD", "title": f"{MARKER} brakes and tires", "create_time": 4000.0,
         "update_time": 4006.0, "current_node": "d7", "conversation_template_id": None, "mapping": d},
        {"id": "gE", "conversation_id": "gE", "title": f"{MARKER} system only", "create_time": 5000.0,
         "update_time": 5000.0, "current_node": "e1", "conversation_template_id": None, "mapping": e},
    ]


def claude_session_c5() -> dict:
    msgs, parent = [], "00000000-0000-4000-8000-000000000000"
    for i in range(1, C5_MESSAGES + 1):
        t = f"2026-05-01T{10 + i // 60:02d}:{i % 60:02d}:00Z"
        text = _pad(f"{MARKER} step {i} of the long build", C5_CHARS)
        msgs.append({"uuid": f"c5m{i}", "text": text,
                     "content": [{"type": "text", "text": text, "citations": [], "start_timestamp": t}],
                     "sender": "human" if i % 2 else "assistant", "created_at": t, "updated_at": t,
                     "attachments": [], "files": [], "parent_message_uuid": parent})
        parent = f"c5m{i}"
    return {"uuid": "c5", "name": f"{MARKER} long build log", "summary": "", "created_at": "2026-05-01T10:01:00Z",
            "updated_at": "2026-05-01T11:10:00Z", "account": {"uuid": "acct-1"}, "chat_messages": msgs}


def build_tree_004(base: Path) -> dict[str, Path]:
    """The order 003 tree plus gD and gE (a third ChatGPT file) and c5 (added to the Claude file)."""
    roots = build_tree_003(base)
    gpt, cl, mca = roots["chatgpt"], roots["claude"], roots["mca"]
    _write(gpt / "conversations-003.json", chatgpt_sessions_004())
    convo = _write(cl / "conversations" / "conversations.json", claude_sessions_003() + [claude_session_c5()])
    (cl / "conversations" / "conversations-1.zip").unlink()
    _zip(cl / "conversations" / "conversations-1.zip", cl / "conversations", [convo])
    (mca / "claude" / "conversations.json").write_bytes(convo.read_bytes())
    return roots
