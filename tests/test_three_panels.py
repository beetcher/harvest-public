"""Order 034: steering, summary and card panels on one screen, each scrolling and expanding; spell check on the
search field. No browser here, so these read the page's script and styles; the Mac run checks them by eye."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "frontend/static/harvest.js").read_text()
CSS = (ROOT / "frontend/static/harvest.css").read_text()
HTML = (ROOT / "frontend/templates/app.html").read_text()


def _wide():
    m = re.search(r"@media \(min-width: 1100px\) \{(.*?)\n\}", CSS, re.DOTALL)
    assert m
    return m.group(1)


def test_a_search_with_cards_makes_three_panels_in_order():
    res = JS[JS.index("else if (msg.cards.length) {"):JS.index("else turn.results.append(el('p', 'note', msg.answer));")]
    assert "panel('steering', 'Steering')" in res and "panel('summary', 'Summary')" in res and "panel('cards', 'Cards'" in res
    assert "turn.results.append(steer.sec, sum.sec, cards.sec)" in res
    assert "turn.steer = steer.body" in res and "turn.cardcol = cards.body" in res
    assert "turn.cardcol.append(hs.box)" in res and "fitPanels()" in res
    assert "(turn.steer || turn.cardcol || turn.results).append(box)" in JS     # the grid goes in the steering panel


def test_wide_window_puts_three_columns_in_one_row_and_each_body_scrolls():
    wide = _wide()
    cols = re.search(r"\.results\.panels \{ grid-template-columns: ([^;]+);", wide)
    assert cols and cols.group(1).count("fr") == 3
    assert "grid-template-rows: minmax(0, 1fr)" in wide
    assert re.search(r"\.results\.panels \.panelbody \{[^}]*overflow: auto", wide)


def test_the_row_is_sized_to_the_screen_above_the_search_box():
    fit = JS[JS.index("function fitPanels()"):JS.index("window.addEventListener('resize', fitPanels)")]
    assert "window.innerHeight - dockH" in fit and "r.style.height" in fit and "paddingBottom" in fit
    assert "window.addEventListener('resize', fitPanels)" in JS


def test_expand_takes_the_window_and_back_keeps_the_same_element():
    assert re.search(r"\.panel\.expanded \{ position: fixed; inset: 12px;", CSS)
    assert re.search(r"\.panel\.expanded \.panelbody \{[^}]*overflow: auto", CSS)
    assert "body.expanded { overflow: hidden; }" in CSS
    exp = JS[JS.index("function expand(sec)"):JS.index("function fitPanels()")]
    # Only classes change: nothing is redrawn or moved, so ticks, open results and scroll positions stay.
    assert "replaceChildren" not in exp and ".append(" not in exp and ".remove()" not in exp
    assert "'Back to all three'" in exp and "window.scrollTo(0, pageY)" in exp


def test_escape_goes_back_unless_a_sheet_or_the_trace_is_open():
    esc = JS[JS.index("window.addEventListener('keydown', e => {\n    if (e.key !== 'Escape' || !expanded)"):]
    esc = esc[:esc.index("}, true);")]
    assert ".scrim" in esc and "#trace.open" in esc and "collapse()" in esc


def test_a_result_link_scrolls_only_its_panel():
    link = JS[JS.index("thread.addEventListener('click', e => {"):JS.index("target.classList.add('flash')")]
    assert "e.preventDefault()" in link and "body.scrollTo(" in link and "collapse()" in link


def test_a_new_search_or_new_question_puts_an_expanded_panel_back():
    assert "busy = true; collapse(); dock();" in JS
    new = JS[JS.index("newBtn.addEventListener('click'"):]
    assert "collapse();" in new and "fitPanels();" in new


def test_the_search_field_checks_spelling_and_asks_the_browser_to_fix_words():
    box = re.search(r'<input id="q"[^>]*>', HTML, re.DOTALL).group(0)
    assert 'spellcheck="true"' in box and 'autocorrect="on"' in box
