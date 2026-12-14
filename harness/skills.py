"""Skills for requests that repeat (order 036). A skill is a plain file in skills/ (see skills/README.md).

Todd, Dec 13: "we could build skills that recognize repeititve reeusts. build a skill for receipe requests so that
when asked we tell the intelligence loop to offer and to build receipes."

`match(text)` picks the skill a typed question belongs to, by plain word matching, with no model call. The router
(harness/router.py) searches a matched question and never refuses it; find mode adds the skill's Search text to its
prompt (harness/agent.py); the answer adds its Answer text (frontend/answer.py). Nothing here reads the archive or
calls a model, and nothing here ever raises: a skill file that can't be read is skipped.

Builder's working choices, open for Todd: plain word matching (any one listed word or phrase, as whole words, any
case); the first file in name order wins when two match; a skill file with no match words never matches.
"""

import re
from dataclasses import dataclass, field
from pathlib import Path

SKILLS_DIR = Path(__file__).resolve().parents[1] / "skills"


@dataclass
class Skill:
    name: str
    label: str
    match: list = field(default_factory=list)
    search: str = ""          # added to the find-mode prompt
    answer: str = ""          # added to the answer prompt
    path: str = ""

    def matches(self, text: str) -> bool:
        return any(re.search(r"(?<!\w)" + re.escape(w) + r"(?!\w)", text or "", re.I) for w in self.match)

    def brief(self) -> dict:
        """What the page and the trace show."""
        return {"name": self.name, "label": self.label}


def _sections(body: str) -> dict:
    """{"search": text, "answer": text} from the file's `## Search` and `## Answer` sections."""
    out, current, lines = {}, None, []
    for line in body.splitlines():
        m = re.match(r"^##\s+(\w+)\s*$", line)
        if m:
            if current:
                out[current] = "\n".join(lines).strip()
            current, lines = m.group(1).lower(), []
        elif current:
            lines.append(line)
    if current:
        out[current] = "\n".join(lines).strip()
    return out


def parse(text: str, stem: str = "") -> Skill:
    head, body = {}, text
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", text or "", re.S)
    if m:
        for line in m.group(1).splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                head[k.strip().lower()] = v.strip()
        body = m.group(2)
    sec = _sections(body)
    name = head.get("name") or stem
    return Skill(name=name, label=head.get("label") or name.replace("_", " ").replace("-", " ").title(),
                 match=[w.strip() for w in (head.get("match") or "").split(",") if w.strip()],
                 search=sec.get("search", ""), answer=sec.get("answer", ""))


def load(folder: Path | str | None = None) -> list[Skill]:
    """Every skill file in `folder` (default skills/), in name order. README.md is not a skill."""
    folder = Path(folder) if folder else SKILLS_DIR
    out = []
    try:
        files = sorted(p for p in folder.glob("*.md") if p.name.lower() != "readme.md")
    except OSError:
        return out
    for p in files:
        try:
            s = parse(p.read_text(), p.stem)
        except (OSError, UnicodeDecodeError):
            continue
        s.path = str(p)
        out.append(s)
    return out


def match(text: str, folder: Path | str | None = None) -> Skill | None:
    """The first skill whose words appear in `text`, or None. Never raises."""
    try:
        for s in load(folder):
            if s.matches(text):
                return s
    except Exception:          # noqa: BLE001  a skill problem must never lose a search
        return None
    return None


def get(name: str | None, folder: Path | str | None = None) -> Skill | None:
    """The skill with this name, or None."""
    if not name:
        return None
    for s in load(folder):
        if s.name == name:
            return s
    return None


def addition(skill: Skill | None, part: str) -> str:
    """The text a prompt gets for this skill's `part` ("search" or "answer"), with its heading; "" with no skill."""
    if skill is None:
        return ""
    text = getattr(skill, part, "") or ""
    if not text.strip():
        return ""
    return f"\n\n## Skill: {skill.label}\n\n{text.strip()}\n"


# --- order 037: changing a skill file (only on Todd's approval, through harness/skill_hook.py) ------------------------

SECTIONS = ("label", "match", "search", "answer")
NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")


def valid_name(name: str) -> bool:
    """A new skill's name: lower-case letters, digits and hyphens, so it is also a safe file name."""
    return bool(NAME.match(name or "")) and name != "readme"


def file_for(name: str, folder: Path | str | None = None) -> Path:
    """The file a skill lives in: its own file when one has that name inside it, else <name>.md."""
    folder = Path(folder) if folder else SKILLS_DIR
    for s in load(folder):
        if s.name == name and s.path:
            return Path(s.path)
    return folder / f"{name}.md"


def render(name: str, label: str, match: str, search: str, answer: str) -> str:
    """A new skill file in the shape skills/README.md describes."""
    return (f"---\nname: {name}\nlabel: {_one_line(label)}\nmatch: {_one_line(match)}\n---\n"
            f"## Search\n\n{(search or '').strip()}\n\n## Answer\n\n{(answer or '').strip()}\n")


def _one_line(text: str) -> str:
    return " ".join((text or "").split())


def replace_section(text: str, section: str, new: str) -> str:
    """The skill file `text` with one part replaced: `label` or `match` (a header line) or `search` or `answer` (the
    section under its `## ` heading, up to the next one). A part the file lacks is added. The rest is kept as it is."""
    section = section.lower()
    if section not in SECTIONS:
        raise ValueError(f"No such part of a skill: {section}")
    text = text or ""
    if section in ("label", "match"):
        m = re.match(r"^(---\s*\n)(.*?)(\n---\s*\n?)(.*)$", text, re.S)
        line = f"{section}: {_one_line(new)}"
        if not m:
            return f"---\n{line}\n---\n" + text
        head = m.group(2).splitlines()
        for i, h in enumerate(head):
            if h.split(":", 1)[0].strip().lower() == section:
                head[i] = line
                break
        else:
            head.append(line)
        return m.group(1) + "\n".join(head) + m.group(3) + m.group(4)
    title = section.capitalize()
    lines = text.splitlines()
    start = next((i for i, ln in enumerate(lines) if re.match(rf"^##\s+{title}\s*$", ln, re.I)), None)
    block = [f"## {title}", "", (new or "").strip(), ""]
    if start is None:
        body = text.rstrip("\n")
        return (body + "\n\n" if body else "") + "\n".join(block)
    end = next((i for i in range(start + 1, len(lines)) if re.match(r"^##\s+\w+\s*$", lines[i])), len(lines))
    out = lines[:start] + block + lines[end:]
    return "\n".join(out).rstrip("\n") + "\n"


def section_text(skill: "Skill | None", section: str) -> str:
    """What one part of a skill says now ("" for a skill that does not exist)."""
    if skill is None:
        return ""
    if section == "match":
        return ", ".join(skill.match)
    return getattr(skill, section, "") or ""
