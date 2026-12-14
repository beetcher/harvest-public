"""Orders 004 and 005: summarize sessions with a model, estimate first, spend under a dollar cap. Order 017: reads and
writes harvest.db (the Harvest Library); the old map is retired.

    python scripts/summarize_sessions.py                              # the estimate, with a cost line from the price book
    python scripts/summarize_sessions.py --dry-run --sample 5         # build and check five sessions' prompts, no call
    python scripts/summarize_sessions.py --dry-run --cap-usd 2        # ... and say whether a $2 cap would stop the largest
    python scripts/summarize_sessions.py --run --yes-spend --campaign pilot --cap-usd 2 \
        --sample 20 --sample-name pilot-20                            # spends: a 20-session pilot, capped at $2
    python scripts/summarize_sessions.py --run --yes-spend --campaign pilot --cap-usd 2 \
        --sample-name pilot-20                                        # the same 20, finishing what is left
    python scripts/summarize_sessions.py --only grown --min-new-messages 3   # order 007: the estimate for grown only

--run is the only mode that calls a model. It refuses to start (exit 2, nothing called) without --yes-spend,
--campaign and --cap-usd, and without a price for the model checked against the live pricing page within
config.PRICE_MAX_AGE_DAYS (scripts/spend.py add-price records one). The cap belongs to the campaign and holds across
runs and checkouts: every call's cost is in the spend store (config.SPEND_STORE), and no call is made that could take
the campaign past its cap. A sample is created once under its name and never redrawn. Order 006: a run that would take
the campaign past config.GATE_FREE_SESSIONS summarized sessions needs a passing review (scripts/review_summaries.py)
of the same model, recipe and prompt, and each finished session goes to the spend store before harvest.db
(--store-only: the spend store alone; `python -m harvest_db.summaries` lands it later). Each session is committed on
its own, and every paid reply is kept, so a stop loses nothing and a rerun goes on without buying anything twice.

Order 007: a session is chosen by what it needs (harvest_db/summary_needs.py), not by whether it has a summary: new (never
summarized), grown (its kept messages differ from its newest result's, so it is summarized again from the whole session;
--min-new-messages holds back small additions), or neither (current, export summary only). --only picks new, grown or
both (the default).

Counts and dollars only: nothing printed or logged here holds message text, titles or summary text.
"""

import argparse
import contextlib
import io
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from common.errors import ConfigError
from harvest_db import db, read, spend
from harvest_db import summarize as sm
from harvest_db import summarize_input as si
from harvest_db import summarize_prompt as prompts
from scripts._cli import run_main

REFUSAL = ("--run calls a model and spends money, so it needs --yes-spend, --campaign NAME and --cap-usd N (the "
           "campaign's dollar cap, shared by all its runs). Run without flags first for the estimate. Nothing was called.")
FAKE = "fake"


def parse_args(argv=None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Summarize sessions (orders 004 and 005). Default: the estimate, which "
                                            "spends nothing.")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="build and check the prompts, call nothing")
    mode.add_argument("--run", action="store_true", help="call the model (needs --yes-spend, --campaign, --cap-usd)")
    p.add_argument("--yes-spend", action="store_true", help="confirm that --run may spend")
    p.add_argument("--campaign", help="the campaign whose dollar cap this run spends under")
    p.add_argument("--cap-usd", type=float, help="the campaign's cap in dollars (stored on first use, then must match)")
    p.add_argument("--max-sessions", type=int, help="also stop after this many sessions")
    p.add_argument("--platform", default="all", choices=["chatgpt", "anthropic", "all"])
    p.add_argument("--order", default="smallest", choices=["smallest", "newest"])
    p.add_argument("--session-ids", type=Path, help="a file with one session id per line")
    p.add_argument("--sample", type=int, help="a deterministic sample of N sessions spread across sizes")
    p.add_argument("--sample-name", help="lock the sample under this name (required for --sample with --run)")
    p.add_argument("--only", default="both", choices=["new", "grown", "both"],
                   help="order 007: sessions never summarized (new), ones that grew since their summary (grown), or both")
    p.add_argument("--min-new-messages", type=int, default=sm.summary_needs.DEFAULT_MIN_NEW_MESSAGES,
                   help="order 007: a grown session needs at least this many new kept messages to run (default 1)")
    p.add_argument("--model", default="haiku", help="haiku (default), sonnet, a full claude- model id, or fake "
                                                     "(the no-network test model)")
    p.add_argument("--db", type=Path, default=None, help="harvest.db (default ~/HarvestLibrary/harvest.db, or HARVEST_DB)")
    p.add_argument("--log", type=Path, default=None, help=f"the run log (default: data/{sm.LOG_NAME})")
    p.add_argument("--spend-store", type=Path, default=None, help="the spend store (default: config.SPEND_STORE)")
    p.add_argument("--store-only", action="store_true", help="write results to the spend store only, not into harvest.db "
                                                             "(python -m harvest_db.summaries lands them later)")
    a = p.parse_args(argv)
    for name in ("max_sessions", "sample", "min_new_messages"):
        v = getattr(a, name)
        if v is not None and v < 1:
            p.error(f"--{name.replace('_', '-')} must be at least 1")
    if a.cap_usd is not None and a.cap_usd < 0:
        p.error("--cap-usd cannot be negative")
    return a


def model_id_for(name: str) -> str:
    return spend.FAKE_MODEL if name == FAKE else sm.resolve_model(name)


def default_factory(name: str):
    return sm.FakeSummaryModel() if name == FAKE else sm.AnthropicSummaryModel(name)


def price_line(price) -> str:
    r = spend.rates(price)
    checked = f"checked {price['verified_on']}" if price["verified_on"] else "never checked against the live page"
    cache = ("" if price["cache_write_per_mtok"] is None and price["cache_read_per_mtok"] is None
             else f", cache write ${r[2]:g} / read ${r[3]:g}")
    limit = f", prompts up to {price['max_prompt_tokens']:,} tokens" if price["max_prompt_tokens"] else ""
    return (f"{price['model']}: ${r[0]:g} in / ${r[1]:g} out per million tokens{cache}{limit} "
            f"(price row {price['price_id']}, {checked}, source: {price['source'] or 'none'})")


def print_numbers(label: str, n: dict, price=None, cal=None) -> None:
    print(f"\n{label}")
    rows = [("sessions to summarize", n["sessions"])]
    rows += [(f"  {platform}", count) for platform, count in n["by_platform"].items()]
    rows += [("nothing to summarize (skipped)", n["nothing_to_summarize"]),
             ("messages kept", n["messages_kept"]),
             ("messages capped at MSG_CAP", n["messages_capped"]),
             ("input characters", n["input_chars"]),
             ("input tokens (rough, characters / 4)", n["input_tokens"]),
             ("windows", n["windows"]),
             ("sessions needing a merge call", n["merge_sessions"]),
             ("model calls (windows + merges)", n["calls"]),
             ("output tokens (assumed: 1,200 a window, 800 a merge)", n["output_tokens_assumed"]),
             ("prompt tokens in all (rough, with instructions and merge inputs)", n["prompt_tokens"]),
             ("tokens in all, in + out (rough)", n["total_tokens"])]
    if cal is not None:
        rin, rout, _src = cal
        rows += [(f"prompt tokens, calibrated (rough x {rin:.2f})", round(n["prompt_tokens"] * rin)),
                 (f"output tokens, calibrated (assumed x {rout:.2f})", round(n["output_tokens_assumed"] * rout))]
    for k, v in rows:
        print(f"  {k:66} {v:>14,}")
    if price is not None:
        r = spend.rates(price)
        low = spend.cost_microusd(r, n["prompt_tokens"], n["output_tokens_assumed"])
        high = spend.cost_microusd(r, round(n["prompt_tokens"] * cal[0]), round(n["output_tokens_assumed"] * cal[1]))
        print(f"  {'cost, rough to calibrated (no retries)':66} {spend.usd(low) + ' to ' + spend.usd(high):>14}")


def sample_ids(con, members) -> tuple[list[str], int]:
    """A stored sample's (platform, export id) pairs as harvest.db's session ids; and how many harvest.db lacks."""
    out, missing = [], 0
    for platform, export_id in members:
        row = con.execute("SELECT platform_session_id FROM sessions WHERE platform IS ? AND platform_session_id = ?",
                          (si.TO_HARVEST.get(platform, platform), export_id)).fetchone()
        if row is None:
            missing += 1
        else:
            out.append(row[0])
    return out, missing


def locked_ids(con, sp, a, ids) -> list[str] | None:
    """The session ids a stored --sample-name stands for (None when there is no stored sample to use)."""
    if not a.sample_name:
        return ids
    got = spend.get_sample(sp, a.sample_name)
    if got is None:
        return ids
    row, members = got
    if a.sample and a.sample != row["n"]:
        raise ConfigError(f"Sample {a.sample_name!r} holds {row['n']} sessions, not {a.sample}. Leave --sample off to "
                          "use it, or pick a new name. Nothing was called.")
    sids, missing = sample_ids(con, members)
    if missing:
        print(f"Sample {a.sample_name}: {missing:,} of its sessions are not in harvest.db.")
    return sids if ids is None else [i for i in sids if i in set(ids)]


def chosen(con, sp, a, ids, create: bool = False, model_id: str | None = None):
    """(sessions to run in order, sessions with nothing kept). A stored sample is used as it is; a new name with
    --sample N (or --session-ids) is created only on --run."""
    stored = bool(a.sample_name) and spend.get_sample(sp, a.sample_name) is not None
    todo, empty = sm.prepare(con, sm.candidate_ids(con, platform=a.platform, session_ids=locked_ids(con, sp, a, ids),
                                                   spend_con=sp, model=model_id or model_id_for(a.model), only=a.only,
                                                   min_new_messages=a.min_new_messages))
    if stored:
        print(f"Sample {a.sample_name}: {len(todo):,} of its sessions still to summarize.")
    elif a.sample_name:
        if not (a.sample or a.session_ids):
            raise ConfigError(f"No sample named {a.sample_name!r} yet: give --sample N (or --session-ids FILE) with a "
                              "--run to create it. Nothing was called.")
        if a.sample:
            todo = sm.sample(todo, a.sample)
        if create:
            spend.create_sample(sp, a.sample_name, a.sample or len(todo),
                                [(s.platform, s.export_id) for s in sm.by_size(todo)])
            print(f"Sample {a.sample_name}: created with {len(todo):,} sessions; it is never redrawn.")
        else:
            print(f"Sample {a.sample_name}: a trial draw of {len(todo):,} sessions, not stored (a --run creates it).")
    elif a.sample:
        todo = sm.sample(todo, a.sample)
    return sm.ordered(todo, a.order), empty


NEED_LINES = (("new", "new: never summarized"), ("grown", "grown: grew since their summary, run again whole"),
              ("grown_below_threshold", "grown below --min-new-messages (not run)"),
              ("current", "current: their summary still fits (no call)"),
              ("current_without_fingerprint", "  of them, a harvest.db summary the spend store does not hold"),
              ("current_map_fingerprint", "  of them, summarized from the old map (fingerprint not comparable)"),
              ("export_summary_only", "export summary only (never a model call)"),
              ("nothing_to_summarize", "nothing to summarize"),
              ("grown_not_a_plain_addition", "grown other than by added messages (always run)"))


def do_estimate(con, sp, a, ids) -> int:
    pilot = a.sample or sm.PILOT_SESSIONS
    model_id = model_id_for(a.model)
    est = sm.estimate(con, platform=a.platform, session_ids=locked_ids(con, sp, a, ids), pilot=pilot, spend_con=sp,
                      model=model_id, only=a.only, min_new_messages=a.min_new_messages)
    print(f"Estimate for recipe {est['recipe']} (free: nothing was called). Tokens are rough: characters / "
          f"{si.CHARS_PER_TOKEN}.")
    print("Constants: " + ", ".join(f"{k}={v:,}" for k, v in est["constants"].items()))
    price = spend.price_in_effect(sp, model_id)
    cal = spend.ratios(sp, model_id, si.OUT_TOKENS_WINDOW, si.OUT_TOKENS_MERGE) if price else None
    if price:
        print("Price: " + price_line(price))
        print(f"Calibration: input x {cal[0]:.2f}, output x {cal[1]:.2f}, from {cal[2]}.")
    print(f"\nWhat each session needs, for model {model_id} (--only {est['only']}, --min-new-messages "
          f"{est['min_new_messages']}):")
    for k, label in NEED_LINES:
        print(f"  {label:66} {est['needs'][k]:>14,}")
    print_numbers("All sessions to summarize (new and grown):" if not a.sample_name else f"Sample {a.sample_name}, "
                  "still to summarize:", est["all"], price, cal)
    print_numbers("New sessions:", est["new"], price, cal)
    print_numbers("Grown sessions:", est["grown"], price, cal)
    print_numbers(f"Pilot (--sample {pilot}):", est["pilot"], price, cal)
    if price is None:
        print(f"\nNo cost line: the price book has no price for {model_id}. Add one with scripts/spend.py add-price.")
    return 0


def do_dry_run(con, sp, a, ids) -> int:
    todo, empty = chosen(con, sp, a, ids)
    d = sm.dry_run(todo)
    print("Dry run (free: nothing was called).")
    for k in ("sessions", "windows", "merge_sessions", "calls", "window_prompts_built", "largest_window_chars",
              "largest_prompt_chars", "windows_over_limit", "empty_windows", "uncited_seqs"):
        print(f"  {k.replace('_', ' '):40} {d[k]:>12,}")
    print(f"  {'nothing to summarize (skipped)':40} {len(empty):>12,}")
    model_id = model_id_for(a.model)
    price = spend.price_in_effect(sp, model_id)
    if price is not None and d["largest_prompt_chars"]:
        worst = spend.worst_cost(spend.rates(price), d["largest_prompt_chars"], sm.WINDOW_MAX_TOKENS)
        tokens = spend.worst_prompt_tokens(d["largest_prompt_chars"])
        print(f"  {'worst case, largest prompt (tokens)':40} {tokens:>12,}")
        print(f"  {'worst case, largest call (dollars)':40} {spend.usd(worst):>12}")
        if price["max_prompt_tokens"] and tokens > price["max_prompt_tokens"]:
            print(f"  The largest prompt could pass the price row's {price['max_prompt_tokens']:,}-token limit; a run "
                  "would stop before it.")
        if a.cap_usd is not None:
            cap = spend.to_microusd(a.cap_usd)
            spent = spend.spent(sp, a.campaign) if a.campaign else 0
            stops = spent + worst > cap
            print(f"  A cap of {spend.usd(cap)} with {spend.usd(spent)} spent "
                  f"{'would stop before the largest call' if stops else 'would not stop the largest call'}.")
    print("  Every prompt built and within the window size." if d["ok"] else "  Some prompts failed the checks.")
    return 0 if d["ok"] else 1


def do_run(con, sp, a, ids, model) -> int:
    price = spend.check_price_fresh(sp, model.model_id)
    cap = spend.ensure_campaign(sp, a.campaign, a.cap_usd)
    with contextlib.redirect_stdout(io.StringIO()):   # a silent count for the gate; nothing is stored yet
        preview, _e = chosen(con, sp, a, ids, create=False, model_id=model.model_id)
    planned = len(preview) if a.max_sessions is None else min(len(preview), a.max_sessions)
    gate = spend.check_gate(sp, a.campaign, planned, model.model_id, sm.RECIPE, prompts.prompt_sha256())
    todo, empty = chosen(con, sp, a, ids, create=True, model_id=model.model_id)
    run_id = spend.start_run(sp, a.campaign, model.model_id, sm.RECIPE, a.sample_name, a.max_sessions)
    meter = spend.Meter(sp, run_id, a.campaign, model.model_id, getattr(model, "effort", None))
    start_spent = meter.spent
    print(f"Run: {len(todo):,} session(s) chosen, model {model.model_id}, recipe {sm.RECIPE}.")
    print("Price: " + price_line(price))
    print(f"Campaign {a.campaign}: cap {spend.usd(cap)}, spent before this run {spend.usd(start_spent)}.")
    print(f"Review gate: {gate['done']:,} sessions summarized in this campaign, up to {gate['planned']:,} more; "
          + (f"past {gate['free']}, opened by review {gate['review']}." if gate["needed"] else
             f"within the {gate['free']} allowed without a review."))
    try:
        tot = sm.run(con, model, todo, empty, meter=meter, max_sessions=a.max_sessions, log_path=a.log, progress=print,
                     write_db=not a.store_only)
    except sm.ModelCallError:
        spend.end_run(sp, run_id, "model error")
        raise
    spend.end_run(sp, run_id, tot["stopped_by"] or "done")
    print("\nDone (counts and dollars only):")
    for k in ("done", "failed", "skipped", "calls", "reused", "input_tokens", "estimated_input_tokens", "output_tokens",
              "estimated_output_tokens"):
        print(f"  {k.replace('_', ' '):30} {tot[k]:>12,}")
    print(f"  {'in the spend store, not harvest.db':30} {tot['not_in_db']:>12,}")
    if tot["not_in_db"]:
        print("  Put them in harvest.db with python -m harvest_db.summaries.")
    if tot["done"]:
        print("  Search sees new summaries after python -m harvest_db.embed.")
    print(f"  {'spent this run':30} {spend.usd(meter.spent - start_spent):>12}")
    print(f"  {'campaign spent / cap':30} {spend.usd(meter.spent) + ' / ' + spend.usd(cap):>12}")
    if tot["stopped_by"]:
        print(f"  Stopped by {tot['stopped_by']}." + (f" {tot['stop_reason']}" if tot["stop_reason"] else
                                                      " Run again to go on."))
    return 1 if tot["failed"] else 0


def main(argv=None, model_factory=None) -> int:
    a = parse_args(argv)
    if a.run and not (a.yes_spend and a.campaign and a.cap_usd is not None):
        raise ConfigError(REFUSAL)
    if a.run and a.sample and not a.sample_name:
        raise ConfigError("--sample with --run needs --sample-name NAME, so the sample is locked and a later run takes "
                          "the same sessions. Nothing was called.")
    if not a.run and (a.yes_spend or a.campaign and a.cap_usd is None):
        print("--yes-spend and --campaign do nothing without --run (a dry run reads --campaign with --cap-usd).")
    ids = sm.read_session_ids(a.session_ids) if a.session_ids else None
    path = db.db_path(str(a.db) if a.db else None)
    if not path.exists():
        raise ConfigError(f"No harvest.db at {path}. Nothing was called.")
    sp = spend.connect(a.spend_store)
    try:
        if not a.run:
            con = read.connect_ro(path)
            try:
                return do_dry_run(con, sp, a, ids) if a.dry_run else do_estimate(con, sp, a, ids)
            finally:
                con.close()
        model = (model_factory or default_factory)(a.model)
        con = db.connect(path)
        try:
            return do_run(con, sp, a, ids, model)
        finally:
            con.close()
    finally:
        sp.close()


if __name__ == "__main__":
    run_main(main)
