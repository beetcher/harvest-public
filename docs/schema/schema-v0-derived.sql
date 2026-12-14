-- Harvest schema v0, derived part (order 010). Local SQLite: ~/HarvestLibrary/harvest-derived.db.
-- Everything chunking and embedding write. All of it can be rebuilt from harvest.db: delete this file and
-- `python -m harvest_db.embed` makes it again (titles_fts too).
--
-- db.connect opens harvest.db and attaches this file, so queries keep joining across both. SQLite cannot
-- check a foreign key across files, so the references to sessions and messages are plain integer columns here.

CREATE TABLE IF NOT EXISTS exchanges (        -- what Todd said and what was said back
    exchange_key   INTEGER PRIMARY KEY,
    session_key    INTEGER NOT NULL,           -- harvest.db sessions
    idx            INTEGER NOT NULL,           -- 0, 1, 2 ... in the session
    first_seq      INTEGER NOT NULL,           -- first user message
    reply_seq      INTEGER,                    -- first assistant 'said' message after it; NULL if none
    last_seq       INTEGER NOT NULL,           -- last message before the next user message
    started_at     TEXT, started_epoch REAL,
    user_chars     INTEGER, reply_chars INTEGER, n_artifacts INTEGER,
    recipe         TEXT NOT NULL DEFAULT 'exchange-v0',
    UNIQUE (recipe, session_key, idx)
);

CREATE TABLE IF NOT EXISTS chunks (           -- the unit of search
    chunk_key      INTEGER PRIMARY KEY,
    chunk_id       TEXT NOT NULL UNIQUE,       -- stable: hash(source ref, recipe, ordinal, text sha) so re-imports
                                               -- don't re-embed what didn't change
    source_kind    TEXT NOT NULL,              -- message | exchange | artifact_text | summary | title
    source_ref     TEXT NOT NULL,              -- message_key / exchange_key / artifact_key / summary_id
    session_key    INTEGER,                    -- harvest.db sessions
    message_key    INTEGER,                    -- harvest.db messages
    role           TEXT,                       -- user | assistant | NULL
    ordinal        INTEGER NOT NULL,
    char_start     INTEGER, char_end INTEGER,  -- offsets into the source text
    text           TEXT NOT NULL,
    recipe         TEXT NOT NULL,              -- e.g. exchange-v0
    stream         TEXT,                       -- order 008: exchange (his words + reply) | mine (his words alone)
    n_words        INTEGER                     -- order 008: words in text
);
CREATE INDEX IF NOT EXISTS idx_chunks_msg ON chunks(message_key);
CREATE INDEX IF NOT EXISTS idx_chunks_session ON chunks(session_key);

CREATE TABLE IF NOT EXISTS chunk_messages (   -- order 008: the exact messages a chunk was cut from
    chunk_key      INTEGER NOT NULL REFERENCES chunks(chunk_key),
    message_key    INTEGER NOT NULL,           -- harvest.db messages
    PRIMARY KEY (chunk_key, message_key)
);
CREATE INDEX IF NOT EXISTS idx_chunk_messages_msg ON chunk_messages(message_key);

CREATE TABLE IF NOT EXISTS recipes (          -- order 008: a recipe name is bound to its values
    name           TEXT PRIMARY KEY,
    settings_sha256 TEXT NOT NULL,
    settings_json  TEXT NOT NULL,
    first_used_at  TEXT
);

CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    text, content='chunks', content_rowid='chunk_key', tokenize='porter unicode61'
);
-- Order 010: holds its own text (sessions is in the other file). rowid = session_key. db.rebuild_titles refills
-- it after each import and each embed run.
CREATE VIRTUAL TABLE IF NOT EXISTS titles_fts USING fts5(title);

CREATE TABLE IF NOT EXISTS embedding_models (
    model_id       TEXT PRIMARY KEY,           -- e.g. local:<name> or api:<name>
    dim            INTEGER NOT NULL,
    normalized     INTEGER NOT NULL DEFAULT 1,
    notes          TEXT
);
CREATE TABLE IF NOT EXISTS embeddings (
    chunk_key      INTEGER NOT NULL REFERENCES chunks(chunk_key),
    model_id       TEXT NOT NULL REFERENCES embedding_models(model_id),
    vector         BLOB NOT NULL,              -- float32 little-endian, dim values
    PRIMARY KEY (chunk_key, model_id)
);
