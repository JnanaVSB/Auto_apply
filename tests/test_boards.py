"""Greenhouse, Lever and Ashby replies, as small made-up samples in each API's real shape (fake companies)."""

from urllib.parse import urlsplit

import pytest
from helpers import ashby_job, lever_job

from app import jobs as rules
from app.fetch import COLLECT_HOSTS
from app.sources import Pay, SourceError, ashby, greenhouse, lever, posting_of
from app.sources.boards import BOARDS


def greenhouse_job(**changes):
    job = {
        "id": 123,
        "title": "Research Scientist, RL",
        "company_name": "Acme",
        "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/123",
        "location": {"name": "San Francisco, CA | New York, NY"},
        "offices": [{"location": "San Francisco, California, United States"}, {"location": None}],
        "metadata": [{"name": "Team", "value": ["Research"]}, {"name": "Location Type", "value": "On-Site"}],
        "content": "&lt;p&gt;Train &amp;amp; evaluate agents.&lt;/p&gt;&lt;script&gt;alert(1)&lt;/script&gt;",
        "first_published": "2026-10-19T11:17:24-04:00",
    }
    return job | changes


def test_api_addresses():
    assert greenhouse.api_url("acme") == "https://boards-api.greenhouse.io/v1/boards/acme/jobs?content=true"
    assert lever.api_url("globex") == "https://api.lever.co/v0/postings/globex?mode=json"
    assert ashby.api_url("initech") == "https://api.ashbyhq.com/posting-api/job-board/initech?includeCompensation=true"


def test_greenhouse_job():
    jobs, skipped = greenhouse.parse({"jobs": [greenhouse_job()]}, "acme")
    job = jobs[0]
    assert (skipped, job.source, job.source_job_id, job.company) == (0, "greenhouse:acme", "123", "Acme")
    assert job.locations == ["San Francisco, CA", "New York, NY"]
    assert job.place_checks == [
        ("San Francisco, CA", None),
        ("New York, NY", None),
        ("San Francisco, California, United States", None),
    ]
    assert (job.remote, job.date_posted, job.salary) == ("on-site", "2026-10-19", None)
    assert job.description == "Train & evaluate agents."  # the HTML arrives escaped; the script is dropped


def test_lever_job():
    job = lever.parse([lever_job()], "globex")[0][0]
    assert (job.source, job.source_job_id, job.company, job.title) == (
        "lever:globex",
        "0a1b-2c3d",
        "globex",
        "Machine Learning Intern",
    )
    assert (job.locations, job.place_checks, job.remote, job.level) == (
        ["Austin, TX", "Remote"],
        [("Austin, TX", "US"), ("Remote", None)],
        "hybrid",
        "intern",
    )
    assert job.description == (
        "About Globex\n\nWhat you'll do\n\n- Build models\n\n- Ship them\n\nEqual opportunity employer."
    )
    assert (job.salary, job.date_posted) == ("USD 50,000–60,000 per year", "2026-10-20")


def test_ashby_job():
    job = ashby.parse({"jobs": [ashby_job()]}, "initech")[0][0]
    assert (job.source, job.company, job.locations, job.place_checks) == (
        "ashby:initech",
        "initech",
        ["Seattle", "London"],
        [("Seattle", "United States"), ("London", "UK")],
    )
    assert (job.remote, job.level, job.description) == ("on-site", None, "Build LLM tools.")
    assert (job.salary, job.date_posted) == ("$150K - $200K", "2026-07-30")


def test_ashby_unlisted_jobs_are_left_out_and_is_remote_is_used():
    jobs, skipped = ashby.parse(
        {"jobs": [ashby_job(isListed=False), ashby_job(id="2", workplaceType=None, isRemote=True)]}, "initech"
    )
    assert ([job.source_job_id for job in jobs], skipped) == (["2"], 0)
    assert jobs[0].remote == "remote"


@pytest.mark.parametrize(
    ("module", "wrap", "make"),
    [
        (greenhouse, lambda jobs: {"jobs": jobs}, greenhouse_job),
        (lever, lambda jobs: jobs, lever_job),
        (ashby, lambda jobs: {"jobs": jobs}, ashby_job),
    ],
)
def test_broken_entries_are_skipped_and_counted(module, wrap, make):
    good = make()
    broken = [{key: value for key, value in good.items() if key not in ("title", "text")}, make(id=None), "junk"]
    jobs, skipped = module.parse(wrap([good, *broken]), "acme")
    assert (len(jobs), skipped) == (1, 3)


@pytest.mark.parametrize("module", [greenhouse, lever, ashby])
def test_wrong_shape_fails_the_board(module):
    for data in (None, "<html>", {"ok": False}, [[]] if module is not lever else {"jobs": []}):
        with pytest.raises(SourceError, match="unexpected format"):
            module.parse(data, "acme")


@pytest.mark.parametrize(("module", "empty"), [(greenhouse, {"jobs": []}), (lever, []), (ashby, {"jobs": []})])
def test_empty_board_means_no_openings(module, empty):
    assert module.parse(empty, "acme") == ([], 0)


def test_optional_fields_in_odd_shapes_do_not_lose_the_job():
    odd = {"offices": "Remote", "metadata": None, "content": None, "first_published": "yesterday", "location": {}}
    job = greenhouse.parse({"jobs": [greenhouse_job(**odd)]}, "acme")[0][0]
    assert (job.locations, job.place_checks, job.remote, job.description, job.date_posted) == ([], [], None, None, None)
    job = lever.parse([lever_job(salaryRange={"min": "lots"}, lists=None, country=None, createdAt=None)], "globex")[0][
        0
    ]
    assert (job.salary, job.place_checks, job.date_posted) == (None, [("Austin, TX", None), ("Remote", None)], None)


@pytest.mark.parametrize("office", ["New York, NY", "San Francisco, California", "New York", "Hybrid"])
def test_greenhouse_us_job_with_short_office_text_is_us(office):
    job = greenhouse_job(location={"name": "New York, NY"}, offices=[{"location": office}])
    assert rules.us_location(greenhouse.parse({"jobs": [job]}, "acme")[0][0]) == "yes"


def test_ashby_us_job_with_a_foreign_second_office_is_us():
    london = {"location": "London", "address": {"postalAddress": {"addressCountry": "United Kingdom"}}}
    job = ashby_job(location="New York", address=None, secondaryLocations=[london])
    assert rules.us_location(ashby.parse({"jobs": [job]}, "initech")[0][0]) == "yes"


@pytest.mark.parametrize(
    ("module", "data"),
    [
        (greenhouse, {"jobs": [{"id": 1}, {"id": 2}]}),
        (lever, [{"id": "a"}, {"id": "b"}]),
        (ashby, {"jobs": [{"id": "a"}, {"id": "b"}]}),
    ],
)
def test_a_board_with_only_unreadable_entries_fails_instead_of_looking_empty(module, data):
    with pytest.raises(SourceError, match="none of its 2 entries could be read"):
        module.parse(data, "acme")


def test_the_company_greenhouse_reports_is_never_the_boards_own_name():
    jobs, _ = greenhouse.parse({"jobs": [greenhouse_job(company_name=None), greenhouse_job(id=2)]}, "acme")
    assert greenhouse.reported_company(jobs, "acme") == "Acme"  # the second job names it
    assert greenhouse.reported_company(jobs[:1], "acme") is None


@pytest.mark.parametrize("kind", BOARDS)
def test_every_board_kind_is_connected(kind):
    """Its standard job link is recognised as that kind, its page is that link's board, and its API may be read."""
    reader = BOARDS[kind]
    link = reader.JOB_LINK.format("acme", "123")
    assert posting_of(link) == (kind, "acme", "123")
    assert link.startswith(reader.BOARD_PAGE.format("acme") + "/")
    assert urlsplit(reader.api_url("acme")).hostname in COLLECT_HOSTS


def test_lever_pay_is_kept_as_its_fields_state_it():
    assert lever.parse([lever_job()], "globex")[0][0].pay == Pay(50000.0, 60000.0, "USD", "year")


@pytest.mark.parametrize(
    ("interval", "low", "period"),
    [("per-year-salary", 50000, "year"), ("per-month-salary", 5000, "month"), ("per-week-salary", 1000, "week"),
     ("per-day-wage", 300, "day"), ("per-hour-wage", 40, "hour")],
)  # fmt: skip
def test_each_lever_interval_names_its_period(interval, low, period):
    pay = {"min": low, "max": low, "currency": "USD", "interval": interval}
    assert lever.parse([lever_job(salaryRange=pay)], "globex")[0][0].pay == Pay(float(low), float(low), "USD", period)


@pytest.mark.parametrize("interval", ["per-semester", "", None, ["per-year-salary"], "PER-YEAR-SALARY"])
def test_another_lever_interval_gives_no_figure_and_keeps_the_job_and_its_line(interval):
    pay = {"min": 50000, "max": 60000, "currency": "USD", "interval": interval}
    job = lever.parse([lever_job(salaryRange=pay)], "globex")[0][0]
    assert job.pay is None and job.salary.startswith("USD 50,000–60,000")


SALARY = {"compensationType": "Salary", "interval": "1 YEAR", "currencyCode": "USD", "minValue": 150000,
          "maxValue": 200000}  # fmt: skip
EQUITY = {"compensationType": "EquityPercentage", "interval": "NONE", "currencyCode": None, "minValue": 0.1,
          "maxValue": 0.5}  # fmt: skip


def ashby_pay(parts):
    pay = {"scrapeableCompensationSalarySummary": "$150K - $200K", "summaryComponents": parts}
    return ashby.parse({"jobs": [ashby_job(compensation=pay)]}, "initech")[0][0]


def test_ashby_pay_is_its_one_salary_part_and_its_line_stays():
    job = ashby_pay([EQUITY, SALARY])
    assert (job.pay, job.salary) == (Pay(150000.0, 200000.0, "USD", "year"), "$150K - $200K")


def test_ashby_pay_by_the_hour():
    hourly = SALARY | {"interval": "1 HOUR", "minValue": 40, "maxValue": 50}
    assert ashby_pay([hourly]).pay == Pay(40.0, 50.0, "USD", "hour")


@pytest.mark.parametrize(
    "parts",
    [[], [EQUITY], [SALARY, SALARY | {"currencyCode": "EUR"}], [SALARY, SALARY], [SALARY | {"currencyCode": None}],
     [SALARY | {"interval": "NONE"}], [SALARY | {"interval": 1}], [SALARY | {"minValue": None}], None, "x",
     {"a": 1}, ["x"]],
)  # fmt: skip
def test_ashby_with_no_single_clear_salary_gives_no_figure_and_keeps_the_job(parts):
    assert ashby_pay(parts).pay is None


def test_ashby_with_no_summary_parts_gives_no_figure():
    assert ashby.parse({"jobs": [ashby_job()]}, "initech")[0][0].pay is None
