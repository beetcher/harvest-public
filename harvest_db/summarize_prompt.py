"""Order 004, part 3: the prompts and the recipe name.

The recipe is structured-v1. Changing any prompt text here means a new recipe name, so the summaries it makes
are new rows beside the old ones, never edits (decision 13).
"""

import hashlib
import json

RECIPE = "structured-v1"
MAX_TOPICS = 12

WINDOW_SYSTEM = """\
You are summarizing one chat session between a person and an AI assistant, so the person can later find what \
was in it without reading it.

Reply with JSON only, no other text, in this shape:
{"top_line": "...", "topics": [{"title": "...", "text": "...", "messages": [12, 15, 40], "subtopics": []}]}
Each subtopic has the same shape as a topic.

top_line: one to three sentences naming the one big thing in the session. If the session holds several \
unrelated things, say so and name them, because one session can hold unrelated subjects (for example a car \
repair and then tire sizes).

topics: one for each distinct subject, with a short title, two to four sentences of text, and the message \
numbers it covers (the numbers in square brackets). A message may appear in several topics, and a topic's \
messages need not be next to each other, because subjects interleave. Use subtopics only for a real sub-part \
of a topic. This matters because a search must land on the right part of the session.

Cite only message numbers shown to you; never invent one. Say what was decided, made, bought, fixed or \
concluded, with the names and numbers that were stated, and add nothing that was not said, because a summary \
that invents is worse than none.

Keep it short: at most 12 topics, however long the session is.

When the input says it is one part of a longer session, summarize only that part; the parts are combined \
afterwards."""

MERGE_SYSTEM = """\
You are combining the summaries of the parts of one long chat session between a person and an AI assistant \
into one summary of the whole session, so the person can later find what was in it without reading it.

The input lists each part's top line and its topics. Each topic has a label such as w1.t2 (part 1, topic 2).

Reply with JSON only, no other text, in this shape:
{"top_line": "...", "topics": [{"title": "...", "text": "...", "from": ["w1.t2", "w3.t1"]}]}

top_line: one to three sentences naming the one big thing in the whole session, or, if it holds several \
unrelated things, say so and name them.

topics: group the part topics that are the same subject across parts into one topic, with a short title and \
two to four sentences of text, and list the labels it combines in "from". Put every label in exactly one \
topic, and use only labels shown to you, because the message references of each topic are carried over from \
its labels. Add nothing that the part summaries do not say. At most 12 topics."""


def window_user(header: str, window_text: str, part: int, parts: int) -> str:
    where = (f"This is part {part} of {parts} of the session. Summarize only this part.\n\n" if parts > 1 else "")
    return f"{header}\n\n{where}<messages>\n{window_text}\n</messages>"


def merge_user(header: str, window_results: list[dict]) -> str:
    """window_results: the validated result of each window, in order. No message text goes in."""
    lines = [header, "", f"The session was summarized in {len(window_results)} parts.", ""]
    for w, res in enumerate(window_results, 1):
        lines.append(f"Part {w} top line: {res['top_line']}")
        for t, topic in enumerate(res["topics"], 1):
            lines.append(f"w{w}.t{t}: {json.dumps({'title': topic['title'], 'text': topic['text']}, ensure_ascii=False)}")
        lines.append("")
    return "\n".join(lines).rstrip()


def prompt_sha256(recipe: str = RECIPE) -> str:
    """Order 006: the sha256 of the recipe name and its prompt constants, so a changed prompt is visible (and asks for
    a new review before a full run). Not the per-request hash the spend store keeps for reuse."""
    return hashlib.sha256(json.dumps([recipe, WINDOW_SYSTEM, MERGE_SYSTEM, MAX_TOPICS], ensure_ascii=False)
                          .encode("utf-8")).hexdigest()
