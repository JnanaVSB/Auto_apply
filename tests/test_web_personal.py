"""Apply personally: the mark on a job's page and its Undo, the Personal page, and what the app then leaves alone.
Made-up jobs only."""

import pytest
from helpers import add_job, log_in, one, post, version
from test_submit_fills import LIMITS, LINK, READY, browser
from test_web_scoring import CHOSEN, scored

from app.scoring import ready
from app.submit import fills
from app.web import actions, main, queries

MARK = "SELECT personal FROM jobs WHERE id = ?"
SHOWN = '<span class="mark">personal</span>'


@pytest.fixture
def client(client, monkeypatch):
    monkeypatch.setattr(main, "_scoring", lambda: CHOSEN)
    log_in(client)
    return client


@pytest.fixture
def job(conn):
    with conn:
        found = add_job(conn, "Robotics Intern", company="Initech")
        scored(conn, found, score=85)
    return found


def test_apply_personally_marks_the_job_and_undo_takes_the_mark_off(client, conn, job):
    assert post(client, f"/jobs/{job}/personal", value="0").status_code == 303  # Undo on a job never marked
    assert one(conn, MARK, job) == (0,)
    for _ in range(2):  # pressing twice gives the same result
        answer = post(client, f"/jobs/{job}/personal", value="1", back="/?f=1&level=intern")
        assert answer.headers["location"] == f"/jobs/{job}?back=%2F%3Ff%3D1%26level%3Dintern"
        assert one(conn, MARK, job) == (1,)
    for _ in range(2):
        assert post(client, f"/jobs/{job}/personal", value="0").headers["location"] == f"/jobs/{job}?back=%2F"
        assert one(conn, MARK, job) == (0,)


def test_undo_in_the_list_goes_back_to_it_and_a_strange_way_back_is_never_followed(client, conn, job):
    answer = post(client, f"/jobs/{job}/personal", value="1", back="https://evil.example/")
    assert answer.headers["location"] == f"/jobs/{job}?back=%2F"
    assert post(client, f"/jobs/{job}/personal", value="0", to="personal").headers["location"] == "/personal"
    assert one(conn, MARK, job) == (0,)


@pytest.mark.parametrize("form", [{"value": "2"}, {"value": "on"}, {"value": "1 "}, {"value": ""}, {}])
def test_a_made_up_or_missing_value_is_refused_and_changes_nothing(client, conn, job, form):
    for marked in (0, 1):
        with conn:
            conn.execute("UPDATE jobs SET personal = ?", (marked,))
        answer = post(client, f"/jobs/{job}/personal", **form)
        assert (answer.status_code, "Choose Apply personally or Undo." in answer.text) == (400, True)
        assert one(conn, MARK, job) == (marked,)


@pytest.mark.parametrize("number", [999, 2**63, 99999999999999999999])
def test_an_unknown_job_is_not_found(client, job, number):
    assert post(client, f"/jobs/{number}/personal", value="1").status_code == 404


def test_a_press_without_the_anti_forgery_token_is_refused(client, conn, job):
    answer = client.post(f"/jobs/{job}/personal", data={"value": "1"}, follow_redirects=False)
    assert (answer.status_code, "This page has expired" in answer.text) == (403, True)
    assert one(conn, MARK, job) == (0,)


def test_without_a_login_the_page_and_the_press_go_to_the_login_page_and_store_nothing(client, conn, job):
    client.cookies.clear()  # logged out
    assert client.get("/personal", follow_redirects=False).headers["location"] == "/login"
    answer = client.post(f"/jobs/{job}/personal", data={"value": "1"}, follow_redirects=False)
    assert (answer.status_code, answer.headers["location"]) == (303, "/login")
    assert one(conn, MARK, job) == (0,)


def test_a_press_while_the_database_is_busy_says_so_and_stores_nothing(client, conn, job):
    conn.execute("BEGIN IMMEDIATE")  # a collection is saving
    try:
        answer = post(client, f"/jobs/{job}/personal", value="1")
    finally:
        conn.rollback()
    assert (answer.status_code, actions.BUSY in answer.text) == (503, True)
    assert one(conn, MARK, job) == (0,)


@pytest.fixture
def marked(conn, job):
    """Three marked jobs: the scored one, a closed one with a simplify.jobs link, a skipped one with a script link."""
    with conn:
        closed = add_job(conn, "Closed Intern", status="closed", apply_url="https://simplify.jobs/p/1")
        skipped = add_job(conn, "<b>Skipped</b> Intern", not_interested=1, apply_url="javascript:alert(1)")
        add_job(conn, "Unmarked Intern")
        conn.execute("UPDATE jobs SET personal = 1 WHERE id IN (?, ?, ?)", (job, closed, skipped))


def test_the_personal_page_lists_every_marked_job_newest_first_with_score_and_undo(client, job, marked):
    text = client.get("/personal").text
    order = [text.index(words) for words in ("&lt;b&gt;Skipped&lt;/b&gt; Intern", ">Closed Intern</a>", ">Robotics")]
    assert order == sorted(order) and "Unmarked Intern" not in text and "<b>Skipped" not in text
    assert f'<a href="/jobs/{job}">Robotics Intern</a>' in text and 'data-label="Score">85</td>' in text
    assert 'data-label="Status">closed</td>' in text and 'data-label="Score">–</td>' in text
    assert text.count('name="to" value="personal"') == 3
    assert 'Jobs you marked "Apply personally"' in text.replace("&#34;", '"')


def test_the_posting_link_is_a_link_only_for_a_plain_web_address_never_simplify_jobs_or_a_script(
    client, conn, job, marked
):
    text = client.get("/personal").text
    link = one(conn, "SELECT apply_url FROM jobs WHERE id = ?", job)[0]
    assert f'<a href="{link}" target="_blank" rel="noopener noreferrer">' in text
    assert '<code class="address">https://simplify.jobs/p/1</code>' in text and 'href="https://simplify' not in text
    assert '<code class="address">javascript:alert(1)</code>' in text and 'href="javascript' not in text


def test_a_ready_personal_job_shows_set_aside_never_ready_for_preparation(client, conn, job):
    with conn:
        conn.execute("UPDATE jobs SET personal = 1")
    text = client.get("/personal").text
    assert 'data-label="Score">85</td>' in text and 'data-label="Scoring">set aside</td>' in text
    assert "ready for preparation" not in text


def test_a_personal_job_in_another_scoring_state_keeps_that_states_words(client, conn):
    with conn:
        waiting = add_job(conn, "Waiting Intern", personal=1)
        scored(conn, waiting)
    text = client.get("/personal").text
    assert f'data-label="Scoring">{queries.SCORING_LABELS["waiting"]}</td>' in text


def test_the_page_reads_only_the_marked_jobs(conn):
    plan = str(conn.execute(f"EXPLAIN QUERY PLAN {queries.PERSONAL}", CHOSEN.values()).fetchall())
    assert "USING INDEX jobs_personal" in plan


def test_with_no_marked_job_the_page_says_how_one_gets_there(client, job):
    text = client.get("/personal").text
    assert 'No personal jobs yet. "Apply personally" on a job\'s page puts the job here' in text.replace("&#34;", '"')
    assert ">Robotics Intern</a>" not in text
    assert 'Jobs you marked "Apply personally"' not in text.replace("&#34;", '"')  # the hint comes with the jobs


def test_the_mark_shows_on_the_job_page_and_in_the_jobs_lists(client, job):
    page = client.get(f"/jobs/{job}").text
    assert ">Apply personally</button>" in page and SHOWN not in page
    post(client, f"/jobs/{job}/personal", value="1")
    page = client.get(f"/jobs/{job}").text
    assert '>Undo "apply personally"</button>' in page and SHOWN in page
    assert SHOWN in client.get("/").text and SHOWN in client.get(main.HIGH_SCORE).text


def test_the_mark_keeps_the_jobs_versions_score_and_tracker_card(client, conn, job):
    with conn:
        version(conn, job)  # a finished resume: the job's card is in Ready on the Tracker
    post(client, f"/jobs/{job}/personal", value="1")
    assert one(conn, "SELECT count(*) FROM preparations WHERE job_id = ?", job) == (1,)
    assert one(conn, "SELECT score FROM ai_scores WHERE job_id = ?", job) == (85,)
    assert f'id="job-{job}" data-stage="ready"' in client.get("/tracker").text
    assert "version 1" not in client.get("/ready").text  # set aside: off Ready to Apply
    post(client, f"/jobs/{job}/personal", value="0")
    assert "version 1" in client.get("/ready").text  # back on Ready with the same version


def test_the_plugin_fills_a_personal_job_as_before(conn):
    browser(conn, "Laptop", "chrome-extension://" + "a" * 32)
    with conn:
        marked = add_job(conn, "ML Intern", apply_url=LINK, personal=1)
        plain = add_job(conn, "Other Intern", apply_url=LINK[:-1] + "4")
    answers = [fills.why_not(conn, queries.job(conn, found), READY, LIMITS) for found in (marked, plain)]
    assert answers == [None, None]


def test_a_personal_job_is_set_aside_from_automatic_preparation_and_ready(client, conn, job):
    with conn:
        other = add_job(conn, "Other Intern")
        scored(conn, other, score=90)
    post(client, f"/jobs/{job}/personal", value="1")
    assert ready.newest(conn, *CHOSEN.values(), 10) == [other]  # automatic preparation and the pilots skip it
    text = client.get("/ready").text
    assert ">Robotics Intern</a>" not in text and ">Other Intern</a>" in text and "1 job ready." in text
    assert ">Robotics Intern</a>" in client.get(main.HIGH_SCORE).text  # still shown, with its mark
    post(client, f"/jobs/{job}/personal", value="0")
    assert ready.newest(conn, *CHOSEN.values(), 10) == [other, job]
