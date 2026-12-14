"""The one help file: parsing, surfaces, and checks that it only says things that are true."""

import re
from pathlib import Path

import pytest

from harness import helptext, router

ROOT = Path(__file__).resolve().parents[1]


def _write(tmp_path, body):
    p = tmp_path / "help.md"
    p.write_text(body)
    return p


def test_parse_tags_questions_and_comments(tmp_path):
    p = _write(tmp_path, """<!-- ignored -->
## One {web}
Para one.
- bullet a
> a question

## Two {terminal}
Para two.

## Three
Para three.
""")
    web = helptext.load_help("web", p)
    assert [s.title for s in web] == ["One", "Three"]
    assert web[0].paragraphs == ["Para one."] and web[0].bullets == ["bullet a"] and web[0].questions == ["a question"]
    assert [s.title for s in helptext.load_help("terminal", p)] == ["Two", "Three"]
    assert helptext.help_questions(web) == {"One": ["a question"]}
    assert "questions" not in web[0].for_reader()
    with pytest.raises(ValueError):
        helptext.load_help("phone", p)


def test_plain_text_for_the_terminal():
    text = helptext.render_plain(helptext.load_help("terminal"), width=60)
    assert "COMMANDS" in text and "/find" in text and max(len(l) for l in text.splitlines()) <= 60


@pytest.mark.parametrize("surface", ["web", "terminal"])
def test_every_surface_has_unique_sections_and_the_ones_the_router_names(surface):
    sections = helptext.load_help(surface)
    titles = [s.title for s in sections]
    assert len(titles) == len(set(titles))
    assert router.DEFAULT_SECTION in titles                       # the router's fallback section exists
    assert all(s.paragraphs for s in sections)
    assert all(len(s.questions) >= 3 for s in sections), "each section needs example questions to match on"


def test_the_pop_up_never_shows_the_example_questions():
    from frontend.webapp import load_help
    for s in load_help():
        assert set(s) == {"title", "paragraphs", "bullets"}


def test_terminal_help_only_names_commands_the_terminal_has():
    text = " ".join(" ".join(s.paragraphs + s.bullets) for s in helptext.load_help("terminal"))
    source = (ROOT / "frontend" / "chat.py").read_text()
    for cmd in set(re.findall(r"(?<![\w/])/([a-z]+)\b", text)):
        assert f'"/{cmd}"' in source or f"/{cmd}" in source.split("Commands while chatting")[1][:900], cmd


def test_web_help_only_names_things_the_page_has():
    text = " ".join(" ".join(s.paragraphs) for s in helptext.load_help("web"))
    page = (ROOT / "frontend/templates/app.html").read_text() + (ROOT / "frontend/static/harvest.js").read_text()
    for phrase, evidence in [("New search", "New search"), ("Details", "Details"), ("Ctrl+`", "Backquote"),
                             ("sprig", 'id="egg"')]:
        assert phrase in text and evidence in page, phrase
