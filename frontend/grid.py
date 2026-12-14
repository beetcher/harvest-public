"""The steering grid (order 020). No web framework here, so the tests run without Flask.

After a search, the page shows a grid of check boxes drawn from the registry (frontend/actions.py), every group and
every entry, built or not. Go sends every ticked id back into the agent loop as structured instructions, with the
question and the result ids. Go runs a model, so it is two steps: the first answers with an estimate and a token and
calls nothing; only the second, with that token, runs the loop.

What is here:
    payload(remembered, spend)             what the grid draws: the groups, every entry, the remembered ticks, spend
    check_ticks(ids)                        (ticked entries, unknown ids)
    go_message(question, result_ids, ...)   the structured message the loop gets
    estimate(...)                           what the first model call of a Go could cost, from the price book
    model_choices(con, models)              the model dropdown's choices, each with its price per 1M tokens (order 025)
    Choices                                 "Remember choices": ticks kept in a file beside the spend store (order 026)
"""

import json
import math
import os
from pathlib import Path

from frontend import actions

GO_HEADER = ("Steering from the results grid. After the search below, the person ticked these boxes and pressed Go. "
             "Act on the ticked entries that are built. For every ticked entry marked not built, say plainly that it "
             "is not built yet, and do not pretend to do it or describe what it would have given.")


def payload(remembered: list[str] | None, spend: dict | None) -> dict:
    """The grid as the page draws it. The page needs no change when an entry or a group is added."""
    reg = actions.registry()
    groups = list(actions.GROUPS) + [g for g in dict.fromkeys(a.get("group") for a in reg)
                                     if g and g not in actions.GROUPS]
    known = {a["id"] for a in reg}
    return {"groups": groups, "entries": reg,
            "remembered": [i for i in (remembered or []) if i in known],
            "spend": spend}


def check_ticks(ids) -> tuple[list[dict], list[str]]:
    """The registry entries for the ticked ids, in registry order, and any id the registry does not have."""
    ids = [str(i) for i in (ids or []) if i]
    by_id = {a["id"]: a for a in actions.registry()}
    unknown = [i for i in dict.fromkeys(ids) if i not in by_id]
    wanted = set(ids)
    return [a for a in actions.registry() if a["id"] in wanted], unknown


def go_message(question: str, result_ids: list[str], ticked: list[dict]) -> str:
    """The structured instruction the loop gets: the question, the result ids and every ticked entry."""
    body = {
        "question": question,
        "result_ids": list(result_ids),
        "ticked": [{"id": a["id"], "label": a["label"], "group": a.get("group"), "built": a["built"],
                    "paid": a["paid"]} for a in ticked],
        "not_built": [a["id"] for a in ticked if not a["built"]],
    }
    return GO_HEADER + "\n\n```json\n" + json.dumps(body, ensure_ascii=False, indent=1) + "\n```"


def estimate(con, model: str, prompt_chars: int, max_tokens: int, max_calls: int) -> dict:
    """What the first model call of a Go could cost: the prompt at four characters a token (the spend store's
    estimate) and a reply as long as max_tokens allows, at the price in effect. The loop may make more calls, up to
    max_calls; the page says so rather than guessing how many."""
    from harvest_db import spend
    tokens_in = math.ceil(prompt_chars / 4)
    price = spend.price_in_effect(con, model)
    cost = spend.cost_microusd(spend.rates(price), tokens_in, max_tokens) if price is not None else None
    return {"model": model, "prompt_tokens": tokens_in, "reply_tokens_max": max_tokens, "max_calls": max_calls,
            "first_call_microusd": cost, "first_call_usd": spend.usd(cost) if cost is not None else None,
            "priced": price is not None}


def money(per_mtok: float) -> str:
    """Dollars per 1M tokens as the dropdown shows them: cents always, more places only when the price has them."""
    text = f"{per_mtok:.2f}"
    if float(text) != per_mtok:
        text = format(per_mtok, "f").rstrip("0")
    return "$" + text


def price_label(price) -> str:
    """'$0.10 in / $0.50 out per 1M' for a price book row, or 'no price' when there is none."""
    if price is None:
        return "no price"
    return f"{money(price['input_per_mtok'])} in / {money(price['output_per_mtok'])} out per 1M"


def model_choices(con, models: list[dict]) -> list[dict]:
    """Each {name, id} with the price in effect now from the price book (the same row the estimates use):
    input and output dollars per 1M tokens, or None for a model with no price, and the label the dropdown shows.
    With no spend store to read (con None), every model says no price."""
    from harvest_db import spend
    out = []
    for m in models:
        price = spend.price_in_effect(con, m["id"]) if con is not None else None
        out.append({**m, "input_per_mtok": price["input_per_mtok"] if price is not None else None,
                    "output_per_mtok": price["output_per_mtok"] if price is not None else None,
                    "price": price_label(price)})
    return out


CHOICES_FILE = "grid-choices.json"      # order 026: beside the spend store, outside every checkout


def choices_path():
    """Where remembered ticks are kept: a small file beside the spend store (default ~/.harvest/grid-choices.json)."""
    import config
    return config.SPEND_STORE.expanduser().parent / CHOICES_FILE


class Choices:
    """Remembered ticks (order 026: they survive a restart of the page). Saved when Go is pressed with "remember"
    ticked; Go without it clears them. Kept in one small JSON file beside the spend store, holding only tick ids
    (no question, no chat text), one list for the page: the login is one person, and browser sessions end with the
    server. With path None they are kept in this process only (the order 020 behaviour)."""

    def __init__(self, path=None):
        self.path = None if path is None else Path(path).expanduser()
        self._ticks: list[str] = []
        if self.path is not None:
            self._ticks = self._load()

    def _load(self) -> list[str]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []                                   # no file yet, or one that cannot be read: nothing remembered
        known = {a["id"] for a in actions.registry()}
        ticks = data.get("ticked") if isinstance(data, dict) else None
        return [str(i) for i in (ticks or []) if str(i) in known]

    def _save(self) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps({"ticked": self._ticks}), encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)

    def save_or_clear(self, ticked_ids: list[str]) -> None:
        known = {a["id"] for a in actions.registry()}
        ids = [i for i in dict.fromkeys(str(t) for t in ticked_ids) if i in known]
        self._ticks = ids if "remember" in ids else []
        self._save()

    def get(self) -> list[str]:
        return list(self._ticks)

    def forget(self) -> None:
        self._ticks = []
        self._save()
