"""A job's page says when you applied to a job like it: the same company, title and places. Made-up jobs only."""

import pytest
from helpers import add_job, box, log_in

from app.submit import fill_words

RECORD = """INSERT INTO submissions (job_id, submitted_on, saved_on, how, address, fields, files)
    VALUES (?, ?, 'then', 'by hand', 'https://jobs.example/old', '[]', '[]')"""
SENT = """INSERT INTO fills (job_id, address, started_on, toolbar, state, stop_kind, left_to, left_on)
    VALUES (?, 'https://jobs.example/form', ?, 0, 'sent', ?, 'https://jobs.example/thanks', ?)"""


@pytest.fixture
def owner(client):
    log_in(client)
    return client


def page(owner, job):
    return " ".join(owner.get(f"/jobs/{job}").text.split())


def test_a_job_like_one_you_applied_to_says_so_and_links_to_it(owner, conn):
    with conn:
        old = add_job(conn, "ML Intern")
        conn.execute(RECORD, (old, "2026-11-20"))
        new = add_job(conn, "ML Intern")  # the same company, title and places: a repost, or another board's copy
    said = page(owner, new)
    assert "You applied to a job like this (the same company, title and places) on 2026-11-20" in said
    assert f'<a href="/jobs/{old}">see that job</a>' in said


def test_another_title_or_place_or_no_record_says_nothing(owner, conn):
    with conn:
        old = add_job(conn, "ML Intern")
        conn.execute(RECORD, (old, "2026-11-20"))
        elsewhere = add_job(conn, "ML Intern", match_key="ML Intern|Denver")  # another city: another key
        other = add_job(conn, "Data Intern")
        alone = add_job(conn, "Robotics Intern")
    for job in (elsewhere, other, alone, old):  # a job's own record isn't "a job like this"
        assert "a job like this" not in page(owner, job)


def test_jobs_with_no_company_or_title_never_match(owner, conn):
    with conn:
        for key in ("||", "|mlintern|austintx", "acme||austintx"):  # added by hand; no company; no title
            conn.execute(RECORD, (add_job(conn, "", company="", match_key=key), "2026-11-20"))
        alone = [add_job(conn, "", company="", match_key=key) for key in ("||", "|mlintern|austintx", "acme||austintx")]
    for job in alone:
        assert "a job like this" not in page(owner, job)


def test_a_key_with_no_places_still_matches(owner, conn):
    with conn:
        old = add_job(conn, "ML Intern", match_key="acme|mlintern|")
        conn.execute(RECORD, (old, "2026-11-20"))
        new = add_job(conn, "ML Intern", match_key="acme|mlintern|")
    assert "You applied to a job like this" in page(owner, new)


def test_the_newest_record_is_named(owner, conn):
    with conn:
        for day in ("2026-10-02", "2026-11-20", "2026-09-15"):
            conn.execute(RECORD, (add_job(conn, "ML Intern"), day))
        new = add_job(conn, "ML Intern")
    assert "on 2026-11-20" in page(owner, new)


@pytest.mark.parametrize(("stop_kind", "says"), [("gone", True), ("not-sent", False)])
def test_a_job_like_one_that_only_looks_sent_says_may_have(owner, conn, stop_kind, says):
    with conn:
        old = add_job(conn, "ML Intern")
        conn.execute(SENT, (old, "2026-11-26T10:00:00+00:00", stop_kind, "2026-11-26T10:01:00+00:00"))
        new = add_job(conn, "ML Intern")
    said = page(owner, new)
    assert ("You may have applied to a job like this" in said) is says
    assert ("It looks sent, and isn't recorded yet." in said) is says


def test_may_have_applied_says_the_laptop_s_own_day(owner, conn, phoenix):
    with conn:
        old = add_job(conn, "ML Intern")
        conn.execute(SENT, (old, "2026-11-27T00:29:00+00:00", "gone", "2026-11-27T00:30:00+00:00"))  # 17:30 there
        new = add_job(conn, "ML Intern")
    said = page(owner, new)
    assert "You may have applied to a job like this (the same company, title and places) on 2026-11-26" in said


def test_a_record_comes_before_a_job_that_only_looks_sent(owner, conn):
    with conn:
        recorded = add_job(conn, "ML Intern")
        conn.execute(RECORD, (recorded, "2026-11-01"))
        looks = add_job(conn, "ML Intern")
        conn.execute(SENT, (looks, "2026-11-26T10:00:00+00:00", "gone", "2026-11-26T10:01:00+00:00"))
        new = add_job(conn, "ML Intern")
    said = page(owner, new)
    assert "You applied to a job like this" in said and f'<a href="/jobs/{recorded}">' in said


def test_it_blocks_nothing_and_is_only_words(owner, conn):
    with conn:
        old = add_job(conn, "ML Intern")
        conn.execute(RECORD, (old, "2026-11-20"))
        new = add_job(conn, "ML Intern")
    assert fill_words.applied_like(conn, new) == {"id": old, "on": "2026-11-20", "recorded": True}
    assert "a job like this" not in box(owner, new)  # the job's own box and its buttons are as they were
