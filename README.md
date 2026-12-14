# Harvest

**Harvest is built on an agentic loop, probabilistic programming and semantic engineering, with self-learning and
self-improvement built into the architecture.** Semantic embeddings sit beside traditional database tables, and an
intelligence loop manages both. That is harness engineering.

I talk to AI most of the day: ChatGPT, Claude, Claude Code, several chats at once, often out loud while I'm driving
or walking. A year and a half of that is a mountain of my own thinking, and I can't find anything in it. I remember
that I talked about a starter on the Honda, or a bus network for small colleges, or what I said to the first
developer on a project. I don't remember which platform, which chat or which month.

Harvest is the way back. I type a faint memory, from my laptop or my phone, and it finds the chat, the message and
the files that came out of it, across every platform at once, and links me to the original words.

It is built for one person over their own history. It is not a demo of someone else's conversations. If you want it
for your own, everything is here, and the steps are at the bottom.

## What it does

- **Takes in the exports.** The zips ChatGPT and Claude email you, including Claude Code sessions and Claude's
  channels. The originals are never changed. A repeated zip is refused, and every file the export carries is kept
  once, by fingerprint.
- **Catalogs everything that came down.** Sessions, messages, the artifacts made in them (documents, code, images),
  projects, and the platforms' own summaries. Every record knows which export last held it.
- **Indexes it two ways.** Messages are cut into chunks by a named recipe and embedded on my own machine, so search
  works by meaning and by exact words together, one hit per session.
- **Answers in plain language.** A web page shows matching chats as cards, writes an answer from the matched
  messages, and marks every claim with a link to the original message. From there: the whole bundle, a summary, what
  was decided, a timeline, related chats, a deeper "Hard Search", research across the whole library, and every
  artifact by name.
- **Never spends money by surprise.** Anything that calls a model shows an estimate first, runs under a dollar cap,
  and logs what it actually cost. Searching and browsing are free and local.

## How it fits together

```mermaid
flowchart LR
    subgraph sites["ChatGPT and Claude"]
        EX["Export zips<br/>emailed on request"]
    end

    subgraph mac["Stays on my Mac"]
        RAW["Raw zips and files<br/>never changed"]
        LIB[("harvest.db<br/>sessions, messages,<br/>artifacts, summaries")]
        DER[("harvest-derived.db<br/>chunks, keyword index,<br/>vectors: rebuildable")]
        EMB["Local embedding model<br/>bge-base"]
        READ["Read layer<br/>search, bundles, artifacts"]
        MCP["MCP server<br/>16 tools"]
        WEB["Web app<br/>login required off this Mac"]
        SPEND[("Spend store<br/>estimates, caps, real cost")]
    end

    subgraph phone["My phone, on home Wi-Fi"]
        PH["Browser"]
    end

    subgraph api["Model calls, only on approval"]
        CL["Claude API<br/>answers, summaries, research"]
    end

    EX --> RAW --> LIB
    LIB -- "recipe" --> DER
    EMB --> DER
    LIB --> READ
    DER --> READ
    READ --> MCP
    READ --> WEB
    WEB <--> PH
    WEB -- "matched messages only" --> CL
    CL --> SPEND
```

The library keeps what can't be rebuilt. Everything derived from it (chunks, indexes, vectors) sits in a second file
under a recipe name, so a better recipe can be built beside the old one and the old one retired. What leaves the
Mac is the text a model call needs: the matched messages for an answer, and whole chats or their summaries when I ask
for a summary or for research across the library. Those calls run under an estimate and a cap. The MCP server also
hands results to whichever assistant I connect it to.

## The numbers

My own library, measured December 14, 2026:

| | |
|---|---|
| ChatGPT conversations | 1,005 |
| Claude chats | 233 |
| Claude Code sessions | 226 |
| Claude channels and their threads | 28 channels, 783 threads |
| Messages | 130,778, June 2025 to December 2026 |
| Artifacts | 10,286 |
| Search chunks under the current recipe | 262,224 |

## How it was built

I decide what it does and steer. Claude Code on my Mac plans each step, checks the result against my real data and
merges it when I say go. Claude in the cloud builds from those written plans against made-up sample exports, never
my real data. The product on one page is [`docs/harvest.md`](docs/harvest.md), and why it exists is
[`docs/harvest-origin-and-product.md`](docs/harvest-origin-and-product.md).

## Try it on your own exports

You need Python 3 and your exports: in ChatGPT, Settings, Data controls, Export data; in Claude, Settings,
Privacy, Export data. Each sends a zip by email.

```bash
git clone https://github.com/beetcher/harvest-public.git && cd harvest-public
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# 1. Take in the zips. The library goes in ~/HarvestLibrary (HARVEST_LIBRARY moves it).
python -m harvest_db.import_zip ~/Downloads/your-chatgpt-export.zip ~/Downloads/your-claude-export.zip

# 2. Chunk and embed, locally. The first run downloads the embedding model.
python -m harvest_db.embed

# 3. Search from the terminal.
python -m harvest_db.search "that bus idea for small colleges"

# 4. Or open the web page at http://127.0.0.1:5050
python frontend/webapp.py
```

Searching costs nothing. Written answers, summaries and research call Claude, so they need `ANTHROPIC_API_KEY` in a
`.env` file at the repo root (never commit it), and each one asks before it spends.

To use it from your phone on home Wi-Fi, set `HARVEST_WEB_PASSWORD` in `.env` and start the page with `--lan`; it
refuses to start on the network without a password.

To look around with no exports at all, `python frontend/webapp.py --demo` opens a made-up library with a scripted
model: no real data and no API calls.

## Tests

```bash
pip install -r requirements-dev.txt
HARVEST_EMBEDDER=fake python -m pytest
```

The tests build invented sample exports and use stand-ins for every model, so they need no data, no key and no
network.

## License

MIT. See [LICENSE](LICENSE).
