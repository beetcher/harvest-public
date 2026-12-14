"""A made-up Harvest Library, for `webapp.py --demo` and the tests (order 016).

    python frontend/sample_library.py --out /tmp/demo-library

Writes the invented sample threads (scripts/sample_threads*.py) as one
ChatGPT zip and one Claude zip, imports both into a new harvest.db, and embeds with whatever embedder is configured
(the fake one in demo mode and in tests). Nothing here is Todd's real history, and no model is called.
"""

import argparse
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def build(folder: Path) -> Path:
    """The library folder (harvest.db and harvest-derived.db inside). `folder` must be new or empty."""
    from harvest_db import embed, import_zip
    from scripts.make_sample_exports import (
        CLAUDE,
        all_threads,
        chatgpt_conversation,
        claude_conversation,
        write_zip,
    )

    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    gpt, claude = [], []
    for title, platform, msgs, _account in all_threads():
        if not msgs:
            continue
        (claude if platform == CLAUDE else gpt).append(
            claude_conversation(title, msgs) if platform == CLAUDE else chatgpt_conversation(title, msgs))
    zips = Path(tempfile.mkdtemp(prefix="harvest-sample-zips-"))
    dbp = str(folder / "harvest.db")
    for z in (write_zip(zips / "chatgpt.zip", {"conversations-000.json": gpt}),
              write_zip(zips / "claude.zip", {"conversations.json": claude, "users.json": [{"uuid": "u-sample"}]})):
        if import_zip.main([str(z), "--db", dbp]) != 0:
            raise RuntimeError(f"sample import failed: {z.name}")
    if embed.main(["--db", dbp]) != 0:
        raise RuntimeError("sample embed failed")
    return folder


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, required=True)
    print(build(ap.parse_args(argv).out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
