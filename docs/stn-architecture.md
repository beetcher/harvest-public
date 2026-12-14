# Signal to noise (STN): the bedrock of the mapping layer

Draft 1, Dec 1, 2026, written by Claude in the mapping session from Todd's direction.
Todd's words are quoted or marked.
Claude's suggestions are marked "Suggested" and are not agreed. Nothing here is built.

## 1. Objective (Todd)

Harvest takes the raw downloads from the model companies and builds a second, mapped version of
the content. The mapped version has better signal to noise, better indexing, and better linking
of related signal, including messages and artifacts. The raw is always kept whole. Whatever is
built lives in its own set of modules, because this is, in Todd's words, "the guts of the IP".

The reader of the map is "something intelligent later, human or AI". It doesn't care which
session or which platform a piece came from. It wants the cleanest signal and the least noise
for its purpose.

## 2. Why

- **Search finds pieces, work needs units.** Today a search hit is about 900 characters of one
  message. The useful unit is a tightly bound run of messages with the chaff removed, plus its
  files, which is what you hand to a model or stitch with others.
- **Raw review fails on long sessions.** The CharterUP session is 316 messages and 689,328
  characters. The distiller read about 17% of it, missed the point, and the answer treated it as
  "not the idea". A good search hit, then a false negative.
- **Related signal is scattered.** A conversation can be stranded in a session that a later
  search won't land on. Todd's own example: this planning conversation lived in the wrong
  session. Links between conversations fix that.
- **Tokens are scarce.** Credit is small. Work done once must be kept forever and searched first.
  The archive does not need to be fully distilled.

## 3. Definitions

**Signal** is what carries Todd's ideas, decisions and plans, or something reusable, including
the assistant's output when it is what he came for (a file, a draft, an answer he used).
**Noise** is empty placeholders, confirmations, pleasantries, filler, housekeeping ("push it"),
and material from a different topic than the one being read.

Noise is relative to a purpose. So noise is **flagged, never deleted**, and every score can be
recomputed.

Units, small to large (words decided by Todd):

| Unit | Meaning |
|---|---|
| Message | One turn from one party. Carries a real sequence number. |
| Chunk | About 900 characters of a message, for embedding. Exists today. |
| Conversation | A time-bounded back and forth about one thing, inside a session. It can't be about two big things. |
| Session | The whole container the platforms call a "conversation". Anchored by id; both ids kept. |
| Bundle | A set of conversations (possibly across sessions) plus their linked artifacts. |
| Artifact | A file, image or deck that was uploaded, produced or linked. Tied to a session and, where possible, a message. |

## 4. Principles

1. Raw exports and `archive.db` are read-only and the source of truth. The map is derived and
   rebuildable. (Todd's rule; Claude's wording.)
2. Flag, don't delete. Hide chaff from a view, never from storage.
3. Every derived thing is stamped with how it was made: rule or model, prompt, model, date,
   coverage. A stamp lets us tell a rebuild from a stale copy.
4. Cheapest evidence first. Structure and rules before models. Todd: time is evidence, not proof.
   A gap ends a conversation; no gap doesn't prove one topic.
5. Explicit beats inferred. A recorded hand-off outranks a similarity guess. Both are stored, and
   the kind of link is always visible.
6. Prepare on demand, keep forever. A search that lands on something unprepared can prepare just
   that piece once. A background pass for the rest is optional and capped.
7. Conversation ids are stable: new messages may grow the last conversation or start a new one,
   but an existing id doesn't change (Suggested: session id plus first-message time).
8. Prefer counts and metadata. The archive is personal; chat text stays out of docs and traces
   unless Todd asks.

## 5. What the raw data gives us for free (verified, counts only)

STN signal that costs no tokens, available only from the raw exports:

- **Order and structure.** ChatGPT keeps a message tree with parent links and finer times, so a
  true sequence number is possible. The archive has only a time to the second: 587 of 1,124
  sessions have messages stamped the same second as another (4,196 messages). 1,745 ChatGPT
  messages (2%) sit off a conversation's final path (reason unchecked). The export has 78,139
  ChatGPT messages; the archive has 76,639.
- **Artifacts.**
  - ChatGPT `library_files.json`: 1,324 files, each with a name, size, type, the originating
    message id and thread id. `conversation_asset_file_names.json` names 2,845 upload `.dat`
    files. 2,601 messages carry attachments.
  - Claude: 448 `create_file` calls carry the full file text; 518 `present_files` calls; 246
    messages with attachments.
  - Matching to a session is exact (928 of 929 ChatGPT, 196 of 196 Claude). Not checked: whether
    each file still exists on disk, and whether every `.dat` ties to a message.
- **A free summary.** 166 of 196 Claude sessions carry a Claude-written `summary`. Quality unchecked.
- **Chaff by rule.** 10,017 messages (11%) have no text; 8,853 more are 60 characters or less. About 21% of
  messages together, but a tiny share of the text: 54,924 messages over 300 characters hold about
  97% of all characters. So chaff flags mainly clean the map and search results, and save little
  token cost.
- **Runs.** The assistant often sends several messages in a row (ChatGPT: 3,820 runs of three or
  more); many are reasoning placeholders (4,893 "thoughts", 4,473 "reasoning recap").
- **Missing, in both exports:** device, app and location. Time of day is the only handle.
- **Not in the exports at all:** Claude Code sessions (48 transcripts found, 7.4 MB for this
  planning session alone). A third source, not yet indexed.

## 6. The architecture: prepare the pool, then use the pool

Layers, each built from the one below. Cost class: **free** (no model), **rule** (cheap code),
**model** (spends tokens; needs an estimate and Todd's go).

| # | Layer | Built from | Cost | STN contribution |
|---|---|---|---|---|
| 0 | Raw | the exports | n/a | Never changed. |
| 1 | Message index | raw messages | free | Real sequence number, both ids, role, time, size, kind of content (text, code, pasted document, empty placeholder). |
| 2 | Chaff flags | layer 1 | rule | Empty, tiny, confirmation by rule. Flagged and kept. |
| 3 | Artifact index | export file lists and file calls | free | Kind, name, session, message, time, uploaded or produced, text around it. |
| 4 | Conversations by time | layers 1, 2 | free | Split at gaps; stable ids; one row per conversation: dates, sizes, turn count, artifacts. |
| 5 | Conversations by topic | layer 4 | embeddings propose boundaries (free), model checks only the doubtful ones | Split the over-large ones where the topic shifts. |
| 6 | Conversation representation | layers 4 or 5, signal-scored | model, on demand | A distilled, high-signal, low-noise version, read in full, stamped, kept forever. |
| 7 | Links | layers 3 to 6 | free to model | Hand-off, same topic, follows up, shared artifact, shared names, close in time. Each stored with its kind. |
| 8 | Bundles | layer 7 | mixed | Sets of linked conversations plus artifacts, formed by Harvest, by Todd, or both (open). |
| 9 | Session map | all of the above | free | A session on one screen: start, end, number of back-and-forths, conversations, artifacts, landmarks. |

**Use.** Find (across raw chunks for recall, across representations for precision, prefer
representations, open raw to confirm), read, stitch, hand to an intelligence. When a search finds
a conversation it also surfaces its linked neighbors. Use can trigger preparation of one piece.

**Signal scoring (Suggested).** Per message, a score from cheap cues: who spoke, length, a
question mark, links to artifacts, hand-off phrases, position (first and last in a conversation).
Turn kinds (instruction, question, confirmation, decision or idea, correction, chit-chat,
hand-off) are Todd's recorded future idea, not today's work; the score is designed so kinds can
replace it later.

## 7. Measuring STN (to define; Suggested starting points)

- **Retention:** share of the raw text a representation covers, and share of the signal
  messages it kept.
- **Findability tests:** known questions that must surface the right conversation. CharterUP is
  the ready case. Todd supplies more.
- **Compression:** representation size against raw size, so cost and value are visible together.
- **Spot checks by Todd** on a small sample, because a score alone can't tell him it's right.
- **Not verified:** that distilling improves finding. It is the hypothesis. The layers 1 to 4
  can be tested without it.

## 8. Module shape (Suggested, not agreed)

A separate package, small files each testable alone, with its own store (`data/map.db`, never
`archive.db`):

- `ids` (session identity: both ids), `readers` (raw export parsers, ChatGPT first, Claude next),
  `messages` (layer 1 and 2), `artifacts` (3), `conversations` (4 and 5), `represent` (6),
  `links` and `bundles` (7 and 8), `store` (read and write), `reader` (read-only interface for the
  web session and the MCP tools).
- Existing tools (`search_semantic`, `search_keyword`, `get_thread`, `distill_thread`) and the
  prompts stay as they are; new things go beside them. The shape of `map.db` is agreed with Todd
  before the web session depends on it.
- Import direction: this is also the first step of Harvest's own
  import from raw exports, built so only new conversations need processing later.

## 9. Alpha build plan (proposed, for Todd to change)

Alpha goal: from the raw downloads, produce a mapped version where one session can be opened as
conversations, artifacts and flagged chaff, with no model spend.

1. Read ChatGPT and Claude exports into the message index (layer 1) and check counts against
   the archive; explain the 1,500-message gap.
2. Chaff flags and the artifact index (layers 2 and 3). Test: "all PowerPoint decks across all my
   sessions".
3. Conversations by time with stable ids (layer 4). Compare 30-minute, 2-hour and 6-hour gaps on
   a few sessions Todd knows; he picks, or the gap adapts.
4. Session map (layer 9) for CharterUP and this planning session as worked examples.
5. A one-page reference ("what's in your archive") with a few memorable numbers.
6. Stop and review with Todd before any layer that spends tokens (5, 6, 7, 8).

Every step uses the scripted model and the sample archive in tests, and the real archive only
read-only. Real model calls only after an estimate and Todd's go.

## 10. What others are doing (web research, Dec 1, 2026)

Searched for work on improving signal in conversation history. Mostly arXiv preprints and vendor
blogs; I read search summaries, not the full papers, so treat each point as a lead to verify.
The field calls it "long-term memory for LLM agents", not signal to noise.

**What confirms Todd's direction**
- Topic-based units beat fixed cuts by turn, session or time. RMM reports topic-based organization
  outperforms fixed turn- or session-based segmentation
  ([RMM](https://arxiv.org/html/2503.08026v2)). This supports "a conversation can't be about two
  big things" and "no gap doesn't prove one topic".
- A hierarchy is the common shape: raw messages, then episodes or segments, then summaries or
  communities. Zep's Graphiti uses episodic nodes (raw messages), then semantic facts, then
  communities ([Zep](https://arxiv.org/html/2501.13956v1)). RAPTOR builds a tree of summaries
  ([RAPTOR](https://arxiv.org/abs/2401.18059)). That is our layers 1, 4 to 6 and 8.
- Keeping the raw whole and deriving everything above it is what Graphiti does ("non-lossy").

**What changes or sharpens our approach (Suggested)**
1. **Two-stage topic splitting.** ES-Mem finds statistical candidates, then verifies only those
   with a model ([ES-Mem](https://arxiv.org/pdf/2601.07582)). LeanMem uses dips in similarity
   between adjacent messages as candidate boundaries
   ([LeanMem](https://arxiv.org/pdf/2608.03463)). Embedding-based TextTiling for chat goes back
   to 2016 ([Song et al.](https://arxiv.org/pdf/1610.03955)). For layer 5 this means: embeddings
   we already have propose the boundaries (free), and a model checks only the doubtful ones. That
   is the cheap path inside Todd's token limit.
2. **Our case is easier than theirs.** Most papers segment online, a turn at a time, with no
   future context ([Membox](https://arxiv.org/pdf/2601.03785)). We have whole sessions, so we can
   segment offline with both sides of a boundary visible. The cost is that new messages arrive
   later, so conversation ids must stay stable (principle 7).
3. **Judge segmentation by what it does for finding, not by boundary accuracy.** "When F1 Fails"
   argues boundary scores miss granularity problems, and Threader reaches a similar view
   ([When F1 Fails](https://arxiv.org/pdf/2512.17083),
   [Threader](https://arxiv.org/html/2609.33226v1)). This supports section 7: findability tests
   such as CharterUP over boundary labels.
4. **Two kinds of time.** Graphiti tracks when something happened and when it was ingested. We
   should keep both: the message time, and the import time (a re-download can change what we know).
5. **Decisions get superseded.** LongMemEval's "knowledge updates" ability and Graphiti's validity
   periods for facts both point at it: a later decision replaces an earlier one. Add a link type,
   "supersedes", so a search doesn't return a stale decision as current
   ([LongMemEval via](https://arxiv.org/pdf/2606.06036)). Todd already hit this in the first
   real chat, when an old distillation was reused for a new question.
6. **Test set shaped like the benchmarks.** LongMemEval tests extraction, reasoning across
   sessions, temporal reasoning, knowledge updates and abstention (saying "not found")
   ([overview](https://arxiv.org/pdf/2604.22085)). "Reasoning across sessions" is Todd's
   stitching. Our questions list can borrow these five categories, with his own real questions
   filling them. "Abstention" matters: find mode should be able to say nothing matched.
7. **Avoid full tree rebuilds.** RAPTOR is described as expensive to build and awkward to update
   incrementally ([Manning, ch. 10](https://www.manning.com/preview/retrieval-augmented-generation-the-foundational-ideas/chapter-10)).
   Our on-demand, per-conversation, stamped representations avoid that.
8. **Cautions.** Vendor benchmarks conflict: Zep and Mem0 disputed each other's LoCoMo scores,
   and an independent run put them at 63.8% and 49.0% on LongMemEval
   ([comparison](https://vectorize.io/articles/mem0-vs-zep)). Don't buy a system on its own score.
   Most papers are preprints, and the survey couldn't tell which were peer reviewed.

**Other tools for exported chat history** (listings only, not tried): OwnYourChat
([github](https://github.com/mlshv/OwnYourChat), local SQLite and an MCP server), echomine
([pypi](https://pypi.org/project/echomine), parsing and BM25 search), chatstrata
([pypi](https://pypi.org/project/chatstrata/), cross-provider archive), chat-history
([pypi](https://pypi.org/project/chat-history/), browser and markdown export). From their
descriptions they parse, search and expose search over MCP. I saw none that segments sessions into
conversations, links artifacts to messages, or scores signal, but I didn't open them. That is where
Harvest could differ. Worth reading echomine's and OwnYourChat's parsers before writing ours.

**Not found, or not searched:** work on linking generated files (artifacts) to messages; Anthropic's
"contextual retrieval" (adding a short context line to each chunk before embedding; I know of it from
memory, the search returned nothing); importance scoring for memories (the Generative Agents paper
scored memories by importance; also from memory, not searched); cognitive-science work on
consolidation.

## 11. Open questions for Todd

1. Is this the right definition of signal and noise, and what does he add?
2. Who forms bundles: Harvest automatically, Todd, or both?
3. Does a conversation split by topic as an alpha need, or after time-only conversations are
   seen on real sessions?
4. Is the alpha scope in section 9 right, or what comes first?
5. Claude Code sessions as a third source: alpha, later, or never?
6. What other cues mark signal for him (his own ideas, "I will do X", files he kept)?
