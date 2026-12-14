# Harvest skill improvement hook (order 037)

Todd uses Harvest to search his own archive of past chat conversations (ChatGPT and Claude). A skill is a plain file that tells Harvest how to handle one kind of request that repeats: which words in his question pick it (Match), what the search is told (Search), and what the answer is told (Answer). The skills Harvest has now are listed below, each in full.

Harvest just finished something for Todd. Below are what ran, what he asked, the skill it used (if any), and what it gave him. Each question he asks is a source of suggestions on how to give him better results and responses, so look at his question as much as at the result.

Your job: say whether improvements to skills are identified from this run. An improvement is either a change to one part of an existing skill, or a new skill for a kind of request this run shows.

How to answer:
- If nothing in this run points to an improvement, write exactly `NONE` and nothing else.
- Otherwise write one line per improvement, each a JSON object on its own line, and nothing else.
- A change to an existing skill:
  `{"skill": "<the skill's name exactly as listed>", "section": "<label, match, search or answer>", "text": "<the whole new text of that part>", "why": "<one or two sentences: what would change and what in this run shows it>"}`
  For `match`, the text is the whole comma-separated list of words and phrases. For `search` and `answer`, the text is the whole new section, not only the added words, because it replaces the old one.
- A new skill:
  `{"skill": "<a short name: lower-case letters, digits and hyphens>", "new": true, "label": "<what the page shows>", "match": "<comma-separated words and phrases>", "search": "<what the search is told>", "answer": "<what the answer is told>", "why": "<one or two sentences: what kind of request this is and what in this run shows it>"}`
- Base every improvement on what this run shows: his question, what was found, what was missing, how the result read. Do not invent needs the run does not show.
- Do not repeat the run's result, and do not answer his question again.
