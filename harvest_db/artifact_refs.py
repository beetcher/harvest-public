"""Pull artifact references out of one raw message. Pure functions, no I/O.

An artifact is a file, image or deck that was uploaded by Todd or produced (or presented) by the
assistant. The raw exports keep these as attachments, image pointers, file blocks, Claude's
create_file / present_files tool calls, and sandbox links inside ChatGPT's text. archive.db
keeps none of them.

Each reference is a dict: source, name, mime, size, file_ref (the export's own file id), path,
text (file text when the export holds it), kind_hint. Direction (uploaded or produced) and the
message it belongs to are added by the caller.
"""

import posixpath
import re
from urllib.parse import unquote

SANDBOX_RE = re.compile(r"sandbox:/[^\s)\]>\"'`]+")


def _ref(source, **kw) -> dict:
    d = {"source": source, "name": None, "mime": None, "size": None, "file_ref": None,
         "path": None, "text": None, "kind_hint": None}
    d.update(kw)
    return d


def _base(path: str | None) -> str | None:
    if not path:
        return None
    b = posixpath.basename(unquote(path).rstrip("/"))
    return b or None


def chatgpt_refs(message: dict) -> list[dict]:
    refs = []
    meta = message.get("metadata") or {}
    for at in meta.get("attachments") or []:
        if isinstance(at, dict):
            refs.append(_ref("attachment", name=at.get("name"), mime=at.get("mime_type"),
                             size=at.get("size"), file_ref=at.get("id")))
    content = message.get("content") or {}
    parts = content.get("parts") if isinstance(content, dict) else None
    text_parts = []
    for p in parts or []:
        if isinstance(p, dict):
            if p.get("content_type") == "image_asset_pointer":
                ptr = p.get("asset_pointer") or ""
                refs.append(_ref("image", file_ref=ptr.split("://", 1)[-1] or None,
                                 size=p.get("size_bytes"), kind_hint="image"))
        elif isinstance(p, str):
            text_parts.append(p)
    seen = set()
    for link in SANDBOX_RE.findall("\n".join(text_parts)):
        path = link[len("sandbox:"):]
        if path in seen:
            continue
        seen.add(path)
        refs.append(_ref("sandbox_link", name=_base(path), path=path))
    return refs


def claude_refs(msg: dict) -> list[dict]:
    refs = []
    for a in msg.get("attachments") or []:
        if isinstance(a, dict):
            refs.append(_ref("attachment", name=a.get("file_name"), mime=a.get("file_type"),
                             size=a.get("file_size"), text=a.get("extracted_content")))
    for f in msg.get("files") or []:
        if isinstance(f, dict):
            refs.append(_ref("file", name=f.get("file_name"), file_ref=f.get("file_uuid")))
    for b in msg.get("content") or []:
        if not isinstance(b, dict):
            continue
        t = b.get("type")
        if t == "image":
            refs.append(_ref("image", kind_hint="image"))
        elif t == "document":
            refs.append(_ref("document", name=b.get("title") or None))
        elif t == "tool_use":
            inp = b.get("input") or {}
            if b.get("name") == "create_file":
                path = inp.get("path")
                refs.append(_ref("create_file", path=path, name=_base(path),
                                 text=inp.get("file_text")))
            elif b.get("name") == "present_files":
                for fp in inp.get("filepaths") or []:
                    if isinstance(fp, str):
                        refs.append(_ref("present_files", path=fp, name=_base(fp)))
    return refs


KINDS = {
    "deck": {"pptx", "ppt", "key", "potx", "odp"},
    "document": {"docx", "doc", "odt", "rtf", "dotx", "pages"},
    "spreadsheet": {"xlsx", "xls", "csv", "tsv", "ods", "numbers", "xlsm"},
    "pdf": {"pdf"},
    "image": {"png", "jpg", "jpeg", "gif", "webp", "heic", "heif", "svg", "bmp", "tif", "tiff"},
    "text": {"md", "txt", "markdown"},
    "web": {"html", "htm"},
    "code": {"py", "js", "ts", "tsx", "jsx", "json", "css", "sh", "sql", "yaml", "yml", "xml",
             "java", "c", "cpp", "go", "rs", "rb", "php", "ipynb", "toml"},
    "archive": {"zip", "tar", "gz", "tgz", "7z", "rar"},
    "audio": {"mp3", "wav", "m4a", "aac", "flac", "ogg"},
    "video": {"mp4", "mov", "avi", "mkv", "webm"},
}
EXT_KIND = {e: k for k, exts in KINDS.items() for e in exts}
MIME_KIND = (("image/", "image"), ("audio/", "audio"), ("video/", "video"),
             ("application/pdf", "pdf"), ("text/markdown", "text"), ("text/plain", "text"),
             ("text/html", "web"))


def ext_of(name: str | None) -> str | None:
    if not name or "." not in name:
        return None
    e = name.rsplit(".", 1)[-1].lower()
    return e if 1 <= len(e) <= 8 and e.isalnum() else None


def kind_of(name: str | None, mime: str | None, hint: str | None = None) -> str:
    e = ext_of(name)
    if e in EXT_KIND:
        return EXT_KIND[e]
    for prefix, kind in MIME_KIND:
        if mime and mime.lower().startswith(prefix):
            return kind
    if mime and ("presentation" in mime or "powerpoint" in mime):
        return "deck"
    if mime and ("wordprocessing" in mime or "msword" in mime):
        return "document"
    if mime and ("spreadsheet" in mime or "excel" in mime):
        return "spreadsheet"
    return hint or "other"


def group_key(ref: dict) -> str | None:
    """Same file mentioned twice (created, then presented) shares a key."""
    if ref.get("file_ref"):
        return "id:" + ref["file_ref"]
    n = ref.get("name") or _base(ref.get("path"))
    return "name:" + n.lower() if n else None
