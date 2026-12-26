"""The job page: every detail, every board or list with its own state, and safe display, with made-up jobs."""

from urllib.parse import quote

import pytest
from helpers import ACME_JOB, add_job, log_in

from app.web import queries


@pytest.fixture
def page(client):
    """Log in, then open a job's page by its number."""
    log_in(client)

    def open_job(job_id, address=""):
        return client.get(f"/jobs/{job_id}{address}")

    return open_job


def test_every_detail_is_shown(conn, page):
    with conn:
        job_id = add_job(
            conn, "ML Intern", company="Acme", locations='["Austin, TX", "Remote", "Boston, MA"]',
            remote="hybrid", sponsorship="offers", terms='["Summer 2027", "Fall 2027"]', role_category="AI/ML/Data",
            salary="$50/hr", date_posted="2026-10-10", us_location="no", check_location=1, location_by_you=1,
            added_by_you=1, not_interested=1, description="Train models.",
        )  # fmt: skip
    text = page(job_id).text
    for shown in ("ML Intern", "Acme", "Austin, TX; Remote; Boston, MA", "hybrid", "offers", "Summer 2027, Fall 2027",
                  "AI/ML/Data", "$50/hr", "2026-10-10", "not US", "please check location", "location set by you",
                  "added by you", "not interested", "Train models.", "open"):  # fmt: skip
        assert shown in text


LISTING = "https://remoteok.com/remote-jobs/remote-ml-intern-acme-1"
LINK_BACK = f'<a href="{LISTING}" target="_blank" rel="noopener noreferrer">via Remote OK</a>'


def job_on_a_feed(conn, listing=LISTING, sources=()):
    with conn:
        job_id = add_job(conn, "ML Intern", sources=sources)
        conn.execute("INSERT INTO job_sources (source, source_job_id, job_id, listed) "
                     "VALUES ('feed:remoteok', ?, ?, 1)", (listing, job_id))  # fmt: skip
    return job_id


def test_a_feeds_listing_links_back_and_has_no_stop_button(conn, page):
    text = page(job_on_a_feed(conn)).text
    assert f"Remote OK: listed · {LINK_BACK}" in text
    assert "Stop reading this board" not in text


@pytest.mark.parametrize(
    "listing",
    ["javascript:alert(1)", "http://remoteok.com/x", "https://remoteok.com.evil.example/x", "https://evil.example/x"],
)
def test_a_listing_that_is_not_on_the_feeds_own_site_shows_no_link(conn, page, listing):
    text = page(job_on_a_feed(conn, listing)).text
    assert "Remote OK: listed" in text
    assert "via Remote OK" not in text and listing not in text


def test_a_job_on_a_feed_and_a_board_has_one_stop_button_on_the_board(conn, page):
    job_id = job_on_a_feed(conn, sources=["greenhouse:acme"])
    with conn:
        conn.execute("INSERT INTO sources (name) VALUES ('greenhouse:acme')")
    text = page(job_id).text
    assert LINK_BACK in text
    assert text.count("Stop reading this board") == 1


def test_every_source_is_shown_with_its_own_state(conn, page):
    with conn:
        job_id = add_job(conn, "ML Intern", sources=(), status="no longer available", status_reason="board shut down")
        conn.executemany(
            "INSERT INTO job_sources (source, source_job_id, job_id, listed, unlisted_on, unlisted_reason) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [
                ("greenhouse:acme", "1", job_id, 1, None, None),
                ("lever:gone", "2", job_id, 0, "2026-10-20", "board shut down"),
                ("simplify:Summer2027-Internships", "3", job_id, 0, None, "reason not recorded (before 2026-10-21)"),
                ("manual", "https://acme.example/1", job_id, 1, None, None),
            ],
        )
        conn.executemany(
            "INSERT INTO sources (name, last_ok, retired_on) VALUES (?, ?, ?)",
            [("greenhouse:acme", "2026-10-22T08:00:00+00:00", None), ("lever:gone", None, "2026-10-20")],
        )
    text = page(job_id).text
    assert "no longer available: board shut down" in text
    assert 'Greenhouse board &#39;acme&#39;: listed <span class="muted">(last read 2026-10-22)</span>' in text
    assert text.count("Stop reading this board") == 2  # the two company boards; not Simplify, not "added by you"
    assert "Lever board &#39;gone&#39;: board shut down (since 2026-10-20)" in text
    assert "board no longer read since 2026-10-20" in text
    assert "Simplify Summer2027-Internships: reason not recorded (before 2026-10-21)</li>" in text
    assert "added by you: listed</li>" in text


def test_a_missing_description_says_so(conn, page):
    with conn:
        job_id = add_job(conn, "Data Scientist")
    text = page(job_id).text
    assert "No description. Its link is on" in text and "You can paste it with" in text and 'href="/add"' in text


def test_job_text_is_shown_as_plain_text_with_its_line_breaks(conn, page):
    with conn:
        job_id = add_job(conn, "<script>alert(1)</script>", description="Line one\n\n<b>Line</b> two")
    text = page(job_id).text
    assert "<script>alert(1)" not in text and "&lt;script&gt;alert(1)&lt;/script&gt;" in text
    assert 'class="description">Line one\n\n&lt;b&gt;Line&lt;/b&gt; two</div>' in text


@pytest.mark.parametrize(
    ("url", "manual", "link"),
    [
        ("https://simplify.jobs/p/123", 1, False),  # never a link, whatever it looks like
        ("https://acme.example/jobs/1", 0, True),
        ("javascript:alert(1)", 0, False),
    ],
)
def test_only_web_links_are_clickable_and_simplify_jobs_never(conn, page, url, manual, link):
    with conn:
        job_id = add_job(conn, "ML Intern", apply_url=url, open_manually_only=manual)
    text = page(job_id).text
    assert (f'href="{url}"' in text) is link
    assert ("the app never opens this site" in text) is bool(manual)
    if link:
        assert 'target="_blank" rel="noopener noreferrer"' in text


@pytest.mark.parametrize("address", ["999", "abc", "-1", "99999999999999999999", "1.5"])
def test_a_job_that_does_not_exist_is_page_not_found(page, address):
    response = page(address)
    assert (response.status_code, "Page not found." in response.text) == (404, True)


@pytest.mark.parametrize(
    ("back", "link"),
    [
        ("/?f=1&level=intern&page=2", "/?f=1&amp;level=intern&amp;page=2"),
        ("https://evil.example/", "/"),  # another site: the first view instead
        ("//evil.example/", "/"),
        ("/settings", "/"),
    ],
)
def test_back_to_the_list_keeps_only_the_dashboards_own_addresses(conn, page, back, link):
    with conn:
        job_id = add_job(conn, "ML Intern")
    assert f'<a href="{link}">Back to the list</a>' in page(job_id, f"?back={quote(back, safe='')}").text


def test_the_list_links_each_job_with_the_way_back(conn, page, client):
    with conn:
        job_id = add_job(conn, "ML Intern", level="mid")
    text = client.get("/?f=1&level=mid").text
    assert f'href="/jobs/{job_id}?back=/%3Ff%3D1%26level%3Dmid%26status%3D"' not in text  # status ticked off: any
    assert f'href="/jobs/{job_id}?back=/%3Ff%3D1%26level%3Dmid"' in text


def test_the_job_page_needs_a_login(conn, client):
    with conn:
        job_id = add_job(conn, "ML Intern")
    assert client.get(f"/jobs/{job_id}", follow_redirects=False).headers["location"] == "/login"


def test_job_query_reads_one_job(conn):
    with conn:
        job_id = add_job(conn, "ML Intern")
    assert queries.job(conn, job_id)["sources"] == [
        {"label": "Greenhouse board 'acme'", "state": "listed", "board": "", "name": "greenhouse:acme",
         "stoppable": False, "stopped": False, "via": None, "also_at": None, "also_at_opens": False,
         "also_as": None}  # no board record yet, so nothing to stop
    ]  # fmt: skip
    assert queries.job(conn, job_id + 1) is None


SIMPLIFY, OTHER_LIST = "simplify:Summer2027-Internships", "simplify:New-Grad-Positions"
CAREERS = "https://careers.acme.example/jobs/ml-intern"


def job_listed(conn, *listings):
    """A job on its board's own link, with each listing's (source, link, title) as saving keeps it."""
    with conn:
        job_id = add_job(conn, "ML Intern", sources=(), apply_url=ACME_JOB)
        conn.executemany(
            "INSERT INTO job_sources (source, source_job_id, job_id, listed, url, title) VALUES (?, ?, ?, 1, ?, ?)",
            [(source, str(number), job_id, url, title) for number, (source, url, title) in enumerate(listings)],
        )
    return job_id


@pytest.mark.parametrize(
    ("link", "shown"),
    [
        (CAREERS, f'<a href="{CAREERS}" target="_blank" rel="noopener noreferrer">{CAREERS}</a>'),
        ("https://simplify.jobs/p/ml-intern", '<code class="address">https://simplify.jobs/p/ml-intern</code>'),
    ],
)
def test_a_lists_own_link_is_shown_beside_it_and_a_simplify_jobs_one_only_as_text(conn, page, link, shown):
    feed = ("feed:remoteok", "https://remoteok.com/acme-1", "ML Intern")  # a feed's own link is not a list's
    text = page(job_listed(conn, ("greenhouse:acme", ACME_JOB, "ML Intern"), (SIMPLIFY, link, "ML Lead"), feed)).text
    assert f"Simplify Summer2027-Internships: listed · also listed at {shown}</li>" in text
    assert text.count("also listed") == 1  # nor its other title: that is under another link
    assert 'href="https://simplify.jobs' not in text


def test_an_entry_saved_before_links_and_titles_were_kept_shows_neither(conn, page):
    text = page(job_listed(conn, ("greenhouse:acme", None, None), (SIMPLIFY, None, None))).text
    assert "Simplify Summer2027-Internships: listed</li>" in text and "also listed" not in text


def test_a_second_listing_on_the_jobs_own_link_shows_its_other_title_once(conn, page):
    other = "Machine Learning Intern"
    job_id = job_listed(conn, (SIMPLIFY, ACME_JOB, other), (OTHER_LIST, ACME_JOB, " machine  learning INTERN"))
    text = page(job_id).text
    assert f"Simplify Summer2027-Internships: listed · also listed as: {other}</li>" in text
    assert text.count("also listed as") == 1  # the same title again, in other capitals and spaces


def test_a_title_differing_only_in_capitals_or_spaces_or_not_known_is_not_shown(conn, page):
    text = page(job_listed(conn, (SIMPLIFY, ACME_JOB, "  ml   INTERN "), (OTHER_LIST, ACME_JOB, None))).text
    assert "also listed" not in text


def test_a_listings_title_is_shown_as_plain_text(conn, page):
    text = page(job_listed(conn, (SIMPLIFY, ACME_JOB, "<script>alert(1)</script>"))).text
    assert "<script>alert(1)" not in text and "also listed as: &lt;script&gt;alert(1)&lt;/script&gt;</li>" in text


def test_a_simplify_jobs_link_saved_without_its_mark_is_still_never_a_link(conn, page):
    with conn:
        job_id = add_job(conn, "ML Intern", apply_url="https://simplify.jobs./p/9", open_manually_only=0)
    text = page(job_id).text
    assert 'href="https://simplify.jobs./p/9"' not in text and "the app never opens this site" in text


def test_the_pay_is_shown_in_its_own_words_and_none_is_said(conn, page):
    with conn:
        paid = add_job(conn, "Paid", salary_min=45.0, salary_max=50.0, salary_currency="USD", salary_period="hour")
        unpaid = add_job(conn, "Unpaid")
    assert "<dt>Salary</dt><dd>$45–50 an hour</dd>" in page(paid).text
    assert f"<dt>Salary</dt><dd>{queries.NO_SALARY}</dd>" in page(unpaid).text


@pytest.mark.parametrize(
    ("link", "reason"),
    [
        (
            "https://acme.wd5.myworkdayjobs.com/en-US/careers/job/1",
            "Its link is on Workday, which the app does not read.",
        ),
        (
            "https://careers.acme.example/jobs/1",
            "Its link is on a site the app does not read (the company itself, or another job site).",
        ),
        (ACME_JOB, "Its board sent no text: the posting may be closed, or the app is not reading that board."),
        ("https://acme.icims.com/jobs/1/job", "Its link is on iCIMS, which the app does not read."),
        ("https://jobs.smartrecruiters.com/Acme/1", "Its link is on SmartRecruiters, which the app does not read."),
        ("https://apply.workable.com/acme/j/1", "Its link is on Workable, which the app does not read."),
        (
            "https://notmyworkdayjobs.com/acme/1",  # a look-alike name is no Workday
            "Its link is on a site the app does not read (the company itself, or another job site).",
        ),
        ("https://simplify.jobs/p/1", "Its link is on simplify.jobs, which the app never opens."),
    ],
)
def test_a_job_with_no_description_says_why(conn, page, link, reason):
    with conn:
        job_id = add_job(conn, "No text", apply_url=link)
    assert f"No description. {reason} You can paste it with" in page(job_id).text


def test_a_job_with_a_description_gives_no_reason(conn, page):
    with conn:
        job_id = add_job(conn, "With text", description="Train models.")
    assert "No description." not in page(job_id).text


HOURLY = {"salary_min": 45.0, "salary_max": 50.0, "salary_currency": "USD", "salary_period": "hour"}


@pytest.mark.parametrize(
    ("line", "shown"),
    [
        ("$45 - $50/hour + Offers Equity", True),  # words beyond the figures
        ("$45 - $50 an hour, $60 in New York", True),  # a number that is not one of them
        ("USD 45–50 per hour wage", False),  # the app's own line of the same figures
        ("$45 - $50 hourly", False),
        ("Salary Range: $45–$50 USD", True),  # names no period: "an hour" is not the posting's word
        ("$45 - $50 per", True),  # "per" alone names no period
        ("$45 - $50 USD", False),  # figures and a currency only
        (None, False),
    ],
)
def test_the_pay_line_is_shown_beside_the_figures_only_when_it_says_more(conn, page, line, shown):
    with conn:
        job_id = add_job(conn, "Paid", salary=line, **HOURLY)
    text = page(job_id).text
    assert "<dt>Salary</dt><dd>$45–50 an hour" in text
    assert ("(the posting says:" in text) is shown


def test_a_k_figure_in_the_line_counts_as_the_same_number(conn, page):
    with conn:
        job_id = add_job(conn, "Paid", salary="$150K – $200K", salary_min=150000.0, salary_max=200000.0,
                         salary_currency="USD", salary_period="year")  # fmt: skip
    assert "(the posting says:" not in page(job_id).text


@pytest.mark.parametrize("figures", [{}, HOURLY])  # the line as the pay itself, and beside the figures
def test_a_long_pay_line_is_shown_whole(conn, page, figures):
    line = "; ".join(f"Zone {number} Pay Range: $45–$50 USD" for number in range(1, 10))
    with conn:
        job_id = add_job(conn, "Paid", salary=line, **figures)
    assert line in page(job_id).text


@pytest.mark.parametrize("figures", [{}, HOURLY])
def test_a_pay_lines_words_are_shown_as_plain_text(conn, page, figures):
    with conn:
        job_id = add_job(conn, "Paid", salary='<script>"Zone"</script> $45', **figures)
    text = page(job_id).text
    assert '<script>"Zone"' not in text and "&lt;script&gt;&#34;Zone&#34;&lt;/script&gt; $45" in text
