-- Harvest schema v0 (Dec 12 2026). Local SQLite: ~/HarvestLibrary/harvest.db (order 010).
-- Companion to docs/schema/harvest-schema-v0.md. Layer D's rebuildable tables are in schema-v0-derived.sql.
--
-- Layers:
--   A. Imports and shape   (what came in, from which zip, did it look like we expect)
--   B. Faithful copy       (sessions, messages, parts, projects, side records: insert-only)
--   C. Files and artifacts (bytes cataloged by sha256 where they already sit; links to turns)
--   D. Derived             (exchanges, chunks, keyword index, embeddings, summaries: rebuildable)
--
-- Identity rule: every platform record is found by (platform, its own id). A record already stored is
-- never updated; if it comes back different, the new raw JSON lands in raw_versions.
-- Times: *_at columns are ISO-8601 UTC text; *_epoch columns are float Unix seconds.

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS schema_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
-- ('schema_version', 'v0'), ('created_at', ...)

-------------------------------------------------------------------------------
-- A. Imports and shape
-------------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS imports (
    import_id      INTEGER PRIMARY KEY,
    platform       TEXT NOT NULL,              -- chatgpt | claude | ...
    source_path    TEXT NOT NULL,              -- the zip (or folder) as given, never changed
    source_sha256  TEXT NOT NULL,              -- of the zip; same zip twice = same import
    source_size    INTEGER,
    path_prefix    TEXT NOT NULL DEFAULT '',   -- top folder stripped from member paths ('' if none)
    layout         TEXT,                       -- e.g. chatgpt.dat-at-root | chatgpt.media-folder | claude.flat
    export_stamp   TEXT,                       -- the export's own date, when it has one
    shape_id       INTEGER REFERENCES shapes(shape_id),
    shape_verdict  TEXT,                       -- match | new-but-compatible | refused
    importer_version TEXT NOT NULL,
    status         TEXT NOT NULL,              -- started | done | refused | failed
    started_at     TEXT, finished_at TEXT,
    counts_json    TEXT,                       -- new/unchanged/changed per table
    UNIQUE (source_sha256)
);

CREATE TABLE IF NOT EXISTS export_members (   -- every file inside the zip, with what we did with it
    import_id      INTEGER NOT NULL REFERENCES imports(import_id),
    member_path    TEXT NOT NULL,              -- path inside the zip, prefix stripped
    size           INTEGER NOT NULL,
    sha256         TEXT,                       -- filled for blobs (.dat, images, files); JSON may skip
    role           TEXT NOT NULL,              -- conversations | side_file | blob | viewer | manifest | unknown
    parsed_into    TEXT,                       -- table(s), when parsed
    PRIMARY KEY (import_id, member_path)
);
CREATE INDEX IF NOT EXISTS idx_members_sha ON export_members(sha256);

CREATE TABLE IF NOT EXISTS shapes (           -- a known shape of one platform's export
    shape_id       INTEGER PRIMARY KEY,
    platform       TEXT NOT NULL,
    name           TEXT NOT NULL,              -- chatgpt-2026-12, claude-2026-11 ...
    fingerprint    TEXT NOT NULL,              -- sha256 of the canonical key tree + enum sets
    spec_json      TEXT NOT NULL,              -- key tree: path -> types, required?, known enum values
    approved       INTEGER NOT NULL DEFAULT 0, -- Todd/CC said this shape is fine to import
    first_import_id INTEGER,
    UNIQUE (platform, fingerprint)
);

CREATE TABLE IF NOT EXISTS shape_findings (   -- differences between an export and its expected shape
    import_id      INTEGER NOT NULL REFERENCES imports(import_id),
    path           TEXT NOT NULL,              -- e.g. CONV.mapping.<id>.message.content.content_type
    finding        TEXT NOT NULL,              -- new_key | missing_required | type_change | new_enum | new_file | missing_file | layout_change
    detail         TEXT,                       -- e.g. the new enum value, the type seen
    n_seen         INTEGER,
    severity       TEXT NOT NULL,              -- info | warn (order 008: import what is known, report the rest; refuse only when no conversations parse)
    PRIMARY KEY (import_id, path, finding, detail)
);

-------------------------------------------------------------------------------
-- B. Faithful copy (insert-only)
-------------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS projects (
    project_key    INTEGER PRIMARY KEY,
    platform       TEXT NOT NULL,
    platform_project_id TEXT NOT NULL,         -- ChatGPT g-p-<hex>; Claude project uuid
    name           TEXT,                       -- from the export (Claude) or NULL (ChatGPT has none)
    description    TEXT, instructions TEXT,    -- Claude projects carry these
    raw_json       TEXT,                       -- NULL when the project is only known as an id
    first_import_id INTEGER,
    UNIQUE (platform, platform_project_id)
);
CREATE TABLE IF NOT EXISTS project_labels (   -- names Todd gives; separate so imports never overwrite them
    project_key    INTEGER PRIMARY KEY REFERENCES projects(project_key),
    label          TEXT NOT NULL,
    set_at         TEXT
);

CREATE TABLE IF NOT EXISTS sessions (
    session_key    INTEGER PRIMARY KEY,
    platform       TEXT NOT NULL,
    platform_session_id TEXT NOT NULL,         -- ChatGPT conversation id; Claude conversation uuid
    kind           TEXT NOT NULL DEFAULT 'chat', -- chat | group_chat | code_session | channel | channel_thread (027)
    title          TEXT,
    created_at     TEXT, updated_at TEXT, created_epoch REAL, updated_epoch REAL,
    project_key    INTEGER REFERENCES projects(project_key),  -- a link, not a container; NULL if none
    model          TEXT,                       -- default model
    is_archived    INTEGER, is_starred INTEGER,
    memory_scope   TEXT,                       -- ChatGPT: global_enabled | project_enabled
    current_leaf_id TEXT,                      -- ChatGPT current_node
    platform_summary TEXT,                     -- Claude's own summary field
    raw_json       TEXT NOT NULL,              -- session object, messages replaced by {"$harvest_message": id}
    raw_sha256     TEXT NOT NULL,
    first_import_id INTEGER NOT NULL REFERENCES imports(import_id),
    UNIQUE (platform, platform_session_id)
);
CREATE INDEX IF NOT EXISTS idx_sessions_project ON sessions(project_key);
CREATE INDEX IF NOT EXISTS idx_sessions_time ON sessions(created_epoch);

CREATE TABLE IF NOT EXISTS messages (
    message_key    INTEGER PRIMARY KEY,
    session_key    INTEGER NOT NULL REFERENCES sessions(session_key),
    platform_message_id TEXT NOT NULL,         -- ChatGPT repeats ids across sessions: unique per session only
    parent_platform_id TEXT,
    seq            INTEGER,                    -- derived: order on the main path, from 0
    on_main_path   INTEGER NOT NULL DEFAULT 1, -- derived: 0 for edits/retries off the final path
    role           TEXT NOT NULL,              -- user | assistant | system | tool
    channel        TEXT NOT NULL DEFAULT 'said', -- said (the conversation) | thinking | context | tool | unknown (never chunked)
    content_type   TEXT,                       -- platform's own (text, multimodal_text, thoughts ... / block kinds)
    created_at     TEXT, created_epoch REAL,
    model          TEXT,
    text           TEXT NOT NULL DEFAULT '',   -- the words said: string parts + voice transcripts, in order
    chars          INTEGER NOT NULL DEFAULT 0,
    is_voice       INTEGER NOT NULL DEFAULT 0,
    n_parts        INTEGER, n_artifacts INTEGER NOT NULL DEFAULT 0,
    raw_json       TEXT NOT NULL,
    raw_sha256     TEXT NOT NULL,
    first_import_id INTEGER NOT NULL REFERENCES imports(import_id),
    UNIQUE (session_key, platform_message_id)
);
CREATE INDEX IF NOT EXISTS idx_messages_seq ON messages(session_key, seq);
CREATE INDEX IF NOT EXISTS idx_messages_time ON messages(created_epoch);
CREATE INDEX IF NOT EXISTS idx_messages_role ON messages(role, channel);

CREATE TABLE IF NOT EXISTS message_parts (    -- the pieces inside one message, in order
    message_key    INTEGER NOT NULL REFERENCES messages(message_key),
    ordinal        INTEGER NOT NULL,
    part_kind      TEXT NOT NULL,              -- text | voice_transcript | image | audio | video | file |
                                               -- thinking | reasoning_recap | tool_use | tool_result |
                                               -- document | context | other
    text           TEXT,                       -- words in this part, if any
    pointer        TEXT,                       -- asset pointer / file id, if any
    meta_json      TEXT,                       -- small typed fields (direction, width, height, tool name)
    PRIMARY KEY (message_key, ordinal)
);

CREATE TABLE IF NOT EXISTS side_records (     -- every other record in an export, kept raw
    platform       TEXT NOT NULL,
    record_type    TEXT NOT NULL,              -- library_file | feedback | shared_link | user_settings |
                                               -- conversation_summary | memory | user | routine | ...
    record_id      TEXT NOT NULL,              -- the record's own id, or a stable hash if none
    session_key    INTEGER REFERENCES sessions(session_key),  -- when the record names a session
    raw_json       TEXT NOT NULL,
    raw_sha256     TEXT NOT NULL,
    sensitive      INTEGER NOT NULL DEFAULT 0, -- user.json, accounts: never searchable
    first_import_id INTEGER NOT NULL,
    PRIMARY KEY (platform, record_type, record_id)
);

CREATE TABLE IF NOT EXISTS raw_versions (     -- a stored record that came back different later
    id             INTEGER PRIMARY KEY,
    tbl            TEXT NOT NULL,              -- sessions | messages | projects | side_records | artifacts
    record_ref     TEXT NOT NULL,              -- the natural key, as text
    raw_json       TEXT NOT NULL,
    raw_sha256     TEXT NOT NULL,
    import_id      INTEGER NOT NULL REFERENCES imports(import_id),
    UNIQUE (tbl, record_ref, raw_sha256)
);

-------------------------------------------------------------------------------
-- C. Files and artifacts (bytes never copied)
-------------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS blobs (            -- distinct bytes, however many exports carry them
    sha256         TEXT PRIMARY KEY,
    size           INTEGER NOT NULL,
    mime           TEXT,                       -- sniffed from magic bytes
    first_import_id INTEGER NOT NULL,
    first_member_path TEXT NOT NULL            -- where to read it: (first_import_id zip, this member)
);

CREATE TABLE IF NOT EXISTS artifacts (        -- a deliverable or input: file, image, audio, generated file
    artifact_key   INTEGER PRIMARY KEY,
    platform       TEXT NOT NULL,
    platform_file_id TEXT NOT NULL,            -- file-service id, sediment id, Claude file_uuid, library id,
                                               -- or 'h:' + hash(session, message, path) when the export gives none
    kind           TEXT,                       -- image | document | deck | spreadsheet | pdf | code | text |
                                               -- audio | video | archive | web | other
    origin         TEXT NOT NULL,              -- uploaded | generated | presented | library | project_file |
                                               -- claude_artifact | sandbox_link
    name           TEXT, name_source TEXT,     -- export | asset_names | library | path
    mime           TEXT, size INTEGER,
    sha256         TEXT REFERENCES blobs(sha256),  -- NULL when the bytes are not in any export
    status         TEXT NOT NULL,              -- present | missing | text_only | path_only
    text_content   TEXT,                       -- when the export holds the file's text (Claude create_file,
                                               -- extracted uploads, project docs); never a second copy of a blob
    project_key    INTEGER REFERENCES projects(project_key),  -- project knowledge files
    created_at     TEXT,
    raw_json       TEXT,                       -- the library/frame record, when there is one
    first_import_id INTEGER NOT NULL,
    UNIQUE (platform, platform_file_id)
);
CREATE INDEX IF NOT EXISTS idx_artifacts_sha ON artifacts(sha256);
CREATE INDEX IF NOT EXISTS idx_artifacts_kind ON artifacts(kind, origin);

CREATE TABLE IF NOT EXISTS artifact_links (   -- which turn an artifact came from or went into
    artifact_key   INTEGER NOT NULL REFERENCES artifacts(artifact_key),
    message_key    INTEGER NOT NULL REFERENCES messages(message_key),
    session_key    INTEGER NOT NULL REFERENCES sessions(session_key),  -- copied for fast joins
    link_kind      TEXT NOT NULL,              -- attached | asset_pointer | audio_pointer | video_pointer |
                                               -- created | presented | origin_message | sandbox_link | mentioned
    ordinal        INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (artifact_key, message_key, link_kind, ordinal)
);
CREATE INDEX IF NOT EXISTS idx_artlinks_msg ON artifact_links(message_key);
CREATE INDEX IF NOT EXISTS idx_artlinks_session ON artifact_links(session_key);

CREATE TABLE IF NOT EXISTS artifact_versions ( -- Claude artifacts and ChatGPT library files can have versions
    artifact_key   INTEGER NOT NULL REFERENCES artifacts(artifact_key),
    version_id     TEXT NOT NULL,
    title          TEXT, created_at TEXT,
    sha256         TEXT REFERENCES blobs(sha256),
    raw_json       TEXT,
    PRIMARY KEY (artifact_key, version_id)
);

-------------------------------------------------------------------------------
-- D. Derived (rebuildable; recipe-named)
-------------------------------------------------------------------------------

-- Order 010: exchanges, chunks, chunk_messages, recipes, chunks_fts, titles_fts, embedding_models and
-- embeddings live in their own file, harvest-derived.db (docs/schema/schema-v0-derived.sql). db.connect
-- attaches it, so queries still join. Delete it and `python -m harvest_db.embed` makes it again.

-- Summaries: carried over from map.db order 003 almost unchanged (keys renamed to session_key).
CREATE TABLE IF NOT EXISTS session_summaries (
    summary_id     TEXT PRIMARY KEY,
    session_key    INTEGER NOT NULL REFERENCES sessions(session_key),
    platform       TEXT NOT NULL, platform_session_id TEXT NOT NULL,
    source         TEXT NOT NULL,              -- claude-export | model name
    recipe         TEXT NOT NULL,
    generated_at   TEXT,
    text           TEXT NOT NULL, text_sha256 TEXT NOT NULL,
    UNIQUE (session_key, source, recipe, text_sha256)
);
CREATE TABLE IF NOT EXISTS summary_topics (
    topic_id       TEXT PRIMARY KEY,
    summary_id     TEXT NOT NULL REFERENCES session_summaries(summary_id),
    ordinal        INTEGER NOT NULL,
    parent_topic_id TEXT REFERENCES summary_topics(topic_id),
    title          TEXT, text TEXT
);
CREATE TABLE IF NOT EXISTS summary_topic_messages (
    topic_id       TEXT NOT NULL REFERENCES summary_topics(topic_id),
    message_key    INTEGER NOT NULL REFERENCES messages(message_key),
    PRIMARY KEY (topic_id, message_key)
);

-- Later (named so the schema has a place for them; not built in v0):
-- session_links(from_session, to_session, kind, recipe)   -- decisions 8, 9
-- message_flags(message_key, recipe, reason)               -- chaff, carried from map.db

-------------------------------------------------------------------------------
-- Order 011: import safety layer
-------------------------------------------------------------------------------
-- What each import held: the fact the reconcile tables are rebuilt from. Written by the importer; import 1
-- (before order 011) is backfilled from first_import_id by `python -m harvest_db.reconcile`.
CREATE TABLE IF NOT EXISTS import_records (
    tbl            TEXT NOT NULL,              -- sessions | messages | artifacts | projects
    record_key     INTEGER NOT NULL,           -- session_key / message_key / artifact_key / project_key
    import_id      INTEGER NOT NULL REFERENCES imports(import_id),
    PRIMARY KEY (tbl, record_key, import_id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_import_records_import ON import_records(import_id, tbl);

CREATE TABLE IF NOT EXISTS session_states (    -- a session's title and project as one import had them
    session_key    INTEGER NOT NULL REFERENCES sessions(session_key),
    import_id      INTEGER NOT NULL REFERENCES imports(import_id),
    title          TEXT,
    project_key    INTEGER,
    PRIMARY KEY (session_key, import_id)
) WITHOUT ROWID;

-- Rebuilt by reconcile from import_records and the imports' export_stamp ("newest" = the export's own date, then
-- import_id). An older export imported later never moves a record backwards.
CREATE TABLE IF NOT EXISTS record_seen (
    tbl            TEXT NOT NULL,
    record_key     INTEGER NOT NULL,
    first_import_id INTEGER NOT NULL,          -- the oldest export (by its date) that held it
    last_import_id INTEGER NOT NULL,           -- the newest export (by its date) that held it
    absent_since_import_id INTEGER,            -- the export after last_import_id that lacked it; NULL if present
    PRIMARY KEY (tbl, record_key)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS session_moves (     -- rebuilt by reconcile: a title or project change between exports
    session_key    INTEGER NOT NULL,
    import_id      INTEGER NOT NULL,           -- the export that had the new value
    field          TEXT NOT NULL,              -- title | project
    old_value      TEXT, new_value TEXT,       -- project: platform_project_id, NULL for none
    PRIMARY KEY (session_key, import_id, field)
);

CREATE TABLE IF NOT EXISTS import_files (      -- an import whose files are all in the library's file store
    import_id      INTEGER PRIMARY KEY REFERENCES imports(import_id),
    n_files        INTEGER NOT NULL,           -- distinct sha256
    bytes          INTEGER NOT NULL,
    status         TEXT NOT NULL               -- stored
);

-- How many versions each session has: its first raw plus every different raw that came back later.
CREATE VIEW IF NOT EXISTS session_versions AS
SELECT s.session_key, s.platform, s.platform_session_id,
       1 + (SELECT COUNT(*) FROM raw_versions v WHERE v.tbl = 'sessions'
            AND v.record_ref = s.platform || ':' || s.platform_session_id) AS session_versions,
       (SELECT COUNT(*) FROM raw_versions v WHERE v.tbl = 'messages'
            AND substr(v.record_ref, 1, length(s.platform) + length(s.platform_session_id) + 2)
                = s.platform || ':' || s.platform_session_id || ':') AS message_versions
FROM sessions s;

-- A session's title and project as the newest export that held it had them.
CREATE VIEW IF NOT EXISTS sessions_latest AS
SELECT r.record_key AS session_key, st.title, st.project_key, r.last_import_id, r.absent_since_import_id
FROM record_seen r JOIN session_states st ON st.session_key = r.record_key AND st.import_id = r.last_import_id
WHERE r.tbl = 'sessions';

-------------------------------------------------------------------------------
-- Insert-only guards on the faithful copy
-------------------------------------------------------------------------------
CREATE TRIGGER IF NOT EXISTS sessions_raw_frozen BEFORE UPDATE OF raw_json, raw_sha256, platform, platform_session_id ON sessions
BEGIN SELECT RAISE(ABORT, 'sessions raw is insert-only: add a raw_versions row'); END;
CREATE TRIGGER IF NOT EXISTS messages_raw_frozen BEFORE UPDATE OF raw_json, raw_sha256, platform_message_id, session_key ON messages
BEGIN SELECT RAISE(ABORT, 'messages raw is insert-only: add a raw_versions row'); END;
CREATE TRIGGER IF NOT EXISTS side_records_frozen BEFORE UPDATE ON side_records
BEGIN SELECT RAISE(ABORT, 'side_records is insert-only'); END;
CREATE TRIGGER IF NOT EXISTS raw_versions_frozen BEFORE UPDATE ON raw_versions
BEGIN SELECT RAISE(ABORT, 'raw_versions is insert-only'); END;
