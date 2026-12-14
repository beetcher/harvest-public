"""Read a Claude conversations.json into a plain shape, keeping everything it gives (order 017: the Claude half of
stn/readers.py, which harvest_db/import_claude.py uses). Each session and message keeps the platform's own JSON
(``raw``); the fields import_claude uses are pulled out as plain attributes. Nothing here writes anything.
"""

import datetime
import hashlib
import json
from dataclasses import dataclass, field

from harvest_db import artifact_refs

MESSAGE_MARK = "$harvest_message"   # in a session's raw JSON, stands where a message object was
CLAUDE = "anthropic"


@dataclass
class RawMessage:
    export_msg_id: str
    parent_export_msg_id: str | None
    role: str
    text: str                    # same text MyChatArchive would store
    epoch: float | None          # creation time; None when the export has none
    content_type: str            # ChatGPT content_type, or the Claude block types joined by "+"
    n_attachments: int = 0       # attachment records on the message (counted; all kept in raw)
    export_pos: int = 0          # where the file holds it (mapping order / list order)
    refs: list = field(default_factory=list)   # artifact references found on the message
    raw: dict = field(default_factory=dict)    # the platform's message object, verbatim
    fields: dict = field(default_factory=dict) # pulled-out platform fields (author_name, model_slug, ...)


@dataclass
class RawSession:
    platform: str                # anthropic (the old map's name for Claude)
    export_id: str               # the export's own conversation id
    title: str
    created_epoch: float | None
    updated_epoch: float | None
    summary: str                 # Claude's own summary field, when present
    source_file: str
    messages: list[RawMessage] = field(default_factory=list)   # in file order
    raw: dict = field(default_factory=dict)    # the session object, each message replaced by a mark
    fields: dict = field(default_factory=dict) # pulled-out platform fields (current_node, model_slug, ...)


def _fallback_id(obj, pos: int) -> str:
    """A message with no id of its own: stable from its position and contents."""
    blob = json.dumps(obj, sort_keys=True, ensure_ascii=False, default=str)
    return f"noid:{pos}:{hashlib.sha1(blob.encode()).hexdigest()}"


def _iso_epoch(value) -> float | None:
    try:
        return datetime.datetime.fromisoformat(
            (value or "").replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError, AttributeError):
        return None


def read_claude(data, source_file: str = "") -> list[RawSession]:
    if not isinstance(data, list):
        raise ValueError("Claude export should be a JSON array")
    out = []
    for convo in data:
        if not isinstance(convo, dict):
            continue
        s = RawSession(
            platform=CLAUDE,
            export_id=convo.get("uuid") or "",
            title=convo.get("name") or "",
            created_epoch=_iso_epoch(convo.get("created_at")),
            updated_epoch=_iso_epoch(convo.get("updated_at")),
            summary=convo.get("summary") or "",
            source_file=source_file,
            fields={"current_node": None, "model_slug": convo.get("model"), "is_archived": None},
        )
        skeleton_msgs = []
        msgs = convo.get("chat_messages")
        for pos, msg in enumerate(msgs if isinstance(msgs, list) else []):
            if not isinstance(msg, dict):
                skeleton_msgs.append(msg)
                continue
            mid = msg.get("uuid") or _fallback_id(msg, pos)
            skeleton_msgs.append({MESSAGE_MARK: mid})
            sender = (msg.get("sender") or "").lower()
            role = "user" if sender == "human" else sender if sender else "unknown"
            blocks = msg.get("content")
            if isinstance(blocks, list) and blocks:
                text = "\n".join(b.get("text", "") for b in blocks
                                 if isinstance(b, dict) and b.get("type") == "text")
                kinds = "+".join(dict.fromkeys(
                    b.get("type", "") for b in blocks if isinstance(b, dict)))
            else:
                text, kinds = msg.get("text", "") or "", ""
            atts = (msg.get("attachments") or []) + (msg.get("files") or [])
            s.messages.append(RawMessage(
                export_msg_id=mid,
                parent_export_msg_id=msg.get("parent_message_uuid"),
                role=role,
                text=text,
                epoch=_iso_epoch(msg.get("created_at")),
                content_type=kinds,
                n_attachments=len(atts),
                export_pos=pos,
                refs=artifact_refs.claude_refs(msg),
                raw=msg,
                fields={"author_name": None, "model_slug": None, "recipient": None, "status": None,
                        "end_turn": None, "n_parts": len(blocks) if isinstance(blocks, list) else None},
            ))
        s.raw = {**convo, "chat_messages": skeleton_msgs} if "chat_messages" in convo else dict(convo)
        out.append(s)
    return out
