"""Open the Harvest Library's harvest.db with harvest-derived.db attached (order 010).

docs/schema/schema-v0.sql is the one source of harvest.db's tables, docs/schema/schema-v0-derived.sql of the
derived file's. Unqualified table names resolve across both, so queries join as if it were one file.
"""

import hashlib
import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import tomllib

import config

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_SQL = ROOT / "docs" / "schema" / "schema-v0.sql"
DERIVED_SQL = ROOT / "docs" / "schema" / "schema-v0-derived.sql"
DEFAULT_RECIPE = ROOT / "recipes" / "exchange-v1.toml"   # order 013
# The tables in harvest-derived.db (the two keyword indexes are virtual tables there too).
DERIVED_TABLES = ("recipes", "exchanges", "chunks", "chunk_messages", "embedding_models", "embeddings")
DERIVED_FTS = ("chunks_fts", "titles_fts")


def library_dir() -> Path:
    return Path(os.environ.get("HARVEST_LIBRARY") or config.LIBRARY_DIR).expanduser()


def db_path(arg: str | None = None) -> Path:
    """--db, else HARVEST_DB, else the library's harvest.db. Never data/harvest.db."""
    if arg:
        return Path(arg).expanduser()
    env = os.environ.get("HARVEST_DB")
    return Path(env).expanduser() if env else library_dir() / "harvest.db"


def derived_path(main: Path) -> Path:
    """HARVEST_DERIVED_DB, else beside harvest.db: <name>-derived.db (harvest.db -> harvest-derived.db)."""
    env = os.environ.get("HARVEST_DERIVED_DB")
    return Path(env).expanduser() if env else main.with_name(f"{main.stem}-derived{main.suffix or '.db'}")


def create_derived(path: Path) -> None:
    """Make the derived file's tables (idempotent). Its own connection, so unqualified names land in that file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(path)
    try:
        c.executescript(DERIVED_SQL.read_text())
        c.commit()
    finally:
        c.close()


def connect(path: Path, derived: Path | None = None) -> sqlite3.Connection:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    derived = Path(derived) if derived else derived_path(path)
    create_derived(derived)
    conn = sqlite3.connect(path, timeout=300)   # a writer waits out a search's read lock (web app, MCP)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA_SQL.read_text())
    conn.execute("INSERT OR IGNORE INTO schema_meta VALUES ('schema_version', 'v0')")
    conn.execute("INSERT OR IGNORE INTO schema_meta VALUES ('created_at', ?)", (now(),))
    conn.commit()
    conn.execute("ATTACH DATABASE ? AS derived", (str(derived),))
    return conn


def derived_file(conn: sqlite3.Connection) -> Path:
    """The file attached as 'derived'."""
    return Path(next(r[2] for r in conn.execute("PRAGMA database_list") if r[1] == "derived"))


def rebuild_titles(conn: sqlite3.Connection) -> None:
    """titles_fts holds its own copy of the session titles (rowid = session_key). Same input, same rows."""
    conn.execute("DELETE FROM derived.titles_fts")
    conn.execute("INSERT INTO derived.titles_fts(rowid, title) SELECT session_key, title FROM main.sessions "
                 "ORDER BY session_key")


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sha256_text(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def dumps(obj) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, default=str)


# --- recipes ----------------------------------------------------------------------

def load_recipe(path: str | Path | None = None) -> dict:
    p = Path(path).expanduser() if path else DEFAULT_RECIPE
    with open(p, "rb") as f:
        r = tomllib.load(f)
    r.setdefault("import", {})
    r.setdefault("chunk", {})
    r.setdefault("embed", {})
    c = r["chunk"]
    for k, v in {"unit": "exchange", "streams": ["exchange", "mine"], "max_words": 250, "overlap_words": 40,
                 "min_words": 8, "include_thinking": False, "include_context": False, "include_tool": False,
                 "include_filler": False}.items():
        c.setdefault(k, v)
    e = r["embed"]
    for k, v in {"model": "BAAI/bge-base-en-v1.5", "query_prefix": "", "device": "auto", "batch_size": 64}.items():
        e.setdefault(k, v)
    r["import"].setdefault("zip_folder", "data/inbox")
    if not r.get("name"):
        raise SystemExit(f"recipe {p} has no name")
    return r


def zip_folder(recipe: dict) -> Path:
    p = Path(os.environ.get("HARVEST_ZIP_DIR") or recipe["import"]["zip_folder"]).expanduser()
    return p if p.is_absolute() else ROOT / p


def bind_recipe(conn: sqlite3.Connection, recipe: dict) -> None:
    """A recipe name stands for one set of chunk values. Changed values under the same name are refused."""
    settings = {"chunk": recipe["chunk"]}
    js = dumps(settings)
    sha = sha256_text(js)
    row = conn.execute("SELECT settings_sha256 FROM recipes WHERE name = ?", (recipe["name"],)).fetchone()
    if row is None:
        conn.execute("INSERT INTO recipes VALUES (?, ?, ?, ?)", (recipe["name"], sha, js, now()))
        conn.commit()
    elif row[0] != sha:
        raise SystemExit(f"recipe '{recipe['name']}' already has chunks made with other values. "
                         "Give the changed recipe a new name.")
