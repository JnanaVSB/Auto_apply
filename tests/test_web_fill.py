# ruff: noqa: F811 (door, limits and phone_dashboard are fixtures from test_web_plugin.py)
"""The Open and fill button, its press, the job box's line about the last fill and Settings' Recent fills, with made-up
jobs, browsers and forms. Nothing here opens a site."""

import html
import json
from datetime import UTC, date, datetime, timedelta
from unittest.mock import ANY

import pytest
import sqlcipher3
from helpers import add_job, box, csrf, log_in, one
from test_web_phone import ORIGIN, phone_login
from test_web_plugin import (
    FIRST_NAME,
    FORM_ADDRESS,
    LINK,
    LOG_OUT_ALL,
    NAME_BOX,
    NAME_PACK,
    PLUGIN,
    REMOVE,
    SETTINGS,
    START,
    call,
    changes,
    door,  # noqa: F401
    fill_rows,
    held,
    limits,  # noqa: F401
    pair,
    phone_dashboard,  # noqa: F401
    ready_job,
    refused,
    report,
    send,
)

from app import config, submit
from app.submit import Choice, Field, Form, fill_words, fills, match, preview
from app.web import actions
from app.web import submit as form_part

NEEDS_A_FILE = Form((Field("resume", "Resume/CV", "file", True, "standard"),))
ADD_FILL = """INSERT INTO fills (job_id, address, started_on, toolbar, browser, state, stop_kind, changes, filled,
    files) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"""
HONEST = (
    "Filling shares these answers and your PDF with the site, even before you press Submit. Other plugins in this "
    "browser can read them too."
)
NOT_FILLED = "The form opened without filling."
PRESS_FAILED = "That press couldn't be saved."
FILLING = form_part.FILLING
OPEN_FIRST = "Answer the decisions above first, then Open and fill appears."
CONNECT_FIRST = "Connect a browser first: Settings → Browser plugin."
RECORD = """INSERT INTO submissions (job_id, submitted_on, saved_on, how, address, fields, files)
    VALUES (?, '2026-11-05', 'then', 'by hand', ?, '[]', '[]')"""
ON_BOARD = "INSERT INTO tracker VALUES (?, 'applied', NULL, '2026-10-17', 'then')"
STARTED_ON = "2026-11-05T21:02:00+00:00"  # 14:02 in Phoenix
WORDS = {
    ("waiting", None): "no browser has opened it yet",
    ("started", None): "opened in a browser",
    ("sent", None): "your answers went to the browser",
    ("stopped", "unexpected-page"): (
        "stopped: the page didn't look like this job's form, so nothing was filled. Check the tab, then press Open and "
        "fill again."
    ),
    ("stopped", "too-many-fields"): (
        "stopped: the page had more boxes than a form has, so nothing was filled. Check the tab, then press Open and "
        "fill again."
    ),
    ("stopped", "nothing-to-fill"): "nothing went to the browser: none of your answers could go on this form.",
    ("ended", "browser-removed"): "ended when its browser was removed",
    ("ended", "replaced"): "ended by a newer press",
    ("ended", "submitted"): "ended when you pressed I submitted it",
    ("ended", "logged-out"): "ended when you logged out all devices",
    ("sent", "browser-removed"): "your answers went to the browser, then it was removed",
    ("sent", "replaced"): "your answers went to the browser, then a newer press ended the fill",
    ("sent", "submitted"): "your answers went to the browser, then you pressed I submitted it",
    (
        "filled",
        None,
    ): "the plugin filled what it could. Check the form, then press Submit yourself. A reload empties it.",
    ("filled", "browser-removed"): "the plugin filled what it could, then its browser was removed",
    ("filled", "replaced"): "the plugin filled what it could, then a newer press ended the fill",
    ("filled", "submitted"): "the plugin filled what it could, then you pressed I submitted it",
    ("stopped", "bot-check"): (
        "stopped: the site wants to check you are a person. Finish it in the open tab, then fill in the rest yourself: "
        "the plugin stops wherever this check shows."
    ),
    ("stopped", "limit"): (
        "stopped: the site says you've reached its limit on applications, so nothing was filled. Try this job again "
        "later."
    ),
    ("stopped", "cant-set"): (
        "stopped: the form wouldn't let the plugin set any box. Fill it in yourself in the open tab."
    ),
    ("sent", "bot-check"): (
        "your answers went to the browser, then the fill stopped: the site wants to check you are a person. Finish it "
        "in the open tab, then check the form."
    ),
    ("sent", "limit"): (
        "your answers went to the browser, then the fill stopped: the site says you've reached its limit on "
        "applications. Check the open tab."
    ),
    ("sent", "unexpected-page"): (
        "your answers went to the browser, then the fill stopped: the page changed to something else. Check the open "
        "tab and fill in the rest yourself."
    ),
    ("sent", "cant-set"): (
        "your answers went to the browser, then the fill stopped: the form wouldn't let the plugin set any box. Fill "
        "it in yourself in the open tab."
    ),
    ("sent", "gone"): "your answers went to the browser, then the form's tab closed or moved on",
    ("filled", "gone"): "the plugin filled what it could, then the form's tab closed or moved on",
    ("ended", "gone"): "ended when the form's tab closed or moved on, before your answers went out",
    ("sent", "not-sent"): "your answers went to the browser, then you said you didn't send it",
    ("filled", "not-sent"): "the plugin filled what it could, then you said you didn't send it",
    ("sent", "thanked"): "your press of Submit was followed by the site's thank-you page, so it was recorded",
    ("filled", "thanked"): "your press of Submit was followed by the site's thank-you page, so it was recorded",
}
ALIKE = "two choices look the same, so pick yours on the form"
SIGN = '<p>{} in the last 7 days: check {} in <a href="/settings/plugin">Settings → Browser plugin</a></p>'
ONE_FILL = SIGN.format("1 toolbar fill", "it")
CHOICES_CHANGED = "its choices changed"


@pytest.fixture
def client(client, limits):
    log_in(client)
    return client


@pytest.fixture
def paired(conn):
    return pair(conn, plugin=PLUGIN)


def press(client, job):
    return client.post(f"/jobs/{job}/form/fill", headers={"X-CSRF-Token": csrf(client)})


def status(words):
    return f'<p id="fill-status" role="status" hx-swap-oob="true">{html.escape(words, quote=False)}</p>'


def button(job):
    address = html.escape(FORM_ADDRESS)
    return (
        f'<span hx-post="/jobs/{job}/form/fill" hx-swap="none"><a href="{address}" target="_blank" rel="noopener">'
        "Open and fill</a></span>"
    )


def past_fill(
    conn, job, started_on=STARTED_ON, toolbar=0, browser=None, state="sent", stop=None, changes=None, filled=None,
    files=None,
):  # fmt: skip
    with conn:
        conn.execute(ADD_FILL, (job, FORM_ADDRESS, started_on, toolbar, browser, state, stop, changes, filled, files))


def now_fill(conn, job):
    """A fill made a moment ago, as the cap and the pause see it."""
    past_fill(conn, job, fills.now())


def recent_part(page):
    return page.partition("<h2>Recent fills</h2>")[2].partition("<h2>Add a browser</h2>")[0]


# The button


def test_the_button_is_drawn_as_it_must_be(client, conn, paired):
    job = ready_job(conn)
    page = box(client, job)
    assert "can&#39;t read yes/no buttons" not in page  # only for a form the page wrote
    assert button(job) in page and HONEST in page
    assert '<p id="fill-status" role="status"></p>' in page
    assert f'<a href="{LINK}" target="_blank" rel="noopener">Open the posting</a>' in page
    assert f'hx-swap="none"><a href="{LINK}"' not in page  # the plain link never fills
    assert page.count(f'hx-post="/jobs/{job}/form/fill"') == 1


def test_the_button_sits_before_to_copy(client, conn, paired):
    job = ready_job(conn)
    page = box(client, job)
    assert page.index("What would be filled in") < page.index(button(job)) < page.index("<h3>To copy</h3>")


def test_a_form_not_read_shows_no_button(client, conn, paired):
    with conn:
        job = add_job(conn, "ML Intern", apply_url=LINK)
    page = box(client, job)
    assert "form/fill" not in page and "fill-status" not in page


def test_a_job_with_a_record_shows_no_button(client, conn, paired):
    job = ready_job(conn)
    with conn:
        conn.execute(RECORD, (job, FORM_ADDRESS))
    page = box(client, job)
    assert "form/fill" not in page and "fill-status" not in page


def test_an_open_decision_takes_the_button_s_place(client, conn, paired):
    with conn:
        job = add_job(conn, "ML Intern", apply_url=LINK)
    submit.save(conn, job, NEEDS_A_FILE, "api")
    page = box(client, job)
    assert "form/fill" not in page and OPEN_FIRST in page


def test_no_connected_browser_takes_the_button_s_place(client, conn):
    pair(conn)  # a key never pasted
    page = box(client, ready_job(conn))
    assert "form/fill" not in page and CONNECT_FIRST in page


def test_the_cap_takes_the_button_s_place(client, conn, paired, limits):
    limits(cap=1)
    job = ready_job(conn)
    now_fill(conn, add_job(conn, "Other"))
    page = box(client, job)
    assert "form/fill" not in page
    assert "Today&#39;s limit of 1 job is reached: a job already filled today can be filled again;" in page


def test_the_pause_takes_the_button_s_place(client, conn, paired, limits):
    limits(pause=2)
    job = ready_job(conn)
    now_fill(conn, add_job(conn, "Other"))
    page = box(client, job)
    assert "form/fill" not in page and "This job&#39;s fill can start in 2 minutes" in page


def test_an_ashby_job_with_no_read_shows_no_button(client, conn, paired):
    with conn:
        job = add_job(conn, "ML Intern", apply_url="https://jobs.ashbyhq.com/acme/0a1b-2c3d")
    assert "form/fill" not in box(client, job)


def test_a_job_on_another_site_shows_no_button(client, conn, paired):
    with conn:
        job = add_job(conn, "ML Intern", apply_url="https://careers.example/1")
    page = box(client, job)
    assert "form/fill" not in page and "fill-status" not in page


def test_settings_that_can_t_be_read_are_said_and_the_box_still_draws(client, conn, paired, tmp_path):
    job = ready_job(conn)
    (tmp_path / "config.yaml").unlink()
    page = box(client, job)
    assert "form/fill" not in page and "Settings file not found" in page and "<h3>To copy</h3>" in page


# The press


def test_a_press_makes_a_fill_and_answers_one_line_only(client, conn, paired):
    job = ready_job(conn)
    response = press(client, job)
    assert response.status_code == 200 and response.text.strip() == status(FILLING)
    assert fill_rows(conn) == [(0, None, "waiting", None)]
    (ticket,) = held(client).values()
    assert (ticket.job, ticket.address, ticket.browser) == (job, FORM_ADDRESS, None)


def test_a_press_needs_a_login(client, door, conn, paired):
    job = ready_job(conn)
    response = door.post(f"/jobs/{job}/form/fill", follow_redirects=False)
    assert response.status_code == 303 and fill_rows(conn) == []


def test_a_press_needs_the_anti_forgery_token(client, conn, paired):
    job = ready_job(conn)
    assert client.post(f"/jobs/{job}/form/fill").status_code == 403
    assert fill_rows(conn) == []


def test_a_press_on_no_such_job_is_not_found(client, conn, paired):
    assert press(client, 999).status_code == 404


@pytest.mark.parametrize(
    ("setup", "words"),
    [
        ("record", NOT_FILLED),
        ("no form", NOT_FILLED),
        ("open", f"{OPEN_FIRST} {NOT_FILLED}"),
        ("no browser", f"{CONNECT_FIRST} {NOT_FILLED}"),
    ],
)
def test_a_refused_press_says_why_and_that_the_form_opened_unfilled(client, conn, setup, words):
    if setup != "no browser":
        pair(conn, plugin=PLUGIN)
    if setup in ("no form", "open"):
        with conn:
            job = add_job(conn, "ML Intern", apply_url=LINK)
    else:
        job = ready_job(conn)
    if setup == "open":
        submit.save(conn, job, NEEDS_A_FILE, "api")
    if setup == "record":
        with conn:
            conn.execute(RECORD, (job, FORM_ADDRESS))
    response = press(client, job)
    assert response.status_code == 200 and response.text.strip() == status(words)
    assert fill_rows(conn) == [] and not held(client)


def test_the_cap_and_the_pause_refuse_a_press(client, conn, paired, limits):
    job = ready_job(conn)
    now_fill(conn, add_job(conn, "Other"))
    limits(pause=2)
    assert "This job&#39;s fill can start in 2 minutes" in press(client, job).text
    limits(cap=1)
    text = press(client, job).text
    assert "Today" in text and NOT_FILLED in text
    assert len(fill_rows(conn)) == 1 and not held(client)


def test_a_busy_database_says_so_and_leaves_no_ticket(client, conn, paired):
    job = ready_job(conn)
    conn.execute("BEGIN IMMEDIATE")
    response = press(client, job)
    conn.rollback()
    assert response.status_code == 200
    assert response.text.strip() == status(f"{actions.BUSY} {NOT_FILLED}")
    assert fill_rows(conn) == [] and not held(client)


def test_a_press_that_can_t_be_saved_says_so_and_never_the_error(client, conn, paired, monkeypatch):
    def full(*_):
        raise sqlcipher3.OperationalError("database or disk is full")

    job = ready_job(conn)
    monkeypatch.setattr(client.app.state.tickets, "make", full)
    response = press(client, job)
    assert response.status_code == 200
    assert html.unescape(response.text).strip() == html.unescape(status(f"{PRESS_FAILED} {NOT_FILLED}"))
    assert "disk" not in response.text


def test_settings_that_can_t_be_read_refuse_a_press(client, conn, paired, tmp_path):
    job = ready_job(conn)
    (tmp_path / "config.yaml").unlink()
    response = press(client, job)
    assert response.status_code == 200 and "Settings file not found" in response.text and NOT_FILLED in response.text
    assert fill_rows(conn) == [] and not held(client)


def test_two_quick_presses_can_t_both_slip_under_the_cap(client, conn, paired, limits):
    limits(cap=1)
    first, second = ready_job(conn), ready_job(conn, "https://jobs.lever.co/acme/1", "Second")
    assert FILLING in press(client, first).text
    assert NOT_FILLED in press(client, second).text
    assert len(fill_rows(conn)) == 1 and list(held(client)) == [first]


def test_a_repeat_press_in_the_same_day_makes_no_second_row(client, conn, paired, limits):
    limits(pause=2)
    job = ready_job(conn)
    assert FILLING in press(client, job).text
    assert FILLING in press(client, job).text
    assert len(fill_rows(conn)) == 1


def test_a_press_can_be_used_all_the_way(client, door, conn, paired):
    press(client, ready_job(conn))
    ticket = call(door, START).json()["ticket"]
    assert send(door, ticket, [NAME_BOX]).json() == {"go": True, "pack": [NAME_PACK], "unsent": ANY}
    assert fill_rows(conn) == [(0, "Laptop Chrome", "sent", None)]


# The phone


def test_through_the_phone_address_the_button_is_for_a_computer_and_the_phone_layout_says_why(
    phone_dashboard, conn, tmp_path, data_dir, monkeypatch
):
    use_settings(tmp_path, data_dir, monkeypatch)
    pair(conn, plugin=PLUGIN)
    job = ready_job(conn)
    laptop, phone = phone_dashboard
    cookie, _ = phone_login(phone)
    page = phone.get(f"/jobs/{job}/form", headers=cookie).text  # a second laptop or a phone: the server can't tell
    assert f'<p class="computer-only">{button(job)}</p>' in page  # a second laptop gets the button...
    assert f'<p class="muted phone-only">{form_part.ON_PHONE}</p>' in page  # ...a phone layout this line instead
    assert page.count(form_part.ON_PHONE) == 1
    log_in(laptop)
    page = laptop.get(f"/jobs/{job}/form").text  # the main laptop: as before, no marks
    assert f"<p>{button(job)}</p>" in page and form_part.ON_PHONE not in page and "computer-only" not in page


def test_the_phone_says_nothing_of_filling_on_a_job_with_no_form(
    phone_dashboard, conn, tmp_path, data_dir, monkeypatch
):
    use_settings(tmp_path, data_dir, monkeypatch)
    with conn:
        job = add_job(conn, "ML Intern", apply_url="https://careers.example/1")
    _, phone = phone_dashboard
    cookie, _ = phone_login(phone)
    assert form_part.ON_PHONE not in phone.get(f"/jobs/{job}/form", headers=cookie).text


def test_a_press_through_the_phone_address_makes_the_fill_as_on_the_laptop(
    phone_dashboard, conn, tmp_path, data_dir, monkeypatch
):
    use_settings(tmp_path, data_dir, monkeypatch)
    pair(conn, plugin=PLUGIN)
    job = ready_job(conn)
    _, phone = phone_dashboard
    cookie, session = phone_login(phone)
    headers = cookie | ORIGIN | {"X-CSRF-Token": session.csrf}
    response = phone.post(f"/jobs/{job}/form/fill", headers=headers)  # a second laptop's press, through its own login
    assert response.status_code == 200 and response.text.strip() == status(form_part.FILLING)
    assert len(fill_rows(conn)) == 1 and list(phone.app.state.tickets.tickets) == [job]  # for the plugin to take


def test_a_press_through_the_phone_address_still_needs_the_login_and_the_safety_token(
    phone_dashboard, conn, tmp_path, data_dir, monkeypatch
):
    use_settings(tmp_path, data_dir, monkeypatch)
    pair(conn, plugin=PLUGIN)
    job = ready_job(conn)
    _, phone = phone_dashboard
    cookie, session = phone_login(phone)
    without_token = phone.post(f"/jobs/{job}/form/fill", headers=cookie | ORIGIN, follow_redirects=False)
    other_site = {"Origin": "https://example.com", "X-CSRF-Token": session.csrf}
    elsewhere = phone.post(f"/jobs/{job}/form/fill", headers=cookie | other_site, follow_redirects=False)
    logged_out = phone.post(f"/jobs/{job}/form/fill", headers=ORIGIN, follow_redirects=False)
    assert (without_token.status_code, elsewhere.status_code) == (403, 403)  # the gate, unchanged
    assert logged_out.status_code == 303 and logged_out.headers["location"] == "/login"
    assert fill_rows(conn) == [] and not phone.app.state.tickets.tickets


def use_settings(tmp_path, data_dir, monkeypatch):
    path = tmp_path / "config.yaml"
    path.write_text(f"data_dir: {data_dir}\nfill_pause_minutes: 0\n", encoding="utf-8")
    monkeypatch.setattr(config, "CONFIG_PATH", path)


# "I submitted it"


def test_i_submitted_it_ends_the_fill(client, door, conn, paired):
    job = ready_job(conn)
    with conn:
        conn.execute(ON_BOARD, (job,))
    press(client, job)
    ticket = call(door, START).json()["ticket"]
    data = {"on": date.today().isoformat(), "csrf_token": csrf(client)}
    assert client.post(f"/jobs/{job}/form/submitted", data=data).status_code == 200
    assert fill_rows(conn) == [(0, "Laptop Chrome", "ended", "submitted")]
    assert refused(send(door, ticket, [NAME_BOX]), 404, "no-ticket")


def test_a_refused_i_submitted_it_ends_nothing(client, door, conn, paired):
    job = ready_job(conn)
    press(client, job)
    data = {"on": "not a date", "csrf_token": csrf(client)}
    client.post(f"/jobs/{job}/form/submitted", data=data)
    assert fill_rows(conn) == [(0, None, "waiting", None)] and held(client)


def test_answers_never_go_out_for_a_job_recorded_while_the_database_was_busy(client, door, conn, paired, monkeypatch):
    def busy(*_):
        raise sqlcipher3.OperationalError("database is locked")

    job = ready_job(conn)
    with conn:
        conn.execute(ON_BOARD, (job,))
    press(client, job)
    ticket = call(door, START).json()["ticket"]
    tickets, data = client.app.state.tickets, {"on": date.today().isoformat(), "csrf_token": csrf(client)}
    with monkeypatch.context() as moment:
        moment.setattr(tickets, "end_job", busy)
        assert client.post(f"/jobs/{job}/form/submitted", data=data).status_code == 503
    assert one(conn, "SELECT count(*) FROM submissions")[0] == 1 and held(client)
    assert "Already recorded" in client.post(f"/jobs/{job}/form/submitted", data=data).text
    assert refused(send(door, ticket, [NAME_BOX]), 404, "no-ticket")
    assert not held(client) and fill_rows(conn) == [(0, "Laptop Chrome", "ended", "submitted")]


# What the trail keeps once a fill ends


def ended_by_remove(client, job, browser):
    client.post(REMOVE, data={"id": str(browser), "csrf_token": csrf(client)})


def ended_by_a_new_press(client, job, browser):
    press(client, job)


def ended_by_i_submitted_it(client, job, browser):
    client.post(f"/jobs/{job}/form/submitted", data={"on": date.today().isoformat(), "csrf_token": csrf(client)})


ENDINGS = [
    (ended_by_remove, "browser-removed"),
    (ended_by_a_new_press, "replaced"),
    (ended_by_i_submitted_it, "submitted"),
]


def fill_then(client, door, conn, end, browser, answered, reported=False):
    """A fill this browser has started, with or without its answers and a report of them, ended by `end`; what Settings
    then says."""
    job = ready_job(conn)
    with conn:
        conn.execute(ON_BOARD, (job,))
    press(client, job)
    ticket = call(door, START).json()["ticket"]
    if answered:
        assert send(door, ticket, [NAME_BOX]).json()["go"]
    if reported:
        assert report(door, ticket, values=[{"key": "first_name", "value": "Fake"}]).json() == {"ok": True}
    end(client, job, browser)
    return recent_part(client.get(SETTINGS).text)


@pytest.mark.parametrize(("end", "stop"), ENDINGS)
def test_a_fill_that_sent_your_answers_still_says_so_once_it_ends(client, door, conn, paired, end, stop):
    part = fill_then(client, door, conn, end, paired, answered=True)
    assert fill_rows(conn)[0] == (0, "Laptop Chrome", "sent", stop)
    assert WORDS["sent", stop] in part


@pytest.mark.parametrize(("end", "stop"), ENDINGS)
def test_a_filled_fill_still_says_so_once_it_ends(client, door, conn, paired, end, stop):
    part = fill_then(client, door, conn, end, paired, answered=True, reported=True)
    assert fill_rows(conn)[0] == (0, "Laptop Chrome", "filled", stop)
    assert one(conn, "SELECT filled FROM fills ORDER BY id")[0] == '["First Name"]'
    assert WORDS["filled", stop] in part


@pytest.mark.parametrize(("end", "stop"), ENDINGS)
def test_a_fill_that_sent_nothing_never_says_it_did(client, door, conn, paired, end, stop):
    part = fill_then(client, door, conn, end, paired, answered=False)
    assert fill_rows(conn)[0] == (0, "Laptop Chrome", "ended", stop)
    assert WORDS["ended", stop] in part and "your answers went" not in part


def test_log_out_all_blames_a_browser_only_for_a_fill_that_had_one(client, door, conn, paired):
    took = ready_job(conn)
    nobody = ready_job(conn, "https://jobs.lever.co/acme/1", "Nobody took it")
    press(client, took)
    assert call(door, START).status_code == 200
    press(client, nobody)
    client.post(LOG_OUT_ALL, data={"csrf_token": csrf(client)}, follow_redirects=False)
    assert fill_rows(conn) == [(0, "Laptop Chrome", "ended", "browser-removed"), (0, None, "ended", "logged-out")]
    assert fill_words.latest(conn, took)["what"] == WORDS["ended", "browser-removed"]
    assert fill_words.latest(conn, nobody)["what"] == WORDS["ended", "logged-out"]
    log_in(client)
    assert WORDS["ended", "logged-out"] in box(client, nobody)


# A choice goes out only if it is the one you picked


def question(labels, kind="single"):
    return Field(
        "question_1", "Years of experience", kind, True, "company",
        choices=tuple(Choice(label, f"v{number}") for number, label in enumerate(labels)),
    )  # fmt: skip


def choice_box(labels, kind="single"):
    return {
        "key": "question_1", "label": "Years of experience*", "kind": kind, "required": True,
        "choices": [{"label": label, "value": label} for label in labels],
    }  # fmt: skip


def choice_job(conn, labels, pick, kind="single"):
    """A job asking your name and this question, with `pick` as your answer."""
    with conn:
        job = add_job(conn, "ML Intern", apply_url=LINK)
    asked = question(labels, kind)
    submit.save(conn, job, Form((FIRST_NAME, asked)), "api")
    preview.keep(conn, job, FIRST_NAME, "Fake")
    preview.keep(conn, job, asked, pick)
    return job


def read_again(conn, job, labels):
    """The form read again, its question now offering `labels`."""
    submit.save(conn, job, Form((FIRST_NAME, question(labels))), "api")


def fill_choice(client, door, conn, labels, pick, drawn, kind="single"):
    """`choice_job`, pressed and opened on a form drawing `drawn` choices; what the browser was told."""
    job = choice_job(conn, labels, pick, kind)
    assert FILLING in press(client, job).text
    ticket = call(door, START).json()["ticket"]
    return send(door, ticket, [NAME_BOX, choice_box(drawn, kind)]).json()


def said_about_it(conn):
    return [change["what"] for change in changes(conn) if change["question"] == "Years of experience"]


@pytest.mark.parametrize(
    ("labels", "pick", "kind", "goes_out"),
    [
        (["5", "5+"], "5", "single", "5"),
        (["5+", "5"], "5+", "single", "5+"),
        (["<1 year", "1 year", ">1 year"], "<1 year", "single", "<1 year"),
        (["C", "C++", "C#"], "C++", "multi", ["C++"]),
        (["A+", "A-"], "A+", "single", "A+"),
    ],
)
def test_choices_that_differ_by_a_symbol_go_out_as_you_picked(client, door, conn, paired, labels, pick, kind, goes_out):
    answer = fill_choice(client, door, conn, labels, pick, labels, kind)
    assert answer == {
        "go": True,
        "pack": [NAME_PACK, {"key": "question_1", "kind": kind, "value": goes_out}],
        "unsent": ANY,
    }
    assert changes(conn) == []


@pytest.mark.parametrize(
    ("labels", "pick", "drawn"),
    [(["5", "5+"], "5", ["5+"]), (["<1 year", "1-3"], "<1 year", [">1 year", "1-3"])],
)
def test_a_choice_changed_by_a_symbol_is_left_for_you(client, door, conn, paired, labels, pick, drawn):
    assert fill_choice(client, door, conn, labels, pick, drawn) == {"go": True, "pack": [NAME_PACK], "unsent": ANY}
    assert said_about_it(conn) == [CHOICES_CHANGED]


def test_two_choices_alike_are_left_for_you(client, door, conn, paired):
    answer = fill_choice(client, door, conn, ["A", "a"], "A", ["A", "a"])
    reason = "two choices look the same, so pick yours on the form"
    assert answer == {"go": True, "pack": [NAME_PACK], "unsent": {"count": 1, "shown": [
        {"question": "Years of experience", "what": reason}]}}  # fmt: skip
    assert said_about_it(conn) == [ALIKE]
    assert fill_rows(conn) == [(0, "Laptop Chrome", "sent", None)]


def test_one_alike_choice_leaves_out_the_whole_multi(client, door, conn, paired):
    labels = ["Python", "Go", "go"]
    answer = fill_choice(client, door, conn, labels, "Python\nGo", labels, "multi")
    assert answer == {"go": True, "pack": [NAME_PACK], "unsent": ANY}
    assert said_about_it(conn) == [ALIKE]


def test_alike_saved_choices_on_a_box_drawn_with_none_are_left_for_you(client, door, conn, paired):
    assert fill_choice(client, door, conn, ["A", "a"], "A", []) == {"go": True, "pack": [NAME_PACK], "unsent": ANY}
    assert ALIKE in said_about_it(conn)


@pytest.mark.parametrize(
    ("shown", "goes_out"),
    [("YES, I DO", "YES, I DO"), ("Yes,\xa0I do", "Yes, I do")],  # every label's spacing is tidied
)
def test_a_choice_goes_out_as_it_is_drawn(client, door, conn, paired, shown, goes_out):
    answer = fill_choice(client, door, conn, ["Yes, I do", "No"], "Yes, I do", [shown, "No"])
    assert answer["pack"][1]["value"] == goes_out and changes(conn) == []


def test_a_star_is_part_of_a_choice_so_5_is_not_5_star(client, door, conn, paired):
    answer = fill_choice(client, door, conn, ["5*", "5"], "5", ["5*", "5"])
    assert answer["pack"] == [NAME_PACK, {"key": "question_1", "kind": "single", "value": "5"}]
    assert changes(conn) == []


def test_a_star_added_to_a_choice_is_a_change(client, door, conn, paired):
    assert fill_choice(client, door, conn, ["5", "5+"], "5", ["5*", "5+"]) == {
        "go": True,
        "pack": [NAME_PACK],
        "unsent": ANY,
    }
    assert said_about_it(conn) == [CHOICES_CHANGED]


def test_a_multi_can_hold_a_choice_that_is_only_a_symbol(client, door, conn, paired):
    labels = ["+", "A", "B"]
    answer = fill_choice(client, door, conn, labels, "+\nA", labels, "multi")
    assert answer["pack"][1]["value"] == ["+", "A"]


READ_AGAIN = [
    (["5", "10"], "5", ["5+", "10"]),
    (["<1 year", "1-3"], "<1 year", [">1 year", "1-3"]),
    (["C", "Go"], "C", ["C++", "Go"]),
]


@pytest.mark.parametrize(("labels", "pick", "new"), READ_AGAIN)
def test_your_pick_never_moves_to_a_choice_changed_by_a_symbol(client, conn, data_dir, paired, labels, pick, new):
    job = choice_job(conn, labels, pick)
    read_again(conn, job, new)
    line = preview.preview(conn, data_dir, job).lines[1]
    assert (line.status, line.note) == ("decide", match.LOST)
    text = press(client, job).text
    assert OPEN_FIRST in text and NOT_FILLED in text
    assert fill_rows(conn) == [] and not held(client)


@pytest.mark.parametrize(("labels", "pick", "new"), READ_AGAIN)
def test_a_read_that_lands_during_a_fill_leaves_that_field_out(client, door, conn, paired, labels, pick, new):
    job = choice_job(conn, labels, pick)
    press(client, job)
    ticket = call(door, START).json()["ticket"]
    read_again(conn, job, new)
    assert send(door, ticket, [NAME_BOX, choice_box(new)]).json() == {"go": True, "pack": [NAME_PACK], "unsent": ANY}


@pytest.mark.parametrize(
    ("labels", "pick", "new", "goes_out"),
    [
        (["Yes", "No"], "Yes", ["YES", "No"], "YES"),
        (["Two weeks", "A month"], "Two weeks", ["two  WEEKS", "A month"], "two WEEKS"),
    ],
)
def test_a_read_that_only_changes_case_or_spacing_keeps_your_pick(
    client, door, conn, paired, labels, pick, new, goes_out
):
    job = choice_job(conn, labels, pick)
    read_again(conn, job, new)
    press(client, job)
    answer = send(door, call(door, START).json()["ticket"], [NAME_BOX, choice_box(new)]).json()
    assert answer["pack"][1]["value"] == goes_out and changes(conn) == []


def only_alike(conn, job):
    """A form whose one filled field can't be told from another choice; its box as drawn and what is said about it."""
    asked = question(["A", "a"])
    submit.save(conn, job, Form((asked,)), "api")
    preview.keep(conn, job, asked, "A")
    return choice_box(["A", "a"]), [{"question": "Years of experience", "what": ALIKE}]


def only_in_the_window(conn, job):
    """A form that matches, with nothing the app fills: you do its one question in the window."""
    submit.save(conn, job, Form((FIRST_NAME,)), "api")
    preview.keep(conn, job, FIRST_NAME, match.IN_WINDOW)
    return NAME_BOX, []


@pytest.mark.parametrize("setup", [only_alike, only_in_the_window])
def test_a_form_with_nothing_of_yours_to_send_says_so_and_ends(client, door, conn, paired, setup):
    with conn:
        job = add_job(conn, "ML Intern", apply_url=LINK)
    shown, said = setup(conn, job)
    assert FILLING in press(client, job).text
    ticket = call(door, START).json()["ticket"]
    assert send(door, ticket, [shown]).json() == {"go": True, "pack": [], "unsent": ANY}
    assert fill_rows(conn) == [(0, "Laptop Chrome", "stopped", "nothing-to-fill")]
    assert changes(conn) == said
    assert WORDS["stopped", "nothing-to-fill"] in box(client, job)
    assert refused(send(door, ticket, [shown]), 404, "no-ticket")
    assert FILLING in press(client, job).text
    assert fill_rows(conn)[1:] == [(0, None, "waiting", None)]


# The sign on the first page


def days_ago(days):
    return (datetime.now(UTC) - timedelta(days=days)).isoformat(timespec="seconds")


def toolbar_fills(conn, *ages, **values):
    with conn:
        job = add_job(conn, "ML Intern", apply_url=LINK)
    for age in ages:
        past_fill(conn, job, days_ago(age), **{"toolbar": 1} | values)


def test_no_toolbar_fill_shows_no_sign(client, conn):
    assert "in the last 7 days" not in client.get("/").text


@pytest.mark.parametrize(
    ("ages", "words", "them"), [((1,), "1 toolbar fill", "it"), ((1, 6), "2 toolbar fills", "them")]
)
def test_the_sign_counts_and_links_to_the_trail(client, conn, ages, words, them):
    toolbar_fills(conn, *ages)
    assert SIGN.format(words, them) in client.get("/").text


def test_a_fill_8_days_old_is_not_counted(client, conn):
    toolbar_fills(conn, 8, 1)
    assert ONE_FILL in client.get("/").text


def test_a_toolbar_fill_dated_in_the_future_still_shows(client, conn):
    toolbar_fills(conn, -2)
    assert ONE_FILL in client.get("/").text


def test_a_button_fill_is_not_counted(client, conn):
    toolbar_fills(conn, 1, toolbar=0)
    assert "in the last 7 days" not in client.get("/").text


@pytest.mark.parametrize(("state", "stop"), list(WORDS))
def test_a_toolbar_fill_counts_whatever_became_of_it(client, conn, state, stop):
    toolbar_fills(conn, 1, state=state, stop=stop)
    assert ONE_FILL in client.get("/").text


# The box's line about the last fill


@pytest.mark.parametrize(("state", "stop"), list(WORDS))
def test_the_last_fill_says_what_became_of_it(client, conn, paired, phoenix, state, stop):
    job = ready_job(conn)
    past_fill(conn, job, state=state, stop=stop)
    words = WORDS[state, stop]
    line = f"Last fill: 5 Nov 14:02, from Open and fill: {words}{'' if words.endswith('.') else '.'}"
    assert line in html.unescape(box(client, job))


def test_the_last_fill_names_the_toolbar_and_the_browser(client, conn, paired, phoenix):
    job = ready_job(conn)
    past_fill(conn, job, "2026-11-01T00:00:00+00:00")
    past_fill(conn, job, toolbar=1, browser="Laptop Chrome", state="sent")
    page = box(client, job)
    assert "Last fill: 5 Nov 14:02, from the toolbar, in Laptop Chrome: your answers went to the browser." in page
    assert page.count("Last fill:") == 1


def test_an_odd_row_never_breaks_a_page(client, conn, paired):
    job = ready_job(conn)
    past_fill(conn, job, state="a state from elsewhere", stop="an odd kind")
    assert "a state from elsewhere" in box(client, job)
    assert "a state from elsewhere" in recent_part(client.get(SETTINGS).text)


def test_a_recorded_job_keeps_its_last_fill_and_what_to_check(client, conn, paired):
    job = ready_job(conn)
    past_fill(conn, job, changes='[{"question": "Why Acme?", "what": "its choices changed"}]')
    with conn:
        conn.execute(RECORD, (job, FORM_ADDRESS))
    page = box(client, job)
    assert "Last fill:" in page and "Check these on the form" in page and "Why Acme?" in page
    assert "<h3>Fill the form</h3>" not in page and "form/fill" not in page and "fill-status" not in page


def test_a_job_with_no_fill_has_no_line(client, conn, paired):
    assert "Last fill" not in box(client, ready_job(conn))


def test_the_last_fill_shows_on_a_job_that_can_t_fill_now(client, conn):
    job = ready_job(conn)  # no browser left
    past_fill(conn, job, browser="Old laptop", state="ended", stop="browser-removed")
    assert "ended when its browser was removed" in box(client, job)


def test_what_was_left_for_you_is_listed_and_escaped(client, conn, paired):
    job = ready_job(conn)
    changes = [{"question": "<script>alert(1)</script>", "what": "new on the form"}]
    past_fill(conn, job, state="sent", changes=json.dumps(changes))
    page = box(client, job)
    assert "<h3>Check these on the form</h3>" in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page and "<script>alert(1)" not in page
    assert "new on the form" in page


def test_what_was_filled_is_listed_under_the_last_fill_and_escaped(client, conn, paired):
    job = ready_job(conn)
    past_fill(conn, job, state="filled", filled=json.dumps(["First Name", "<script>alert(1)</script>"]))
    page = box(client, job)
    after = page.partition("Last fill:")[2].partition("To copy")[0]
    assert "<h3>Filled</h3>" in after and "<li>First Name</li>" in after
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in after and "<script>alert(1)" not in page


@pytest.mark.parametrize("filled", [None, "[]"])
def test_nothing_filled_means_no_heading(client, conn, paired, filled):
    job = ready_job(conn)
    past_fill(conn, job, state="sent", filled=filled)
    assert "<h3>Filled</h3>" not in box(client, job)


@pytest.mark.parametrize(
    ("files", "words"),
    [
        ('["resume"]', "resume"),
        ('["cover_letter"]', "cover letter"),
        ('["resume", "cover_letter"]', "resume, cover letter"),
    ],
)
def test_the_box_and_settings_say_which_pdfs_went(client, conn, paired, files, words):
    job = ready_job(conn)
    past_fill(conn, job, state="sent", files=files)
    last_fill = box(client, job).partition("Last fill:")[2].partition("</p>")[0]
    assert last_fill.endswith(f"your answers went to the browser. PDF went to the browser: {words}.")
    assert f"PDF went to the browser: {words}" in recent_part(client.get(SETTINGS).text)


@pytest.mark.parametrize("files", [None, "[]"])
def test_no_pdf_sent_says_nothing_about_one(client, conn, paired, files):
    job = ready_job(conn)
    past_fill(conn, job, state="sent", files=files)
    assert "PDF went" not in box(client, job) and "PDF went" not in client.get(SETTINGS).text


def test_settings_keeps_a_filled_fill_to_one_row(client, conn, paired):
    job = ready_job(conn)
    past_fill(conn, job, state="filled", filled=json.dumps(["A made-up question"]))
    part = recent_part(client.get(SETTINGS).text)
    assert part.count("<tr>") == 2 and WORDS["filled", None] in part  # the heading's row and this one
    assert "A made-up question" not in part


def test_no_changes_means_no_heading(client, conn, paired):
    job = ready_job(conn)
    past_fill(conn, job, state="sent", changes="[]")
    assert "Check these on the form" not in box(client, job)


# Settings → Browser plugin


def test_recent_fills_show_the_job_the_browser_and_how(client, conn, paired, phoenix):
    job = ready_job(conn)
    past_fill(conn, job, toolbar=1, browser="Laptop Chrome", state="sent")
    past_fill(conn, job, "2026-11-05T22:00:00+00:00", state="waiting")
    part = recent_part(client.get(SETTINGS).text)
    assert f'<a href="/jobs/{job}">ML Intern, Acme</a>' in part
    assert "5 Nov 14:02" in part and "5 Nov 15:00" in part
    assert "Laptop Chrome" in part and "Toolbar" in part and "your answers went to the browser" in part
    assert "No browser yet" in part and "Open and fill" in part
    assert "If you see a fill you didn't start, remove that browser." in part
    assert part.index("No browser yet") < part.index("Laptop Chrome")  # newest first


def test_recent_fills_stay_after_remove(client, door, conn, paired):
    ready_job(conn)
    assert call(door, "/plugin/fill").status_code == 200
    client.post(REMOVE, data={"id": str(paired), "csrf_token": csrf(client)})
    assert one(conn, "SELECT count(*) FROM paired_browsers")[0] == 0
    part = recent_part(client.get(SETTINGS).text)
    assert "Laptop Chrome" in part and "Toolbar" in part and "ended when its browser was removed" in part


def test_at_most_20_recent_fills_show(client, conn, paired):
    job = ready_job(conn)
    for _ in range(25):
        past_fill(conn, job)
    assert recent_part(client.get(SETTINGS).text).count(f'<a href="/jobs/{job}">') == 20


def test_settings_says_when_recent_fills_is_cut(client, conn, paired):
    job = ready_job(conn)
    for _ in range(25):
        past_fill(conn, job)
    assert '<p class="muted">The last 20 of 25.</p>' in recent_part(client.get(SETTINGS).text)


def test_settings_says_nothing_when_every_fill_is_shown(client, conn, paired):
    job = ready_job(conn)
    for _ in range(20):
        past_fill(conn, job)
    part = recent_part(client.get(SETTINGS).text)
    assert part.count("<tr>") == 21 and "The last" not in part


def test_no_fills_means_no_table(client, conn, paired):
    assert "Recent fills" not in client.get(SETTINGS).text


def test_a_browser_s_name_and_a_job_s_title_are_escaped(client, conn, paired):
    with conn:
        job = add_job(conn, "<script>alert(2)</script>", apply_url=LINK)
    past_fill(conn, job, browser="<script>alert(1)</script>")
    part = recent_part(client.get(SETTINGS).text)
    assert "<script>" not in part and "&lt;script&gt;alert(1)" in part and "&lt;script&gt;alert(2)" in part


def test_no_inside_word_reaches_a_page(client, conn, paired):
    job = ready_job(conn)
    changes = [{"question": "Why Acme?", "what": "its choices changed"}]
    for state, stop in WORDS:
        past_fill(conn, job, state=state, stop=stop, changes=json.dumps(changes))
    pages = [box(client, job), recent_part(client.get(SETTINGS).text), press(client, job).text]
    for page in pages:
        lowered = page.lower()
        assert "ticket" not in lowered and "pack" not in lowered and "compare" not in lowered


def test_the_rows_read_back_in_plain_words(conn):
    with conn:
        job = add_job(conn, "ML Intern", apply_url=LINK)
    assert fill_words.latest(conn, job) is None and fill_words.recent(conn) == []
    past_fill(conn, job, toolbar=1, browser="Laptop Chrome", state="sent", changes='[{"question": "Q", "what": "W"}]')
    latest = fill_words.latest(conn, job)
    assert latest["what"] == "your answers went to the browser"
    assert latest["changes"] == [{"question": "Q", "what": "W"}] and latest["filled"] == []
    assert (latest["toolbar"], latest["browser"]) == (1, "Laptop Chrome")
    (recent,) = fill_words.recent(conn)
    assert (recent["job"], recent["title"], recent["company"]) == (job, "ML Intern", "Acme")
    past_fill(conn, job, state="filled", filled='["Q"]')
    assert fill_words.latest(conn, job)["filled"] == ["Q"] and fill_words.recent(conn)[0]["filled"] == ["Q"]
    assert latest["files"] == ""
    past_fill(conn, job, state="sent", files='["cover_letter", "resume"]')
    assert fill_words.latest(conn, job)["files"] == fill_words.recent(conn)[0]["files"] == "cover letter, resume"
