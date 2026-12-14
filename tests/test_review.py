"""Order 006: results in the spend store, the free audit, the review and the gate. Order 017: moved from
tests/test_stn_landing.py onto harvest.db. Landing into a map, import-map and land_summaries.py retired with the map;
harvest_db/summaries.py lands results into harvest.db (tests/test_summaries_db.py).

Invented samples, the fake model and temp spend stores and libraries only; no network.
"""

import json
import sqlite3

import pytest

import config
from common.errors import ConfigError
from harvest_db import db, read, spend, summaries
from harvest_db import summarize as sm
from harvest_db import summarize_input as si
from harvest_db import summarize_prompt as prompts
from harvest_db import summary_audit as au
from scripts import review_summaries as review_cli
from scripts import summarize_sessions as runner
from tests import catalog_samples as cs
from tests.test_spend import build_db_at

MARKER = cs.MARKER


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
def map_path(tmp_path, monkeypatch, capsys):     # named as before: harvest.db
    monkeypatch.setattr(config, "MIN_FREE_GB", 0.0)
    return build_db_at(tmp_path / "library" / "harvest.db", tmp_path / "exports", capsys)


@pytest.fixture
def log_path(tmp_path):
    return tmp_path / "summarize-log.jsonl"


def run(map_path, log_path, *more, model=None, campaign="c"):
    argv = ["--run", "--yes-spend", "--campaign", campaign, "--cap-usd", "10", *more,
            "--db", str(map_path), "--log", str(log_path)]
    return runner.main(argv, model_factory=lambda _n: model or sm.FakeSummaryModel())


def ours(path):
    c = sqlite3.connect(path)
    try:
        return c.execute("SELECT COUNT(*) FROM session_summaries WHERE recipe = ?", (sm.RECIPE,)).fetchone()[0]
    finally:
        c.close()


def sid(con, export_id):
    """A session's id is its platform id in harvest.db."""
    return con.execute("SELECT platform_session_id FROM sessions WHERE platform_session_id = ?",
                       (export_id,)).fetchone()[0]


# --- results ------------------------------------------------------------------------------------------------

def test_store_only_leaves_harvest_db_alone(map_path, log_path, sp):
    assert run(map_path, log_path, "--store-only") == 0
    assert ours(map_path) == 0 and len(spend.results(sp)) == 7        # the map had 6: plus the group chat gc1
    con = db.connect(map_path)
    assert summaries.land_spend(con, sp)["landed"] == 7
    con.close()
    assert ours(map_path) == 7


def test_the_same_input_model_and_recipe_is_stored_once(sp):
    args = dict(platform="chatgpt", account="main", session_export_id="x", recipe="r", model="m", input_fingerprint="f",
                prompt_sha256="p", generated_at="g", run_id=None, topics=[])
    a, new1 = spend.store_result(sp, text="one", **args)
    b, new2 = spend.store_result(sp, text="two", **args)
    assert (new1, new2) == (True, False) and a["result_id"] == b["result_id"] and b["text"] == "one"
    with pytest.raises(sqlite3.IntegrityError):
        sp.execute("INSERT INTO results (platform, account, session_export_id, recipe, model, input_fingerprint, "
                   "generated_at, text, topics_json, text_sha256) VALUES ('chatgpt', 'main', 'x', 'r', 'm', 'f', 'g', "
                   "'three', '[]', 'h')")
    with pytest.raises(sqlite3.DatabaseError, match="insert-only"):
        sp.execute("UPDATE results SET text = 'changed'")
    _c, new3 = spend.store_result(sp, text="one", **{**args, "input_fingerprint": "f2"})
    assert new3                                             # a changed input is a new result


def test_a_schema_1_store_gains_the_new_tables_and_keeps_its_rows(store_path):
    c = spend.connect()
    spend.ensure_campaign(c, "old", 1)
    with c:
        c.execute("DROP TABLE results")
        c.execute("DROP TABLE reviews")
        c.execute("UPDATE meta SET value = '1' WHERE key = 'schema_version'")
    c.close()
    c = spend.connect()
    assert c.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()[0] == spend.SCHEMA_VERSION
    assert spend.campaign_cap(c, "old") == 1_000_000 and spend.results(c) == []
    c.close()



def add(con, export_id, source, text, topics):
    key = con.execute("SELECT session_key FROM sessions WHERE platform_session_id = ?", (export_id,)).fetchone()[0]
    summaries.add_summary(con, key, source, sm.RECIPE, "2026-12-03T10:00:00", text, topics)
    con.commit()


def one_audit(con, export_id, source):
    [a] = [x for x in au.audit_all(con) if x["session_id"] == sid(con, export_id) and
           con.execute("SELECT source FROM session_summaries WHERE summary_id = ?", (x["summary_id"],)).fetchone()[0]
           == source]
    return a


def test_the_audit_flags_each_fault_and_passes_a_good_summary(map_path, capsys):
    con = db.connect(map_path)
    t = lambda title, msgs, text="Notes on it.": {"title": title, "text": text, "messages": msgs, "subtopics": []}
    add(con, "gD", "good-model", "Fixing the brake caliper, then which tire size fits.",
        [t("Brake caliper", ["d1"], "The caliper bolts take 30 newton metres."), t("Tire size", ["d6"])])
    add(con, "gD", "bad-model", "The caliper needed 4471 parts from Zanzibar.",
        [t("Off path", ["d3b"]), t("Nothing cited", []), t("Chaff", ["d5"])])
    good, bad = one_audit(con, "gD", "good-model"), one_audit(con, "gD", "bad-model")
    assert good["flags"] == [] and good["ungrounded_terms"] == []
    assert (good["kept_messages"], good["cited_kept"], good["coverage"]) == (4, 2, 0.5)   # d1 and d6 of d1 d2 d6 d7
    assert bad["uncited_topics"] == 1 and bad["bad_citations"] == 2       # d3b is off the main path, d5 is chaff
    assert bad["ungrounded_terms"] == ["4471", "Zanzibar"] and bad["coverage"] == 0.0
    assert set(bad["flags"]) == {"uncited topic", "bad citation", "ungrounded terms"}
    # the top line's limit, and the topic count: over 12 flags one window, a merged one is counted apart
    add(con, "gA", "long-model", "x" * (config.SUMMARY_TOP_MAX_CHARS + 1), [t("One", ["m1"])])
    assert one_audit(con, "gA", "long-model")["flags"] == ["top line"]
    add(con, "gA", "many-model", "Many topics.", [t(f"T{i}", ["m1"]) for i in range(13)])
    assert "topic count" in one_audit(con, "gA", "many-model")["flags"]
    add(con, "c5", "many-model", "Many merged topics.", [t(f"T{i}", ["c5m1"]) for i in range(13)])
    merged = one_audit(con, "c5", "many-model")
    assert merged["merged_over_cap"] and "topic count" not in merged["flags"] and merged["windows"] == 2
    con.close()
    capsys.readouterr()
    assert review_cli.main(["--audit", "--db", str(map_path)]) == 0
    screen = capsys.readouterr().out
    assert "Audit of 5 model summaries" in screen and "flagged: ungrounded terms" in screen
    assert "Zanzibar" not in screen and "4471" not in screen and MARKER not in screen


def test_candidate_terms_skip_sentence_starts_and_short_words():
    assert au.candidate_terms("Fixing the Brake. Then Tesla and Kia in 2024, see Model 3.") == \
        ["2024", "3", "Brake", "Tesla", "Model"]


# --- the review and the gate ----------------------------------------------------------------------------

def two_multi(monkeypatch, con, exports=("gA", "gD")):
    """Make two sessions read in more than one window, for the draw only."""
    real = si.session_input
    multi = {sid(con, e) for e in exports}

    def fake(c, session_id, window_chars=si.WINDOW_CHARS, chaff_recipe=si.CHAFF_RECIPE):
        return real(c, session_id, 10 if session_id in multi else window_chars, chaff_recipe)
    monkeypatch.setattr(si, "session_input", fake)
    return multi


def test_the_draw_is_fixed_by_seed_and_takes_two_multi_window_sessions(map_path, log_path, sp, monkeypatch, tmp_path,
                                                                      capsys):
    assert run(map_path, log_path) == 0
    con = read.connect_ro(map_path)
    c5 = sid(con, "c5")
    multi = two_multi(monkeypatch, con) | {c5}
    for seed in ("1", "2", "3", "seven"):
        picked = au.draw(con, 3, seed)
        assert len(picked) == 3 and len({p["session_id"] for p in picked} & multi) >= 2
        assert [p["summary_id"] for p in au.draw(con, 3, seed)] == [p["summary_id"] for p in picked]
    con.close()
    review_dir = tmp_path / "review"
    argv = ["--sample", "3", "--seed", "7", "--sample-name", "r1", "--db", str(map_path), "--review-dir",
            str(review_dir)]
    assert review_cli.main(argv) == 0
    stored = spend.get_sample(sp, "r1")
    assert stored[0]["seed"] == "7" and len(stored[1]) == 3
    files = sorted(p.name for p in (review_dir / "r1").iterdir())
    assert len(files) == 4 and "verdicts-template.txt" in files
    assert review_cli.main(argv) == 0                                  # the locked draw, not a new one
    assert spend.get_sample(sp, "r1")[1] == stored[1]
    with pytest.raises(ConfigError, match="seed"):
        review_cli.main([*argv[:3], "8", *argv[4:]])
    screen = capsys.readouterr().out
    assert MARKER not in screen and sm.FAKE_WORD not in screen
    assert any(MARKER in (review_dir / "r1" / f).read_text() for f in files)   # the files quote the session


def test_verdicts_record_and_add_up(map_path, log_path, sp, tmp_path, capsys):
    assert run(map_path, log_path) == 0
    review_dir = tmp_path / "review"
    review_cli.main(["--sample", "4", "--seed", "1", "--sample-name", "r", "--db", str(map_path), "--review-dir",
                     str(review_dir)])
    ids = [x.strip() for x in (review_dir / "r" / "verdicts-template.txt").read_text().splitlines()
           if x.strip() and not x.startswith("#")]
    verdicts = tmp_path / "v.txt"
    verdicts.write_text("\n".join(f"{i} {v}" for i, v in zip(ids, ["right", "minor", "right", "wrong"])) + "\n")
    rec = ["--record", "--sample-name", "r", "--verdicts", str(verdicts), "--reviewer", "claude-code",
           "--db", str(map_path)]
    assert review_cli.main(rec) == 0
    [r] = sp.execute("SELECT * FROM reviews").fetchall()
    assert (r["n"], r["n_right"], r["n_minor"], r["n_wrong"]) == (4, 2, 1, 1)
    assert (r["model"], r["recipe"], r["prompt_sha256"]) == ("fake-summary-model", sm.RECIPE, prompts.prompt_sha256())
    assert sorted(v["verdict"] for v in json.loads(r["verdicts_json"])) == ["minor", "right", "right", "wrong"]
    assert "It does not open the gate" in capsys.readouterr().out
    verdicts.write_text(f"{ids[0]} right\n")
    with pytest.raises(ConfigError, match="no verdict"):
        review_cli.main(rec)
    verdicts.write_text("\n".join(f"{i} great" for i in ids) + "\n")
    with pytest.raises(ConfigError, match="verdict is one of"):
        review_cli.main(rec)


def review(sp, n, minor=0, wrong=0, sha=None, model="fake-summary-model"):
    vs = [("chatgpt", f"s{i}", "wrong" if i < wrong else "minor" if i < wrong + minor else "right") for i in range(n)]
    return spend.add_review(sp, "todd", model, sm.RECIPE, sha or prompts.prompt_sha256(), "x", vs)


@pytest.mark.parametrize("make, opens", [
    (lambda sp: None, False),                                 # no review
    (lambda sp: review(sp, 9), False),                        # read 9
    (lambda sp: review(sp, 10, wrong=1), False),              # one wrong
    (lambda sp: review(sp, 10, minor=3), False),              # three minor
    (lambda sp: review(sp, 10, sha="another prompt"), False),  # a different prompt
    (lambda sp: review(sp, 10, model="fake-other"), False),   # another model
    (lambda sp: review(sp, 10, minor=2), True),               # a pass
    (lambda sp: (review(sp, 10), review(sp, 10, wrong=1)), False),   # the newest review decides
])
def test_the_gate_refuses_past_the_free_sessions_without_a_passing_review(sp, make, opens):
    make(sp)
    args = (sp, "c", config.GATE_FREE_SESSIONS + 1, "fake-summary-model", sm.RECIPE, prompts.prompt_sha256())
    if opens:
        assert spend.check_gate(*args)["needed"] is True
    else:
        with pytest.raises(spend.ReviewNeeded, match="review_summaries.py --sample 10"):
            spend.check_gate(*args)
    assert spend.check_gate(sp, "c", config.GATE_FREE_SESSIONS, "fake-summary-model", sm.RECIPE,
                            "any")["needed"] is False                # up to 40 needs no review


def test_the_run_is_gated_across_runs_and_opens_with_a_good_review(map_path, log_path, sp, monkeypatch, capsys):
    monkeypatch.setattr(config, "GATE_FREE_SESSIONS", 2)
    assert run(map_path, log_path, "--max-sessions", "2") == 0        # within the free sessions
    assert ours(map_path) == 2
    model = sm.FakeSummaryModel()
    with pytest.raises(spend.ReviewNeeded, match="to 7 summarized sessions"):
        run(map_path, log_path, model=model)                          # 2 done + 5 more is past 2 (the map had 4 more: plus gc1)
    assert model.calls == 0 and ours(map_path) == 2
    assert spend.get_sample(sp, "anything") is None
    review(sp, 10)
    assert run(map_path, log_path, model=model) == 0
    assert ours(map_path) == 7 and "opened by review" in capsys.readouterr().out


def test_nothing_on_screen_holds_chat_text(tmp_path, map_path, log_path, store_path, capsys):
    assert run(map_path, log_path) == 0
    review_cli.main(["--audit", "--db", str(map_path)])
    review_cli.main(["--sample", "3", "--seed", "1", "--sample-name", "n", "--db", str(map_path),
                     "--review-dir", str(tmp_path / "review")])
    out = capsys.readouterr()
    screen = out.out + out.err
    assert MARKER not in screen and sm.FAKE_WORD not in screen and "Fake summary" not in screen
    assert MARKER.encode() not in log_path.read_bytes()
