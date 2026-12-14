"""The one help file (frontend/help.md), parsed for every front end (step 17, R2).

The web pop-up, the terminal's /help and the router's help match all read this file, so they cannot
disagree. Format of frontend/help.md:

    ## Section title {web}        {web}, {terminal} or {both}; no tag means both
    A paragraph shown to the reader.
    - A bullet shown to the reader.
    > an example question that should lead here     (never shown; the router matches on these)

This module reads one text file and nothing else: no model, no archive.
"""

import re
import textwrap
from dataclasses import dataclass, field
from pathlib import Path

HELP_PATH = Path(__file__).resolve().parents[1] / "frontend" / "help.md"
SURFACES = ("web", "terminal")


@dataclass
class Section:
    title: str
    surface: str                                   # web | terminal | both
    paragraphs: list = field(default_factory=list)
    bullets: list = field(default_factory=list)
    questions: list = field(default_factory=list)

    def for_reader(self) -> dict:
        """What a pop-up shows: no example questions."""
        return {"title": self.title, "paragraphs": self.paragraphs, "bullets": self.bullets}


def load_help(surface: str = "web", path=None) -> list:
    """The sections that apply to `surface` ("web" or "terminal"), in file order."""
    if surface not in SURFACES:
        raise ValueError(f"unknown surface {surface!r}; use one of {SURFACES}")
    text = (path or HELP_PATH).read_text(encoding="utf-8")
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    sections = []
    for block in re.split(r"^## +", text, flags=re.M)[1:]:
        heading, _, body = block.partition("\n")
        m = re.match(r"^(.*?)\s*\{(web|terminal|both)\}\s*$", heading.strip())
        title, tag = (m.group(1), m.group(2)) if m else (heading.strip(), "both")
        s = Section(title, tag)
        for line in (l.rstrip() for l in body.strip().splitlines()):
            if not line:
                continue
            if line.startswith("> "):
                s.questions.append(line[2:].strip())
            elif line.startswith("- "):
                s.bullets.append(line[2:].strip())
            else:
                s.paragraphs.append(line)
        if tag in ("both", surface):
            sections.append(s)
    return sections


def help_questions(sections: list) -> dict:
    """{section title: [example questions]} for the router's match."""
    return {s.title: list(s.questions) for s in sections if s.questions}


def find_section(sections: list, title: str):
    return next((s for s in sections if s.title == title), None)


def render_plain(sections: list, width: int = 88) -> str:
    """The help as plain text, for the terminal."""
    out = []
    for s in sections:
        out.append(s.title.upper())
        for p in s.paragraphs:
            out.append(textwrap.fill(p, width, initial_indent="  ", subsequent_indent="  "))
        for b in s.bullets:
            out.append(textwrap.fill(b, width, initial_indent="  - ", subsequent_indent="    "))
        out.append("")
    return "\n".join(out).rstrip() + "\n"
