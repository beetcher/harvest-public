"""The front-end router (step 17, R1): rules, thresholds, the classifier hook, failure handling.
Uses stand-in embedders and classifiers only. Nothing here reaches a model or the archive."""

import math
import re
from pathlib import Path

import pytest

import config
from harness import helptext, router
from harness.router import ClassifierResult, HelpIndex, route
from scripts.router_eval import evaluate, load_cases


def vec(sim: float):
    """A 3-d vector whose cosine with [1, 0, 0] is `sim`."""
    return [sim, math.sqrt(max(0.0, 1 - sim * sim)), 0.0]


def stub_embedder(sim_for_message: float, phrase_vec=(1.0, 0.0, 0.0)):
    """Embeds every help example as [1,0,0] and any other text at cosine `sim_for_message` to it."""
    examples = {p for ps in helptext.help_questions(helptext.load_help('web')).values() for p in ps}

    def embed(text):
        return list(phrase_vec) if text in examples else vec(sim_for_message)
    return embed


def test_search_is_never_swallowed_by_the_rules_alone():
    cases = load_cases()
    res = evaluate(cases, help_index=None, classifier_mode="none")
    swallowed = [e for e in res["errors"] if e[0] == "search"]
    assert swallowed == []                      # the property that matters most


def test_rules_alone_catch_the_clear_refusals_and_direct_help():
    for msg in ["hello", "thanks", "ok thanks!", "tell me a joke", "what is the capital of France",
                "how far is the moon from pluto", "what's 17 times 23", "!!!", ""]:
        assert route(msg).kind == "refuse", msg
    for msg in ["help", "?", "what can you do", "how does harvest work", "who are you"]:
        r = route(msg)
        assert r.kind == "help" and r.section == "About Harvest" and r.rule == "direct", msg


def test_archive_markers_beat_help_wording():
    for msg in ["what can you do about my chat with Sam", "what do you do with my chats",
                "did I ever ask how this app works", "find my chats about the trace"]:
        assert route(msg).kind == "search" and route(msg).rule == "archive", msg


def test_follow_ups_need_a_conversation():
    assert route("number 2", history_len=3).rule == "follow-up"
    assert route("tell me more about the second one", history_len=3).kind == "search"
    assert route("yes", history_len=1).kind == "search"
    assert route("yes", history_len=0).rule == "default"      # no conversation: just a (poor) search


def test_search_route_carries_the_mode():
    r = route("sourdough starter")
    assert r.kind == "search" and r.mode == "find" and r.rule == "default"


def warm(index):
    index.warm()
    return index


def test_unwarmed_index_is_skipped_not_waited_for():
    idx = HelpIndex(stub_embedder(0.90))
    assert not idx.ready and route("walk me through this screen", help_index=idx).rule == "default"
    idx.warm()
    assert idx.ready and route("walk me through this screen", help_index=idx).kind == "help"


def test_close_match_is_help_without_a_classifier_call():
    calls = []
    r = route("could you walk me through this screen", help_index=warm(HelpIndex(stub_embedder(0.80))),
              classifier=lambda t: calls.append(t) or "search")
    assert r.kind == "help" and r.rule == "match" and r.similarity == pytest.approx(0.80)
    assert r.section in {s.title for s in helptext.load_help('web')} and calls == []


def test_middling_match_asks_the_classifier_and_follows_it():
    ask = lambda label: (lambda text: label)
    idx = warm(HelpIndex(stub_embedder(0.60)))
    assert route("some borderline thing", help_index=idx, classifier=ask("help")).kind == "help"
    assert route("some borderline thing", help_index=idx, classifier=ask("refuse")).kind == "refuse"
    assert route("some borderline thing", help_index=idx, classifier=ask("search")).kind == "search"
    assert route("some borderline thing", help_index=idx, classifier=ask(" HELP ")).kind == "help"


def test_low_match_is_classified_too_unless_the_switch_is_off(monkeypatch):
    calls = []
    clf = lambda t: calls.append(t) or "refuse"
    idx = warm(HelpIndex(stub_embedder(0.20)))
    assert route("how tall is everest", help_index=idx, classifier=clf).kind == "refuse" and len(calls) == 1
    assert route("did I discuss everest", help_index=idx, classifier=clf).rule == "archive" and len(calls) == 1
    monkeypatch.setattr(config, "ROUTER_CLASSIFY_ALL", False)
    r = route("how tall is everest", help_index=idx, classifier=clf)
    assert r.kind == "search" and r.rule == "default" and len(calls) == 1
    monkeypatch.setattr(config, "ROUTER_CLASSIFY_ALL", True)
    assert route("how tall is everest", help_index=idx).rule == "default"        # no classifier: just search


def test_interface_question_without_an_embedder_goes_to_the_classifier():
    r = route("is there a keyboard shortcut for the trace", classifier=lambda t: "help")
    assert r.kind == "help" and r.rule == "classifier" and r.section == "About Harvest"


@pytest.mark.parametrize("answer", [None, "", "maybe", "HELP ME NOW PLEASE", "help.", 42, ["help"]])
def test_unknown_classifier_answers_mean_search(answer):
    r = route("what does the trace do", classifier=lambda t: answer)
    assert r.kind == "search"


def test_classifier_errors_and_absence_mean_search():
    def boom(text):
        raise TimeoutError("slow")
    assert route("what does the trace do", classifier=boom).rule == "classifier-failed"
    assert route("what does the trace do", classifier=boom).kind == "search"
    assert route("what does the trace do", classifier=None).rule == "unclear"


def test_classifier_tokens_are_passed_through_and_text_is_capped():
    seen = []

    def clf(text):
        seen.append(text)
        return ClassifierResult("help", 120, 3)
    r = route("what does the trace do " + "x" * 2000, classifier=clf)
    assert r.classifier_tokens == (120, 3) and r.kind == "help"
    assert len(seen[0]) <= config.ROUTER_MAX_CHARS


def test_embedder_failure_carries_on_without_it():
    def broken(text):
        raise RuntimeError("model not ready")
    r = route("how do I turn on the trace", help_index=HelpIndex(broken), classifier=lambda t: "help")
    assert r.kind == "help" and r.similarity is None          # fell through to the unclear zone


def test_help_index_embeds_once_and_is_warmable():
    n = []

    def embed(text):
        n.append(text)
        return [1.0, 0.0, 0.0]
    idx = HelpIndex(embed)
    idx.warm()
    after_warm = len(n)
    idx.best("a"); idx.best("b")
    assert len(n) == after_warm + 2                           # only the two messages were embedded


def test_thresholds_come_from_config_and_can_be_overridden():
    idx = warm(HelpIndex(stub_embedder(0.80)))
    assert route("walk me through this", help_index=idx).kind == "help"
    assert route("walk me through this", help_index=idx, hi=0.90).kind == "search"   # below HI, no classifier
    assert 0 < config.ROUTER_HELP_LO < config.ROUTER_HELP_HI < 1


def test_router_never_calls_a_model_or_the_archive_itself():
    source = (Path(router.__file__)).read_text()
    for forbidden in ("providers", "anthropic", "openai", "sqlite3", "config.ARCHIVE_PATH", "mcp"):
        assert forbidden not in source, forbidden
    assert re.search(r"^\s*(import|from) ", source, re.M)


def test_the_labelled_cases_are_all_made_up_and_cover_every_kind():
    cases = load_cases()
    assert {l for l, _, _ in cases} == {"help", "search", "refuse"}
    assert any(h for _, _, h in cases)                         # follow-ups carry history
    assert len(cases) >= 70
