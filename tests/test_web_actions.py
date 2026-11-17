"""Dashboard actions: not interested, fix location, add job, add company. Fake web and made-up jobs only."""

import re
import threading
from contextlib import closing

import httpx
import pytest
from helpers import ACME_JOB, CHANGED, FakeWeb, add_job, board_job, csrf, lever_job, log_in, one, post, version

from app import collect, jobs
from app.config import Config, RoleSettings
from app.fetch import Fetcher
from app.sources import ashby, greenhouse, lever
from app.web import actions

pytestmark = pytest.mark.usefixtures("no_waiting")  # downloads never really wait


@pytest.fixture
def pages():
    return {}


@pytest.fixture
def web_down(pages):
    """Every job site stops answering."""
    pages[greenhouse.api_url("acme")] = httpx.ConnectError("no route to host")


@pytest.fixture
def web(pages):
    return FakeWeb(pages)


@pytest.fixture
def client(client, data_dir, monkeypatch):
    """Logged in, looking for ML roles; its web requests go to `pages` (a fake web)."""
    roles = RoleSettings(keywords=["ML", "machine learning"])
    monkeypatch.setattr(actions, "load_config", lambda: Config(data_dir=data_dir, roles=roles))
    log_in(client)
    return client


def test_not_interested_hides_and_undo_shows_again(client, conn):
    with conn:
        job_id = add_job(conn, "ML Intern")
    for _ in range(2):  # clicking twice gives the same result
        response = post(client, f"/jobs/{job_id}/not-interested", value="1", back="/?f=1&level=mid")
        assert response.headers["location"] == f"/jobs/{job_id}?back=%2F%3Ff%3D1%26level%3Dmid"
    assert one(conn, "SELECT not_interested FROM jobs") == (1,)
    assert "ML Intern" not in client.get("/").text
    post(client, f"/jobs/{job_id}/not-interested", value="0")
    assert one(conn, "SELECT not_interested, count(*) FROM jobs") == (0, 1)  # never deleted


def test_a_location_you_set_stays_until_you_let_collections_decide(client, conn):
    board = jobs.Roles.from_settings(RoleSettings(keywords=["ML"]))
    job = collect.Job(source="greenhouse:acme", source_job_id="123", company="Acme", title="ML Intern",
                      url=ACME_JOB, locations=["San Francisco, CA"])  # fmt: skip
    jobs.save(conn, "greenhouse:acme", [job], board, "2026-10-20T10:00:00+00:00")
    job_id = one(conn, "SELECT id FROM jobs")[0]
    with conn:
        conn.execute("UPDATE jobs SET check_location = 1")
    post(client, f"/jobs/{job_id}/location", choice="no")
    assert one(conn, "SELECT us_location, check_location, location_by_you FROM jobs") == ("no", 0, 1)
    jobs.save(conn, "greenhouse:acme", [job], board, "2026-10-21T10:00:00+00:00")  # the board still says US
    assert one(conn, "SELECT us_location FROM jobs") == ("no",)
    post(client, f"/jobs/{job_id}/location", choice="auto")
    jobs.save(conn, "greenhouse:acme", [job], board, "2026-10-22T10:00:00+00:00")
    assert one(conn, "SELECT us_location, location_by_you FROM jobs") == ("yes", 0)


def test_location_choices_are_checked_and_a_missing_job_is_not_found(client, conn):
    with conn:
        job_id = add_job(conn, "ML Intern")
    assert post(client, f"/jobs/{job_id}/location", choice="maybe").status_code == 400
    assert post(client, f"/jobs/{job_id + 1}/location", choice="yes").status_code == 404
    assert post(client, f"/jobs/{job_id + 1}/not-interested", value="1").status_code == 404
    huge = 99999999999999999999  # more than the database can hold
    assert post(client, f"/jobs/{huge}/location", choice="yes").status_code == 404
    assert post(client, f"/jobs/{huge}/not-interested", value="1").status_code == 404


def test_add_a_board_job_by_its_link(client, conn, pages):
    pages[greenhouse.api_url("acme")] = {"jobs": [board_job(title="Accountant")]}
    text = post(client, "/add/job", link=ACME_JOB + "?gh_src=x").text
    job_id = one(conn, "SELECT id FROM jobs WHERE added_by_you = 1")[0]
    assert "Added: Acme, Accountant" in text and f'href="/jobs/{job_id}">Open it' in text
    assert "Already saved: Acme, Accountant" in post(client, "/add/job", link=ACME_JOB).text


@pytest.mark.parametrize(
    ("form", "message"),
    [
        ({"link": "https://initech.example/42", "company": "Initech", "title": "ML Engineer"}, "Added: Initech"),
        ({"link": "https://initech.example/42"}, "Both the company and the job title are needed."),
        ({"link": "https://simplify.jobs/p/123"}, "This is a simplify.jobs link, which the app must not open."),
        ({"link": ACME_JOB}, "The job&#39;s board could not be read (not found (404))."),
    ],
)
def test_add_job_uses_the_same_rules_as_collect_add(client, form, message):
    assert message in post(client, "/add/job", **form).text


@pytest.mark.parametrize(
    ("company", "names"),
    [
        ("Acme AI", ["acmeai", "acme-ai"]),
        ("Acme, Inc.", ["acmeinc", "acme-inc", "acme"]),
        ("Société Générale Co", ["societegeneraleco", "societe-generale-co", "societegenerale"]),
        ("Co", ["co"]),
        ("!!!", []),
    ],
)
def test_board_names_for_a_company(company, names):
    assert actions.board_names(company) == names


def test_find_company_shows_each_board_and_saves_nothing_until_add(client, conn, pages):
    pages[greenhouse.api_url("acme-ai")] = {"jobs": [board_job(company_name="Acme AI Inc."), board_job(
        id=124, title="Accountant", location={"name": "London, UK"})]}  # fmt: skip
    pages[lever.api_url("acmeai")] = [lever_job()]
    text = post(client, "/add/company", name="Acme AI").text
    assert (
        "<strong>greenhouse:acme-ai</strong>:\n      the board says the company is <strong>Acme AI Inc.</strong>"
        in text
    )
    assert "2 jobs listed, 1 match your roles." in text and "First jobs: ML Intern; Accountant" in text
    assert 'href="https://job-boards.greenhouse.io/acme-ai" target="_blank" rel="noopener noreferrer"' in text
    assert "Lever boards do not report a company name" in text
    assert one(conn, "SELECT count(*) FROM sources") == (0,) and one(conn, "SELECT count(*) FROM jobs") == (0,)
    text = post(client, "/add/board", board="greenhouse:acme-ai").text
    assert "Added: greenhouse:acme-ai (2 jobs on the board, 1 match your roles and are saved)." in text
    assert one(conn, "SELECT count(*) FROM jobs") == (1,)
    again = post(client, "/add/company", name="greenhouse:acme-ai").text
    assert "Already read on every collection." in again and "Stop reading this board" in again


def test_add_company_offers_every_board_on_every_site(client, pages):
    pages[greenhouse.api_url("acmeai")] = {"jobs": [board_job(company_name="Acme AI")]}
    pages[greenhouse.api_url("acme-ai")] = {"jobs": [board_job(company_name="Acme Analytics")]}  # same site, too
    pages[ashby.api_url("acme-ai")] = {"jobs": []}
    text = post(client, "/add/company", name="Acme AI").text
    offered = re.findall(r"<strong>([a-z]+:[a-z-]+)</strong>", text)
    assert offered == ["greenhouse:acmeai", "greenhouse:acme-ai"]  # in the order tried
    assert "<strong>Acme Analytics</strong>" in text  # each with the name its board reports
    assert "ashby:acme-ai exists but lists no jobs right now, so it cannot be added." in text


def test_a_greenhouse_job_without_a_company_name_is_not_shown_as_the_boards_name(client, pages):
    pages[greenhouse.api_url("acme")] = {"jobs": [board_job(company_name=None)]}  # stored under the board's name
    text = post(client, "/add/company", name="greenhouse:acme").text
    assert "the board does not say its company name" in text
    assert "the board says the company is" not in text


def test_add_company_with_one_exact_board_tries_only_that(client, pages):
    pages[ashby.api_url("acme")] = {"jobs": []}
    text = post(client, "/add/company", name="ashby:acme").text
    assert "ashby:acme exists but lists no jobs right now, so it cannot be added." in text
    assert "No Greenhouse" not in text


def test_adding_a_board_brings_a_retired_or_stopped_board_back(client, conn, pages):
    with conn:
        conn.execute("INSERT INTO sources (name, misses, retired_on, stopped_on) VALUES ('greenhouse:acme', 3, "
                     "'2026-10-01', '2026-10-02')")  # fmt: skip
    pages[greenhouse.api_url("acme")] = {"jobs": [board_job()]}
    assert "Add and read it again" in post(client, "/add/company", name="greenhouse:acme").text
    assert "Added: greenhouse:acme" in post(client, "/add/board", board="greenhouse:acme").text
    assert one(conn, "SELECT misses, retired_on, stopped_on FROM sources") == (0, None, None)


@pytest.mark.parametrize(("board", "message"), [("acme", "not a board name"), ("greenhouse:acme", "was not found")])
def test_add_board_refuses_odd_names_and_missing_boards(client, conn, board, message):
    assert message in post(client, "/add/board", board=board).text
    assert one(conn, "SELECT count(*) FROM sources") == (0,)


def test_stop_reading_a_board_and_read_it_again(client, conn):
    with conn:
        job_id = add_job(conn, "ML Intern")
        conn.execute("INSERT INTO sources (name) VALUES ('greenhouse:acme')")
    assert "Stop reading this board" in client.get(f"/jobs/{job_id}").text
    response = post(client, "/boards/stop", board="greenhouse:acme", value="1", job=str(job_id))
    assert response.headers["location"].startswith(f"/jobs/{job_id}?back=")
    assert one(conn, "SELECT stopped_on IS NOT NULL FROM sources") == (1,)
    page = client.get(f"/jobs/{job_id}").text
    assert "stopped by you on" in page and "Read this board again" in page
    assert post(client, "/boards/stop", board="greenhouse:acme", value="0").headers["location"] == "/settings"
    assert one(conn, "SELECT stopped_on, count(*) FROM jobs, sources") == (None, 1)  # nothing deleted


@pytest.mark.parametrize("board", ["greenhouse:unknown", "simplify:Summer2027-Internships"])
def test_only_known_company_boards_can_be_stopped(client, conn, board):
    with conn:
        conn.execute("INSERT INTO sources (name) VALUES ('simplify:Summer2027-Internships')")
    assert post(client, "/boards/stop", board=board, value="1").status_code == 404


def test_add_company_not_found_gives_the_tip(client, conn):
    text = post(client, "/add/company", name="Acme AI").text
    assert "No Greenhouse, Lever or Ashby board found for &#39;Acme AI&#39; (tried acmeai, acme-ai)." in text
    assert "type the name from that address" in text
    assert one(conn, "SELECT count(*) FROM sources") == (0,)


def test_add_company_says_when_a_site_could_not_be_read(client, pages):
    pages[greenhouse.api_url("acmeai")] = 500  # busy or failing, every retry
    text = post(client, "/add/company", name="Acme AI").text
    assert "Greenhouse could not be read (busy or failing (status 500); gave up after 3 retries)." in text
    assert "No Greenhouse, Lever or Ashby board found" in text  # Lever and Ashby really said "not found"


@pytest.mark.parametrize("name", ["", "   ", "!!!"])
def test_add_company_needs_a_name(client, name):
    assert "Type a company name" in post(client, "/add/company", name=name).text


@pytest.mark.parametrize(
    ("address", "form"),
    [
        ("/jobs/1/not-interested", {"value": "1"}),
        ("/jobs/1/location", {"choice": "no"}),
        ("/add/job", {"link": ACME_JOB}),
        ("/add/check", {"link": ACME_JOB}),
        ("/add/company", {"name": "Acme"}),
        ("/add/board", {"board": "greenhouse:acme"}),
        ("/boards/stop", {"board": "greenhouse:acme", "value": "1"}),
    ],
)
def test_every_action_needs_the_anti_forgery_token(client, conn, address, form):
    with conn:
        add_job(conn, "ML Intern")
    response = client.post(address, data=form)
    assert response.status_code == 403
    assert one(conn, "SELECT not_interested, us_location, count(*) FROM jobs") == (0, "yes", 1)
    assert one(conn, "SELECT count(*) FROM sources") == (0,)


def test_job_page_shows_the_action_buttons(client, conn):
    with conn:
        job_id = add_job(conn, "ML Intern", location_by_you=1)
    text = client.get(f"/jobs/{job_id}").text
    assert 'value="1"><button type="submit">Not interested' in text and "Let collections decide again" in text
    assert text.count(f'name="csrf_token" value="{csrf(client)}"') >= 2


def test_add_page_opens(client):
    assert "Add a company" in client.get("/add").text


def test_job_link_lookup_cleans_the_link_like_saving(conn):
    with conn:
        job_id = add_job(conn, "ML Intern", apply_url=ACME_JOB)
    assert collect.saved_job(conn, f" {ACME_JOB}?gh_src=x ") == job_id
    assert collect.saved_job(conn, "https://other.example/1") is None


def test_a_link_whose_job_joined_another_address_still_finds_it(conn):
    with conn:
        job_id = add_job(conn, "ML Intern", apply_url="https://careers.example/ml")  # saved under another address
        conn.execute("INSERT INTO job_sources (job_id, source, source_job_id, listed) VALUES (?, ?, ?, 1)",
                     (job_id, "greenhouse:acme", "4001"))  # fmt: skip
    assert collect.saved_job(conn, "https://boards.greenhouse.io/acme/jobs/4001") == job_id


def test_add_actions_open_their_own_connection(data_dir, monkeypatch):
    with closing(Fetcher(httpx.MockTransport(FakeWeb({})))) as fetcher:
        message, job_id = actions.add_job(data_dir, fetcher, "https://initech.example/9", "Initech", "ML")
    assert (message, job_id) == ("Added: Initech, ML", 1)


@pytest.mark.usefixtures("web_down")
def test_add_job_says_when_the_board_does_not_answer(client):
    text = post(client, "/add/job", link=ACME_JOB).text
    assert "The job&#39;s board could not be read (connection failed (ConnectError); gave up after 3 retries" in text
    assert "your network may be blocking it" in text


def test_a_double_click_on_add_job_finds_already_saved(data_dir, pages):
    pages[greenhouse.api_url("acme")] = {"jobs": [board_job()]}
    started, results = threading.Barrier(2), []

    def add():
        started.wait()  # both clicks arrive together
        with closing(Fetcher(httpx.MockTransport(FakeWeb(pages)))) as fetcher:
            results.append(actions.add_job(data_dir, fetcher, ACME_JOB, "", "")[0])

    clicks = [threading.Thread(target=add) for _ in range(2)]
    for click in clicks:
        click.start()
    for click in clicks:
        click.join(10)
    assert sorted(results) == ["Added: Acme, ML Intern", "Already saved: Acme, ML Intern. It is open"]


INDEED = "https://www.indeed.com/viewjob?jk=1"
SHOWN = r'<li><a href="/jobs/([0-9]+)">'  # one look-alike in the list
SEEN = r'<input type="hidden" name="seen" value="([0-9a-f]{64})">'  # the list's mark of what you saw


def saved(conn, title, company="Initech", places='["Austin, TX"]', **values):
    """A made-up saved job, keyed as saving keys it: its squashed company, title and places."""
    key = "|".join(map(jobs._squash, (company, title, places)))
    with conn:
        return add_job(conn, title, company=company, match_key=key, locations=places, **values)


def everything(conn):
    tables = ("jobs", "job_sources", "tracker", "tracker_moves")
    return [conn.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall() for table in tables]  # noqa: S608


def test_add_job_first_shows_the_saved_jobs_that_look_like_it_and_adds_nothing(client, conn):
    same, longer = saved(conn, "ML Engineer"), saved(conn, "Senior ML Engineer, Platform")
    saved(conn, "Accountant")
    saved(conn, "ML Engineer", company="Globex")  # another company with the same title
    before = everything(conn)
    text = post(client, "/add/job", link=INDEED, company=" INITECH ", title="ml engineer").text
    assert re.findall(SHOWN, text) == [str(same), str(longer)]  # the same title first
    assert "Initech, ML Engineer</a> · Austin, TX · open</li>" in text and "Added: " not in text
    assert everything(conn) == before


def every_table(conn):
    names = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    return {name: conn.execute(f'SELECT * FROM "{name}"').fetchall() for (name,) in names}  # noqa: S608 (test helper)


def test_check_never_adds_and_shows_the_look_alikes_or_says_there_are_none(client, conn):
    sent = {"link": INDEED, "company": "Initech", "title": "ML Engineer"}
    assert "Check if I already have it</button>" in client.get("/add").text
    before = every_table(conn)
    text = post(client, "/add/check", **sent).text
    assert "No saved job looks like this one." in text and '<button type="submit">Add job</button>' in text
    assert every_table(conn) == before
    same = saved(conn, "ML Engineer")
    before = every_table(conn)
    text = post(client, "/add/check", **sent).text
    assert re.findall(SHOWN, text) == [str(same)] and "Initech, ML Engineer</a> · Austin, TX · open</li>" in text
    assert "These saved jobs look like this one. If it is one of these" in text and "nothing was added" not in text
    assert "None of these: add it as new" in text and re.search(SEEN, text)
    assert every_table(conn) == before


def test_check_says_when_the_link_is_already_saved(client, conn):
    job_id = saved(conn, "ML Engineer", apply_url=INDEED)
    before = every_table(conn)
    text = post(client, "/add/check", link=INDEED).text
    said = f'You already have this job: Initech, ML Engineer. It is open. <a href="/jobs/{job_id}">Open it</a>'
    assert said in text and every_table(conn) == before


def test_check_escapes_what_was_typed(client):
    text = post(client, "/add/check", link=INDEED, company="<b>Initech</b>", title='"><script>x</script>').text
    assert "<script>x" not in text and "<b>Initech" not in text
    assert "&lt;b&gt;Initech&lt;/b&gt;" in text and "&lt;script&gt;x&lt;/script&gt;" in text


@pytest.mark.parametrize(
    ("link", "found"),
    [
        ("https://careers.acme.example/ml?gh_jid=4001", "listed"),
        ("https://job-boards.greenhouse.io/acme/jobs/4002", "linked"),
    ],
)
def test_the_same_greenhouse_posting_under_another_link_is_found_by_its_id(client, conn, link, found):
    jobs_by = {
        "listed": saved(conn, "Robotics Intern", company="Acme"),  # greenhouse:acme lists it as 4001, below
        "linked": saved(conn, "Data Intern", company="Hooli", apply_url="https://careers.hooli.example/a?gh_jid=4002"),
    }
    saved(conn, "Data Intern", company="Hooli", apply_url="https://careers.hooli.example/b?gh_jid=40021")
    with conn:
        conn.execute("UPDATE job_sources SET source_job_id = '4001' WHERE job_id = ?", (jobs_by["listed"],))
    assert re.findall(SHOWN, post(client, "/add/job", link=link).text) == [str(jobs_by[found])]  # no board was read


def test_at_most_ten_are_shown_the_same_title_first_then_the_newest(conn):
    similar = [saved(conn, f"ML Engineer {number}") for number in range(11)]
    same = saved(conn, "ML Engineer", company="initech")
    alikes, more = actions.look_alikes(conn, INDEED, "Initech", "ML Engineer")
    assert [job["id"] for job in alikes] == [same, *reversed(similar[-9:])]
    assert more == 2


@pytest.mark.parametrize(
    ("company", "title"),
    [("Globex", "ML Engineer"), ("Initech", "ML Researcher"), ("Initech", ""), ("", "ML Engineer")],
)
def test_another_company_or_an_unlike_title_is_not_shown(conn, company, title):
    saved(conn, "ML Engineer")
    assert actions.look_alikes(conn, INDEED, company, title) == ([], 0)


@pytest.mark.parametrize(
    ("finished", "stage", "hidden", "status", "said"),
    [
        (False, None, 0, ("open", None), "open"),
        (False, None, 1, ("open", None), "marked Not interested"),
        (False, None, 0, ("closed", None), "closed"),
        (
            False,
            None,
            0,
            ("no longer available", "removed from its board"),
            "no longer available (removed from its board)",
        ),
        (True, None, 0, ("open", None), "in Ready"),
        (True, None, 1, ("open", None), "marked Not interested"),  # not on the board, as the board hides it in Ready
        (True, "applied", 1, ("open", None), "on the Tracker in Applied, marked Not interested"),
        (False, "offer", 0, ("closed", None), "on the Tracker in Offer, closed"),
    ],
)
def test_each_status_is_said_in_plain_words(conn, finished, stage, hidden, status, said):
    job_id = saved(conn, "ML Engineer", not_interested=hidden, status=status[0], status_reason=status[1])
    with conn:
        if finished:
            version(conn, job_id)
        if stage:
            conn.execute(CHANGED, (job_id, stage, None, "2026-11-01", "2026-11-02T10:00:00+00:00"))
    assert actions.shown_as(conn, job_id)["status"] == said


ON_THE_TRACKER = (
    "INSERT INTO tracker (job_id, stage, applied_on, changed_on) SELECT id, 'applied', '2026-11-01', 'x' FROM jobs"
)


@pytest.mark.parametrize(
    ("link", "change", "said"),
    [
        ("https://initech.example/42", "", "It is open"),
        ("https://initech.example/42", "UPDATE jobs SET not_interested = 1", "It is marked Not interested"),
        ("https://initech.example/42", ON_THE_TRACKER, "It is on the Tracker in Applied"),
        ("https://initech.example/42", "UPDATE jobs SET status = 'closed'", "It is closed"),
        ("https://www.linkedin.com/jobs/view/1", "", f"It is open. {actions.NEEDS_TEXT}"),  # the status, then the hint
    ],
)
def test_already_saved_says_where_the_job_is_now(data_dir, conn, link, change, said):
    with closing(Fetcher(httpx.MockTransport(FakeWeb({})))) as fetcher:
        assert actions.add_job(data_dir, fetcher, link, "Initech", "ML Engineer")[0].startswith("Added: ")
        with conn:
            conn.execute(change or "SELECT 1")
        message = actions.add_job(data_dir, fetcher, link, "Initech", "ML Engineer")[0]
    assert message == f"Already saved: Initech, ML Engineer. {said}"


def test_a_link_already_saved_skips_the_list_and_says_already_saved(client, conn):
    saved(conn, "ML Engineer", apply_url="https://initech.example/42")
    saved(conn, "ML Engineer")  # not shown: the link says which job it is
    text = post(client, "/add/job", link="https://initech.example/42", company="Initech", title="ML Engineer").text
    assert "Already saved: Initech, ML Engineer. It is open" in text and not re.findall(SHOWN, text)


def test_a_link_one_of_a_jobs_listings_gave_is_already_saved_and_shows_no_look_alikes(data_dir, conn):
    kept = "https://initech.example/careers/ml"  # a list's link, kept on its entry when the job took the board's
    job_id = saved(conn, "ML Engineer", sources=("simplify:Summer2027-Internships",))
    with conn:
        conn.execute("UPDATE job_sources SET url = ?", (kept,))
    assert actions.look_alikes(conn, kept, "Initech", "ML Engineer") == ([], 0)
    with closing(Fetcher(httpx.MockTransport(FakeWeb({})))) as fetcher:
        said = actions.add_job(data_dir, fetcher, kept, "Initech", "ML Engineer")
    assert said == ("Already saved: Initech, ML Engineer. It is open", job_id)
    assert one(conn, "SELECT count(*) FROM jobs") == (1,)


def test_opening_a_look_alike_is_it_s_this_one_and_writes_nothing(client, conn):
    job_id = saved(conn, "ML Engineer")
    before = everything(conn)
    text = post(client, "/add/job", link=INDEED, company="Initech", title="ML Engineer").text
    assert f'<a href="/jobs/{job_id}">Initech, ML Engineer</a>' in text
    assert client.get(f"/jobs/{job_id}").status_code == 200
    assert everything(conn) == before


def test_a_saved_and_a_typed_company_are_shown_as_text(client, conn):
    saved(conn, "ML Engineer", company="<b>Initech</b>")
    text = post(client, "/add/job", link=INDEED, company="<b>Initech</b>", title="ML Engineer").text
    assert "&lt;b&gt;Initech&lt;/b&gt;, ML Engineer</a>" in text and 'value="&lt;b&gt;Initech&lt;/b&gt;"' in text
    assert "<b>Initech" not in text


def test_none_of_these_adds_it_as_new_as_add_job_always_did_and_twice_finds_it_saved(client, conn):
    saved(conn, "ML Engineer")
    form = {"link": INDEED, "company": "Initech", "title": "ML Engineer"}
    shown = post(client, "/add/job", **form).text
    seen = re.search(SEEN, shown)[1]
    assert ">None of these: add it as new</button>" in shown
    assert "Added: Initech, ML Engineer" in post(client, "/add/job", **form, seen=seen).text
    again = post(client, "/add/job", **form, seen=seen).text  # pressed twice: as a double click on Add job today
    assert "Already saved: Initech, ML Engineer. It is open" in again
    assert one(conn, "SELECT count(*) FROM jobs") == (2,)


@pytest.mark.parametrize(
    "changed",
    [{"link": "https://www.indeed.com/viewjob?jk=2"}, {"company": "INITECH"}, {"title": "Senior ML Engineer"},
     {"seen": "1"}],  # the mark the list carried before
)  # fmt: skip
def test_none_of_these_after_an_edit_shows_the_look_alikes_again_and_adds_nothing(client, conn, changed):
    saved(conn, "ML Engineer")
    form = {"link": INDEED, "company": "Initech", "title": "ML Engineer"}
    form["seen"] = re.search(SEEN, post(client, "/add/job", **form).text)[1]
    before = everything(conn)
    text = post(client, "/add/job", **form | changed).text
    assert re.search(SHOWN, text) and ">None of these: add it as new</button>" in text
    assert everything(conn) == before


def test_none_of_these_beside_a_same_name_job_with_no_places_still_joins_it_as_add_job_does_today(client, conn):
    saved(conn, "ML Engineer", places="[]")
    form = {"link": INDEED, "company": "Initech", "title": "ML Engineer"}
    text = post(client, "/add/job", **form, seen=re.search(SEEN, post(client, "/add/job", **form).text)[1]).text
    assert "Already saved: Initech, ML Engineer. It is open" in text
    assert one(conn, "SELECT count(*) FROM jobs") == (1,)
