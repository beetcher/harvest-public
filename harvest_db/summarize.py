"""Order 004: the session summarizer, over harvest.db since order 017 (moved from stn/summarize.py).
Everything except the spending is free; only run() calls a model.

    estimate(con)         what a run would read and roughly cost, in tokens. Calls nothing.
    dry_run(inputs)       builds every window prompt and checks sizes. Calls nothing.
    run(con, model, ...)  calls the model, validates, stores through summaries.add_summary. Resumable.

Order 005: every request goes through a spend.Meter, which reuses a stored ok reply, refuses a call that could pass
the campaign's dollar cap (worst case: one token per two characters and a full reply), and writes each request's
usage, price and cost to the spend store the moment it returns.

Order 006: each finished session goes to the spend store's results table first (committed), then into harvest.db
(harvest_db.summaries.add_summary, source = the model id), so harvest.db is never the only copy of a paid summary;
`python -m harvest_db.summaries` lands any result harvest.db lacks.

A session's summary is a top line and topics, each topic pointing at the messages it covers (decisions 13, 14,
16). The model cites the [seq] numbers it was shown; the code checks every number, retries once with a note of
what was wrong, and maps the numbers to the messages' export ids before storing. A session too long for one call
is read in windows and the window results are merged by a second call that sees only the window summaries, never
message text; the code (not the model) builds each merged topic's messages from the window topics it combines.

Counts only: nothing printed, logged or reported here holds message text, titles or summary text. The key lives
only in .env, and anthropic is imported only inside AnthropicSummaryModel, so importing this module needs neither.
"""

import datetime as dt
import json
import math
import os
import re
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

import config
from common.errors import ConfigError, HarvestError
from harvest_db import spend, summaries, summary_needs
from harvest_db import summarize_input as si
from harvest_db import summarize_prompt as sp

RECIPE = sp.RECIPE
WINDOW_MAX_TOKENS = 16_000   # a cap on one reply, not what a reply is expected to use (see OUT_TOKENS_*)
MERGE_MAX_TOKENS = 16_000
PILOT_SESSIONS = 20          # the pilot the estimate also prices (--sample 20)
LOG_NAME = "summarize-log.jsonl"
PLATFORMS = {"chatgpt": "chatgpt", "anthropic": "claude", "claude": "claude"}   # --platform -> harvest.db's name


class ModelCallError(HarvestError):
    """A model call raised. The run stops; what was stored before it stays, and a rerun finishes the rest."""


# --- the model client ----------------------------------------------------------------------------------

class SummaryModel(Protocol):
    model_id: str

    def complete(self, system: str, user: str, max_tokens: int) -> tuple[str, dict]:
        """(reply text, usage). Usage holds the API's own figures: input_tokens, output_tokens,
        cache_creation_tokens, cache_read_tokens (None when the API gave none), usage_json (the whole usage object),
        stop_reason, request_id and model (the id the API echoed)."""


def resolve_model(name: str) -> str:
    """--model: a short name from config.MODELS (haiku, sonnet) or a full Claude model id."""
    model_id = config.MODELS.get(name, name)
    if config.provider_for(model_id) != "anthropic" or not model_id.startswith("claude-"):
        raise ConfigError(f"The summarizer runs on Anthropic models only: use haiku, sonnet or a full claude- id, "
                          f"not {name!r}.")
    return model_id


class AnthropicSummaryModel:
    """The real adapter. Reads ANTHROPIC_API_KEY from .env (config.ENV_FILE) the way harvest_db/distill.py does.

    Never prints, logs or stores the key. Effort is low (reading and summarizing, not hard reasoning). No
    temperature is sent: the current Haiku and Sonnet models refuse a non-default temperature with a 400."""

    def __init__(self, model: str = "haiku", effort: str | None = "low"):
        self.model_id = resolve_model(model)
        self.effort = effort
        from dotenv import load_dotenv

        load_dotenv(config.ENV_FILE)
        if not os.environ.get("ANTHROPIC_API_KEY"):
            raise ConfigError("ANTHROPIC_API_KEY is not set in .env, so the summarizer can't call a model. "
                              "Put it in .env, never on the command line.")
        import anthropic

        self._client = anthropic.Anthropic()

    def __repr__(self) -> str:
        return f"AnthropicSummaryModel({self.model_id!r})"

    def complete(self, system: str, user: str, max_tokens: int) -> tuple[str, dict]:
        kwargs = {"output_config": {"effort": self.effort}} if self.effort else {}
        r = self._client.messages.create(model=self.model_id, max_tokens=max_tokens, system=system,
                                         messages=[{"role": "user", "content": user}], **kwargs)
        text = "" if r.stop_reason == "refusal" else \
            "".join(b.text for b in r.content if getattr(b, "type", None) == "text")
        return text, usage_from_response(r)


def usage_from_response(r) -> dict:
    """The SDK's names (anthropic 2.14.0): usage.input_tokens, usage.output_tokens, usage.cache_creation_input_tokens,
    usage.cache_read_input_tokens; message.stop_reason, message.model, and message._request_id (the request-id header,
    req_...), falling back to message.id (msg_...) when the header is missing. A missing cache field stays None."""
    u = r.usage
    try:
        usage_json = json.dumps(u.model_dump(mode="json"), sort_keys=True)
    except Exception:
        usage_json = None
    return {"input_tokens": getattr(u, "input_tokens", None), "output_tokens": getattr(u, "output_tokens", None),
            "cache_creation_tokens": getattr(u, "cache_creation_input_tokens", None),
            "cache_read_tokens": getattr(u, "cache_read_input_tokens", None), "usage_json": usage_json,
            "stop_reason": getattr(r, "stop_reason", None),
            "request_id": getattr(r, "_request_id", None) or getattr(r, "id", None),
            "model": getattr(r, "model", None)}


SHOWN_RE = re.compile(r"^\[(\d+)\] (?:User|Assistant): ", re.M)
LABEL_RE = re.compile(r"^(w(\d+)\.t(\d+)): ", re.M)
FAKE_WORD = "quokkatopic"   # appears only in what the fake model writes, so a test can search for it


def fake_error(usage: dict | None = None) -> RuntimeError:
    """What the fake raises when told to; it can carry usage, as a real API error sometimes does."""
    e = RuntimeError("fake model failure")
    e.usage = usage or {}
    return e


class FakeSummaryModel:
    """Deterministic, no network. A window reply has one topic per ten shown messages, citing the first and
    last of each ten; a merge reply groups the window topics by topic number. Calls are counted from 1, and
    each misbehaviour names the call numbers it applies to.

    Usage (order 005) has the real adapter's shape. Input tokens are characters / 4 times input_scale (1.6 makes the
    fake report more than the estimate), output tokens are the reply's characters / 4 times output_scale, cache
    tokens are what cache_creation / cache_read say (None by default, as when the API sends none), and
    error_usage is the usage a raise carries."""

    effort = None

    def __init__(self, model_id: str = "fake-summary-model", bad_json_on=(), unshown_number_on=(),
                 empty_top_line_on=(), too_many_topics_on=(), raise_on: int | None = None,
                 merge_drop_last: bool = False, respond: Callable | None = None, input_scale: float = 1.0,
                 output_scale: float = 1.0, cache_creation: int | None = None, cache_read: int | None = None,
                 error_usage: dict | None = None, refuse_on=()):
        self.model_id = model_id
        self.bad_json_on, self.unshown_number_on = set(bad_json_on), set(unshown_number_on)
        self.empty_top_line_on, self.too_many_topics_on = set(empty_top_line_on), set(too_many_topics_on)
        self.raise_on, self.merge_drop_last, self.respond = raise_on, merge_drop_last, respond
        self.input_scale, self.output_scale = input_scale, output_scale
        self.cache_creation, self.cache_read, self.error_usage = cache_creation, cache_read, error_usage
        self.refuse_on = set(refuse_on)
        self.calls = 0
        self.prompts: list[tuple[str, str]] = []

    def complete(self, system: str, user: str, max_tokens: int) -> tuple[str, dict]:
        self.calls += 1
        n = self.calls
        self.prompts.append((system, user))
        if self.raise_on == n:
            raise fake_error(self.error_usage)
        text = self._text(n, system, user)
        tin = math.ceil((len(system) + len(user)) // 4 * self.input_scale)
        tout = max(1, math.ceil(len(text) // 4 * self.output_scale))
        usage = {"input_tokens": tin, "output_tokens": tout, "cache_creation_tokens": self.cache_creation,
                 "cache_read_tokens": self.cache_read, "stop_reason": "refusal" if n in self.refuse_on else "end_turn",
                 "request_id": f"req_fake_{n}", "model": self.model_id}
        usage["usage_json"] = json.dumps({k: usage[k] for k in ("input_tokens", "output_tokens", "cache_creation_tokens",
                                                                 "cache_read_tokens")}, sort_keys=True)
        return ("" if n in self.refuse_on else text), usage

    def _text(self, n: int, system: str, user: str) -> str:
        if self.respond is not None:
            return self.respond(n, system, user)
        if n in self.bad_json_on:
            return "this is not json {"
        obj = self._merge(user) if system == sp.MERGE_SYSTEM else self._window(user)
        if n in self.empty_top_line_on:
            obj["top_line"] = ""
        if n in self.too_many_topics_on:
            obj["topics"] = [dict(obj["topics"][0], title=f"Topic {i}") for i in range(sp.MAX_TOPICS + 1)]
        if n in self.unshown_number_on:
            if "from" in obj["topics"][0]:
                obj["topics"][0]["from"].append("w99.t99")
            else:
                obj["topics"][0]["messages"].append(10_000_000)
        return "```json\n" + json.dumps(obj) + "\n```" if n % 2 else json.dumps(obj)

    @staticmethod
    def _window(user: str) -> dict:
        seqs = [int(x) for x in SHOWN_RE.findall(user)]
        topics = []
        for i in range(0, len(seqs), 10):
            chunk = seqs[i:i + 10]
            msgs = [chunk[0]] if len(chunk) == 1 else [chunk[0], chunk[-1]]
            topics.append({"title": f"Part {i // 10 + 1}", "text": f"Fake {FAKE_WORD} notes on {len(chunk)} messages.",
                           "messages": msgs, "subtopics": []})
        return {"top_line": f"Fake summary of {len(seqs)} shown messages.", "topics": topics[:sp.MAX_TOPICS]}

    def _merge(self, user: str) -> dict:
        groups: dict[int, list[str]] = {}
        for label, _w, t in LABEL_RE.findall(user):
            groups.setdefault(int(t), []).append(label)
        if self.merge_drop_last and groups:
            last = max(groups)
            groups[last].pop()
            if not groups[last]:
                del groups[last]
        return {"top_line": f"Fake merged summary of {sum(map(len, groups.values()))} part topics.",
                "topics": [{"title": f"Merged {t}", "text": f"Fake merged {FAKE_WORD} topic.", "from": labels}
                           for t, labels in sorted(groups.items())]}


# --- validation ----------------------------------------------------------------------------------------

class Invalid(Exception):
    """A reply that cannot be used. Its message is a one-line note for the retry: never any chat text."""


def parse_json(text: str) -> dict:
    s = (text or "").strip()
    if s.startswith("```"):
        s = s.split("\n", 1)[1] if "\n" in s else ""
        s = s.rstrip()
        if s.endswith("```"):
            s = s[:-3]
    try:
        obj = json.loads(s)
    except ValueError:
        raise Invalid("Your reply was not valid JSON. Reply with the JSON object only.") from None
    if not isinstance(obj, dict):
        raise Invalid("Your reply must be one JSON object.")
    return obj


def _top_line(obj: dict) -> str:
    tl = obj.get("top_line")
    if not isinstance(tl, str) or not tl.strip():
        raise Invalid("top_line was missing or empty.")
    return tl.strip()


def _topic_list(obj: dict) -> list:
    topics = obj.get("topics")
    if not isinstance(topics, list) or not topics:
        raise Invalid("topics was missing or empty.")
    if len(topics) > sp.MAX_TOPICS:
        raise Invalid(f"There were {len(topics)} topics; give at most {sp.MAX_TOPICS}.")
    return topics


def _title_text(t, path: str) -> tuple[str, str]:
    if not isinstance(t, dict):
        raise Invalid(f"Topic {path} is not a JSON object.")
    title, text = t.get("title"), t.get("text")
    if not isinstance(title, str) or not title.strip():
        raise Invalid(f"Topic {path} has no title.")
    if not isinstance(text, str):
        raise Invalid(f"Topic {path} has no text.")
    return title.strip(), text.strip()


def _window_topic(t, shown: set[int], path: str) -> dict:
    title, text = _title_text(t, path)
    msgs = t.get("messages")
    if not isinstance(msgs, list) or not msgs:
        raise Invalid(f"Topic {path} lists no message numbers.")
    out = []
    for m in msgs:
        if isinstance(m, bool) or not isinstance(m, int):
            raise Invalid(f"Topic {path} has a message number that is not a whole number.")
        if m not in shown:
            raise Invalid(f"Message {m} in topic {path} was not shown to you; cite only the numbers in square brackets.")
        if m not in out:
            out.append(m)
    subs = t.get("subtopics") or []
    if not isinstance(subs, list):
        raise Invalid(f"Topic {path} has subtopics that are not a list.")
    return {"title": title, "text": text, "messages": out,
            "subtopics": [_window_topic(s, shown, f"{path}.{i}") for i, s in enumerate(subs, 1)]}


def validate_window(text: str, shown: set[int]) -> dict:
    obj = parse_json(text)
    top = _top_line(obj)
    return {"top_line": top,
            "topics": [_window_topic(t, shown, str(i)) for i, t in enumerate(_topic_list(obj), 1)]}


def validate_merge(text: str, window_results: list[dict]) -> dict:
    """The merged summary. Each merged topic's messages are the union of its window topics' messages and its
    subtopics theirs, in order; a label named twice counts once (first topic wins); a window topic the model left
    out is kept as a topic of its own."""
    labels = {f"w{w}.t{t}": topic for w, res in enumerate(window_results, 1)
              for t, topic in enumerate(res["topics"], 1)}
    obj = parse_json(text)
    top = _top_line(obj)
    used: set[str] = set()
    merged = []
    for i, t in enumerate(_topic_list(obj), 1):
        title, body = _title_text(t, str(i))
        frm = t.get("from")
        if not isinstance(frm, list) or not frm:
            raise Invalid(f"Topic {i} lists no labels in from.")
        if any(not isinstance(x, str) or x not in labels for x in frm):
            raise Invalid(f"Topic {i} names a label that was not shown to you; use only labels like w1.t2 from the input.")
        keep = []
        for x in frm:
            if x not in used:
                used.add(x)
                keep.append(x)
        if keep:
            merged.append(_combine(title, body, [labels[x] for x in keep]))
    left_out = [x for x in labels if x not in used]
    merged += [labels[x] for x in left_out]
    return {"top_line": top, "topics": merged, "left_out": len(left_out)}


def _combine(title: str, text: str, parts: list[dict]) -> dict:
    msgs = sorted({m for p in parts for m in p["messages"]})
    return {"title": title, "text": text, "messages": msgs, "subtopics": [s for p in parts for s in p["subtopics"]]}


def _map_topics(topics: list[dict], seq_to_export_id: dict[int, str]) -> list[dict]:
    """Cited seq numbers to the messages' export ids, as add_summary takes them."""
    return [{"title": t["title"], "text": t["text"], "messages": [seq_to_export_id[s] for s in t["messages"]],
             "subtopics": _map_topics(t["subtopics"], seq_to_export_id)} for t in topics]


def _flat(topics: list[dict]):
    for t in topics:
        yield t
        yield from _flat(t["subtopics"])


# --- one session ---------------------------------------------------------------------------------------

def _tokens(chars: int) -> int:
    return math.ceil(chars / si.CHARS_PER_TOKEN)


def estimated_tokens(s: si.SessionInput) -> tuple[int, int]:
    """(input, output) tokens a run of this session is expected to use: every window prompt in full, plus for a
    merge its prompt with the window replies assumed at OUT_TOKENS_WINDOW each; output as the constants assume.
    Rough (characters / 4), and no retries counted."""
    n = len(s.windows)
    tin = sum(_tokens(len(sp.WINDOW_SYSTEM) + len(sp.window_user(s.header(), w.text, k, n)))
              for k, w in enumerate(s.windows, 1))
    tout = n * si.OUT_TOKENS_WINDOW
    if n > 1:
        tin += _tokens(len(sp.MERGE_SYSTEM) + len(s.header())) + n * si.OUT_TOKENS_WINDOW
        tout += si.OUT_TOKENS_MERGE
    return tin, tout


def _checked(check: Callable) -> Callable:
    """check(text) -> result, raising Invalid; as the meter wants it: text -> (result, note)."""
    def run(text):
        try:
            return check(text), None
        except Invalid as bad:
            return None, str(bad)
    return run


def _ask(model: SummaryModel, meter: spend.Meter, system: str, user: str, max_tokens: int, check: Callable,
         usage: dict, kind: str, s: si.SessionInput, window_no: int | None = None):
    """One call, and one retry with a note when the reply cannot be used. Returns (result, None) or (None, note).
    Every request goes through the meter, which may reuse a stored reply or stop the run (spend.RunStop)."""
    note = None
    for attempt in (1, 2):
        prompt = user if note is None else f"{user}\n\nYour previous reply could not be used: {note}"
        before = dict(meter.counts)
        try:
            res, note, u = meter.call(model, system, prompt, max_tokens, _checked(check), kind, platform=s.platform,
                                      session_export_id=s.export_id or s.session_id, window_no=window_no,
                                      attempt=attempt)
        except spend.RunStop:
            raise
        except Exception as e:
            status = getattr(e, "status_code", None)
            raise ModelCallError(f"A model call failed ({type(e).__name__}{f', HTTP {status}' if status else ''}); "
                                 "the run stopped. Sessions finished before it are stored; run again to go on."
                                 ) from None
        usage["calls"] += meter.counts["calls"] - before["calls"]
        usage["reused"] += meter.counts["reused"] - before["reused"]
        usage["input_tokens"] += int(u.get("input_tokens") or 0)
        usage["output_tokens"] += int(u.get("output_tokens") or 0)
        if note is None:
            return res, None
    return None, note


def summarize_session(con: sqlite3.Connection, model: SummaryModel, s: si.SessionInput, run_at: str,
                      meter: spend.Meter, write_db: bool = True) -> dict:
    """Summarize and store one session, committed on its own: the spend store first, then harvest.db (unless
    write_db is False). Returns the log record (counts only)."""
    usage = {"calls": 0, "reused": 0, "input_tokens": 0, "output_tokens": 0}
    rec = {"session_id": s.session_id, "status": "failed", "windows": len(s.windows), "reason": None}
    n = len(s.windows)
    try:
        results = []
        for k, w in enumerate(s.windows, 1):
            shown = set(w.seqs)
            res, note = _ask(model, meter, sp.WINDOW_SYSTEM, sp.window_user(s.header(), w.text, k, n), WINDOW_MAX_TOKENS,
                             lambda text, shown=shown: validate_window(text, shown), usage, "window", s, k)
            if res is None:
                rec["reason"] = f"window {k} of {n}, twice unusable: {note}"
                return {**rec, **usage}
            results.append(res)
        if n == 1:
            final = results[0]
        else:
            final, note = _ask(model, meter, sp.MERGE_SYSTEM, sp.merge_user(s.header(), results), MERGE_MAX_TOKENS,
                               lambda text: validate_merge(text, results), usage, "merge", s)
            if final is None:
                rec["reason"] = f"merge, twice unusable: {note}"
                return {**rec, **usage}
            rec["left_out_kept"] = final["left_out"]
        try:
            topics = _map_topics(final["topics"], s.seq_to_export_id)
            own = set(s.seq_to_export_id.values())
            if any(m not in own for t in _flat(topics) for m in t["messages"]):
                raise ValueError("a topic message is not in this session")
        except (ValueError, KeyError) as e:
            rec["reason"] = f"the store refused the summary ({type(e).__name__}: a topic message is not in this session)"
            return {**rec, **usage}
        # Order 006: the paid result goes to the spend store first, committed, then into harvest.db. If that write
        # fails, the result is safe and `python -m harvest_db.summaries` lands it later.
        row, _new = spend.store_result(meter.con, platform=s.platform, account=s.account,
                                       session_export_id=s.export_id or s.session_id, recipe=RECIPE,
                                       model=model.model_id, input_fingerprint=si.input_fingerprint(s),
                                       prompt_sha256=sp.prompt_sha256(), generated_at=run_at, run_id=meter.run_id,
                                       text=final["top_line"], topics=topics)
        rec.update(status="ok", result_id=row["result_id"], topics=len(final["topics"]), in_db=False)
        if write_db:
            try:
                _sid, _new, dropped = summaries.add_summary(con, s.session_key, model.model_id, RECIPE, run_at,
                                                            final["top_line"], topics)
                con.commit()
                rec.update(in_db=True, links_not_landed=dropped)
            except Exception as e:
                con.rollback()
                rec["db_error"] = type(e).__name__
        return {**rec, **usage}
    except ModelCallError as e:
        con.rollback()
        rec.update(reason=str(e), stop="model error")
        return {**rec, **usage}
    except spend.RunStop as e:
        con.rollback()
        rec.update(status="stopped", reason=str(e), stop=e.kind)
        return {**rec, **usage}


# --- choosing sessions ---------------------------------------------------------------------------------

def candidate_ids(con: sqlite3.Connection, recipe: str = RECIPE, platform: str = "all",
                  session_ids: list[str] | None = None, spend_con: sqlite3.Connection | None = None,
                  model: str | None = None, only: str = "both",
                  min_new_messages: int = summary_needs.DEFAULT_MIN_NEW_MESSAGES) -> list[str]:
    """The sessions a run would take (platform ids).

    Without a spend store and model: sessions without a summary under this recipe; sessions that carry Claude's own
    export summary are left out too.

    With them: the sessions whose need (harvest_db/summary_needs.py) is in `only` (new, grown or both), plus the
    sessions with nothing to summarize, which prepare() sets aside. Current, below-threshold and export-summary-only
    sessions are left out."""
    if platform != "all" and platform not in PLATFORMS:
        raise ConfigError(f"--platform is chatgpt, anthropic or all, not {platform!r}.")
    if spend_con is not None and model:
        keep = summary_needs.wanted(only) | {"nothing_to_summarize"}
        found = summary_needs.needs(con, spend_con, model, recipe, session_ids,
                                    None if platform == "all" else PLATFORMS[platform], min_new_messages)
        return [n.session_id for n in found if n.need in keep]
    sql = ("SELECT s.platform_session_id FROM sessions s WHERE NOT EXISTS (SELECT 1 FROM session_summaries ss "
           "WHERE ss.session_key = s.session_key AND (ss.recipe = ? OR ss.source = ?))")
    args: list = [recipe, summaries.EXPORT_SOURCE]
    if platform != "all":
        sql += " AND s.platform = ?"
        args.append(PLATFORMS[platform])
    ids = [r[0] for r in con.execute(sql + " ORDER BY s.platform_session_id", args)]
    if session_ids is not None:
        wanted = set(session_ids)
        ids = [i for i in ids if i in wanted]
    return ids


def prepare(con: sqlite3.Connection, ids: list[str],
            window_chars: int = si.WINDOW_CHARS) -> tuple[list[si.SessionInput], list[si.SessionInput]]:
    """(sessions with something to summarize, sessions with nothing kept)."""
    todo, empty = [], []
    for i in ids:
        s = si.session_input(con, i, window_chars)
        (empty if s.empty else todo).append(s)
    return todo, empty


def by_size(inputs: list[si.SessionInput]) -> list[si.SessionInput]:
    return sorted(inputs, key=lambda s: (s.chars, s.session_id))


def sample(inputs: list[si.SessionInput], n: int) -> list[si.SessionInput]:
    """A deterministic pilot of n sessions spread across the size distribution: sort by size, take evenly spaced
    ones (the smallest and the largest included when n >= 2). The same n gives the same sessions."""
    ordered = by_size(inputs)
    if n <= 0:
        return []
    if n >= len(ordered):
        return ordered
    if n == 1:
        return [ordered[(len(ordered) - 1) // 2]]
    picks = sorted({round(i * (len(ordered) - 1) / (n - 1)) for i in range(n)})
    return [ordered[i] for i in picks]


def ordered(inputs: list[si.SessionInput], order: str = "smallest") -> list[si.SessionInput]:
    if order == "smallest":
        return by_size(inputs)
    if order == "newest":
        return sorted(by_size(inputs), key=lambda s: s.last_ts or "", reverse=True)
    raise ConfigError(f"--order is smallest or newest, not {order!r}.")


# --- the estimate and the dry run (free) ---------------------------------------------------------------

def numbers(todo: list[si.SessionInput], nothing: int = 0) -> dict:
    by_platform: dict[str, int] = {}
    for s in todo:
        by_platform[s.platform or "(none)"] = by_platform.get(s.platform or "(none)", 0) + 1
    windows = sum(len(s.windows) for s in todo)
    merges = sum(s.needs_merge for s in todo)
    chars = sum(s.chars for s in todo)
    est = [estimated_tokens(s) for s in todo]
    return {"sessions": len(todo), "by_platform": dict(sorted(by_platform.items())), "nothing_to_summarize": nothing,
            "messages_kept": sum(s.messages for s in todo), "messages_capped": sum(s.capped_messages for s in todo),
            "input_chars": chars, "input_tokens": _tokens(chars), "windows": windows, "merge_sessions": merges,
            "calls": windows + merges, "output_tokens_assumed": windows * si.OUT_TOKENS_WINDOW + merges * si.OUT_TOKENS_MERGE,
            "prompt_tokens": sum(e[0] for e in est), "total_tokens": sum(e[0] + e[1] for e in est)}


def estimate(con: sqlite3.Connection, recipe: str = RECIPE, platform: str = "all",
             session_ids: list[str] | None = None, pilot: int = PILOT_SESSIONS,
             spend_con: sqlite3.Connection | None = None, model: str | None = None, only: str = "both",
             min_new_messages: int = summary_needs.DEFAULT_MIN_NEW_MESSAGES) -> dict:
    """What a run would read, and a pilot of `pilot` of those. No call.

    With a spend store and model (order 007) it also holds the needs counts and, for each of new and grown, the
    numbers of a run over those alone ("new" and "grown"; each is empty when --only leaves it out)."""
    ids = candidate_ids(con, recipe, platform, session_ids, spend_con, model, only, min_new_messages)
    todo, empty = prepare(con, ids)
    out = {"recipe": recipe, "constants": si.constants(), "all": numbers(todo, len(empty)),
           "pilot_size": pilot, "pilot": numbers(sample(todo, pilot))}
    if spend_con is not None and model:
        found = summary_needs.needs(con, spend_con, model, recipe, session_ids,
                                    None if platform == "all" else PLATFORMS[platform], min_new_messages)
        kind = {n.session_id: n.need for n in found}
        keep = summary_needs.wanted(only)
        out["needs"] = summary_needs.counts(found)
        out["only"] = only
        out["min_new_messages"] = min_new_messages
        for k in ("new", "grown"):
            out[k] = numbers([s for s in todo if kind.get(s.session_id) == k] if k in keep else [])
    return out


def dry_run(inputs: list[si.SessionInput]) -> dict:
    """Everything up to the call: build every window prompt and check it. Calls nothing."""
    out = {"sessions": len(inputs), "windows": 0, "merge_sessions": 0, "window_prompts_built": 0,
           "largest_window_chars": 0, "largest_prompt_chars": 0, "windows_over_limit": 0, "empty_windows": 0,
           "uncited_seqs": 0}
    for s in inputs:
        n = len(s.windows)
        out["windows"] += n
        out["merge_sessions"] += int(n > 1)
        for k, w in enumerate(s.windows, 1):
            prompt = sp.window_user(s.header(), w.text, k, n)
            out["window_prompts_built"] += 1
            out["largest_window_chars"] = max(out["largest_window_chars"], w.chars)
            out["largest_prompt_chars"] = max(out["largest_prompt_chars"], len(sp.WINDOW_SYSTEM) + len(prompt))
            out["windows_over_limit"] += int(w.chars > si.WINDOW_CHARS)
            out["empty_windows"] += int(not w.seqs)
            out["uncited_seqs"] += sum(1 for q in w.seqs if q not in s.seq_to_export_id or f"[{q}] " not in w.text)
    out["calls"] = out["windows"] + out["merge_sessions"]
    out["ok"] = not (out["windows_over_limit"] or out["empty_windows"] or out["uncited_seqs"])
    return out


# --- the run (spends) ----------------------------------------------------------------------------------

def now_utc() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def default_log_path() -> Path:
    return config.DATA_DIR / LOG_NAME


def _log(path: Path, rec: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, sort_keys=True) + "\n")


LOG_FIELDS = ("session_id", "status", "windows", "calls", "reused", "input_tokens", "output_tokens", "reason",
              "left_out_kept", "topics", "result_id", "in_db", "db_error")


def run(con: sqlite3.Connection, model: SummaryModel, todo: list[si.SessionInput], empty=(), *, meter: spend.Meter,
        max_sessions: int | None = None, log_path: Path | None = None, run_at: str | None = None,
        progress: Callable[[str], None] = lambda _l: None, write_db: bool = True) -> dict:
    """Summarize sessions in the given order until done, the campaign's cap or --max-sessions. The meter checks the
    cap before every call, across runs (order 005). Each session is committed on its own, so a stop loses at most
    the session in progress, and its paid window replies stay in the spend store for the next run to reuse. A model
    call that raises stops the run (ModelCallError) after logging that session. Counts only, on screen and in the log.
    Search sees a new summary once `python -m harvest_db.embed` has made its chunks."""
    run_at = run_at or now_utc()
    log_path = log_path or default_log_path()
    base = {"at": run_at, "recipe": RECIPE, "model": model.model_id}
    tot = {"done": 0, "failed": 0, "skipped": 0, "calls": 0, "reused": 0, "input_tokens": 0, "output_tokens": 0,
           "estimated_input_tokens": 0, "estimated_output_tokens": 0, "stopped_by": None, "stop_reason": None,
           "not_in_db": 0}
    for s in empty:
        _log(log_path, {**base, "session_id": s.session_id, "status": "skipped", "windows": 0, "calls": 0,
                        "input_tokens": 0, "output_tokens": 0, "reason": "nothing to summarize"})
        tot["skipped"] += 1
    stop_error = None
    for i, s in enumerate(todo, 1):
        if max_sessions is not None and tot["done"] + tot["failed"] >= max_sessions:
            tot["stopped_by"] = "max-sessions"
            break
        ein, eout = estimated_tokens(s)
        rec = summarize_session(con, model, s, run_at, meter, write_db)
        _log(log_path, {**base, **{k: rec.get(k) for k in LOG_FIELDS if k in rec}})
        if rec["status"] != "stopped":
            tot["done" if rec["status"] == "ok" else "failed"] += 1
        tot["not_in_db"] += int(rec["status"] == "ok" and not rec.get("in_db"))
        for k in ("calls", "reused", "input_tokens", "output_tokens"):
            tot[k] += rec[k]
        tot["estimated_input_tokens"] += ein
        tot["estimated_output_tokens"] += eout
        progress(f"  session {i} of {len(todo)}: {rec['status']}, {rec['windows']} window(s), {rec['calls']} call(s), "
                 f"{rec['reused']} reused, {rec['input_tokens']:,} in / {rec['output_tokens']:,} out")
        if rec.get("stop"):
            tot["stopped_by"] = rec["stop"]
            tot["stop_reason"] = rec["reason"]
            if rec["stop"] == "model error":
                stop_error = rec["reason"]
            break
    if stop_error:
        raise ModelCallError(stop_error)
    return tot


def read_session_ids(path: Path) -> list[str]:
    return [line.strip() for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]
