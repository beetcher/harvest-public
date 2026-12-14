"""The static demo site: built from the made-up archive only, and holds nothing private."""

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_static_demo_builds_and_holds_only_made_up_data(tmp_path):
    out = tmp_path / "site"
    # a separate process: the build points the environment at its own sample archive
    done = subprocess.run([sys.executable, str(ROOT / "scripts/build_static_demo.py"), "--out", str(out)],
                          capture_output=True, text=True, cwd=ROOT, timeout=300)
    assert done.returncode == 0, done.stderr
    assert (out / "index.html").exists() and (out / "static/static-api.js").exists()
    data = json.loads((out / "demo-data.json").read_text())
    assert data["examples"] and all(q.lower() in data["recorded"] for q in data["examples"])
    first = data["recorded"][data["examples"][0].lower()]
    result = next(m for m in first["messages"] if m["type"] == "result")
    said = [m["type"] for m in first["messages"] if m["type"] != "skill_hook"]   # order 037: its note comes after
    assert result["cards"] and said[-1] == "answer"                             # order 026: the answer comes last
    assert len(first["lines"]) == 64 and first["lines"]["flow"]          # every switch combination
    assert "static-api.js" in (out / "index.html").read_text()
    # nothing from this machine or the real archive
    forbidden = [str(Path.home()), "/Users/", "/private/", "mychatarchive", "@gmail", ".env", "harvest-demo-", "/var/", "/tmp/", "/home/"]
    for f in out.rglob("*"):
        if f.is_file():
            text = f.read_text(errors="ignore")
            for bad in forbidden:
                assert bad not in text, f"{bad!r} found in {f.name}"
