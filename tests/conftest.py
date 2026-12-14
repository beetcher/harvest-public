"""Point every test at a freshly built made-up Harvest Library, with the fake embedder. Order 017: no archive.db or
old map is built or read; their settings point at temp paths that do not exist.

This runs before any test imports config, so config picks up these settings.
No test calls the real API: model calls go through tests/fakes.FakeClient.
"""

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_tmp = Path(tempfile.mkdtemp(prefix="harvest-tests-"))
os.environ["HARVEST_ARCHIVE"] = str(_tmp / "no-archive" / "archive.db")       # never created
os.environ["HARVEST_MAP_STORE"] = str(_tmp / "no-map" / "map.db")              # never created
os.environ["HARVEST_EMBEDDER"] = "fake"
# Never read the real .env in tests: with a key in it, a test could call the real API.
os.environ["HARVEST_ENV_FILE"] = str(_tmp / "no-such.env")
# Harvest's own working files (ledgers, distillations, Sweep staging) go to the
# temp folder too, so tests never write into the repo's data/.
os.environ["HARVEST_DATA_DIR"] = str(_tmp / "data")
os.environ["HARVEST_DISTILL_STORE"] = str(_tmp / "data" / "distillations.db")
os.environ["HARVEST_LIBRARY_DISTILLATIONS"] = str(_tmp / "library" / "distillations.db")
os.environ["HARVEST_STAGING"] = str(_tmp / "data" / "sweep_staging.db")
os.environ["HARVEST_INBOX"] = str(_tmp / "inbox")
# Order 005: the spend store too, so no test ever writes ~/.harvest.
# Order 010: the Harvest Library, never ~/HarvestLibrary.
os.environ["HARVEST_LIBRARY"] = str(_tmp / "library")
# Order 011: imports check free disk against a 5 GB floor; the made-up zips are tiny, so tests never stop on it.
os.environ["HARVEST_MIN_FREE_GB"] = "0"
os.environ["HARVEST_SPEND_STORE"] = str(_tmp / "spend" / "spend.db")
# Order 007: new downloads and the saved roots file, never under ~/NebagamonDevelopment or ~/.harvest.
os.environ["HARVEST_EXPORTS_DIR"] = str(_tmp / "exports")
os.environ["HARVEST_EXPORT_ROOTS"] = str(_tmp / "harvest" / "export-roots.json")
# Order 016: the MCP server reads the Harvest Library, so the harness and web app tests run on a made-up library
# (frontend/sample_library.py, the invented sample threads) built below.
os.environ.pop("HARVEST_DB", None)
os.environ.pop("HARVEST_DERIVED_DB", None)
os.environ.pop("OPENAI_API_KEY", None)
os.environ.pop("ANTHROPIC_API_KEY", None)  # make sure nothing can reach the real API

import contextlib
import io

from frontend import sample_library

with contextlib.redirect_stdout(io.StringIO()):     # the importer's progress lines
    sample_library.build(Path(os.environ["HARVEST_LIBRARY"]))

import pytest


@pytest.fixture(scope="session")
def harness():
    """One real MCP server subprocess shared by the harness tests."""
    from harness.agent import Harness

    h = Harness(log=lambda _m: None).start()
    yield h
    h.close()


@pytest.fixture(autouse=True)
def _skill_hook_off_unless_switched_on(monkeypatch):
    """Order 037: the skill improvement hook adds one model call at the end of a run. It starts on for Todd, but the
    tests written before it count calls exactly, so here it starts off; tests/test_skill_hook.py switches it on."""
    from harness import skill_hook
    monkeypatch.setattr(skill_hook, "DEFAULT_ON", False)
