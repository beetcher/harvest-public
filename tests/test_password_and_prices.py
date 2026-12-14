"""Order 025: the Show/Hide button on the login box, and each model choice's price per 1M tokens.

Made-up password, the price book seeded from config.PRICES in a temp spend store. No model, no network. The page
tests need Flask; where it is not installed (the cloud draft) they skip and the rest still run."""

import importlib.util

import pytest

import config
from frontend import grid, login
from harvest_db import spend

HAS_FLASK = importlib.util.find_spec("flask") is not None
needs_flask = pytest.mark.skipif(not HAS_FLASK, reason="Flask is not installed here")
PW = "made-up-test-password"


@pytest.fixture
def sp(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "SPEND_STORE", tmp_path / "spend" / "spend.db")
    c = spend.connect()
    yield c
    c.close()


def _models():
    return [{"name": k, "id": v} for k, v in config.MODELS.items()]


def test_login_box_starts_hidden_and_the_button_never_submits():
    page = login.PAGE.format(message="")
    assert 'id="pw" name="password" type="password"' in page
    assert '<button type="button" id="pwshow" aria-controls="pw" aria-pressed="false" aria-label="Show password">' in page
    assert 'i.type=show?"text":"password"' in page          # the switch happens in the browser, nothing is sent
    assert page.count('type="submit"') == 1


def test_each_model_shows_both_prices_from_the_price_book_and_an_unpriced_one_says_so(sp):
    by_id = {m["id"]: m for m in grid.model_choices(sp, _models())}
    for mid, (pin, pout) in config.PRICES.items():
        if mid in by_id:
            assert by_id[mid]["input_per_mtok"] == pin and by_id[mid]["output_per_mtok"] == pout
            assert by_id[mid]["price"] == f"{grid.money(pin)} in / {grid.money(pout)} out per 1M"
    assert by_id["claude-haiku-5-5"]["price"] == "$0.10 in / $0.50 out per 1M"
    unpriced = [m for m in by_id.values() if m["id"] not in config.PRICES]
    assert unpriced and all(m["price"] == "no price" and m["input_per_mtok"] is None for m in unpriced)


def test_a_newer_price_in_the_book_is_the_one_shown_and_no_store_means_no_price(sp):
    spend.add_price(sp, "claude-haiku-5-5", 0.125, 0.6, "2026-12-01", "made-up test row", effective_from="2026-12-01")
    haiku = next(m for m in grid.model_choices(sp, _models()) if m["id"] == "claude-haiku-5-5")
    assert haiku["price"] == "$0.125 in / $0.60 out per 1M"
    assert all(m["price"] == "no price" for m in grid.model_choices(None, _models()))


@needs_flask
def test_page_dropdown_shows_the_prices_and_login_works_as_before(sp):
    from frontend.demo_model import DemoClient
    from frontend.webapp import create_app
    from harness.agent import Harness
    c = create_app(Harness(client=DemoClient(delay=0)), password=PW, sleep=lambda _s: None).test_client()
    form = c.get("/login").get_data(as_text=True)
    assert 'id="pwshow"' in form and 'type="password"' in form
    assert c.post("/login", data={"password": "wrong"}).status_code == 401
    assert c.post("/login", data={"password": PW}).status_code == 302
    page = c.get("/").get_data(as_text=True)
    for m in grid.model_choices(sp, _models()):
        assert f'({m["id"]}): {m["price"]}</option>' in page
