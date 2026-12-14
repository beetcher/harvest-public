"""Order 004: the session summarizer. Order 017: moved from tests/test_stn_summarize.py onto harvest.db; the invented
sample exports are imported into a made-up harvest.db (tests/test_spend.py build_db_at) instead of built into a map.
Invented samples only, the fake model only: no test calls a real API."""

import json
import subprocess
import sys

import pytest

import config
from common.errors import ConfigError
from harvest_db import db, read, spend, summaries
from harvest_db import summarize as sm
from harvest_db import summarize_input as si
from harvest_db import summarize_prompt as sp
from scripts import summarize_sessions as runner
from tests import catalog_samples as cs
from tests.test_spend import build_db_at

MARKER = cs.MARKER


@pytest.fixture
def map_path(tmp_path, monkeypatch, capsys):     # named as before: the summarizer's library, now harvest.db
    monkeypatch.setattr(config, "MIN_FREE_GB", 0.0)
    return build_db_at(tmp_path / "library" / "harvest.db", tmp_path / "exports", capsys)


@pytest.fixture
def con(map_path):
    c = db.connect(map_path)
    yield c
    c.close()


@pytest.fixture
def log_path(tmp_path):
    return tmp_path / "summarize-log.jsonl"


@pytest.fixture(autouse=True)
def spend_store(tmp_path, monkeypatch):
    """Order 005: every test gets its own spend store, so no stored reply carries over between tests."""
    path = tmp_path / "spend" / "spend.db"
    monkeypatch.setattr(config, "SPEND_STORE", path)
    return path


def meter_for(model, campaign="test", cap_usd=1000):
    """A meter on the test's spend store with a cap no test reaches (order 005)."""
    sp = spend.connect()
    spend.ensure_campaign(sp, campaign, cap_usd)
    run_id = spend.start_run(sp, campaign, model.model_id, sm.RECIPE)
    return spend.Meter(sp, run_id, campaign, model.model_id, getattr(model, "effort", None))


def sid(con, export_id):
    """A session's id is its platform id in harvest.db."""
    return con.execute("SELECT platform_session_id FROM sessions WHERE platform_session_id = ?",
                       (export_id,)).fetchone()[0]


def one(con, sql, *args):
    return con.execute(sql, args).fetchone()[0]


def inp(con, export_id):
    return si.session_input(con, sid(con, export_id))


def ours(con):
    return one(con, "SELECT COUNT(*) FROM session_summaries WHERE recipe = ?", sm.RECIPE)


def todo_and_empty(con, ids=None):
    return sm.prepare(con, sm.candidate_ids(con, session_ids=ids))


def log_lines(path):
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


class Boom:
    """A model factory that fails the test if anything tries to make a model."""

    def __call__(self, *_a, **_k):
        raise AssertionError("a model was made")


SPEND_FLAGS = ["--campaign", "test", "--cap-usd", "1000"]


def run_cli(argv, map_path, log_path, model=None, spend_flags=True):
    """Order 005: a --run needs --campaign and --cap-usd; the helper adds a cap no test reaches unless told not to."""
    factory = (lambda _name: model) if model is not None else Boom()
    extra = SPEND_FLAGS if spend_flags and "--run" in argv and "--campaign" not in argv else []
    return runner.main(argv + extra + ["--db", str(map_path), "--log", str(log_path)], model_factory=factory)


# --- Part 1: what the model reads ------------------------------------------------------------------------

def test_kept_messages_leave_out_chaff_off_path_and_other_roles(con):
    s = inp(con, "gD")
    # d3 system, d4 tool, d3b off the final path, d5 "ok thanks" (confirmation chaff) are not shown
    assert sorted(s.seq_to_export_id.values()) == ["d1", "d2", "d6", "d7"]
    shown = " ".join(w.text for w in s.windows)
    for gone in ("system note", "tool output", "retried question", "ok thanks"):
        assert gone not in shown
    assert [b.split("]")[0] for b in s.windows[0].text.split(si.SEPARATOR)] == [f"[{q}" for q in sorted(s.seq_to_export_id)]
    assert s.header().startswith("Session title: ") and "Dates: " in s.header()
    assert "Session title" not in shown


def test_cap_keeps_head_and_tail_with_the_exact_omitted_count(con):
    text = "a" * si.HEAD + "b" * 1234 + "c" * si.TAIL
    out = si.cap_text(text)
    assert out == "a" * si.HEAD + "[... 1234 characters omitted ...]" + "c" * si.TAIL
    assert si.cap_text("x" * si.MSG_CAP) == "x" * si.MSG_CAP
    s = inp(con, "gD")
    assert s.capped_messages == 1
    assert f"[... {cs.LONG_CHARS - si.HEAD - si.TAIL} characters omitted ...]" in s.windows[0].text


def test_windows_never_split_a_message_and_stay_under_the_limit(con):
    s = inp(con, "c5")
    assert len(s.windows) == 2 and s.needs_merge
    assert all(0 < w.chars <= si.WINDOW_CHARS for w in s.windows)
    seqs = [q for w in s.windows for q in w.seqs]
    assert seqs == sorted(s.seq_to_export_id) and len(seqs) == cs.C5_MESSAGES
    for w in s.windows:
        blocks = w.text.split(si.SEPARATOR)
        assert [int(b[1:b.index("]")]) for b in blocks] == w.seqs
        assert all(len(b) == len(si.render_message(q, "user" if b.split()[1] == "User:" else "assistant",
                                                       "x" * cs.C5_CHARS)) for b, q in zip(blocks, w.seqs))
    # small windows: every message whole, one block too big for any window still gets its own
    blocks = [(i, "x" * n) for i, n in enumerate([5, 5, 5, 30, 5])]
    ws = si.split_windows(blocks, window_chars=12)
    assert [w.seqs for w in ws] == [[0, 1], [2], [3], [4]]
    assert all(w.chars <= 12 for w in ws if len(w.seqs) > 1)


def test_the_same_session_renders_the_same_twice(con):
    for e in ("gD", "c5"):
        a, b = inp(con, e), inp(con, e)
        assert [w.text for w in a.windows] == [w.text for w in b.windows] and a.header() == b.header()


def test_a_session_with_nothing_kept_is_skipped_and_counted(con):
    for e in ("c3", "c4", "gE"):
        assert inp(con, e).empty
    todo, empty = todo_and_empty(con)
    assert sorted(s.session_id for s in empty) == sorted(sid(con, e) for e in ("c3", "c4", "gE"))
    assert sm.estimate(con)["all"]["nothing_to_summarize"] == 3


def test_candidates_leave_out_sessions_with_claudes_own_summary(con):
    ids = sm.candidate_ids(con)
    assert sid(con, "c2") not in ids                       # decision 3: the export summary stands
    assert len(ids) == one(con, "SELECT COUNT(*) FROM sessions") - 1
    assert set(sm.candidate_ids(con, platform="chatgpt")) == {sid(con, e) for e in ("gA", "gB", "gC", "gD", "gE", "gc1")}
    # gc1 is the sample group chat: harvest.db imports it as a session, the old map did not
    assert set(sm.candidate_ids(con, platform="anthropic")) == {sid(con, e) for e in ("c1", "c3", "c4", "c5")}


# --- Part 2: the estimate ---------------------------------------------------------------------------------

def test_estimate_exact_counts_on_a_chosen_set(con):
    ids = [sid(con, e) for e in ("gD", "gE", "c5")]
    n = sm.estimate(con, session_ids=ids)["all"]
    gd, c5 = inp(con, "gD"), inp(con, "c5")

    def joined(s):                     # every rendered block, joined within its window
        blocks = [len(b) for w in s.windows for b in w.text.split(si.SEPARATOR)]
        return sum(blocks) + len(si.SEPARATOR) * (len(blocks) - len(s.windows))

    assert n["sessions"] == 2 and n["by_platform"] == {"anthropic": 1, "chatgpt": 1}
    assert n["nothing_to_summarize"] == 1
    assert n["messages_kept"] == 4 + cs.C5_MESSAGES and n["messages_capped"] == 1
    assert n["input_chars"] == joined(gd) + joined(c5)
    assert n["input_tokens"] == -(-n["input_chars"] // si.CHARS_PER_TOKEN)
    assert (n["windows"], n["merge_sessions"], n["calls"]) == (3, 1, 4)
    assert n["output_tokens_assumed"] == 3 * si.OUT_TOKENS_WINDOW + si.OUT_TOKENS_MERGE
    assert n["prompt_tokens"] > n["input_tokens"]           # the instructions and the merge input on top
    assert n["total_tokens"] == n["prompt_tokens"] + n["output_tokens_assumed"]


def test_estimate_prints_tokens_and_a_cost_line_from_the_price_book(map_path, log_path, capsys):
    # Order 005 changed this test: the cost line now comes from the price book, not --price-in/--price-out.
    # Order 007 changed it again: the estimate also prints new and grown separately, so four cost lines, not two.
    assert run_cli([], map_path, log_path) == 0
    out = capsys.readouterr().out
    assert "Estimate for recipe structured-v1" in out and "nothing was called" in out
    assert "MSG_CAP=2,000" in out and "WINDOW_CHARS=120,000" in out
    assert "Pilot (--sample 20)" in out and "No cost line" not in out
    assert "New sessions:" in out and "Grown sessions:" in out
    assert out.count("cost, rough to calibrated") == 4 and "never checked against the live page" in out
    assert run_cli(["--model", "claude-not-in-the-book"], map_path, log_path) == 0
    out = capsys.readouterr().out
    assert "No cost line" in out and "$" not in out
    assert not log_path.exists()


def test_estimate_calls_nothing_and_writes_nothing(map_path, log_path, monkeypatch):
    def touched(*_a, **_k):
        raise AssertionError("the estimate touched the model")

    monkeypatch.setattr(sm, "summarize_session", touched)
    before = map_path.read_bytes()
    assert run_cli([], map_path, log_path) == 0
    assert run_cli(["--sample", "3"], map_path, log_path) == 0
    assert map_path.read_bytes() == before and not log_path.exists()


# --- Parts 4 and 5: the fake model end to end, validation ------------------------------------------------

RUN_AT = "2026-12-02T22:00:00+00:00"


def run_some(con, model, exports, log_path, **kw):
    todo, empty = todo_and_empty(con, [sid(con, e) for e in exports])
    kw.setdefault("max_sessions", 100)
    kw.setdefault("meter", meter_for(model))
    return sm.run(con, model, sm.ordered(todo), empty, log_path=log_path, run_at=RUN_AT, **kw)


def stored(con, export_id):
    out = read.get_session_summary(sid(con, export_id), conn=con)
    return [s for s in out["summaries"] if s["source"] == "fake-summary-model"]


def msg_ids(topic):
    return topic["message_ids"]


def test_fake_run_stores_summary_with_source_recipe_and_mapped_messages(con, log_path):
    tot = run_some(con, sm.FakeSummaryModel(), ["gD"], log_path)
    assert (tot["done"], tot["failed"], tot["calls"]) == (1, 0, 1)
    [s] = stored(con, "gD")
    assert (s["source"], s["recipe"], s["generated_at"]) == ("fake-summary-model", "structured-v1", RUN_AT)
    row = con.execute("SELECT platform_session_id, platform FROM session_summaries WHERE summary_id = ?",
                      (s["summary_id"],)).fetchone()
    assert row["platform_session_id"] == sid(con, "gD")
    [t] = s["topics"]
    assert msg_ids(t) == ["d1", "d7"]                       # the first and last shown seq, as export ids
    assert sm.FAKE_WORD in t["text"]


def test_interleaved_and_nested_topics_survive(con, log_path):
    # gD's labels are its main-path seqs in harvest.db, 0 1 5 6 (the map counted the off-path retry too: 0 1 6 7)
    def respond(_n, _system, _user):
        return json.dumps({"top_line": "Two unrelated things.", "topics": [
            {"title": "Brakes", "text": f"{sm.FAKE_WORD} caliper.", "messages": [0, 6, 0],
             "subtopics": [{"title": "Torque", "text": "bolts", "messages": [1], "subtopics": []}]},
            {"title": "Tires", "text": "sizes", "messages": [5, 1]}]})

    run_some(con, sm.FakeSummaryModel(respond=respond), ["gD"], log_path)
    [s] = stored(con, "gD")
    brakes, tires = s["topics"]
    assert msg_ids(brakes) == ["d1", "d7"] and msg_ids(tires) == ["d2", "d6"]
    assert [msg_ids(x) for x in brakes["subtopics"]] == [["d2"]]
    assert one(con, "SELECT COUNT(*) FROM summary_topics WHERE summary_id = ?", s["summary_id"]) == 3


def test_multi_window_session_merges_with_the_union_of_messages(con, log_path):
    model = sm.FakeSummaryModel()
    tot = run_some(con, model, ["c5"], log_path)
    assert (tot["done"], tot["calls"]) == (1, 3)            # two windows and a merge
    assert model.prompts[2][0] == sp.MERGE_SYSTEM
    body = model.prompts[2][1].split("\n\n", 1)[1]           # after the title-and-dates header
    assert MARKER not in body and "[0]" not in body            # no message text in a merge
    s = inp(con, "c5")
    w1, w2 = (sm.FakeSummaryModel._window(sp.window_user("", w.text, 1, 1))["topics"] for w in s.windows)
    [summary] = stored(con, "c5")
    assert len(summary["topics"]) == max(len(w1), len(w2))
    for t, topic in enumerate(summary["topics"]):
        want = sorted(set((w1[t]["messages"] if t < len(w1) else []) + (w2[t]["messages"] if t < len(w2) else [])))
        assert msg_ids(topic) == [s.seq_to_export_id[q] for q in want]


def test_a_window_topic_the_merge_left_out_is_kept(con, log_path):
    tot = run_some(con, sm.FakeSummaryModel(merge_drop_last=True), ["c5"], log_path)
    assert tot["done"] == 1
    s = inp(con, "c5")
    parts = [sm.FakeSummaryModel._window(sp.window_user("", w.text, 1, 1))["topics"] for w in s.windows]
    groups = max(len(p) for p in parts)
    holders = [w for w, p in enumerate(parts) if len(p) == groups]   # the windows with a topic in the last group
    dropped = parts[holders[-1]][groups - 1]                          # the fake drops that group's last label
    [summary] = stored(con, "c5")
    merged_groups = groups if len(holders) > 1 else groups - 1
    assert len(summary["topics"]) == merged_groups + 1
    kept = summary["topics"][-1]
    assert kept["title"] == dropped["title"] and msg_ids(kept) == [s.seq_to_export_id[q] for q in dropped["messages"]]
    assert [r["left_out_kept"] for r in log_lines(log_path)] == [1]


@pytest.mark.parametrize("fault", ["bad_json_on", "unshown_number_on", "empty_top_line_on", "too_many_topics_on"])
def test_one_bad_reply_is_retried_with_a_note(con, log_path, fault):
    model = sm.FakeSummaryModel(**{fault: [1]})
    tot = run_some(con, model, ["gD"], log_path)
    assert (tot["done"], tot["calls"]) == (1, 2)
    first, second = model.prompts[0][1], model.prompts[1][1]
    assert second.startswith(first) and "Your previous reply could not be used: " in second
    note = second[len(first):]
    assert MARKER not in note and len(note.strip().splitlines()) == 1


@pytest.mark.parametrize("fault", ["bad_json_on", "unshown_number_on", "empty_top_line_on", "too_many_topics_on"])
def test_two_bad_replies_store_nothing_and_are_logged(con, log_path, fault):
    model = sm.FakeSummaryModel(**{fault: [1, 2]})
    tot = run_some(con, model, ["gD", "gB"], log_path)
    assert (tot["done"], tot["failed"]) == (1, 1)           # gB (smaller) goes first and fails twice; gD is fine
    assert stored(con, "gB") == [] and len(stored(con, "gD")) == 1
    [bad] = [r for r in log_lines(log_path) if r["status"] == "failed"]
    assert bad["session_id"] == sid(con, "gB") and bad["calls"] == 2 and "twice unusable" in bad["reason"]


def test_merge_with_a_label_not_shown_is_retried(con, log_path):
    model = sm.FakeSummaryModel(unshown_number_on=[3])
    tot = run_some(con, model, ["c5"], log_path)
    assert (tot["done"], tot["calls"]) == (1, 4)
    assert "label that was not shown" in model.prompts[3][1]


def test_a_topic_message_from_another_session_fails_that_session_only(con, log_path, monkeypatch):
    real = sm._map_topics

    def wrong(topics, seq_to_export_id):
        if "d1" in seq_to_export_id.values():               # gD's topics point into c2
            return [{"title": "x", "text": "y", "messages": ["c2m1"], "subtopics": []}]
        return real(topics, seq_to_export_id)

    monkeypatch.setattr(sm, "_map_topics", wrong)
    tot = run_some(con, sm.FakeSummaryModel(), ["gB", "gD", "gC"], log_path)
    assert (tot["done"], tot["failed"]) == (2, 1)
    assert stored(con, "gD") == [] and stored(con, "gB") and stored(con, "gC")
    assert one(con, "SELECT COUNT(*) FROM summary_topics t JOIN session_summaries s USING (summary_id) "
                    "WHERE s.platform_session_id = ?", sid(con, "gD")) == 0
    [bad] = [r for r in log_lines(log_path) if r["status"] == "failed"]
    assert "store refused" in bad["reason"]


# --- Part 6: the runner -----------------------------------------------------------------------------------

def test_run_refuses_without_yes_spend_campaign_or_cap(map_path, log_path):
    # Order 005 changed this test: the limit a run needs is now the campaign's dollar cap.
    model = sm.FakeSummaryModel()
    for argv in (["--run"], ["--run", "--max-sessions", "2"], ["--run", "--yes-spend"],
                 ["--run", "--yes-spend", "--sample", "2"], ["--run", "--yes-spend", "--campaign", "x"],
                 ["--run", "--yes-spend", "--cap-usd", "1"], ["--run", "--campaign", "x", "--cap-usd", "1"]):
        with pytest.raises(ConfigError, match="--yes-spend, --campaign NAME and --cap-usd"):
            run_cli(argv, map_path, log_path, model, spend_flags=False)
    assert model.calls == 0 and not log_path.exists()


def test_max_sessions_and_the_cap_stop_correctly(con, map_path, log_path, capsys):
    # Order 005 changed this test: --budget-tokens is gone; the cap stops a run before a call that could pass it.
    model = sm.FakeSummaryModel()
    assert run_cli(["--run", "--yes-spend", "--max-sessions", "2"], map_path, log_path, model) == 0
    assert ours(con) == 2 and "Stopped by max-sessions" in capsys.readouterr().out
    model = sm.FakeSummaryModel()
    assert run_cli(["--run", "--yes-spend", "--campaign", "tiny", "--cap-usd", "0.01"], map_path, log_path, model) == 0
    assert ours(con) == 2 and model.calls == 0 and "Stopped by cap-usd" in capsys.readouterr().out


def test_a_second_run_does_nothing(con, map_path, log_path, capsys):
    argv = ["--run", "--yes-spend", "--max-sessions", "100"]
    assert run_cli(argv, map_path, log_path, sm.FakeSummaryModel()) == 0
    done = ours(con)
    assert done == 7                                          # gA gB gC gD gc1 c1 c5; c3 c4 gE have nothing
    model = sm.FakeSummaryModel()
    assert run_cli(argv, map_path, log_path, model) == 0
    assert model.calls == 0 and ours(con) == done
    assert "Run: 0 session(s) chosen" in capsys.readouterr().out


def test_a_crash_keeps_what_was_stored_and_a_rerun_finishes(con, map_path, log_path):
    argv = ["--run", "--yes-spend", "--max-sessions", "100"]
    with pytest.raises(sm.ModelCallError, match="RuntimeError"):
        run_cli(argv, map_path, log_path, sm.FakeSummaryModel(raise_on=3))
    assert ours(con) == 2                                     # the three smallest take one call each
    statuses = [r["status"] for r in log_lines(log_path) if r["status"] != "skipped"]
    assert statuses == ["ok", "ok", "failed"]
    assert run_cli(argv, map_path, log_path, sm.FakeSummaryModel()) == 0
    assert ours(con) == 7                                     # the map had 6: plus the group chat gc1


def test_sample_is_deterministic_and_spread_across_sizes(con, map_path, log_path, capsys):
    todo, _ = todo_and_empty(con)
    a, b = sm.sample(todo, 3), sm.sample(list(reversed(todo)), 3)
    assert [s.session_id for s in a] == [s.session_id for s in b]
    by_size = sm.by_size(todo)
    assert a[0].session_id == by_size[0].session_id and a[-1].session_id == by_size[-1].session_id
    assert len(sm.sample(todo, 1)) == 1 and len(sm.sample(todo, 50)) == len(todo)
    run_cli(["--dry-run", "--sample", "3"], map_path, log_path)
    first = capsys.readouterr().out
    run_cli(["--dry-run", "--sample", "3"], map_path, log_path)
    assert capsys.readouterr().out == first
    model = sm.FakeSummaryModel()
    # Order 005 changed this line: a sample on a run needs a name, so it is locked.
    run_cli(["--run", "--yes-spend", "--sample", "3", "--sample-name", "s3", "--max-sessions", "10"], map_path,
            log_path, model)
    assert {r[0] for r in con.execute("SELECT platform_session_id FROM session_summaries WHERE recipe = ?",
                                      (sm.RECIPE,))} \
        == {s.session_id for s in a}


def test_dry_run_calls_nothing_and_checks_every_prompt(map_path, log_path, capsys):
    before = map_path.read_bytes()
    assert run_cli(["--dry-run"], map_path, log_path) == 0
    out = capsys.readouterr().out
    assert "Dry run (free: nothing was called)" in out and "Every prompt built" in out
    assert map_path.read_bytes() == before and not log_path.exists()


def test_dry_run_counts(con):
    todo, _ = todo_and_empty(con)
    d = sm.dry_run(todo)
    assert (d["sessions"], d["windows"], d["merge_sessions"], d["calls"]) == (7, 8, 1, 9)   # the map had (6, 7, 1, 8): plus gc1
    assert d["ok"] and d["largest_window_chars"] <= si.WINDOW_CHARS


def test_harvest_db_is_opened_for_writing_only_on_run(map_path, log_path, monkeypatch):
    """Order 017: the estimate and the dry run open harvest.db read-only; only --run opens it for writing."""
    modes = []
    real_ro, real_rw = runner.read.connect_ro, runner.db.connect

    def ro(*a, **kw):
        modes.append("ro")
        return real_ro(*a, **kw)

    def rw(*a, **kw):
        modes.append("rw")
        return real_rw(*a, **kw)

    monkeypatch.setattr(runner.read, "connect_ro", ro)
    monkeypatch.setattr(runner.db, "connect", rw)
    run_cli([], map_path, log_path)
    run_cli(["--dry-run"], map_path, log_path)
    run_cli(["--run", "--yes-spend", "--max-sessions", "1"], map_path, log_path, sm.FakeSummaryModel())
    assert modes == ["ro", "ro", "rw"]
    c = real_ro(map_path)
    with pytest.raises(Exception, match="readonly"):
        c.execute("DELETE FROM sessions")
    c.close()


def test_screen_and_log_hold_no_chat_text(map_path, log_path, capsys):
    run_cli([], map_path, log_path)
    run_cli(["--dry-run"], map_path, log_path)
    run_cli(["--run", "--yes-spend", "--max-sessions", "100"], map_path, log_path, sm.FakeSummaryModel())
    run_cli(["--run", "--yes-spend", "--max-sessions", "100"], map_path, log_path,
            sm.FakeSummaryModel(bad_json_on=[1, 2]))
    out = capsys.readouterr()
    text = out.out + out.err + log_path.read_text(encoding="utf-8")
    assert MARKER not in text and sm.FAKE_WORD not in text and "Fake summary" not in text
    recs = log_lines(log_path)
    assert {r["status"] for r in recs} == {"ok", "skipped"}
    assert {"at", "recipe", "model", "session_id", "status", "windows", "calls", "input_tokens",
            "output_tokens", "reason"} <= set(recs[-1])


def test_bad_flags_are_readable_errors(map_path, log_path, tmp_path):
    with pytest.raises(ConfigError, match="Anthropic models only"):
        runner.main(["--run", "--yes-spend", "--max-sessions", "1", "--model", "gpt-mini", "--db", str(map_path)]
                    + SPEND_FLAGS)                           # order 005: the spend flags added
    with pytest.raises(ConfigError, match="No harvest.db"):
        runner.main(["--db", str(tmp_path / "no-such" / "harvest.db")])
    with pytest.raises(SystemExit):
        runner.main(["--price-in", "1"])


def test_session_ids_file_limits_the_choice(con, map_path, log_path, tmp_path):
    f = tmp_path / "ids.txt"
    f.write_text(f"{sid(con, 'gD')}\n\n{sid(con, 'c2')}\n", encoding="utf-8")
    model = sm.FakeSummaryModel()
    run_cli(["--run", "--yes-spend", "--max-sessions", "10", "--session-ids", str(f)], map_path, log_path, model)
    assert ours(con) == 1 and stored(con, "gD")             # c2 keeps its export summary only


# --- The adapter ------------------------------------------------------------------------------------------

def test_no_key_is_a_clear_error_without_a_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert not config.ENV_FILE.exists()
    with pytest.raises(ConfigError, match="ANTHROPIC_API_KEY is not set") as e:
        sm.AnthropicSummaryModel()
    assert "sk-" not in str(e.value)


# Built from parts so the repo key scan (tests/test_edge_cases.py) never sees a key-shaped string here.
FAKE_KEY = "-".join(["sk", "ant", "test", "0000", "NOT", "A", "REAL", "KEY", "ZZ9"])


class FailingMessages:
    def create(self, **_kw):
        raise RuntimeError(f"rejected key {FAKE_KEY}")


class FailingClient:
    messages = FailingMessages()


def test_a_key_never_shows_in_output_log_or_errors(map_path, log_path, monkeypatch, capsys):
    pytest.importorskip("anthropic")
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    # Order 005 added this line: a run needs a freshly checked price before it calls anything.
    spend.add_price(spend.connect(), config.MODELS["haiku"], 1, 5, spend.today_utc().isoformat(), "test page")
    model = sm.AnthropicSummaryModel("haiku")
    assert model.model_id == config.MODELS["haiku"]
    assert FAKE_KEY not in repr(model) and FAKE_KEY not in str(vars(model).get("model_id"))
    model._client = FailingClient()                          # no network: the call raises with the key in it
    with pytest.raises(sm.ModelCallError) as e:
        run_cli(["--run", "--yes-spend", "--max-sessions", "1"], map_path, log_path, model)
    out = capsys.readouterr()
    assert FAKE_KEY not in str(e.value) and "RuntimeError" in str(e.value)
    assert FAKE_KEY not in out.out + out.err + log_path.read_text(encoding="utf-8")


def test_model_names(monkeypatch):
    assert sm.resolve_model("haiku") == config.MODELS["haiku"]
    assert sm.resolve_model("sonnet") == config.MODELS["sonnet"]
    assert sm.resolve_model("claude-some-new-model") == "claude-some-new-model"
    with pytest.raises(ConfigError):
        sm.resolve_model("gpt-mini")


def test_importing_the_summarizer_does_not_import_anthropic():
    code = "import sys; import harvest_db.summarize, scripts.summarize_sessions; print('anthropic' in sys.modules)"
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=str(config.ROOT))
    assert r.returncode == 0 and r.stdout.strip() == "False"


# --- Part 7: it joins the existing search ----------------------------------------------------------------

def test_new_summaries_join_coverage_get_and_search(con, map_path, log_path):
    run_cli(["--run", "--yes-spend", "--max-sessions", "100"], map_path, log_path, sm.FakeSummaryModel())
    # c2 keeps Claude's own summary; a model summary of it can sit beside it as another source
    model = sm.FakeSummaryModel()
    sm.summarize_session(con, model, inp(con, "c2"), RUN_AT, meter_for(model))
    got = read.get_session_summary(sid(con, "c2"), conn=con)
    assert sorted(s["source"] for s in got["summaries"]) == ["claude-export", "fake-summary-model"]
    assert sm.FAKE_WORD not in cs.CLAUDE_SUMMARY
    cov = summaries.coverage(con)["platforms"]
    assert cov["claude"]["by_source"]["fake-summary-model"] == 3                     # c1 c2 c5
    assert cov["chatgpt"]["by_source"]["fake-summary-model"] == 5                    # the map had 4: plus group chat gc1
    con.commit()
    from harvest_db import embed, search
    assert embed.main(["--db", str(map_path)]) == 0
    hits = search.search(con, db.load_recipe(), sm.FAKE_WORD, n=50, mode="keyword")
    assert hits and all(h["matched_summary"] for h in hits)
