"""Order 006: the free audit and the review before a full summarizer run. No model call. Order 017: reads harvest.db
(the Harvest Library), read-only.

    python scripts/review_summaries.py --audit [--db PATH]
        # the mechanical checks over every current model summary: distributions only on screen
    python scripts/review_summaries.py --sample 10 --seed S --sample-name NAME [--db PATH]
        # draw 10 (at least 2 read in more than one window), lock the draw in the spend store, and write one file per
        # session to data/review/NAME/ (git-ignored) with a verdicts template
    python scripts/review_summaries.py --record --sample-name NAME --verdicts FILE --reviewer claude-code|todd
        # one review row: right, minor or wrong per session; no note text is stored

The gate in scripts/summarize_sessions.py --run reads the reviews: past config.GATE_FREE_SESSIONS summarized sessions
in a campaign, a run needs a review of the same model, recipe and prompt that read at least config.GATE_MIN_REVIEWED
with none wrong and at most config.GATE_MAX_MINOR minor. On screen: short session ids and counts only; the summaries,
the cited messages and the ungrounded terms are only in the review files.
"""

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import config
from common.errors import ConfigError
from harvest_db import db, read, spend
from harvest_db import summarize_prompt as prompts
from harvest_db import summary_audit as au
from scripts._cli import run_main

REVIEWERS = ("claude-code", "todd")


def parse_args(argv=None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Audit and review model summaries (order 006). Calls no model.")
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--audit", action="store_true", help="the free checks over every model summary")
    mode.add_argument("--sample", type=int, help="draw this many summaries to read (default use: 10)")
    mode.add_argument("--record", action="store_true", help="record the verdicts of a read sample")
    p.add_argument("--seed", help="the draw's seed (with --sample)")
    p.add_argument("--sample-name", help="the name the draw is locked under in the spend store")
    p.add_argument("--verdicts", type=Path, help="a file of '<session id> <right|minor|wrong>' lines (with --record)")
    p.add_argument("--reviewer", choices=REVIEWERS, help="who read the files (with --record)")
    p.add_argument("--db", type=Path, default=None, help="harvest.db (default ~/HarvestLibrary/harvest.db, or HARVEST_DB)")
    p.add_argument("--spend-store", type=Path, default=None, help="the spend store (default: config.SPEND_STORE)")
    p.add_argument("--review-dir", type=Path, default=None, help="where the review files go (default: data/review)")
    a = p.parse_args(argv)
    if a.sample is not None:
        if a.sample < 1:
            p.error("--sample must be at least 1")
        if a.seed is None or not a.sample_name:
            p.error("--sample needs --seed and --sample-name")
    if a.record and not (a.sample_name and a.verdicts and a.reviewer):
        p.error("--record needs --sample-name, --verdicts and --reviewer")
    return a


def print_distributions(d: dict) -> None:
    print(f"Audit of {d['summaries']:,} model summaries (counts only; nothing was called):")
    print(f"  {'read in more than one window':34} {d['multi_window']:>8,}")
    print(f"  {'merged, over the topic cap':34} {d['merged_over_cap']:>8,}")
    print(f"  {'flagged by any check':34} {d['flagged']:>8,}")
    for k in ("top_chars", "topics", "all_topics", "uncited_topics", "bad_citations", "coverage", "ungrounded"):
        v = d[k]
        f = (lambda x: f"{x:.0%}") if k == "coverage" else (lambda x: f"{x:,}")
        print(f"  {k.replace('_', ' '):34} min {f(v['min']):>6}  median {f(v['median']):>6}  max {f(v['max']):>6}")
    for k, v in d.items():
        if k.startswith("flagged: "):
            print(f"  {k:34} {v:>8,}")


def members_in_db(con, members) -> list:
    """The current model summary of each sample member, in sample order (members harvest.db lacks are left out)."""
    by_key = {(s["spend_platform"] or "", s["session_export_id"]): s for s in au.model_summaries(con)}
    return [by_key[(p or "", e)] for p, e in members if (p or "", e) in by_key]


def do_sample(con, sp, a) -> int:
    got = spend.get_sample(sp, a.sample_name)
    if got is None:
        picked = au.draw(con, a.sample, a.seed)
        if not picked:
            raise ConfigError("harvest.db holds no model summaries to review.")
        spend.create_sample(sp, a.sample_name, a.sample, [(s["spend_platform"], s["session_export_id"]) for s in picked],
                            seed=str(a.seed))
        print(f"Sample {a.sample_name}: drew {len(picked)} with seed {a.seed}; it is locked and never redrawn.")
    else:
        row, members = got
        if row["n"] != a.sample or (row["seed"] or "") != str(a.seed):
            raise ConfigError(f"Sample {a.sample_name!r} was drawn with n {row['n']} and seed {row['seed']}; use those "
                              "or a new name.")
        picked = members_in_db(con, members)
        print(f"Sample {a.sample_name}: the locked draw, {len(picked)} of {len(members)} in harvest.db.")
    folder = (a.review_dir or config.REVIEW_DIR) / a.sample_name
    audits = au.write_review(con, picked, folder)
    print(f"  {'session':14} {'windows':>8}  flags")
    for s, x in zip(picked, audits):
        print(f"  {au.short_id(s['session_id']):14} {x['windows']:>8}  "
              f"{', '.join(x['flags']) if x['flags'] else 'none'}")
    print(f"Wrote {len(audits)} review files and verdicts-template.txt to {folder} (git-ignored). Read each once, fill "
          "the template, then: scripts/review_summaries.py --record --sample-name "
          f"{a.sample_name} --verdicts FILE --reviewer claude-code|todd")
    return 0


def read_verdicts(path: Path) -> list[tuple[str, str]]:
    out = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) != 2:
            raise ConfigError(f"A verdicts line is '<session id> <right|minor|wrong>'; one line has {len(parts)} "
                              "fields.")
        out.append((parts[0], parts[1].lower()))
    return out


def do_record(con, sp, a) -> int:
    got = spend.get_sample(sp, a.sample_name)
    if got is None:
        raise ConfigError(f"No sample named {a.sample_name!r} in the spend store.")
    _row, members = got
    picked = members_in_db(con, members)
    if len(picked) != len(members):
        raise ConfigError(f"Sample {a.sample_name!r}: {len(members) - len(picked)} of its sessions have no model "
                          "summary in harvest.db; record against the library the files were written from.")
    lines = read_verdicts(a.verdicts)
    given: dict[str, str] = {}
    for ident, verdict in lines:
        hits = [s for s in picked if s["session_id"] == ident or (len(ident) >= 8 and s["session_id"].startswith(ident))]
        if len(hits) != 1:
            raise ConfigError(f"A verdicts line names {'no' if not hits else 'more than one'} session of sample "
                              f"{a.sample_name!r}.")
        if hits[0]["session_id"] in given:
            raise ConfigError("A session has two verdicts lines.")
        if verdict not in spend.VERDICTS:
            raise ConfigError(f"A verdict is one of {', '.join(spend.VERDICTS)}.")
        given[hits[0]["session_id"]] = verdict
    missing = [s for s in picked if s["session_id"] not in given]
    if missing:
        raise ConfigError(f"{len(missing)} session(s) of the sample have no verdict: every one read needs one.")
    models = {s["source"] for s in picked}
    recipes = {s["recipe"] for s in picked}
    if len(models) != 1 or len(recipes) != 1:
        raise ConfigError("The sample's summaries come from more than one model or recipe; a review covers one.")
    model, recipe = models.pop(), recipes.pop()
    rid = spend.add_review(sp, a.reviewer, model, recipe, prompts.prompt_sha256(recipe), a.sample_name,
                           [(s["platform"], s["session_export_id"], given[s["session_id"]]) for s in picked])
    r = sp.execute("SELECT * FROM reviews WHERE review_id = ?", (rid,)).fetchone()
    print(f"Review {rid} recorded by {a.reviewer} for {model} / {recipe}: {r['n']} read, {r['n_right']} right, "
          f"{r['n_minor']} minor, {r['n_wrong']} wrong.")
    print("It opens the gate for a full run." if spend.review_passes(r) else
          f"It does not open the gate (a pass needs at least {config.GATE_MIN_REVIEWED} read, none wrong, at most "
          f"{config.GATE_MAX_MINOR} minor).")
    return 0


def main(argv=None) -> int:
    a = parse_args(argv)
    path = db.db_path(str(a.db) if a.db else None)
    if not Path(path).exists():
        raise ConfigError(f"No harvest.db at {path}.")
    con = read.connect_ro(path)
    try:
        if a.audit:
            print_distributions(au.distributions(au.audit_all(con)))
            return 0
        sp = spend.connect(a.spend_store)
        try:
            return do_sample(con, sp, a) if a.sample is not None else do_record(con, sp, a)
        finally:
            sp.close()
    finally:
        con.close()


if __name__ == "__main__":
    run_main(main)
