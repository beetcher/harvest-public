# Skills (order 036)

A skill is a plain file here, one per kind of request that repeats. When a typed question matches a skill, the
agentic loop is told what to do for that kind of request: the search gets the skill's search text, and the answer gets
the skill's answer text. Add a skill by adding a file; nothing else changes.

Todd, Dec 13: "build a skill for receipe requests so that when asked we tell the intelligence loop to offer and to
build receipes."

## The file

    ---
    name: recipes                      the skill's id (the file name without .md is used if missing)
    label: Recipes                     what the page shows
    match: recipe, recipes, cook, ...  words or phrases, comma-separated; any one of them as whole words matches
    ---
    ## Search
    Text added to the find-mode prompt (how to search for this kind of request).

    ## Answer
    Text added to the answer prompt (what to bring forward, what to build, how to label it).

Matching is plain word matching on the typed question, no model call (harness/skills.py). The first file, in name
order, that matches wins. A matched skill also means the question is searched, never refused.

The answer's model call is the same one call as before, with the skill's text added to its prompt: the estimate counts
that text, and the call is written to the spend store as today.

Open for Todd (order 036): how a repeated request is recognized beyond recipes, and whether the loop proposes new
skills itself or he adds them. Today he adds them, as files here.

## Proposed changes (order 037)

At the end of each run that called the model, a hook asks whether improvements to skills are identified: a change to
one part of a skill here, or a new skill. What it proposes waits on the Skills sheet of the page. A file here changes
only when Todd approves that change, and each change can be undone there (refused if the file was changed after).
Approved changes edit these files in the checkout, so git shows them; committing them is his call.

