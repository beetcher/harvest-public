"""Write a result out as a file (order 021). No web framework here, so the tests run without Flask.

Formats (grid group "format"): Word (.docx), PDF and Markdown. Destinations (grid group "destination"): Downloads
(~/Downloads on the Mac running the page) and a folder chosen through the macOS folder dialog. Email is not built.

Writing a file calls no model, so it is free and needs no approval. A file is never overwritten: if the name is taken,
a number is added (-2, -3, ...). The folder dialog runs on the Mac running the page (osascript), so it shows on that
Mac's screen only, never on a phone or another computer. Where it can't be shown, nothing is written.

The document written: the question, the answer (when there is one) and its sources, then the results list, every
item with its session id and message ids. Builder's working choice, open for Todd: with no answer yet, the file holds
the question and the results list.

Order 023: a card's result (a summary, what was decided, the carry-forward pack) is written the same way, by
card_document(): the question, the result under its own heading, its sources, and the one result it came from.

Order 028: a research list (harness/research.document) is written the same way: the question, how much was read, and
every item found, each with who said it, platform, date, title, session id, message id and its short quote.
"""

import datetime as dt
import re
import shutil
import subprocess
import sys
from pathlib import Path

FORMATS = {"fmt_docx": "docx", "fmt_pdf": "pdf", "fmt_md": "md"}
DESTINATIONS = ("dest_downloads", "dest_folder")
FOLDER_PROMPT = "Harvest: choose the folder for the file"
DIALOG_TIMEOUT = 300           # seconds the folder dialog waits for someone at the Mac; builder's choice, open for Todd
STEM = "harvest-answer"


class CannotWrite(Exception):
    """Nothing was written; the message says why."""


def downloads_dir() -> Path:
    return Path.home() / "Downloads"


def choose_folder() -> Path:
    """Show the macOS folder dialog on the Mac running the page and return the folder picked."""
    if sys.platform != "darwin" or shutil.which("osascript") is None:
        raise CannotWrite("The folder dialog can only be shown on a Mac, on the screen of the Mac running the page. "
                          "Nothing was written.")
    script = f'POSIX path of (choose folder with prompt "{FOLDER_PROMPT}")'
    try:
        p = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=DIALOG_TIMEOUT,
                           check=False)
    except subprocess.TimeoutExpired:
        raise CannotWrite(f"No folder was chosen within {DIALOG_TIMEOUT} seconds (the dialog shows on the Mac running "
                          "the page). Nothing was written.") from None
    if p.returncode != 0 or not p.stdout.strip():
        raise CannotWrite("No folder was chosen (the dialog was cancelled or could not be shown). Nothing was written.")
    return Path(p.stdout.strip())


def ticks(ticked_ids) -> tuple[list[str], list[str]]:
    """(format ids, destination ids) among the ticked ids, in registry order."""
    ids = set(ticked_ids or [])
    return [f for f in FORMATS if f in ids], [d for d in DESTINATIONS if d in ids]


def document(question: str, answer: dict | None, cards: list[dict], model: str | None = None,
             now: dt.datetime | None = None) -> dict:
    """What the file holds. `answer`: {text, sources, settled, model} or None."""
    now = now or dt.datetime.now().astimezone()
    return {"title": "Harvest answer", "question": question, "written": now.strftime("%Y-%m-%d %H:%M %Z").strip(),
            "model": (answer or {}).get("model") or model,
            "answer": (answer or {}).get("text"), "sources": (answer or {}).get("sources") or [],
            "results": [{"rank": i, "title": c.get("title") or "(untitled)", "date": c.get("date"),
                         "platform": c.get("platform"), "session_id": c.get("session_id"),
                         "message_ids": list(c.get("message_ids") or [])} for i, c in enumerate(cards, 1)]}


def card_document(question: str, result: dict, now: dt.datetime | None = None) -> dict:
    """Order 023: what the file holds for one card's result. `result`: {heading, stem, text, sources, model,
    session_id, title, platform, message_ids, notes}."""
    doc = document(question, {"text": result.get("text"), "sources": result.get("sources") or [],
                              "model": result.get("model")},
                   [{"title": result.get("title"), "platform": result.get("platform"),
                     "session_id": result.get("session_id"), "message_ids": result.get("message_ids") or []}],
                   now=now)
    doc.update(title=f"Harvest: {result['heading']}", heading=result["heading"], stem=result.get("stem") or STEM,
               notes=list(result.get("notes") or []))
    return doc


def _lines(doc: dict) -> list[tuple[str, str]]:
    """The document as (kind, text) lines: h1, h2, p, li. Every writer draws these."""
    out = [("h1", doc["title"]), ("p", f"Question: {doc['question']}"), ("p", f"Written: {doc['written']}")]
    if doc.get("model"):
        out.append(("p", f"Model: {doc['model']}"))
    if "items" in doc:            # order 028: a research list, every item with its ids and who said it
        out += [("p", n) for n in doc.get("notes") or []]
        out.append(("h2", f"{doc.get('heading') or 'Found'} ({len(doc['items'])})"))
        if not doc["items"]:
            out.append(("p", "Nothing was found."))
        def place(x):
            meta = " | ".join(str(v) for v in (x.get("platform"), x.get("date"), x.get("title")) if v)
            quote = f' | "{x["quote"]}"' if x.get("quote") else ""
            check = "" if x.get("quote_checked", True) else " (quote not found word for word in the message)"
            return f"{meta} | session {x['session_id']} | message {x['message_id']}{quote}{check}"

        for i, x in enumerate(doc["items"], 1):
            src = x.get("sources") or [x]
            if len(src) < 2:
                out.append(("li", f"{i}. {x['what']} | said by {x['said_by']} | {place(x)}"))
                continue
            # order 032: the same idea found in several places, once, with every place it was found
            chats = len({s["session_id"] for s in src})
            out.append(("li", (f"{i}. {x['what']} | said by {x['said_by']} | found in {len(src)} places, "
                               f"{chats} chat{'' if chats == 1 else 's'}")))
            for j, s in enumerate(src, 1):
                out.append(("li", f"    {i}.{j} said by {s['said_by']} | {s['what']} | {place(s)}"))
        return out
    out.append(("h2", doc.get("heading") or "Answer"))
    if doc["answer"]:
        out += [("p", para) for para in re.split(r"\n\s*\n", doc["answer"]) if para.strip()]
    else:
        out.append(("p", "No answer was written for this search."))
    out += [("p", n) for n in doc.get("notes") or []]
    if doc["sources"]:
        out.append(("h2", "Sources"))
        for s in doc["sources"]:
            where = f" (result {s['card']}: {s['title']})" if s.get("card") else ""
            check = "" if s.get("in_material", True) else " (not in the material the answer read)"
            msg = f"message {s['message_id']}" if s.get("message_id") else "the whole session"   # order 029: [S:..] alone
            out.append(("li", f"Session {s['session_id']}, {msg}{where}{check}"))
    out.append(("h2", "Results" if len(doc["results"]) != 1 or not doc.get("heading") else "From"))
    for r in doc["results"]:
        meta = " | ".join(str(x) for x in (r["date"], r["platform"]) if x)
        ids = ", ".join(r["message_ids"]) or "none named"
        out.append(("li", f"{r['rank']}. {r['title']}" + (f" | {meta}" if meta else "")
                    + f" | session {r['session_id']} | messages {ids}"))
    return out


def to_markdown(doc: dict) -> bytes:
    prefix = {"h1": "# ", "h2": "## ", "p": "", "li": "- "}
    text = ""
    for kind, line in _lines(doc):
        text += prefix[kind] + line + ("\n" if kind == "li" else "\n\n")
    return text.rstrip("\n").encode("utf-8") + b"\n"


def to_docx(doc: dict) -> bytes:
    import io

    import docx
    d = docx.Document()
    for kind, line in _lines(doc):
        if kind == "h1":
            d.add_heading(line, level=1)
        elif kind == "h2":
            d.add_heading(line, level=2)
        elif kind == "li":
            d.add_paragraph(line, style="List Bullet")
        else:
            d.add_paragraph(line)
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def to_pdf(doc: dict) -> bytes:
    import io
    from xml.sax.saxutils import escape

    from reportlab.lib.pagesizes import letter
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph, SimpleDocTemplate
    styles = getSampleStyleSheet()
    style = {"h1": styles["Heading1"], "h2": styles["Heading2"], "p": styles["BodyText"], "li": styles["BodyText"]}
    buf = io.BytesIO()
    flow = [Paragraph(("• " if kind == "li" else "") + escape(line).replace("\n", "<br/>"), style[kind])
            for kind, line in _lines(doc)]
    SimpleDocTemplate(buf, pagesize=letter, title=doc["title"]).build(flow)
    return buf.getvalue()


WRITERS = {"md": to_markdown, "docx": to_docx, "pdf": to_pdf}


def write_new(folder: Path, stem: str, ext: str, data: bytes) -> Path:
    """Write to folder/stem.ext, or stem-2.ext, stem-3.ext, ...: never over an existing file."""
    folder = Path(folder)
    n = 1
    while True:
        path = folder / (f"{stem}.{ext}" if n == 1 else f"{stem}-{n}.{ext}")
        try:
            with open(path, "xb") as f:
                f.write(data)
            return path
        except FileExistsError:
            n += 1


def write(doc: dict, ticked_ids, choose=choose_folder, downloads=downloads_dir, now: dt.datetime | None = None
          ) -> list[str]:
    """Write `doc` in every ticked format to every ticked destination. Returns the paths written.

    The folders are settled first (the dialog only when "a folder I choose" is ticked); if one can't be, nothing is
    written and CannotWrite says why."""
    fmts, dests = ticks(ticked_ids)
    if not fmts or not dests:
        raise CannotWrite("Tick a format and a destination to write a file.")
    folders = []
    for dest in dests:
        folder = Path(downloads()) if dest == "dest_downloads" else Path(choose())
        if not folder.is_dir():
            raise CannotWrite(f"{folder} is not a folder on the Mac running the page. Nothing was written.")
        folders.append(folder)
    data = {FORMATS[f]: WRITERS[FORMATS[f]](doc) for f in fmts}      # build every file before writing any
    stem = f"{doc.get('stem') or STEM}-{(now or dt.datetime.now().astimezone()).strftime('%Y%m%d-%H%M%S')}"
    return [str(write_new(folder, stem, ext, blob)) for folder in dict.fromkeys(folders) for ext, blob in data.items()]
