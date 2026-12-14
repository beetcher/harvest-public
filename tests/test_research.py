"""Order 028: research across the whole library, on a made-up library with a scripted model. No paid call anywhere.

Done when (the order): each depth shows an estimate and calls nothing without approval; a run with a cap stops before
passing it and resumes without repeating paid calls; every item's ids exist; items say who said it.
"""

import hashlib
import json
import re
import types
from decimal import Decimal

import pytest

import config
from harness import research as R
from harvest_db import read, spend
from tests.test_mcp_library import call as call_tool
from tests.test_mcp_library import (
    lib,  # noqa: F401  (the fixture: a made-up library with a summary and vectors)
)

HAIKU = config.MODELS["haiku"]
Q = "wombat feeder and quokka garden ideas"


class Scripted:
    """A scripted model. Reading chats: names the first message by Todd and the first by the assistant in every chat
    of the batch, plus one line that names a message not in the batch (it must be dropped). Reading summaries: picks
    every session in the batch. Joining (order 032): joins the items that carry the very same name, plus a group of one
    and a group of numbers not in the list (both must be dropped). Counts its calls."""

    def __init__(self):
        self.sent = []
        self.messages = types.SimpleNamespace(create=self.create)

    def create(self, **kw):
        self.sent.append(kw)
        system, user = kw["system"], kw["messages"][0]["content"]
        lines = []
        if "choosing which" in system:
            for sid in re.findall(r"(?m)^== Session id ([^ |]+)", user):
                lines.append(json.dumps({"session_id": sid, "why": "scripted"}))
        elif "joining the same idea" in system:
            groups = {}
            for n, name in re.findall(r"(?m)^#(\d+) \| [^|]* \| [^|]* \| ([^|]+) \|", user):
                groups.setdefault(name.strip(), []).append(int(n))
            for name, nums in groups.items():
                if len(nums) > 1:
                    lines.append(json.dumps({"same": nums, "what": f"one {name}"}))
            lines.append(json.dumps({"same": [1], "what": "a group of one"}))
            lines.append(json.dumps({"same": [9998, 9999], "what": "not in the list"}))
        else:
            for block in re.split(r"(?m)^(?=== Chat: )", user):
                m = re.match(r"== Chat: .*?\| session id ([^ |]+) \|", block)
                if not m:
                    continue
                for who in ("Todd", "Assistant"):
                    hit = re.search(r"(?m)^\[M:([^\]]+)\] " + who + r"[^\n]*:\n(.+)", block)
                    if hit:
                        lines.append(json.dumps({"what": f"an idea by {who}", "session_id": m.group(1),
                                                 "message_id": hit.group(1), "quote": " ".join(hit.group(2).split()[:6])}))
            lines.append(json.dumps({"what": "made up", "session_id": "no-such", "message_id": "nope", "quote": "x"}))
        return types.SimpleNamespace(content=[types.SimpleNamespace(type="text", text="\n".join(lines) or "NONE")],
                                     stop_reason="end_turn",
                                     usage=types.SimpleNamespace(input_tokens=500, output_tokens=50))


class Refuses:
    """A model that must never be called."""

    def __init__(self):
        self.messages = types.SimpleNamespace(create=self.create)

    def create(self, **kw):
        raise AssertionError("a model was called")


@pytest.fixture
def both(lib, tmp_path):  # noqa: F811
    con = spend.connect(tmp_path / "research-spend.db")
    conn = read.connect_ro()
    yield con, conn
    con.close()
    conn.close()


def _start(con, conn, depth, cap, question=Q, n=5):
    est = R.estimates(con, conn, question, HAIKU, n)
    d = next(x for x in est["depths"] if x["depth"] == depth)
    rid = R.new_run(con, question=est["question"], depth=depth, model=HAIKU, plan=d["plan"],
                    estimate={k: v for k, v in d.items() if k != "plan"}, meaning_n=d.get("meaning_n"))
    if cap is not None:
        R.approve(con, rid, cap)
    return rid


def _usd(micro: int) -> str:
    return str(Decimal(micro) / Decimal(1_000_000))


def _paid_calls(con, rid) -> int:
    return con.execute("SELECT COUNT(*) FROM page_calls WHERE page_run = ?", (rid,)).fetchone()[0]


# --- each depth shows an estimate and calls nothing without approval --------------------------------------------------

def test_every_depth_shows_an_estimate_and_what_it_can_miss_and_calls_nothing(both):
    con, conn = both
    est = R.estimates(con, conn, Q, HAIKU, 3)
    assert [d["depth"] for d in est["depths"]] == ["meaning", "summaries", "every"]
    for d in est["depths"]:
        e = d["estimate"]
        assert d["misses"] and d["label"]
        assert e["most_microusd"] >= e["about_microusd"] >= 0
        assert set(e) >= {"calls", "about_usd", "most_usd"}
    meaning, summ, every = est["depths"]
    assert len(meaning["plan"]) == 3 and meaning["estimate"]["calls"] >= 1
    assert summ["plan"] == ["conv-1"] and summ["estimate"]["calls"] == 1 and summ["then"]["chats"] == 1
    assert "1 of" in summ["misses"] and summ["then_note"]
    assert set(every["plan"]) >= set(meaning["plan"]) and every["estimate"]["calls"] >= 1
    assert con.execute("SELECT COUNT(*) FROM page_calls").fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM research_batches").fetchone()[0] == 0


def test_nothing_reads_without_a_yes_and_a_typed_cap(both):
    con, conn = both
    for bad in (None, "", "   ", "0", "-1", "abc", "$0.00"):
        with pytest.raises(R.ResearchError):
            R.to_cap(bad)
    assert R.to_cap("$2.50") == 2_500_000
    rid = _start(con, conn, "every", None)
    assert R.state(con, rid)["status"] == "new" and R.state(con, rid)["cap_usd"] is None
    with pytest.raises(R.ResearchError):
        R.go(con, conn, rid, Refuses(), "anthropic")
    with pytest.raises(R.ResearchError):
        R.approve(con, rid, "")          # no default cap
    assert _paid_calls(con, rid) == 0


def test_a_model_with_no_price_is_refused_before_any_call(both):
    con, conn = both
    with pytest.raises(R.ResearchError, match="no price"):
        R.estimates(con, conn, Q, "no-such-model", 3)


# --- every item is located, its ids exist, and it says who said it ---------------------------------------------------

def test_every_chat_run_locates_each_item_and_labels_who_said_it(both):
    con, conn = both
    rid = _start(con, conn, "every", "5")
    client = Scripted()
    st = R.go(con, conn, rid, client, "anthropic")
    assert st["status"] == "finished" and st["not_read"] == [] and st["chats_read"] == st["chats_total"]
    assert st["calls"] == len(client.sent) == _paid_calls(con, rid)
    assert st["items"] and {x["said_by"] for x in st["items"]} == {"Todd", "Assistant"}
    assert st["said_by"]["Todd"] + st["said_by"]["Assistant"] == len(st["items"])
    for x in st["items"]:
        s = read.session(conn, x["session_id"])
        assert s is not None, x
        row = conn.execute("SELECT role FROM messages WHERE session_key = ? AND platform_message_id = ?",
                           (s["session_key"], x["message_id"])).fetchone()
        assert row is not None, x
        assert x["said_by"] == {"user": "Todd", "assistant": "Assistant"}[row["role"]]
        assert x["platform"] and x["date"] and x["title"] and x["quote"] and x["quote_checked"]
    assert all(x["session_id"] != "no-such" for x in st["items"])
    assert any("not kept" in n for n in st["notes"])          # the made-up line was dropped and said so
    assert all(len(kw["system"]) + len(kw["messages"][0]["content"]) <= R.BATCH_CHARS for kw in client.sent)


def test_the_chats_are_never_changed(both, lib):  # noqa: F811
    con, conn = both
    before = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(lib.glob("*.db"))}
    R.go(con, conn, _start(con, conn, "every", "5"), Scripted(), "anthropic")
    after = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(lib.glob("*.db"))}
    assert before == after


# --- a cap stops it before passing; going on repeats no paid call -------------------------------------------------

def test_a_cap_stops_before_passing_it_and_going_on_pays_for_nothing_twice(both, monkeypatch):
    con, conn = both
    monkeypatch.setattr(R, "BATCH_CHARS", len(R.system_prompt("read")) + 2500)   # many small batches
    rid = _start(con, conn, "every", "5")
    plan = R.state(con, rid)["read_plan"]
    batches = list(R.read_batches(conn, Q, plan))
    assert len(batches) >= 3
    first = R.worst_call(con, HAIKU, batches[0])
    rid = _start(con, conn, "every", _usd(first))     # room for the first call at its worst, not a second
    client = Scripted()
    st = R.go(con, conn, rid, client, "anthropic")
    assert st["status"] == "stopped" and st["stop"]["by"] == "cap" and "was not made" in st["stop"]["why"]
    assert len(client.sent) == 1 and st["spent_microusd"] <= st["cap_microusd"]
    assert st["not_read"] and st["chats_read"] < st["chats_total"] and st["items"]
    kept = len(st["items"])

    with pytest.raises(R.ResearchError):
        R.approve(con, rid, _usd(st["spent_microusd"]))        # the cap covers the whole run
    R.approve(con, rid, "5")
    left = R.remaining(con, conn, rid)
    assert left["step"] == "read" and set(left["left"]) == set(st["not_read"])
    st = R.go(con, conn, rid, client, "anthropic")
    assert st["status"] == "finished" and st["not_read"] == []
    joins = sum("joining the same idea" in kw["system"] for kw in client.sent)    # order 032: one joining call
    assert joins == 1 and len(client.sent) == len(batches) + joins == st["calls"] == _paid_calls(con, rid)
    assert len({kw["messages"][0]["content"] for kw in client.sent}) == len(client.sent)
    assert len(st["items"]) > kept
    paid = con.execute("SELECT COALESCE(SUM(cost_microusd), 0) FROM page_calls WHERE page_run = ?", (rid,)).fetchone()[0]
    assert paid == st["spent_microusd"]


def test_stop_keeps_what_was_found(both, monkeypatch):
    con, conn = both
    monkeypatch.setattr(R, "BATCH_CHARS", len(R.system_prompt("read")) + 2500)
    rid = _start(con, conn, "every", "5")
    client = Scripted()
    st = R.go(con, conn, rid, client, "anthropic", should_stop=lambda: len(client.sent) >= 1)
    assert st["status"] == "stopped" and st["stop"]["by"] == "you" and len(client.sent) == 1 and st["items"]


def test_the_same_material_is_not_paid_for_again_in_a_new_run(both):
    con, conn = both
    client = Scripted()
    R.go(con, conn, _start(con, conn, "every", "5"), client, "anthropic")
    n = len(client.sent)
    rid2 = _start(con, conn, "every", "5")
    progress = []
    st = R.go(con, conn, rid2, Refuses(), "anthropic", on_progress=progress.append)
    assert st["status"] == "finished" and st["calls"] == 0 and st["reused"] == n and st["spent_microusd"] == 0
    assert st["items"] and all(p["kind"] == "stored, no cost" for p in progress)


def test_meaning_depth_reads_only_its_picks(both):
    con, conn = both
    rid = _start(con, conn, "meaning", "5", n=2)
    st = R.go(con, conn, rid, Scripted(), "anthropic")
    assert st["status"] == "finished" and st["chats_total"] == 2
    assert {x["session_id"] for x in st["items"]} <= set(st["read_plan"])


# --- the summaries depth: the summaries first, then a second yes for the chats they point at -----------------------

def test_summaries_then_the_chats_they_point_at_each_with_its_own_yes(both):
    con, conn = both
    rid = _start(con, conn, "summaries", "5")
    client = Scripted()
    st = R.go(con, conn, rid, client, "anthropic")
    assert st["status"] == "waiting" and [p["session_id"] for p in st["picked"]] == ["conv-1"]
    assert len(client.sent) == 1 and "choosing which" in client.sent[0]["system"]
    with pytest.raises(R.ResearchError):
        R.go(con, conn, rid, client, "anthropic")         # the chats wait for their own yes
    left = R.remaining(con, conn, rid)
    assert left["step"] == "read" and left["left"] == ["conv-1"] and left["estimate"]["calls"] == 1
    R.approve(con, rid, "5")
    st = R.go(con, conn, rid, client, "anthropic")
    assert st["status"] == "finished" and {x["session_id"] for x in st["items"]} == {"conv-1"}
    assert len(client.sent) == 2


# --- order 032: the same idea found in several chats is one item ----------------------------------------------------

class JoinsNothing(Scripted):
    """Reads like Scripted; its joining call joins nothing (items only alike stay apart)."""

    def create(self, **kw):
        if "joining the same idea" in kw["system"]:
            self.sent.append(kw)
            return types.SimpleNamespace(content=[types.SimpleNamespace(type="text", text="NONE")],
                                         stop_reason="end_turn",
                                         usage=types.SimpleNamespace(input_tokens=300, output_tokens=5))
        return super().create(**kw)


def test_the_same_idea_in_several_chats_is_one_item_with_every_source(both):
    con, conn = both
    rid = _start(con, conn, "every", "5")
    client = Scripted()
    st = R.go(con, conn, rid, client, "anthropic")
    assert st["status"] == "finished" and st["join"] == "done"
    joined = [x for x in st["items"] if x["joined"] > 1]
    assert joined and len(st["items"]) < st["found_before_join"]
    assert sum(len(x["sources"]) for x in st["items"]) == st["found_before_join"]   # no source lost
    for x in joined:
        assert x["what"].startswith("one ") and x["chats"] >= 2 and x["joined"] == len(x["sources"])
        assert {s["said_by"] for s in x["sources"]} == {x["said_by"]}               # his and the assistant's stay apart
        for src in x["sources"]:
            assert src["session_id"] and src["message_id"] and src["platform"] and src["date"] and src["quote"]
    assert {x["said_by"] for x in joined} == {"Todd", "Assistant"}
    assert st["said_by"]["Todd"] + st["said_by"]["Assistant"] + st["said_by"]["Both"] == len(st["items"])
    assert any("more than one place" in n for n in st["notes"])
    assert any("joining reply were not kept" in n for n in st["notes"])            # a group of one; numbers not listed
    purposes = [r[0] for r in con.execute("SELECT purpose FROM page_calls WHERE page_run = ?", (rid,))]
    assert purposes.count("research_join") == 1 and st["calls"] == len(purposes) == len(client.sent)
    from frontend import export
    md = export.to_markdown(R.document(st)).decode()
    assert f"Found ({len(st['items'])})" in md and "found in" in md
    for x in joined:
        for src in x["sources"]:
            assert f"session {src['session_id']} | message {src['message_id']}" in md


def test_items_only_alike_are_not_joined(both):
    con, conn = both
    assert "only alike" in R.system_prompt("join") and "When you are not sure, do not join" in R.system_prompt("join")
    st = R.go(con, conn, _start(con, conn, "every", "5"), JoinsNothing(), "anthropic")
    assert st["join"] == "done" and len(st["items"]) == st["found_before_join"]
    assert all(x["joined"] == 1 and len(x["sources"]) == 1 for x in st["items"])
    assert any("none were joined" in n for n in st["notes"])


def test_the_joining_call_is_in_the_estimate(both):
    con, conn = both
    est = R.estimates(con, conn, Q, HAIKU, 1)
    meaning, summ, every = est["depths"]
    assert every["join"]["calls"] == 1 and every["join"]["most_microusd"] > 0 and every["join_note"]
    assert meaning["join"]["calls"] == 0            # one chat: nothing to join
    assert "join" in summ and summ["join_note"]
    assert con.execute("SELECT COUNT(*) FROM page_calls").fetchone()[0] == 0


def test_a_cap_that_cannot_cover_the_join_shows_the_items_unjoined_and_says_so(both, monkeypatch):
    con, conn = both
    monkeypatch.setattr(R, "JOIN_REPLY_MAX_TOKENS", 100_000_000)       # a joining call no small cap can cover
    rid = _start(con, conn, "every", None)
    plan = R.state(con, rid)["read_plan"]
    cap = sum(R.worst_call(con, HAIKU, b) for b in R.read_batches(conn, Q, plan))
    R.approve(con, rid, _usd(cap))
    client = Scripted()
    st = R.go(con, conn, rid, client, "anthropic")
    assert st["status"] == "stopped" and st["stop"]["by"] == "cap" and st["stop"]["step"] == "join"
    assert "shown unjoined" in st["stop"]["why"] and any("shown unjoined" in n for n in st["notes"])
    assert st["step"] == "join" and st["join"] == "not yet" and st["not_read"] == []
    assert all(x["joined"] == 1 for x in st["items"]) and len(st["items"]) == st["found_before_join"]
    assert not any("joining the same idea" in kw["system"] for kw in client.sent)
    n = len(client.sent)
    left = R.remaining(con, conn, rid)
    assert left["step"] == "join" and left["estimate"]["calls"] == 1
    monkeypatch.setattr(R, "JOIN_REPLY_MAX_TOKENS", 4000)
    R.approve(con, rid, "5")
    st = R.go(con, conn, rid, client, "anthropic")
    assert st["status"] == "finished" and st["join"] == "done" and len(client.sent) == n + 1   # no chat read twice
    assert "joining the same idea" in client.sent[-1]["system"]
    assert len(st["items"]) < st["found_before_join"]


def test_join_batches_number_every_item_once():
    items = [{"session_id": f"s{i % 3}", "message_id": f"m{i}", "what": f"thing {i}", "said_by": "Todd",
              "title": "T", "quote": "q " * 200} for i in range(40)]
    bs = list(R.join_batches(Q, items, limit=2000))
    assert len(bs) > 1
    nums = [k for b in bs for k in b.keys]
    assert nums == list(range(1, 41))
    assert all(len(b.user) <= 2000 + len(R.opening(Q)) + 400 for b in bs)
    good, bad = R.check_groups([{"same": [1, 2, 2]}, {"same": ["#2", 3]}, {"same": "x"}], bs[0])
    assert [g["keys"] for g in good] == [[list(R.item_key(items[0])), list(R.item_key(items[1]))]]
    assert len(bad) == 2                                      # 2 already used leaves one; no list


def test_page_goes_on_to_the_joining_call_alone(desk, monkeypatch):
    monkeypatch.setattr(R, "JOIN_REPLY_MAX_TOKENS", 100_000_000)
    ids = set(config.MODELS.values())
    v, _ = desk.estimate("s1", {"question": Q, "model": HAIKU}, HAIKU, ids)
    every = next(d for d in v["depths"] if d["depth"] == "every")
    assert every["join"]["calls"] == 1
    st, _ = desk.start("s1", {"token": v["token"], "depth": "every",
                              "cap_usd": _usd(every["estimate"]["most_microusd"] * 2), "approve": True})
    assert st["status"] == "stopped" and st["step"] == "join"
    g, code = desk.go_on("s1", st["run_id"], {})
    assert code == 200 and g["step"] == "join" and "joining" in g["what"] and g["estimate"]["calls"] == 1
    monkeypatch.setattr(R, "JOIN_REPLY_MAX_TOKENS", 4000)
    st2, code = desk.go_on("s1", st["run_id"], {"token": g["token"], "approve": True, "cap_usd": "5"})
    assert code == 200 and st2["status"] == "finished" and st2["join"] == "done"


# --- Haiku stays under 100,000 tokens a call -----------------------------------------------------------------------

def test_each_haiku_call_stays_under_100000_tokens_even_at_the_worst_case():
    for step in ("read", "pick"):
        assert spend.worst_prompt_tokens(R.BATCH_CHARS) < 100_000
        assert R.room(Q, step) + len(R.system_prompt(step)) + len(R.opening(Q)) <= R.BATCH_CHARS


def test_a_long_chat_is_split_into_batches_that_each_fit(both):
    _con, conn = both
    space = 1500
    plan = [r["session_id"] for r in read.research_sizes(conn) if r["messages"]]
    bs = list(R.read_batches(conn, Q, plan, limit=space))
    assert len(bs) > 1
    assert all(b.chars <= space + 2 or len(b.blocks) <= 2 for b in bs)
    seen = [sid for b in bs for sid in b.complete]
    assert sorted(seen) == sorted(set(seen)) and set(seen) == set(plan)


# --- write the list out -------------------------------------------------------------------------------------------

def test_the_list_writes_out_with_who_said_each_item(both):
    from frontend import export
    con, conn = both
    rid = _start(con, conn, "every", "5")
    st = R.go(con, conn, rid, Scripted(), "anthropic")
    md = export.to_markdown(R.document(st)).decode()
    assert Q in md and f"Found ({len(st['items'])})" in md
    assert "said by Todd" in md and "said by Assistant" in md
    x = st["items"][0]
    assert f"session {x['session_id']}" in md and f"message {x['message_id']}" in md


# --- the MCP tools the loop needs: read-only and free ---------------------------------------------------------------

def test_research_tools_read_the_library_whole_json(lib):  # noqa: F811
    from mcp_server import server as srv
    before = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(lib.glob("*.db"))}
    al = call_tool(srv.list_all_sessions, 1, 2)
    assert al["sessions_total"] >= 3 and al["parts"] >= 2 and len(al["sessions"]) == 2 and al["more"]
    assert "error" in call_tool(srv.list_all_sessions, 99, 40)
    rk = call_tool(srv.rank_sessions_by_meaning, "wombat feeder paint", 10)
    assert rk["results"][0]["session_id"] == "gap-1"
    words = call_tool(srv.read_session_words, "gap-1", 1, 4000)
    text = json.dumps(words)
    assert "Todd" in text and "Assistant" in text and "g1" in text
    su = call_tool(srv.list_summaries, 1, 4000)
    assert "conv-1" in json.dumps(su)
    for out in (al, rk, words, su):
        assert len(json.dumps(out, ensure_ascii=False)) <= config.TOOL_RESULT_MAX_CHARS
    after = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(lib.glob("*.db"))}
    assert before == after


# --- the page's side, without Flask -------------------------------------------------------------------------------

@pytest.fixture
def desk(lib, tmp_path):  # noqa: F811
    from frontend import research_page
    store = tmp_path / "desk-spend.db"
    client = Scripted()
    d = research_page.Desk(lambda provider: client, connect_store=lambda: spend.connect(store), in_thread=False)
    d.client = client
    return d


def test_page_two_steps_and_no_default_cap(desk, tmp_path):
    ids = set(config.MODELS.values())
    v, code = desk.estimate("s1", {"question": Q, "meaning_n": 3, "model": HAIKU}, HAIKU, ids)
    assert code == 200 and v["needs_approval"] and v["token"] and len(v["depths"]) == 3
    assert all("plan" not in d and d["estimate"]["most_usd"] for d in v["depths"])
    assert desk.client.sent == []
    v2, code = desk.start("s1", {"token": v["token"], "depth": "every", "cap_usd": "", "approve": True})
    assert code == 400 and "no default" in v2["error"].lower() and desk.client.sent == []
    v2, code = desk.start("s1", {"token": "wrong", "depth": "every", "cap_usd": "1", "approve": True})
    assert code == 409
    st, code = desk.start("s1", {"token": v["token"], "depth": "every", "cap_usd": "1", "approve": True})
    assert code == 200 and st["status"] == "finished" and st["items"] and desk.client.sent
    assert desk.start("s1", {"token": v["token"], "depth": "every", "cap_usd": "1", "approve": True})[1] == 409
    assert desk.runs()["runs"][0]["run_id"] == st["run_id"]
    from frontend import export
    w, code = desk.write(st["run_id"], ["fmt_md", "dest_downloads"],
                         lambda doc, t: export.write(doc, t, downloads=lambda: tmp_path))
    assert code == 200 and len(w["written"]) == 1
    with open(w["written"][0]) as f:
        assert "said by" in f.read()
    assert desk.write(st["run_id"], ["fmt_md"], lambda doc, t: [])[1] == 400


def test_page_go_on_asks_again_with_what_is_left(desk, monkeypatch):
    monkeypatch.setattr(R, "BATCH_CHARS", len(R.system_prompt("read")) + 2500)
    ids = set(config.MODELS.values())
    v, _ = desk.estimate("s1", {"question": Q, "model": HAIKU}, HAIKU, ids)
    every = next(d for d in v["depths"] if d["depth"] == "every")
    st, _ = desk.start("s1", {"token": v["token"], "depth": "every",
                              "cap_usd": _usd(every["estimate"]["most_microusd"] // every["estimate"]["calls"]),
                              "approve": True})
    assert st["status"] == "stopped" and st["not_read"]
    n = len(desk.client.sent)
    g, code = desk.go_on("s1", st["run_id"], {})
    assert code == 200 and g["needs_approval"] and g["chats"] == len(st["not_read"]) and len(desk.client.sent) == n
    _bad, code = desk.go_on("s1", st["run_id"], {"token": g["token"], "approve": True, "cap_usd": ""})
    assert code == 400
    st2, code = desk.go_on("s1", st["run_id"], {"token": g["token"], "approve": True, "cap_usd": "5"})
    assert code == 200 and st2["status"] == "finished" and st2["calls"] == len(desk.client.sent)


# --- Flask routes and the demo's scripted model (skip where Flask or anthropic is not installed) ---------------------

def test_research_through_the_web_app_with_the_demo_model():
    pytest.importorskip("flask")
    pytest.importorskip("anthropic")
    import time

    from frontend.demo_model import DemoClient
    from frontend.webapp import create_app
    from harness.agent import Harness
    app = create_app(Harness(client=DemoClient(delay=0)))
    c = app.test_client()
    assert b"researchbtn" in c.get("/").data
    v = c.post("/api/research/estimate", json={"question": "garden ideas", "meaning_n": 3}).get_json()
    assert v["needs_approval"] and [d["depth"] for d in v["depths"]] == ["meaning", "summaries", "every"]
    r = c.post("/api/research/start", json={"token": v["token"], "depth": "every", "cap_usd": "", "approve": True})
    assert r.status_code == 400
    st = c.post("/api/research/start", json={"token": v["token"], "depth": "every", "cap_usd": "1",
                                             "approve": True}).get_json()
    for _ in range(100):
        if not st.get("running"):
            break
        time.sleep(0.05)
        st = c.get(f"/api/research/{st['run_id']}").get_json()
    assert st["status"] == "finished" and st["spent_microusd"] <= 1_000_000
    assert c.get("/api/research/runs").get_json()["runs"][0]["run_id"] == st["run_id"]


def test_demo_model_scripts_research_replies():
    pytest.importorskip("anthropic")
    from frontend import demo_model
    reply = demo_model._research([{"role": "user", "content": "Todd's question: wombat ideas\n\n== Chat: W | session "
                                   "id gap-1 | ChatGPT, 2020-01-01 to 2020-01-01\n[M:g1] Todd · 2020-01-01 00:00 UTC:\n"
                                   "A wombat feeder\n\n[M:g2] Assistant · 2020-01-01 00:01 UTC:\nA roof"}],
                                 "You are Harvest's research reader.")
    got = [json.loads(x) for x in reply.splitlines()]
    assert [g["message_id"] for g in got] == ["g1", "g2"]
