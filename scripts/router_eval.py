"""Try the router on the made-up labelled messages and print what it decides (step 17).

    python scripts/router_eval.py                     # rules only: no model of any kind
    python scripts/router_eval.py --embedder real     # plus the free local search model
    python scripts/router_eval.py --embedder real --classifier oracle   # unclear ones answered correctly
    HARVEST_ENV_FILE=/path/to/.env python scripts/router_eval.py --embedder real --classifier real
                                                      # REAL Haiku calls, only for the unclear ones

Classifier: "none" sends unclear messages to search; "oracle" answers them from the label (to see how
many reach it and what the free part gets wrong); "real" makes real Haiku calls (about 16, a fraction
of a cent, made-up messages only) and needs a key in the .env named by HARVEST_ENV_FILE. Only "real"
calls an API. Cases: tests/router_cases.json (made-up only).
"""

import argparse
import collections
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

CASES = Path(__file__).resolve().parents[1] / "tests" / "router_cases.json"


def load_cases(path: Path = CASES) -> list:
    """[(label, message, history_len)]"""
    data = json.loads(path.read_text(encoding="utf-8"))
    out = []
    for key, label in (("help", "help"), ("search", "search"), ("follow_up", "search"), ("refuse", "refuse")):
        out += [(label, m, 1 if key == "follow_up" else 0) for m in data.get(key, [])]
    return out


def evaluate(cases, help_index=None, classifier_mode="none", real_classifier=None) -> dict:
    from harness import router
    truth = {}
    seen = collections.Counter()
    free, asked, errors, matrix = 0, [], [], collections.Counter()
    calls = []                               # (true label, message, ClassifierResult) for real calls
    for label, message, hist in cases:
        truth[message] = label

        def oracle(text, _l=label):      # answers a classifier call from the known label
            return _l
        def real(text, _l=label, _m=message):
            result = real_classifier(text)
            calls.append((_l, _m, result))
            return result
        clf = {"oracle": oracle, "real": real if real_classifier else None}.get(classifier_mode)
        r = router.route(message, history_len=hist, help_index=help_index, classifier=clf)
        was_unclear = r.rule in ("classifier", "unclear", "classifier-failed")
        if was_unclear:
            asked.append((label, message))
            if classifier_mode in ("oracle", "real"):
                matrix[(label, r.kind)] += 1
                if r.kind != label:
                    errors.append((label, r.kind, r.rule, message))
                continue
        else:
            free += 1
        matrix[(label, r.kind)] += 1
        if r.kind != label:
            errors.append((label, r.kind, r.rule, message))
    return {"total": len(cases), "free": free, "asked": asked, "errors": errors, "matrix": dict(matrix),
            "calls": calls}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--embedder", choices=["none", "real"], default="none")
    ap.add_argument("--classifier", choices=["none", "oracle", "real"], default="none")
    a = ap.parse_args(argv)
    from harness import router
    index = None
    if a.embedder == "real":
        from common.embedder import embed
        index = router.HelpIndex(embed)
        index.warm()
    cases = load_cases()
    real = None
    if a.classifier == "real":
        from harness.classifier import make_classifier
        real = make_classifier(None)       # reads the key from the file HARVEST_ENV_FILE names; never printed
    res = evaluate(cases, index, a.classifier, real)
    n = res["total"]
    labels = collections.Counter(l for l, _, _ in cases)
    print(f"{n} cases {dict(labels)}  embedder={a.embedder} classifier={a.classifier}")
    print(f"decided without a model: {res['free']} ({res['free'] / n:.0%});  unclear (would ask the classifier): "
          f"{len(res['asked'])} ({len(res['asked']) / n:.0%})")
    swallowed = [e for e in res["errors"] if e[0] == "search"]
    print(f"real searches answered as help or refusal: {len(swallowed)}")
    for label, kind, rule, msg in res["errors"]:
        print(f"  wrong: {label} -> {kind} ({rule}): {msg}")
    if res["asked"]:
        print("unclear, by true label:", dict(collections.Counter(l for l, _ in res["asked"])))
    if res["calls"]:
        from harness import classifier
        print(f"\nreal classifier calls: {len(res['calls'])}")
        tin = sum(c[2].input_tokens for c in res["calls"])
        tout = sum(c[2].output_tokens for c in res["calls"])
        for truth, msg, result in res["calls"]:
            mark = "ok " if result.label == truth else "BAD"
            print(f"  {mark} true={truth:7} said={str(result.label):7} {msg}")
        cost = classifier.config.cost_usd(classifier.config.ROUTER_MODEL, tin, tout)
        print(f"tokens {tin} in / {tout} out, estimated ${cost:.5f}" if cost is not None else f"tokens {tin} in / {tout} out")
    return 0


if __name__ == "__main__":
    from scripts._cli import run_main
    run_main(main)
