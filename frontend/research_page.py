"""Order 028: the web page's side of research (harness/research.py). No web framework here, so the tests run without
Flask; frontend/webapp.py only passes requests in and answers out.

Two steps, like every paid thing on the page:
    estimate   the question, the model and how many chats the meaning search picks -> every depth with its estimate,
               what it can miss, and a token. Free: nothing is called.
    start      that token, the depth, the cap he typed and approve: true -> the run is written down with his yes and
               the cap, and reads in a background thread. No cap typed: refused. There is no default.
Then:
    view       where the run stands, live: chats read of the plan, calls, spend against the cap, the items so far
    stop       stops before the next call; what was found is kept
    go on      the same two steps: what is left and its estimate first, then the yes and a cap (typed again; it covers
               the whole run). Batches already read are not paid for again. A summaries run goes on this way from its
               first step (the summaries) to its second (the chats they point at), with that step's own estimate. A
               run stopped before its joining call (order 032) goes on to that call alone, with its own estimate.
    write      the list, written out with the existing format and destination ticks, free
One research reads at a time.

Order 037: once a research is finished, the skill improvement hook (harness/skill_hook.py) asks whether improvements to
skills are identified: one call, in the estimate, under the run's cap (skipped when its worst case does not fit what is
left), and shown with the run. Off when the switch is off.
"""

import secrets
import threading

import config
from harness import research


class Desk:
    """The page's research runs. `client_for(provider)` gives the model client (the harness's). `in_thread`: False
    runs a research to its end inside the request (the tests)."""

    def __init__(self, client_for, connect_store=None, connect_library=None, in_thread: bool = True,
                 embedder=None, hook_settings=None):
        from harvest_db import read, spend
        self.client_for = client_for
        self.connect_store = connect_store or spend.connect
        self.connect_library = connect_library or read.connect_ro
        self.in_thread = in_thread
        self.embedder = embedder
        self.pending: dict[str, dict] = {}       # per browser session: the one estimate or go-on waiting for the yes
        self.live: dict[str, dict] = {}          # run id -> {thread, stop, progress, error}
        self.lock = threading.Lock()
        self.hook_settings = hook_settings      # order 037: the page's settings file (the hook's switch); None: off

    def hook_on(self) -> bool:
        from harness import skill_hook
        return self.hook_settings is not None and skill_hook.enabled(self.hook_settings)

    def _hook_estimate(self, con, model: str, question: str) -> dict:
        from harness import skill_hook
        return skill_hook.estimate(con, model, question, on=self.hook_on())

    def _hook(self, con, run_id: str, model: str, client, provider: str) -> None:
        """Order 037: once a research is finished, ask whether improvements to skills are identified, under its cap.
        Asked once per run. Never raises."""
        from harness import skill_hook
        if not self.hook_on():
            return
        try:
            st = research.state(con, run_id)
            if st["status"] != "finished" or skill_hook.for_run(con, run_id):
                return
            items = "\n".join(f"- {x.get('what') or ''} (said by {x.get('said_by') or '?'}, in {x.get('chats', 1)} "
                              f"chats)" for x in st["items"]) or "(nothing found)"
            result = skill_hook.result_lines(
                f"It read {st['chats_read']} of {st['chats_total']} chats ({st['label'].lower()}) and found "
                f"{len(st['items'])} items.", items, "\n".join(st["notes"]))
            skill_hook.ask(con, kind="research", run=run_id, model=model, question=st["question"],
                           result_text=result, client=client, provider=provider,
                           room=(st["cap_microusd"] or 0) - st["spent_microusd"])
        except Exception:      # noqa: BLE001  the research is kept whatever happens here
            pass

    # --- helpers ----------------------------------------------------------------------------------------------

    def _both(self):
        return self.connect_store(), self.connect_library()

    def busy(self) -> str | None:
        for rid, lv in self.live.items():
            if lv.get("running"):
                return rid
        return None

    def view(self, run_id: str) -> tuple[dict, int]:
        con = self.connect_store()
        try:
            st = research.state(con, run_id)
        except research.ResearchError as e:
            return {"error": str(e)}, 404
        finally:
            con.close()
        lv = self.live.get(run_id) or {}
        st["running"] = bool(lv.get("running"))
        st["progress"] = lv.get("progress")
        if lv.get("error"):
            st["error"] = lv["error"]
        if st["status"] == "approved" and not st["running"]:
            st["status"] = "interrupted"         # approved, but nothing is reading it (the page was restarted)
        if self.hook_settings is not None:      # order 037: what the skill improvement hook proposed after it
            from harness import skill_hook
            con = self.connect_store()
            try:
                st["skill_hook"] = skill_hook.for_run(con, run_id)
            finally:
                con.close()
        return st, 200

    def runs(self) -> dict:
        con = self.connect_store()
        try:
            out = research.runs(con)
        finally:
            con.close()
        for r in out:
            r["running"] = bool((self.live.get(r["run_id"]) or {}).get("running"))
        return {"runs": out}

    # --- estimate and start -------------------------------------------------------------------------------------

    def estimate(self, sid: str, data: dict, default_model: str, model_ids) -> tuple[dict, int]:
        from harvest_db import read
        model = config.resolve_model((data.get("model") or "").strip() or default_model)
        if model not in model_ids:
            return {"error": "That model is not in the list."}, 400
        n = data.get("meaning_n")
        n = research.MEANING_CHATS if n is None or str(n).strip() == "" else n
        con, conn = self._both()
        try:
            rec = read.recipe()
            est = research.estimates(con, conn, data.get("question") or "", model, n, rec=rec,
                                     emb=self.embedder or read.embedder(rec))
        except research.ResearchError as e:
            return {"error": str(e)}, 400
        finally:
            con.close()
            conn.close()
        con = self.connect_store()
        try:
            hook = self._hook_estimate(con, model, est["question"])
        finally:
            con.close()
        token = secrets.token_hex(8)
        self.pending[sid] = {"token": token, "kind": "start", "estimate": est}
        shown = []
        for d in est["depths"]:
            x = {k: v for k, v in d.items() if k != "plan"}
            x["chats"] = len(d["plan"])
            shown.append(x)
        return {"needs_approval": True, "token": token, "question": est["question"], "model": model,
                "sessions_total": est["sessions_total"], "with_summary": est["with_summary"], "depths": shown,
                "covers": est["covers"], "skill_hook": hook,
                "cap_note": "Type a dollar cap for this run. There is no default."}, 200

    def start(self, sid: str, data: dict) -> tuple[dict, int]:
        p = self.pending.get(sid)
        if not p or p["kind"] != "start" or p["token"] != data.get("token"):
            return {"error": "That estimate is no longer waiting. Ask for the estimate again."}, 409
        if data.get("approve") is not True:
            self.pending.pop(sid, None)
            return {"cancelled": True, "note": "Nothing was called."}, 200
        depth = data.get("depth")
        d = next((x for x in p["estimate"]["depths"] if x["depth"] == depth), None)
        if d is None:
            return {"error": "Pick how much it reads."}, 400
        try:
            research.to_cap(data.get("cap_usd"))
        except research.ResearchError as e:
            return {"error": str(e)}, 400
        if self.busy():
            return {"error": "Another research is reading now. Stop it or let it finish first."}, 409
        self.pending.pop(sid, None)
        est = p["estimate"]
        con = self.connect_store()
        try:
            rid = research.new_run(con, question=est["question"], depth=depth, model=est["model"], plan=d["plan"],
                                   estimate={k: v for k, v in d.items() if k != "plan"},
                                   meaning_n=d.get("meaning_n"))
            research.approve(con, rid, data.get("cap_usd"))
        except research.ResearchError as e:
            return {"error": str(e)}, 400
        finally:
            con.close()
        self._launch(rid, est["model"])
        return self.view(rid)

    # --- go on -------------------------------------------------------------------------------------------------

    def go_on(self, sid: str, run_id: str, data: dict) -> tuple[dict, int]:
        token = data.get("token")
        if token is None:
            if (self.live.get(run_id) or {}).get("running"):
                return {"error": "This research is reading now."}, 409
            con, conn = self._both()
            try:
                st = research.state(con, run_id)
                if st["status"] == "finished":
                    return {"error": "This research is finished. Start a new one to read more."}, 400
                left = research.remaining(con, conn, run_id)
                hook = self._hook_estimate(con, st["model"], st["question"])
            except research.ResearchError as e:
                return {"error": str(e)}, 400
            finally:
                con.close()
                conn.close()
            token = secrets.token_hex(8)
            self.pending[sid] = {"token": token, "kind": "go_on", "run_id": run_id}
            what = ("the summaries not read yet" if left["step"] == "pick"
                    else "joining the same idea found in several chats" if left["step"] == "join"
                    else "the chats the summaries point at" if st["depth"] == "summaries" and not st["read_done"]
                    else "the chats not read yet")
            return {"needs_approval": True, "token": token, "run_id": run_id, "step": left["step"], "what": what,
                    "chats": len(left["left"]), "estimate": left["estimate"], "join": left.get("join"),
                    "join_note": research.JOIN_NOTE if left.get("join") else None, "spent_usd": st["spent_usd"],
                    "skill_hook": hook,
                    "picked": st["picked"] if left["step"] == "read" and st["depth"] == "summaries" else None,
                    "cap_note": f"Type a dollar cap. It covers the whole research, the {st['spent_usd']} already "
                                "spent included. There is no default."}, 200
        p = self.pending.get(sid)
        if not p or p["kind"] != "go_on" or p["token"] != token or p["run_id"] != run_id:
            return {"error": "That request is no longer waiting. Ask again."}, 409
        if data.get("approve") is not True:
            self.pending.pop(sid, None)
            return {"cancelled": True, "note": "Nothing was called."}, 200
        if self.busy():
            return {"error": "Another research is reading now. Stop it or let it finish first."}, 409
        con = self.connect_store()
        try:
            st = research.approve(con, run_id, data.get("cap_usd"))
        except research.ResearchError as e:
            return {"error": str(e)}, 400
        finally:
            con.close()
        self.pending.pop(sid, None)
        self._launch(run_id, st["model"])
        return self.view(run_id)

    def stop(self, run_id: str) -> tuple[dict, int]:
        lv = self.live.get(run_id)
        if not lv or not lv.get("running"):
            return {"error": "This research is not reading now."}, 400
        lv["stop"].set()
        return {"stopping": True, "note": "It stops before its next call. What it found is kept."}, 200

    # --- the run ----------------------------------------------------------------------------------------------

    def _launch(self, run_id: str, model: str) -> None:
        lv = {"running": True, "stop": threading.Event(), "progress": None, "error": None}
        self.live[run_id] = lv

        def work():
            provider = config.provider_for(model)
            con = conn = None
            try:
                with self.lock:
                    con, conn = self._both()
                    client = self.client_for(provider)
                    research.go(con, conn, run_id, client, provider,
                                on_progress=lambda p: lv.__setitem__("progress", p), should_stop=lv["stop"].is_set)
                    self._hook(con, run_id, model, client, provider)
            except Exception as e:   # the run keeps what it found; the page shows why it stopped
                lv["error"] = f"{type(e).__name__}: {e}"
            finally:
                for c in (con, conn):
                    if c is not None:
                        c.close()
                lv["running"] = False

        if self.in_thread:
            lv["thread"] = threading.Thread(target=work, name=f"research {run_id}", daemon=True)
            lv["thread"].start()
        else:
            work()

    def write(self, run_id: str, ticked, write_fn) -> tuple[dict, int]:
        """Write the list out with the format and destination ticks. Free. `write_fn(doc, ticked)` is export.write."""
        from frontend import export
        fmts, dests = export.ticks(ticked)
        if not fmts or not dests:
            return {"error": "Tick a format and a destination to write a file."}, 400
        con = self.connect_store()
        try:
            st = research.state(con, run_id)
        except research.ResearchError as e:
            return {"error": str(e)}, 404
        finally:
            con.close()
        try:
            return {"written": write_fn(research.document(st), ticked)}, 200
        except export.CannotWrite as e:
            return {"written": [], "write_error": str(e)}, 200
        except ImportError as e:
            return {"written": [], "write_error": f"The {e.name} package is not installed, so nothing was written."}, 200
        except OSError as e:
            return {"written": [], "write_error": f"Could not write the file: {e}. Nothing more was written."}, 200
