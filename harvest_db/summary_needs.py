"""Which sessions in harvest.db need a summary, now that sessions can grow (order 017; was stn/summary_needs.py over
the old map). No model, no tokens.

For each session, the current input_fingerprint (harvest_db/summarize_input.py: the sha256 of the kept messages as
rendered for the model; no title, no dates) is compared with the results the spend store holds for the session, the
model and the recipe:

  new                   no result, and no export summary
  grown                 a result exists, but none has the current fingerprint: summarized again, from the whole session
  grown_below_threshold grown by fewer kept messages than --min-new-messages: reported, not run
  current               a result has the current fingerprint, even if the title, update time or message count changed
  export_summary_only   a Claude session with an export summary: never a model call, whatever it did
  nothing_to_summarize  nothing kept (empty, or only chaff)

How many kept messages a session grew by: a grown session whose newest result's fingerprint is the fingerprint of the
first k kept messages grew by exactly the rest. Any other change has no such k; its count is unknown and it is always
run, since the threshold is about small additions only.

Results made from the old map (fingerprints without summarize_input.FINGERPRINT_PREFIX) cannot be compared with
harvest.db's render: the map numbered and read messages another way. A session whose only results are those counts as
current (current_map_fingerprint), because paying for it again is the worse mistake. The same holds when there is no
spend store result but harvest.db holds a summary under this recipe (current_without_fingerprint).

Counts only. Nothing here prints a title or a message.
"""

import hashlib
import sqlite3
from dataclasses import dataclass

from harvest_db import summaries
from harvest_db import summarize_input as si
from harvest_db import summarize_prompt as sp

NEEDS = ("new", "grown", "grown_below_threshold", "current", "export_summary_only", "nothing_to_summarize")
DEFAULT_MIN_NEW_MESSAGES = 1


@dataclass
class Need:
    session_id: str
    need: str
    new_kept: int | None = None          # grown: kept messages added at the end; None when not a plain addition
    no_fingerprint: bool = False         # current only because harvest.db holds a summary the store does not
    map_fingerprint: bool = False        # current only because the store's results were made from the old map


def added_at_end(con: sqlite3.Connection, session_key: int, old_fingerprint: str) -> int | None:
    """How many kept messages follow the first k, when the first k render to old_fingerprint (k >= 1); else None."""
    if not old_fingerprint.startswith(si.FINGERPRINT_PREFIX):
        return None
    blocks = [si.render_message(seq, role, text) for seq, role, text, _e in si.kept_rows(con, session_key)]
    h = hashlib.sha256()
    for k, b in enumerate(blocks, 1):
        if k > 1:
            h.update(si.SEPARATOR.encode("utf-8"))
        h.update(b.encode("utf-8"))
        if si.FINGERPRINT_PREFIX + h.hexdigest() == old_fingerprint:
            return len(blocks) - k
    return None


def _results(spend_con, platform: str, export_id: str, recipe: str, model: str) -> list[sqlite3.Row]:
    """The store's results for the session, any account (harvest.db keeps none; land_spend matches the same way)."""
    if spend_con is None:
        return []
    return spend_con.execute("SELECT input_fingerprint FROM results WHERE platform = ? AND session_export_id = ? AND "
                             "recipe = ? AND model = ? ORDER BY result_id",
                             (platform or "", export_id, recipe, model)).fetchall()


def session_need(con: sqlite3.Connection, session_id: str, spend_con=None, model: str | None = None,
                 recipe: str = sp.RECIPE, min_new_messages: int = DEFAULT_MIN_NEW_MESSAGES,
                 inp: si.SessionInput | None = None) -> Need:
    inp = inp or si.session_input(con, session_id)
    key = inp.session_key
    if con.execute("SELECT 1 FROM session_summaries WHERE session_key = ? AND source = ? LIMIT 1",
                   (key, summaries.EXPORT_SOURCE)).fetchone():
        return Need(session_id, "export_summary_only")
    if inp.empty:
        return Need(session_id, "nothing_to_summarize")
    found = _results(spend_con, inp.platform, inp.export_id, recipe, model) if model else []
    if not found:
        if con.execute("SELECT 1 FROM session_summaries WHERE session_key = ? AND recipe = ? LIMIT 1",
                       (key, recipe)).fetchone():
            return Need(session_id, "current", no_fingerprint=True)
        return Need(session_id, "new")
    now = si.input_fingerprint(inp)
    if any(r[0] == now for r in found):
        return Need(session_id, "current")
    ours = [r[0] for r in found if (r[0] or "").startswith(si.FINGERPRINT_PREFIX)]
    if not ours:
        return Need(session_id, "current", map_fingerprint=True)
    added = added_at_end(con, key, ours[-1])
    if added is not None and added < min_new_messages:
        return Need(session_id, "grown_below_threshold", new_kept=added)
    return Need(session_id, "grown", new_kept=added)


def session_ids(con: sqlite3.Connection, platform: str | None = None) -> list[str]:
    """Every session's platform id, in id order (platform: harvest.db's name or the spend store's, or None for all)."""
    platform = si.TO_HARVEST.get(platform, platform)
    sql = "SELECT platform_session_id FROM sessions" + (" WHERE platform = ?" if platform else "") + \
        " ORDER BY platform_session_id"
    return [r[0] for r in con.execute(sql, (platform,) if platform else ())]


def needs(con: sqlite3.Connection, spend_con=None, model: str | None = None, recipe: str = sp.RECIPE,
          session_ids_: list[str] | None = None, platform: str | None = None,
          min_new_messages: int = DEFAULT_MIN_NEW_MESSAGES) -> list[Need]:
    """Every session's need, in session id order."""
    ids = session_ids(con, platform)
    if session_ids_ is not None:
        wanted_ = set(session_ids_)
        ids = [i for i in ids if i in wanted_]
    return [session_need(con, i, spend_con, model, recipe, min_new_messages) for i in ids]


def counts(found: list[Need]) -> dict:
    out = {k: 0 for k in NEEDS}
    for n in found:
        out[n.need] += 1
    out["current_without_fingerprint"] = sum(n.no_fingerprint for n in found)
    out["current_map_fingerprint"] = sum(n.map_fingerprint for n in found)
    out["grown_not_a_plain_addition"] = sum(n.need == "grown" and n.new_kept is None for n in found)
    return out


def wanted(only: str) -> set[str]:
    if only == "both":
        return {"new", "grown"}
    if only in ("new", "grown"):
        return {only}
    raise ValueError(f"--only is new, grown or both, not {only!r}.")
