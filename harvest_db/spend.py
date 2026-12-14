"""Order 005: the spend store, the price book and the spend guard.

One SQLite file outside every checkout (config.SPEND_STORE, default ~/.harvest/spend.db), shared by all checkouts and
worktrees. It records every request made to a model API: the model, the four token kinds from the API's own usage, the
price in effect at that moment (its rates copied onto the row) and the cost in integer micro-dollars, so any run can
be repriced later and the totals never drift. It also keeps every reply the API sent, so a paid answer is never lost
and never bought twice, and the samples a run is locked to.

    connect(path)                      open or create the store (WAL, schema 2, price book seeded once)
    price_in_effect(con, model, at)    the newest price row for a model whose effective_from is not after `at`
    check_price_fresh(row, today)      the gate before a run: verified within PRICE_MAX_AGE_DAYS, with a source
    Meter(...).call(...)               one guarded request: reuse, prompt-size check, cap check, call, row, reply

Order 006 adds two insert-only tables (schema 2, a migration that only adds tables): results, every finished paid
summary, written here before any map so a map is never the only copy; and reviews, the verdicts of a read sample,
which the gate before a full run checks.

Order 020 (schema 3, again a migration that only adds a table): page_calls, every model call the web page makes,
tagged with its page run (one search and any Go from its grid) and, where the call is about one bundle, that bundle's
session id. page_spend() gives the steering grid its three figures: this run, these bundles, the last 7 days.

Order 023 (schema 4, again a migration that only adds a table): page_results, every paid card result the web page
made (a summary of a message or a bundle, what was decided), keyed by the material it was made from, so the same
material asks again for nothing. And LONG_PROMPT_PRICES: a model's second, higher price for a prompt over a size
(Haiku 5.5 over 100,000 tokens, docs/reports/mac/025-password.md); log_page_call prices a call over it at that price.

Order 028 (schema 5, again a migration that only adds tables): research_runs, research_events and research_batches,
for research across the whole library (harness/research.py). Every batch read is kept with its reply, keyed by its
material, so a stopped run goes on without paying twice.

Order 037 (schema 6, again a migration that only adds tables): the skill improvement hook (harness/skill_hook.py).
skill_hooks, every time the end of a run asked the model whether improvements to skills are identified (its call is
also in page_calls); skill_proposals, what each one proposed; skill_remarks, Todd's own remarks; skill_decisions, his
yes or no on a proposal; skill_changes, every change made to a skill file with the text before and after; skill_undos,
every change he undid. All insert-only: a proposal's state is read from the rows after it.

This is called the spend store everywhere, so it is never confused with tools/ledger.py (the export-file ledger).
Nothing here prints or logs chat text; reply text lives only in the store, which is outside the repo.
"""

import datetime as dt
import hashlib
import json
import math
import sqlite3
from collections.abc import Callable
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path

import config
from common.errors import ConfigError, HarvestError

SCHEMA_VERSION = "6"
OLDER_SCHEMAS = ("1", "2", "3", "4", "5")    # opened and migrated by adding tables only
FAKE_MODEL = "fake-summary-model"
FAKE_SOURCE = "test price"
SEED_SOURCE = "config.PRICES, cached 2026-11-03"
SEED_EFFECTIVE_FROM = "2026-11-03"
WORST_CHARS_PER_TOKEN = 2     # the cap's worst case: one token per two characters (the estimate uses four)
STATUSES = ("ok", "bad_reply", "error", "refused", "reused", "backfilled")

DDL = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS price_book (
    price_id INTEGER PRIMARY KEY AUTOINCREMENT,
    model TEXT NOT NULL,
    input_per_mtok REAL NOT NULL,
    output_per_mtok REAL NOT NULL,
    cache_write_per_mtok REAL,          -- NULL: none listed; cache tokens are then priced at the input rate
    cache_read_per_mtok REAL,
    max_prompt_tokens INTEGER,          -- NULL: the price holds for any prompt size
    effective_from TEXT NOT NULL,       -- a date or a UTC timestamp, compared as text with a call's time
    verified_on TEXT,                   -- the date someone read the live pricing page; NULL = never checked
    source TEXT,                        -- the page it was read from
    added_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS campaigns (
    name TEXT PRIMARY KEY,
    cap_microusd INTEGER NOT NULL CHECK (cap_microusd >= 0),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cap_changes (
    change_id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign TEXT NOT NULL REFERENCES campaigns(name),
    cap_microusd INTEGER NOT NULL CHECK (cap_microusd >= 0),
    reason TEXT NOT NULL,
    at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runs (
    run_id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign TEXT NOT NULL REFERENCES campaigns(name),
    started_at TEXT NOT NULL,
    model TEXT NOT NULL,
    recipe TEXT,
    sample_name TEXT,
    max_sessions INTEGER,
    stopped_by TEXT                     -- set once, at the end
);

CREATE TABLE IF NOT EXISTS calls (
    call_id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL REFERENCES runs(run_id),
    at TEXT NOT NULL,
    model TEXT NOT NULL,                -- as the API echoed it (the requested id when it echoed none)
    kind TEXT NOT NULL,                 -- window, merge (session: a backfilled per-session total)
    platform TEXT,
    session_export_id TEXT,
    window_no INTEGER,
    attempt INTEGER,
    status TEXT NOT NULL CHECK (status IN ('ok', 'bad_reply', 'error', 'refused', 'reused', 'backfilled')),
    stop_reason TEXT,
    request_id TEXT,
    input_tokens INTEGER,
    output_tokens INTEGER,
    cache_creation_tokens INTEGER,
    cache_read_tokens INTEGER,
    usage_json TEXT,
    est_input_tokens INTEGER,
    rate_input_per_mtok REAL,
    rate_output_per_mtok REAL,
    rate_cache_write_per_mtok REAL,     -- the rate actually applied: the input rate when the price row lists none
    rate_cache_read_per_mtok REAL,
    price_id INTEGER REFERENCES price_book(price_id),
    cost_microusd INTEGER NOT NULL DEFAULT 0,
    log_key TEXT UNIQUE                 -- backfill-log only: the log line's at and session id, so no line is added twice
);
CREATE INDEX IF NOT EXISTS calls_by_run ON calls(run_id);

CREATE TABLE IF NOT EXISTS replies (
    call_id INTEGER PRIMARY KEY REFERENCES calls(call_id),
    model TEXT NOT NULL,                -- the model id that was requested
    effort TEXT,                        -- the effort that was requested (NULL: none)
    prompt_sha256 TEXT NOT NULL,
    reply_text TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS replies_by_prompt ON replies(prompt_sha256, model);

CREATE TABLE IF NOT EXISTS samples (
    name TEXT PRIMARY KEY,
    n INTEGER NOT NULL,
    seed TEXT,                          -- NULL: order 004's deterministic spread by size, which needs no seed
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sample_sessions (
    name TEXT NOT NULL REFERENCES samples(name),
    position INTEGER NOT NULL,
    platform TEXT,
    session_export_id TEXT NOT NULL,
    PRIMARY KEY (name, position)
);

-- Order 006 (schema 2) ------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS results (
    result_id INTEGER PRIMARY KEY AUTOINCREMENT,
    platform TEXT NOT NULL DEFAULT '',
    account TEXT NOT NULL DEFAULT '',
    session_export_id TEXT NOT NULL,
    recipe TEXT NOT NULL,
    model TEXT NOT NULL,
    input_fingerprint TEXT NOT NULL,    -- sha256 of the kept messages as rendered for the model (no title, no dates)
    prompt_sha256 TEXT,                 -- sha256 of the recipe name and its prompt constants
    generated_at TEXT NOT NULL,         -- what every map's row carries, so a rebuilt map gets the same rows
    run_id INTEGER REFERENCES runs(run_id),   -- NULL: imported from a map (the order 004 pilot)
    text TEXT NOT NULL,                 -- the top line
    topics_json TEXT NOT NULL,          -- [{title, text, messages: [message export ids], subtopics: [...]}]
    text_sha256 TEXT NOT NULL,
    UNIQUE (platform, account, session_export_id, recipe, model, input_fingerprint)
);

CREATE TABLE IF NOT EXISTS reviews (
    review_id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    reviewer TEXT NOT NULL,
    model TEXT NOT NULL,
    recipe TEXT NOT NULL,
    prompt_sha256 TEXT NOT NULL,
    sample_name TEXT,
    n INTEGER NOT NULL,
    n_right INTEGER NOT NULL,
    n_minor INTEGER NOT NULL,
    n_wrong INTEGER NOT NULL,
    verdicts_json TEXT NOT NULL,        -- [{platform, session_export_id, verdict}]; no note text
    CHECK (n = n_right + n_minor + n_wrong)
);

-- Order 020 (schema 3) ------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS page_calls (
    call_id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    page_run TEXT NOT NULL,             -- one search on the web page, and any Go from its grid
    bundle TEXT,                        -- the session id of the bundle the call is about; NULL: not about one bundle
    purpose TEXT NOT NULL,              -- router, search, go
    model TEXT NOT NULL,                -- the model id that was requested
    status TEXT NOT NULL,               -- ok, or unpriced (no price row in effect: cost 0, tokens still kept)
    input_tokens INTEGER,
    output_tokens INTEGER,
    cache_creation_tokens INTEGER,
    cache_read_tokens INTEGER,
    rate_input_per_mtok REAL,
    rate_output_per_mtok REAL,
    rate_cache_write_per_mtok REAL,
    rate_cache_read_per_mtok REAL,
    price_id INTEGER REFERENCES price_book(price_id),
    cost_microusd INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS page_calls_by_run ON page_calls(page_run);
CREATE INDEX IF NOT EXISTS page_calls_by_bundle ON page_calls(bundle);

-- Order 023 (schema 4) ------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS page_results (
    result_id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    action TEXT NOT NULL,               -- agent_summary | decided
    scope TEXT NOT NULL,                -- message | bundle
    session_id TEXT NOT NULL,           -- the platform's session id, as the card names it
    material_sha256 TEXT NOT NULL,      -- sha256 of the material sent; the same material finds this row again
    message_ids_json TEXT NOT NULL,     -- the message ids in the material, in order
    left_out_json TEXT NOT NULL,        -- the message ids of the bundle that did not fit the call
    prompt TEXT NOT NULL,               -- the prompt's name (prompts/<name>.md)
    model TEXT NOT NULL,
    page_run TEXT NOT NULL,
    cost_microusd INTEGER NOT NULL DEFAULT 0,
    text TEXT NOT NULL,                 -- the result as the model wrote it
    sources_json TEXT NOT NULL          -- [{session_id, message_id, in_material}]
);
CREATE INDEX IF NOT EXISTS page_results_by_material ON page_results(action, scope, session_id, material_sha256);

-- Order 028 (schema 5) ------------------------------------------------------------------------------------
-- Research across the whole library. Insert-only: a run's state is read from its rows, so a stopped run goes on
-- after a restart of the page, and a batch already paid for is never paid for again.
CREATE TABLE IF NOT EXISTS research_runs (
    run_id TEXT PRIMARY KEY,            -- also the page_run its model calls are logged under in page_calls
    at TEXT NOT NULL,
    question TEXT NOT NULL,
    depth TEXT NOT NULL,                -- meaning | summaries | every
    model TEXT NOT NULL,
    meaning_n INTEGER,                  -- depth meaning: how many chats were picked
    plan_json TEXT NOT NULL,            -- the session ids to read, in order (summaries: the pick step's own list)
    estimate_json TEXT NOT NULL         -- what the page showed before the yes
);
CREATE TABLE IF NOT EXISTS research_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES research_runs(run_id),
    at TEXT NOT NULL,
    kind TEXT NOT NULL,                 -- approved | stopped | finished | picked | error
    cap_microusd INTEGER,               -- approved: the cap typed for the run (it covers what was spent before too)
    detail_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS research_events_by_run ON research_events(run_id);
CREATE TABLE IF NOT EXISTS research_batches (
    batch_id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES research_runs(run_id),
    at TEXT NOT NULL,
    step TEXT NOT NULL,                 -- pick (read the summaries) | read (read the chats)
    n INTEGER NOT NULL,                 -- the batch's place in its step, from 1
    material_sha256 TEXT NOT NULL,      -- sha256 of the prompt and the material: the same material finds this row again
    question_sha256 TEXT NOT NULL,
    prompt TEXT NOT NULL,
    model TEXT NOT NULL,
    session_ids_json TEXT NOT NULL,     -- the sessions in the batch
    complete_json TEXT NOT NULL,        -- the sessions whose last part is in this batch
    reused_from INTEGER,                -- a stored batch with the same material: no call, no cost
    stop_reason TEXT,
    input_tokens INTEGER, output_tokens INTEGER,
    cost_microusd INTEGER NOT NULL DEFAULT 0,
    reply_text TEXT NOT NULL,           -- what the model wrote, kept so it is never bought twice
    found_json TEXT NOT NULL,           -- read: the checked items; pick: the session ids picked
    rejected_json TEXT NOT NULL         -- lines that named ids not in the batch, or could not be read
);
CREATE INDEX IF NOT EXISTS research_batches_by_run ON research_batches(run_id);
CREATE INDEX IF NOT EXISTS research_batches_by_material ON research_batches(step, prompt, model, question_sha256,
                                                                            material_sha256);

-- Order 037 (schema 6) ------------------------------------------------------------------------------------
-- The skill improvement hook. Insert-only: a proposal's state (waiting, approved, declined, undone) is read from the
-- decision, change and undo rows after it.
CREATE TABLE IF NOT EXISTS skill_hooks (
    hook_id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    page_run TEXT NOT NULL,             -- the run it came from (a search's page run, a chase's run, a research run id)
    kind TEXT NOT NULL,                 -- answer | search | go | card | hardsearch | research
    purpose TEXT NOT NULL,              -- the purpose its call has in page_calls
    model TEXT NOT NULL,
    question TEXT NOT NULL,             -- what Todd asked in that run
    skill TEXT,                         -- the skill the run used, if any
    status TEXT NOT NULL,               -- asked (it answered) | skipped (no room under the run's cap) | error
    cost_microusd INTEGER NOT NULL DEFAULT 0,
    input_tokens INTEGER, output_tokens INTEGER,
    stop_reason TEXT,
    note TEXT,
    reply_text TEXT                     -- what the model wrote, kept so it is never bought twice
);
CREATE INDEX IF NOT EXISTS skill_hooks_by_run ON skill_hooks(page_run);
CREATE TABLE IF NOT EXISTS skill_proposals (
    proposal_id INTEGER PRIMARY KEY AUTOINCREMENT,
    hook_id INTEGER NOT NULL REFERENCES skill_hooks(hook_id),
    at TEXT NOT NULL,
    skill TEXT NOT NULL,                -- the skill's name (a new one for a new skill)
    is_new INTEGER NOT NULL,            -- 1: a new skill file
    section TEXT NOT NULL,              -- label | match | search | answer for a change; file for a new skill
    text TEXT NOT NULL,                 -- the section's whole new text, or the new skill file's whole text
    why TEXT NOT NULL                   -- what would change and why, in the model's words
);
CREATE INDEX IF NOT EXISTS skill_proposals_by_hook ON skill_proposals(hook_id);
CREATE TABLE IF NOT EXISTS skill_remarks (
    remark_id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    page_run TEXT,                      -- the run it is about; NULL: about no one run
    kind TEXT,
    skill TEXT,                         -- the skill it is about; NULL: none named
    text TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS skill_decisions (
    decision_id INTEGER PRIMARY KEY AUTOINCREMENT,
    proposal_id INTEGER NOT NULL REFERENCES skill_proposals(proposal_id),
    at TEXT NOT NULL,
    decision TEXT NOT NULL CHECK (decision IN ('approved', 'declined'))
);
CREATE TABLE IF NOT EXISTS skill_changes (
    change_id INTEGER PRIMARY KEY AUTOINCREMENT,
    proposal_id INTEGER NOT NULL REFERENCES skill_proposals(proposal_id),
    at TEXT NOT NULL,
    skill TEXT NOT NULL,
    path TEXT NOT NULL,                 -- the skill file that was written
    before_text TEXT,                   -- the file before the change; NULL: there was no file (a new skill)
    after_text TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS skill_undos (
    undo_id INTEGER PRIMARY KEY AUTOINCREMENT,
    change_id INTEGER NOT NULL REFERENCES skill_changes(change_id),
    at TEXT NOT NULL
);
"""

INSERT_ONLY = ("price_book", "campaigns", "cap_changes", "calls", "replies", "samples", "sample_sessions", "results",
               "reviews", "page_calls", "page_results", "research_runs", "research_events", "research_batches",
               "skill_hooks", "skill_proposals", "skill_remarks", "skill_decisions", "skill_changes", "skill_undos")
TRIGGERS = "".join(
    f"CREATE TRIGGER IF NOT EXISTS {t}_insert_only BEFORE UPDATE ON {t}\n"
    f"BEGIN SELECT RAISE(ABORT, '{t} is insert-only: a correction is a new row'); END;\n"
    f"CREATE TRIGGER IF NOT EXISTS {t}_no_delete BEFORE DELETE ON {t}\n"
    f"BEGIN SELECT RAISE(ABORT, '{t} keeps every row'); END;\n" for t in INSERT_ONLY) + """
CREATE TRIGGER IF NOT EXISTS runs_stop_once BEFORE UPDATE ON runs
WHEN OLD.stopped_by IS NOT NULL OR NEW.run_id IS NOT OLD.run_id OR NEW.campaign IS NOT OLD.campaign
  OR NEW.started_at IS NOT OLD.started_at OR NEW.model IS NOT OLD.model OR NEW.recipe IS NOT OLD.recipe
  OR NEW.sample_name IS NOT OLD.sample_name OR NEW.max_sessions IS NOT OLD.max_sessions
BEGIN SELECT RAISE(ABORT, 'a run row changes only once, to set stopped_by'); END;
CREATE TRIGGER IF NOT EXISTS runs_no_delete BEFORE DELETE ON runs
BEGIN SELECT RAISE(ABORT, 'runs keeps every row'); END;
"""


class RunStop(HarvestError):
    """The guard stopped a run before a request. `kind` is what the run reports as stopped_by."""

    kind = "guard"


class CapReached(RunStop):
    kind = "cap-usd"

    def __init__(self, spent: int, cap: int, worst: int):
        self.spent, self.cap, self.worst = spent, cap, worst
        super().__init__(f"Stopped by cap-usd: spent {usd(spent)} of the {usd(cap)} cap; the next call could have cost "
                         f"up to {usd(worst)}. Raise the cap with scripts/spend.py raise-cap to go on.")


class PromptOverPriceLimit(RunStop):
    kind = "max-prompt-tokens"

    def __init__(self, worst_tokens: int, limit: int):
        self.worst_tokens, self.limit = worst_tokens, limit
        super().__init__(f"Stopped: a prompt could reach {worst_tokens:,} tokens (worst case), past the "
                         f"{limit:,}-token limit of the price row in effect. Nothing was called for it.")


# --- small helpers ---------------------------------------------------------------------------------------

def now_utc() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def today_utc() -> dt.date:
    return dt.datetime.now(dt.timezone.utc).date()


def to_microusd(dollars) -> int:
    return int((Decimal(str(dollars)) * 1_000_000).to_integral_value(ROUND_HALF_EVEN))


def usd(micro: int | None) -> str:
    return "$" + format(Decimal(micro or 0) / 1_000_000, ",.6f").rstrip("0").rstrip(".") if micro else "$0"


def prompt_sha256(system: str, user: str, max_tokens: int) -> str:
    return hashlib.sha256(json.dumps([system, user, max_tokens], ensure_ascii=False).encode("utf-8")).hexdigest()


def worst_prompt_tokens(prompt_chars: int) -> int:
    return math.ceil(prompt_chars / WORST_CHARS_PER_TOKEN)


# --- the store -------------------------------------------------------------------------------------------

def store_path(path: Path | None = None) -> Path:
    return Path(path or config.SPEND_STORE).expanduser()


def connect(path: Path | None = None) -> sqlite3.Connection:
    """Open the spend store, creating it (and seeding the price book once) when it is new."""
    path = store_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode = WAL")
    con.execute("PRAGMA foreign_keys = ON")
    have = None
    try:
        have = con.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
    except sqlite3.OperationalError:
        pass
    if have is not None and have[0] != SCHEMA_VERSION and have[0] not in OLDER_SCHEMAS:
        con.close()
        raise ConfigError(f"The spend store at {path} is schema {have[0]}; this build reads schema {SCHEMA_VERSION}.")
    con.executescript(DDL + TRIGGERS)   # CREATE ... IF NOT EXISTS: on an older store this only adds tables
    with con:
        con.execute("INSERT OR IGNORE INTO meta VALUES ('schema_version', ?)", (SCHEMA_VERSION,))
        con.execute("UPDATE meta SET value = ? WHERE key = 'schema_version'", (SCHEMA_VERSION,))
        if con.execute("SELECT COUNT(*) FROM price_book").fetchone()[0] == 0:
            at = now_utc()
            for model, (pin, pout) in config.PRICES.items():
                con.execute("INSERT INTO price_book (model, input_per_mtok, output_per_mtok, effective_from, verified_on, "
                            "source, added_at) VALUES (?, ?, ?, ?, NULL, ?, ?)",
                            (model, pin, pout, SEED_EFFECTIVE_FROM, SEED_SOURCE, at))
            con.execute("INSERT INTO price_book (model, input_per_mtok, output_per_mtok, effective_from, verified_on, "
                        "source, added_at) VALUES (?, 1.00, 5.00, '2000-01-01', NULL, ?, ?)", (FAKE_MODEL, FAKE_SOURCE, at))
    return con


# --- prices ----------------------------------------------------------------------------------------------

def add_price(con, model: str, input_per_mtok: float, output_per_mtok: float, verified_on: str | None, source: str | None,
              cache_write: float | None = None, cache_read: float | None = None, max_prompt_tokens: int | None = None,
              effective_from: str | None = None) -> int:
    if verified_on is not None:
        dt.date.fromisoformat(verified_on)
    for v in (input_per_mtok, output_per_mtok, cache_write, cache_read):
        if v is not None and v < 0:
            raise ConfigError("A price cannot be negative.")
    with con:
        cur = con.execute("INSERT INTO price_book (model, input_per_mtok, output_per_mtok, cache_write_per_mtok, "
                          "cache_read_per_mtok, max_prompt_tokens, effective_from, verified_on, source, added_at) "
                          "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                          (model, input_per_mtok, output_per_mtok, cache_write, cache_read, max_prompt_tokens,
                           effective_from or verified_on or today_utc().isoformat(), verified_on, source, now_utc()))
    return cur.lastrowid


def price_row(con, price_id: int) -> sqlite3.Row:
    row = con.execute("SELECT * FROM price_book WHERE price_id = ?", (price_id,)).fetchone()
    if row is None:
        raise ConfigError(f"No price row {price_id}: scripts/spend.py prices lists them.")
    return row


def price_in_effect(con, model: str, at: str | None = None) -> sqlite3.Row | None:
    """The newest row for the model whose effective_from is not after `at` (default: now)."""
    return con.execute("SELECT * FROM price_book WHERE model = ? AND effective_from <= ? "
                       "ORDER BY effective_from DESC, price_id DESC LIMIT 1", (model, at or now_utc())).fetchone()


def is_fake_seed(row) -> bool:
    return row is not None and row["model"] == FAKE_MODEL and row["source"] == FAKE_SOURCE


def check_price_fresh(con, model: str, today: dt.date | None = None) -> sqlite3.Row:
    """The gate before --run: a price row in effect now, verified within PRICE_MAX_AGE_DAYS, with a source."""
    today = today or today_utc()
    row = price_in_effect(con, model)
    fix = (f"Read the live Anthropic pricing page and record it: scripts/spend.py add-price {model} IN OUT "
           "--verified-on YYYY-MM-DD --source URL. Nothing was called.")
    if row is None:
        raise ConfigError(f"No price for {model} in the price book. {fix}")
    if is_fake_seed(row):
        return row
    if not row["source"]:
        raise ConfigError(f"The price in effect for {model} (row {row['price_id']}) has no source. {fix}")
    if not row["verified_on"]:
        raise ConfigError(f"The price in effect for {model} (row {row['price_id']}) was never checked against the live "
                          f"page. {fix}")
    age = (today - dt.date.fromisoformat(row["verified_on"])).days
    if age > config.PRICE_MAX_AGE_DAYS or age < 0:
        raise ConfigError(f"The price in effect for {model} was checked {row['verified_on']}, {age} days ago; a run "
                          f"needs one checked within {config.PRICE_MAX_AGE_DAYS} days. {fix}")
    return row


def rates(row) -> tuple[float, float, float, float]:
    """(input, output, cache write, cache read) per million tokens; a missing cache rate is the input rate."""
    cw = row["cache_write_per_mtok"] if row["cache_write_per_mtok"] is not None else row["input_per_mtok"]
    cr = row["cache_read_per_mtok"] if row["cache_read_per_mtok"] is not None else row["input_per_mtok"]
    return row["input_per_mtok"], row["output_per_mtok"], cw, cr


def cost_microusd(r: tuple, input_tokens=0, output_tokens=0, cache_creation=0, cache_read=0) -> int:
    """Tokens times dollars per million tokens is micro-dollars. Summed exactly, rounded once."""
    total = sum(Decimal(str(rate)) * int(tok or 0)
                for rate, tok in zip(r, (input_tokens, output_tokens, cache_creation, cache_read)))
    return int(total.to_integral_value(ROUND_HALF_EVEN))


# A model's second, higher price for a long prompt: (prompt tokens it starts above, input, output per 1M tokens).
# Order 023, from docs/reports/mac/025-password.md (checked Dec 13, 2026 against the live pricing page). The price
# book holds one price per model, so the higher one is kept here.
LONG_PROMPT_PRICES = {"claude-haiku-5-5": (100_000, 0.50, 2.50)}


def long_prompt_rates(model: str, r: tuple, prompt_tokens: int) -> tuple | None:
    """The rates for a prompt of `prompt_tokens` when it passes the model's long-prompt size, else None. Cache rates
    rise in the same proportion as the input rate."""
    tier = LONG_PROMPT_PRICES.get(model)
    if tier is None or prompt_tokens <= tier[0]:
        return None
    pin, pout = tier[1], tier[2]
    scale = Decimal(str(pin)) / Decimal(str(r[0])) if r[0] else Decimal(1)
    return pin, pout, float(Decimal(str(r[2])) * scale), float(Decimal(str(r[3])) * scale)


def worst_cost(r: tuple, prompt_chars: int, max_tokens: int) -> int:
    """What the next call could cost at most: the prompt at one token per two characters, and a full reply."""
    return cost_microusd(r, worst_prompt_tokens(prompt_chars), max_tokens)


# --- campaigns -------------------------------------------------------------------------------------------

def campaign_cap(con, name: str) -> int | None:
    row = con.execute("SELECT cap_microusd FROM cap_changes WHERE campaign = ? ORDER BY change_id DESC LIMIT 1",
                      (name,)).fetchone()
    if row is None:
        row = con.execute("SELECT cap_microusd FROM campaigns WHERE name = ?", (name,)).fetchone()
    return None if row is None else row[0]


def ensure_campaign(con, name: str, cap_usd) -> int:
    """The first use of a name stores its cap; later uses must give the same cap (raise-cap changes it)."""
    if not name:
        raise ConfigError("A campaign needs a name.")
    cap = to_microusd(cap_usd)
    have = campaign_cap(con, name)
    if have is None:
        with con:
            con.execute("INSERT INTO campaigns VALUES (?, ?, ?)", (name, cap, now_utc()))
        return cap
    if have != cap:
        raise ConfigError(f"Campaign {name!r} has a cap of {usd(have)}, not {usd(cap)}. To change it, Todd's go and "
                          f"scripts/spend.py raise-cap {name} NEW_USD --reason \"...\". Nothing was called.")
    return have


def raise_cap(con, name: str, new_usd, reason: str) -> tuple[int, int]:
    have = campaign_cap(con, name)
    if have is None:
        raise ConfigError(f"No campaign {name!r}.")
    if not (reason or "").strip():
        raise ConfigError("raise-cap needs --reason.")
    new = to_microusd(new_usd)
    if new == have:
        raise ConfigError(f"Campaign {name!r} already has a cap of {usd(have)}.")
    with con:
        con.execute("INSERT INTO cap_changes (campaign, cap_microusd, reason, at) VALUES (?, ?, ?, ?)",
                    (name, new, reason.strip(), now_utc()))
    return have, new


def spent(con, campaign: str) -> int:
    return con.execute("SELECT COALESCE(SUM(c.cost_microusd), 0) FROM calls c JOIN runs r USING (run_id) "
                       "WHERE r.campaign = ?", (campaign,)).fetchone()[0]


def start_run(con, campaign: str, model: str, recipe: str | None, sample_name: str | None = None,
              max_sessions: int | None = None, started_at: str | None = None) -> int:
    with con:
        cur = con.execute("INSERT INTO runs (campaign, started_at, model, recipe, sample_name, max_sessions) "
                          "VALUES (?, ?, ?, ?, ?, ?)", (campaign, started_at or now_utc(), model, recipe, sample_name,
                                                         max_sessions))
    return cur.lastrowid


def end_run(con, run_id: int, stopped_by: str) -> None:
    with con:
        con.execute("UPDATE runs SET stopped_by = ? WHERE run_id = ? AND stopped_by IS NULL", (stopped_by, run_id))


# --- samples ---------------------------------------------------------------------------------------------

def get_sample(con, name: str) -> tuple[sqlite3.Row, list[tuple[str, str]]] | None:
    row = con.execute("SELECT * FROM samples WHERE name = ?", (name,)).fetchone()
    if row is None:
        return None
    members = [(r["platform"], r["session_export_id"]) for r in con.execute(
        "SELECT platform, session_export_id FROM sample_sessions WHERE name = ? ORDER BY position", (name,))]
    return row, members


def create_sample(con, name: str, n: int, members: list[tuple[str, str]], seed: str | None = None) -> None:
    with con:
        con.execute("INSERT INTO samples VALUES (?, ?, ?, ?)", (name, n, seed, now_utc()))
        con.executemany("INSERT INTO sample_sessions VALUES (?, ?, ?, ?)",
                        [(name, i, p, e) for i, (p, e) in enumerate(members, 1)])


# --- results (order 006) ---------------------------------------------------------------------------------

RESULT_KEY = ("platform", "account", "session_export_id", "recipe", "model", "input_fingerprint")


def sha256_text(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def topics_json(topics: list[dict]) -> str:
    """Topics as stored: title, text, message export ids and subtopics, in order. Deterministic."""
    def one(t):
        return {"title": t.get("title"), "text": t.get("text"), "messages": list(t.get("messages") or []),
                "subtopics": [one(x) for x in t.get("subtopics") or []]}
    return json.dumps([one(t) for t in topics or []], ensure_ascii=False, separators=(",", ":"))


def store_result(con, *, platform: str | None, account: str | None, session_export_id: str, recipe: str, model: str,
                 input_fingerprint: str, prompt_sha256: str | None, generated_at: str, run_id: int | None, text: str,
                 topics: list[dict]) -> tuple[sqlite3.Row, bool]:
    """Store one finished summary, committed. The same input, model and recipe is stored once: a second store returns
    the first row and False."""
    if not (text or "").strip():
        raise ValueError("An empty summary is not stored.")
    key = (platform or "", account or "", session_export_id, recipe, model, input_fingerprint)
    with con:
        cur = con.execute("INSERT OR IGNORE INTO results (platform, account, session_export_id, recipe, model, "
                          "input_fingerprint, prompt_sha256, generated_at, run_id, text, topics_json, text_sha256) "
                          "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                          (*key, prompt_sha256, generated_at, run_id, text, topics_json(topics), sha256_text(text)))
    row = con.execute("SELECT * FROM results WHERE " + " AND ".join(f"{k} = ?" for k in RESULT_KEY), key).fetchone()
    return row, cur.rowcount == 1


def results(con) -> list[sqlite3.Row]:
    return con.execute("SELECT * FROM results ORDER BY result_id").fetchall()


# --- reviews and the gate (order 006) ---------------------------------------------------------------------

VERDICTS = ("right", "minor", "wrong")


def add_review(con, reviewer: str, model: str, recipe: str, prompt_sha256: str, sample_name: str | None,
               verdicts: list[tuple[str, str, str]], at: str | None = None) -> int:
    """verdicts: (platform, session export id, verdict) per session read. Counts only; no note text."""
    bad = [v for _p, _e, v in verdicts if v not in VERDICTS]
    if bad:
        raise ConfigError(f"A verdict is one of {', '.join(VERDICTS)}; got {bad[0]!r}.")
    if not verdicts:
        raise ConfigError("A review needs at least one verdict.")
    n = {v: sum(1 for *_x, w in verdicts if w == v) for v in VERDICTS}
    body = json.dumps([{"platform": p, "session_export_id": e, "verdict": v} for p, e, v in verdicts],
                      ensure_ascii=False, separators=(",", ":"))
    with con:
        cur = con.execute("INSERT INTO reviews (at, reviewer, model, recipe, prompt_sha256, sample_name, n, n_right, "
                          "n_minor, n_wrong, verdicts_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                          (at or now_utc(), reviewer, model, recipe, prompt_sha256, sample_name, len(verdicts),
                           n["right"], n["minor"], n["wrong"], body))
    return cur.lastrowid


def latest_review(con, model: str, recipe: str, prompt_sha256: str) -> sqlite3.Row | None:
    return con.execute("SELECT * FROM reviews WHERE model = ? AND recipe = ? AND prompt_sha256 = ? "
                       "ORDER BY review_id DESC LIMIT 1", (model, recipe, prompt_sha256)).fetchone()


def review_passes(row) -> bool:
    return (row is not None and row["n"] >= config.GATE_MIN_REVIEWED and row["n_wrong"] == 0
            and row["n_minor"] <= config.GATE_MAX_MINOR)


def sessions_in_campaign(con, campaign: str) -> int:
    """Sessions the campaign has summarized or paid for so far: distinct sessions with an ok, reused or backfilled
    call row in any of its runs."""
    return con.execute("SELECT COUNT(*) FROM (SELECT DISTINCT c.platform, c.session_export_id FROM calls c "
                       "JOIN runs r USING (run_id) WHERE r.campaign = ? AND c.session_export_id IS NOT NULL "
                       "AND c.status IN ('ok', 'reused', 'backfilled'))", (campaign,)).fetchone()[0]


class ReviewNeeded(ConfigError):
    """The gate before a run past config.GATE_FREE_SESSIONS: no passing review for this model, recipe and prompt."""


def check_gate(con, campaign: str, planned: int, model: str, recipe: str, prompt_sha256: str) -> dict:
    """Refuse a run that would take the campaign past GATE_FREE_SESSIONS summarized sessions in all, unless the newest
    review for the same model, recipe and prompt read at least GATE_MIN_REVIEWED with none wrong and at most
    GATE_MAX_MINOR minor. Returns the figures it decided on."""
    done = sessions_in_campaign(con, campaign)
    out = {"done": done, "planned": planned, "total": done + planned, "free": config.GATE_FREE_SESSIONS,
           "review": None, "needed": done + planned > config.GATE_FREE_SESSIONS}
    if not out["needed"]:
        return out
    row = latest_review(con, model, recipe, prompt_sha256)
    out["review"] = row["review_id"] if row is not None else None
    if review_passes(row):
        return out
    why = ("there is no review of this model, recipe and prompt" if row is None else
           f"the newest review of this model, recipe and prompt read {row['n']} with {row['n_minor']} minor and "
           f"{row['n_wrong']} wrong (a pass needs at least {config.GATE_MIN_REVIEWED}, none wrong, at most "
           f"{config.GATE_MAX_MINOR} minor)")
    raise ReviewNeeded(
        f"Stopped by the review gate: this run would take campaign {campaign!r} to {done + planned:,} summarized "
        f"sessions, past the {config.GATE_FREE_SESSIONS} allowed without a review, and {why}. Review a sample first: "
        "scripts/review_summaries.py --sample 10 --seed S --sample-name NAME, read the files once, then "
        "scripts/review_summaries.py --record --sample-name NAME --verdicts FILE --reviewer claude-code|todd. "
        "Nothing was called.")


# --- one guarded call ------------------------------------------------------------------------------------

class Meter:
    """Every request of a run goes through call(): reuse a stored ok reply, refuse a prompt past the price row's size
    limit, refuse a call that could pass the campaign's cap, make the request, and write its row (and reply) the
    moment it returns. Errors are written too, with whatever usage they carried, and then re-raised."""

    def __init__(self, con, run_id: int, campaign: str, model_id: str, effort: str | None = None,
                 clock: Callable[[], str] = now_utc):
        self.con, self.run_id, self.campaign = con, run_id, campaign
        self.model_id, self.effort, self.clock = model_id, effort, clock
        self.cap = campaign_cap(con, campaign)
        if self.cap is None:
            raise ConfigError(f"No campaign {campaign!r}.")
        self.spent = spent(con, campaign)
        self.counts = {"calls": 0, "reused": 0}

    def _price(self, at: str):
        row = price_in_effect(self.con, self.model_id, at)
        if row is None:
            raise ConfigError(f"No price for {self.model_id} in the price book; nothing was called.")
        return row

    def _row(self, at, model, kind, where, status, usage: dict, price, est_in, request_id=None, stop_reason=None) -> int:
        r = rates(price)
        cost = cost_microusd(r, usage.get("input_tokens"), usage.get("output_tokens"),
                             usage.get("cache_creation_tokens"), usage.get("cache_read_tokens"))
        cur = self.con.execute(
            "INSERT INTO calls (run_id, at, model, kind, platform, session_export_id, window_no, attempt, status, "
            "stop_reason, request_id, input_tokens, output_tokens, cache_creation_tokens, cache_read_tokens, usage_json, "
            "est_input_tokens, rate_input_per_mtok, rate_output_per_mtok, rate_cache_write_per_mtok, "
            "rate_cache_read_per_mtok, price_id, cost_microusd) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, "
            "?, ?, ?, ?, ?, ?, ?)",
            (self.run_id, at, model, kind, where.get("platform"), where.get("session_export_id"), where.get("window_no"),
             where.get("attempt"), status, stop_reason, request_id, usage.get("input_tokens"), usage.get("output_tokens"),
             usage.get("cache_creation_tokens"), usage.get("cache_read_tokens"), usage.get("usage_json"), est_in,
             *r, price["price_id"], cost))
        self.spent += cost
        return cur.lastrowid

    def call(self, model, system: str, user: str, max_tokens: int, check: Callable, kind: str, **where):
        """check(text) -> (result, note); note None means the reply is usable. Returns (result, note, usage)."""
        h = prompt_sha256(system, user, max_tokens)
        chars = len(system) + len(user)
        est_in = math.ceil(chars / 4)
        zero = {"input_tokens": 0, "output_tokens": 0, "cache_creation_tokens": 0, "cache_read_tokens": 0}
        for (text,) in self.con.execute(
                "SELECT r.reply_text FROM replies r JOIN calls c USING (call_id) WHERE r.prompt_sha256 = ? AND "
                "r.model = ? AND r.effort IS ? AND c.status = 'ok' ORDER BY r.call_id LIMIT 1", (h, self.model_id,
                                                                                                   self.effort)):
            result, note = check(text)
            if note is None:
                at = self.clock()
                with self.con:
                    self._row(at, self.model_id, kind, where, "reused", zero, self._price(at), est_in)
                self.counts["reused"] += 1
                return result, None, dict(zero)
        at = self.clock()
        price = self._price(at)
        if price["max_prompt_tokens"] is not None and worst_prompt_tokens(chars) > price["max_prompt_tokens"]:
            raise PromptOverPriceLimit(worst_prompt_tokens(chars), price["max_prompt_tokens"])
        worst = worst_cost(rates(price), chars, max_tokens)
        if self.spent + worst > self.cap:
            raise CapReached(self.spent, self.cap, worst)
        try:
            text, usage = model.complete(system, user, max_tokens)
        except Exception as e:
            u = dict(getattr(e, "usage", None) or {})
            with self.con:
                self._row(self.clock(), u.get("model") or self.model_id, kind, where, "error", u, price, est_in,
                          request_id=u.get("request_id") or getattr(e, "request_id", None))
            self.counts["calls"] += 1
            raise
        result, note = check(text)
        stop = usage.get("stop_reason")
        status = "ok" if note is None else ("refused" if stop == "refusal" else "bad_reply")
        with self.con:
            cid = self._row(self.clock(), usage.get("model") or self.model_id, kind, where, status, usage, price, est_in,
                            request_id=usage.get("request_id"), stop_reason=stop)
            self.con.execute("INSERT INTO replies VALUES (?, ?, ?, ?, ?)", (cid, self.model_id, self.effort, h, text or ""))
        self.counts["calls"] += 1
        return result, note, usage


# --- calibration -----------------------------------------------------------------------------------------

PILOT_RATIO_IN = 1.56     # actual over estimated tokens in the order 004 pilot (1,456,689 / 932,654)
PILOT_RATIO_OUT = 1.40    # 106,682 / 76,400
MIN_CALLS_FOR_RATIO = 50


def ratios(con, model: str, out_window: int, out_merge: int) -> tuple[float, float, str]:
    """(input ratio, output ratio, where from). The store's own once it has 50 live ok calls with an estimate."""
    row = con.execute(
        "SELECT COUNT(*), SUM(COALESCE(input_tokens, 0) + COALESCE(cache_creation_tokens, 0) + "
        "COALESCE(cache_read_tokens, 0)), SUM(est_input_tokens), SUM(output_tokens), "
        "SUM(CASE kind WHEN 'merge' THEN ? ELSE ? END) FROM calls WHERE status = 'ok' AND model = ? "
        "AND est_input_tokens IS NOT NULL AND input_tokens IS NOT NULL", (out_merge, out_window, model)).fetchone()
    n, act_in, est_in, act_out, est_out = row
    if n >= MIN_CALLS_FOR_RATIO and est_in and est_out:
        return act_in / est_in, act_out / est_out, f"the spend store ({n:,} ok calls)"
    return PILOT_RATIO_IN, PILOT_RATIO_OUT, "the order 004 pilot"


# --- backfill --------------------------------------------------------------------------------------------

def backfill_log(con, log_path: Path, campaign: str, price_id: int, resolve: Callable | None = None) -> dict:
    """One `backfilled` row per ok line of a summarize-log.jsonl, priced at the row given. A line is never added
    twice (key: its at plus session_id). resolve(session_id) -> (platform, export_id) or None, when a map is given."""
    price = price_row(con, price_id)
    if campaign_cap(con, campaign) is None:
        raise ConfigError(f"No campaign {campaign!r}: give --cap-usd to create it.")
    lines = [json.loads(x) for x in Path(log_path).read_text(encoding="utf-8").splitlines() if x.strip()]
    out = {"lines": len(lines), "ok": 0, "skipped": 0, "failed": 0, "other": 0, "added": 0, "already": 0,
           "input_tokens": 0, "output_tokens": 0, "calls_in_log": 0, "cost_microusd": 0}
    for ln in lines:
        st = ln.get("status")
        out[st if st in ("ok", "skipped", "failed") else "other"] += 1
    oks = [ln for ln in lines if ln.get("status") == "ok"]
    keys = [f"{ln.get('at')}|{ln.get('session_id')}" for ln in oks]
    have = {k for (k,) in con.execute(f"SELECT log_key FROM calls WHERE log_key IN ({','.join('?' * len(keys))})",
                                      keys)} if keys else set()
    new = [(k, ln) for k, ln in zip(keys, oks) if k not in have]
    out["already"] = len(oks) - len(new)
    for _k, ln in zip(keys, oks):
        out["input_tokens"] += int(ln.get("input_tokens") or 0)
        out["output_tokens"] += int(ln.get("output_tokens") or 0)
        out["calls_in_log"] += int(ln.get("calls") or 0)
    if not new:
        return out
    r = rates(price)
    with con:
        run_id = con.execute("INSERT INTO runs (campaign, started_at, model, recipe, stopped_by) VALUES (?, ?, ?, ?, ?)",
                             (campaign, now_utc(), new[0][1].get("model") or price["model"], new[0][1].get("recipe"),
                              "backfill")).lastrowid
        for key, ln in new:
            where = resolve(ln.get("session_id")) if resolve else None
            tin, tout = int(ln.get("input_tokens") or 0), int(ln.get("output_tokens") or 0)
            cost = cost_microusd(r, tin, tout)
            con.execute("INSERT INTO calls (run_id, at, model, kind, platform, session_export_id, status, input_tokens, "
                        "output_tokens, usage_json, rate_input_per_mtok, rate_output_per_mtok, rate_cache_write_per_mtok, "
                        "rate_cache_read_per_mtok, price_id, cost_microusd, log_key) VALUES (?, ?, ?, 'session', ?, ?, "
                        "'backfilled', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (run_id, ln.get("at"), ln.get("model") or price["model"], where[0] if where else None,
                         where[1] if where else None, tin, tout,
                         json.dumps({"calls": ln.get("calls"), "from": "summarize-log"}), *r, price_id, cost, key))
            out["added"] += 1
    out["cost_microusd"] = sum(cost_microusd(r, ln.get("input_tokens"), ln.get("output_tokens")) for _k, ln in zip(keys, oks))
    return out


# --- reports ---------------------------------------------------------------------------------------------

GROUPS = {"run": "CAST(c.run_id AS TEXT)", "campaign": "r.campaign", "day": "substr(c.at, 1, 10)", "model": "c.model"}


def report(con, by: str = "campaign") -> list[dict]:
    if by not in GROUPS:
        raise ConfigError(f"--by is one of {', '.join(GROUPS)}, not {by!r}.")
    sql = (f"SELECT {GROUPS[by]} AS grp, COUNT(*) AS rows_, SUM(c.status NOT IN ('reused', 'backfilled')) AS requests, "
           "SUM(c.status = 'reused') AS reused, SUM(c.status = 'backfilled') AS backfilled, "
           "COALESCE(SUM(c.input_tokens), 0) AS input_tokens, COALESCE(SUM(c.output_tokens), 0) AS output_tokens, "
           "COALESCE(SUM(c.cache_creation_tokens), 0) AS cache_creation_tokens, "
           "COALESCE(SUM(c.cache_read_tokens), 0) AS cache_read_tokens, COALESCE(SUM(c.cost_microusd), 0) AS cost_microusd "
           f"FROM calls c JOIN runs r USING (run_id) GROUP BY grp ORDER BY grp")
    return [dict(row) for row in con.execute(sql)]


def reprice(con, price_id: int, campaign: str | None = None) -> dict:
    """What the stored tokens would cost under another price row. Reads only."""
    r = rates(price_row(con, price_id))
    sql = ("SELECT c.input_tokens, c.output_tokens, c.cache_creation_tokens, c.cache_read_tokens, c.cost_microusd "
           "FROM calls c JOIN runs r USING (run_id)") + (" WHERE r.campaign = ?" if campaign else "")
    rows = con.execute(sql, (campaign,) if campaign else ()).fetchall()
    return {"rows": len(rows), "stored_microusd": sum(x[4] for x in rows),
            "repriced_microusd": sum(cost_microusd(r, x[0], x[1], x[2], x[3]) for x in rows)}


def backup(con, path: Path | None = None) -> Path:
    """A dated copy in backups/ next to the store, by SQLite's online backup. Never overwrites, never deletes."""
    folder = store_path(path).parent / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d-%H%M%S")
    dest = folder / f"spend-{stamp}.db"
    n = 1
    while dest.exists():
        n += 1
        dest = folder / f"spend-{stamp}-{n}.db"
    out = sqlite3.connect(dest)
    try:
        con.backup(out)
    finally:
        out.close()
    return dest


def export_calls(con, dest: Path) -> int:
    """The calls table as JSON lines. No reply text (that lives in replies, which this never reads)."""
    cols = [r[1] for r in con.execute("PRAGMA table_info(calls)")]
    n = 0
    with Path(dest).open("w", encoding="utf-8") as f:
        for row in con.execute(f"SELECT {', '.join(cols)} FROM calls ORDER BY call_id"):
            f.write(json.dumps(dict(zip(cols, row)), sort_keys=True) + "\n")
            n += 1
    return n


# --- the web page's model calls (order 020) ----------------------------------------------------------------

def _tokens(usage, *names) -> int:
    """The first of `names` the usage carries (an SDK object or a dict), as an int; 0 when none."""
    for n in names:
        v = usage.get(n) if isinstance(usage, dict) else getattr(usage, n, None)
        if v:
            return int(v)
    return 0


def log_page_call(con, *, page_run: str, purpose: str, model: str, usage, bundle: str | None = None,
                  at: str | None = None) -> int:
    """Write one model call the web page made, priced at the price row in effect. Returns its cost in micro-dollars."""
    at = at or now_utc()
    tok = (_tokens(usage, "input_tokens"), _tokens(usage, "output_tokens"),
           _tokens(usage, "cache_creation_tokens", "cache_creation_input_tokens"),
           _tokens(usage, "cache_read_tokens", "cache_read_input_tokens"))
    price = price_in_effect(con, model, at)
    r = rates(price) if price is not None else (None, None, None, None)
    if price is not None:          # order 023: a prompt past the model's long-prompt size is priced at its higher price
        r = long_prompt_rates(model, r, tok[0] + tok[2] + tok[3]) or r
    cost = cost_microusd(r, *tok) if price is not None else 0
    with con:
        con.execute("INSERT INTO page_calls (at, page_run, bundle, purpose, model, status, input_tokens, output_tokens, "
                    "cache_creation_tokens, cache_read_tokens, rate_input_per_mtok, rate_output_per_mtok, "
                    "rate_cache_write_per_mtok, rate_cache_read_per_mtok, price_id, cost_microusd) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (at, page_run, bundle, purpose, model, "ok" if price is not None else "unpriced", *tok, *r,
                     price["price_id"] if price is not None else None, cost))
    return cost


def page_spend(con, page_run: str | None = None, bundles=(), days: int = 7, now: dt.datetime | None = None) -> dict:
    """The steering grid's three figures, in micro-dollars: this page run; calls about any of `bundles`; and every
    call in the store (page calls and run calls alike) in the last `days` days."""
    now = now or dt.datetime.now(dt.timezone.utc)
    since = (now - dt.timedelta(days=days)).isoformat(timespec="seconds")
    run = con.execute("SELECT COALESCE(SUM(cost_microusd), 0) FROM page_calls WHERE page_run = ?",
                      (page_run or "",)).fetchone()[0]
    bundles = [b for b in bundles or () if b]
    bun = con.execute(f"SELECT COALESCE(SUM(cost_microusd), 0) FROM page_calls WHERE bundle IN "
                      f"({','.join('?' * len(bundles))})", bundles).fetchone()[0] if bundles else 0
    week = (con.execute("SELECT COALESCE(SUM(cost_microusd), 0) FROM page_calls WHERE at >= ?", (since,)).fetchone()[0]
            + con.execute("SELECT COALESCE(SUM(cost_microusd), 0) FROM calls WHERE at >= ?", (since,)).fetchone()[0])
    return {"run": run, "bundle": bun, "days": days, "last_days": week,
            "run_usd": usd(run), "bundle_usd": usd(bun), "last_days_usd": usd(week)}


# --- the web page's stored card results (order 023) --------------------------------------------------------

def store_page_result(con, *, action: str, scope: str, session_id: str, material_sha256: str, message_ids,
                      left_out, prompt: str, model: str, page_run: str, cost: int, text: str, sources,
                      at: str | None = None) -> int:
    """Keep one paid card result. Returns its result_id."""
    with con:
        cur = con.execute(
            "INSERT INTO page_results (at, action, scope, session_id, material_sha256, message_ids_json, "
            "left_out_json, prompt, model, page_run, cost_microusd, text, sources_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (at or now_utc(), action, scope, session_id, material_sha256, json.dumps(list(message_ids)),
             json.dumps(list(left_out)), prompt, model, page_run, int(cost or 0), text,
             json.dumps(list(sources), ensure_ascii=False)))
    return cur.lastrowid


def stored_page_result(con, action: str, scope: str, session_id: str, material_sha256: str):
    """The newest stored result made from exactly this material, or None."""
    return con.execute("SELECT * FROM page_results WHERE action = ? AND scope = ? AND session_id = ? "
                       "AND material_sha256 = ? ORDER BY at DESC, result_id DESC LIMIT 1",
                       (action, scope, session_id, material_sha256)).fetchone()


def page_results_for(con, session_id: str) -> list[sqlite3.Row]:
    """Every stored result for one session, newest first."""
    return con.execute("SELECT * FROM page_results WHERE session_id = ? ORDER BY at DESC, result_id DESC",
                       (session_id,)).fetchall()
