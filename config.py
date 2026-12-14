"""Harvest settings in one place.

Everything you might want to change between runs lives here: which archive to
read, which models to offer, which system prompt is active, and the harness
guardrails. Environment variables override the archive path and embedder so the
tests can point Harvest at the fake sample archive without touching this file.
"""

import os
import shlex
from pathlib import Path

ROOT = Path(__file__).resolve().parent

# Where API keys are read from. Tests point this at a file that doesn't exist, so a test
# can never reach a real key (and the real API) even when .env is filled in.
ENV_FILE = Path(os.environ.get("HARVEST_ENV_FILE", ROOT / ".env")).expanduser()

# --- Data -------------------------------------------------------------------

# Todd's real archive lives only on the Mac. Opened read-only, never copied.
ARCHIVE_PATH = Path(
    os.environ.get("HARVEST_ARCHIVE", "~/.mychatarchive/archive.db")
).expanduser()

# Which embedder turns a question into a vector.
#   "sentence-transformers"  the real one, same model MyChatArchive used
#   "fake"                   a tiny word-hashing stand-in, only for the sample archive
EMBEDDER = os.environ.get("HARVEST_EMBEDDER", "sentence-transformers")
EMBEDDING_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
EMBEDDING_DIM = 384

# The archive's date range, quoted in the system prompt so the model knows what
# it can and can't find. Update after an import.
ARCHIVE_DATE_RANGE = os.environ.get(
    "HARVEST_ARCHIVE_RANGE", "2025-06-23 to 2026-11-03 (UTC)"
)

# Harvest's own files (never inside archive.db). git ignores data/*.db and
# the JSON ledgers.
DATA_DIR = Path(os.environ.get("HARVEST_DATA_DIR", ROOT / "data")).expanduser()

# Order 010: the Harvest Library. harvest.db (the faithful copy) and harvest-derived.db (chunks, keyword index,
# vectors: rebuildable) live here, outside every checkout. HARVEST_DB and HARVEST_DERIVED_DB override each file.
LIBRARY_DIR = Path(os.environ.get("HARVEST_LIBRARY", "~/HarvestLibrary")).expanduser()

# The old map of the raw exports (retired in order 017 with stn/). Read only by
# `python -m harvest_db.distillations --rekey` until the map is moved aside on the Mac.
MAP_STORE = Path(os.environ.get("HARVEST_MAP_STORE", DATA_DIR / "map.db")).expanduser()

# How the STN module splits a session into conversations (alpha: by silence). The set is built for
# every recipe in harvest_db/conversations.RECIPES; this is the one tools use when none is named.
# Todd chose 2 hours (Dec 1, 2026). The 30-minute and 6-hour sets stay built for comparison.
CONVERSATION_RECIPE = os.environ.get("HARVEST_CONVERSATION_RECIPE", "time-2h")

# Which chaff rules mark messages as noise, and so what a "clean" view leaves out (harvest_db/chaff.py).
CHAFF_RECIPE = os.environ.get("HARVEST_CHAFF_RECIPE", "chaff-v1")

# --- MyChatArchive's own tools (stretch 12A and Sweep) -----------------------

# The app's command line, in its own venv. Harvest never writes archive.db
# itself; new exports go in through this importer. An env var can replace the
# whole command (the tests point it at a fake importer).
# TODO(mac): confirm the path, then `<it> --help` should list import and embed.
MYCHATARCHIVE_CMD = shlex.split(os.environ.get(
    "HARVEST_MCA_CMD",
    str(Path("~/NebagamonDevelopment/mychatarchive/.venv/bin/mychatarchive").expanduser())))
MIN_FREE_GB = float(os.environ.get("HARVEST_MIN_FREE_GB", "5"))  # plan rule: stop under 5 GB
HANDOFF_DIR = DATA_DIR / "handoff"        # unzipped conversations.json for the importer
IMPORT_LEDGER = DATA_DIR / "import_ledger.json"  # export files already handled, by sha256

# --- Sweep (parking lot item 1, stage one) ------------------------------------

# Drop new export zips here. Files at the top belong to account "main"; files in
# a subfolder belong to the account the subfolder is named after.
SWEEP_INBOX = Path(os.environ.get("HARVEST_INBOX", ROOT / "inbox")).expanduser()
SWEEP_STAGING = Path(os.environ.get("HARVEST_STAGING", DATA_DIR / "sweep_staging.db")).expanduser()
SWEEP_REPORTS = DATA_DIR / "sweep_reports"

# --- Models -----------------------------------------------------------------

# Short name -> model ID. The /model menu and --model flag offer these.
# TODO(mac): scripts/check_model.py looks up the current Haiku ID; correct it here.
MODELS = {
    "haiku": "claude-haiku-5-5",
    "sonnet": "claude-sonnet-5-5",
    # Stretch 12B: a second provider. TODO(mac): `scripts/check_model.py --openai`
    # lists OpenAI's current mini models; put the right ID here. Needs
    # OPENAI_API_KEY in .env and `pip install openai`.
    "gpt-mini": "gpt-5-mini",
}
DEFAULT_MODEL = MODELS["haiku"]
DISTILL_MODEL = MODELS["haiku"]  # the distill tool's own model (step 9)
# Distilling is reading and summarizing, not hard reasoning, so it runs at low
# effort (fewer thinking tokens). Set to None to use the model's default.
DISTILL_EFFORT = os.environ.get("HARVEST_DISTILL_EFFORT", "low") or None

# Dollars per million tokens (input, output), for cost estimates and spend caps.
# From Anthropic's price list as cached on 2026-11-03. Haiku 5.5's price is for
# prompts up to 100K tokens; the distiller stays well under that.
# TODO(mac): check against the live pricing page before a big batch run.
PRICES = {
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-sonnet-5-5": (2.00, 10.00),
}


# Order 005: the spend store. One SQLite file outside every checkout and worktree, so a cleaned-away worktree never
# takes the record of what was spent (or the paid replies) with it. All checkouts share it.
SPEND_STORE = Path(os.environ.get("HARVEST_SPEND_STORE", "~/.harvest/spend.db")).expanduser()
# A paid run needs a price row checked against the live pricing page within this many days (UTC).
PRICE_MAX_AGE_DAYS = 7

# Order 006: the free audit and the review gate.
SUMMARY_TOP_MAX_CHARS = 600   # a model summary's top line, at most (the pilot's longest was 519)
GATE_FREE_SESSIONS = 40       # a campaign may summarize this many sessions in all before a review is needed
GATE_MIN_REVIEWED = 10        # a review that opens the gate read at least this many summaries
GATE_MAX_MINOR = 2            # ... with no verdict of wrong and at most this many minor slips

# Order 007: taking in a new download. A new ChatGPT or Claude download is unzipped into a new dated folder under
# EXPORTS_DIR (never over an older one), and each folder taken in is recorded as a root in EXPORT_ROOTS, which
# the retired scripts/build_map.py read (order 017); the library importer takes zips from data/inbox/.
EXPORTS_DIR = Path(os.environ.get("HARVEST_EXPORTS_DIR", "~/NebagamonDevelopment/exports")).expanduser()
EXPORT_ROOTS = Path(os.environ.get("HARVEST_EXPORT_ROOTS", "~/.harvest/export-roots.json")).expanduser()
REVIEW_DIR = DATA_DIR / "review"   # the review files (git-ignored: they quote chat text)


def provider_for(model_id: str) -> str:
    """Which API a model ID belongs to: "anthropic" or "openai"."""
    m = (model_id or "").lower()
    if m.startswith(("gpt-", "o1", "o3", "o4", "chatgpt-")):
        return "openai"
    return "anthropic"


def cost_usd(model_id: str, input_tokens: int, output_tokens: int) -> float | None:
    if model_id not in PRICES:
        return None
    pin, pout = PRICES[model_id]
    return (input_tokens * pin + output_tokens * pout) / 1_000_000

# --- Prompts ----------------------------------------------------------------

PROMPTS_DIR = ROOT / "prompts"
# Never edit a version in place: copy it to the next number and switch here.
ACTIVE_PROMPT = "system_v2"
DISTILL_PROMPT = "distill_v1"

# --- Modes (step 14) ----------------------------------------------------------

# A mode picks the system prompt and which of the MCP server's tools the model is offered.
# The server always lists all of its tools; the harness (the MCP client) decides which ones
# the model sees, and refuses a call to any tool outside the list. Normal chat has no mode.
MODES = {
    "find": {"prompt": "system_find_v2", "tools": ("search_semantic", "search_keyword")},
}

# --- Front-end router (step 17) -------------------------------------------------

# Cosine similarity between a message and the nearest example help question, on the real
# sentence-transformers model. At or above HI: help, with no model call. Between LO and HI: ask the
# tiny classifier. Below LO: not help. Measured on made-up messages only (see
# prompts/build/step17-router.md); retune with scripts/router_eval.py.
ROUTER_HELP_HI = 0.75
ROUTER_HELP_LO = 0.45
# Ask the classifier about every message no rule decided (a few hundredths of a cent each), so off-topic
# questions are refused instead of searched. False: only the unclear zone is classified.
ROUTER_CLASSIFY_ALL = True
ROUTER_MAX_CHARS = 500       # most of a message the classifier ever sees
ROUTER_MODEL = MODELS["haiku"]   # the tiny classifier for unclear messages
ROUTER_PROMPT = "route_v2"       # prompts/route_v2.md (order 036); never edit a version in place
ROUTER_MAX_TOKENS = 20           # one label is all it may say
ROUTER_TIMEOUT = 5.0             # seconds; a slow classifier means "search"


# --- Harness guardrails ------------------------------------------------------

MAX_MODEL_CALLS = 8          # per question; stops a runaway loop
MAX_TOKENS = 8000            # per model call (thinking counts against this)
TOOL_RESULT_MAX_CHARS = 8000 # cap on any one tool result fed back to the model
DISTILL_MAX_TOKENS = 2000
DISTILL_MAX_INPUT_CHARS = 120_000  # how much of a thread the distiller reads

# --- Distill everything (stretch 12D) -----------------------------------------

# The old distillations store, read once by `--rekey` (order 017). The library's own copy is
# HARVEST_LIBRARY_DISTILLATIONS, default ~/HarvestLibrary/distillations.db.
DISTILL_STORE = Path(os.environ.get("HARVEST_DISTILL_STORE", DATA_DIR / "distillations.db")).expanduser()
DISTILL_SAMPLE_SIZE = 20           # the first run is a sample, to check quality and cost
DISTILL_SPEND_CAP_USD = 10.0       # hard cap per batch run; --cap changes it
DISTILL_MIN_CHARS = 200            # threads shorter than this are stored as "too short", no call
DISTILL_FOCUS = "the main ideas, what Todd decided, open questions and next steps"

# --- Tool result shaping ------------------------------------------------------

SNIPPET_CHARS = 280          # each search hit's snippet
THREAD_MESSAGE_CHARS = 1500  # each message get_thread returns
THREAD_MAX_MESSAGES = 40     # get_thread default cap


def prompt_path(name: str) -> Path:
    return PROMPTS_DIR / f"{name}.md"


def list_system_prompts() -> list[str]:
    return sorted(p.stem for p in PROMPTS_DIR.glob("system_v*.md"))


def resolve_model(name_or_id: str | None) -> str:
    """Accept a short name ("haiku") or a full model ID."""
    if not name_or_id:
        return DEFAULT_MODEL
    return MODELS.get(name_or_id, name_or_id)
