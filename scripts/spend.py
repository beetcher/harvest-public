"""Order 005: the spend store's command line. Counts and dollars only on screen, never reply text.

    python scripts/spend.py prices
    python scripts/spend.py add-price claude-haiku-5-5 1.00 5.00 --verified-on 2026-12-03 --source https://...
        [--cache-write X --cache-read Y --max-prompt-tokens N --effective-from DATE]
    python scripts/spend.py report [--by run|campaign|day|model]
    python scripts/spend.py reprice --price-id N [--campaign NAME]      # reads only; never rewrites a row
    python scripts/spend.py raise-cap NAME NEW_USD --reason "..."       # Todd's go first
    python scripts/spend.py backup                                       # a dated copy in backups/ next to the store
    python scripts/spend.py export-calls PATH                            # the calls table as JSON lines, no reply text
    python scripts/spend.py samples [--db PATH]
    python scripts/spend.py backfill-log LOG --campaign NAME --price-id N [--cap-usd N] [--db PATH]

The store is config.SPEND_STORE (HARVEST_SPEND_STORE, default ~/.harvest/spend.db), outside every checkout. It is
called the spend store everywhere. Order 017: samples and backfill-log read harvest.db (read-only), not the old map.
"""

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from common.errors import ConfigError
from harvest_db import db, read, spend
from harvest_db import summarize as sm
from harvest_db import summarize_input as si
from scripts._cli import run_main


def parse_args(argv=None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="The spend store: prices, spending, samples. Counts and dollars only.")
    p.add_argument("--store", type=Path, default=None, help="the spend store (default: config.SPEND_STORE)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("prices", help="list the price book")
    ap = sub.add_parser("add-price", help="record a price read from the live pricing page")
    ap.add_argument("model")
    ap.add_argument("input_per_mtok", type=float)
    ap.add_argument("output_per_mtok", type=float)
    ap.add_argument("--verified-on", required=True, help="the date the page was read, YYYY-MM-DD")
    ap.add_argument("--source", required=True, help="the page it was read from")
    ap.add_argument("--cache-write", type=float)
    ap.add_argument("--cache-read", type=float)
    ap.add_argument("--max-prompt-tokens", type=int)
    ap.add_argument("--effective-from", help="date or UTC time it applies from (default: --verified-on)")
    rp = sub.add_parser("report", help="totals: calls, each token kind, dollars")
    rp.add_argument("--by", default="campaign", choices=sorted(spend.GROUPS))
    rr = sub.add_parser("reprice", help="what the stored tokens would cost under another price row (reads only)")
    rr.add_argument("--price-id", type=int, required=True)
    rr.add_argument("--campaign")
    rc = sub.add_parser("raise-cap", help="change a campaign's cap (Todd's go first)")
    rc.add_argument("name")
    rc.add_argument("new_usd", type=float)
    rc.add_argument("--reason", required=True)
    sub.add_parser("backup", help="a dated copy in backups/ next to the store; never overwrites or deletes")
    ex = sub.add_parser("export-calls", help="the calls table as JSON lines (no reply text)")
    ex.add_argument("path", type=Path)
    sa = sub.add_parser("samples", help="the locked samples and how many of their sessions are done")
    sa.add_argument("--db", type=Path, default=None, help="harvest.db to count done sessions in (default: the library's)")
    bf = sub.add_parser("backfill-log", help="add a summarize-log.jsonl's ok lines as backfilled rows")
    bf.add_argument("log", type=Path)
    bf.add_argument("--campaign", required=True)
    bf.add_argument("--price-id", type=int, required=True)
    bf.add_argument("--cap-usd", type=float, help="the cap, when the campaign is new")
    bf.add_argument("--db", type=Path, help="harvest.db to read each session's platform from (read-only)")
    return p.parse_args(argv)


def show(rows: list[tuple[str, object]]) -> None:
    for k, v in rows:
        print(f"  {k:34} {v if isinstance(v, str) else format(v, ','):>16}")


def cmd_prices(sp, _a) -> int:
    print("Price book (dollars per million tokens):")
    print(f"  {'id':>4}  {'model':24} {'in':>8} {'out':>8} {'c.write':>8} {'c.read':>8} {'max prompt':>11}  "
          f"{'effective':10}  {'verified':10}  source")
    for r in sp.execute("SELECT * FROM price_book ORDER BY model, effective_from, price_id"):
        def f(x):
            return "-" if x is None else f"{x:g}"
        print(f"  {r['price_id']:>4}  {r['model']:24} {f(r['input_per_mtok']):>8} {f(r['output_per_mtok']):>8} "
              f"{f(r['cache_write_per_mtok']):>8} {f(r['cache_read_per_mtok']):>8} "
              f"{'-' if r['max_prompt_tokens'] is None else format(r['max_prompt_tokens'], ','):>11}  "
              f"{r['effective_from'][:10]:10}  {(r['verified_on'] or 'never'):10}  {r['source'] or '-'}")
    return 0


def cmd_add_price(sp, a) -> int:
    pid = spend.add_price(sp, a.model, a.input_per_mtok, a.output_per_mtok, a.verified_on, a.source, a.cache_write,
                          a.cache_read, a.max_prompt_tokens, a.effective_from)
    print(f"Added price row {pid} for {a.model}.")
    return 0


def cmd_report(sp, a) -> int:
    rows = spend.report(sp, a.by)
    print(f"Spending by {a.by} (counts and dollars only):")
    print(f"  {a.by:26} {'rows':>7} {'requests':>9} {'reused':>7} {'backfill':>9} {'input':>13} {'output':>12} "
          f"{'cache wr':>10} {'cache rd':>10} {'dollars':>12}")
    tot = {k: 0 for k in ("rows_", "requests", "reused", "backfilled", "input_tokens", "output_tokens",
                          "cache_creation_tokens", "cache_read_tokens", "cost_microusd")}
    for r in rows + [None]:
        if r is None:
            r = {"grp": "total", **tot}
        else:
            for k in tot:
                tot[k] += r[k] or 0
        print(f"  {str(r['grp'])[:26]:26} {r['rows_']:>7,} {r['requests'] or 0:>9,} {r['reused'] or 0:>7,} "
              f"{r['backfilled'] or 0:>9,} {r['input_tokens']:>13,} {r['output_tokens']:>12,} "
              f"{r['cache_creation_tokens']:>10,} {r['cache_read_tokens']:>10,} {spend.usd(r['cost_microusd']):>12}")
    return 0


def cmd_reprice(sp, a) -> int:
    r = spend.reprice(sp, a.price_id, a.campaign)
    print(f"Repriced at price row {a.price_id}{' for campaign ' + a.campaign if a.campaign else ''} (nothing changed):")
    show([("call rows", r["rows"]), ("cost as stored", spend.usd(r["stored_microusd"])),
          ("cost at this price", spend.usd(r["repriced_microusd"]))])
    return 0


def cmd_raise_cap(sp, a) -> int:
    old, new = spend.raise_cap(sp, a.name, a.new_usd, a.reason)
    print(f"Campaign {a.name}: cap {spend.usd(old)} -> {spend.usd(new)}; spent so far {spend.usd(spend.spent(sp, a.name))}.")
    return 0


def cmd_backup(sp, a) -> int:
    dest = spend.backup(sp, a.store)
    print(f"Backed up to {dest}.")
    return 0


def cmd_export(sp, a) -> int:
    n = spend.export_calls(sp, a.path)
    print(f"Wrote {n:,} call rows to {a.path} (no reply text).")
    return 0


def cmd_samples(sp, a) -> int:
    path = db.db_path(str(a.db) if a.db else None)
    con = read.connect_ro(path) if path.exists() else None
    try:
        print("Samples:" + ("" if con else f" (no harvest.db at {path}, so done counts are unknown)"))
        for s in sp.execute("SELECT name, n, created_at FROM samples ORDER BY name"):
            _row, members = spend.get_sample(sp, s["name"])
            done = "?"
            if con is not None:
                done = 0
                for platform, export_id in members:
                    row = con.execute("SELECT 1 FROM session_summaries ss JOIN sessions x USING (session_key) "
                                      "WHERE x.platform IS ? AND x.platform_session_id = ? AND ss.recipe = ? LIMIT 1",
                                      (si.TO_HARVEST.get(platform, platform), export_id, sm.RECIPE)).fetchone()
                    done += int(row is not None)
            print(f"  {s['name']:30} {s['n']:>6,} sessions, {done} done, created {s['created_at'][:10]}")
    finally:
        if con is not None:
            con.close()
    return 0


def cmd_backfill(sp, a) -> int:
    if spend.campaign_cap(sp, a.campaign) is None:
        if a.cap_usd is None:
            raise ConfigError(f"No campaign {a.campaign!r}: give --cap-usd to create it (for the pilot, its $2 limit).")
        spend.ensure_campaign(sp, a.campaign, a.cap_usd)
    con = read.connect_ro(a.db) if a.db else None
    try:
        def resolve(session_id):
            row = con.execute("SELECT platform, platform_session_id FROM sessions WHERE platform_session_id = ?",
                              (session_id,)).fetchone()
            return (si.TO_SPEND.get(row[0], row[0]), row[1]) if row else None

        r = spend.backfill_log(sp, a.log, a.campaign, a.price_id, resolve if con else None)
    finally:
        if con is not None:
            con.close()
    print(f"Backfilled {a.log.name} into campaign {a.campaign} at price row {a.price_id} (counts and dollars only):")
    show([("log lines", r["lines"]), ("ok", r["ok"]), ("skipped", r["skipped"]), ("failed", r["failed"]),
          ("rows added", r["added"]), ("already in the store", r["already"]),
          ("input tokens (ok lines)", r["input_tokens"]), ("output tokens (ok lines)", r["output_tokens"]),
          ("calls in the original run", r["calls_in_log"]), ("cost of the ok lines", spend.usd(r["cost_microusd"]))])
    return 0


COMMANDS = {"prices": cmd_prices, "add-price": cmd_add_price, "report": cmd_report, "reprice": cmd_reprice,
            "raise-cap": cmd_raise_cap, "backup": cmd_backup, "export-calls": cmd_export, "samples": cmd_samples,
            "backfill-log": cmd_backfill}


def main(argv=None) -> int:
    a = parse_args(argv)
    sp = spend.connect(a.store)
    try:
        return COMMANDS[a.cmd](sp, a)
    finally:
        sp.close()


if __name__ == "__main__":
    run_main(main)
