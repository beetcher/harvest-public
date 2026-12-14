"""Order 028: research the whole library. Todd hands over a question ("product ideas I have had", "vegetarian recipe
ideas"); the loop reads across the whole library, ChatGPT and Claude, and returns the things found, each located:
session and message ids, platform, date, a short quote, and who said it (Todd or the assistant).

No web framework here, so the tests run without Flask. The web page (frontend/webapp.py, /api/research/...) runs a
research in a background thread and shows its progress; everything a run needs to go on is in the spend store.

How much it reads, picked per run, each with its estimate before anything runs:
    meaning    the chats nearest in meaning to the question (read.rank_sessions; local vectors, free), then those chats
    summaries  the stored summaries first (one step), then the chats they point at (a second step, its own estimate
               and yes)
    every      every chat in the library

The reading is free (read.research_messages: his and the assistant's said messages, in the clean view, each with its
message id and who said it; the same text the MCP tool read_session_words gives). The model calls are the cost: the
material goes in batches of at most BATCH_CHARS (the whole prompt), one call each, with the dropdown's model.

The rules (Todd's, from the order):
    - Nothing is called without his yes: estimate() calls nothing; go() runs only after approve() with a cap.
    - A dollar cap he types for each run, no default. Before every call the worst case of that call is added to what
      the run has spent; if that could pass the cap, the run stops before the call and says what was not read.
    - Haiku stays under 100,000 tokens per call: BATCH_CHARS is sized so even the worst case (one token per two
      characters) stays under it.
    - A stopped run keeps what it found. Every batch read is stored with its reply, keyed by its material (the prompt
      and the text sent), so going on skips the batches already read and never pays for them twice. The same material
      under the same question, prompt and model, from an earlier run, is used again at no cost.
    - Each item says who said it, from the message's role in harvest.db (not from the model's word): Todd or Assistant.
      An item whose session or message id is not in the batch it came from is not kept; the count is shown.

Builder's working choices, open for Todd (none is his decision yet): MEANING_CHATS (the figure the box starts at),
BATCH_CHARS for every model (not only Haiku), REPLY_MAX_TOKENS, PICK_REPLY_MAX_TOKENS, QUOTE_CHARS, every kind of
session read (chats, Claude Code sessions, channels), the clean view, the cap covering the whole run including what
was spent before a stop, and a stored batch reused across runs.

Order 032 (Todd: "Yes yes!!" to one idea found in several chats counting as one item): once every chat is read, one
more call (prompts/research_join_v1.md) gets the found items as a numbered list and names the groups that are the same
idea; things only alike are not joined. A joined item keeps every source (session, message, platform, date, quote, who
said it) and opens to show them. The call is in the estimate before the yes, under the run's cap, logged in page_calls
as research_join and kept in research_batches like the others; a run whose cap cannot cover it stops with the items
unjoined and says so, and Go on asks for a higher cap. Builder's choices, open for Todd: JOIN_REPLY_MAX_TOKENS,
JOIN_QUOTE_CHARS, the chat title in the list, no joining call when all items come from one chat, items in two joining
batches not compared, Todd's idea and the assistant's joined when the same (labelled "Todd and Assistant", each source
keeps its own label), the joining call's name for the item, and the estimate figuring the call as if every reading
reply came back full.
"""

import hashlib
import json
import math

import config
from harvest_db import read

DEPTHS = ("meaning", "summaries", "every")
LABELS = {"meaning": "The best matches by meaning search", "summaries": "The summaries, then the chats they point at",
          "every": "Every chat"}
PROMPT = "research_v1"
PICK_PROMPT = "research_pick_v1"
JOIN_PROMPT = "research_join_v1"   # order 032: the same idea found in several chats becomes one item
MEANING_CHATS = 100           # open for Todd: the figure the box starts at (the order's cost table uses 100)
BATCH_CHARS = 190_000         # open for Todd: the whole prompt of one call, at most. At the worst case of one token per
#                               two characters that is 95,000 tokens, under Haiku's 100,000 (order 028: keep each Haiku
#                               call under 100,000 tokens; its price is five times higher above that)
REPLY_MAX_TOKENS = 4000       # open for Todd: the reply cap of one reading call
PICK_REPLY_MAX_TOKENS = 2000  # open for Todd: the reply cap of one summaries call
QUOTE_CHARS = 300             # open for Todd: a quote longer than this is cut
JOIN_REPLY_MAX_TOKENS = 4000  # order 032, open for Todd: the reply cap of one joining call
JOIN_QUOTE_CHARS = 160        # order 032, open for Todd: how much of each quote the joining call sees
MESSAGE_OVERHEAD = 80         # the estimate's allowance for each message's speaker line
CHAT_OVERHEAD = 160           # the estimate's allowance for each chat's header line
CHARS_PER_TOKEN = 4           # the estimate (the spend store's), and its worst case:
WORST_CHARS_PER_TOKEN = 2

MISSES = {
    "meaning": "Reads only the chats nearest in meaning to your question. A thing mentioned in passing in a chat "
               "about something else can rank low and be missed, and a chat with no vectors is never picked.",
    "summaries": "Looks only at chats that have a stored summary ({with_summary} of {total} now). A summary can leave "
                 "out a passing mention, so a chat whose summary doesn't show it is not opened.",
    "every": "Reads every chat, so nothing is skipped by choice. The model can still overlook something in a long "
             "batch.",
}


class ResearchError(Exception):
    """Nothing was called; the message says why."""


def system_prompt(step: str) -> str:
    return config.prompt_path(prompt_name(step)).read_text()


def prompt_name(step: str) -> str:
    return {"pick": PICK_PROMPT, "join": JOIN_PROMPT}.get(step, PROMPT)


def reply_max(step: str) -> int:
    return {"pick": PICK_REPLY_MAX_TOKENS, "join": JOIN_REPLY_MAX_TOKENS}.get(step, REPLY_MAX_TOKENS)


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def opening(question: str) -> str:
    return f"Todd's question: {question.strip()}\n\n"


def room(question: str, step: str) -> int:
    """Characters left for the chats in one call, after the system prompt and the question."""
    return BATCH_CHARS - len(system_prompt(step)) - len(opening(question)) - 200


# --- batches: free, read-only --------------------------------------------------------------------------------------

class Batch:
    def __init__(self, step: str, n: int, question: str):
        self.step, self.n, self.question = step, n, question
        self.blocks: list[str] = []
        self.chars = 0
        self.sessions: list[str] = []          # in the batch, in order
        self.complete: list[str] = []          # whose last part is here
        self.messages: dict[tuple, dict] = {}  # (session id, message id) -> the message, for checking items
        self.info: dict[str, dict] = {}        # session id -> {title, platform}
        self.keys: dict[int, list] = {}        # join: the number shown -> the item's key [session, message, name]

    def add(self, text: str, sid: str):
        self.blocks.append(text)
        self.chars += len(text) + 2
        if sid not in self.sessions:
            self.sessions.append(sid)

    @property
    def user(self) -> str:
        return opening(self.question) + "\n\n".join(self.blocks)

    @property
    def material_sha256(self) -> str:
        return sha(prompt_name(self.step) + "\n" + system_prompt(self.step) + "\n" + self.user)


def _pieces(text: str, size: int) -> list[str]:
    return [text[i:i + size] for i in range(0, len(text), size)] or [""]


def read_batches(conn, question: str, session_ids, skipped: list | None = None, limit: int | None = None):
    """The chats of `session_ids`, in order, packed into batches of at most BATCH_CHARS each. A chat too long for one
    batch goes on in the next under the same header, marked continued; a message too long for one batch is cut into
    pieces, each marked. Sessions with nothing to read go into `skipped`. Free: reads harvest.db only."""
    space = limit or room(question, "read")
    n = 1
    b = Batch("read", n, question)
    headed: set = set()                    # sessions whose header is already in an earlier batch
    for sid in session_ids:
        s = read.session(conn, sid)
        if s is None:
            if skipped is not None:
                skipped.append({"session_id": sid, "why": "not in the library"})
            continue
        ms = read.research_messages(conn, s)
        if not ms:
            if skipped is not None:
                skipped.append({"session_id": s["platform_session_id"], "why": "nothing said in it"})
            continue
        psid = s["platform_session_id"]
        times = [m["created_at"] for m in ms if m["created_at"]]
        header = read.research_header(s, min(times) if times else None, max(times) if times else None)
        info = {"title": s["title"] or "(untitled)", "platform": read.PLATFORM_ALIASES.get(s["platform"], s["platform"])}
        blocks = []
        for m in ms:
            body = m["text"] or "(no text)"
            line = read.message_line(m)
            if len(line) + len(body) + 1 <= space - len(header) - 40:
                blocks.append((m, line + "\n" + body))
                continue
            cut = _pieces(body, max(1000, space - len(header) - len(line) - 80))
            for i, piece in enumerate(cut, 1):
                blocks.append((m, read.message_line(m, f"piece {i} of {len(cut)}") + "\n" + piece))
        started = False
        for m, block in blocks:
            if b.chars + len(block) + 2 > space and b.blocks:
                yield b
                n += 1
                b = Batch("read", n, question)
                started = False
            if not started:
                b.add(header + (" (continued)" if psid in headed else ""), psid)
                b.info[psid] = info
                headed.add(psid)
                started = True
            b.add(block, psid)
            b.messages[(psid, m["message_id"])] = {**m, **info}
        b.complete.append(psid)
    if b.blocks:
        yield b


def pick_batches(conn, question: str, limit: int | None = None):
    """Every stored summary, packed into batches for the pick step. Free."""
    space = limit or room(question, "pick")
    n = 1
    b = Batch("pick", n, question)
    for blk in read.summary_blocks(conn):
        text = blk["text"] if len(blk["text"]) <= space - 40 else blk["text"][: space - 60] + " [cut]"
        if b.chars + len(text) + 2 > space and b.blocks:
            yield b
            n += 1
            b = Batch("pick", n, question)
        b.add(text, blk["session_id"])
        b.info[blk["session_id"]] = {"title": blk["title"], "platform": blk["platform"]}
        b.complete.append(blk["session_id"])
    if b.blocks:
        yield b


# --- joining: the same idea found in several chats becomes one item (order 032) -----------------------------------

def item_key(x: dict) -> tuple:
    """What makes two found items the same entry before joining: the same session, message and name."""
    return (x["session_id"], x["message_id"], x["what"].lower())


def needs_join(items: list[dict]) -> bool:
    """A joining call is made only when the items come from two chats or more (open for Todd: repeats inside one chat
    are not looked for on their own)."""
    return len({x["session_id"] for x in items}) >= 2


def join_line(i: int, x: dict) -> str:
    q = " ".join(str(x.get("quote") or "").split())
    q = q if len(q) <= JOIN_QUOTE_CHARS else q[: JOIN_QUOTE_CHARS - 1].rstrip() + "…"
    title = " ".join(str(x.get("title") or "").split())[:80]
    return f'#{i} | {x["said_by"]} | {title} | {x["what"]} | "{q}"'


def join_batches(question: str, items: list[dict], limit: int | None = None):
    """The found items, numbered in the order found, packed into batches for the joining call. Free. Items in two
    different batches are not compared (open for Todd; one batch holds about a thousand items)."""
    space = limit or room(question, "join")
    n = 1
    b = Batch("join", n, question)
    for i, x in enumerate(items, 1):
        line = join_line(i, x)[: max(200, space - 40)]
        if b.chars + len(line) + 2 > space and b.blocks:
            yield b
            n += 1
            b = Batch("join", n, question)
        b.add(line, x["session_id"])
        b.keys[i] = list(item_key(x))
    if b.blocks:
        yield b


def join_items(found: list[dict], groups: list[dict]) -> list[dict]:
    """The list as shown: every group of two or more found items becomes one item, at the place of its first member,
    named by the joining call, keeping every source with who said it. Every item has `sources` (one for an item not
    joined), `joined` (how many places) and `chats` (in how many chats)."""
    where: dict[tuple, int] = {}
    for gi, g in enumerate(groups):
        for k in g["keys"]:
            where.setdefault(tuple(k), gi)
    members: dict[int, list] = {}
    for x in found:
        gi = where.get(item_key(x))
        if gi is not None:
            members.setdefault(gi, []).append(x)
    out, emitted = [], set()
    for x in found:
        gi = where.get(item_key(x))
        if gi is None or len(members[gi]) < 2:
            out.append({**x, "sources": [dict(x)], "joined": 1, "chats": 1})
            continue
        if gi in emitted:
            continue
        emitted.add(gi)
        src = members[gi]
        who = {s["said_by"] for s in src}
        out.append({**src[0], "what": groups[gi].get("what") or src[0]["what"],
                    "said_by": who.pop() if len(who) == 1 else "Todd and Assistant",
                    "sources": [dict(s) for s in src], "joined": len(src),
                    "chats": len({s["session_id"] for s in src})})
    return out


def _found(batches) -> list[dict]:
    """The items the reading calls found, in order, an identical session, message and name shown once."""
    items, seen = [], set()
    for b in batches:
        if b["step"] != "read":
            continue
        for x in json.loads(b["found_json"]):
            if item_key(x) not in seen:
                seen.add(item_key(x))
                items.append(x)
    return items


# --- estimates: free, call nothing ---------------------------------------------------------------------------------

def _price(con, model: str):
    from harvest_db import spend
    price = spend.price_in_effect(con, model)
    if price is None:
        raise ResearchError(f"There is no price for {model} in the price book, so the cap could not be kept. Nothing "
                            "was called. Add one with scripts/spend.py add-price.")
    return spend.rates(price)


def cost_of(con, model: str, prompt_chars: int, calls: int, step: str) -> dict:
    """About (four characters a token) and at most (two characters a token), each with every reply at its cap."""
    from harvest_db import spend
    if calls <= 0:
        return {"calls": 0, "about_microusd": 0, "most_microusd": 0, "about_usd": "$0", "most_usd": "$0"}
    r = _price(con, model)
    out_tokens = calls * reply_max(step)
    about_in = math.ceil(prompt_chars / CHARS_PER_TOKEN)
    most_in = math.ceil(prompt_chars / WORST_CHARS_PER_TOKEN)
    per_call_most = math.ceil(most_in / calls)
    rm = spend.long_prompt_rates(model, r, per_call_most) or r     # never for Haiku: BATCH_CHARS keeps it under
    about = spend.cost_microusd(spend.long_prompt_rates(model, r, math.ceil(about_in / calls)) or r, about_in,
                                out_tokens)
    most = spend.cost_microusd(rm, most_in, out_tokens)
    return {"calls": calls, "prompt_tokens_about": about_in, "prompt_tokens_most": most_in,
            "reply_tokens_max": out_tokens, "about_microusd": about, "most_microusd": most,
            "about_usd": spend.usd(about), "most_usd": spend.usd(most)}


def plan_chars(rows) -> int:
    """What reading these sessions would send, from their sizes: words plus each message's and chat's header."""
    return sum(r["chars"] + r["messages"] * MESSAGE_OVERHEAD + CHAT_OVERHEAD for r in rows if r["messages"])


def plan_cost(con, model: str, question: str, rows, step: str = "read") -> dict:
    chars = plan_chars(rows)
    space = room(question, step)
    calls = math.ceil(chars / space) if chars else 0
    per_call = len(system_prompt(step)) + len(opening(question)) + 200
    out = cost_of(con, model, chars + calls * per_call, calls, step)
    out.update(chats=sum(1 for r in rows if r["messages"]), chars=chars)
    return out


def join_estimate(con, model: str, question: str, read_calls: int, chats: int = 2) -> dict:
    """Before the chats are read the items are not known, so the joining call is figured as if every reading reply
    came back full: its list as long as all those replies at their cap. No joining call when fewer than two chats."""
    if read_calls <= 0 or chats < 2:
        return cost_of(con, model, 0, 0, "join")
    chars = read_calls * REPLY_MAX_TOKENS * CHARS_PER_TOKEN
    calls = math.ceil(chars / room(question, "join"))
    out = cost_of(con, model, chars + calls * (len(system_prompt("join")) + len(opening(question)) + 200), calls,
                  "join")
    out["chars"] = chars
    return out


def join_cost_of_items(con, model: str, question: str, items: list[dict]) -> dict:
    """Once the chats are read: the joining call(s) for these items, from their own size."""
    if not needs_join(items):
        return cost_of(con, model, 0, 0, "join")
    bs = list(join_batches(question, items))
    out = cost_of(con, model, sum(len(system_prompt("join")) + len(b.user) for b in bs), len(bs), "join")
    out["items"] = len(items)
    return out


JOIN_NOTE = ("Then one call joins the same idea found in several chats into one item, figured here as if every "
             "reading reply came back full. It is part of this run and its cap; if the cap cannot cover it, the items "
             "are shown unjoined and it says so.")


def meaning_plan(conn, question: str, n: int, rec=None, emb=None) -> list[str]:
    ranked = read.rank_sessions(question, n, conn=conn, rec=rec, emb=emb)
    return [r["session_id"] for r in ranked["results"]]


def check_n(n) -> int:
    try:
        n = int(n)
    except (TypeError, ValueError):
        raise ResearchError("Type how many chats the meaning search picks, as a whole number.") from None
    if n < 1:
        raise ResearchError("The meaning search has to pick at least one chat.")
    return n


def estimates(con, conn, question: str, model: str, meaning_n=MEANING_CHATS, rec=None, emb=None) -> dict:
    """Every depth with its estimate before anything runs, and what it can miss. Free: no model call."""
    question = (question or "").strip()
    if not question:
        raise ResearchError("Type the question to research.")
    n = check_n(meaning_n)
    sizes = read.research_sizes(conn)
    by_id = {r["session_id"]: r for r in sizes}
    total, with_summary = len(sizes), sum(r["has_summary"] for r in sizes)
    meaning_ids = meaning_plan(conn, question, n, rec, emb)
    every_ids = [r["session_id"] for r in sizes if r["messages"]]
    summ_rows = [r for r in sizes if r["has_summary"]]
    pick_chars = sum(len(b["text"]) + 2 for b in read.summary_blocks(conn))
    pick_calls = math.ceil(pick_chars / room(question, "pick")) if pick_chars else 0
    pick = cost_of(con, model, pick_chars + pick_calls * (len(system_prompt("pick")) + len(opening(question)) + 200),
                   pick_calls, "pick")
    pick.update(chats=len(summ_rows), chars=pick_chars)
    then = plan_cost(con, model, question, summ_rows)
    meaning_est = plan_cost(con, model, question, [by_id[s] for s in meaning_ids if s in by_id])
    every_est = plan_cost(con, model, question, [by_id[s] for s in every_ids])

    def joining(e):
        return join_estimate(con, model, question, e["calls"], e["chats"])

    depths = [
        {"depth": "meaning", "label": LABELS["meaning"], "meaning_n": n, "plan": meaning_ids,
         "estimate": meaning_est, "join": joining(meaning_est), "join_note": JOIN_NOTE,
         "misses": MISSES["meaning"]},
        {"depth": "summaries", "label": LABELS["summaries"], "plan": [r["session_id"] for r in summ_rows],
         "estimate": pick, "then": then, "join": joining(then), "join_note": JOIN_NOTE,
         "then_note": (f"Then the chats the summaries point at, with their own estimate and your yes first: up to "
                       f"{then['most_usd']} if it picks all {then['chats']}."),
         "misses": MISSES["summaries"].format(with_summary=with_summary, total=total)},
        {"depth": "every", "label": LABELS["every"], "plan": every_ids,
         "estimate": every_est, "join": joining(every_est), "join_note": JOIN_NOTE, "misses": MISSES["every"]},
    ]
    return {"question": question, "model": model, "sessions_total": total, "with_summary": with_summary,
            "depths": depths,
            "covers": "Estimates from the size of the text, before anything runs. About counts four characters a "
                      "token; at most counts two, with every reply at its cap. Meaning search itself is free."}


def remaining(con, conn, run_id: str) -> dict:
    """What going on would read and cost: the plan's chats not yet read whole (or the summaries not yet read)."""
    st = state(con, run_id)
    sizes = {r["session_id"]: r for r in read.research_sizes(conn)}
    if st["step"] == "pick":
        left = [s for s in st["pick_plan"] if s not in set(st["pick_done"])]
        blocks = [b for b in read.summary_blocks(conn) if b["session_id"] in set(left)]
        chars = sum(len(b["text"]) + 2 for b in blocks)
        calls = math.ceil(chars / room(st["question"], "pick")) if chars else 0
        est = cost_of(con, st["model"], chars + calls * (len(system_prompt("pick")) + len(opening(st["question"])) + 200),
                      calls, "pick")
        est.update(chats=len(left), chars=chars)
        return {"step": "pick", "left": left, "estimate": est}
    batches = _rows(con, "SELECT * FROM research_batches WHERE run_id = ? ORDER BY batch_id", (run_id,))
    if st["step"] == "join":
        return {"step": "join", "left": [],
                "estimate": join_cost_of_items(con, st["model"], st["question"], _found(batches))}
    left = st["not_read"]
    est = plan_cost(con, st["model"], st["question"], [sizes[s] for s in left if s in sizes])
    read_before = sum(1 for b in batches if b["step"] == "read")
    return {"step": "read", "left": left, "estimate": est,
            "join": join_estimate(con, st["model"], st["question"], read_before + est["calls"],
                                  len(set(left) | set(st["read_done"]) | set(st["partly_read"])))}


# --- the replies ---------------------------------------------------------------------------------------------------

def parse_lines(text: str) -> tuple[list[dict], list[dict]]:
    """(objects, rejected lines) from a reply of one JSON object per line. NONE and blank lines are nothing."""
    good, bad = [], []
    for raw in (text or "").splitlines():
        line = raw.strip().strip(",")
        if not line or line.upper() == "NONE" or line.startswith("```"):
            continue
        if line.startswith(("- ", "* ")):
            line = line[2:].strip()
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            bad.append({"line": raw[:300], "why": "not one JSON object"})
            continue
        if not isinstance(obj, dict):
            bad.append({"line": raw[:300], "why": "not one JSON object"})
            continue
        good.append(obj)
    return good, bad


def _norm(text: str) -> str:
    return " ".join((text or "").replace("’", "'").replace("“", '"').replace("”", '"').split()).lower()


def check_items(objs: list[dict], b: Batch) -> tuple[list[dict], list[dict]]:
    """Keep an item only when its session and message ids are in the batch it came from. Who said it comes from the
    message's role in harvest.db. The quote is checked word for word against the message (quote_checked)."""
    keep, bad = [], []
    for o in objs:
        sid, mid = str(o.get("session_id") or "").strip(), str(o.get("message_id") or "").strip()
        m = b.messages.get((sid, mid))
        if m is None:
            bad.append({"line": json.dumps(o, ensure_ascii=False)[:300],
                        "why": "names a session and message that were not in what was read"})
            continue
        quote = " ".join(str(o.get("quote") or "").split())
        what = " ".join(str(o.get("what") or "").split()) or "(no name given)"
        keep.append({"what": what[:200], "said_by": m["who"], "session_id": sid, "message_id": mid,
                     "title": m["title"], "platform": m["platform"], "date": (m["created_at"] or "")[:10] or None,
                     "quote": quote if len(quote) <= QUOTE_CHARS else quote[: QUOTE_CHARS - 1].rstrip() + "…",
                     "quote_checked": bool(quote) and _norm(quote.rstrip("…")) in _norm(m["text"])})
    return keep, bad


def check_picks(objs: list[dict], b: Batch) -> tuple[list[dict], list[dict]]:
    keep, bad = [], []
    for o in objs:
        sid = str(o.get("session_id") or "").strip()
        if sid not in b.info:
            bad.append({"line": json.dumps(o, ensure_ascii=False)[:300], "why": "names a session not in what was read"})
            continue
        keep.append({"session_id": sid, "title": b.info[sid]["title"], "why": " ".join(str(o.get("why") or "").split())[:200]})
    return keep, bad


def check_groups(objs: list[dict], b: Batch) -> tuple[list[dict], list[dict]]:
    """Keep a group only when it names two numbers or more from the batch that are not in an earlier group."""
    keep, bad, used = [], [], set()
    for o in objs:
        line = json.dumps(o, ensure_ascii=False)[:300]
        nums = o.get("same")
        if not isinstance(nums, list):
            bad.append({"line": line, "why": "no list of numbers"})
            continue
        got = []
        for v in nums:
            try:
                k = int(str(v).strip().lstrip("#"))
            except ValueError:
                continue
            if k in b.keys and k not in used and k not in got:
                got.append(k)
        if len(got) < 2:
            bad.append({"line": line, "why": "fewer than two numbers from the list that were not already joined"})
            continue
        used.update(got)
        keep.append({"what": " ".join(str(o.get("what") or "").split())[:200], "keys": [b.keys[k] for k in got]})
    return keep, bad


def call(client, provider: str, model: str, b: Batch):
    """One model call, no tools. Returns the response (its .usage goes to the spend store)."""
    from harness import providers
    return providers.call_plain(provider, client, model=model, system=system_prompt(b.step), user=b.user,
                                max_tokens=reply_max(b.step))


def response_text(response) -> str:
    from harness.providers import field as bf
    return "\n".join(bf(blk, "text") or "" for blk in (bf(response, "content") or []) if bf(blk, "type") == "text").strip()


# --- runs: kept in the spend store, insert-only ---------------------------------------------------------------------

def to_cap(value) -> int:
    """The dollar cap he types, in micro-dollars. There is no default: nothing typed is refused."""
    from decimal import Decimal, InvalidOperation

    from harvest_db import spend
    if value is None or str(value).strip() == "":
        raise ResearchError("Type a dollar cap for this run. There is no default, and nothing runs without one.")
    try:
        d = Decimal(str(value).strip().lstrip("$"))
    except InvalidOperation:
        raise ResearchError("Type the cap as a dollar amount, like 2.50.") from None
    if not d.is_finite() or d <= 0:
        raise ResearchError("The cap has to be more than $0.")
    return spend.to_microusd(d)


def new_run(con, *, question: str, depth: str, model: str, plan, estimate: dict, meaning_n: int | None = None,
            run_id: str | None = None) -> str:
    """Write down what the page showed before the yes. Calls nothing."""
    import uuid

    from harvest_db import spend
    if depth not in DEPTHS:
        raise ResearchError("Pick how much it reads: meaning, summaries or every.")
    run_id = run_id or "research-" + uuid.uuid4().hex[:12]
    with con:
        con.execute("INSERT INTO research_runs (run_id, at, question, depth, model, meaning_n, plan_json, estimate_json) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (run_id, spend.now_utc(), question.strip(), depth, model, meaning_n if depth == "meaning" else None,
                     json.dumps(list(plan)), json.dumps(estimate, ensure_ascii=False)))
    return run_id


def _event(con, run_id: str, kind: str, cap: int | None = None, **detail) -> None:
    from harvest_db import spend
    with con:
        con.execute("INSERT INTO research_events (run_id, at, kind, cap_microusd, detail_json) VALUES (?, ?, ?, ?, ?)",
                    (run_id, spend.now_utc(), kind, cap, json.dumps(detail, ensure_ascii=False)))


def approve(con, run_id: str, cap_value) -> dict:
    """His yes, with the cap he typed. The cap covers the whole run, what it spent before a stop included."""
    from harvest_db import spend
    st = state(con, run_id)
    if st["status"] == "finished":
        raise ResearchError("This research is finished. Start a new one to read more.")
    cap = to_cap(cap_value)
    if cap <= st["spent_microusd"]:
        raise ResearchError(f"This research has already spent {st['spent_usd']}, and the cap covers the whole run. "
                            "Type a higher cap to go on.")
    _event(con, run_id, "approved", cap, step=st["step"])
    st = state(con, run_id)
    st["cap_usd"] = spend.usd(cap)
    return st


def _rows(con, sql: str, args) -> list:
    return con.execute(sql, args).fetchall()


def state(con, run_id: str) -> dict:
    """Everything about one run, read from its rows: where it stands, what it found, what it spent, what is not read."""
    from harvest_db import spend
    run = con.execute("SELECT * FROM research_runs WHERE run_id = ?", (run_id,)).fetchone()
    if run is None:
        raise ResearchError("No such research.")
    events = _rows(con, "SELECT * FROM research_events WHERE run_id = ? ORDER BY event_id", (run_id,))
    batches = _rows(con, "SELECT * FROM research_batches WHERE run_id = ? ORDER BY batch_id", (run_id,))
    plan = json.loads(run["plan_json"])
    picked_ev = next((e for e in reversed(events) if e["kind"] == "picked"), None)
    step = "pick" if run["depth"] == "summaries" and picked_ev is None else "read"
    read_plan = json.loads(picked_ev["detail_json"])["session_ids"] if picked_ev else (
        [] if run["depth"] == "summaries" else plan)
    done = {"pick": [], "read": []}
    partly: list[str] = []
    for b in batches:
        for s in json.loads(b["complete_json"]):
            if s not in done[b["step"]]:
                done[b["step"]].append(s)
    for b in batches:
        if b["step"] == "read":
            for s in json.loads(b["session_ids_json"]):
                if s not in done["read"] and s not in partly:
                    partly.append(s)
    skipped, seen_skip = [], set()
    for e in events:
        if e["kind"] == "skipped":
            for x in json.loads(e["detail_json"]).get("sessions", []):
                if x["session_id"] not in seen_skip:
                    seen_skip.add(x["session_id"])
                    skipped.append(x)
    picks, seen_picks, rejected, cut, groups, join_rejected, join_cut, join_shas = [], set(), 0, [], [], 0, 0, set()
    for b in batches:
        found = json.loads(b["found_json"])
        if b["step"] == "join":            # order 032: the groups the joining call made
            groups += found
            join_rejected += len(json.loads(b["rejected_json"]))
            join_cut += b["stop_reason"] == "max_tokens"
            join_shas.add(b["material_sha256"])
            continue
        rejected += len(json.loads(b["rejected_json"]))
        if b["stop_reason"] == "max_tokens":
            cut.append(b["n"])
        if b["step"] == "pick":
            for x in found:
                if x["session_id"] not in seen_picks:
                    seen_picks.add(x["session_id"])
                    picks.append(x)
    found_items = _found(batches)
    items = join_items(found_items, groups)
    spent = sum(b["cost_microusd"] for b in batches)
    hook = con.execute("SELECT COALESCE(SUM(cost_microusd), 0) FROM skill_hooks WHERE page_run = ?",
                       (run_id,)).fetchone()[0]          # order 037: the skill improvement hook, under the same cap
    spent += hook
    caps = [e for e in events if e["kind"] == "approved"]
    cap = caps[-1]["cap_microusd"] if caps else None
    last = next((e for e in reversed(events) if e["kind"] in ("approved", "stopped", "finished", "picked", "error")),
                None)
    status = {"approved": "approved", "stopped": "stopped", "finished": "finished", "picked": "waiting",
              "error": "error"}.get(last["kind"] if last else "", "new")
    stop = json.loads(last["detail_json"]) if last is not None and last["kind"] in ("stopped", "error") else None
    plan_now = plan if step == "pick" else read_plan
    left = [s for s in plan_now if s not in set(done[step]) and s not in seen_skip]
    join_needed = needs_join(found_items)
    join_done = join_needed and all(b.material_sha256 in join_shas for b in join_batches(run["question"], found_items))
    if step == "read" and not left and join_needed and not join_done:
        step = "join"                      # every chat is read; the joining call is next
    joined = [x for x in items if x["joined"] > 1]
    notes = []
    if join_done and joined:
        notes.append(f"{len(joined)} things turned up in more than one place and are shown once each "
                     f"({len(found_items)} places in all). Open one to see every place it was found.")
    elif join_done:
        notes.append("No item was the same idea as another, so none were joined.")
    elif join_needed and step == "join" and status != "finished":
        notes.append("The items are shown unjoined: the same idea found in several chats can show more than once, "
                     "until the joining call is made.")
    elif join_needed and status == "finished":
        notes.append("The items are shown unjoined: this research finished without the joining call.")
    elif join_needed:
        notes.append("The items are joined once every chat is read; until then the same idea can show more than once.")
    if join_cut:
        notes.append("The joining reply reached its length cap, so some of the same idea may still show more than "
                     "once.")
    if join_rejected:
        notes.append(f"{join_rejected} lines of the joining reply were not kept: they named fewer than two items from "
                     "the list, or could not be read.")
    if cut:
        notes.append(f"{len(cut)} replies reached their length cap (batches {', '.join(map(str, cut))}), so things "
                     "found late in those batches may be missing.")
    if rejected:
        notes.append(f"{rejected} lines of the replies were not kept: they named a session or message that was not in "
                     "what was read, or could not be read.")
    if skipped:
        notes.append(f"{len(skipped)} chats had nothing to read (no messages from Todd or the assistant in the clean "
                     "view).")
    by = {"Todd": sum(x["said_by"] == "Todd" for x in items), "Assistant": sum(x["said_by"] == "Assistant" for x in items),
          "Both": sum(x["said_by"] == "Todd and Assistant" for x in items)}
    return {"run_id": run_id, "question": run["question"], "depth": run["depth"], "label": LABELS[run["depth"]],
            "model": run["model"], "meaning_n": run["meaning_n"], "at": run["at"], "status": status, "step": step,
            "estimate": json.loads(run["estimate_json"]),
            "cap_microusd": cap, "cap_usd": spend.usd(cap) if cap else None,
            "spent_microusd": spent, "spent_usd": spend.usd(spent),
            "skill_hook_microusd": hook, "skill_hook_usd": spend.usd(hook),
            "calls": sum(1 for b in batches if b["reused_from"] is None),
            "reused": sum(1 for b in batches if b["reused_from"] is not None),
            "pick_plan": plan if run["depth"] == "summaries" else [], "pick_done": done["pick"], "picked": picks,
            "read_plan": read_plan, "read_done": done["read"], "partly_read": partly,
            "chats_total": len(read_plan), "chats_read": len([s for s in read_plan if s in set(done["read"])]),
            "summaries_total": len(plan) if run["depth"] == "summaries" else 0,
            "summaries_read": len(done["pick"]),
            "not_read": left, "skipped": skipped, "stop": stop,
            "items": items, "said_by": by, "notes": notes, "found_before_join": len(found_items),
            "join": "done" if join_done else "not needed" if not join_needed else "not yet"}


def stored_batch(con, step: str, model: str, question_sha: str, material_sha: str):
    """A batch already read for the same question, prompt, model and material, in any run: used again, at no cost."""
    return con.execute("SELECT * FROM research_batches WHERE step = ? AND prompt = ? AND model = ? AND "
                       "question_sha256 = ? AND material_sha256 = ? AND reused_from IS NULL ORDER BY batch_id LIMIT 1",
                       (step, prompt_name(step), model, question_sha, material_sha)).fetchone()


def _keep_batch(con, run_id: str, b: Batch, model: str, qsha: str, *, reply: str, found, rejected, cost: int = 0,
                stop_reason: str | None = None, tin: int | None = None, tout: int | None = None,
                reused_from: int | None = None) -> None:
    from harvest_db import spend
    with con:
        con.execute(
            "INSERT INTO research_batches (run_id, at, step, n, material_sha256, question_sha256, prompt, model, "
            "session_ids_json, complete_json, reused_from, stop_reason, input_tokens, output_tokens, cost_microusd, "
            "reply_text, found_json, rejected_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (run_id, spend.now_utc(), b.step, b.n, b.material_sha256, qsha, prompt_name(b.step), model,
             json.dumps(b.sessions), json.dumps(b.complete), reused_from, stop_reason, tin, tout, int(cost or 0), reply,
             json.dumps(list(found), ensure_ascii=False), json.dumps(list(rejected), ensure_ascii=False)))


def worst_call(con, model: str, b: Batch) -> int:
    """What this one call could cost at most: the prompt at one token per two characters and a full reply, at the
    long-prompt price if even that worst case passes the model's long-prompt size."""
    from harvest_db import spend
    r = _price(con, model)
    tokens = spend.worst_prompt_tokens(len(system_prompt(b.step)) + len(b.user))
    return spend.cost_microusd(spend.long_prompt_rates(model, r, tokens) or r, tokens, reply_max(b.step))


def go(con, conn, run_id: str, client, provider: str, on_progress=None, should_stop=None) -> dict:
    """Read on from where the run stands, under its cap. `con`: the spend store; `conn`: harvest.db, read-only.
    Stops before a call that could pass the cap, when `should_stop()` says so, or at the end of the step. Once every
    chat is read, the joining call (order 032) joins the same idea found in several chats, under the same cap; if the
    cap cannot cover it, the run stops there with the items unjoined. Returns the state."""
    from harness.providers import field as bf
    from harvest_db import spend
    st = state(con, run_id)
    if st["status"] != "approved" or not st["cap_microusd"]:
        raise ResearchError("This research waits for your yes and a cap before it reads anything.")
    model, question, step, cap = st["model"], st["question"], st["step"], st["cap_microusd"]
    _price(con, model)
    qsha = sha(question)
    have: dict[str, set] = {"pick": set(), "read": set(), "join": set()}
    for r in _rows(con, "SELECT step, material_sha256 FROM research_batches WHERE run_id = ?", (run_id,)):
        have.setdefault(r["step"], set()).add(r["material_sha256"])
    spent = st["spent_microusd"]
    checkers = {"pick": check_picks, "read": check_items, "join": check_groups}

    def progress(b, kind):
        if on_progress:
            on_progress({"step": b.step, "batch": b.n, "kind": kind, "sessions": list(b.sessions),
                         "title": b.info.get(b.sessions[-1], {}).get("title") if b.sessions else None})

    def one(b):
        """One batch: already read, stored, or a call under the cap. Returns the state when the run stops here."""
        nonlocal spent
        msha = b.material_sha256
        if msha in have[b.step]:
            progress(b, "already read")
            return None
        prev = stored_batch(con, b.step, model, qsha, msha)
        if prev is not None:
            _keep_batch(con, run_id, b, model, qsha, reply=prev["reply_text"], found=json.loads(prev["found_json"]),
                        rejected=json.loads(prev["rejected_json"]), stop_reason=prev["stop_reason"],
                        reused_from=prev["batch_id"])
            have[b.step].add(msha)
            progress(b, "stored, no cost")
            return None
        if should_stop is not None and should_stop():
            _event(con, run_id, "stopped", by="you", step=b.step, next_batch=b.n)
            return state(con, run_id)
        worst = worst_call(con, model, b)
        if spent + worst > cap:
            why = (f"The next call could cost up to {spend.usd(worst)}, and with {spend.usd(spent)} spent that could "
                   f"pass the {spend.usd(cap)} cap. It was not made.")
            if b.step == "join":
                why += (" That call joins the same idea found in several chats, so the items are shown unjoined. "
                        "Go on with a higher cap to join them.")
            _event(con, run_id, "stopped", by="cap", step=b.step, spent_microusd=spent, cap_microusd=cap,
                   next_call_most=worst, next_batch=b.n, why=why)
            return state(con, run_id)
        progress(b, "joining" if b.step == "join" else "reading")
        try:
            resp = call(client, provider, model, b)
        except Exception as e:     # nothing was paid for, or the API says so itself; the run keeps what it found
            _event(con, run_id, "error", error=f"{type(e).__name__}: {e}"[:500], step=b.step, next_batch=b.n)
            return state(con, run_id)
        text = response_text(resp)
        objs, bad = parse_lines(text)
        keep, bad2 = checkers[b.step](objs, b)
        usage = bf(resp, "usage")
        cost = spend.log_page_call(con, page_run=run_id, purpose="research_" + b.step, model=model, usage=usage)
        _keep_batch(con, run_id, b, model, qsha, reply=text, found=keep, rejected=bad + bad2, cost=cost,
                    stop_reason=bf(resp, "stop_reason"), tin=spend._tokens(usage, "input_tokens"),
                    tout=spend._tokens(usage, "output_tokens"))
        have[b.step].add(msha)
        spent += cost
        progress(b, "joined" if b.step == "join" else "read")
        return None

    if step == "pick":
        for b in pick_batches(conn, question):
            out = one(b)
            if out is not None:
                return out
        picks = state(con, run_id)["picked"]
        _event(con, run_id, "picked", session_ids=[p["session_id"] for p in picks])
        if not picks:
            _event(con, run_id, "finished", note="No summary pointed at a chat, so no chat was opened.")
        return state(con, run_id)
    if step == "read":
        skipped: list = []
        for b in read_batches(conn, question, st["read_plan"], skipped):
            out = one(b)
            if out is not None:
                return out
        if skipped:
            _event(con, run_id, "skipped", sessions=skipped)
    found = _found(_rows(con, "SELECT * FROM research_batches WHERE run_id = ? ORDER BY batch_id", (run_id,)))
    if needs_join(found):
        for b in join_batches(question, found):
            out = one(b)
            if out is not None:
                return out
    _event(con, run_id, "finished")
    return state(con, run_id)


def runs(con, limit: int = 20) -> list[dict]:
    """The newest research runs, for the page's list."""
    out = []
    for r in _rows(con, "SELECT run_id FROM research_runs ORDER BY at DESC, rowid DESC LIMIT ?", (int(limit),)):
        st = state(con, r["run_id"])
        out.append({k: st[k] for k in ("run_id", "question", "depth", "label", "model", "at", "status", "step",
                                       "spent_usd", "cap_usd", "chats_total", "chats_read")} | {"items": len(st["items"])})
    return out


def document(st: dict) -> dict:
    """What a written file holds: the question, how much was read, and every item with its ids and who said it."""
    import datetime as dt
    now = dt.datetime.now().astimezone()
    notes = [(f"Read: {st['label'].lower()}; {st['chats_read']} of {st['chats_total']} chats read whole. "
              f"Spent {st['spent_usd']} with {st['model']}.")]
    if st["not_read"]:
        notes.append(f"Not read: {len(st['not_read'])} chats of the plan.")
    notes += st["notes"]
    return {"title": "Harvest research", "question": st["question"], "written": now.strftime("%Y-%m-%d %H:%M %Z").strip(),
            "model": st["model"], "answer": None, "sources": [], "results": [], "heading": "Found",
            "stem": "harvest-research", "notes": notes, "items": st["items"]}
