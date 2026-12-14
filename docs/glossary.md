# Harvest glossary (draft 1)

Dec 1, 2026. One word per idea. Marked **Decided** where Todd chose it; **Proposed** where Claude is
suggesting and Todd hasn't confirmed. When a doc and this file disagree about a word, this file wins
once Todd has confirmed it. The mapping and agent docs use these words:
`docs/stn-architecture.md`, `docs/stn-capabilities.md`.

## The data, from big to small

| Word | Means | Status |
|---|---|---|
| **Session** | The whole container the platforms call a "conversation": everything under one title in ChatGPT or Claude. Has an id (we keep the archive's id and the export's own id). | Decided |
| **Bundle** | A set of conversations (possibly from different sessions) plus the artifacts linked to them. | Decided |
| **Conversation** | A time-bounded back and forth about one thing, inside a session. Ends at a long gap in time or a change of topic. A session holds one or more. | Decided |
| **Message** | One thing said by one party (you or the assistant). Has a sequence number inside its session. Several in a row from one side are separate messages. | Proposed (retire "turn") |
| **Chunk** | About 900 characters of one message, cut for search. Search internals only; nobody needs to say it in a conversation about the map. | Proposed |

A session holds conversations, a conversation holds messages, a message may be cut into chunks. A
bundle sits across conversations.

## Things that come with it

| Word | Means | Status |
|---|---|---|
| **Artifact** | A file, image or deck that was uploaded by you or produced by the assistant. Tied to a session and, where possible, to a message. | Proposed |
| **Link** | A recorded connection between two conversations, or a conversation and an artifact. Each has a kind: hand-off, same topic, follows up, supersedes, shared file, close in time. | Proposed |
| **Platform** | Where it came from (ChatGPT, Claude). You don't care which; we keep it as a label. | Proposed |

## Signal to noise

| Word | Means | Status |
|---|---|---|
| **Signal** | What carries your ideas, decisions and plans, or something reusable. | Decided in spirit, wording Proposed |
| **Noise** | Empty placeholders, confirmations, pleasantries, filler, housekeeping, off-topic material. Relative to the purpose. | Proposed |
| **Chaff** | The noise messages we have flagged. Flagged, never deleted. | Proposed |
| **Raw** | The original content, exactly as exported. Never changed. | Proposed |
| **Clean** | A conversation with the chaff left out, made by rules. Raw stays beside it. | Proposed |
| **Distilled** | A shorter, model-written version of a conversation, kept once made, stamped with the model and date. | Proposed (open: is it a kind of clean?) |

## The system

| Word | Means | Status |
|---|---|---|
| **Pool** | A searchable collection of content: raw, map, artifacts, clean, links. | Proposed |
| **Map** | The structure of a session: its conversations in order, dates, sizes, artifacts. Not content. | Proposed |
| **Recipe** | The rules and settings that make a clean version. Behind the pool; the agent never sees it. Has a version name. | Proposed |
| **Export** | A file you downloaded from ChatGPT or Claude. | Proposed |
| **Archive** | MyChatArchive's database, `archive.db`. Read-only to Harvest. | Proposed |
| **Agent** | Harvest's model-driven loop that chooses tools. | Proposed |
| **Client** | Whoever asked the agent. The agent delivers to them. | Decided |
| **Search, retrieval, delivery** | The three roles of capabilities: find candidates; open what was found; hand back the result. | Decided |

## Words to stop using

| Stop saying | Say instead |
|---|---|
| "Conversation" for the whole container | Session |
| "Thread" (the code says `thread` for a session) | Session. The code gets renamed in a later cleanup, not now. |
| "Bundle" for a time-bounded run | Conversation |
| "Segment" | Conversation (the act is "split") |
| "Turn" | Message |
| "Summary" and "distillation" interchangeably | Distilled, when a model wrote it. "Summary" only for the free summaries Claude exports carry. |

## Decided later the same day

"Clean" is the right word for what `deliver` hands back by default (Todd). Clean means the original
words with the chaff removed, by rules. Distilled is a separate thing, a model's shorter rewrite;
`deliver` can add it as an option, so a client can get both (Todd).

## Open

1. Do you want "message" and "chunk" in everyday talk, or only session and conversation?
