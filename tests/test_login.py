"""Order 016: one password for the web pages. The check runs anywhere; the route tests need Flask (on the Mac)."""

import importlib.util
import json

import pytest

from frontend import login

HAS_FLASK = importlib.util.find_spec("flask") is not None
needs_flask = pytest.mark.skipif(not HAS_FLASK, reason="Flask is not installed here")
PW = "made-up-test-password"


def test_gate_compares_and_waits_longer_after_each_wrong_try():
    waits = []
    g = login.Gate(PW, sleep=waits.append)
    assert not g.check("nope") and not g.check("") and not g.check(None)
    assert waits == [1.0, 2.0, 3.0]
    assert g.check(PW) and waits == [1.0, 2.0, 3.0]          # a right try waits nothing and resets the count
    assert not g.check("nope") and waits[-1] == 1.0
    with pytest.raises(ValueError):
        login.Gate("")


def test_lan_without_a_password_does_not_start_and_demo_needs_none():
    assert "Refusing to start" in login.startup_check(lan=True, demo=False, secret="")
    assert login.startup_check(lan=True, demo=False, secret=PW) is None
    assert login.startup_check(lan=True, demo=True, secret="") is None
    assert login.startup_check(lan=False, demo=False, secret="") is None


def test_password_comes_from_the_environment_or_env_file(tmp_path, monkeypatch):
    import config
    env = tmp_path / ".env"
    env.write_text(f"{login.ENV}={PW}\n")
    monkeypatch.delenv(login.ENV, raising=False)
    monkeypatch.setattr(config, "ENV_FILE", env)
    assert login.password() == PW
    monkeypatch.setattr(config, "ENV_FILE", tmp_path / "none.env")
    assert login.password() == ""


@needs_flask
@pytest.mark.parametrize("which", ["webapp", "web"])
def test_without_the_password_every_reading_or_spending_route_is_refused(which):
    if which == "webapp":
        from frontend.demo_model import DemoClient
        from frontend.webapp import create_app
        from harness.agent import Harness
        app = create_app(Harness(client=DemoClient(delay=0)), password=PW, sleep=lambda _s: None)
        gets = ["/api/help", "/api/trace/runs", "/api/trace/runs/demo", "/api/research/runs", "/api/research/x"]
        posts = ["/api/ask", "/api/new", "/api/trace/render", "/api/research/estimate", "/api/research/start",
                 "/api/research/x/continue", "/api/research/x/stop", "/api/research/x/write"]   # order 028
    else:
        from frontend.web import create_app
        app = create_app(lambda *a, **k: pytest.fail("a model was called"), password=PW, sleep=lambda _s: None)
        gets, posts = [], ["/ask", "/new"]
    c = app.test_client()
    assert c.get("/").status_code == 302 and c.get("/").headers["Location"].endswith("/login")
    for path in gets:
        assert c.get(path).status_code == 401, path
    for path in posts:
        assert c.post(path, json={"question": "bus idea"}).status_code == 401, path
    assert c.get("/login").status_code == 200
    bad = c.post("/login", data={"password": "wrong"})
    assert bad.status_code == 401 and PW not in bad.get_data(as_text=True)
    assert c.post("/login", data={"password": PW}).status_code == 302
    assert c.get("/").status_code == 200
    cookie = next(h for h in c.post("/login", data={"password": PW}).headers.getlist("Set-Cookie"))
    assert "HttpOnly" in cookie and "SameSite=Strict" in cookie
    c.post("/logout")
    assert c.get("/").status_code == 302


@needs_flask
def test_webapp_lan_without_a_password_does_not_start(monkeypatch, capsys):
    from frontend import webapp
    monkeypatch.setattr(login, "password", lambda: "")
    monkeypatch.setattr(webapp, "create_app", lambda *a, **k: pytest.fail("the server started"))
    assert webapp.main(["--lan"]) == 2
    assert "Refusing to start" in capsys.readouterr().err


@needs_flask
def test_web_lan_without_a_password_does_not_start(monkeypatch, capsys):
    from frontend import web
    monkeypatch.setattr(login, "password", lambda: "")
    monkeypatch.setattr(web, "create_app", lambda *a, **k: pytest.fail("the server started"))
    assert web.main(["--lan"]) == 2
    assert PW not in json.dumps(capsys.readouterr().err)
