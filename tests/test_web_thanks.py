# ruff: noqa: F811 (door, owner and paired are fixtures from test_web_plugin.py)
"""The thank-you switch: a record the app makes by itself, the one write that can't be erased. All three sites ship off,
so each test here switches one on by hand. Made-up jobs and forms; nothing here opens a site."""

from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest
from helpers import box, csrf, log_in, one
from test_web_plugin import (
    BAD_KEYS,
    BAD_VALUES,
    FILL,
    KNOWN,
    LEFT,
    OTHER_PLUGIN,
    SECOND_KEY,
    START,
    VALUE,
    answered,
    call,
    door,  # noqa: F401
    fill_rows,
    held,
    limits,  # noqa: F401 (a fixture: the settings file the job's box and /plugin/fill read)
    log_out,
    ok,
    owner,  # noqa: F401
    pair,
    paired,  # noqa: F401
    paper,
    press,
    ready_job,
    refused,
    report,
    running,
)

from app.config import Config
from app.submit import ashby, fill_words, fills, greenhouse, lever, preview, record
from app.web import queries, security

CARD = "INSERT INTO tracker VALUES (?, 'ready', NULL, NULL, 'then')"
APPLIED = "INSERT INTO tracker VALUES (?, 'applied', NULL, '2026-10-17', 'then')"
LOOKS_SENT = "It looks sent. If the site took it, press I submitted it."
SIGN = "/thanks"
SAID = "your press of Submit was followed by the site's thank-you page, so it was recorded"


@pytest.fixture
def site_on(monkeypatch):
    monkeypatch.setattr(greenhouse, "DRAWN", replace(greenhouse.DRAWN, thanks=SIGN))


def on_board(conn, data_dir, card=CARD):
    """A job with a card and a finished resume; a fill of it has its answers out next."""
    job = ready_job(conn)
    paper(conn, data_dir, job)
    with conn:
        conn.execute(card, (job,))
    return job


def pressed(door, conn, data_dir, card=CARD):
    """A fill whose answers went, read, then your press of Submit; its job and ticket."""
    job = on_board(conn, data_dir, card)
    ticket = answered(door, conn, data_dir, job)
    assert ok(report(door, ticket, "clicked", values=[VALUE]))
    return job, ticket


FOUND = preview.Preview("2026-11-06T09:00:00+00:00", "api", None, (), (), 0, False)
ONE_A_DAY = Config(data_dir=Path("data"), fills_per_day=1, fill_pause_minutes=0)


def recorded(response):
    return (response.status_code, response.json()) == (200, {"ok": True, "recorded": True})


def nothing_recorded(conn, job):
    return one(conn, "SELECT count(*) FROM submissions")[0] == 0 and one(
        conn, "SELECT stage FROM tracker WHERE job_id = ?", job
    ) == ("ready",)


@pytest.mark.parametrize(
    ("idle", "records"), [(security.PLUGIN_ACTIVE_SECONDS + 1, True), (security.IDLE_SECONDS + 1, False)]
)
def test_a_thank_you_counts_the_dashboard_s_30_minutes(door, conn, data_dir, paired, site_on, clock, idle, records):
    """You may read the form a while before Submit: the record goes by the dashboard's login, answers by 5 minutes."""
    job = on_board(conn, data_dir)
    ticket = answered(door, conn, data_dir, job)
    clock.now += idle
    assert refused(call(door, KNOWN), 403, "not-logged-in")
    assert ok(report(door, ticket, "clicked", values=[VALUE]))
    response = report(door, ticket, "thanked")
    assert recorded(response) if records else refused(response, 403, "not-logged-in")
    assert nothing_recorded(conn, job) is not records


# Shipped off


# Before changing this, read "Before any site is switched on" in docs/adding-a-board-type.md: all of it comes first
@pytest.mark.parametrize("site", [greenhouse, lever, ashby])
def test_every_site_ships_off(site):
    assert site.DRAWN.thanks == ""


def test_the_plugin_is_told_no_sign(door, conn, data_dir, paired):
    press(door, conn, data_dir, ready_job(conn))
    assert call(door, START).json()["thanks"] is None


def test_the_plugin_is_told_a_site_s_sign_word_for_word(door, conn, data_dir, paired, site_on):
    press(door, conn, data_dir, ready_job(conn))
    assert call(door, START).json()["thanks"] == SIGN


def test_a_site_that_is_off_refuses_even_after_a_real_press(door, conn, data_dir, paired):
    job, ticket = pressed(door, conn, data_dir)
    assert refused(report(door, ticket, "thanked"), 400, "bad-request")
    assert nothing_recorded(conn, job) and held(door) and fill_rows(conn)[0][2:] == ("sent", None)


# Each refusal, with the site switched on


def test_no_press_refuses(door, conn, data_dir, paired, site_on):
    job = on_board(conn, data_dir)
    ticket = answered(door, conn, data_dir, job)
    assert ok(report(door, ticket, "reread", values=[VALUE]))
    assert refused(report(door, ticket, "thanked"), 400, "bad-request")
    assert nothing_recorded(conn, job) and held(door)


def test_a_press_over_two_minutes_old_refuses(door, conn, data_dir, paired, site_on, clock):
    job, ticket = pressed(door, conn, data_dir)
    clock.now += fills.THANKS_SECONDS + 1
    assert refused(report(door, ticket, "thanked"), 400, "bad-request")
    assert nothing_recorded(conn, job) and held(door)


def test_a_press_exactly_two_minutes_old_counts(door, conn, data_dir, paired, site_on, clock):
    assert fills.THANKS_SECONDS == 2 * 60
    job, ticket = pressed(door, conn, data_dir)
    clock.now += fills.THANKS_SECONDS
    assert recorded(report(door, ticket, "thanked"))


def test_a_newer_press_starts_the_two_minutes_again(door, conn, data_dir, paired, site_on, clock):
    _, ticket = pressed(door, conn, data_dir)
    clock.now += 100
    assert ok(report(door, ticket, "clicked", values=[VALUE]))
    clock.now += 100
    assert recorded(report(door, ticket, "thanked"))


def test_answers_not_out_refuses(door, conn, data_dir, paired, site_on, clock):
    job = on_board(conn, data_dir)
    ticket = running(door, conn, data_dir, job)
    held(door)[job].clicked = clock.now  # no report can do this before the answers, so this rule stands alone here
    assert refused(report(door, ticket, "thanked"), 400, "bad-request")
    assert nothing_recorded(conn, job) and held(door)


@pytest.mark.parametrize("kind", ["limit", "other", "", 0, False, ["limit"]])
def test_a_kind_refuses(door, conn, data_dir, paired, site_on, kind):
    job, ticket = pressed(door, conn, data_dir)
    assert refused(report(door, ticket, "thanked", kind=kind), 400, "bad-request")
    assert nothing_recorded(conn, job) and held(door)


@pytest.mark.parametrize(
    "body",
    [
        *({"values": [VALUE | {"value": value}]} for value in BAD_VALUES),
        *({"values": [VALUE | key]} for key in BAD_KEYS),
        {"values": None},
        {"left": [LEFT | {"why": "made-up"}]},
        {"left": None},
    ],
)
def test_a_bad_body_refuses_and_records_nothing(door, conn, data_dir, paired, site_on, body):
    job, ticket = pressed(door, conn, data_dir)
    assert refused(report(door, ticket, "thanked", **body), 400, "bad-request")
    assert nothing_recorded(conn, job) and held(door)


def test_another_browser_s_ticket_is_no_ticket(door, conn, data_dir, paired, site_on):
    pair(conn, SECOND_KEY, "Desk", OTHER_PLUGIN)
    job, ticket = pressed(door, conn, data_dir)
    assert refused(report(door, ticket, "thanked", SECOND_KEY, OTHER_PLUGIN), 404, "no-ticket")
    assert nothing_recorded(conn, job) and held(door)


def test_a_login_that_ran_out_records_nothing_and_it_still_looks_sent(owner, door, conn, data_dir, paired, site_on):
    job, ticket = pressed(door, conn, data_dir)
    log_out(owner)
    assert refused(report(door, ticket, "thanked"), 403, "not-logged-in")
    assert nothing_recorded(conn, job) and held(door)
    log_in(owner)
    assert LOOKS_SENT in owner.get(f"/jobs/{job}/form").text


def test_a_busy_database_records_nothing_and_keeps_the_ticket(door, conn, data_dir, paired, site_on):
    job, ticket = pressed(door, conn, data_dir)
    conn.execute("BEGIN IMMEDIATE")
    response = report(door, ticket, "thanked")
    conn.rollback()
    assert refused(response, 503, "app-error")
    assert nothing_recorded(conn, job) and held(door) and fill_rows(conn)[0][2:] == ("sent", None)


# All good


def test_it_records_moves_the_card_and_ends_the_fill(owner, door, conn, data_dir, paired, site_on):
    job, ticket = pressed(door, conn, data_dir)
    assert recorded(report(door, ticket, "thanked"))
    found = record.recorded(conn, job)
    assert found["how"] == "browser" and found["checked_on"] is not None
    assert one(conn, "SELECT stage FROM tracker WHERE job_id = ?", job) == ("applied",)
    assert not held(door) and fill_rows(conn)[0][2:] == ("sent", "thanked")
    assert one(conn, "SELECT values_read, checked_on FROM fills") == (None, None)
    assert fill_words.latest(conn, job)["what"] == SAID
    page = owner.get(f"/jobs/{job}/form").text
    assert LOOKS_SENT not in page and ">I submitted it</button>" not in page


def test_a_filled_fill_says_so_too(door, conn, data_dir, paired, site_on):
    job = on_board(conn, data_dir)
    ticket = answered(door, conn, data_dir, job)
    assert ok(report(door, ticket, values=[VALUE]))
    assert ok(report(door, ticket, "clicked", values=[VALUE]))
    assert recorded(report(door, ticket, "thanked"))
    assert fill_rows(conn)[0][2:] == ("filled", "thanked") and fill_words.latest(conn, job)["what"] == SAID


def test_a_second_sign_is_no_ticket_and_records_once(door, conn, data_dir, paired, site_on):
    job, ticket = pressed(door, conn, data_dir)
    assert recorded(report(door, ticket, "thanked"))
    before = record.recorded(conn, job)
    assert refused(report(door, ticket, "thanked"), 404, "no-ticket")
    assert record.recorded(conn, job) == before and one(conn, "SELECT count(*) FROM submissions")[0] == 1


def test_with_no_read_held_the_record_is_by_hand(door, conn, data_dir, paired, site_on):
    job = on_board(conn, data_dir)
    ticket = answered(door, conn, data_dir, job)
    assert ok(report(door, ticket, "clicked", values=[]))
    assert recorded(report(door, ticket, "thanked"))
    assert record.recorded(conn, job)["how"] == "by hand"


def test_a_card_past_ready_stays_where_it_is(door, conn, data_dir, paired, site_on):
    job, ticket = pressed(door, conn, data_dir, APPLIED)
    assert recorded(report(door, ticket, "thanked"))
    assert record.recorded(conn, job)["how"] == "browser"
    assert one(conn, "SELECT applied_on FROM tracker WHERE job_id = ?", job) == ("2026-10-17",)


# What can't be recorded is no error


def test_no_card_changes_nothing_and_no_error_reaches_the_plugin(owner, door, conn, data_dir, paired, site_on):
    job = ready_job(conn)
    ticket = answered(door, conn, data_dir, job)
    assert ok(report(door, ticket, "clicked", values=[VALUE]))
    answer = report(door, ticket, "thanked")
    assert (answer.status_code, answer.json()) == (200, {"ok": True, "recorded": False})
    assert record.recorded(conn, job) is None and held(door) and fill_rows(conn)[0][2:] == ("sent", None)
    assert one(conn, "SELECT values_read FROM fills")[0] is not None
    assert LOOKS_SENT in owner.get(f"/jobs/{job}/form").text


def test_already_recorded_closes_the_fill_and_records_nothing_new(
    owner, door, conn, data_dir, paired, site_on, monkeypatch
):
    job, ticket = pressed(door, conn, data_dir)
    data = {"on": date.today().isoformat(), "csrf_token": csrf(owner)}
    with monkeypatch.context() as moment:  # the ticket outlives the record, as a busy database leaves it
        moment.setattr(owner.app.state.tickets, "end_job", lambda *_: None)
        assert owner.post(f"/jobs/{job}/form/submitted", data=data).status_code == 200
    before = record.recorded(conn, job)
    assert held(door) and before is not None
    assert refused(report(door, ticket, "thanked"), 404, "no-ticket")
    assert record.recorded(conn, job) == before and not held(door)


# This application looks sent: the tab moved on after your press, and nothing is recorded by itself

CONFIRMATION = "https://job-boards.greenhouse.io/embed/job_app/confirmation"
LOOKS_SENT_TO = "This application looks sent: after your press of Submit,\n    the page moved on to"


def test_a_tab_that_moves_on_after_your_press_makes_the_job_look_sent(owner, door, conn, data_dir, paired, limits):
    job, ticket = pressed(door, conn, data_dir)
    assert ok(report(door, ticket, "gone", after=CONFIRMATION))
    assert one(conn, "SELECT left_to, state, stop_kind FROM fills") == (CONFIRMATION, "sent", "gone")
    page = box(owner, job)
    assert LOOKS_SENT_TO in page and f'<code class="address">{CONFIRMATION}</code>' in page
    assert "form/fill" not in page and fills.LOOKED_SENT in page  # Open and fill waits for you
    assert nothing_recorded(conn, job)  # nothing written by itself


@pytest.mark.parametrize(
    "case", ["no press", "after 2 minutes", "no recent login", "the form's own page", "another site", "a reload"]
)
def test_the_job_looks_sent_only_after_a_press_moments_before_and_another_page_of_the_site(
    owner, door, conn, data_dir, paired, clock, case
):
    job = on_board(conn, data_dir)
    ticket = answered(door, conn, data_dir, job)
    if case != "no press":
        assert ok(report(door, ticket, "clicked", values=[VALUE]))
    if case == "no recent login":
        log_out(owner)  # moments after the press, which is still fresh: only the login is missing
    clock.now += fills.THANKS_SECONDS + 1 if case == "after 2 minutes" else 0
    after = {
        "the form's own page": "https://job-boards.greenhouse.io/embed/job_app",
        "another site": "https://thanks.example/embed/job_app/confirmation",
    }.get(case, CONFIRMATION)
    if case == "a reload":
        assert ok(report(door, ticket, "gone"))  # the plugin sends no address for a reload
    else:
        assert ok(report(door, ticket, "gone", after=after))
    assert one(conn, "SELECT left_to, left_on FROM fills") == (None, None)
    log_in(owner)
    assert "This application looks sent" not in box(owner, job) and nothing_recorded(conn, job)


def test_an_ended_fill_can_t_be_made_to_look_sent(owner, door, conn, data_dir, paired):
    job, ticket = pressed(door, conn, data_dir)
    assert ok(report(door, ticket, "gone"))  # the tab closed: the fill ended
    assert refused(report(door, ticket, "gone", after=CONFIRMATION), 404, "no-ticket")
    assert one(conn, "SELECT left_to FROM fills") == (None,)


def test_another_plugin_with_its_own_key_can_t_mark_this_fill(owner, door, conn, data_dir, paired):
    job, ticket = pressed(door, conn, data_dir)
    pair(conn, SECOND_KEY, "Second", plugin=OTHER_PLUGIN)
    response = report(door, ticket, "gone", key=SECOND_KEY, origin=OTHER_PLUGIN, after=CONFIRMATION)
    assert refused(response, 404, "no-ticket") and one(conn, "SELECT left_to FROM fills") == (None,)


def test_while_it_looks_sent_neither_the_button_nor_the_toolbar_fills_it(owner, door, conn, data_dir, paired, limits):
    job, ticket = pressed(door, conn, data_dir)
    assert ok(report(door, ticket, "gone", after=CONFIRMATION))
    response = call(door, FILL)  # a free repeat (the job was filled today), and still it waits for you
    assert (response.status_code, response.json()) == (409, {"error": "not-ready", "job": f"/jobs/{job}"})
    assert fills.why_not(conn, queries.job(conn, job), FOUND, ONE_A_DAY) == fills.LOOKED_SENT


def test_i_didn_t_send_it_takes_the_mark_away_and_the_job_can_be_filled_again(
    owner, door, conn, data_dir, paired, limits
):
    job, ticket = pressed(door, conn, data_dir)
    assert ok(report(door, ticket, "gone", after=CONFIRMATION))
    owner.post(f"/jobs/{job}/form/unsent", headers={"X-CSRF-Token": csrf(owner)})
    page = box(owner, job)
    assert "This application looks sent" not in page and "form/fill" in page
    assert one(conn, "SELECT left_to, stop_kind FROM fills") == (CONFIRMATION, "not-sent")  # kept, as "it wasn't"
    assert nothing_recorded(conn, job)


def test_i_submitted_it_records_it_as_ever(owner, door, conn, data_dir, paired):
    job, ticket = pressed(door, conn, data_dir)
    assert ok(report(door, ticket, "gone", after=CONFIRMATION))
    owner.post(f"/jobs/{job}/form/submitted", data={"on": "2026-11-26", "csrf_token": csrf(owner)})
    assert one(conn, "SELECT count(*) FROM submissions")[0] == 1
    assert one(conn, "SELECT stage FROM tracker WHERE job_id = ?", job) == ("applied",)
    assert one(conn, "SELECT left_to FROM fills") == (CONFIRMATION,)  # what that site's page after Submit looked like


def test_an_ashby_job_says_it_never_looks_sent_by_itself(owner, conn, data_dir):
    job = ready_job(conn, link="https://jobs.ashbyhq.com/acme/0a1b-2c3d")
    paper(conn, data_dir, job)
    with conn:
        conn.execute(CARD, (job,))
    assert "On Ashby a press of Submit isn't noticed, so this job" in box(owner, job)
