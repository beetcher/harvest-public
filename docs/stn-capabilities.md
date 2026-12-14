# Pools and capabilities: the agent's view (draft 1)

Dec 1, 2026. Claude's draft for Todd to react to. Nothing here is built or agreed. It follows his
direction that the job is not a fixed method: it is to define pools of content and capabilities, in
the MCP server definition, so the model knows what is available and how to use it. Three roles:
**search** (find candidates), **retrieval** (open what was found), **delivery** (hand back the
best signal to noise, with a switch). How a pool is built (the recipe) is behind the pool and the
agent never sees it. See `docs/stn-architecture.md` for the thinking and the research.

The tool descriptions below are written the way the model will read them. Descriptions are the
interface, so they say what a thing is, when to use it, and what it costs.

## Pools

| Pool | What it holds | Status |
|---|---|---|
| `raw` | Every message and ~900-character chunk, exactly as exported. Best recall. | Exists (archive.db) |
| `map` | Sessions, their conversations (time- and topic-bounded), dates, sizes, turn counts. | New |
| `artifacts` | Files, images, decks: uploaded or produced; kind, name, session, message, time, text where we have it. | New |
| `clean` | Conversations with chaff removed, embedded as their own search space. Best precision. | New |
| `links` | Connections between conversations and artifacts, each with its kind (hand-off, same topic, follows up, supersedes, shared file, close in time). | New |

A bundle is not a pool of its own: it is a set of linked conversations plus artifacts, read out of
`links`.

## Capabilities

Cost: **free** (no model), **tokens** (calls a model; says so and gives an estimate first).

### Search: find candidates

| Tool | Model-facing description | Cost |
|---|---|---|
| `search_semantic`, `search_keyword` (exist, unchanged) | Find messages in the raw pool by meaning or by exact words. Use for recall and exact names. | free |
| `search_conversations` | Find conversations (not snippets) about a topic, by meaning, in the clean pool. Optional filters: dates, platform, size, has-artifact-of-kind. Returns conversation id, its session, dates, size, turns, artifacts. Use for "what did I conclude about X". May say nothing matched. | free |
| `find_artifacts` | Find files, images or decks by kind, name, date or session. Use for "all the slide decks" or "the spreadsheet from last summer". | free |
| `list_sessions` | Browse sessions by date, size, title or platform, with no query. | free |

### Retrieval: open what was found

| Tool | Model-facing description | Cost |
|---|---|---|
| `get_session_map` | One session on a screen: its conversations in order with dates, sizes, turns, topics where known, artifacts and landmarks. Use first when a session looks relevant. | free |
| `open_conversation` | Read one conversation whole, in pages, as `raw` or `clean`. Always says how much was returned and how much exists. Use instead of dumping a session. | free |
| `get_messages` | Raw messages of a session by sequence range. Use to check an exact wording. | free |
| `related` | Conversations and artifacts linked to this one, with the kind of link. Use after a hit: it can find the stranded sibling in another session, and a later decision that replaces this one. | free |
| `get_artifact` | One artifact: its details, the text around it, and the file text where the export holds it (Claude `create_file`). Says if the file itself is not available. | free |
| `get_thread`, `distill_thread` (exist, unchanged) | As today. | tokens (distill) |
| `prepare_conversation` | Build the clean and distilled version of one conversation that hasn't been prepared. Returns an estimate first; runs only when told to. The result is kept and used by later searches. | tokens |

### Delivery: hand back the best signal to noise

| Tool | Model-facing description | Cost |
|---|---|---|
| `deliver` | Package what was found for the client (a person, a model or another agent). Input: conversation ids, a bundle, or artifacts. **Switch `mode`: `full`** = everything related, raw, with sources; **`clean`** = the highest signal-to-noise version available, chaff removed, with sources. Options: include artifacts, size limit. Always lists what is in the package, what was left out, and where each part came from (session, conversation, date). If a clean version doesn't exist yet it says so and offers `prepare_conversation`. | free (tokens only if preparing) |

## How the agent would work (illustration, not a script)

"Find my charter bus idea and give me what I need to build the deck": `search_conversations` ->
`get_session_map` -> `open_conversation` (clean) -> `related` -> `find_artifacts` -> `deliver`
(clean, with artifacts). The model picks the path; the descriptions steer it.

## Dependencies (what each pool needs before its tools can exist)

- `map` and `artifacts`: only the raw exports. No tokens. Enables `list_sessions`,
  `get_session_map`, `get_messages`, `find_artifacts`, `get_artifact`, `deliver` in `full` mode.
- `clean`: needs conversations from `map` and a recipe. Chaff removal by rule and embedding are
  local and free; model-made distillation is optional and costs tokens. Enables
  `search_conversations`, `open_conversation` (clean), `deliver` in `clean` mode.
- `links`: explicit links (hand-offs) are cheap; inferred ones need `clean`. Enables `related`.

## Decided by Todd (Dec 1, 2026)

1. **`deliver` defaults to `clean`.** `full` is the switch for everything related.
2. **`prepare_conversation` is a plain function below the MCP server** (like the tools in `tools/`),
   callable by anybody: the MCP server, the agent, a script. It processes one conversation. To do
   that it has access to the whole universe, because its job includes connecting the conversation to
   others (across conversations and sessions) and to artifacts. So it builds the clean version and
   writes the links, not only a summary.
3. **The client of `deliver` is whoever asked the agent.** The agent delivers to the requester, so
   the package is written for a reader who isn't the agent: plain, sourced, no agent working notes.

Claude's note, not Todd's words: "callable by anybody" doesn't change the token rule. Anything in it
that calls a model still gives an estimate first and runs on Todd's go (or a spend cap he has set).

4. **"Clean" is the word** for what `deliver` hands back by default (Todd, same day).
5. **`prepare_conversation` is also exposed through the MCP server**, since anybody can call it (Todd).
6. **One full-or-clean switch is enough for now.** The tool list will change as we go; Todd isn't
   reviewing it item by item.

7. **"Clean" delivery is the first kind: your original words with the chaff removed (rules, free).**
   An option (a checkbox) adds the model-written distilled version too, so the client can get both
   (Todd). The distilled version costs tokens, so the option uses `prepare_conversation` and its
   estimate rule.

8. **Signal to noise is several steps, not one (Todd, Dec 1).** (a) Prune: remove what is noise in
   itself (rules, built). (b) Align: two things can both be good content, yet together one is
   signal and one is noise. (c) Link: once things are found to be related, they stay linked
   permanently, and `deliver` hands them over linked.
9. **Alignment and linking are persistent work, not a per-request step (Todd, Dec 1).** Links are
   stored and kept. Persistent overnight batch jobs can keep running over the archive, always
   removing garbage and aligning related content so it ends up clean and concentrated. `deliver`
   only reads what those jobs have already built. (Claude had wrongly written "at delivery time"
   in item 8 first; Todd corrected it.) Batch jobs that call a model still estimate first and run
   on Todd's go or a spend cap he sets.

10. **Discarded retries stay out of the clean view (Todd, Dec 1).** Raw keeps them.
11. **The philosophy: keep refining, like compaction (Todd, Dec 1).** New signal arrives all the
    time, so the map is never finished. Whenever there are spare tokens, Todd may give them to
    batch jobs (often overnight) that prune, align, link and categorize, so the data keeps getting
    tighter and more aligned. Example Todd wants to be able to ask: "what product ideas have I
    generated and forgotten?" A batch job that runs across many conversations, finds the ideas and
    categorizes them makes that answerable. So there are two kinds of work: (a) free rule-based
    passes, run on every new import, and (b) token-spending refinement jobs, run when Todd has
    tokens to spare, each with an estimate first and a cap. The system should be able to say what
    refinement is still undone and what it would cost, so Todd can decide to spend.

12. **The first layer is a deterministic, faithful copy (Todd, Dec 2).** Everything each platform
    gives us is stored, with every link the platform provides, with intense accuracy and no
    distilling. If one platform has more information than another, that is fine: store it all,
    change nothing. Nothing is skipped or cleaned on the way in; ignore flags, filters, catalogs and
    other processing come afterward, as layers above. Where the copy is stored, the only question
    asked of an incoming session or message is "have I already stored this?" If not, it goes in.
    *Not yet true of the current build:* `stn/index.py` skips sessions with no messages (one
    session of 1,125), and the reader chooses the message order up front. Flagged for the
    mapping session to bring in line; Todd has not yet reviewed those choices.

13. **Session summaries are their own table, keyed by session ID (Todd, Dec 2).** Each summary
    records who made it (for example Claude's own export, or a named model), when, and by what
    recipe. A session can have more than one summary. The first rows are the 166 summaries Claude's
    export already carries, stored as from the export; they cost nothing. ChatGPT exports have only a
    title, so their summaries come later from a tool that calls a model (estimate first, on Todd's
    go). `archive.db` already has an empty `thread_summaries` table with a similar idea (0 rows).

14. **A session summary is not flat (Todd, Dec 2).** One session can hold unrelated topics (his
    Honda ChatGPT session: electrical repair, tire sizes, other things) or topics that grew out of
    each other. When a model is asked to summarize, its instructions must let it find those and
    report them: a top line (the one big thing, or the few big things) and subcategories beneath it.
    *Claude's suggestions, not yet Todd's:* each topic points back to the messages it covers, so a
    search hit lands on that part of the session; and a topic is a set of messages, not always one
    unbroken stretch, since topics can interleave.

15. **Cataloging by kind of thing, session by session (Todd, Dec 2, said aloud when tired; not
    worked out).** Besides cataloging what a session was about, Todd wants to catalog kinds of
    thing across the whole universe: every product idea, every decision, every artifact, every
    holiday card he wrote for family, every car repair, every product he owns. The work goes
    session by session, with a model reading each conversation and finding what belongs in each
    kind. Each entry points to the messages it came from. The aim is a more deterministic way to
    find things than semantic search alone, and to turn up things he has forgotten. What the kinds
    are, and who decides the list, is open (see decision 11 and the category question).

16. **Read each session once (Todd, Dec 2).** Decide ahead of time what to get out of a session (the
    structured summary of decision 14 plus each kind of thing in decision 15), then do it in one
    read and spend the tokens once, not repeatedly. A new catalog idea later (for example "where did
    I discuss weather") is first answered from the summaries, which can themselves be embedded and
    searched, and only the sessions they point to are reopened. There is a finite set of things
    that matter to one person (80/20); cataloging those first is most of the value, and new
    messages are then cheap to keep up with. *Claude's caution, not Todd's:* a summary can omit a
    passing mention, so summary search finds candidates and a look at the session confirms.
    Every model run still gets an estimate first and Todd's go.

## Still open

None right now. New questions go here.
