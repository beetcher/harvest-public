# Harvest: the product on one page

Draft 1, Dec 3, 2026. Todd's statement and direction, shaped by Claude. Todd corrects it; it is the
document every session reads first. Keep it to about one page. When something here stops being true,
fix it here before anything else.

## What Harvest is

Harvest takes the raw, messy, uncatalogued natural language from my AI chats, across every platform,
and makes it **catalogable, indexable, summarized and searchable**.

- The originals are never changed. Everything we add sits beside them and can be redone.
- A question lands on the right session first, then returns my original words, not only a summary.
- A new download is folded in without redoing or paying again for old work.
- Along the way it may also remind me of ideas and files I forgot I had.

That is the whole job. Search, catalog and index come first; the extras come as we discover them.

## Why

Talking to AI all day produces far more useful language than people ever produced before, and it all
piles up across platforms, folders and sessions. The value is not hidden, but nobody can remember where
anything is, so it is never used. The problem is recall and location, not storage and not a shortage of
ideas. Full version: `docs/harvest-origin-and-product.md`.

## The flow

Picture: `docs/diagrams/data-flow-today.svg`. In words:

1. **Get it.** ChatGPT and Claude email a link, I click it, a zip downloads.
2. **Raw files, never changed.** ChatGPT unzipped in `~/NebagamonDevelopment/chatgpt_messages/`. Claude
   unzipped in `~/NebagamonDevelopment/claude_messages/`. A merged copy for the old app in
   `~/.mychatarchive/imports/`. Both exports are from Nov 3 to 4. The ChatGPT zip itself is not found.
3. **Two databases.**
   - `~/.mychatarchive/archive.db`: the old mychatarchive app's. Messages cut into chunks, embedded, and
     searched by meaning and by words. All search runs here. Last import Nov 4.
   - `harvest/data/map.db`: Harvest's own, rebuilt from the raw files by `scripts/build_map.py`. Layers:
     faithful copy of every session and message; catalog of every file in the exports; free rules
     (2-hour conversations, chaff flags, artifacts); session summaries.
   - `~/HarvestLibrary/` (order 010, override `HARVEST_LIBRARY`): the new home, outside every checkout.
     `harvest.db` holds what cannot be rebuilt (imports, sessions, messages, files, summary tables; order 027 adds
     Claude Code transcripts and channel messages as sessions of their own kinds);
     `harvest-derived.db` holds what can (exchanges, chunks, keyword indexes, vectors). `harvest_db` opens the
     first and attaches the second. `HARVEST_DB` and `HARVEST_DERIVED_DB` override each file. Nothing uses
     `data/harvest.db` any more; `python -m harvest_db.library --from data/harvest.db` moves it once.
4. **Summaries.** A Haiku model reads each session once and writes a top line and topics that point at the
   messages they cover. Paid results are kept in `~/.harvest/spend.db` and landed into `harvest.db` (order 017: the summarizer reads `harvest.db`; `harvest_db/summarize.py`).
5. **Who reads it.** The MCP server (order 015: 12 tools reading `harvest.db` read-only, 16 with order 028's four research tools; every result fits the 8,000-character cap as whole JSON; the old archive path was removed in order 017), the agent and the web app (order 016: cards from the library's results; a `HARVEST_WEB_PASSWORD` login, and `--lan` refuses to start without one), and the free result actions (order 019: raw message, bundle, open the original and files it made, drawn from one action registry in `frontend/actions.py`; a model dropdown on the page), and the steering grid (order 020: every registry entry as a check box after a search, built or not; Go sends the ticks into the loop only after you approve its estimated cost; remember choices; spend this run, these bundles and last 7 days from `page_calls` in the spend store), and the answer and files (order 021: an answer written from the matched messages, one model call, naming its sources by session and message id; order 026: written on its own after every search with cards, no approve step, its cost logged and shown with it; a yes/no question gets the yes or no and the logic behind it (`prompts/answer_v2.md`); remembered grid ticks kept in `grid-choices.json` beside the spend store, so they survive a restart; Go with Word, PDF or Markdown and Downloads or a folder chosen in the macOS dialog writes the result to a file, free, never overwriting), and Hard Search (order 022: pick results and confirm the topic; the starting bundle is free, 7 days each way on both platforms; then each next pursuit over all time waits for you, free ones run when picked, the paid one (other phrasings) asks first and does not run if it could pass the chase's dollar limit, $1 to start; a timeline and related chats, every line with its session and message ids; `frontend/hardsearch.py`, and order 025: a Show/Hide button on the login box, and each model choice in the dropdown shows its input and output price per 1M tokens from the price book, or "no price"), and on each card (order 023, `frontend/card_results.py`): Summary from agent, of the matched message or the whole bundle, and What was decided, over the bundle, each one model call after you approve its estimate (Haiku over 100,000 tokens priced at its higher price), each naming its sources by session and message id and kept in the spend store's `page_results`, so the same material asks again for nothing; and Carry it forward, a free context pack from what is already stored, with a Copy button; all three write out with the format and destination choices. Order 029 (`frontend/sources.py`): each source mark in the answer is a highlighted "source" link naming its platform from the library's records (ChatGPT, Claude, Claude Code cloud by kind) that opens the raw message, or the whole session, at `/source/<session id>` in its own tab; on a window 1100px or wider the answer sits beside the Hard Search box and the cards. Order 031: the results of Summary from agent and What was decided show the same "source" links, stored results too (written-out files keep the ids), and a window narrower than 1100px shows the turn as a series of full-width panels. Order 034: after a search the steering panel (the grid), the summary panel (the answer) and the card panel (Hard Search, then the cards) are all on one screen on a window 1100px or wider, each scrolling on its own, each with an Expand button that makes it fill the window and a Back button (or Escape) that puts all three back as they were; below 1100px they are a series of panels. Order 035 (`read.list_artifacts`, `frontend/static/artifacts.js`): an Artifacts button opens every artifact in the library, newest first, loading more as it scrolls, with a search by name (every word in the name) and by the chat around it (the library's own meaning and keyword search picks the chats, their artifacts follow); each row gives kind, platform, date, uploaded or produced, downloads through `/api/file/<id>` when the store holds its bytes or `harvest.db` holds its text, opens text-only files on the page, says why when there is no copy, and links to its chat and message; free, no model call. And Research (order 028, `harness/research.py`, `frontend/research_page.py`): a Research button opens a panel where a question is read across the whole library, at one of three depths (the best matches by meaning search, the summaries then the chats they point at, or every chat), each shown with its estimate and what it can miss before anything runs; nothing is called until you approve with a dollar cap you type (no default); it stops before a call that could pass the cap, keeps what it found, and goes on later without paying twice; every item has its session and message ids, platform, date, a short quote and who said it (Todd or the Assistant); the list writes out with the format and destination choices. Order 032: once every chat is read, one more call (`prompts/research_join_v1.md`) joins the same idea found in several chats into one item, keeping every source with who said it, and the item opens to show what was joined; things only alike are not joined; the call is in the estimate and under the run's cap, and a run that cannot afford it shows the items unjoined and says so. Runs are kept in the spend store (schema 5: `research_runs`, `research_events`, `research_batches`).

## Rules

1. Raw is never changed. Everything else is a layer with a recipe name, so it can be redone.
2. Anything that calls a model gives an estimate first and runs only on Todd's go, under a dollar cap.
3. Nothing is merged or pushed without Todd's go.
4. Use the glossary words (`docs/glossary.md`): session, conversation, message, clean, distilled.
