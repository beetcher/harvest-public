"""Order 037: a hook at the end of each run that asks whether improvements to skills are identified, writes down what it
finds (which skill, what would change, which run), and changes a skill file only on Todd's yes, with undo.
Scripted models only; skill files in a temp folder; no real model, no network.

The page routes need Flask; where Flask is not installed (the cloud draft) those tests skip and the rest still run."""

import importlib.util
import json
from decimal import Decimal
from types import SimpleNamespace

import pytest

import config
from frontend import answer
from harness import skill_hook as H
from harness import skills
from harvest_db import spend
from tests.test_mcp_library import lib  # noqa: F401  (the fixture: a made-up library, for the research tests)

HAS_FLASK = importlib.util.find_spec("flask") is not None
needs_flask = pytest.mark.skipif(not HAS_FLASK, reason="Flask is not installed here")

HAIKU = config.MODELS["haiku"]
SONNET = config.MODELS["sonnet"]

RECIPES = """---
name: recipes
label: Recipes
match: recipe, cook
---
## Search

Search for recipes.

## Answer

Offer recipes.
"""


class Scripted:
    """Answers every call with the text it is given. Counts its calls."""

    def __init__(self, text="NONE", fail=False):
        self.text, self.fail, self.sent = text, fail, []
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kw):
        self.sent.append(kw)
        if self.fail:
            raise RuntimeError("the model is down")
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=self.text)], stop_reason="end_turn",
                               usage=SimpleNamespace(input_tokens=3000, output_tokens=200))


@pytest.fixture
def folder(tmp_path):
    f = tmp_path / "skills"
    f.mkdir()
    (f / "recipes.md").write_text(RECIPES)
    return f


@pytest.fixture
def con(tmp_path):
    c = spend.connect(tmp_path / "hook-spend.db")
    yield c
    c.close()


def _ask(con, folder, client, **kw):
    args = dict(kind="answer", run="run-1", model=HAIKU, question="a dinner idea with beans",
                result_text="Here is a bean stew.", client=client, provider="anthropic", folder=folder)
    args.update(kw)
    return H.ask(con, **args)


CHANGE = json.dumps({"skill": "recipes", "section": "match", "text": "recipe, cook, dinner, stew",
                     "why": "He asked for a dinner idea and the skill did not pick it up."})
NEW = json.dumps({"skill": "trip-plans", "new": True, "label": "Trip plans", "match": "trip, travel, itinerary",
                  "search": "Search for trips.", "answer": "List the trips.", "why": "A kind of request that repeats."})


# --- part 1: one call at the end, logged, in the spend records -------------------------------------------------------

def test_the_hook_makes_one_call_logged_as_skill_hook_and_keeps_what_it_found(con, folder):
    client = Scripted(CHANGE + "\n" + NEW)
    hk = _ask(con, folder, client)
    assert len(client.sent) == 1 and "tools" not in client.sent[0]
    kw = client.sent[0]
    assert kw["model"] == HAIKU and kw["max_tokens"] == H.REPLY_MAX_TOKENS
    assert "### Skill file: recipes" in kw["system"] and "Offer recipes." in kw["system"]     # it sees the skills
    user = kw["messages"][0]["content"]
    assert "a dinner idea with beans" in user and "bean stew" in user and "What ran:" in user
    rows = con.execute("SELECT page_run, purpose, model, cost_microusd FROM page_calls").fetchall()
    assert [tuple(r)[:3] for r in rows] == [("run-1", "skill_hook", HAIKU)] and rows[0]["cost_microusd"] > 0
    assert hk["asked"] and hk["status"] == "asked" and hk["cost_microusd"] == rows[0]["cost_microusd"]
    assert len(hk["proposals"]) == 2
    change, new = hk["proposals"]
    assert change["skill"] == "recipes" and change["section"] == "match" and not change["is_new"]
    assert change["now"] == "recipe, cook" and change["text"] == "recipe, cook, dinner, stew" and change["why"]
    assert change["status"] == "waiting" and change["from"]["run"] == "run-1" and change["from"]["kind"] == "answer"
    assert change["from"]["question"] == "a dinner idea with beans"
    assert new["is_new"] and new["skill"] == "trip-plans" and "match: trip, travel, itinerary" in new["text"]
    assert (folder / "recipes.md").read_text() == RECIPES          # nothing changes without his yes
    assert not (folder / "trip-plans.md").exists()


def test_none_means_no_proposals_but_the_call_is_still_recorded(con, folder):
    hk = _ask(con, folder, Scripted("NONE"))
    assert hk["asked"] and hk["proposals"] == [] and hk["note"] is None
    assert con.execute("SELECT COUNT(*) FROM skill_hooks").fetchone()[0] == 1


def test_bad_lines_are_dropped_and_said(con, folder):
    lines = ["not json", json.dumps({"skill": "nope", "section": "match", "text": "x"}),
             json.dumps({"skill": "recipes", "section": "title", "text": "x"}),
             json.dumps({"skill": "recipes", "section": "answer", "text": ""}),
             json.dumps({"skill": "Bad Name", "new": True, "match": "x"}),
             json.dumps({"skill": "recipes", "new": True, "match": "x"}),
             json.dumps({"skill": "fresh", "new": True, "match": ""}), CHANGE]
    hk = _ask(con, folder, Scripted("\n".join(lines)))
    assert [p["skill"] for p in hk["proposals"]] == ["recipes"]
    assert "7 lines of the reply were not kept" in hk["note"]


def test_a_failed_call_is_kept_as_an_error_and_never_raises(con, folder):
    hk = _ask(con, folder, Scripted(fail=True))
    assert hk["status"] == "error" and not hk["asked"] and "the model is down" in hk["note"]
    assert con.execute("SELECT COUNT(*) FROM page_calls").fetchone()[0] == 0


def test_under_a_cap_the_call_is_made_only_when_its_worst_case_fits(con, folder):
    client = Scripted(CHANGE)
    hk = _ask(con, folder, client, room=1)
    assert hk["status"] == "skipped" and client.sent == [] and "more than" in hk["note"]
    most = H.worst(con, HAIKU, len(H.system_prompt(folder)) + H.material("answer", "a dinner idea with beans",
                                                                            "Here is a bean stew.")["chars"])
    hk = _ask(con, folder, client, room=most, run="run-2")
    assert hk["status"] == "asked" and len(client.sent) == 1
    assert hk["cost_microusd"] <= most


def test_a_model_with_no_price_is_not_asked_under_a_cap(con, folder):
    client = Scripted(CHANGE)
    hk = _ask(con, folder, client, model="no-such-model", room=10_000_000)
    assert hk["status"] == "skipped" and "no price" in hk["note"] and client.sent == []


# --- cost: in the estimate, with a switch -----------------------------------------------------------------------------

def test_the_estimate_shows_what_the_hook_adds_on_haiku_and_sonnet(con, folder):
    h = H.estimate(con, HAIKU, "a question", folder=folder)
    s = H.estimate(con, SONNET, "a question", folder=folder)
    for e in (h, s):
        assert e["on"] and e["priced"] and e["calls"] == 1 and e["most_microusd"] >= e["about_microusd"] > 0
        assert "asks whether improvements to skills are identified" in e["note"] and "Skills" in e["note"]
    assert s["most_microusd"] > h["most_microusd"]
    off = H.estimate(con, HAIKU, "a question", on=False, folder=folder)
    assert off["on"] is False and "switched off" in off["note"]


def test_the_switch_is_kept_and_the_answer_limit_does_not_drop_it(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    monkeypatch.setattr(H, "DEFAULT_ON", True)
    assert H.enabled(path) is True                       # on until he switches it off (builder's choice, open)
    H.set_enabled(path, False)
    assert H.enabled(path) is False
    answer.set_reply_limit(path, 900)
    assert H.enabled(path) is False and answer.reply_limit(path) == 900
    H.set_enabled(path, True)
    assert H.enabled(path) is True and answer.reply_limit(path) == 900


def test_after_does_nothing_when_switched_off(tmp_path):
    path = tmp_path / "settings.json"
    H.set_enabled(path, False)
    client = Scripted(CHANGE)
    got = H.after(path, lambda: spend.connect(tmp_path / "s.db"), client_for=lambda p: client, model=HAIKU,
                  kind="answer", run="r", question="q", result_text="x")
    assert got is None and client.sent == []


# --- part 2: his own remark ---------------------------------------------------------------------------------------------

def test_his_remark_is_written_down_as_typed_with_no_call(con, folder):
    r = H.remark(con, "  The recipes skill should also look for my smoker notes. ", run="run-1", kind="answer",
                 skill="recipes")
    assert r["text"] == "The recipes skill should also look for my smoker notes." and r["page_run"] == "run-1"
    with pytest.raises(H.SkillError):
        H.remark(con, "   ")
    assert H.listing(con, folder)["remarks"][0]["remark_id"] == r["remark_id"]
    assert con.execute("SELECT COUNT(*) FROM page_calls").fetchone()[0] == 0


# --- part 3: only on his yes; seen and undone ----------------------------------------------------------------------------

def test_approve_changes_the_one_part_and_undo_puts_it_back(con, folder):
    hk = _ask(con, folder, Scripted(CHANGE))
    pid = hk["proposals"][0]["proposal_id"]
    v = H.approve(con, pid, folder)
    assert v["status"] == "approved" and v["change_id"]
    text = (folder / "recipes.md").read_text()
    assert "match: recipe, cook, dinner, stew" in text and "Offer recipes." in text and "Search for recipes." in text
    assert skills.match("a stew for dinner", folder).name == "recipes"        # used from then on
    with pytest.raises(H.SkillError):
        H.approve(con, pid, folder)                                            # once only
    lst = H.listing(con, folder)
    assert lst["changes"][0]["before"] == RECIPES and lst["changes"][0]["after"] == text
    u = H.undo(con, v["change_id"], folder)
    assert u["status"] == "undone" and (folder / "recipes.md").read_text() == RECIPES
    with pytest.raises(H.SkillError):
        H.undo(con, v["change_id"], folder)
    assert H.listing(con, folder)["changes"][0]["undone_at"]


def test_an_answer_section_change_keeps_the_rest(con, folder):
    line = json.dumps({"skill": "recipes", "section": "answer", "text": "Offer recipes, then build one.", "why": "w"})
    hk = _ask(con, folder, Scripted(line))
    H.approve(con, hk["proposals"][0]["proposal_id"], folder)
    sk = skills.get("recipes", folder)
    assert sk.answer.strip() == "Offer recipes, then build one." and sk.search.strip() == "Search for recipes."
    assert sk.match == ["recipe", "cook"]


def test_undo_is_refused_when_the_file_changed_after(con, folder):
    hk = _ask(con, folder, Scripted(CHANGE))
    v = H.approve(con, hk["proposals"][0]["proposal_id"], folder)
    (folder / "recipes.md").write_text((folder / "recipes.md").read_text() + "\nA line by hand.\n")
    with pytest.raises(H.SkillError, match="changed after"):
        H.undo(con, v["change_id"], folder)
    assert "A line by hand." in (folder / "recipes.md").read_text()


def test_a_new_skill_is_added_on_yes_and_taken_away_on_undo(con, folder):
    hk = _ask(con, folder, Scripted(NEW))
    v = H.approve(con, hk["proposals"][0]["proposal_id"], folder)
    assert (folder / "trip-plans.md").exists()
    sk = skills.match("plan my trip to Duluth", folder)
    assert sk is not None and sk.name == "trip-plans" and sk.label == "Trip plans"
    H.undo(con, v["change_id"], folder)
    assert not (folder / "trip-plans.md").exists()


def test_decline_keeps_a_no_and_changes_nothing(con, folder):
    hk = _ask(con, folder, Scripted(CHANGE))
    pid = hk["proposals"][0]["proposal_id"]
    assert H.decline(con, pid, folder)["status"] == "declined"
    assert (folder / "recipes.md").read_text() == RECIPES
    with pytest.raises(H.SkillError):
        H.approve(con, pid, folder)


def test_every_record_is_insert_only(con, folder):
    hk = _ask(con, folder, Scripted(CHANGE))
    for table in ("skill_hooks", "skill_proposals"):
        with pytest.raises(Exception):
            con.execute(f"DELETE FROM {table}")
    assert hk["proposals"]


# --- research: under its cap, in its spent ------------------------------------------------------------------------------

def _research_client(hook_reply):
    from tests.test_research import Scripted as ResearchScripted
    inner = ResearchScripted()
    hook = Scripted(hook_reply)

    def create(**kw):
        if "skill improvement hook" in kw["system"]:
            return hook.messages.create(**kw)
        return inner.messages.create(**kw)

    return SimpleNamespace(messages=SimpleNamespace(create=create), inner=inner, hook=hook)


def _desk(tmp_path, client):
    from frontend import research_page
    store = tmp_path / "desk-spend.db"
    settings = tmp_path / "settings.json"
    H.set_enabled(settings, True)
    return research_page.Desk(lambda provider: client, connect_store=lambda: spend.connect(store), in_thread=False,
                              hook_settings=settings), store


def test_a_finished_research_is_asked_once_under_its_cap(lib, tmp_path):  # noqa: F811
    client = _research_client("NONE")
    desk, store = _desk(tmp_path, client)
    ids = set(config.MODELS.values())
    v, _ = desk.estimate("s1", {"question": "wombat feeder ideas", "meaning_n": 3, "model": HAIKU}, HAIKU, ids)
    assert v["skill_hook"]["on"] and v["skill_hook"]["most_usd"]
    st, code = desk.start("s1", {"token": v["token"], "depth": "every", "cap_usd": "5", "approve": True})
    assert code == 200 and st["status"] == "finished"
    assert len(client.hook.sent) == 1 and st["skill_hook"] and st["skill_hook"][0]["status"] == "asked"
    assert st["spent_microusd"] <= st["cap_microusd"] and st["skill_hook_microusd"] > 0
    view, _ = desk.view(st["run_id"])
    assert len(view["skill_hook"]) == 1 and len(client.hook.sent) == 1       # asked once, not on every look


def test_a_research_whose_cap_has_no_room_left_is_not_asked(lib, tmp_path, monkeypatch):  # noqa: F811
    client = _research_client("NONE")
    desk, store = _desk(tmp_path, client)
    ids = set(config.MODELS.values())
    v, _ = desk.estimate("s1", {"question": "wombat feeder ideas", "meaning_n": 3, "model": HAIKU}, HAIKU, ids)
    every = next(d for d in v["depths"] if d["depth"] == "every")
    cap = every["estimate"]["most_microusd"]
    monkeypatch.setattr(H, "worst", lambda con, model, chars: cap + 1)       # its worst case can't fit
    st, _ = desk.start("s1", {"token": v["token"], "depth": "every", "cap_usd": str(Decimal(cap) / Decimal(1_000_000)),
                              "approve": True})
    assert st["status"] == "finished" and client.hook.sent == []
    assert st["skill_hook"][0]["status"] == "skipped" and st["spent_microusd"] <= st["cap_microusd"]


def test_a_research_with_the_switch_off_is_not_asked(lib, tmp_path):  # noqa: F811
    client = _research_client("NONE")
    desk, _store = _desk(tmp_path, client)
    H.set_enabled(desk.hook_settings, False)
    ids = set(config.MODELS.values())
    v, _ = desk.estimate("s1", {"question": "wombat feeder ideas", "meaning_n": 3, "model": HAIKU}, HAIKU, ids)
    assert v["skill_hook"]["on"] is False
    st, _ = desk.start("s1", {"token": v["token"], "depth": "every", "cap_usd": "5", "approve": True})
    assert st["status"] == "finished" and client.hook.sent == [] and st["skill_hook"] == []


# --- Hard Search: the hook counts toward the chase limit -----------------------------------------------------------------

def test_a_hard_search_limit_counts_its_hook_calls(con):
    from frontend.hardsearch import Chase
    ch = Chase("topic", [], "run-hs", limit_usd=1)
    usage = SimpleNamespace(input_tokens=1000, output_tokens=100)
    a = spend.log_page_call(con, page_run="run-hs", purpose=ch.purpose, model=HAIKU, usage=usage)
    b = spend.log_page_call(con, page_run="run-hs", purpose=ch.hook_purpose, model=HAIKU, usage=usage)
    spend.log_page_call(con, page_run="run-hs", purpose="answer", model=HAIKU, usage=usage)
    assert ch.spent(con) == a + b


# --- the page (needs Flask) ---------------------------------------------------------------------------------------------

class Counting:
    """A DemoClient that counts its calls and answers the hook's call with a scripted proposal."""

    def __init__(self, hook_reply=CHANGE):
        from frontend.demo_model import DemoClient
        self.inner, self.hook_reply, self.hooks, self.n = DemoClient(delay=0), hook_reply, 0, 0
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kw):
        self.n += 1
        if "skill improvement hook" in (kw.get("system") or ""):
            self.hooks += 1
            return SimpleNamespace(content=[SimpleNamespace(type="text", text=self.hook_reply)],
                                   stop_reason="end_turn", usage=SimpleNamespace(input_tokens=3000, output_tokens=100))
        return self.inner.messages.create(**kw)


def _app(client, tmp_path, on=True):
    from frontend.webapp import create_app
    from harness.agent import Harness
    H.set_enabled(tmp_path / "settings.json", on)
    return create_app(Harness(client=client), demo=True, choices_file=tmp_path / "grid-choices.json")


def _ask_page(c, q):
    return [json.loads(x) for x in c.post("/api/ask", json={"question": q}).get_data(as_text=True).splitlines()
            if x.strip()]


@needs_flask
def test_a_search_is_asked_after_its_answer_and_the_idea_can_be_approved_and_undone(tmp_path, monkeypatch, folder):
    monkeypatch.setattr(config, "SPEND_STORE", tmp_path / "spend.db")
    monkeypatch.setattr(skills, "SKILLS_DIR", folder)
    client = Counting()
    c = _app(client, tmp_path).test_client()
    msgs = _ask_page(c, "bus idea")
    result = next(m for m in msgs if m["type"] == "result")
    hooks = [m for m in msgs if m["type"] == "skill_hook"]
    assert client.hooks == 1 and len(hooks) == 1 and hooks[0]["run"] == result["run"]
    assert [m["type"] for m in msgs].index("answer") < [m["type"] for m in msgs].index("skill_hook")
    prop = hooks[0]["proposals"][0]
    assert prop["status"] == "waiting" and prop["from"]["run"] == result["run"]
    lst = c.get("/api/skills").get_json()
    assert lst["on"] is True and lst["proposals"][0]["proposal_id"] == prop["proposal_id"]
    v = c.post(f"/api/skills/proposal/{prop['proposal_id']}/approve").get_json()
    assert v["status"] == "approved" and "dinner, stew" in (folder / "recipes.md").read_text()
    u = c.post(f"/api/skills/change/{v['change_id']}/undo").get_json()
    assert u["status"] == "undone" and (folder / "recipes.md").read_text() == RECIPES
    r = c.post("/api/skills/remark", json={"text": "Look at my smoker notes too.", "run": result["run"]})
    assert r.status_code == 200 and c.get("/api/skills").get_json()["remarks"][0]["text"].startswith("Look")
    assert c.post("/api/skills/remark", json={"text": " "}).status_code == 400


@needs_flask
def test_the_switch_off_makes_no_hook_call(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "SPEND_STORE", tmp_path / "spend.db")
    client = Counting()
    c = _app(client, tmp_path, on=False).test_client()
    msgs = _ask_page(c, "bus idea")
    assert client.hooks == 0 and not [m for m in msgs if m["type"] == "skill_hook"]
    assert c.post("/api/skills/switch", json={"on": True}).get_json()["on"] is True
    msgs = _ask_page(c, "bus idea")
    assert client.hooks == 1


@needs_flask
def test_go_shows_the_hook_in_its_estimate_and_asks_after(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "SPEND_STORE", tmp_path / "spend.db")
    client = Counting("NONE")
    c = _app(client, tmp_path).test_client()
    _ask_page(c, "bus idea")
    before = client.hooks
    step1 = c.post("/api/go", json={"ticked": ["raw"]}).get_json()
    assert step1["needs_approval"] and step1["estimate"]["skill_hook"]["on"] and client.hooks == before
    done = c.post("/api/go", json={"token": step1["token"], "approve": True}).get_json()
    assert client.hooks == before + 1 and done["skill_hook"]["status"] == "asked"
