"""Greenhouse, Lever and Ashby replies, as small made-up samples in each API's real shape (fake companies)."""

import html
import time
from urllib.parse import urlsplit

import pytest
from helpers import ashby_job, lever_job

from app import jobs as rules
from app.fetch import COLLECT_HOSTS
from app.sources import Pay, SourceError, ashby, cut_short, greenhouse, html_to_text, lever, posting_of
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


def pay_input(title="Annual Pay Range", low="$165,000", high="$210,000 USD"):
    """One pay box as Greenhouse prints it."""
    return (
        '<div class="pay-input"><div class="description"><p>Bonus and equity too, $1 a day.</p></div>'
        f'<div class="title">{title}</div><div class="pay-range"><span>{low}</span>'
        f'<span class="divider">&mdash;</span><span>{high}</span></div></div>'
    )


def boxed(*inputs):
    """The job read from a reply whose text holds these pay boxes in one section."""
    content = f'<p>Train agents.</p><div class="content-pay-transparency">{"".join(inputs)}</div><p>Apply now.</p>'
    jobs, skipped = greenhouse.parse({"jobs": [greenhouse_job(content=html.escape(content))]}, "acme")
    assert (len(jobs), skipped) == (1, 0)  # a box never loses its job
    assert jobs[0].description == html_to_text(content)  # nor changes its text
    return jobs[0]


YEARLY = Pay(165000.0, 210000.0, "USD", "year")


def test_greenhouse_pay_box_gives_the_line_and_the_figures():
    job = boxed(pay_input())
    assert (job.salary, job.pay) == ("Annual Pay Range: $165,000–$210,000 USD", YEARLY)


def test_greenhouse_pay_in_sentences_or_outside_the_box_is_never_read():
    sentence = "<p>Annual Pay Range: $165,000—$210,000 USD</p>"
    section = f'<div class="content-pay-transparency">{sentence}</div>'
    for content in (sentence, section, pay_input() + section + pay_input()):
        job = greenhouse.parse({"jobs": [greenhouse_job(content=html.escape(content))]}, "acme")[0][0]
        assert (job.salary, job.pay) == (None, None)


def test_greenhouse_pay_classes_are_whole_names():
    assert boxed(pay_input().replace('"title"', '"big  title x" id="a"')).pay == YEARLY
    assert boxed(pay_input().replace('"title"', '"subtitle"')).salary == "$165,000–$210,000 USD"
    assert boxed(pay_input().replace('"pay-range"', '"pay-range-note"')).salary is None


@pytest.mark.parametrize(
    ("title", "low", "high", "pay"),
    [("Monthly Salary", "$8,000", "$9,500 USD", Pay(8000.0, 9500.0, "USD", "month")),
     ("Pay per hour", "$25.50", "$40 USD", Pay(25.5, 40.0, "USD", "hour")),
     ("Base Pay ($/hr)", "$25", "$40 USD", Pay(25.0, 40.0, "USD", "hour")),
     ("ANNUALIZED base", "£65,000", "£80,000 GBP", Pay(65000.0, 80000.0, "GBP", "year")),
     ("Salary per year", "165000", "210000 USD", YEARLY)],
)  # fmt: skip
def test_greenhouse_pay_period_comes_from_the_title(title, low, high, pay):
    assert boxed(pay_input(title, low, high)).pay == pay


@pytest.mark.parametrize(
    "title",
    ["Annual or Hourly Pay", "Daily Pay", "Weekly Pay", "Biweekly Pay", "Semi-Monthly Pay", "Bi monthly Pay",
     "Semi-Annual Pay", "semi annual pay", "Quarterly Pay", "Pay per shift", "Pay per course", "Pay twice a month",
     "9 Month Salary Range", "First Year Pay", "9-month Annual Salary", "Day Shift Hourly Pay Range",
     "Summer Intern Salary Range", "One-time Pay", "Term Salary", "KS/MO Salary Range", "Pay, 6 mo",
     "10-mo Salary Range"],
)  # fmt: skip
def test_greenhouse_pay_for_another_span_or_two_periods_is_words_only(title):
    job = boxed(pay_input(title))
    assert (job.salary, job.pay) == (f"{title}: $165,000–$210,000 USD", None)


@pytest.mark.parametrize(
    "title",
    ["Annual Bonus", "Annual Commission", "Annual OTE", "Annual On-Target Earnings", "Annual Total Compensation",
     "Annual Equity", "Annual Stipend", "Annual Target Pay", "Annual Incentive Pay", "Annual Variable Pay",
     "Annual Total Cash", "Annual Pay<br>Bonuses", "Annual OTEs", "Annual RSU Grant", "Stock Compensation Range",
     "Annual Shares"],
)  # fmt: skip
def test_greenhouse_pay_title_naming_another_sum_is_words_only(title):
    job = boxed(pay_input(title))
    assert job.pay is None and job.salary.endswith(": $165,000–$210,000 USD")


@pytest.mark.parametrize(
    "title",
    ["Salary Range", "HR Salary Range", "St. Louis, MO Pay Range", "Remote Base", "Wage", "BI Analyst Compensation",
     "Stockton, CA Salary Range"],
)  # fmt: skip
def test_greenhouse_pay_with_no_period_is_yearly(title):
    assert boxed(pay_input(title)).pay == YEARLY


@pytest.mark.parametrize(
    ("title", "low", "high"),
    [("Range", "$165,000", "$210,000 USD"), ("Salary Range", "$165,000", "$210,000 CAD"),
     ("Salary Range", "$29,999", "$60,000 USD"), ("", "$165,000", "$210,000 USD")],
)  # fmt: skip
def test_greenhouse_pay_with_no_period_needs_a_pay_word_dollars_and_30000(title, low, high):
    job = boxed(pay_input(title, low, high))
    assert job.pay is None and job.salary.endswith(f"{low}–{high}")
    assert boxed(pay_input("Salary Range", "$30,000", "$30,000 USD")).pay == Pay(30000.0, 30000.0, "USD", "year")


@pytest.mark.parametrize(
    ("title", "low", "high"),
    [("Monthly Giving Manager Salary Range", "$70,000", "$90,000 USD"), ("Monthly Salary", "€25,000", "€30,000 EUR"),
     ("Semi\u2013Monthly Pay", "$4,000", "$5,000 USD"), ("Semi\u2011Annual Salary", "$60,000", "$70,000 USD")],
)  # fmt: skip
def test_greenhouse_pay_a_month_too_high_or_a_look_alike_hyphen_is_words_only(title, low, high):
    job = boxed(pay_input(title, low, high))
    assert (job.salary, job.pay) == (f"{title}: {low}–{high}", None)  # the words shown stay the posting's own


def test_greenhouse_pay_a_lower_month_and_an_em_dash_are_still_read():
    assert boxed(pay_input("Monthly Salary", "$29,000", "$29,999 USD")).pay == Pay(29000.0, 29999.0, "USD", "month")
    assert boxed(pay_input("Seattle\u2014Annual Pay Range")).pay == YEARLY


@pytest.mark.parametrize(
    ("low", "high"),
    [("$210,000", "$165,000 USD"), ("$165,000", ""), ("$0", "$210,000 USD"), ("$165,000", "$99,999,999,999 USD"),
     ("$165,000", "$210,000"), ("$165,000 CAD", "$210,000 USD"), ("$165k", "$210k USD"), ("60.000", "80.000 EUR"),
     ("$16,5000", "$210,000 USD"), ("$165,000", "$180,000—$210,000 USD"), ("$165,000", "$210,000 usd"),
     ("$165,000", "$210,000 USDC"), ("\u0661\u0666\u0665,000", "$210,000 USD"), ("£165,000", "£210,000 USD"),
     ("$165,000", "€210,000 USD"), ("$165,000", "$210,000 GBP")],
)  # fmt: skip
def test_greenhouse_pay_with_odd_amounts_or_currency_is_words_only(low, high):
    job = boxed(pay_input(low=low, high=high))
    assert job.pay is None and job.salary.startswith("Annual Pay Range: ")


def test_greenhouse_pay_boxes_that_agree_give_one_figure_and_each_line_once():
    job = boxed(pay_input("NYC Annual Pay"), pay_input("SF Salary Range"), pay_input("NYC Annual Pay"))
    assert job.salary == "NYC Annual Pay: $165,000–$210,000 USD; SF Salary Range: $165,000–$210,000 USD"
    assert job.pay == YEARLY


@pytest.mark.parametrize(
    "other",
    [pay_input(low="$150,000"), pay_input(high="$210,000 CAD"), pay_input("Annual Bonus"), pay_input("Range"),
     pay_input("Monthly Pay"), pay_input(low="", high="")],
)  # fmt: skip
def test_greenhouse_pay_boxes_that_differ_or_one_in_doubt_give_no_figure(other):
    for job in (boxed(pay_input(), other), boxed(other, pay_input())):
        assert job.pay is None and "Annual Pay Range: $165,000–$210,000 USD" in job.salary


def test_greenhouse_pay_line_is_tidy_and_at_most_300_characters():
    assert boxed(pay_input("  Annual\x07\u202e&nbsp;Pay\n Range: ")).salary == "Annual Pay Range: $165,000–$210,000 USD"
    assert boxed(pay_input(low="", high="Competitive")).salary is None
    line = boxed(*(pay_input(f"Office {number} Annual Pay") for number in range(50))).salary
    assert 280 < len(line) <= 300 and line.endswith("…")
    assert line[:-1] + " " in "".join(f"Office {n} Annual Pay: $165,000–$210,000 USD; " for n in range(50))
    unbroken = boxed(pay_input("A " + "b" * 400)).salary  # no space near the limit: cut there, not at the first one
    assert len(unbroken) == 300 and unbroken.endswith("b…")


def test_a_long_text_is_cut_at_a_space_near_the_limit_else_at_it():
    assert cut_short("abcde", 5, 2) == "abcde"
    assert cut_short("abc defgh", 6, 3) == "abc…"  # a space exactly `slack` short of the limit counts
    assert cut_short("ab cdefgh", 6, 3) == "ab cd…"  # one further back does not


TITLE, RANGE = '<div class="title">Annual Pay</div>', '<div class="pay-range">$165,000—$210,000 USD</div>'
OPEN = '<div class="pay-input">'


@pytest.mark.parametrize(
    "broken",
    [f"{OPEN}{TITLE}</div>{OPEN}{RANGE}</div>",  # one box's title, the next one's range
     f"{OPEN}{TITLE}{OPEN}{RANGE}</div>",  # the same, the first box never closed
     f"{OPEN}{TITLE}</div></div></div>{RANGE}",  # stray end tags, then a range outside
     f"{OPEN}{TITLE}{TITLE}{RANGE}</div>",
     f"{OPEN}{TITLE}{RANGE}{RANGE}</div>",
     f"{OPEN}{TITLE[:-6]}{RANGE}</div>",  # the title never closed
     f'{OPEN}<div class="description">{TITLE}</div>{RANGE}</div>',
     f"{OPEN}{TITLE}</div>", f"{OPEN}{RANGE}</div>", OPEN, "</div></div>", "<div", ""],
)  # fmt: skip
def test_greenhouse_broken_pay_boxes_never_pair_and_keep_the_job(broken):
    job = boxed(broken)
    assert job.pay is None and "Annual" not in (job.salary or "")


@pytest.mark.parametrize("unclosed", [f"{OPEN}{TITLE}{RANGE[:-6]}", f"{OPEN}{TITLE}{RANGE[:-6]}</div>"])
def test_greenhouse_pay_range_never_closed_gives_no_figure(unclosed):
    assert boxed(unclosed).pay is None
    assert boxed(unclosed, pay_input()).pay is None


@pytest.mark.parametrize("left_open", ['<span class="pay-range">$1—$2 USD', '<span class="title">Weekly Pay'])
def test_greenhouse_pay_part_left_open_in_a_closed_box_gives_no_figure(left_open):
    assert boxed(f"{OPEN}{TITLE}{RANGE}{left_open}</div>").pay is None


@pytest.mark.parametrize(
    "hostile",
    ["<div>" * 20_000, "</div>" * 16_000, OPEN * 4_000, OPEN + TITLE * 2_800, "<" * 100_000,
     "<div class='title" * 5_800, pay_input("a " * 50_000), pay_input("9" * 100_000), pay_input(low="1" * 100_000),
     pay_input(low="1,111" * 20_000)],
)  # fmt: skip
def test_greenhouse_hostile_pay_box_is_read_in_bounded_time(hostile):
    started = time.perf_counter()
    job = boxed(hostile, "<script>alert(1)</script>")
    assert time.perf_counter() - started < 5  # far above the real time, far below what a runaway read takes
    assert job.pay is None and "alert" not in (job.salary or "")
