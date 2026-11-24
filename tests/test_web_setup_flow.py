"""The setup after the welcome screens: where a login continues, each step's buttons and the one mark they raise,
finishing (also twice, and a finish stored by the older seven welcome screens), unknown steps, the anti-forgery check,
the Setup checklist's states with made-up settings and resume, and Ollama asked on the Scoring screen only."""

import re

import pytest
from helpers import csrf, log_in, post, settings
from test_web_welcome import DONE, store

from app import db
from app.config import AIRole, AISettings, RoleSettings
from app.llm import ollama
from app.scoring import files
from app.web import setup_flow, welcome

RESUME = "\\documentclass{article}\\begin{document}" + "Sam Sample, a made-up resume for the tests only. " * 10
NEXT = {"resume": "/setup/jobs", "jobs": "/setup/scoring", "scoring": "/setup/extras", "extras": "/setup/done",
        "done": "/summary"}  # fmt: skip
BACK = {"resume": "/welcome/6", "jobs": "/setup/resume", "scoring": "/setup/jobs", "extras": "/setup/scoring",
        "done": "/setup/extras"}  # fmt: skip
STATE = re.compile(r'<strong>([^<]+)</strong> <span class="mark[^"]*">([^<]+)</span>')


@pytest.fixture
def chosen(data_dir, tmp_path, monkeypatch):
    """Made-up settings with roles, sources and the local evaluator, and a stand-in scoring file; no resume yet."""
    fake = files.SetupFile("fake.bin", "a fake file", "https://files.example/fake.bin", 4, "0" * 64)
    (tmp_path / "cache").mkdir()
    (tmp_path / "cache" / fake.name).write_bytes(b"fake")
    monkeypatch.setattr(files, "FILES", (fake,))
    monkeypatch.setattr(files, "cache_dir", lambda: tmp_path / "cache")
    config = {"config": settings(data_dir)}
    monkeypatch.setattr(setup_flow, "load_config", lambda: config["config"])
    return config


@pytest.fixture
def asked(monkeypatch):
    """Ollama's check, never really sent: the roles it was asked about."""
    roles = []

    def status(role):
        roles.append(role)
        return False, "Fake Ollama line for the test."

    monkeypatch.setattr(ollama, "status", status)
    return roles


def mark(conn):
    return conn.execute("SELECT reached, finished_on FROM welcome").fetchone()


def checklist(client):
    return dict(STATE.findall(client.get("/setup").text))


def log_in_again(client):
    client.post("/logout", data={"csrf_token": csrf(client)})
    return log_in(client).headers["location"]


@pytest.mark.parametrize(
    ("reached", "address"),
    [*((number, f"/welcome/{number + 1}") for number in range(1, 6)), (6, "/setup/resume"), (7, "/setup/jobs"),
     (8, "/setup/scoring"), (9, "/setup/extras"), (10, "/setup/done"), (11, "/setup/done")],
)  # fmt: skip
def test_the_setup_continues_after_the_furthest_next_until_it_is_finished(conn, reached, address):
    assert setup_flow.continue_at(conn) == "/welcome/1"  # no mark yet
    with conn:
        conn.execute(welcome.REACHED, (reached,))
    assert setup_flow.continue_at(conn) == address
    with conn:
        conn.execute(setup_flow.FINISH, ("2026-11-20T10:00:00+00:00",))
    assert setup_flow.continue_at(conn) is None


def test_a_finish_stored_by_the_older_seven_screens_never_sends_back_into_the_setup(client, conn):
    with conn:
        conn.execute("INSERT INTO welcome (id, reached, finished_on) VALUES (1, 7, '2026-11-16T10:00:00+00:00')")
    assert log_in(client).headers["location"] == "/summary"
    assert "setup is not finished" not in client.get("/summary").text


@pytest.mark.parametrize("name", setup_flow.SCREENS)
def test_only_next_raises_the_mark_and_each_button_goes_where_it_says(client, conn, name):
    log_in(client)
    assert post(client, f"/setup/{name}", go="back").headers["location"] == BACK[name]
    assert post(client, f"/setup/{name}", go="later").headers["location"] == "/summary"
    assert post(client, f"/setup/{name}", go="odd").headers["location"] == f"/setup/{name}"
    assert mark(conn) is None
    assert post(client, f"/setup/{name}", go="next").headers["location"] == NEXT[name]
    reached, finished = mark(conn)
    assert (reached, bool(finished)) == (7 + setup_flow.SCREENS.index(name), name == "done")
    assert log_in_again(client) == (setup_flow.continue_at(conn) or "/summary")


def test_an_older_tab_never_lowers_the_mark(client, conn):
    log_in(client)
    post(client, "/setup/extras", go="next")
    post(client, "/setup/resume", go="next")  # an older tab
    assert mark(conn) == (10, None) and log_in_again(client) == "/setup/done"


def test_finishing_twice_keeps_the_first_finish_and_nothing_unfinishes(client, conn, monkeypatch):
    log_in(client)
    for when in ("2026-11-20T10:00:00+00:00", "2026-11-21T10:00:00+00:00"):
        monkeypatch.setattr(db, "now", lambda when=when: when)
        assert post(client, "/setup/done", go="next").headers["location"] == "/summary"
    post(client, "/setup/resume", go="next")
    post(client, "/welcome/2", go="next")
    assert mark(conn) == (11, "2026-11-20T10:00:00+00:00") and log_in_again(client) == "/summary"


@pytest.mark.parametrize("name", ["about", "Resume", "x", "setup", "password2", "%2e%2e"])
def test_an_unknown_step_is_not_found_and_saves_nothing(client, conn, name):
    log_in(client)
    for answer in (client.get(f"/setup/{name}"), post(client, f"/setup/{name}", go="next")):
        assert answer.status_code == 404 and "Page not found." in answer.text
    assert mark(conn) is None


def test_the_password_step_stays_the_first_password_page_s(client):
    log_in(client)  # a password exists: that page sends to the login page, as before
    for answer in (client.get("/setup/password", follow_redirects=False), post(client, "/setup/password", go="next")):
        assert answer.headers["location"] == "/login"


def test_the_setup_needs_a_login_and_the_pages_token(client, conn):
    for address in ("/setup", "/setup/resume", "/setup/done"):
        assert client.get(address, follow_redirects=False).headers["location"] == "/login"
    assert client.post("/setup/done", data={"go": "next"}, follow_redirects=False).headers["location"] == "/login"
    log_in(client)
    for token in ({}, {"csrf_token": "wrong"}):
        answer = client.post("/setup/done", data={"go": "next"} | token, follow_redirects=False)
        assert answer.status_code == 403
    assert mark(conn) is None


@pytest.mark.parametrize("name", setup_flow.SCREENS)
def test_each_screen_shows_its_place_and_its_buttons_next_first(client, chosen, asked, name):
    log_in(client)
    text = client.get(f"/setup/{name}").text
    number = list(setup_flow.STEPS).index(name) + 1
    assert f"Step {number} of 7: {setup_flow.STEPS[name]}" in text and f'action="/setup/{name}"' in text
    buttons = re.findall(r'name="go" value="(\w+)"', text)
    assert buttons == (["next", "back"] if name == "done" else ["next", "back", "later"])


def test_the_screens_link_where_each_thing_is_set(client, chosen, asked):
    log_in(client)
    pages = {name: client.get(f"/setup/{name}").text for name in setup_flow.SCREENS}
    assert "No resume yet is fine: jobs are collected without it, and scoring waits for it." in pages["resume"]
    assert "Save it as <code>resume.tex</code> in your data" in pages["resume"]
    for link in ("/settings#roles", "/settings#lists", "/settings#boards", "/settings#feeds", "/boards"):
        assert f'href="{link}"' in pages["jobs"]
    for link in ("/settings/gmail", "/settings/plugin", "/settings/phone"):
        assert f'href="{link}"' in pages["extras"]
    assert "python -m app.score setup" in pages["scoring"] and 'href="/settings/scoring-model"' in pages["scoring"]
    assert 'value="next" class="primary">Finish and go to the Summary</button>' in pages["done"]
    assert "The first collection starts by itself" in pages["done"]


def test_the_checklist_with_nothing_set(client):
    log_in(client)
    text = client.get("/setup").text
    assert checklist(client) == {
        "Create your password": "done", "About you": "to do", "Your resume": "to do", "What jobs": "to do",
        "Scoring": "to do", "Optional extras": "optional", "Done": "to do",
    }  # fmt: skip
    assert "Still missing: full name, email, phone, city, country" in text
    assert text.count("Settings file not found at data/config.yaml.") == 3 and setup_flow.NOT_FINISHED in text
    assert 'href="/welcome">Open About you' in text and 'href="/setup/done">Open Done' in text


def test_the_checklist_follows_what_is_saved(client, conn, data_dir, chosen):
    log_in(client)
    states = checklist(client)
    assert (states["What jobs"], states["Your resume"], states["Scoring"]) == ("done", "to do", "to do")
    assert "Resume not found: save your LaTeX resume" in client.get("/setup/resume").text
    (data_dir / "resume.tex").write_text(RESUME, encoding="utf-8")
    store(data_dir, **DONE)
    post(client, "/setup/done", go="next")
    assert set(checklist(client).values()) == {"done", "optional"}
    chosen["config"] = chosen["config"].model_copy(update={"roles": RoleSettings()})
    text = client.get("/setup").text
    assert checklist(client)["What jobs"] == "to do" and setup_flow.NO_JOBS in text and "data/config.yaml" not in text


def test_only_the_scoring_screen_asks_ollama_and_never_for_a_cloud_service(client, chosen, asked):
    log_in(client)
    for address in ("/setup", "/setup/resume", "/setup/done", "/summary"):
        client.get(address)
    assert asked == []
    assert "Fake Ollama line for the test." in client.get("/setup/scoring").text
    assert asked == [chosen["config"].ai.evaluator]
    claude = AIRole(service="anthropic", model="claude-sonnet-5-5", key_name="anthropic")
    chosen["config"] = chosen["config"].model_copy(update={"ai": AISettings(evaluator=claude)})
    text = client.get("/setup/scoring").text
    assert len(asked) == 1 and "This page never contacts a cloud service: press Test on" in text
    assert "claude-sonnet-5-5" in text and "The box for sending your resume to api.anthropic.com" in text


def test_settings_links_the_checklist(client):
    log_in(client)
    assert '<a href="/setup">Setup checklist</a>' in client.get("/settings").text
