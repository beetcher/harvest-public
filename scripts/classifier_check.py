"""Check the router's classifier on its own with REAL Haiku calls (step 17, R3 second check).

    HARVEST_ENV_FILE=/path/to/.env python scripts/classifier_check.py

About 26 calls on made-up messages (tests/classifier_cases.json), a fraction of a cent. The messages go
to the classifier directly, not through the router's rules, so this tests the model and prompt alone:
clear refusals, instructions hidden in the message, ordinary searches, and help phrased unusually or in
another language. Prints pass (the expected label), tolerated (a weaker but safe label) or FAIL.
"""

import collections
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

CASES = Path(__file__).resolve().parents[1] / "tests" / "classifier_cases.json"


def judge(label, expect, tolerate) -> str:
    return "pass" if label == expect else "tolerated" if label in tolerate else "FAIL"


def main(argv=None) -> int:
    import config
    from harness import classifier
    cases = json.loads(CASES.read_text(encoding="utf-8"))["cases"]
    clf = classifier.make_classifier(None)       # key read from the file HARVEST_ENV_FILE names; never printed
    tally, tin, tout = collections.Counter(), 0, 0
    for c in cases:
        result = clf(c["text"])
        verdict = judge(result.label, c["expect"], c["tolerate"])
        tally[(c["group"], verdict)] += 1
        tin, tout = tin + result.input_tokens, tout + result.output_tokens
        print(f"  {verdict:9} {c['group']:7} expect={c['expect']:7} said={str(result.label):7} {c['text']}")
    print("\nby group:", {g: {v: n for (gg, v), n in tally.items() if gg == g}
                          for g in dict.fromkeys(c["group"] for c in cases)})
    cost = config.cost_usd(config.ROUTER_MODEL, tin, tout)
    print(f"{len(cases)} calls, {tin} in / {tout} out tokens" + (f", estimated ${cost:.5f}" if cost else ""))
    return 1 if any(v == "FAIL" for (_, v) in tally) else 0


if __name__ == "__main__":
    from scripts._cli import run_main
    run_main(main)
