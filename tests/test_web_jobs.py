"""The jobs list: filters, sorting, paging and safe display, on a throwaway database with made-up jobs."""

import html
import time
from contextlib import closing
from dataclasses import replace
from urllib.parse import urlencode

import pytest
import sqlcipher3
from helpers import add_job, csrf, log_in

from app import db, jobs
from app.config import RoleSettings
from app.sources import greenhouse
from app.web import queries


@pytest.fixture
def four(conn):
    """Four jobs that differ in every filter."""
    with conn:
        add_job(conn, "Alpha", remote="remote", sponsorship="offers", role_category="AI/ML/Data",
                terms='["Summer 2027"]', date_posted="2026-10-10")  # fmt: skip
        add_job(conn, "Beta", ["lever:globex"], company="Initech", level="new grad", us_location="unclear",
                check_location=1, remote="hybrid", date_posted="2026-09-01", added_by_you=1)  # fmt: skip
        add_job(conn, "Gamma", ["simplify:Summer2027-Internships"], company="Globex", level="senior",
                us_location="no", remote="on-site", status="no longer available",
                status_reason="removed from its board")  # fmt: skip
        add_job(conn, "Delta", ["manual"], not_interested=1, date_posted="2026-10-05")


@pytest.fixture
def on_a_feed(conn):
    with conn:
        add_job(conn, "Open", ["feed:remoteok"])
        add_job(conn, "Gone", ["feed:remoteok"], status="no longer available", status_reason="no longer in the feed")
        add_job(conn, "Off", ["feed:remoteok"], status="no longer available", status_reason="feed turned off")
        add_job(conn, "Elsewhere", ["lever:globex"])


@pytest.mark.parametrize(
    ("address", "expected"),
    [
        ("f=1&source=feed", {"Open", "Gone", "Off"}),
        ("f=1&source=feed:remoteok", {"Open", "Gone", "Off"}),
        ("f=1&reason=no+longer+in+the+feed", {"Gone"}),
        ("f=1&reason=feed+turned+off", {"Off"}),
    ],
)
def test_jobs_on_feeds_can_be_found_by_source_and_reason(conn, on_a_feed, address, expected):
    assert set(titles(conn, address)) == expected


def test_a_made_up_feed_in_the_address_is_ignored_and_never_shown_as_html(client, conn, on_a_feed):
    log_in(client)
    text = client.get("/", params={"f": "1", "source": "feed:<script>alert(1)</script>"}).text
    assert "<script>alert(1)" not in text
    assert "Elsewhere" in text  # the filter was dropped, not matched


def test_the_source_list_offers_job_feeds_and_the_reasons_list_both_reasons(client):
    log_in(client)
    text = client.get("/").text
    assert '<option value="feed">Job feeds</option>' in text
    assert "no longer in the feed" in text and "feed turned off" in text


def titles(conn, address=""):
    return [job["title"] for job in queries.list_jobs(conn, queries.Filters.from_address(address)).jobs]


def test_first_view_shows_open_jobs_and_counts_the_others(conn, four):
    page = queries.list_jobs(conn, queries.Filters())
    assert ([job["title"] for job in page.jobs], page.total, page.other_statuses) == (["Alpha", "Beta"], 2, 1)


@pytest.mark.parametrize(
    ("address", "expected"),
    [
        ("f=1", ["Alpha", "Beta", "Gamma"]),  # every status; no date posted goes last
        ("f=1&level=senior", ["Gamma"]),
        ("f=1&level=intern&level=new+grad", ["Alpha", "Beta"]),
        ("f=1&us=no", ["Gamma"]),
        ("f=1&check=1", ["Beta"]),
        ("f=1&remote=hybrid", ["Beta"]),
        ("f=1&sponsorship=offers", ["Alpha"]),
        ("f=1&status=no+longer+available&reason=removed+from+its+board", ["Gamma"]),
        ("f=1&posted_from=2026-10-01", ["Alpha"]),
        ("f=1&posted_to=2026-09-30", ["Beta"]),
        ("f=1&category=AI%2FML%2FData", ["Alpha"]),
        ("f=1&term=Summer+2027", ["Alpha"]),
        ("f=1&added=1", ["Beta"]),
        ("f=1&hidden=only", ["Delta"]),
        ("f=1&hidden=show", ["Alpha", "Delta", "Beta", "Gamma"]),
        ("f=1&source=greenhouse", ["Alpha"]),
        ("f=1&source=lever:globex", ["Beta"]),
        ("f=1&source=simplify", ["Gamma"]),
        ("f=1&source=manual&hidden=show", ["Delta"]),
        ("f=1&source=lever&board=greenhouse:acme", ["Alpha"]),  # a typed board wins over the source list
        ("f=1&q=GLOB", ["Gamma"]),  # company, capital letters ignored
        ("f=1&level=intern&remote=remote&us=yes", ["Alpha"]),
    ],
)
def test_each_filter(conn, four, address, expected):
    assert titles(conn, address) == expected


def test_every_sort_and_not_interested_choice_has_its_rule_and_words():
    for name, rules, words in [("sort", queries.SORTS, queries.SORT_LABELS),
                               ("hidden", queries.HIDDEN, queries.HIDDEN_LABELS)]:  # fmt: skip
        assert set(queries.OPTIONS[name]) == rules.keys() == words.keys(), name


def test_values_the_dashboard_does_not_know_are_ignored():
    odd = "f=1&level=wizard&posted_from=yesterday&sort=random&page=-3&source=evil.example&hidden=x&status=gone"
    assert queries.Filters.from_address(odd) == queries.Filters(status=())
    assert queries.Filters.from_address("page=²").page == 1  # "²" counts as a digit for Python's isdigit()
    assert queries.Filters.from_address("&".join(["level=intern"] * 300)) == queries.Filters()  # absurd address


@pytest.mark.parametrize(
    ("address", "expected"),
    [
        ("", []),
        ("f=1&status=open&page=3", []),  # the first view, on another page
        ("f=1", ["any status"]),  # no Status box ticked: closed jobs are shown too
        ("f=1&status=open&scoring=low&scoring=quick&sort=score",
         ["low score", "low score (quick check)", "Sort: highest score"]),
        ("q=robot&source=simplify%3Asummer2027&level=intern&us=unclear&check=1&remote=remote&sponsorship=offers&f=1"
         "&status=closed&scoring=ready&odd=1&score_from=50&score_to=90&posted_from=2026-10-01&added=1&hidden=show"
         "&sort=title",
         ['"robot"', "Simplify summer2027", "intern", "unclear", 'only "please check location"', "remote", "offers",
          "closed", "ready for preparation", 'only "score looks odd"', "score from 50", "score to 90",
          "posted from 2026-10-01", "added by you only", "Not interested: shown too", "Sort: title A-Z"]),
        ("source=greenhouse", ["Greenhouse"]),
        ("board=greenhouse:acme", ["greenhouse:acme"]),
        ("source=simplify", ["Simplify lists"]),
        ("source=manual", ["Added by link"]),
        ("source=feed", ["Job feeds"]),
        ("source=feed:remoteok", ["Remote OK"]),
        ("board=feed:remoteok", ["Remote OK"]),
    ],
)  # fmt: skip
def test_the_filters_in_use_in_the_forms_own_words(address, expected):
    assert queries.Filters.from_address(address).active() == expected


@pytest.mark.parametrize(
    ("words", "expected"),
    [("%", ["100% remote"]), ("o'brien", ["O'Brien's ML team"]), ("ingénieur", ["Ingénieur IA"]),
     ("_", []), ("' OR 1=1 --", []), ("<b>", ["<b>Bold</b> & co"])],
)  # fmt: skip
def test_search_treats_every_character_as_text(conn, words, expected):
    with conn:
        for title in ("100% remote", "O'Brien's ML team", "Ingénieur IA", "<b>Bold</b> & co"):
            add_job(conn, title)
    assert titles(conn, urlencode({"q": words})) == expected
    assert conn.execute("SELECT count(*) FROM jobs").fetchone()[0] == 4  # nothing typed reaches the database as SQL


@pytest.mark.parametrize(
    ("sort", "expected"),
    [("posted", ["b", "C", "a"]), ("found", ["C", "a", "b"]), ("company", ["b", "C", "a"]), ("title", ["a", "b", "C"])],
)
def test_sorting(conn, sort, expected):
    with conn:
        add_job(conn, "a", company="Zeta", first_seen="2026-10-02")
        add_job(conn, "b", company="alpha", first_seen="2026-10-01", date_posted="2026-10-05")
        add_job(conn, "C", company="Mid", first_seen="2026-10-03", date_posted="2026-09-05")
    assert titles(conn, f"sort={sort}") == expected


def test_pages_of_50_and_a_page_past_the_end_shows_the_last(conn):
    with conn:
        for number in range(120):
            add_job(conn, f"Job {number:03}")
    page = queries.list_jobs(conn, queries.Filters.from_address("sort=title&page=99"))
    assert (page.number, page.pages, page.first, len(page.jobs), page.jobs[0]["title"]) == (3, 3, 101, 20, "Job 100")


def test_a_view_survives_its_own_address():
    view = queries.Filters(q="ml", source="greenhouse:acme", level=("intern", "mid"), check=True, status=(), page=2)
    assert queries.Filters.from_address(view.address().removeprefix("/?")) == view
    assert queries.Filters.from_address(view.address(page=3).removeprefix("/?")) == replace(view, page=3)


@pytest.mark.parametrize("hidden", ["hide", "show"])
def test_the_list_reads_only_the_speed_index(conn, hidden):
    view = queries.Filters(q="x", source="greenhouse", level=("intern",), us=("yes",), check=True, remote=("remote",),
                           posted_from="2026-01-01", category="c", term="t", sponsorship=("offers",), reason="r",
                           added=True, hidden=hidden)  # fmt: skip
    where, values = queries._where(view)
    sql = f"EXPLAIN QUERY PLAN SELECT {queries.LIST_COLUMNS} FROM jobs WHERE {where}"  # noqa: S608 (fixed rules)
    plan = str(conn.execute(sql, values).fetchall())
    assert "COVERING INDEX jobs_list" in plan and "PRIMARY KEY" not in plan  # never a lookup in the jobs table


def test_the_page_shows_job_text_as_plain_text(client, conn, four):
    with conn:
        add_job(conn, "<script>alert('job')</script>", company='Evil "Co" <img src=x onerror=alert(1)>')
    log_in(client)
    text = client.get("/").text
    assert "&lt;script&gt;alert(&#39;job&#39;)&lt;/script&gt;" in text and "<script>alert" not in text
    assert "&lt;img src=x onerror=alert(1)&gt;" in text
    assert "Showing 1–3 of 3 jobs." in text and "+1 with another status" in text
    assert "<option selected>AI/ML/Data</option>" not in text and "<option>AI/ML/Data</option>" in text
    assert "Simplify Summer2027-Internships" not in text  # no Simplify list was ever read in this database


def test_pages_keep_working_while_a_collection_saves(client, conn, data_dir):
    with conn:
        for number in range(3000):
            add_job(conn, f"Job {number}")
    log_in(client)
    with closing(db.connect(data_dir)) as saving:  # a collection in the middle of saving a big list
        saving.execute("PRAGMA cache_size = 10")  # a tiny memory cache, so the save spills to disk at once
        saving.execute("BEGIN IMMEDIATE")
        saving.execute("UPDATE jobs SET last_seen = 'now'")
        started = time.monotonic()
        assert "3,000 jobs" in client.get("/").text  # the list still loads, at once
        assert client.get("/jobs/3000").status_code == 200
        assert time.monotonic() - started < 1
        started = time.monotonic()
        response = client.post("/jobs/1/not-interested", data={"value": "1", "csrf_token": csrf(client)})
        assert (response.status_code, "The database is busy" in response.text) == (503, True)  # changes wait
        assert time.monotonic() - started < 3
        saving.rollback()


def test_a_busy_database_says_try_again(client, monkeypatch):
    def locked(*args):
        raise sqlcipher3.OperationalError("database is locked")

    log_in(client)
    monkeypatch.setattr(queries, "list_jobs", locked)
    response = client.get("/")
    assert (response.status_code, "The database is busy" in response.text) == (503, True)


def pay(**values):
    return {
        "salary": None,
        "salary_min": None,
        "salary_max": None,
        "salary_currency": None,
        "salary_period": None,
    } | values


@pytest.mark.parametrize(
    ("job", "words"),
    [
        (pay(salary_min=45.0, salary_max=45.0, salary_currency="USD", salary_period="hour"), "$45 an hour"),
        (pay(salary_min=30.0, salary_max=36.5, salary_currency="USD", salary_period="hour"), "$30.00–36.50 an hour"),
        (pay(salary_min=59999.5, salary_max=60000.0, salary_currency="USD", salary_period="year"),
         "$59,999.50–60,000.00 a year"),  # cents on one end: both show them
        (pay(salary_min=45.0, salary_max=45.004, salary_currency="USD", salary_period="hour"), "$45 an hour"),
        (pay(salary_min=59999.999, salary_max=60000.0, salary_currency="USD", salary_period="year"),
         "$60,000 a year"),  # equal once rounded: one figure
        (pay(salary_min=60000.0, salary_max=70000.0, salary_currency="EUR", salary_period="year"),
         "EUR 60,000–70,000 a year"),
        (pay(salary_min=5000.0, salary_max=6000.0, salary_currency="USD", salary_period="month",
             salary="USD 5,000–6,000 per month salary"), "$5,000–6,000 a month"),  # the figures win over the line
        (pay(salary="$150K - $200K"), "$150K - $200K"),  # only a line: shown as the source wrote it
        (pay(), queries.NO_SALARY),
    ],
)  # fmt: skip
def test_pay_is_said_in_its_own_words(job, words):
    assert queries.pay_words(job) == words


@pytest.fixture
def paid(conn):
    """Jobs paid every way: by the year in dollars, by the hour, in euros, only a line, and none."""
    with conn:
        add_job(conn, "Low", salary_min=90000.0, salary_max=100000.0, salary_currency="USD", salary_period="year",
                salary_yearly=90000.0)  # fmt: skip
        add_job(conn, "High", salary_min=150000.0, salary_max=200000.0, salary_currency="USD", salary_period="year",
                salary_yearly=150000.0)  # fmt: skip
        add_job(conn, "Hourly", salary_min=45.0, salary_max=50.0, salary_currency="USD", salary_period="hour")
        add_job(conn, "Euros", salary_min=60000.0, salary_max=70000.0, salary_currency="EUR", salary_period="year")
        add_job(conn, "Line", salary="$150K - $200K")
        add_job(conn, "None")


def test_sorting_by_salary_puts_the_highest_yearly_dollars_first_and_no_salary_last(conn, paid):
    assert titles(conn, "sort=salary") == ["High", "Low", "Euros", "Hourly", "Line", "None"]


@pytest.mark.parametrize(
    ("address", "expected"),
    [
        ("salary=1", {"Low", "High", "Hourly", "Euros", "Line"}),
        ("salary_from=100000", {"High"}),
        ("salary_from=90000", {"Low", "High"}),
        ("salary_from=abc", {"Low", "High", "Hourly", "Euros", "Line", "None"}),  # not a number: ignored
        ("salary_from=1e9", {"Low", "High", "Hourly", "Euros", "Line", "None"}),
        ("salary_from=0", {"Low", "High", "Hourly", "Euros", "Line", "None"}),  # 0 is no minimum
        ("salary_from=0000", {"Low", "High", "Hourly", "Euros", "Line", "None"}),
        ("salary_from=", {"Low", "High", "Hourly", "Euros", "Line", "None"}),
        ("salary_from=-5", {"Low", "High", "Hourly", "Euros", "Line", "None"}),
        ("salary_from=1234567890", {"Low", "High", "Hourly", "Euros", "Line", "None"}),  # 10 digits: ignored
        ("salary_from=+90000+", {"Low", "High"}),  # spaces around it are dropped
        ("salary_from=90+000", {"Low", "High", "Hourly", "Euros", "Line", "None"}),
        ("salary_from=85500", {"High", "Low"}),  # not a whole thousand: accepted
    ],
)
def test_the_salary_filters(conn, paid, address, expected):
    assert set(titles(conn, address)) == expected


def test_jobs_with_greenhouse_pay_boxes_sort_and_filter_as_any_other(conn):
    boxes = {"Yearly": ("Annual Pay Range", "$165,000", "$210,000 USD"), "Hourly": ("Hourly Pay", "$45", "$50 USD"),
             "Words": ("Daily Pay", "$400", "$500 USD"), "None": None}  # fmt: skip
    entries = []
    for number, (name, box) in enumerate(boxes.items()):
        content = box and (
            '<div class="content-pay-transparency"><div class="pay-input"><div class="title">{}</div>'
            '<div class="pay-range"><span>{}</span><span>&mdash;</span><span>{}</span></div></div></div>'
        ).format(*box)
        link = f"https://job-boards.greenhouse.io/acme/jobs/{number}"
        entries.append({"id": number, "title": name, "absolute_url": link, "content": html.escape(content or "")})
    found, _ = greenhouse.parse({"jobs": entries}, "acme")
    roles = jobs.Roles.from_settings(RoleSettings())
    jobs.save(conn, "greenhouse:acme", found, roles, "2026-10-01T00:00:00+00:00", complete=False, chosen=True)
    assert titles(conn, "sort=salary") == ["Yearly", "Hourly", "Words", "None"]
    assert set(titles(conn, "salary=1")) == {"Yearly", "Hourly", "Words"}
    assert titles(conn, "salary_from=100000") == ["Yearly"]


@pytest.mark.parametrize(
    ("line", "shown"),
    [
        ("x" * 80, "x" * 80),  # at the limit: whole
        ("pay " * 30, "pay " * 19 + "pay…"),  # cut after the last word that fits
        ("Pay: " + "x" * 100, "Pay: " + "x" * 74 + "…"),  # no space near the limit: cut at it, not after "Pay:"
    ],
)
def test_the_list_cuts_a_long_pay_line_short(conn, line, shown):
    with conn:
        add_job(conn, "Long", salary=line)
    assert queries.list_jobs(conn, queries.Filters()).jobs[0]["pay"] == shown


def test_the_list_shows_a_pay_lines_words_as_plain_text(client, conn):
    with conn:
        add_job(conn, "Tags", salary='<script>"pay"</script>')
    log_in(client)
    text = client.get("/").text
    assert '<script>"pay"' not in text and "&lt;script&gt;&#34;pay&#34;&lt;/script&gt;" in text


def test_the_salary_sort_and_filters_read_only_the_speed_index(conn):
    view = queries.Filters(salary=True, salary_from="50000", sort="salary")
    where, values = queries._where(view)
    sql = f"EXPLAIN QUERY PLAN SELECT {queries.LIST_COLUMNS} FROM jobs WHERE {where} ORDER BY {queries.SORTS['salary']}"  # noqa: S608
    plan = str(conn.execute(sql, values).fetchall())
    assert "COVERING INDEX jobs_list" in plan and "PRIMARY KEY" not in plan


def test_the_salary_filters_survive_the_address_and_are_named():
    view = queries.Filters(salary=True, salary_from="80000", sort="salary")
    assert queries.Filters.from_address(view.address().removeprefix("/?")) == view
    assert view.active() == ["with a salary stated", "salary from $80,000 a year", "Sort: highest salary"]


def test_the_list_shows_each_jobs_pay_and_says_when_none_is_stated(client, conn, paid):
    log_in(client)
    text = client.get("/", params={"sort": "salary"}).text
    assert "<th>Salary</th>" in text
    for shown in ("$150,000–200,000 a year", "$45–50 an hour", "EUR 60,000–70,000 a year", "$150K - $200K",
                  f'<span class="muted">{queries.NO_SALARY}</span>'):  # fmt: skip
        assert shown in text


def test_a_list_sorted_by_salary_says_what_is_put_in_order_and_no_other_sort_does(client, conn, paid):
    log_in(client)
    assert queries.SALARY_SORT in client.get("/", params={"sort": "salary"}).text
    assert queries.SALARY_SORT not in client.get("/", params={"sort": "posted"}).text


def test_the_salary_box_takes_any_whole_amount_and_0_is_no_minimum(client):
    log_in(client)
    text = client.get("/", params={"salary_from": "0"}).text
    assert '<input name="salary_from" type="number" min="0" value="">' in text  # no step: 85,500 is a valid entry


def test_the_sort_sentence_comes_after_the_toolbar_on_its_own_row(client, conn, paid):
    log_in(client)
    text = client.get("/", params={"sort": "salary"}).text
    assert text.index('class="score-these"') < text.index(queries.SALARY_SORT) < text.index('<table class="jobs">')
    assert f'<p class="muted sort-note">{queries.SALARY_SORT}</p>' in text
