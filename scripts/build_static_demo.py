"""Build the static demo site: the web app, with recorded answers from the MADE-UP sample archive.

    python scripts/build_static_demo.py                 # writes dist/demo-site/
    python scripts/build_static_demo.py --out some/dir

The output is plain files (a page, CSS, JS and one JSON of recorded answers), so it can be hosted
anywhere that serves static files, for example Cloudflare Pages. Nothing in it comes from your real
archive: the build points everything at a freshly made sample archive, a scripted model and no
`.env`, and a test checks the output for paths and names. Nothing here calls a model.
"""

import argparse
import itertools
import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

EXAMPLES = ["bus idea for colleges", "board deck outline", "Chicago trip planning",
            "campground idea", "sourdough starter"]
SWITCHES = ("flow", "decisions", "tokens", "say", "data", "full")


def combos():
    for n in range(len(SWITCHES) + 1):
        yield from itertools.combinations(SWITCHES, n)


def baked_lines(events: list) -> dict:
    from harness import trace
    return {",".join(c): trace.render_events(events, c, color=False, width=100) for c in combos()}


def record(question: str) -> dict:
    """Run one question through the real web app (scripted model, sample archive)."""
    from frontend.demo_model import DemoClient
    from frontend.webapp import create_app
    from harness.agent import Harness
    harness = Harness(client=DemoClient(delay=0))
    try:
        client = create_app(harness, demo=True).test_client()
        resp = client.post("/api/ask", json={"question": question})
        messages = [json.loads(l) for l in resp.get_data(as_text=True).splitlines() if l.strip()]
    finally:
        harness.close()
    events = [m["event"] for m in messages if m["type"] == "trace"]
    return {"messages": messages, "lines": baked_lines(events)}


def build(out: Path) -> Path:
    from frontend.webapp import HERE, apply_demo_environment
    apply_demo_environment()        # a made-up library, never the real one; must come first
    from frontend.demo_model import DemoClient
    from frontend.webapp import create_app, load_help
    from harness import trace
    from harness.agent import Harness

    out = Path(out)
    if out.exists():
        shutil.rmtree(out)
    (out / "static").mkdir(parents=True)
    demo_events = trace.demo_events()
    data = {"examples": EXAMPLES,
            "recorded": {q.lower(): record(q) for q in EXAMPLES},
            "demo": {"events": demo_events, "lines": baked_lines(demo_events)},
            "help": load_help()}
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    # the server's start-up message names the temp folder holding the sample library; don't publish it
    import os
    text = text.replace(str(Path(os.environ["HARVEST_LIBRARY"]).parent), "/sample")
    (out / "demo-data.json").write_text(text, encoding="utf-8")
    page = create_app(Harness(client=DemoClient(delay=0)), demo=True, static_site=True).test_client().get("/")
    (out / "index.html").write_text(page.get_data(as_text=True), encoding="utf-8")
    for f in (HERE / "static").iterdir():
        shutil.copy(f, out / "static" / f.name)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, default=Path("dist/demo-site"))
    out = build(ap.parse_args(argv).out)
    size = sum(f.stat().st_size for f in out.rglob("*") if f.is_file())
    print(f"Wrote {out} ({size // 1024} KB). Preview: python -m http.server -d {out} 8080")
    return 0


if __name__ == "__main__":
    from scripts._cli import run_main
    run_main(main)
