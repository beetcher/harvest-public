"""The front-end router (step 17): decide what a typed message is before any model is called.

A message is a help question (how to use Harvest), a search of the chat history, or neither. This
module only DECIDES. It never reads the archive, never calls a model itself, and never fails: any
problem means "search", so a real search is never lost.

Order, first match wins (see prompts/build/step17-router.md for the reasoning and measurements):

  1. refuse rules      empty text, a greeting or thanks, a short list of plainly general requests
  1b. skills and ideas a question that matches a skill (skills/, order 036), or asks for an idea, a suggestion
                       or a recommendation: search, since it can be answered from his own chats (order 036)
  2. archive markers   "did I", "my chats", "find my...": search (this stops help swallowing searches)
  3. direct help       "help", "what can you do", "how does harvest work": help
  4. short follow-ups  "number 2", "tell me more", "yes" while a conversation exists: search
  5. help-section match the free local model compares the message with example help questions;
                       a close match is help (the embedder is optional and may not be ready)
  6. unclear zone      an interface word in a question, or a middling match: ask the classifier;
                       an unknown answer, an error, or no classifier means search
  7. otherwise         search

Everything that varies is passed in (the embedder, the classifier, the thresholds), so tests use
stand-ins and nothing here ever reaches an API.
"""

import math
import re
import threading
from dataclasses import dataclass, field

import config
from harness import helptext, skills

HELP, SEARCH, REFUSE = "help", "search", "refuse"
DEFAULT_SECTION = "About Harvest"

# --- the rules -----------------------------------------------------------------------------

_GREETING = re.compile(
    r"^\s*(hi|hello|hey|good (morning|afternoon|evening|night)|thanks?( you)?|thank you|"
    r"ok(ay)?( thanks?)?|bye|goodbye|cool|great|nice)\W*$", re.I)
_GENERAL = re.compile(
    r"\b(write (me )?(a|an) (poem|haiku|story|song|limerick)|tell me a joke|translate .+ (to|into)|"
    r"weather|capital of|who won|how far is .+ (from|to)|what'?s \d+ ?(times|plus|minus|divided))\b", re.I)
# Order 036: asking for an idea or a suggestion can be answered from his own chats, so it is searched, not refused.
# The words are the builder's choice, open for Todd.
_IDEA = re.compile(
    r"\b(ideas?|suggest(ion|ions)?|suggest me|recommend(ation|ations)?|what should i (make|cook|do|try|get|read|watch)|"
    r"any thoughts on|inspiration)\b", re.I)
_ARCHIVE = re.compile(
    r"\b(did i|have i|my (chats?|notes?|logo|code|budget|conversations?)|we (decided|discussed|talked)|"
    r"our (chat|conversation)|i (discussed|talked|asked|mentioned|made|put|picked|pick)|"
    r"find (my |sessions|chats)|show me everything|sessions where)\b", re.I)
_DIRECT_HELP = re.compile(
    r"^\s*(help|help me|help please|\?)\W*$|"
    r"\b(what can (you|harvest) do|who are you|what is harvest|how does harvest work|"
    r"how do i use (this|harvest))\b", re.I)
_FOLLOW_UP = re.compile(
    r"^\s*(yes|yeah|yep|no|ok(ay)?|sure|more|next|go on|continue|"
    r"(tell me )?more( about (it|that|this|the .+ one))?|number \d+|"
    r"(the )?(first|second|third|fourth|fifth|last) one|that one|the (first|second|third|last)\b.*)\W*$", re.I)
_INTENT = re.compile(
    r"\b(how (do|does|can|should) (i|you|we|this|it|harvest)|where (is|do i|can i|are)|"
    r"what (does|do|is|are|'?s)|can (you|other people)|will this|is (my|this|it|there)|"
    r"tell me about|i want to (begin|start))\b", re.I)
_INTERFACE = re.compile(
    r"\b(harvest|this (app|page|site|tool|box|thing|interface)|the (cards?|trace|results?|badges?|labels?)|"
    r"colou?rs?|strength|strong match|good match|possible match|closeness|details button|session id|"
    r"search box|new search|drawer|shortcut|follow-?ups?|api credit|login|question mark|steps you took)\b", re.I)


# --- the local match -----------------------------------------------------------------------

# The example questions per help section live in frontend/help.md (lines starting with "> "), read by
# harness/helptext.py, so the pop-up, the terminal and this match read one file.


def _unit(vec):
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


class HelpIndex:
    """Example help questions, embedded once (on first use, thread-safe), matched by cosine."""

    def __init__(self, embedder, phrases: dict | None = None, surface: str = "web"):
        """`phrases` {section: [questions]} defaults to the help file's, for `surface` (web or terminal)."""
        self.embedder = embedder
        if phrases is None:
            phrases = helptext.help_questions(helptext.load_help(surface))
        self.phrases = [(section, p) for section, ps in phrases.items() for p in ps]
        self._vectors = None
        self._lock = threading.Lock()

    def _load(self):
        with self._lock:
            if self._vectors is None:
                self._vectors = [_unit(self.embedder(p)) for _, p in self.phrases]
        return self._vectors

    @property
    def ready(self) -> bool:
        """True once the examples are embedded. Until then the router skips the match, never waits."""
        return self._vectors is not None

    def warm(self) -> None:
        """Embed the examples now (call from a background thread so the first message isn't slow)."""
        self._load()

    def best(self, message: str):
        """(similarity, section) of the closest example question."""
        q = _unit(self.embedder(message))
        best_sim, best_section = -1.0, DEFAULT_SECTION
        for (section, _), v in zip(self.phrases, self._load()):
            sim = sum(a * b for a, b in zip(q, v))
            if sim > best_sim:
                best_sim, best_section = sim, section
        return best_sim, best_section


# --- the result ----------------------------------------------------------------------------

@dataclass
class ClassifierResult:
    label: str | None
    input_tokens: int = 0
    output_tokens: int = 0


@dataclass
class Route:
    kind: str                       # help | search | refuse
    reason: str                     # a short plain sentence, for the trace
    rule: str                       # which step decided it
    mode: str | None = None         # for search: the mode to run (find), so new modes can plug in
    section: str | None = None      # for help: the help section to show
    similarity: float | None = None
    classifier_label: str | None = None
    classifier_tokens: tuple = (0, 0)
    signals: dict = field(default_factory=dict)
    skill: str | None = None        # order 036: the skill (skills/) this question matched, for a search


def _search(reason, rule, **kw) -> Route:
    return Route(SEARCH, reason, rule, mode="find", **kw)


def _normalise(result) -> ClassifierResult:
    if isinstance(result, ClassifierResult):
        return result
    return ClassifierResult(result if isinstance(result, str) else None)


def route(message: str, *, history_len: int = 0, help_index: HelpIndex | None = None,
          classifier=None, hi: float | None = None, lo: float | None = None, skills_dir=None) -> Route:
    """Decide what `message` is. `classifier(text) -> label | ClassifierResult` is only called for
    unclear messages. Never raises. A search names the skill the message matched, if any (order 036)."""
    skill = skills.match((message or "").strip(), skills_dir)
    r = _route(message, history_len=history_len, help_index=help_index, classifier=classifier, hi=hi, lo=lo,
               skill=skill)
    if r.kind == SEARCH and skill is not None:
        r.skill = skill.name
    return r


def _route(message: str, *, history_len: int, help_index, classifier, hi, lo, skill) -> Route:
    hi = config.ROUTER_HELP_HI if hi is None else hi
    lo = config.ROUTER_HELP_LO if lo is None else lo
    text = (message or "").strip()

    if re.fullmatch(r"\?+", text):             # a lone question mark means "help"
        return Route(HELP, "a bare question mark", "direct", section=DEFAULT_SECTION)
    if not re.search(r"[A-Za-z0-9]", text):
        return Route(REFUSE, "no text to work with", "empty")
    if _GREETING.match(text):
        return Route(REFUSE, "a greeting or thanks", "greeting")
    if _GENERAL.search(text):
        return Route(REFUSE, "a general request, not about your chats", "general")
    if skill is not None:
        return _search(f"it matches the {skill.label} skill", "skill")
    if _IDEA.search(text):
        return _search("it asks for an idea or a suggestion, which your chats may hold", "idea")
    if _ARCHIVE.search(text):
        return _search("it refers to your own chats", "archive")
    if _DIRECT_HELP.search(text):
        return Route(HELP, "a direct question about Harvest", "direct", section=DEFAULT_SECTION)
    if history_len and _FOLLOW_UP.match(text):
        return _search("a follow-up to the earlier results", "follow-up")

    sim = section = None
    if help_index is not None and getattr(help_index, "ready", True):
        try:
            sim, section = help_index.best(text)
        except Exception:                 # the local model isn't ready or failed: carry on without it
            sim = section = None
    if sim is not None and sim >= hi:
        return Route(HELP, f"close to the help question for '{section}'", "match",
                     section=section, similarity=sim)

    interface_question = bool(_INTENT.search(text) and _INTERFACE.search(text))
    unclear = interface_question or (sim is not None and sim >= lo)
    if unclear or (config.ROUTER_CLASSIFY_ALL and classifier is not None):
        if classifier is None:
            return _search("unclear, and no classifier is available", "unclear", similarity=sim)
        try:
            result = _normalise(classifier(text[:config.ROUTER_MAX_CHARS]))
        except Exception:
            return _search("unclear, and the classifier failed", "classifier-failed", similarity=sim)
        label = (result.label or "").strip().lower()
        tokens = (result.input_tokens, result.output_tokens)
        if label == HELP:
            return Route(HELP, "the classifier said help", "classifier", section=section or DEFAULT_SECTION,
                         similarity=sim, classifier_label=label, classifier_tokens=tokens)
        if label == REFUSE:
            return Route(REFUSE, "the classifier said it isn't about your chats", "classifier",
                         similarity=sim, classifier_label=label, classifier_tokens=tokens)
        return _search("the classifier said search" if label == SEARCH else "the classifier's answer was unclear",
                       "classifier", similarity=sim, classifier_label=label or None, classifier_tokens=tokens)

    return _search("nothing marked it as help, so search", "default", similarity=sim)
