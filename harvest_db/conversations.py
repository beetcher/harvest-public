"""Conversations by time (moved from stn/conversations.py in order 017: split_times and conv_id only; harvest.db
keeps no conversation table, read.split computes them). A conversation is a run of messages in one session with no long
silence inside it. No model, no tokens.

Time is evidence, not proof (Todd): a silence ends a conversation, but no silence doesn't prove one
topic. Splitting by topic is a later layer. The recipe name records how a set was made, so sets built
with different gaps sit side by side and can be compared, and a later recipe can replace them.

Ids: a conversation's id is the session id's first 12 characters plus the epoch of its first message,
so new messages growing the last conversation, or starting a new one, don't change any existing id.
Messages are bucketed by their time, not their sequence: a retried branch can sit later in the
sequence but earlier in time.
"""

RECIPES = {"time-30m": 30 * 60, "time-2h": 2 * 3600, "time-6h": 6 * 3600}


def split_times(items: list[tuple[int, float | None]], gap_s: float) -> list[list[int]]:
    """items: (seq, epoch) in any order. Returns the seq lists of each conversation, in time order.

    A message with no time joins the conversation of the nearest earlier timed message in sequence
    (or the first conversation).
    """
    timed = sorted(((e, s) for s, e in items if e is not None))
    groups: list[list[tuple[float, int]]] = []
    for e, s in timed:
        if groups and e - groups[-1][-1][0] <= gap_s:
            groups[-1].append((e, s))
        else:
            groups.append([(e, s)])
    if not groups:
        return [[s for s, _ in sorted(items)]] if items else []
    of_seq = {s: gi for gi, g in enumerate(groups) for _, s in g}
    timed_seqs = sorted(of_seq)
    for s, e in sorted(items):
        if e is None:
            prev = [t for t in timed_seqs if t < s]
            of_seq[s] = of_seq[prev[-1]] if prev else 0
    out: list[list[int]] = [[] for _ in groups]
    for s, gi in of_seq.items():
        out[gi].append(s)
    return [sorted(g) for g in out]


def conv_id(session_id: str, first_epoch: float | None, idx: int) -> str:
    stamp = int(first_epoch) if first_epoch is not None else f"n{idx}"
    return f"{session_id[:12]}-{stamp}"
