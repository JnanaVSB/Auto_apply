"""The setup after the welcome screens: where a login continues, each step's buttons and the one mark they raise,
finishing (also twice, and a finish stored by the older seven welcome screens), unknown steps, the anti-forgery check,
the Setup checklist's states with made-up settings and resume, Ollama asked on the Scoring screen only, saving a
made-up resume from the resume screen (refusals, the replace tick, a link, a failed write, login and token), and
saving roles from the What jobs screen (only the roles change; refusals, odd values, a failed write, the token)."""

import errno
import hashlib
import logging
import os
import re
import stat

import pytest
import yaml
from helpers import csrf, log_in, post, settings
from test_web_welcome import DONE, store

from app import db
from app.config import AIRole, AISettings, RoleSettings, load_config
from app.llm import ollama
from app.resume import MAX_BYTES, RESUME_FILE
from app.scoring import files
from app.web import actions, setup_flow, welcome

RESUME = "\\documentclass{article}\\begin{document}" + "Sam Sample, a made-up resume for the tests only. " * 10
OTHER = RESUME + " Kim Example joined later."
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
def test_only_next_raises_the_mark_and_each_button_goes_where_it_says(client, conn, example, name):
    log_in(client)
    assert post(client, f"/setup/{name}", go="back").headers["location"] == BACK[name]
    assert post(client, f"/setup/{name}", go="later").headers["location"] == "/summary"
    assert post(client, f"/setup/{name}", go="odd").headers["location"] == f"/setup/{name}"
    assert mark(conn) is None
    roles = {"keywords": "auditor"} if name == "jobs" else {}  # Next on What jobs saves at least one role
    assert post(client, f"/setup/{name}", go="next", **roles).headers["location"] == NEXT[name]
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
    assert "Choose its .tex file or paste its LaTeX below" in pages["resume"]
    assert "data-upload data-unsaved " in pages["resume"] and 'src="/static/unsaved.js"' in pages["resume"]
    for link in ("/settings#lists", "/settings#boards", "/settings#feeds", "/boards"):
        assert f'href="{link}"' in pages["jobs"]
    # the roles are asked on the step itself, with examples from several fields and what the lists mostly hold
    assert 'name="keywords"' in pages["jobs"] and 'name="simplify_categories"' in pages["jobs"]
    examples = ("financial analyst", "registered nurse", "software engineer", "mostly hold tech, data and new-graduate")
    for words in examples:
        assert words in pages["jobs"]
    assert "data-unsaved" in pages["jobs"] and 'src="/static/unsaved.js"' in pages["jobs"]
    for link in ("/settings/gmail", "/settings/plugin", "/settings/phone"):
        assert f'href="{link}"' in pages["extras"]
    assert 'href="/settings/scoring-model"' in pages["scoring"]
    assert "python -m app.score setup" not in pages["scoring"]  # the scoring files are there: nothing to do
    assert 'value="next" class="primary">Finish and go to the Summary</button>' in pages["done"]
    assert 'Nothing is collected until you press Collect now on the <a href="/collect">Collect</a>' in pages["done"]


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
    assert setup_flow.NOT_CHECKED in client.get("/setup").text  # the checklist never asks the model
    assert setup_flow.NOT_CHECKED in client.get("/setup/done").text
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
    row = (
        r'<a class="set-row set-link" href="/setup">\s*<span class="set-text">\s*<span class="set-name">'
        "Setup checklist<"
    )
    assert re.search(row, client.get("/settings").text)  # a link row under General


def test_the_resume_screen_offers_a_file_or_a_paste_and_the_replace_tick(client, chosen):
    log_in(client)
    text = client.get("/setup/resume").text
    assert f'action="{setup_flow.SAVE_RESUME}" class="stacked" data-upload' in text
    assert f'data-max-bytes="{MAX_BYTES}">' in text  # the browser refuses a bigger file without sending it
    assert f'<p class="error" role="alert" data-too-big hidden>{setup_flow.TOO_BIG_LINE}</p>' in text
    assert '<input type="file" accept=".tex">' in text and '<button type="submit" class="primary">Save resume' in text
    assert 'value="next">Next</button>' in text  # Save resume is this screen's one main button
    assert '<textarea name="latex"' in text and 'name="replace" value="yes"' in text
    assert "scores made with the old resume then become out of date" in text
    assert '<script src="/static/upload.js" defer></script>' in text


def test_a_chosen_file_or_pasted_text_is_saved_and_the_same_again_changes_nothing(client, chosen, data_dir):
    log_in(client)
    path = data_dir / RESUME_FILE
    answer = post(client, setup_flow.SAVE_RESUME, **{"file.0.name": "Resume.TEX", "file.0.latex": RESUME})
    assert answer.headers["location"] == "/setup/resume?saved=1"
    text = client.get(answer.headers["location"]).text
    assert "Saved." in text and '<span class="mark ok">done</span>' in text
    assert path.read_text(encoding="utf-8") == RESUME and stat.S_IMODE(path.stat().st_mode) == 0o600
    before = (path.stat().st_ino, path.stat().st_mtime_ns)
    assert post(client, setup_flow.SAVE_RESUME, latex=RESUME).headers["location"] == "/setup/resume?same=1"
    assert setup_flow.SAVED["same"] in client.get("/setup/resume?same=1").text
    assert (path.stat().st_ino, path.stat().st_mtime_ns) == before and not list(data_dir.glob(".resume-*"))


@pytest.mark.parametrize(
    ("form", "words"),
    [
        ({"file.0.name": "resume.tex", "file.0.latex": ""}, "there is no text"),  # a 0-byte file
        ({"latex": "a" * (MAX_BYTES + 1)}, "over 1 MB"),  # also: this address takes a form this big
        ({"file.0.name": "resume.tex", "file.0.latex": RESUME + "�" * 20}, "look like a LaTeX text file"),
        ({"file.0.name": "resume.pdf", "file.0.latex": RESUME}, "only a .tex file"),
        ({"latex": RESUME.replace("tests", "te\x00sts")}, "null characters"),
        ({"file.0.name": "resume.tex", "file.0.latex": RESUME, "latex": RESUME}, "not both"),
    ],
)
def test_a_refused_resume_writes_nothing_and_is_never_shown_or_logged(client, chosen, data_dir, caplog, form, words):
    log_in(client)
    with caplog.at_level(logging.DEBUG):
        answer = post(client, setup_flow.SAVE_RESUME, **form)
    assert answer.status_code == 200 and "Not saved: " in answer.text and words in answer.text
    assert "Sam Sample" not in answer.text + caplog.text
    assert not os.path.lexists(data_dir / RESUME_FILE) and not list(data_dir.glob(".resume-*"))


def test_a_form_that_is_not_utf_8_is_not_read_and_writes_nothing(client, chosen, data_dir):
    log_in(client)
    body = f"csrf_token={csrf(client)}&latex=".encode() + b"\xff\xfe" + RESUME.encode()
    kind = {"content-type": "application/x-www-form-urlencoded"}
    answer = client.post(setup_flow.SAVE_RESUME, content=body, headers=kind)
    assert answer.status_code == 400 and "The form could not be read." in answer.text
    assert not os.path.lexists(data_dir / RESUME_FILE)


def test_a_saved_resume_is_replaced_only_with_the_tick(client, chosen, data_dir):
    log_in(client)
    path = data_dir / RESUME_FILE
    path.write_text(RESUME, encoding="utf-8")
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    for tick in ({}, {"replace": "no"}):
        answer = post(client, setup_flow.SAVE_RESUME, latex=OTHER, **tick)
        assert "Not saved: a resume is already saved: tick the box to replace it." in answer.text
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    answer = post(client, setup_flow.SAVE_RESUME, latex=OTHER, replace="yes")
    assert answer.headers["location"] == "/setup/resume?saved=1"
    assert path.read_text(encoding="utf-8") == OTHER and stat.S_IMODE(path.stat().st_mode) == 0o600


def test_a_failed_write_keeps_the_old_resume_and_leaves_no_partial_file(client, chosen, data_dir, monkeypatch, caplog):
    log_in(client)
    path = data_dir / RESUME_FILE
    path.write_text(RESUME, encoding="utf-8")

    def full(source, target):
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC), source)

    monkeypatch.setattr(os, "replace", full)
    with caplog.at_level(logging.DEBUG):
        answer = post(client, setup_flow.SAVE_RESUME, latex=OTHER, replace="yes")
    assert f"Not saved: could not write resume.tex in your data folder ({os.strerror(errno.ENOSPC)})." in answer.text
    assert str(data_dir) not in answer.text + caplog.text and "Kim Example" not in answer.text + caplog.text
    assert path.read_text(encoding="utf-8") == RESUME and not list(data_dir.glob(".resume-*"))


def test_a_linked_resume_tex_is_replaced_as_a_link_and_its_target_never_changes(client, chosen, data_dir, tmp_path):
    log_in(client)
    outside, path = tmp_path / "outside.tex", data_dir / RESUME_FILE
    outside.write_text(RESUME, encoding="utf-8")  # the same text: a link is never read, so it still needs the tick
    path.symlink_to(outside)
    assert "tick the box to replace it" in post(client, setup_flow.SAVE_RESUME, latex=RESUME).text
    answer = post(client, setup_flow.SAVE_RESUME, latex=OTHER, replace="yes")
    assert answer.headers["location"] == "/setup/resume?saved=1"
    assert not path.is_symlink() and path.read_text(encoding="utf-8") == OTHER
    assert outside.read_text(encoding="utf-8") == RESUME


def test_saving_a_resume_needs_a_login_and_the_pages_token(client, chosen, data_dir):
    answer = client.post(setup_flow.SAVE_RESUME, data={"latex": RESUME}, follow_redirects=False)
    assert answer.headers["location"] == "/login"
    log_in(client)
    for token in ({}, {"csrf_token": "wrong"}):
        assert client.post(setup_flow.SAVE_RESUME, data={"latex": RESUME} | token).status_code == 403
    assert not os.path.lexists(data_dir / RESUME_FILE)


def test_without_settings_the_resume_is_not_saved_and_the_screen_says_why(client, data_dir):
    log_in(client)
    answer = post(client, setup_flow.SAVE_RESUME, latex=RESUME)
    assert "Not saved: Settings file not found at data/config.yaml." in answer.text
    assert not os.path.lexists(data_dir / RESUME_FILE)


def test_the_scoring_screen_says_to_do_until_the_model_answers(client, chosen, asked, monkeypatch, data_dir):
    log_in(client)
    (data_dir / RESUME_FILE).write_text(RESUME, encoding="utf-8")
    text = client.get("/setup/scoring").text  # the fake Ollama says it is not ready
    assert '<span class="mark warn">to do</span>' in text and "Fake Ollama line for the test." in text
    assert setup_flow.NOT_CHECKED not in text
    monkeypatch.setattr(ollama, "status", lambda role: (True, "Ollama is running and the model is downloaded."))
    text = client.get("/setup/scoring").text
    assert '<span class="mark ok">done</span>' in text and setup_flow.NOT_CHECKED not in text


def test_missing_scoring_files_are_named_with_their_command(client, chosen, asked, tmp_path):
    log_in(client)
    (tmp_path / "cache" / "fake.bin").unlink()
    assert "python -m app.score setup" in client.get("/setup/scoring").text


def test_a_folder_named_resume_tex_gets_a_plain_line_never_an_error_page(client, chosen, data_dir):
    log_in(client)
    (data_dir / RESUME_FILE).mkdir()
    assert "Not saved: a resume is already saved" in post(client, setup_flow.SAVE_RESUME, latex=RESUME).text
    answer = post(client, setup_flow.SAVE_RESUME, latex=RESUME, replace="yes")
    assert answer.status_code == 200 and "Not saved: could not write resume.tex in your data folder" in answer.text


def test_a_form_over_the_limit_comes_back_to_the_resume_screen_with_one_line(client, chosen, data_dir):
    log_in(client)
    body = f"csrf_token={csrf(client)}&latex=".encode() + b"a" * (4 * 1024 * 1024)
    kind = {"content-type": "application/x-www-form-urlencoded"}
    answer = client.post(setup_flow.SAVE_RESUME, content=body, headers=kind, follow_redirects=False)
    assert (answer.status_code, answer.headers["location"]) == (303, f"/setup/resume?{setup_flow.TOO_BIG}=1")
    assert setup_flow.TOO_BIG_LINE in client.get(answer.headers["location"]).text
    assert not os.path.lexists(data_dir / RESUME_FILE)


def test_next_on_what_jobs_saves_only_the_roles(client, conn, example):
    log_in(client)
    before = yaml.safe_load(example.read_text(encoding="utf-8"))
    typed = {"keywords": "  financial analyst \n\nCPA\nCPA\n", "simplify_categories": "Finance\n"}
    assert post(client, "/setup/jobs", go="next", **typed).headers["location"] == "/setup/scoring"
    after = yaml.safe_load(example.read_text(encoding="utf-8"))
    assert after.pop("roles") == {"simplify_categories": ["Finance"], "keywords": ["financial analyst", "CPA"]}
    before.pop("roles")
    assert after == before  # sources, numbers, scoring, ai: as written
    assert stat.S_IMODE(example.stat().st_mode) == 0o600 and mark(conn)[0] == 8
    assert load_config().roles.keywords == ["financial analyst", "CPA"]


@pytest.mark.parametrize("typed", [{}, {"keywords": " \n ", "simplify_categories": "\n"}])
def test_next_with_no_roles_saves_nothing_and_stays(client, conn, example, typed):
    log_in(client)
    before = example.read_bytes()
    answer = post(client, "/setup/jobs", go="next", **typed)
    assert answer.status_code == 200 and actions.NO_ROLES in answer.text and 'role="alert"' in answer.text
    assert example.read_bytes() == before and mark(conn) is None


def test_a_refusal_keeps_what_was_typed(client, example):
    log_in(client)
    answer = post(client, "/setup/jobs", go="next", keywords=" \n ", simplify_categories="\n\n")
    assert '<textarea name="keywords" rows="5" spellcheck="false"> \n </textarea>' in answer.text
    assert '<textarea name="simplify_categories" rows="3" spellcheck="false">\n\n</textarea>' in answer.text


def test_next_with_unchanged_roles_leaves_the_file_as_written(client, conn, example):
    log_in(client)
    assert post(client, "/setup/jobs", go="next", keywords="audit\nCPA").status_code == 303
    with example.open("a", encoding="utf-8") as file:
        file.write("# a note written by hand\n")
    before = example.read_bytes()
    typed = {"keywords": " audit \n\nCPA\naudit\n", "simplify_categories": ""}  # cleans to the same roles
    assert post(client, "/setup/jobs", go="next", **typed).headers["location"] == "/setup/scoring"
    assert example.read_bytes() == before and mark(conn)[0] == 8


def test_saving_roles_needs_a_login(client, example):
    before = example.read_bytes()
    answer = client.post("/setup/jobs", data={"go": "next", "keywords": "audit"}, follow_redirects=False)
    assert answer.headers["location"] == "/login" and example.read_bytes() == before


@pytest.mark.parametrize("go", ["later", "back"])
def test_finish_later_and_back_save_nothing(client, conn, example, go):
    log_in(client)
    before = example.read_bytes()
    assert post(client, "/setup/jobs", go=go, keywords="registered nurse").status_code == 303
    assert example.read_bytes() == before


def test_the_boxes_show_the_saved_roles_and_odd_values_come_back_escaped(client, example):
    log_in(client)
    assert '<textarea name="keywords" rows="5" spellcheck="false"></textarea>' in client.get("/setup/jobs").text
    odd = ['say "hi", then <b>bold</b>', "enfermera registrada", "x" * 3000, "a, b"]
    assert post(client, "/setup/jobs", go="next", keywords="\n".join(odd)).status_code == 303
    assert load_config().roles.keywords == odd  # as typed, one per line; a comma stays inside its line
    text = client.get("/setup/jobs").text
    assert "say &#34;hi&#34;, then &lt;b&gt;bold&lt;/b&gt;" in text and "<b>bold</b>" not in text
    assert "enfermera registrada" in text and "x" * 3000 in text
    refused = post(client, "/setup/jobs", go="next", keywords=" ", simplify_categories="").text
    assert actions.NO_ROLES in refused  # what was typed comes back, escaped, and nothing changed
    assert load_config().roles.keywords == odd


def test_a_settings_file_that_fails_its_checks_still_shows_the_step(client, example):
    log_in(client)
    example.write_text("data_dir: [not, a, folder]\n", encoding="utf-8")
    answer = client.get("/setup/jobs")
    assert answer.status_code == 200
    assert '<textarea name="keywords" rows="5" spellcheck="false"></textarea>' in answer.text
    before = example.read_bytes()
    assert post(client, "/setup/jobs", go="next", keywords="audit").status_code == 200
    assert example.read_bytes() == before


def test_a_failed_save_of_the_roles_changes_nothing(client, conn, example):
    log_in(client)
    before = example.read_bytes()
    example.parent.chmod(0o500)  # the new file can't be written next to it
    try:
        answer = post(client, "/setup/jobs", go="next", keywords="audit")
    finally:
        example.parent.chmod(0o700)
    assert answer.status_code == 200 and "The settings could not be saved (" in answer.text
    assert example.read_bytes() == before and mark(conn) is None


def test_saving_roles_needs_the_pages_token(client, example):
    log_in(client)
    before = example.read_bytes()
    for token in ({}, {"csrf_token": "wrong"}):
        answer = client.post("/setup/jobs", data={"go": "next", "keywords": "audit"} | token, follow_redirects=False)
        assert answer.status_code == 403
    assert example.read_bytes() == before


def test_saving_roles_starts_no_collection(client, example, monkeypatch):
    log_in(client)
    worker, started = client.app.state.collector, []
    monkeypatch.setattr(worker, "start", lambda *args, **kwargs: started.append(args) or "")
    assert post(client, "/setup/jobs", go="next", keywords="audit").status_code == 303
    assert started == [] and not worker.running
