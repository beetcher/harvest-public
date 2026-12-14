"""Hard Search (order 022): from a confirmed topic, a chase across all of Harvest, step by step. No web framework here,
so the tests run without Flask.

Todd's words: "once you find the topic and confirm, then I want to do a hard seek across the entire tapestry of
messages ... it could be in different platforms ... You want Hard Search for all signal!" and "without asking you get
the bundle by time and proxmity ... You look forward and back in a session and across platforms in same window" and
"7 days each way to start." and "dollar amount. $1."

How a chase goes:
    1. Todd picks one or more results and confirms them (the topic).
    2. The starting bundle, without asking and free: the picked messages' time, 7 days back and 7 days forward, every
       session on both platforms, ChatGPT and Claude. Inside that window: the picked sessions' own chunks (forward and
       back in the session) and the chunks related to the topic in any other session.
    3. Then step by step, over all time: each step shows what it found and offers the next pursuits. Nothing runs on
       by itself. Free pursuits run when picked; a paid one shows its cost and asks first.
    4. The limit: a dollar amount per chase, $1 to start, editable. A paid step that could pass it does not run and
       says so. The chase's model calls go to the spend store under the search's page run.
    5. Timeline (every hit in date order) and related chats (sessions near in meaning). Every line carries its
       session id and message ids.

Only the exchange stream is searched (not the summaries), so every hit names the messages it came from.

How a next pursuit is found (the builder's choice, order 022's "Readings"; Todd's to change):
    - the topic itself over all time (free)
    - side threads: words from the hits found so far that are rare in the whole library (free)
    - other phrasings: one model call writes other ways the topic may have been put, each searched over all time (paid)

Related to the topic, in any one step (builder's choice, open for Todd): a session matches a topic word by keyword, or
is among the MEANING_SESSIONS nearest by meaning; at most STEP_SESSIONS sessions per step, best first.
"""

import datetime as dt
import math
import re
import secrets
import sqlite3

import numpy as np

import config
from harvest_db import read

WINDOW_DAYS = 7               # Todd: "7 days each way to start."
LIMIT_USD = 1.00              # Todd: "dollar amount. $1." The starting figure in the box, per chase.
STREAM = "exchange"
POOL = 200                    # chunks taken from the meaning ranking, as the library's own search does
STEP_SESSIONS = 20            # builder's choice, open for Todd: most sessions one step brings back
MEANING_SESSIONS = 5          # builder's choice, open for Todd: sessions found by meaning alone that count as related
KEYWORD_ROWS = 5000           # keyword rows read per search, best first
OFFER_TERMS = 5               # builder's choice, open for Todd: side threads offered after a step
RELATED_N = 10                # builder's choice, open for Todd: related chats shown
PROMPT = "hardsearch_v1"
PHRASINGS_MAX = 5             # builder's choice: phrasings the paid step asks for
PHRASINGS_MATERIAL_CHARS = 8000   # builder's choice: hit snippets sent with the topic
PHRASINGS_MAX_TOKENS = 400    # builder's choice: the reply cap of the one paid call
SNIPPET = 240
DAY = 86400.0

STOP = set("""a about above after again all also am an and any are as at be because been before being below between
both but by can could did do does doing done down during each else even ever every few for from further get gets got
had has have having he her here hers him his how i if in into is it its just know let like made make many may me
might more most much must my need no nor not now of off on once one only or other our out over own please really
same say said see she should since so some still such than that the their them then there these they thing things
think this those through to too under until up us use used using very want was way we well were what when where
which while who whom why will with would yes yet you your yours ok okay sure thanks thank right also going""".split())
WORD = re.compile(r"[^\W_][\w\-']*[^\W_]|[^\W_]", re.UNICODE)


class ChaseError(Exception):
    """Something the person can fix or should know; the page shows the text."""


# --- the library's vectors ------------------------------------------------------------------------------------------

class Library:
    """Every exchange chunk with its vector and its time (its messages' first and last), for one recipe and model.
    Read once per step: nothing is kept between steps."""

    def __init__(self, conn, rec, emb):
        self.conn, self.rec, self.emb = conn, rec, emb
        rows = conn.execute(
            "SELECT c.chunk_key, c.session_key, e.vector, MIN(m.created_epoch), MAX(m.created_epoch) "
            "FROM chunks c JOIN embeddings e ON e.chunk_key = c.chunk_key AND e.model_id = ? "
            "LEFT JOIN chunk_messages cm ON cm.chunk_key = c.chunk_key "
            "LEFT JOIN messages m ON m.message_key = cm.message_key "
            "WHERE c.recipe = ? AND c.stream = ? GROUP BY c.chunk_key ORDER BY c.chunk_key",
            (emb.model_id, rec["name"], STREAM)).fetchall()
        self.keys = np.array([r[0] for r in rows], dtype=np.int64)
        self.skeys = np.array([r[1] for r in rows], dtype=np.int64)
        self.mat = (np.vstack([np.frombuffer(r[2], dtype="<f4") for r in rows]) if rows
                    else np.zeros((0, getattr(emb, "dim", 1)), dtype=np.float32))
        nan = float("nan")
        self.t0 = np.array([r[3] if r[3] is not None else nan for r in rows], dtype=np.float64)
        self.t1 = np.array([r[4] if r[4] is not None else nan for r in rows], dtype=np.float64)
        self.index = {int(k): i for i, k in enumerate(self.keys)}

    def encode(self, text: str) -> np.ndarray:
        from harvest_db import embed
        return embed.normalize(self.emb.encode([self.emb.query_prefix + text]))[0]

    def in_window(self, lo: float | None, hi: float | None) -> np.ndarray:
        """True for chunks with a message inside [lo, hi]. No window: every chunk."""
        if lo is None or hi is None:
            return np.ones(len(self.keys), dtype=bool)
        with np.errstate(invalid="ignore"):
            return (self.t1 >= lo) & (self.t0 <= hi)

    def vectors_of(self, chunk_keys) -> np.ndarray:
        idx = [self.index[k] for k in chunk_keys if k in self.index]
        return self.mat[idx] if idx else self.mat[:0]


def _unit(v: np.ndarray) -> np.ndarray:
    n = float(np.linalg.norm(v))
    return v / n if n else v


def terms_of(text: str) -> list[str]:
    """The words of a text worth a keyword search: no stopwords, no single letters, no bare numbers. Lower case."""
    out = []
    for w in WORD.findall(text or ""):
        w = w.lower().strip("'-")
        if len(w) < 3 or w in STOP or w.isdigit():
            continue
        if w not in out:
            out.append(w)
    return out


def _fts(terms: list[str]) -> str | None:
    words = [w for t in terms for w in re.findall(r"[^\W_]+", t)]
    return " OR ".join(f'"{w}"' for w in dict.fromkeys(words)) if words else None


def rank(lib: Library, qvec: np.ndarray, terms: list[str], lo: float | None = None, hi: float | None = None,
         n_sessions: int = STEP_SESSIONS) -> list[dict]:
    """Sessions related to a query, best first: [{session_key, chunks: [chunk_key], by: {...}}].

    Related: a keyword match on one of `terms`, or among the MEANING_SESSIONS nearest by meaning. Fused by reciprocal
    rank, as the library's search does. Only chunks inside [lo, hi] when a window is given."""
    ok = lib.in_window(lo, hi)
    sessions: dict[int, dict] = {}

    def entry(skey):
        return sessions.setdefault(skey, {"session_key": skey, "score": 0.0, "by": set(), "chunks": [],
                                          "first": len(sessions)})

    if len(lib.keys) and ok.any():                       # meaning
        scores = lib.mat @ qvec.astype(np.float32)
        scores = np.where(ok, scores, -np.inf)
        top = [i for i in np.argsort(-scores, kind="stable")[:POOL] if np.isfinite(scores[i])]
        seen: list[int] = []
        for i in top:
            skey = int(lib.skeys[i])
            if skey not in seen:
                if len(seen) >= MEANING_SESSIONS:
                    continue
                seen.append(skey)
                e = entry(skey)
                e["score"] += 1.0 / (60 + len(seen))
                e["by"].add("meaning")
            sessions[skey]["chunks"].append(int(lib.keys[i]))
    q = _fts(terms)
    if q:                                                 # keyword
        try:
            rows = lib.conn.execute("SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ? "
                                    "ORDER BY bm25(chunks_fts), rowid LIMIT ?", (q, KEYWORD_ROWS)).fetchall()
        except sqlite3.OperationalError:      # a query FTS can't take: no keyword hits, never a broken step
            rows = []
        seen = []
        for (ck,) in rows:
            i = lib.index.get(int(ck))
            if i is None or not ok[i]:
                continue
            skey = int(lib.skeys[i])
            if skey not in seen:
                seen.append(skey)
                e = entry(skey)
                e["score"] += 1.0 / (60 + len(seen))
            e = sessions[skey]
            e["by"].add("keyword")
            if int(ck) not in e["chunks"]:
                e["chunks"].append(int(ck))
    out = sorted(sessions.values(), key=lambda e: (-e["score"], e["first"]))[:n_sessions]
    return out


# --- lines: one per chunk, with its session and message ids -----------------------------------------------------------

def _chunked(seq, n=900):
    seq = list(seq)
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def lines_for(conn, chunk_keys) -> dict[int, dict]:
    """{chunk_key: line}. A line: session id, title, platform, message ids, its first message's time, a snippet."""
    out: dict[int, dict] = {}
    keys = list(dict.fromkeys(int(k) for k in chunk_keys))
    for part in _chunked(keys):
        q = ",".join("?" * len(part))
        for r in conn.execute(
                f"SELECT c.chunk_key, c.chunk_id, c.text, s.platform, s.platform_session_id, s.title "
                f"FROM chunks c JOIN sessions s ON s.session_key = c.session_key WHERE c.chunk_key IN ({q})", part):
            text = " ".join((r["text"] or "").split())
            out[r["chunk_key"]] = {"chunk_id": r["chunk_id"], "session_id": r["platform_session_id"],
                                   "title": r["title"] or "(untitled)", "platform": r["platform"],
                                   "message_ids": [], "at": None, "epoch": None,
                                   "snippet": text[:SNIPPET] + ("..." if len(text) > SNIPPET else "")}
        for r in conn.execute(
                f"SELECT cm.chunk_key, m.platform_message_id, m.created_at, m.created_epoch FROM chunk_messages cm "
                f"JOIN messages m ON m.message_key = cm.message_key WHERE cm.chunk_key IN ({q}) "
                f"ORDER BY m.seq IS NULL, m.seq, m.message_key", part):
            line = out.get(r["chunk_key"])
            if line is None:
                continue
            line["message_ids"].append(r["platform_message_id"])
            if r["created_epoch"] is not None and (line["epoch"] is None or r["created_epoch"] < line["epoch"]):
                line["epoch"], line["at"] = r["created_epoch"], r["created_at"]
    return out


def _iso(epoch: float) -> str:
    return dt.datetime.fromtimestamp(epoch, dt.timezone.utc).isoformat(timespec="seconds")


def _usd(micro: int | None) -> str | None:
    from harvest_db import spend
    return None if micro is None else spend.usd(micro)


def to_micro(dollars) -> int:
    """A limit typed in the box, as micro-dollars. Refuses anything that is not a number of 0 or more."""
    try:
        v = float(dollars)
    except (TypeError, ValueError):
        raise ChaseError("The limit must be a dollar amount, like 1 or 0.50.") from None
    if not math.isfinite(v) or v < 0:
        raise ChaseError("The limit must be a dollar amount of 0 or more.")
    return round(v * 1_000_000)


# --- the chase ----------------------------------------------------------------------------------------------------------

class Chase:
    """One Hard Search: the confirmed topic, the window, every step, every hit, and the limit. Kept in the page's
    memory for one browser session (lost when the server stops)."""

    def __init__(self, question: str, picks: list[dict], run: str, limit_usd=LIMIT_USD):
        self.id = secrets.token_hex(6)
        self.question = (question or "").strip()
        self.picks = picks
        self.run = run
        self.limit = to_micro(limit_usd)
        self.purpose = f"hardsearch {self.id}"    # how the spend store tells this chase's calls apart
        self.window: tuple[float, float] | None = None
        self.topic_vec: np.ndarray | None = None
        self.topic_terms: list[str] = []
        self.steps: list[dict] = []
        self.found: dict[int, dict] = {}         # chunk_key -> line (with the step that found it)
        self.pursued: set[str] = set()

    # -- the starting bundle --

    def start(self, conn, rec, emb) -> dict:
        lib = Library(conn, rec, emb)
        picked_keys, epochs, picked_sessions = [], [], []
        for p in self.picks:
            s = read.session(conn, p.get("session_id") or "")
            if s is None:
                raise ChaseError(f"No session {p.get('session_id')}.")
            picked_sessions.append(s["session_key"])
            ids = [str(m) for m in (p.get("message_ids") or []) if m]
            rows = conn.execute(
                f"SELECT message_key, created_epoch FROM messages WHERE session_key = ? AND platform_message_id IN "
                f"({','.join('?' * len(ids))})", [s["session_key"]] + ids).fetchall() if ids else []
            if not rows:     # a result that matched on its summary names no message: the whole session's time
                rows = conn.execute("SELECT message_key, created_epoch FROM messages WHERE session_key = ?",
                                    (s["session_key"],)).fetchall()
            epochs += [r["created_epoch"] for r in rows if r["created_epoch"] is not None]
            mkeys = [r["message_key"] for r in rows]
            for part in _chunked(mkeys):
                picked_keys += [r[0] for r in conn.execute(
                    f"SELECT DISTINCT cm.chunk_key FROM chunk_messages cm JOIN chunks c ON c.chunk_key = cm.chunk_key "
                    f"WHERE c.recipe = ? AND c.stream = ? AND cm.message_key IN ({','.join('?' * len(part))})",
                    [rec["name"], STREAM] + part)]
        if not epochs:
            raise ChaseError("The picked results have no dated messages, so there is no window to start from.")
        lo, hi = min(epochs) - WINDOW_DAYS * DAY, max(epochs) + WINDOW_DAYS * DAY
        self.window = (lo, hi)
        parts = [lib.encode(self.question)] if self.question else []
        vecs = lib.vectors_of(picked_keys)
        if len(vecs):
            parts.append(_unit(vecs.mean(axis=0)))
        if not parts:
            raise ChaseError("Nothing to search with: no question and no vectors for the picked results.")
        self.topic_vec = _unit(np.mean(parts, axis=0))
        self.topic_terms = terms_of(self.question)
        groups = rank(lib, self.topic_vec, self.topic_terms, lo, hi)
        keys = [k for g in groups for k in g["chunks"]]
        ok = lib.in_window(lo, hi)                       # forward and back in the picked sessions, inside the window
        for i in np.nonzero(ok & np.isin(lib.skeys, picked_sessions))[0]:
            keys.append(int(lib.keys[i]))
        return self._record(conn, "start", f"Starting bundle: {WINDOW_DAYS} days each way, both platforms", keys,
                            free=True, cost=0)

    # -- steps --

    def _record(self, conn, kind: str, label: str, chunk_keys, free: bool, cost: int, extra=None) -> dict:
        n = len(self.steps) + 1
        lines = lines_for(conn, chunk_keys)
        new = []
        for k, line in lines.items():
            if k in self.found:
                continue
            line["step"] = n
            self.found[k] = line
            new.append(line)
        new.sort(key=lambda x: (x["epoch"] is None, x["epoch"] or 0, x["session_id"]))
        step = {"n": n, "kind": kind, "label": label, "free": free, "cost_microusd": cost, "cost_usd": _usd(cost),
                "new": new, "seen_again": len(lines) - len(new),
                "sessions_new": len({x["session_id"] for x in new})}
        if extra:
            step.update(extra)
        self.steps.append(step)
        return step

    def _fresh(self, groups: list[dict]) -> list[dict]:
        """The best STEP_SESSIONS sessions that bring at least one hit not found yet: sessions already chased in
        full don't use up a step's room."""
        return [g for g in groups if any(k not in self.found for k in g["chunks"])][:STEP_SESSIONS]

    def offers(self, conn) -> list[dict]:
        """What can be chased next. Free ones run when picked; the paid one asks first."""
        out = []
        if "topic" not in self.pursued:
            out.append({"id": "topic", "kind": "topic", "paid": False,
                        "label": "The topic over all time, both platforms"})
        for t in self.side_threads(conn):
            out.append({"id": "term:" + t, "kind": "term", "paid": False, "term": t,
                        "label": f"Side thread: “{t}” over all time"})
        out.append({"id": "phrasings", "kind": "phrasings", "paid": True,
                    "label": "Ask the model for other ways the topic was put, then search each over all time"})
        return out

    def side_threads(self, conn) -> list[str]:
        """Words that recur in the hits found so far and are rare in the whole library, not chased yet."""
        per_session: dict[str, set] = {}
        for line in self.found.values():
            per_session.setdefault(line["session_id"], set()).update(terms_of(line["snippet"]))
        counts: dict[str, int] = {}
        for words in per_session.values():
            for w in words:
                counts[w] = counts.get(w, 0) + 1
        skip = set(self.topic_terms) | {p.split(":", 1)[1] for p in self.pursued if p.startswith("term:")}
        cands = sorted((w for w in counts if w not in skip and not w.isdigit()),
                       key=lambda w: (-counts[w], w))[:40]
        total = conn.execute("SELECT COUNT(*) FROM chunks WHERE stream = ?", (STREAM,)).fetchone()[0] or 1
        scored = []
        for w in cands:
            try:
                df = conn.execute("SELECT COUNT(*) FROM chunks_fts WHERE chunks_fts MATCH ?", (_fts([w]),)).fetchone()[0]
            except sqlite3.OperationalError:   # a word FTS can't take is not offered
                continue
            scored.append((counts[w] * math.log((1 + total) / (1 + df)), w))
        scored.sort(key=lambda x: (-x[0], x[1]))
        return [w for s, w in scored[:OFFER_TERMS] if s > 0]

    def free_step(self, conn, rec, emb, offer_id: str) -> dict:
        lib = Library(conn, rec, emb)
        if offer_id == "topic":
            if "topic" in self.pursued:
                raise ChaseError("The topic has already been chased over all time.")
            self.pursued.add("topic")
            groups = self._fresh(rank(lib, self.topic_vec, self.topic_terms, n_sessions=len(lib.keys) or 1))
            return self._record(conn, "topic", "The topic over all time, both platforms",
                                [k for g in groups for k in g["chunks"]], free=True, cost=0)
        if offer_id.startswith("term:"):
            term = offer_id.split(":", 1)[1].strip().lower()
            if not term or f"term:{term}" in self.pursued:
                raise ChaseError("That side thread has already been chased.")
            self.pursued.add(f"term:{term}")
            groups = self._fresh(rank(lib, lib.encode(term), [term], n_sessions=len(lib.keys) or 1))
            return self._record(conn, "term", f"Side thread: “{term}” over all time",
                                [k for g in groups for k in g["chunks"]], free=True, cost=0)
        raise ChaseError("No such pursuit.")

    # -- the paid step: other phrasings --

    def phrasings_material(self) -> str:
        parts = [f"Topic: {self.question}", "", "What has been found so far (snippets):"]
        used = sum(len(p) for p in parts)
        for line in sorted(self.found.values(), key=lambda x: (x["step"], x["epoch"] or 0)):
            s = f"- {line['snippet']}"
            if used + len(s) > PHRASINGS_MATERIAL_CHARS:
                break
            parts.append(s)
            used += len(s)
        return "\n".join(parts)

    @property
    def hook_purpose(self) -> str:
        """Order 037: the skill improvement hook's calls after this chase's paid steps, under the same limit."""
        return self.purpose + " skill_hook"

    def spent(self, con) -> int:
        return con.execute("SELECT COALESCE(SUM(cost_microusd), 0) FROM page_calls WHERE page_run = ? AND purpose IN "
                           "(?, ?)", (self.run, self.purpose, self.hook_purpose)).fetchone()[0]

    def check_paid(self, con, model: str, material: str) -> dict:
        """The estimate of the one call and whether it fits under the limit. Calls nothing."""
        from frontend import grid
        est = grid.estimate(con, model, len(system_prompt()) + len(material), PHRASINGS_MAX_TOKENS, 1)
        spent = self.spent(con)
        est.update(calls=1, spent_microusd=spent, spent_usd=_usd(spent), limit_microusd=self.limit,
                   limit_usd=_usd(self.limit),
                   covers="This estimate covers the one call that writes the phrasings, at its longest reply. "
                          "Searching them costs nothing.")
        if not est["priced"]:
            est["fits"] = False
            est["why_not"] = (f"There is no price for {model} in the price book, so this step can't be checked "
                              "against your limit. It did not run.")
        elif spent + est["first_call_microusd"] > self.limit:
            est["fits"] = False
            est["why_not"] = (f"This step could cost up to {est['first_call_usd']}, and this chase has spent "
                              f"{_usd(spent)} of its {_usd(self.limit)} limit. It did not run. Raise the limit to "
                              "run it.")
        else:
            est["fits"] = True
        return est

    def paid_step(self, conn, rec, emb, text: str, cost: int) -> dict:
        """Search every phrasing the model wrote, over all time, as one step."""
        self.pursued.add("phrasings")
        phr = parse_phrasings(text)
        lib = Library(conn, rec, emb)
        keys = []
        for p in phr:
            keys += [k for g in self._fresh(rank(lib, lib.encode(p), terms_of(p), n_sessions=len(lib.keys) or 1))
                     for k in g["chunks"]]
        return self._record(conn, "phrasings", "Other phrasings over all time", keys, free=False, cost=cost,
                            extra={"phrasings": phr})

    # -- views --

    def timeline(self) -> list[dict]:
        """Every hit of the chase in date order (undated last)."""
        return sorted(self.found.values(), key=lambda x: (x["epoch"] is None, x["epoch"] or 0, x["session_id"]))

    def related(self, conn, rec, emb, n: int = RELATED_N) -> list[dict]:
        """Sessions near in meaning to everything found, not found yet: by each session's mean chunk vector."""
        lib = Library(conn, rec, emb)
        if not len(lib.keys):
            return []
        mine = lib.vectors_of(self.found.keys())
        centre = _unit(mine.mean(axis=0)) if len(mine) else self.topic_vec
        found_sessions = {line["session_id"] for line in self.found.values()}
        uniq, inv = np.unique(lib.skeys, return_inverse=True)
        sums = np.zeros((len(uniq), lib.mat.shape[1]), dtype=np.float64)
        np.add.at(sums, inv, lib.mat)
        norms = np.linalg.norm(sums, axis=1)
        norms[norms == 0] = 1
        scores = (sums / norms[:, None]) @ centre
        out = []
        for j in np.argsort(-scores, kind="stable"):
            skey = int(uniq[j])
            idx = np.nonzero(lib.skeys == skey)[0]
            best = int(lib.keys[idx[np.argmax(lib.mat[idx] @ centre)]])
            line = lines_for(conn, [best]).get(best)
            if line is None or line["session_id"] in found_sessions:
                continue
            line["closeness"] = round(float(scores[j]), 4)
            out.append(line)
            if len(out) >= n:
                break
        return out

    def state(self, con, conn) -> dict:
        spent = self.spent(con)
        lo, hi = self.window or (None, None)
        return {"id": self.id, "question": self.question, "run": self.run,
                "picks": self.picks,
                "window": {"days_each_way": WINDOW_DAYS, "from": _iso(lo) if lo else None,
                           "to": _iso(hi) if hi else None},
                "limit_microusd": self.limit, "limit_usd": _usd(self.limit),
                "spent_microusd": spent, "spent_usd": _usd(spent),
                "steps": self.steps, "timeline": self.timeline(),
                "found": {"lines": len(self.found), "sessions": len({x["session_id"] for x in self.found.values()}),
                          "platforms": sorted({x["platform"] for x in self.found.values() if x["platform"]})},
                "offers": self.offers(conn)}


# --- the model call for other phrasings ------------------------------------------------------------------------------

def system_prompt() -> str:
    return config.prompt_path(PROMPT).read_text()


def parse_phrasings(text: str) -> list[str]:
    """One phrasing per line, any list marks dropped, at most PHRASINGS_MAX, no repeats."""
    out = []
    for line in (text or "").splitlines():
        line = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s*", "", line).strip().strip('"').strip()
        if line and line.lower() not in (x.lower() for x in out):
            out.append(line[:200])
        if len(out) >= PHRASINGS_MAX:
            break
    return out


def call(client, provider: str, model: str, material: str):
    """The one paid call. Returns the response (its .usage goes to the spend store)."""
    from harness import providers
    return providers.call_plain(provider, client, model=model, system=system_prompt(), user=material,
                                max_tokens=PHRASINGS_MAX_TOKENS)


def response_text(response) -> str:
    from harness.providers import field as bf
    return "\n".join(bf(b, "text") or "" for b in (bf(response, "content") or []) if bf(b, "type") == "text").strip()
