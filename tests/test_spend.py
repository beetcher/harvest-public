"""Order 005: the spend store, the price gate, the cap across runs and the locked sample. Order 017: moved from
tests/test_stn_spend.py onto harvest.db (the summarizer no longer reads the old map). The invented sample exports are
imported into a made-up harvest.db instead of built into a map; session ids are the platform's own ids.

Invented samples only and the fake model only: no test calls a real API, and every test has its own spend store.
"""

import datetime as dt
import json
import os
import sqlite3
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

import config
from common.errors import ConfigError
from harvest_db import db, import_zip, read, spend, summaries
from harvest_db import summarize as sm
from harvest_db import summarize_input as si
from harvest_db import summarize_prompt as prompts
from scripts import spend as spend_cli
from scripts import summarize_sessions as runner
from scripts._cli import run_main
from tests import catalog_samples as cs

MARKER = cs.MARKER
RUN_AT = "2026-12-03T10:00:00+00:00"


def _zip(out, root, files):
    with zipfile.ZipFile(out, "w") as z:
        for f in files:
            z.write(f, f.relative_to(root))
    return out


def build_db_at(path, tmp, capsys=None):
    """The order 004 sample tree, zipped as the sites send it and imported into a new harvest.db at `path`."""
    roots = cs.build_tree_004(tmp)
    gpt, cl = roots["chatgpt"], roots["claude"] / "conversations"
    for z in (_zip(tmp / "gpt.zip", gpt, [p for p in sorted(gpt.rglob("*")) if p.is_file()]),
              _zip(tmp / "claude.zip", cl, [cl / "conversations.json"])):
        assert import_zip.main([str(z), "--db", str(path)]) == 0
    if capsys is not None:
        capsys.readouterr()                                    # the importer's progress lines
    return path


@pytest.fixture
def map_path(tmp_path, monkeypatch, capsys):     # named as before: the summarizer's library, now harvest.db
    monkeypatch.setattr(config, "MIN_FREE_GB", 0.0)
    return build_db_at(tmp_path / "library" / "harvest.db", tmp_path / "exports", capsys)


@pytest.fixture
def con(map_path):
    c = db.connect(map_path)
    yield c
    c.close()


@pytest.fixture(autouse=True)
def store_path(tmp_path, monkeypatch):
    path = tmp_path / "spend" / "spend.db"
    monkeypatch.setattr(config, "SPEND_STORE", path)
    return path


@pytest.fixture
def sp(store_path):
    c = spend.connect()
    yield c
    c.close()


@pytest.fixture
def log_path(tmp_path):
    return tmp_path / "summarize-log.jsonl"


def sid(con, export_id):
    """A session's id is its platform id in harvest.db."""
    return con.execute("SELECT platform_session_id FROM sessions WHERE platform_session_id = ?",
                       (export_id,)).fetchone()[0]


def ours(con):
    return con.execute("SELECT COUNT(*) FROM session_summaries WHERE recipe = ?", (sm.RECIPE,)).fetchone()[0]


def run_cli(argv, map_path, log_path, model):
    return runner.main(argv + ["--db", str(map_path), "--log", str(log_path)], model_factory=lambda _n: model)


def go(campaign, cap, *more):
    return ["--run", "--yes-spend", "--campaign", campaign, "--cap-usd", str(cap), *more]


def calls(sp_con, where="1=1", args=()):
    return [dict(r) for r in sp_con.execute(f"SELECT * FROM calls WHERE {where} ORDER BY call_id", args)]


def meter(sp_con, model, campaign, cap_usd):
    spend.ensure_campaign(sp_con, campaign, cap_usd)
    return spend.Meter(sp_con, spend.start_run(sp_con, campaign, model.model_id, sm.RECIPE), campaign, model.model_id)


def todo_for(con, exports):
    todo, empty = sm.prepare(con, sm.candidate_ids(con, session_ids=[sid(con, e) for e in exports]))
    return sm.ordered(todo), empty


def first_worst(con, export_id):
    """The worst-case cost of the first window call of a session, at the fake model's seed price."""
    s = si.session_input(con, sid(con, export_id))
    chars = len(prompts.WINDOW_SYSTEM) + len(prompts.window_user(s.header(), s.windows[0].text, 1, len(s.windows)))
    return spend.worst_cost((1.0, 5.0, 1.0, 1.0), chars, sm.WINDOW_MAX_TOKENS)


# --- rows, prices and cost ---------------------------------------------------------------------------------

def test_every_call_has_a_row_with_its_usage_and_copied_rates(con, sp, log_path):
    model = sm.FakeSummaryModel(bad_json_on=[1], cache_creation=7, cache_read=3)
    todo, empty = todo_for(con, ["gD"])
    tot = sm.run(con, model, todo, empty, meter=meter(sp, model, "c", 10), log_path=log_path, run_at=RUN_AT)
    assert (tot["done"], tot["calls"]) == (1, 2)
    bad, ok = calls(sp)
    assert (bad["status"], bad["attempt"], ok["status"], ok["attempt"]) == ("bad_reply", 1, "ok", 2)
    for row in (bad, ok):
        assert row["kind"] == "window" and row["window_no"] == 1 and row["session_export_id"] == "gD"
        assert row["input_tokens"] > 0 and row["output_tokens"] > 0
        assert (row["cache_creation_tokens"], row["cache_read_tokens"]) == (7, 3)
        assert json.loads(row["usage_json"])["cache_read_tokens"] == 3
        assert row["request_id"].startswith("req_fake_") and row["stop_reason"] == "end_turn"
        assert (row["rate_input_per_mtok"], row["rate_output_per_mtok"]) == (1.0, 5.0)
        assert (row["rate_cache_write_per_mtok"], row["rate_cache_read_per_mtok"]) == (1.0, 1.0)  # none listed: input
        assert row["cost_microusd"] == row["input_tokens"] + 5 * row["output_tokens"] + 7 + 3
        assert row["est_input_tokens"] > 0
    # a raise is a row too, with what usage the error carried, and the run stops
    model = sm.FakeSummaryModel(raise_on=1, error_usage={"input_tokens": 11, "request_id": "req_err"})
    todo, empty = todo_for(con, ["gB"])
    with pytest.raises(sm.ModelCallError):
        sm.run(con, model, todo, empty, meter=meter(sp, model, "c", 10), log_path=log_path, run_at=RUN_AT)
    [err] = calls(sp, "status = 'error'")
    assert (err["input_tokens"], err["output_tokens"], err["request_id"], err["cost_microusd"]) == (11, None, "req_err", 11)
    # a refusal (empty reply, stop_reason refusal) is a row with its own status
    model = sm.FakeSummaryModel(refuse_on=[1])
    todo, empty = todo_for(con, ["gC"])
    sm.run(con, model, todo, empty, meter=meter(sp, model, "c", 10), log_path=log_path, run_at=RUN_AT)
    assert [r["status"] for r in calls(sp, "session_export_id = 'gC'")] == ["refused", "ok"]
    # the cache-tokens default: None stays NULL, not 0
    model = sm.FakeSummaryModel()
    todo, empty = todo_for(con, ["gA"])
    sm.run(con, model, todo, empty, meter=meter(sp, model, "c", 10), log_path=log_path, run_at=RUN_AT)
    [row] = calls(sp, "session_export_id = 'gA'")
    assert row["cache_creation_tokens"] is None and row["cache_read_tokens"] is None


def test_cost_is_exact_and_repricing_changes_nothing(sp):
    # hand-worked: 1,000 in at $1, 200 out at $5, 100 cache write at $1.25, 50 cache read at $0.10 (per million)
    assert spend.cost_microusd((1.00, 5.00, 1.25, 0.10), 1000, 200, 100, 50) == 1000 + 1000 + 125 + 5
    assert spend.cost_microusd((0.10, 0.50, 0.10, 0.10), 3, 0) == 0                       # 0.3 rounds to 0
    assert spend.cost_microusd((0.10, 0.50, 0.10, 0.10), 1_456_689, 106_682) == 145_669 + 53_341
    assert spend.usd(2130) == "$0.00213" and spend.usd(2_000_000) == "$2" and spend.to_microusd(0.2) == 200_000
    cheap = spend.add_price(sp, "m", 1.00, 5.00, "2026-12-01", "page", cache_write=1.25, cache_read=0.10)
    dear = spend.add_price(sp, "m", 2.00, 10.00, "2026-12-01", "page")
    spend.ensure_campaign(sp, "c", 1)
    run = spend.start_run(sp, "c", "m", None)
    with sp:
        sp.execute("INSERT INTO calls (run_id, at, model, kind, status, input_tokens, output_tokens, "
                   "cache_creation_tokens, cache_read_tokens, price_id, cost_microusd) VALUES "
                   "(?, '2026-12-02', 'm', 'window', 'ok', 1000, 200, 100, 50, ?, 2130)", (run, cheap))
    before = calls(sp)
    r = spend.reprice(sp, dear, "c")
    # at the dear row: 2,000 + 2,000, and its cache tokens at its input rate: 200 + 100
    assert (r["rows"], r["stored_microusd"], r["repriced_microusd"]) == (1, 2130, 4300)
    assert calls(sp) == before
    with pytest.raises(sqlite3.IntegrityError, match="insert-only"):
        sp.execute("UPDATE calls SET cost_microusd = 0")
    with pytest.raises(sqlite3.IntegrityError, match="keeps every row"):
        sp.execute("DELETE FROM price_book")


def test_the_price_in_effect_follows_effective_from(con, sp, log_path):
    a = spend.add_price(sp, "m", 1, 5, "2026-12-01", "page", effective_from="2026-12-01")
    b = spend.add_price(sp, "m", 3, 9, "2026-12-01", "page", effective_from="2026-12-10")
    assert spend.price_in_effect(sp, "m", "2026-12-05T00:00:00+00:00")["price_id"] == a
    assert spend.price_in_effect(sp, "m", "2026-12-10T00:00:00+00:00")["price_id"] == b
    assert spend.price_in_effect(sp, "m", "2026-11-30T00:00:00+00:00") is None
    # a row added later leaves an earlier call's stored rates alone
    model = sm.FakeSummaryModel()
    todo, empty = todo_for(con, ["gA"])
    sm.run(con, model, todo, empty, meter=meter(sp, model, "c", 10), log_path=log_path, run_at=RUN_AT)
    [row] = calls(sp)
    spend.add_price(sp, spend.FAKE_MODEL, 50, 50, spend.today_utc().isoformat(), "later page")
    assert calls(sp) == [row] and row["rate_input_per_mtok"] == 1.0 and row["price_id"] == 3


def test_seeded_price_book(sp):
    rows = {r["model"]: dict(r) for r in sp.execute("SELECT * FROM price_book")}
    assert set(rows) == set(config.PRICES) | {spend.FAKE_MODEL}
    for model, (pin, pout) in config.PRICES.items():
        assert (rows[model]["input_per_mtok"], rows[model]["output_per_mtok"]) == (pin, pout)
        assert rows[model]["verified_on"] is None and rows[model]["source"] == spend.SEED_SOURCE
    assert rows[spend.FAKE_MODEL]["source"] == "test price"
    spend.connect().close()                                    # opening again seeds nothing more
    assert sp.execute("SELECT COUNT(*) FROM price_book").fetchone()[0] == len(rows)
    assert sp.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert sp.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()[0] == "6"   # order 006: schema 2 adds results and reviews; order 020: 3 adds page_calls; order 023: 4 adds page_results; order 028: 5 adds the research tables; order 037: 6 adds the skill hook tables


# --- the cap, across runs ------------------------------------------------------------------------------------

def test_the_cap_holds_across_runs_even_when_the_fake_reports_more_than_the_estimate(con, map_path, log_path, sp,
                                                                                    capsys):
    todo, _ = sm.prepare(con, sm.candidate_ids(con))
    first = sm.ordered(todo)[0]
    worst = first_worst(con, first.export_id)
    cap_usd = (worst + 300) / 1_000_000               # room for one call (about 600 micro-dollars), not two
    model = sm.FakeSummaryModel(input_scale=1.6)
    assert run_cli(go("c", cap_usd), map_path, log_path, model) == 0
    out = capsys.readouterr().out
    assert "Stopped by cap-usd" in out and model.calls == 1 and ours(con) == 1
    spent1 = spend.spent(sp, "c")
    assert 0 < spent1 <= spend.to_microusd(cap_usd)
    # the second run starts with the first's spend and stops before its first call
    model = sm.FakeSummaryModel(input_scale=1.6)
    assert run_cli(go("c", cap_usd), map_path, log_path, model) == 0
    out = capsys.readouterr().out
    assert model.calls == 0 and f"spent before this run {spend.usd(spent1)}" in out and "Stopped by cap-usd" in out
    # a different cap on the same campaign is an error; raise-cap changes it, on record
    with pytest.raises(ConfigError, match="has a cap of"):
        run_cli(go("c", cap_usd * 2), map_path, log_path, model)
    assert spend_cli.main(["raise-cap", "c", "5", "--reason", "Todd's go"]) == 0
    assert [tuple(r) for r in sp.execute("SELECT cap_microusd, reason FROM cap_changes")] == [(5_000_000, "Todd's go")]
    assert run_cli(go("c", 5), map_path, log_path, model) == 0
    assert ours(con) == 7 and spend.spent(sp, "c") <= 5_000_000
    assert sp.execute("SELECT COUNT(DISTINCT run_id) FROM runs WHERE campaign = 'c'").fetchone()[0] == 3
    assert [r[0] for r in sp.execute("SELECT stopped_by FROM runs ORDER BY run_id")] == ["cap-usd", "cap-usd", "done"]


@pytest.mark.parametrize("extra", [0, 100, 700, 5_000, 90_000, 200_000])
def test_no_cap_is_ever_passed(tmp_path, con, map_path, log_path, extra):
    cap = first_worst(con, "gA") + extra
    s = spend.connect(tmp_path / f"s{extra}.db")
    model = sm.FakeSummaryModel(input_scale=1.6, output_scale=1.4)
    run_cli(go("c", cap / 1_000_000, "--spend-store", str(tmp_path / f"s{extra}.db")), map_path, log_path, model)
    assert spend.spent(s, "c") <= cap
    assert s.execute("SELECT SUM(cost_microusd) FROM calls").fetchone()[0] == spend.spent(s, "c")
    s.close()


def test_a_session_cut_off_mid_way_resumes_at_the_next_window(tmp_path, con, sp, log_path):
    s = si.session_input(con, sid(con, "c5"))
    assert len(s.windows) == 2                              # two windows and a merge: three calls
    # An output-only test price makes every call's worst case the same (a full reply), so the cap can be set to
    # allow exactly one call: its worst case plus what the first call really costs, less one micro-dollar.
    today = spend.today_utc().isoformat()
    other_map = build_db_at(tmp_path / "other" / "harvest.db", tmp_path / "other-exports")
    oc = db.connect(other_map)
    other_sp = spend.connect(tmp_path / "other-spend.db")
    for c in (sp, other_sp):
        spend.add_price(c, spend.FAKE_MODEL, 0, 5, today, "output-only test price")
    model = sm.FakeSummaryModel()                           # the uninterrupted run, on a fresh map and store
    sm.run(oc, model, *todo_for(oc, ["c5"]), meter=meter(other_sp, model, "c", 10), log_path=tmp_path / "o.jsonl",
           run_at=RUN_AT)
    first_cost = calls(other_sp)[0]["cost_microusd"]
    full_reply = sm.WINDOW_MAX_TOKENS * 5
    model = sm.FakeSummaryModel()
    m = meter(sp, model, "c", (full_reply + first_cost - 1) / 1_000_000)
    tot = sm.run(con, model, *todo_for(con, ["c5"]), meter=m, log_path=log_path, run_at=RUN_AT)
    assert (tot["stopped_by"], tot["done"], model.calls) == ("cap-usd", 0, 1) and ours(con) == 0
    assert [json.loads(x)["status"] for x in log_path.read_text().splitlines()] == ["stopped"]
    spend.raise_cap(sp, "c", 10, "go on")
    model = sm.FakeSummaryModel()
    tot = sm.run(con, model, *todo_for(con, ["c5"]), meter=spend.Meter(sp, spend.start_run(sp, "c", model.model_id,
                 sm.RECIPE), "c", model.model_id), log_path=log_path, run_at=RUN_AT)
    assert (tot["done"], tot["calls"], tot["reused"], model.calls) == (1, 2, 1, 2)   # window 1 not called again
    assert [r["status"] for r in calls(sp)] == ["ok", "reused", "ok", "ok"]

    def summary(c):
        got = [x for x in read.get_session_summary(sid(c, "c5"), conn=c)["summaries"] if x["source"] == model.model_id]
        return [(x["text"], [(t["title"], t["text"], t["message_ids"]) for t in x["topics"]]) for x in got]

    assert summary(con) == summary(oc) and summary(con)
    oc.close()
    other_sp.close()


def test_a_prompt_past_the_price_rows_size_limit_is_never_sent(con, map_path, log_path, sp, capsys):
    spend.add_price(sp, spend.FAKE_MODEL, 1, 5, spend.today_utc().isoformat(), "page", max_prompt_tokens=10)
    model = sm.FakeSummaryModel()
    assert run_cli(go("c", 10), map_path, log_path, model) == 0
    assert model.calls == 0 and "Stopped by max-prompt-tokens" in capsys.readouterr().out


# --- reuse ---------------------------------------------------------------------------------------------------

def test_a_second_run_and_a_fresh_map_buy_nothing_twice(tmp_path, con, map_path, log_path, sp):
    model = sm.FakeSummaryModel()
    assert run_cli(go("c", 10), map_path, log_path, model) == 0
    paid, spent = model.calls, spend.spent(sp, "c")
    assert paid == 9 and ours(con) == 7   # the map had 6: harvest.db also holds the group chat gc1
    model = sm.FakeSummaryModel()
    assert run_cli(go("c", 10), map_path, log_path, model) == 0
    assert model.calls == 0 and spend.spent(sp, "c") == spent
    # Order 007 changed the rest of this test: the spend store's results show a fresh library's sessions current, so
    # nothing is even asked, and the results reach the fresh library by landing (harvest_db/summaries.py).
    n_calls = len(calls(sp))
    fresh = build_db_at(tmp_path / "fresh" / "harvest.db", tmp_path / "fresh-exports")
    model = sm.FakeSummaryModel()
    assert run_cli(go("c", 10, "--store-only"), fresh, log_path, model) == 0
    assert model.calls == 0 and spend.spent(sp, "c") == spent and len(calls(sp)) == n_calls
    fc = db.connect(fresh)
    assert ours(fc) == 0
    assert summaries.land_spend(fc, sp)["landed"] == 7 and ours(fc) == 7
    fc.close()


def test_reuse_is_per_model(con, map_path, log_path):
    run_cli(go("c", 10, "--max-sessions", "1"), map_path, log_path, sm.FakeSummaryModel())
    other = sm.FakeSummaryModel(model_id="fake-other")
    spend.add_price(spend.connect(), "fake-other", 1, 5, spend.today_utc().isoformat(), "page")
    run_cli(go("d", 10, "--max-sessions", "1", "--model", "x"), map_path, log_path, other)
    assert other.calls == 1


# --- the locked sample ---------------------------------------------------------------------------------------

def test_the_sample_is_locked_to_its_sessions(con, map_path, log_path, sp, tmp_path, capsys):
    todo, _ = sm.prepare(con, sm.candidate_ids(con))
    drawn = {s.session_id for s in sm.sample(todo, 3)}
    assert run_cli(go("c", 10, "--sample", "3", "--sample-name", "pilot", "--max-sessions", "1"), map_path, log_path,
                   sm.FakeSummaryModel()) == 0
    row, members = spend.get_sample(sp, "pilot")
    assert row["n"] == 3 and len(members) == 3 and row["seed"] is None
    # the pool changes: one session outside the sample gets summarized
    outside = sorted({s.session_id for s in todo} - drawn)[0]
    f = tmp_path / "ids.txt"
    f.write_text(outside + "\n")
    run_cli(go("c", 10, "--session-ids", str(f)), map_path, log_path, sm.FakeSummaryModel())
    assert ours(con) == 2
    # the name alone takes exactly the sample's other two, never a redraw
    assert run_cli(go("c", 10, "--sample-name", "pilot"), map_path, log_path, sm.FakeSummaryModel()) == 0
    done = {r[0] for r in con.execute("SELECT s.platform_session_id FROM session_summaries ss JOIN sessions s "
                                      "USING (session_key) WHERE ss.recipe = ?", (sm.RECIPE,))}
    assert done == drawn | {outside}
    model = sm.FakeSummaryModel()
    assert run_cli(go("c", 10, "--sample-name", "pilot"), map_path, log_path, model) == 0
    assert model.calls == 0 and "0 of its sessions still to summarize" in capsys.readouterr().out
    with pytest.raises(ConfigError, match="holds 3 sessions, not 4"):
        run_cli(go("c", 10, "--sample", "4", "--sample-name", "pilot"), map_path, log_path, sm.FakeSummaryModel())
    with pytest.raises(ConfigError, match="needs --sample-name"):
        run_cli(go("c", 10, "--sample", "2"), map_path, log_path, sm.FakeSummaryModel())
    assert spend_cli.main(["samples", "--db", str(map_path)]) == 0
    assert "3 done" in capsys.readouterr().out


def test_a_trial_draw_stores_nothing(map_path, log_path, sp, capsys):
    run_cli(["--dry-run", "--sample", "2"], map_path, log_path, None)
    run_cli(["--dry-run", "--sample", "2", "--sample-name", "trial"], map_path, log_path, None)
    run_cli(["--sample", "2"], map_path, log_path, None)
    assert "trial draw" in capsys.readouterr().out
    assert sp.execute("SELECT COUNT(*) FROM samples").fetchone()[0] == 0
    with pytest.raises(ConfigError, match="No sample named"):
        run_cli(go("c", 10, "--sample-name", "nope"), map_path, log_path, sm.FakeSummaryModel())


def test_a_session_ids_file_becomes_a_sample_when_named(con, map_path, log_path, sp, tmp_path):
    f = tmp_path / "ids.txt"
    f.write_text(f"{sid(con, 'gD')}\n{sid(con, 'gB')}\n")
    run_cli(go("c", 10, "--session-ids", str(f), "--sample-name", "two", "--max-sessions", "1"), map_path, log_path,
            sm.FakeSummaryModel())
    row, members = spend.get_sample(sp, "two")
    assert row["n"] == 2 and sorted(e for _p, e in members) == ["gB", "gD"]


# --- the price gate and the refusals -------------------------------------------------------------------------

def test_the_price_gate(map_path, log_path, sp):
    model = sm.FakeSummaryModel(model_id="fake-unpriced")
    with pytest.raises(ConfigError, match="No price for fake-unpriced"):
        run_cli(go("c", 10), map_path, log_path, model)
    eight = (spend.today_utc() - dt.timedelta(days=8)).isoformat()
    spend.add_price(sp, "fake-unpriced", 1, 5, eight, "page")
    with pytest.raises(ConfigError, match="8 days ago"):
        run_cli(go("c", 10), map_path, log_path, model)
    spend.add_price(sp, "fake-unpriced", 1, 5, spend.today_utc().isoformat(), None)
    with pytest.raises(ConfigError, match="has no source"):
        run_cli(go("c", 10), map_path, log_path, model)
    assert model.calls == 0 and not log_path.exists()
    assert sp.execute("SELECT COUNT(*) FROM campaigns").fetchone()[0] == 0     # a refused run creates nothing
    spend.add_price(sp, "fake-unpriced", 1, 5, spend.today_utc().isoformat(), "page")
    assert run_cli(go("c", 10, "--max-sessions", "1"), map_path, log_path, model) == 0 and model.calls == 1
    # a seed price, never checked, refuses too
    with pytest.raises(ConfigError, match="never checked"):
        spend.check_price_fresh(sp, config.MODELS["haiku"])
    seven = (spend.today_utc() - dt.timedelta(days=7)).isoformat()
    spend.add_price(sp, config.MODELS["haiku"], 1, 5, seven, "page")
    assert spend.check_price_fresh(sp, config.MODELS["haiku"])["verified_on"] == seven


@pytest.mark.parametrize("argv", [["--run"], ["--run", "--yes-spend", "--cap-usd", "1"],
                                  ["--run", "--yes-spend", "--campaign", "c"], ["--run", "--campaign", "c", "--cap-usd", "1"]])
def test_run_without_yes_spend_campaign_or_cap_exits_2(map_path, log_path, argv, capsys):
    model = sm.FakeSummaryModel()
    with pytest.raises(SystemExit) as e:
        run_main(lambda _a: runner.main(argv + ["--db", str(map_path), "--log", str(log_path)],
                                        model_factory=lambda _n: model))
    assert e.value.code == 2 and model.calls == 0 and "Nothing was called" in capsys.readouterr().err


# --- the estimate and the dry run ----------------------------------------------------------------------------

def test_the_estimate_prices_from_the_book_and_calibrates(map_path, log_path, sp, capsys):
    today = spend.today_utc().isoformat()
    spend.add_price(sp, config.MODELS["haiku"], 0.10, 0.50, today, "https://example.invalid/pricing")
    assert run_cli([], map_path, log_path, None) == 0
    out = capsys.readouterr().out
    assert f"checked {today}" in out and "input x 1.56, output x 1.40, from the order 004 pilot" in out
    # Order 007 changed this line: new and grown each get a cost line too, so four, not two.
    assert "prompt tokens, calibrated (rough x 1.56)" in out and out.count("cost, rough to calibrated") == 4


def test_calibration_switches_to_the_stores_own_ratio_at_50_calls(sp):
    spend.ensure_campaign(sp, "c", 1)
    run = spend.start_run(sp, "c", "m", None)
    with sp:
        for i in range(49):
            sp.execute("INSERT INTO calls (run_id, at, model, kind, status, input_tokens, output_tokens, "
                       "est_input_tokens) VALUES (?, 'x', 'm', 'window', 'ok', 200, 1800, 100)", (run,))
    assert spend.ratios(sp, "m", 1200, 800)[:2] == (1.56, 1.40)
    with sp:
        sp.execute("INSERT INTO calls (run_id, at, model, kind, status, input_tokens, output_tokens, est_input_tokens) "
                   "VALUES (?, 'x', 'm', 'window', 'ok', 200, 1800, 100)", (run,))
    rin, rout, src = spend.ratios(sp, "m", 1200, 800)
    assert (rin, rout) == (2.0, 1.5) and "50 ok calls" in src


def test_the_dry_run_shows_the_worst_case_and_the_cap_verdict(map_path, log_path, capsys):
    assert run_cli(["--dry-run", "--model", "fake", "--cap-usd", "0.01"], map_path, log_path, None) == 0
    out = capsys.readouterr().out
    assert "worst case, largest call (dollars)" in out and "would stop before the largest call" in out
    assert run_cli(["--dry-run", "--model", "fake", "--cap-usd", "5"], map_path, log_path, None) == 0
    assert "would not stop the largest call" in capsys.readouterr().out


def test_model_fake_runs_without_a_key(map_path, log_path, sp):
    assert runner.main(go("c", 10, "--model", "fake", "--max-sessions", "1", "--db", str(map_path), "--log",
                          str(log_path))) == 0
    assert len(calls(sp)) == 1


# --- the spend command line ----------------------------------------------------------------------------------

def write_log(path, lines):
    path.write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8")


def test_backfill_log_adds_each_ok_line_once(tmp_path, sp, capsys):
    log = tmp_path / "summarize-log.jsonl"
    at = "2026-12-02T23:40:00+00:00"
    ok = [{"at": at, "session_id": f"s{i}", "status": "ok", "calls": 2, "input_tokens": 1000 * i,
           "output_tokens": 100 * i, "model": "claude-haiku-5-5", "recipe": "structured-v1"} for i in range(1, 4)]
    write_log(log, ok + [{"at": at, "session_id": "e", "status": "skipped"}, {"at": at, "session_id": "f",
                                                                             "status": "failed"}])
    pid = spend.add_price(sp, "claude-haiku-5-5", 0.10, 0.50, "2026-12-03", "page")
    with pytest.raises(ConfigError, match="give --cap-usd"):
        spend_cli.main(["backfill-log", str(log), "--campaign", "pilot", "--price-id", str(pid)])
    assert spend_cli.main(["backfill-log", str(log), "--campaign", "pilot", "--price-id", str(pid), "--cap-usd", "2"]) == 0
    out = capsys.readouterr().out
    rows = calls(sp)
    assert len(rows) == 3 and {r["status"] for r in rows} == {"backfilled"} and {r["kind"] for r in rows} == {"session"}
    assert sum(r["input_tokens"] for r in rows) == 6000 and sum(r["output_tokens"] for r in rows) == 600
    assert sum(r["cost_microusd"] for r in rows) == 600 + 300
    assert {r["request_id"] for r in rows} == {None} and {r["cache_read_tokens"] for r in rows} == {None}
    assert "rows added" in out and "6,000" in out and "$0.0009" in out
    assert spend_cli.main(["backfill-log", str(log), "--campaign", "pilot", "--price-id", str(pid)]) == 0
    assert len(calls(sp)) == 3 and "already in the store" in capsys.readouterr().out


def test_report_backup_and_export(tmp_path, map_path, log_path, store_path, capsys):
    run_cli(go("c", 10), map_path, log_path, sm.FakeSummaryModel(bad_json_on=[2]))
    s = spend.connect()
    rows = calls(s)
    for by in ("run", "campaign", "day", "model"):
        [r] = spend.report(s, by)
        assert r["rows_"] == len(rows) and r["cost_microusd"] == sum(x["cost_microusd"] for x in rows)
        assert r["input_tokens"] == sum(x["input_tokens"] for x in rows)
    assert spend_cli.main(["report", "--by", "model"]) == 0
    assert spend.usd(sum(x["cost_microusd"] for x in rows)) in capsys.readouterr().out
    assert spend_cli.main(["backup"]) == 0 and spend_cli.main(["backup"]) == 0
    backups = sorted((store_path.parent / "backups").iterdir())
    assert len(backups) == 2
    for b in backups:
        c = sqlite3.connect(b)
        assert c.execute("SELECT COUNT(*) FROM calls").fetchone()[0] == len(rows)
        assert c.execute("SELECT COUNT(*) FROM replies").fetchone()[0] == s.execute("SELECT COUNT(*) FROM replies").fetchone()[0]
        c.close()
    dest = tmp_path / "calls.jsonl"
    assert spend_cli.main(["export-calls", str(dest)]) == 0
    lines = [json.loads(x) for x in dest.read_text().splitlines()]
    assert len(lines) == len(rows) and all("reply_text" not in x for x in lines)
    text = dest.read_text()
    assert sm.FAKE_WORD not in text and "Fake summary" not in text
    assert spend_cli.main(["prices"]) == 0 and "test price" in capsys.readouterr().out
    s.close()


def test_nothing_on_screen_or_in_any_file_holds_chat_text(tmp_path, map_path, log_path, store_path, capsys):
    run_cli([], map_path, log_path, None)
    run_cli(["--dry-run", "--sample", "3", "--model", "fake", "--cap-usd", "1"], map_path, log_path, None)
    run_cli(go("c", 10, "--sample", "3", "--sample-name", "p"), map_path, log_path, sm.FakeSummaryModel())
    run_cli(go("c", 10), map_path, log_path, sm.FakeSummaryModel(bad_json_on=[1]))
    for argv in (["report"], ["prices"], ["samples", "--db", str(map_path)], ["backup"],
                 ["export-calls", str(tmp_path / "calls.jsonl")], ["reprice", "--price-id", "1"]):
        assert spend_cli.main(argv) == 0
    out = capsys.readouterr()
    screen = out.out + out.err
    assert MARKER not in screen and sm.FAKE_WORD not in screen and "Fake summary" not in screen
    files = [log_path, tmp_path / "calls.jsonl", store_path, *(store_path.parent / "backups").iterdir()]
    for f in files:
        assert MARKER.encode() not in f.read_bytes(), f.name


# --- the adapter's usage -------------------------------------------------------------------------------------

def test_the_adapter_reads_the_apis_own_usage():
    Message = pytest.importorskip("anthropic.types").Message

    base = {"id": "msg_1", "type": "message", "role": "assistant", "model": "claude-haiku-5-5", "stop_reason": "end_turn",
            "stop_sequence": None, "content": [{"type": "text", "text": "{}"}]}
    m = Message.model_validate({**base, "usage": {"input_tokens": 10, "output_tokens": 2}})
    u = sm.usage_from_response(m)
    assert (u["input_tokens"], u["output_tokens"], u["cache_creation_tokens"], u["cache_read_tokens"]) == (10, 2, None, None)
    assert u["request_id"] == "msg_1" and u["model"] == "claude-haiku-5-5" and u["stop_reason"] == "end_turn"
    m = Message.model_validate({**base, "usage": {"input_tokens": 10, "output_tokens": 2, "cache_creation_input_tokens": 5,
                                                  "cache_read_input_tokens": 4}})
    m._request_id = "req_abc"
    u = sm.usage_from_response(m)
    assert (u["cache_creation_tokens"], u["cache_read_tokens"], u["request_id"]) == (5, 4, "req_abc")
    assert json.loads(u["usage_json"])["cache_read_input_tokens"] == 4


def test_the_spend_store_is_outside_the_repo_by_default():
    env = {k: v for k, v in os.environ.items() if k != "HARVEST_SPEND_STORE"}
    code = "import config; print(config.SPEND_STORE); print(config.PRICE_MAX_AGE_DAYS)"
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=str(config.ROOT), env=env)
    path, days = r.stdout.split()
    assert Path(path) == Path("~/.harvest/spend.db").expanduser() and config.ROOT not in Path(path).parents
    assert days == "7"
