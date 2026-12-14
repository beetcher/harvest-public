"""Chaff, by rules (moved from stn/chaff.py in order 017; the map's message_flags table is gone, so read.py and the
summarizer classify each message as they read it). Messages are flagged, never deleted or changed; a clean view
leaves flagged messages out, and the raw text stays whole. No model, no tokens.

Recipe chaff-v1 is deliberately conservative. A short message is NOT chaff just because it is
short: "b" can be a choice and "use postgres" is a decision. A message that carries an artifact is
never chaff (a hand-off is a landmark).

  placeholder   ChatGPT's "thoughts" and "reasoning recap" messages (no text)
  empty         no text at all and no artifact
  confirmation  your message made only of filler words: "yes", "go ahead", "thanks", ...
  retry         off the conversation's final path: a regenerated or edited-away branch

Changing a rule means a new recipe name and a rebuild; nothing else depends on the rules.
"""

import re

RECIPES = ("chaff-v1",)

FILLER = set("""yes yeah yep y ok okay k sure thanks thank you thx ty go ahead do it proceed continue
next please great perfect nice cool got sounds good lets let's on approved done hi hello hey morning
night lol haha awesome excellent right correct exactly fine alright that works and the i ill i'll
push commit""".split())
MAX_FILLER_WORDS = 5
PLACEHOLDER_TYPES = {"thoughts", "reasoning_recap"}


def classify(role: str, content_type: str, text: str, has_artifact: bool, on_main_path: bool) -> str | None:
    """The reason a message is chaff, or None."""
    if has_artifact:
        return None
    if content_type in PLACEHOLDER_TYPES:
        return "placeholder"
    if not (text or "").strip():
        return "empty"
    if role == "user":
        words = re.findall(r"[a-z']+", text.lower())
        if words and len(words) <= MAX_FILLER_WORDS and all(w in FILLER for w in words) \
                and len(text) <= 60:
            return "confirmation"
    if not on_main_path:
        return "retry"
    return None
