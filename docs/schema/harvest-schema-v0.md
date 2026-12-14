# Harvest schema v0 (rough draft)

Dec 12, 2026. Drafted by Duet from Todd's direction of the same day. Nothing here is decided until Todd
says so. Tables in full: `docs/schema/schema-v0.sql` (loads clean in SQLite).

## Todd's frame (his words, Dec 12)

"Organize the data, build all the tools, wrap it behind a server, put an agentic loop in front of it."
Four parts: **input zips → importer (black box) → data representation (this schema) → MCP server with
tools.** A personal, ungraded project: functional and deterministic, not enterprise. Local SQLite, not
Firestore.

What the representation has to make easy (from his messages): what he said, what was said back, and the
pair; deliverables (files, images, documents) tied to the session and turn that made them; projects as a
link, not a container; semantic and keyword search; re-imports that only add; noticing when an export
arrives in a different shape.

## Design choices (Duet's, for Todd to accept or change)

1. **One new database, `data/harvest.db`.** `map.db` and `archive.db` are left alone and retired once
   this works. Harvest owns its own chunks and embeddings.
2. **The zip is the raw source.** It is never unzipped into a second copy. Members are read straight from
   the zip; each distinct file is recorded once by sha256 (`blobs`) with the zip and path it lives in. A
   later export that carries the same file adds an `export_members` row, not a copy.
3. **Identity is (platform, the platform's own id).** Sessions, messages, projects, artifacts and side
   records are found that way. Same key, same raw hash: skip. Same key, different raw: new row in
   `raw_versions`, the original stays. New key: insert. Triggers enforce it.
4. **Everything else is derived and rebuildable**: order on the main path, exchanges, chunks, keyword
   index, embeddings, summaries. Each carries a recipe name.
5. **Shape is checked as the zip is read** (order 008: import what is known, report the rest). See "Shape detection".
6. **Integer keys for joins, natural keys for identity.** ChatGPT repeats message ids across sessions, so
   a message is unique only within its session.

## Entities

```mermaid
erDiagram
    imports ||--o{ export_members : "lists every file in the zip"
    imports }o--|| shapes : "checked against"
    imports ||--o{ shape_findings : "differences found"
    export_members }o--o| blobs : "bytes (by sha256)"
    projects ||--o{ sessions : "groups (link, optional)"
    projects ||--o| project_labels : "Todd's name"
    sessions ||--o{ messages : "holds"
    messages ||--o{ message_parts : "made of"
    sessions ||--o{ exchanges : "derived: said / said back"
    exchanges }o--|{ messages : "spans seq range"
    artifacts }o--o| blobs : "bytes, if present"
    artifacts ||--o{ artifact_links : "came from / went into"
    artifact_links }o--|| messages : "the turn"
    artifacts ||--o{ artifact_versions : "versions"
    projects ||--o{ artifacts : "project files"
    messages ||--o{ chunks : "cut for search"
    artifacts ||--o{ chunks : "text, when held"
    chunks ||--o{ embeddings : "one per model"
    sessions ||--o{ session_summaries : "summaries"
    sessions ||--o{ side_records : "feedback, shares, library rows"
```

Plain words: an **import** is one zip. A **session** is the whole conversation container. A **message**
is one thing one side said, made of **parts** (text, voice transcript, image pointer, thinking, tool
call). An **exchange** is Todd's message(s) plus the reply up to his next message. An **artifact** is a
file, image, audio or generated file; **artifact_links** say which message it came from or went into. A
**chunk** is the unit of search; **embeddings** hang off chunks.

## Tables (summary; full columns in the .sql)

| Layer | Table | Key | What it holds |
|---|---|---|---|
| Import | `imports` | import_id; unique zip sha256 | one row per zip: platform, layout, prefix stripped, shape verdict, counts |
| Import | `export_members` | (import, path) | every file in the zip, its role, sha256 for blobs, what it was parsed into |
| Import | `shapes` | shape_id; unique (platform, fingerprint) | known export shapes: key tree, types, required keys, enum values, approved flag |
| Import | `shape_findings` | (import, path, finding, detail) | new key, missing key, type change, new enum, new or missing file, layout change |
| Copy | `projects` | (platform, project id) | name when the export has one |
| Copy | `project_labels` | project_key | Todd's own name for a project; imports never touch it |
| Copy | `sessions` | (platform, session id) | title, times, project link, model, flags, raw skeleton JSON |
| Copy | `messages` | (session, message id) | role, channel, time, model, **text** (words said, voice included), raw JSON |
| Copy | `message_parts` | (message, ordinal) | each part with its kind, text and pointer |
| Copy | `side_records` | (platform, type, id) | every other record (library rows, feedback, shares, settings, memories), raw; sensitive flag |
| Copy | `raw_versions` | (table, key, sha) | a record that came back different |
| Files | `blobs` | sha256 | distinct bytes: size, sniffed mime, where to read them |
| Files | `artifacts` | (platform, file id) | name, kind, origin, status (present / missing / text_only / path_only), text when the export holds it |
| Files | `artifact_links` | (artifact, message, kind, ordinal) | attached, asset pointer, created, presented, origin message, sandbox link |
| Files | `artifact_versions` | (artifact, version) | Claude artifact versions, library file versions |
| Derived | `exchanges` | (recipe, session, idx) | first user seq, first reply seq, last seq, sizes |
| Derived | `chunks` + `chunks_fts` | chunk_id (stable hash) | text slices of messages, artifact text, summaries, titles; keyword index |
| Derived | `embedding_models`, `embeddings` | (chunk, model) | float32 vectors, one per chunk per model |
| Derived | `session_summaries`, `summary_topics`, `summary_topic_messages` | as in map.db order 003 | carried over |

Two columns do a lot of work:

- `messages.text` is **only the words said**: string parts plus voice transcripts, in order. This fixes
  the 472 empty voice messages.
- `messages.channel` separates **said** (the conversation) from **thinking** (ChatGPT `thoughts` and
  `reasoning_recap`, Claude thinking blocks), **context** (`user_editable_context`) and **tool**. Search
  and exchanges use `said` by default; thinking stays findable on request.

## ChatGPT export → schema

From the Dec 4 export profile.

| In the export | Goes to |
|---|---|
| the zip itself | `imports` (sha256, size, layout `chatgpt.dat-at-root`, prefix) |
| every member path and size (`export_manifest.json` cross-checks it) | `export_members` |
| `<id>.dat` (3,479 files) | `blobs` by sha256; `export_members.role = blob` |
| `conversations-NNN.json` → conversation | `sessions` (`id`, `title`, `create_time`, `update_time`, `default_model_slug`, `is_archived`, `is_starred`, `memory_scope`, `current_node`); rest stays in `raw_json` |
| `conversation_template_id` starting `g-p-` | `projects` (id only, name NULL) + `sessions.project_key` |
| `mapping.<id>.message` | `messages` (`id`, `parent`, `author.role`, `create_time`, `content.content_type`, `metadata.model_slug`) |
| root node with no message | not a message; kept in session `raw_json` |
| `content.parts[]` strings | `message_parts` kind `text`; joined into `messages.text` |
| part `audio_transcription` (`text`, `direction`) | part kind `voice_transcript`; joined into `messages.text`; `is_voice = 1` |
| part `image_asset_pointer` | part kind `image` + `artifacts` (id from pointer, `sediment://` or `file-service://`) + link `asset_pointer` |
| part `audio_asset_pointer`, `real_time_user_audio_video_asset_pointer` | part kind `audio` / `video` + `artifacts` + link `audio_pointer` / `video_pointer` |
| `content_type = thoughts` (`thoughts[]`) | `messages.channel = thinking`; parts kind `thinking` (summary + content) |
| `content_type = reasoning_recap` (`content.content`) | `channel = thinking`; part kind `reasoning_recap` |
| `content_type = user_editable_context` | `channel = context`; part kind `context` |
| `metadata.attachments[]` | `artifacts` (id, name, size, mime, `library_file_id`) + link `attached` |
| `conversation_asset_file_names.json` | fills `artifacts.name` where empty, `name_source = asset_names` |
| `library_files.json` | `side_records` (raw) + `artifacts` origin `library` (or `project_file` when `is_project` / `gizmo_id` is `g-p-`); `origination_thread_id` + `origination_message_id` → link `origin_message` |
| `sandbox:` paths in assistant text | `artifacts` origin `sandbox_link`, status `path_only` + link `sandbox_link` |
| `metadata.code_blocks` | stays in raw for v0 (later: code blocks as artifacts by char range, no copied text) |
| `content_references`, `search_result_groups`, `citations` | stay in raw; not modeled |
| `message_feedback.json`, `shared_conversations.json`, `conversation_summaries.json`, `user_settings.json` | `side_records`, linked to the session where they name one |
| `group_chats.json` | `sessions.kind = group_chat` + its `messages` |
| `user.json` | `side_records`, `sensitive = 1` |
| `ads.json`, `index.html`, `sites/`, the `.txt` | `export_members` only (role `viewer` / `unknown`), not parsed |
| a pointer with no `.dat` (465 sediment ids, ~980 attachment ids) | `artifacts.status = missing`; the link is kept |

## Claude export → schema (from the current reader and order 007)

| In the export | Goes to |
|---|---|
| `conversations.json` → conversation (`uuid`, `name`, `summary`, `created_at`, `updated_at`, `model`) | `sessions`; `summary` → `platform_summary` and a `session_summaries` row (source `claude-export`) |
| `chat_messages[]` (`uuid`, `parent_message_uuid`, `sender`, `created_at`) | `messages`; sender `human` → role `user` |
| content block `text` | part `text`, joined into `messages.text` |
| content block `thinking` | part `thinking`; the message stays `said` if it also has text, the part is excluded from `text` |
| content blocks `tool_use`, `tool_result` | parts `tool_use` / `tool_result` |
| `tool_use` `create_file` (path, file_text) | `artifacts` origin `generated`, status `text_only`, `text_content` = file text, id `h:`hash; link `created` |
| `tool_use` `present_files` | link `presented` to the matching created artifact (by path), else a `path_only` artifact |
| `attachments[]` (`file_name`, `file_type`, `file_size`, `extracted_content`) | `artifacts` origin `uploaded`, `text_content` from extracted text; link `attached` |
| `files[]` (`file_uuid`, `file_name`) | `artifacts` by `file_uuid`; link `attached` |
| block `image`, `document` | parts `image` / `document` + artifact where an id exists |
| `projects.json` (uuid, name, description, prompt_template, docs) | `projects` with names; each doc → `artifacts` origin `project_file`, `text_content` |
| `frames/artifacts/*` (artifact.json, versions, comments) | `artifacts` origin `claude_artifact` + `artifact_versions`; version files → `blobs`; comments → `side_records`; messages that carry the artifact id → link `mentioned` |
| `memories.json`, `users.json`, routines | `side_records` (users sensitive) |
| session → project link | **open**: the current reader finds none in conversations; check the next Claude export |

## Exchanges

Recipe `exchange-v0`: walk the main path of `said` messages in order. An exchange starts at a user
message and runs until the next user message that follows an assistant message. So several user
messages in a row belong to one exchange, and so do several assistant replies. `first_seq`,
`reply_seq`, `last_seq` point back to messages, so the text is never copied. "Get exchange" returns
Todd's words, the reply, and the artifacts linked to any message in the range.

## Chunks and embeddings

- **What gets chunked:** each `said` message (user and assistant), artifact `text_content`, summaries,
  and session titles. Thinking is chunked under its own recipe only if Todd wants it searchable.
- **Recipe `exchange-v0` (order 008, `recipes/exchange-v0.toml`):** the exchange is the unit. Two streams:
  `exchange` (Todd's words and the reply) and `mine` (his words alone). Long text splits on paragraphs, then
  sentences, packed to 250 words with 40 words carried over. Filler (under 8 words, no artifact), thinking,
  context and tool output are left out by default. `chunk_messages` lists the exact messages in each chunk.
  A recipe name is bound to its values (`recipes` table): changed values need a new name.
- **Stable chunk id** = hash(platform, session id, first message id, recipe, stream, ordinal, text sha). A re-import that changes nothing
  produces the same ids, so nothing is embedded twice.
- **Keyword search:** SQLite FTS5 over chunks (porter stemming) and over titles.
- **Semantic search:** vectors as float32 blobs in `embeddings`, one row per chunk per model. At Todd's
  scale (roughly 150k to 250k chunks) a brute-force cosine scan in numpy is fast enough; `sqlite-vec`
  can replace it later without a schema change. Suggestion: a local embedding model, so embedding costs
  nothing and needs no key; if an API model is chosen instead, it goes through the estimate-and-cap rule.
- **Hybrid:** the search tool can merge keyword and semantic hits (reciprocal rank) and return the chunk,
  its message, its exchange and its session.

## Shape detection

**Changed by order 008: import what is known, report what is not.** The importer
(`harvest_db/import_zip.py`) carries the known shape of the Dec 2026 ChatGPT export (conversation, node,
message and content keys; content types; part types; roles; side files). Anything else is written to
`shape_findings` and the import goes on:

| Finding | Severity | What happens |
|---|---|---|
| new key (conversation, node, message, content) | info | imported; the key stays in `raw_json` |
| new content type | warn | message stored raw with `channel = unknown`; never chunked |
| new part type, new role | warn | part stored as kind `other`; raw keeps it |
| new file in the zip | warn (`.json`) / info | listed in `export_members` with role `unknown` |
| file listed in `export_manifest.json` but not in the zip | warn | reported |
| conversation file that does not parse | warn | skipped |
| no conversation file parses | refuse | nothing written; the import row says `refused` |

`imports.shape_verdict` is `match` (no findings) or `new-but-compatible`. The `shapes` table and a checked-in
shape spec are not built yet; the known shape lives in the importer for now.

## Re-imports

Same zip again: `imports` is unique on its sha256, so it is a no-op. A newer export: every session and
message key is checked; only new ones are inserted, changed ones add `raw_versions`, derived layers are
rebuilt only for sessions that gained something, and only new chunk ids are embedded. On the Dec 4
export that means 75 new sessions and 1,839 new messages, with the 929 old sessions untouched.

## Kept from map.db, and dropped

**Kept (ideas, and in places the code):** the faithful copy with raw JSON and insert-only rule; identity
by (platform, export ids); `raw_versions`; every file in the export accounted for (`export_files` →
`export_members`); content stored once per sha256 (`file_content` → `blobs`); file links keyed on
session + message (`file_links` → `artifact_links`); the summaries tables from order 003; chaff flags and
time-gap conversations as later derived layers.

**Dropped or folded:**
- `archive.db` ids (`archive_msg_id`, `archive_dup`, `id_source`): Harvest no longer depends on
  MyChatArchive.
- Three export roots (`chatgpt`, `claude`, `mca`): replaced by one row per imported zip.
- About 20 side-file tables (`library_files`, `asset_names`, `manifest_entries`, `message_feedback`,
  `shared_conversations`, `group_chats`, `accounts`, `export_documents`, `memories`, `routines`,
  `frame_*` ...): folded into `side_records`, `artifacts` and `artifact_versions`. Group chats become
  sessions.
- `media_files` and the `media/` folder assumption: blobs are found wherever they sit in the zip.
- `artifacts.local_file`, `has_text`, `group_key`: replaced by `sha256`, `status`, `text_content` and
  one artifact row per platform file id.

## First MCP tools this supports

| Tool | Answers | Built on |
|---|---|---|
| `search_text(query, filters)` | "have I ever talked about X?" by words | `chunks_fts`, `titles_fts` |
| `search_semantic(text, filters)` | same, by meaning | `embeddings` |
| `similar_chunks(chunk_id or text)` | messages connected to this piece of text | `embeddings` |
| `get_exchange(message or exchange)` | what I said, what was said back, files involved | `exchanges`, `messages`, `artifact_links` |
| `get_session(session, view=said/all)` | a whole session in order | `messages`, `message_parts` |
| `artifacts_for_turn(message)` | files that came from or went into this turn | `artifact_links` |
| `sessions_for_artifact(artifact)` | where this file was made or used | `artifact_links` |
| `find_artifacts(name, kind, origin, dates)` | "have I ever built a file that did this?" | `artifacts`, artifact text chunks |
| `read_artifact(artifact)` | the file's text or bytes, read from the zip | `artifacts`, `blobs`, `export_members` |
| `sessions_in_project(project)` | everything linked to a project | `sessions.project_key` |
| `list_projects()` | projects with names or Todd's labels and counts | `projects`, `project_labels` |
| `my_words(query, filters)` | only what Todd said | `chunks` where role = user |
| `timeline(dates, project)` | sessions and exchanges in a time window | `sessions`, `exchanges` |
| `import_report(import)` | what an import added and any shape findings | `imports`, `shape_findings` |

Filters throughout: platform, date range, project, role, channel, artifact kind.

## Open for Todd

1. Is thinking (ChatGPT thoughts, Claude thinking) searchable by default, or only on request?
2. Local embedding model (free, no key) or an API model?
3. Should Todd's project names live in `project_labels` (my suggestion) or be typed into a file the
   importer reads?
4. Claude session → project link: needs a look at the next Claude export.
