"""Order 036: first real use. Idea and recipe questions are searched, not refused; card snippets read as plain text;
no broken source mark is shown, a cut-off answer says so, and sources read as title, date and platform; the answer
prompt brings found things forward; skills are plain files and the recipe skill reaches the search and the answer.
Made-up messages and the made-up library only; scripted models only; no real model, no network."""

from pathlib import Path
from types import SimpleNamespace

import pytest

import config
from frontend import answer, sources
from harness import router, skills
from harness.router import ClassifierResult, route
from harvest_db import read

ROOT = Path(__file__).resolve().parents[1]


# --- part 1: no wrong refusals ------------------------------------------------------------------------------------

def _refusing_classifier(text):
    return ClassifierResult("refuse", 300, 1)


@pytest.mark.parametrize("q", [
    "give me a good vegetarian recipe idea to cook for someone",
    "any ideas for a dinner party this weekend",
    "suggest something I could make for lunch",
    "can you recommend a book to read next",
])
def test_ideas_and_recipes_are_searched_even_when_the_classifier_would_refuse(q):
    r = route(q, classifier=_refusing_classifier)
    assert r.kind == router.SEARCH and r.rule in ("skill", "idea")


def test_plainly_general_requests_are_still_refused():
    for q in ("tell me a joke", "what is the capital of France", "write me a poem about autumn", "what's 17 times 23"):
        assert route(q).kind == router.REFUSE, q


def test_a_recipe_question_names_its_skill_on_every_kind_of_search():
    assert route("give me a vegetarian recipe").skill == "recipes"
    assert route("did I ever save a recipe for dal").skill == "recipes"            # the archive rule, still a skill
    assert route("what did we decide about the pitch deck").skill is None
    assert route("hello").skill is None                                             # a refusal carries no skill


def test_the_new_router_and_find_prompts_search_ideas_and_keep_the_old_versions():
    assert config.ROUTER_PROMPT == "route_v2" and config.MODES["find"]["prompt"] == "system_find_v2"
    for old in ("route_v1", "system_find", "answer_v2"):                            # never edited in place
        assert (ROOT / "prompts" / f"{old}.md").exists()
    route_v2 = config.prompt_path("route_v2").read_text()
    assert "idea, a suggestion, a recommendation or a recipe is search" in route_v2
    find_v2 = config.prompt_path("system_find_v2").read_text()
    assert "Do not refuse it" in find_v2 and "isn't about Todd's chat history" not in find_v2


def test_router_cases_hold_the_made_up_idea_questions():
    import json
    cases = json.loads((ROOT / "tests" / "router_cases.json").read_text())
    assert "give me a good vegetarian recipe idea to cook for someone" in cases["search"]


# --- part 2: clean card snippets ------------------------------------------------------------------------------------

def test_card_snippets_drop_markup_tool_blocks_and_private_use_characters():
    raw = ("## Lentil Curry\n**Ingredients:** red lentils, *coconut milk*, `rice` "
           "image_group{\"query\":[\"lentil curry\"]} see [the guide](http://example.invalid/x)")
    assert read.plain_snippet(raw) == "Lentil Curry Ingredients: red lentils, coconut milk, rice see the guide"


def test_a_tool_block_cut_off_by_the_snippet_is_left_out_to_the_end():
    assert read.plain_snippet('Try these: image_group{"query":["stuffed pep') == "Try these:"
    assert read.plain_snippet("a cut image_group{\"q") == "a cut"


def test_ordinary_text_and_code_are_kept():
    for t in ("snake_case_name stays", "2 * 3 * 4 = 24", "my_var = {'a': 1}"):
        assert read.plain_snippet(t) == t


def test_cards_show_plain_snippets_built_from_search_results():
    pytest.importorskip("flask")
    import json
    from frontend.webapp import build_cards
    res = {"results": [{"thread_id": "s1", "title": "T", "date": "2026-01-01", "platform": "chatgpt",
                        "snippet": "## Heading\n**bold** image_group{} text", "message_ids": ["m1"]}]}
    cards = build_cards([("search_semantic", json.dumps(res))], "")
    assert cards[0]["excerpt"] == "Heading bold text"


# --- part 3: no broken mark, a cut-off answer says so, sources readable -----------------------------------------------

def test_an_unclosed_mark_is_never_shown_and_closed_ones_stay():
    text = "Tofu bowl [S:abc M:12] is good.\n\nAnd a curry [S:abc-1 M:"
    cleaned, n = sources.drop_broken(text)
    assert n == 1 and "[S:abc M:12]" in cleaned and "[S:abc-1" not in cleaned
    paras = sources.paragraphs(text, [{"session_id": "abc", "message_id": "12"}])
    shown = "".join(p.get("text", "") for para in paras for p in para)
    assert "[S:" not in shown


def _cards(query="bus", limit=5):
    res = read.search(query, limit=limit, mode="keyword")["results"]
    assert res, "the made-up library should match this word"
    return [{"session_id": r["session_id"], "title": r["title"], "date": r["date"], "platform": r["platform"],
             "message_ids": r["message_ids"]} for r in res]


class Scripted:
    def __init__(self, text, stop="end_turn"):
        self.text, self.stop, self.sent = text, stop, []
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kw):
        self.sent.append(kw)
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=self.text)], stop_reason=self.stop,
                               usage=SimpleNamespace(input_tokens=900, output_tokens=2000))


def test_an_answer_cut_at_its_length_cap_says_so_and_shows_no_broken_mark():
    cards = _cards()
    sid, mid = cards[0]["session_id"], cards[0]["message_ids"][0]
    client = Scripted(f"Settled: yes\nIt was about buses [S:{sid} M:{mid}]. Then more [S:{sid} M:", stop="max_tokens")
    ans = answer.write("q", cards, config.MODELS["haiku"], lambda p: client)
    assert ans["cut_off"] is True and str(answer.REPLY_MAX_TOKENS) in ans["cut_note"]
    assert "[S:" not in ans["text"].split(f"M:{mid}]")[-1]
    assert not any("[S:" in (p.get("text") or "") for para in ans["paragraphs"] for p in para)


def test_an_answer_that_ends_normally_has_no_cut_note():
    cards = _cards()
    sid, mid = cards[0]["session_id"], cards[0]["message_ids"][0]
    ans = answer.write("q", cards, config.MODELS["haiku"], lambda p: Scripted(f"Settled: yes\nBuses [S:{sid} M:{mid}]."))
    assert ans["cut_off"] is False and ans["cut_note"] is None and ans["broken_marks"] == 0


def test_sources_carry_title_date_and_platform_and_keep_their_ids():
    cards = _cards()
    sid, mid = cards[0]["session_id"], cards[0]["message_ids"][0]
    ans = answer.write("q", cards, config.MODELS["haiku"], lambda p: Scripted(f"Settled: yes\nBuses [S:{sid} M:{mid}]."))
    s = ans["sources"][0]
    assert s["session_id"] == sid and s["message_id"] == mid                     # ids still there, for files and links
    assert s["title"] == cards[0]["title"] and s["platform_label"] in s["name"] and s["title"] in s["name"]
    assert s["date"] and s["date"] in s["name"] and sid not in s["name"]


def test_the_page_shows_a_source_by_its_name_with_the_ids_tucked_away():
    js = (ROOT / "frontend" / "static" / "harvest.js").read_text()
    assert "function sourceItem" in js and "'ids'" in js and "r.cut_note" in js


# --- part 4: found things brought forward --------------------------------------------------------------------------

def test_the_answer_prompt_brings_each_found_thing_forward_with_its_source():
    assert answer.PROMPT == "answer_v3"
    text = answer.system_prompt()
    assert "bring each thing the material holds forward" in text and "Always close a source mark" in text
    assert "`Settled: yes`" in text and "`Yes` or `No`" in text                    # the earlier rules kept


# --- part 5: skills ------------------------------------------------------------------------------------------------

def test_skills_are_plain_files_and_the_recipe_skill_is_one(tmp_path):
    names = [s.name for s in skills.load()]
    assert "recipes" in names
    (tmp_path / "travel.md").write_text("---\nname: travel\nlabel: Travel\nmatch: trip, flight\n---\n"
                                        "## Search\nLook for trips.\n\n## Answer\nList the trips.\n")
    (tmp_path / "README.md").write_text("not a skill")
    found = skills.match("plan my next trip", tmp_path)
    assert found.name == "travel" and found.search == "Look for trips." and found.answer == "List the trips."
    assert [s.name for s in skills.load(tmp_path)] == ["travel"]
    assert skills.match("nothing here", tmp_path) is None


def test_matching_is_by_whole_words():
    assert skills.match("a recipe for dal") is not None
    assert skills.match("cookies in my browser session") is None                   # "cook" is not "cookies"


def test_a_broken_skills_folder_never_loses_a_search(tmp_path):
    assert skills.match("a recipe", tmp_path / "missing") is None
    assert route("a recipe", skills_dir=tmp_path / "missing").kind == router.SEARCH


def test_the_recipe_skill_offers_and_builds_recipes_and_labels_the_built_one():
    sk = skills.get("recipes")
    assert "From your chats" in sk.answer and "Built by the assistant, not from your chats" in sk.answer
    assert "source mark" in sk.answer and sk.search


def test_the_answer_call_gets_the_skill_text_and_the_estimate_counts_it():
    cards = _cards()
    sid, mid = cards[0]["session_id"], cards[0]["message_ids"][0]
    client = Scripted(f"Settled: yes\nFrom your chats\n\nBus soup [S:{sid} M:{mid}].")
    logged = []
    ans = answer.write("a recipe", cards, config.MODELS["haiku"], lambda p: client,
                       sink=lambda m, u: logged.append((m, u.output_tokens)) or 5, skill="recipes")
    assert "Skill: Recipes" in client.sent[0]["system"] and "Built by the assistant" in client.sent[0]["system"]
    assert ans["skill"] == "recipes" and ans["skill_label"] == "Recipes" and logged    # logged to the spend store
    assert len(answer.system_prompt("recipes")) > len(answer.system_prompt())
    plain = Scripted("Settled: no\nNothing.")
    answer.write("q", cards, config.MODELS["haiku"], lambda p: plain)
    assert "Skill:" not in plain.sent[0]["system"]
