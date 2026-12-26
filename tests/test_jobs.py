"""Shared job rules and saving, on a throwaway encrypted database with made-up jobs."""

from dataclasses import replace

import pytest
import sqlcipher3
from test_boards import boxed, greenhouse_job, pay_input

from app import jobs, tracker
from app.config import RoleSettings
from app.sources import Job, Pay, gh_jid_of, greenhouse
from app.submit import fills

ROLES = jobs.Roles.from_settings(
    RoleSettings(simplify_categories=["AI/ML/Data"], keywords=["machine learning", "AI", "RL"])
)
NOW, LATER = "2026-10-20T10:00:00+00:00", "2026-10-21T10:00:00+00:00"
SIMPLIFY = "simplify:Summer2027-Internships"


def job(**changes) -> Job:
    base = Job(
        source="greenhouse:acme",
        source_job_id="123",
        company="Acme",
        title="Machine Learning Engineer",
        url="https://job-boards.greenhouse.io/acme/jobs/123",
        locations=["San Francisco, CA"],
    )
    return replace(base, **changes)


def simplify_job(**changes) -> Job:
    return job(**{"source": SIMPLIFY, "source_job_id": "s-1", "category": "AI/ML/Data", "level": "intern"} | changes)


FEED = "feed:remoteok"
LISTING = "https://remoteok.com/remote-jobs/acme-1"


def feed_job(**changes) -> Job:
    return job(**{"source": FEED, "source_job_id": LISTING, "url": LISTING, "remote": "remote"} | changes)


def rows(conn, columns="title, status"):
    return conn.execute(f"SELECT {columns} FROM jobs ORDER BY id").fetchall()  # noqa: S608 (test helper)


@pytest.mark.parametrize(
    ("changes", "matches"),
    [
        ({}, True),
        ({"title": "Product Designer", "category": "AI/ML/Data"}, True),
        ({"title": "Applied ai Engineer"}, True),
        ({"title": "Data Engineer", "description": "You will use RL daily."}, True),
        ({"title": "Maintain the RLHF-free payroll"}, False),  # whole words only
        ({"title": "Accountant", "description": "We maintain books."}, False),
    ],
)
def test_role_matching(changes, matches):
    assert ROLES.match(job(**changes)) is matches
    assert not jobs.Roles.from_settings(RoleSettings()).match(job())


@pytest.mark.parametrize(
    ("locations", "place_checks", "expected"),
    [
        (["Austin, TX"], [], "yes"),
        (["NYC"], [], "yes"),
        (["Remote in USA"], [], "yes"),
        (["Boston, Massachusetts"], [], "yes"),
        (["London, UK", "Seattle, WA"], [], "yes"),
        (["Toronto, ON, Canada"], [], "no"),
        (["London, UK"], [], "no"),
        (["Remote"], [], "unclear"),
        ([], [], "unclear"),
        (["Remote"], [("Remote", "US")], "yes"),
        (["Toronto"], [("Toronto", "CA")], "no"),  # Lever's code for Canada, not California
        (["Berlin, DE"], [("Berlin, DE", "DE")], "no"),  # the country field wins over "DE" looking like Delaware
        (["New York"], [("New York", "Remote")], "yes"),  # "Remote" is no country: judged by the text
        (["New York, NY"], [("New York, NY", None), ("New York, NY", None)], "yes"),  # a Greenhouse office
        (["San Francisco"], [("San Francisco, California", None)], "yes"),
        (["New York", "London"], [("New York", None), ("London", "United Kingdom")], "yes"),  # Ashby, mixed
        (["London"], [("London", "United Kingdom")], "no"),
        (["São Paulo, Brasil"], [], "no"),
        (["Seattle"], [], "yes"),
        (["Toronto, CA", "Bengaluru, IN"], [], "no"),  # every location clearly foreign
        (["Toronto, CA", "Vancouver"], [], "unclear"),  # one could be in Washington
        (["Qwertyville Base 7"], [], "unclear"),  # not recognised: kept, never silently dropped
    ],
)
def test_us_location(locations, place_checks, expected):
    assert jobs.us_location(job(locations=locations, place_checks=place_checks)) == expected


@pytest.mark.parametrize(
    ("title", "hint", "expected"),
    [
        ("Machine Learning Intern", None, "intern"),
        ("Software Engineer Co-op", None, "intern"),
        ("Internal Communications Manager", None, "unknown"),
        ("New Grad ML Engineer", None, "new grad"),
        ("Member of Technical Staff", None, "staff+"),
        ("Associate Director, AI", None, "staff+"),
        ("Sr. Research Scientist", None, "senior"),
        ("Machine Learning Engineer II", None, "mid"),
        ("Machine Learning Engineer I", None, "entry"),
        ("Junior Data Scientist", None, "entry"),
        ("Research Scientist", None, "unknown"),
        ("Senior Engineer", "new grad", "new grad"),  # the Simplify list decides
    ],
)
def test_level(title, hint, expected):
    assert jobs.level(job(title=title, level=hint)) == expected


def test_remote_label():
    assert jobs.remote(job(remote="hybrid")) == "hybrid"
    assert jobs.remote(job(locations=["Remote in USA"])) == "remote"
    assert jobs.remote(job()) == "unknown"


@pytest.mark.parametrize(
    ("source", "url", "expected"),
    [
        ("lever:globex", "https://anything.example/x", "https://jobs.lever.co/globex/123"),
        (SIMPLIFY, "https://boards.greenhouse.io/Acme/jobs/9?gh_jid=9", "https://job-boards.greenhouse.io/acme/jobs/9"),
        (
            SIMPLIFY,
            "http://Careers.Example.com/jobs/7/?utm_source=Simplify&ref=x&jobId=7#apply",
            "https://careers.example.com/jobs/7?jobId=7",
        ),
        (SIMPLIFY, "https://careers.example.com/#/jobs/123", "https://careers.example.com#/jobs/123"),
        (SIMPLIFY, "https://careers.example.com/#!/jobs/9", "https://careers.example.com#!/jobs/9"),
        (SIMPLIFY, "https://careers.example.com/jobs/7#apply", "https://careers.example.com/jobs/7"),
        (SIMPLIFY, "https://Careers.Example.com./jobs/7", "https://careers.example.com/jobs/7"),
        (SIMPLIFY, "javascript:alert(1)", None),
        (SIMPLIFY, "https://user@careers.example.com/jobs/7", None),
        (SIMPLIFY, "not a link", None),
    ],
)
def test_clean_link(source, url, expected):
    assert jobs.clean_link(job(source=source, url=url)) == expected


def test_new_jobs_are_stored_once_and_rerunning_changes_nothing(conn):
    first = jobs.save(conn, "greenhouse:acme", [job(), job(source_job_id="124", title="Accountant")], ROLES, NOW)
    second = jobs.save(conn, "greenhouse:acme", [job(), job(source_job_id="124", title="Accountant")], ROLES, LATER)
    assert (first.new, first.kept, second.new, second.updated, second.kept) == (1, 1, 0, 0, 1)
    assert rows(conn, "title, status, first_seen, last_seen") == [("Machine Learning Engineer", "open", NOW, LATER)]


def test_non_us_and_inactive_new_jobs_are_not_stored(conn):
    jobs.save(
        conn, "greenhouse:acme", [job(locations=["London, UK"]), job(source_job_id="2", listed=False)], ROLES, NOW
    )
    assert rows(conn) == []


def test_simplify_and_board_copies_become_one_merged_job(conn):
    simplify = simplify_job(company="Acme Corp", sponsorship="no", terms=["Summer 2027"])
    jobs.save(conn, SIMPLIFY, [simplify], ROLES, NOW)
    board = job(company="acme", description="Train models.", salary="$50/hour", remote="hybrid", title="ML Intern")
    counts = jobs.save(conn, "greenhouse:acme", [board], ROLES, LATER)
    assert (counts.new, counts.updated) == (0, 1)
    assert rows(conn, "company, title, sponsorship, terms, description, salary, remote, level") == [
        ("Acme Corp", "ML Intern", "no", '["Summer 2027"]', "Train models.", "$50/hour", "hybrid", "intern")
    ]
    assert conn.execute("SELECT count(*) FROM job_sources").fetchone()[0] == 2


def test_each_source_owns_its_details_so_reruns_change_nothing(conn):
    simplify = simplify_job(title="ML Intern (Summer)", locations=["SF"], sponsorship="no")
    board = job(company="acme", title="ML Intern", locations=["San Francisco, CA"], description="Train models.")
    for _ in range(2):
        simplify_counts = jobs.save(conn, SIMPLIFY, [simplify], ROLES, NOW)
        board_counts = jobs.save(conn, "greenhouse:acme", [board], ROLES, NOW)
    assert (simplify_counts.updated, board_counts.updated) == (0, 0)
    assert rows(conn, "company, title, locations, sponsorship, description") == [
        ("Acme", "ML Intern", '["San Francisco, CA"]', "no", "Train models.")
    ]


def test_the_first_simplify_list_owns_a_job_found_in_both(conn):
    new_grad = "simplify:New-Grad-Positions"
    for _ in range(2):
        jobs.save(conn, SIMPLIFY, [simplify_job(title="ML Engineer")], ROLES, NOW)
        counts = jobs.save(
            conn, new_grad, [simplify_job(source=new_grad, title="ML Trainee", level="new grad")], ROLES, NOW
        )
    assert (counts.updated, rows(conn, "title, level")) == (0, [("ML Engineer", "intern")])


def test_two_entries_of_one_list_for_the_same_job_do_not_overwrite_each_other(conn):
    entries = [simplify_job(title="ML Intern"), simplify_job(source_job_id="s-2", title="ML Intern (copy)")]
    jobs.save(conn, SIMPLIFY, entries, ROLES, NOW)
    counts = jobs.save(conn, SIMPLIFY, entries, ROLES, LATER)
    assert (counts.updated, rows(conn)) == (0, [("ML Intern", "open")])


def test_a_missing_value_never_replaces_a_known_one(conn):
    jobs.save(conn, "greenhouse:acme", [job(description="Train models.", remote="hybrid")], ROLES, NOW)
    jobs.save(conn, "greenhouse:acme", [job(description=None, remote=None)], ROLES, LATER)
    assert rows(conn, "description, remote") == [("Train models.", "hybrid")]


def test_the_other_source_fills_gaps_but_changes_nothing_known(conn):
    jobs.save(conn, "greenhouse:acme", [job()], ROLES, NOW)  # the board does not say whether it is remote
    jobs.save(conn, SIMPLIFY, [simplify_job(locations=["Remote in USA"])], ROLES, LATER)
    assert rows(conn, "remote, locations") == [("remote", '["San Francisco, CA"]')]


def test_a_saved_job_judged_foreign_later_stays_visible_and_is_marked_for_checking(conn, monkeypatch):
    toronto = job(locations=["Toronto, CA"])
    with monkeypatch.context() as old_rule:
        old_rule.setattr(jobs, "us_location", lambda job: "yes")  # how the old rule judged it
        jobs.save(conn, "greenhouse:acme", [toronto], ROLES, NOW)
    counts = jobs.save(conn, "greenhouse:acme", [toronto], ROLES, LATER)
    assert (counts.updated, rows(conn, "us_location, check_location")) == (1, [("yes", 1)])  # never hidden


def test_only_the_owning_source_asks_for_a_location_check(conn):
    jobs.save(conn, "greenhouse:acme", [job()], ROLES, NOW)  # the company's own board: San Francisco
    jobs.save(conn, SIMPLIFY, [simplify_job(locations=["Toronto, CA"])], ROLES, LATER)  # Simplify disagrees
    assert rows(conn, "us_location, check_location") == [("yes", 0)]


def test_a_job_you_picked_is_marked_as_yours(conn):
    jobs.save(conn, "greenhouse:acme", [job()], ROLES, NOW)
    jobs.save(conn, "greenhouse:acme", [job()], ROLES, LATER, complete=False, chosen=True)
    assert rows(conn, "added_by_you") == [(1,)]


@pytest.mark.parametrize(("your_label", "board_place"), [("no", "San Francisco, CA"), ("yes", "Toronto, CA")])
def test_a_location_you_set_is_never_changed_by_a_run(conn, your_label, board_place):
    jobs.save(conn, "greenhouse:acme", [job()], ROLES, NOW)
    conn.execute("UPDATE jobs SET us_location = ?, location_by_you = 1", (your_label,))  # fixed in the dashboard
    jobs.save(conn, "greenhouse:acme", [job(locations=[board_place])], ROLES, LATER)
    assert rows(conn, "us_location, check_location") == [(your_label, 0)]


def test_a_closed_job_is_left_alone(conn):
    jobs.save(conn, "greenhouse:acme", [job()], ROLES, NOW)
    conn.execute("UPDATE jobs SET status = 'closed'")  # set by hand in a later phase
    jobs.save(conn, "greenhouse:acme", [], ROLES, LATER)
    jobs.save(conn, "greenhouse:acme", [job()], ROLES, LATER)
    assert rows(conn) == [("Machine Learning Engineer", "closed")]


def test_unclear_never_replaces_a_known_us_label(conn):
    board, simplify = job(locations=["Remote"]), simplify_job(locations=["Austin, TX"])
    for _ in range(2):
        board_counts = jobs.save(conn, "greenhouse:acme", [board], ROLES, NOW)
        simplify_counts = jobs.save(conn, SIMPLIFY, [simplify], ROLES, NOW)
    assert (board_counts.updated, simplify_counts.updated, rows(conn, "us_location")) == (0, 0, [("yes",)])


def test_simplify_only_job_takes_simplify_changes(conn):
    jobs.save(conn, SIMPLIFY, [simplify_job()], ROLES, NOW)
    jobs.save(conn, SIMPLIFY, [simplify_job(title="Machine Learning Engineer, Vision")], ROLES, LATER)
    assert rows(conn) == [("Machine Learning Engineer, Vision", "open")]


def test_same_title_from_another_source_is_merged_but_not_within_one_source(conn):
    workday = "https://acme.wd1.myworkdayjobs.com/jobs/1"
    jobs.save(conn, SIMPLIFY, [simplify_job(url=workday)], ROLES, NOW)
    jobs.save(conn, "greenhouse:acme", [job(company="ACME"), job(company="ACME", source_job_id="777")], ROLES, NOW)
    assert len(rows(conn)) == 2  # the board's first posting merged with Simplify's; its second is a separate job


def test_stored_job_is_updated_even_when_this_copy_would_not_match(conn):
    jobs.save(conn, SIMPLIFY, [simplify_job()], ROLES, NOW)
    jobs.save(conn, "greenhouse:acme", [job(title="Product Designer", description="Design.")], ROLES, LATER)
    assert rows(conn, "title, description") == [("Product Designer", "Design.")]


def test_company_board_decides_when_a_job_closes(conn):
    jobs.save(conn, SIMPLIFY, [simplify_job()], ROLES, NOW)
    jobs.save(conn, "greenhouse:acme", [job()], ROLES, NOW)
    counts = jobs.save(conn, "greenhouse:acme", [], ROLES, LATER)  # gone from the board, still on Simplify
    assert (counts.unavailable, rows(conn, "status, status_reason")) == (
        {"removed from its board": 1},
        [("no longer available", "removed from its board")],
    )
    counts = jobs.save(conn, "greenhouse:acme", [job()], ROLES, LATER)  # back on the board
    assert (counts.updated, rows(conn)) == (1, [("Machine Learning Engineer", "open")])
    jobs.save(conn, SIMPLIFY, [simplify_job(listed=False)], ROLES, LATER)  # Simplify's inactive mark is overruled
    assert rows(conn, "status, status_reason") == [("open", None)]


def test_simplify_decides_for_jobs_only_it_knows(conn):
    workday = "https://acme.wd1.myworkdayjobs.com/jobs/1"
    jobs.save(
        conn, SIMPLIFY, [simplify_job(url=workday), simplify_job(source_job_id="s-2", url=workday + "2")], ROLES, NOW
    )
    counts = jobs.save(conn, SIMPLIFY, [simplify_job(url=workday)], ROLES, LATER)
    assert (counts.unavailable, rows(conn, "status, status_reason")) == (
        {"removed from Simplify": 1},
        [("open", None), ("no longer available", "removed from Simplify")],
    )


def entries(conn):
    return conn.execute(
        "SELECT source, listed, unlisted_on, unlisted_reason FROM job_sources ORDER BY rowid"
    ).fetchall()


def test_each_source_keeps_its_own_state_and_the_day_it_stopped(conn):
    jobs.save(conn, SIMPLIFY, [simplify_job()], ROLES, NOW)
    jobs.save(conn, "greenhouse:acme", [job()], ROLES, NOW)
    jobs.save(conn, "greenhouse:acme", [], ROLES, NOW)
    jobs.save(conn, "greenhouse:acme", [], ROLES, LATER)  # the day it stopped is kept
    assert entries(conn) == [(SIMPLIFY, 1, None, None), ("greenhouse:acme", 0, NOW[:10], "removed from its board")]
    jobs.save(conn, SIMPLIFY, [simplify_job(listed=False)], ROLES, LATER)  # the board still decides
    jobs.save(conn, "greenhouse:acme", [job()], ROLES, LATER)  # back on the board
    assert entries(conn) == [(SIMPLIFY, 0, LATER[:10], "inactive on Simplify"), ("greenhouse:acme", 1, None, None)]
    assert rows(conn, "status, status_reason") == [("open", None)]


def test_the_source_that_stopped_listing_a_job_last_gives_the_reason(conn):
    workday, other_list = "https://acme.wd1.myworkdayjobs.com/jobs/1", "simplify:New-Grad-Positions"
    jobs.save(conn, SIMPLIFY, [simplify_job(url=workday)], ROLES, NOW)
    jobs.save(conn, other_list, [simplify_job(source=other_list, url=workday)], ROLES, NOW)
    jobs.save(conn, SIMPLIFY, [], ROLES, NOW)
    assert rows(conn, "status") == [("open",)]  # the other list still has it
    counts = jobs.save(conn, other_list, [simplify_job(source=other_list, url=workday, listed=False)], ROLES, LATER)
    assert (counts.unavailable, rows(conn, "status_reason")) == (
        {"inactive on Simplify": 1},
        [("inactive on Simplify",)],
    )


def test_a_reason_not_recorded_is_filled_in_on_the_next_read(conn):
    jobs.save(conn, "greenhouse:acme", [job(), job(source_job_id="9", title="AI Engineer")], ROLES, NOW)
    conn.execute(  # as the version 5 upgrade leaves a job that was 'no longer listed' before
        "UPDATE job_sources SET listed = 0, unlisted_reason = ? WHERE source_job_id = '123'", (jobs.NOT_RECORDED,)
    )
    conn.execute("UPDATE jobs SET status = 'no longer available', status_reason = ? WHERE id = 1", (jobs.NOT_RECORDED,))
    counts = jobs.save(conn, "greenhouse:acme", [job(source_job_id="9", title="AI Engineer")], ROLES, LATER)
    assert counts.updated == 1  # its reason is now known; the day stays unknown
    assert entries(conn)[0] == ("greenhouse:acme", 0, None, "removed from its board")
    assert rows(conn, "status, status_reason") == [("no longer available", "removed from its board"), ("open", None)]


def test_partial_list_closes_nothing(conn):
    jobs.save(conn, "greenhouse:acme", [job()], ROLES, NOW)
    jobs.save(conn, "greenhouse:acme", [], ROLES, LATER, complete=False)
    assert rows(conn) == [("Machine Learning Engineer", "open")]


def test_simplify_jobs_links_are_open_manually_only_and_bad_links_skipped(conn):
    link = "https://simplify.jobs./p/5"  # a trailing dot reaches the same site
    counts = jobs.save(
        conn, SIMPLIFY, [simplify_job(url=link), simplify_job(source_job_id="x", url="ftp://x")], ROLES, NOW
    )
    assert (counts.skipped, rows(conn, "apply_url, open_manually_only")) == (1, [("https://simplify.jobs/p/5", 1)])


def test_failed_save_leaves_the_database_unchanged(conn, monkeypatch):
    jobs.save(conn, "greenhouse:acme", [job()], ROLES, NOW)

    def disk_full(*args):
        raise sqlcipher3.OperationalError("database or disk is full")

    monkeypatch.setattr(jobs, "_refresh_status", disk_full)
    with pytest.raises(sqlcipher3.OperationalError):
        jobs.save(conn, "greenhouse:acme", [job(), job(title="AI Engineer", source_job_id="9")], ROLES, LATER)
    assert rows(conn, "title, last_seen") == [("Machine Learning Engineer", NOW)]
    assert conn.execute("SELECT count(*) FROM job_sources").fetchone()[0] == 1


def test_non_english_text_and_quotes_are_stored_as_is(conn):
    odd = job(title="Ingénieur ML « IA » 機械学習 O'Brien", description='He said "RL"; DROP TABLE jobs;--')
    jobs.save(conn, "greenhouse:acme", [odd], ROLES, NOW)
    assert rows(conn, "title, description") == [(odd.title, odd.description)]


def test_a_job_only_on_a_board_you_stopped_keeps_its_status(conn):
    jobs.save(conn, "greenhouse:acme", [job()], ROLES, NOW)
    with conn:
        conn.execute("INSERT INTO sources (name, stopped_on) VALUES ('greenhouse:acme', '2026-10-20')")
    jobs.save(conn, "greenhouse:acme", [], ROLES, LATER)  # even if that board is read once more and lists nothing
    assert rows(conn) == [("Machine Learning Engineer", "open")]


STATE = "status, status_reason"
OPEN, GONE_FROM_FEED = ("open", None), ("no longer available", jobs.NOT_IN_FEED)
GONE_FROM_BOARD = ("no longer available", jobs.REMOVED_FROM_BOARD)


def test_a_board_that_stops_listing_a_job_closes_it_though_a_feed_still_lists_it(conn):
    jobs.save(conn, "greenhouse:acme", [job()], ROLES, NOW)
    jobs.save(conn, FEED, [feed_job()], ROLES, NOW)
    jobs.save(conn, "greenhouse:acme", [], ROLES, LATER)
    assert rows(conn, STATE) == [GONE_FROM_BOARD]
    jobs.save(conn, FEED, [feed_job()], ROLES, LATER, reason=jobs.NOT_IN_FEED)
    assert rows(conn, STATE) == [GONE_FROM_BOARD]  # reading the feed again doesn't reopen it


def test_a_feed_needs_no_reason_to_be_told(conn):
    jobs.save(conn, FEED, [feed_job()], ROLES, NOW)
    jobs.save(conn, FEED, [], ROLES, LATER)
    assert rows(conn, STATE) == [GONE_FROM_FEED]


def test_a_job_a_feed_dropped_stays_open_while_its_board_lists_it(conn):
    jobs.save(conn, FEED, [feed_job()], ROLES, NOW)
    jobs.save(conn, "greenhouse:acme", [job()], ROLES, NOW)
    jobs.save(conn, FEED, [], ROLES, LATER, reason=jobs.NOT_IN_FEED)
    assert rows(conn, STATE) == [OPEN]


def test_a_feed_decides_a_job_only_it_lists_both_ways(conn):
    jobs.save(conn, FEED, [feed_job()], ROLES, NOW)
    assert rows(conn, STATE) == [OPEN]
    jobs.save(conn, FEED, [], ROLES, LATER, reason=jobs.NOT_IN_FEED)
    assert rows(conn, STATE) == [GONE_FROM_FEED]
    jobs.save(conn, FEED, [feed_job()], ROLES, LATER, reason=jobs.NOT_IN_FEED)
    assert rows(conn, STATE) == [OPEN]


def test_a_feed_and_a_simplify_list_keep_a_job_open_while_either_lists_it(conn):
    jobs.save(conn, FEED, [feed_job()], ROLES, NOW)
    jobs.save(conn, SIMPLIFY, [simplify_job()], ROLES, NOW)
    jobs.save(conn, FEED, [], ROLES, NOW, reason=jobs.NOT_IN_FEED)
    assert rows(conn, STATE) == [OPEN]
    jobs.save(conn, SIMPLIFY, [], ROLES, LATER)
    assert rows(conn, STATE) == [("no longer available", jobs.REMOVED_FROM_SIMPLIFY)]  # the later of the two


def test_when_a_list_and_a_feed_dropped_a_job_the_later_one_gives_the_reason(conn):
    jobs.save(conn, FEED, [feed_job()], ROLES, NOW)
    jobs.save(conn, SIMPLIFY, [simplify_job()], ROLES, NOW)
    jobs.save(conn, SIMPLIFY, [], ROLES, NOW)
    jobs.save(conn, FEED, [], ROLES, LATER, reason=jobs.NOT_IN_FEED)
    assert rows(conn, STATE) == [GONE_FROM_FEED]


def test_a_retired_boards_job_is_decided_by_the_feed(conn):
    jobs.save(conn, "greenhouse:acme", [job()], ROLES, NOW)
    jobs.save(conn, FEED, [feed_job()], ROLES, NOW)
    with conn:
        conn.execute("INSERT INTO sources (name, retired_on) VALUES ('greenhouse:acme', '2026-10-20')")
    jobs.save(conn, "greenhouse:acme", [], ROLES, NOW, reason=jobs.BOARD_SHUT_DOWN)
    assert rows(conn, STATE) == [OPEN]
    jobs.save(conn, FEED, [], ROLES, LATER, reason=jobs.NOT_IN_FEED)
    assert rows(conn, STATE) == [GONE_FROM_FEED]


def test_a_stopped_boards_job_is_decided_by_the_feed(conn):
    jobs.save(conn, "greenhouse:acme", [job()], ROLES, NOW)
    jobs.save(conn, FEED, [feed_job()], ROLES, NOW)
    with conn:
        conn.execute("INSERT INTO sources (name, stopped_on) VALUES ('greenhouse:acme', '2026-10-20')")
    jobs.save(conn, FEED, [], ROLES, LATER, reason=jobs.NOT_IN_FEED)
    assert rows(conn, STATE) == [GONE_FROM_FEED]


DETAILS = "description, salary"


def test_a_boards_details_replace_a_feeds_and_a_feed_only_fills_gaps(conn):
    jobs.save(conn, FEED, [feed_job(description="From the feed.", salary="USD 1")], ROLES, NOW)
    jobs.save(conn, "greenhouse:acme", [job(description="From the board.")], ROLES, NOW)
    assert rows(conn, DETAILS) == [("From the board.", "USD 1")]  # the board has no pay: the feed's fills the gap
    jobs.save(conn, FEED, [feed_job(description="Changed on the feed.", salary="USD 2")], ROLES, LATER)
    assert rows(conn, DETAILS) == [("From the board.", "USD 1")]


def test_a_job_only_on_a_feed_takes_the_feeds_new_details(conn):
    jobs.save(conn, FEED, [feed_job(description="First text.")], ROLES, NOW)
    jobs.save(conn, FEED, [feed_job(description="Second text.")], ROLES, LATER)
    assert rows(conn, "description") == [("Second text.",)]


def test_a_job_gone_while_its_feed_was_off_ends_up_no_longer_in_the_feed(conn):
    jobs.save(conn, FEED, [feed_job()], ROLES, NOW)
    with conn:
        conn.execute(
            "UPDATE job_sources SET listed = 0, unlisted_on = '2026-10-20', unlisted_reason = ?", (jobs.FEED_OFF,)
        )
        conn.execute("UPDATE jobs SET status = 'no longer available', status_reason = ?", (jobs.FEED_OFF,))
    jobs.save(conn, FEED, [], ROLES, LATER, reason=jobs.NOT_IN_FEED)
    assert rows(conn, STATE) == [GONE_FROM_FEED]
    assert conn.execute("SELECT unlisted_on, unlisted_reason FROM job_sources").fetchall() == [
        ("2026-10-20", jobs.NOT_IN_FEED)]  # fmt: skip


# A company page that carries a Greenhouse job id (?gh_jid=) is the same job as the board's own entry

PAGE = "https://careers.acme.example/jobs/ml-intern?gh_jid=123&utm_source=x"


def page_job(**changes):
    """What Simplify lists: the company's own page, with no text of its own."""
    return simplify_job(**{"url": PAGE, "title": "ML Intern (Summer)", "locations": ["Remote"]} | changes)


def board_job(**changes):
    return job(description="Train models.", title="Machine Learning Engineer", **changes)


@pytest.mark.parametrize("board_first", [False, True])
def test_a_company_page_with_the_boards_job_id_merges_with_the_board_job_in_either_order(conn, board_first):
    steps = [(SIMPLIFY, page_job()), ("greenhouse:acme", board_job())]
    for source, found in reversed(steps) if board_first else steps:
        jobs.save(conn, source, [found], ROLES, NOW)
    assert len(rows(conn)) == 1
    assert rows(conn, "description")[0][0] == "Train models."
    jobs.save(conn, "greenhouse:acme", [board_job()], ROLES, LATER)  # running again
    jobs.save(conn, SIMPLIFY, [page_job()], ROLES, LATER)
    assert len(rows(conn)) == 1 and conn.execute("SELECT count(*) FROM job_sources").fetchone()[0] == 2


BOARD_LINK = "https://job-boards.greenhouse.io/acme/jobs/123"


def links(conn):
    return [row[0] for row in conn.execute("SELECT apply_url FROM jobs ORDER BY id")]


def test_a_board_job_that_joined_a_company_page_takes_the_boards_own_link_and_can_be_filled(conn):
    jobs.save(conn, SIMPLIFY, [page_job()], ROLES, NOW)
    jobs.save(conn, "greenhouse:acme", [board_job()], ROLES, LATER)
    assert links(conn) == [BOARD_LINK]
    found = dict(
        zip(
            ("apply_url", "open_manually_only"),
            conn.execute("SELECT apply_url, open_manually_only FROM jobs").fetchone(),
            strict=True,
        )
    )
    assert fills.form_address(found) is not None  # Open and fill and Read the form work again


def test_the_page_entry_saved_again_joins_the_same_job_and_never_moves_the_link_back(conn):
    jobs.save(conn, SIMPLIFY, [page_job()], ROLES, NOW)
    jobs.save(conn, "greenhouse:acme", [board_job()], ROLES, LATER)
    jobs.save(conn, SIMPLIFY, [page_job()], ROLES, LATER)
    assert len(rows(conn)) == 1 and links(conn) == [BOARD_LINK]


def test_a_whole_second_collection_in_the_order_page_then_board_changes_nothing(conn):
    for source, found in ((SIMPLIFY, page_job()), ("greenhouse:acme", board_job())):
        jobs.save(conn, source, [found], ROLES, NOW)
    again = [
        jobs.save(conn, source, [found], ROLES, LATER)
        for source, found in ((SIMPLIFY, page_job()), ("greenhouse:acme", board_job()))
    ]
    assert len(rows(conn)) == 1 and links(conn) == [BOARD_LINK]
    assert all(counts.new == 0 for counts in again)


def test_another_site_naming_the_company_and_the_id_never_keeps_the_job_on_its_link(conn):
    jobs.save(conn, SIMPLIFY, [page_job(url="https://evil.example/apply?gh_jid=123")], ROLES, NOW)
    jobs.save(conn, "greenhouse:acme", [board_job()], ROLES, LATER)
    assert links(conn) == [BOARD_LINK]


def test_a_job_merged_the_wrong_way_before_is_repaired_by_the_next_collection(conn):
    jobs.save(conn, SIMPLIFY, [page_job()], ROLES, NOW)
    jobs.save(conn, "greenhouse:acme", [board_job()], ROLES, NOW)
    with conn:
        conn.execute("UPDATE jobs SET apply_url = ?", (PAGE,))  # as an earlier version left it
    jobs.save(conn, "greenhouse:acme", [board_job()], ROLES, LATER)
    assert links(conn) == [BOARD_LINK]


def test_a_link_another_job_already_holds_is_never_taken_and_nothing_breaks(conn):
    jobs.save(conn, SIMPLIFY, [page_job()], ROLES, NOW)
    jobs.save(conn, "greenhouse:acme", [board_job()], ROLES, NOW)
    with conn:
        conn.execute("UPDATE jobs SET apply_url = ?", (PAGE,))
    other = simplify_job(source_job_id="s-9", title="Another Role", url=BOARD_LINK, locations=["Remote"])
    jobs.save(conn, SIMPLIFY, [other], ROLES, NOW)  # another job now holds the board's link (apply_url is UNIQUE)
    jobs.save(conn, "greenhouse:acme", [board_job()], ROLES, LATER)
    assert PAGE in links(conn) and links(conn).count(BOARD_LINK) == 1


def twin_page(gh_jid, **changes):
    """A list entry with the board postings' company, title and places: only its id tells the postings apart."""
    url = f"https://careers.acme.example/jobs/ml?gh_jid={gh_jid}"
    return simplify_job(url=url, title="Machine Learning Engineer", locations=["San Francisco, CA"], **changes)


def two_postings():
    return [board_job(), board_job(source_job_id="124", url="https://job-boards.greenhouse.io/acme/jobs/124")]


@pytest.mark.parametrize("feed_first", [True, False])
def test_a_feed_entry_naming_another_posting_never_joins_a_saved_posting_in_either_order(conn, feed_first):
    named = "https://acme.example/careers/ml?gh_jid=124"
    steps = [("greenhouse:acme", board_job()), (FEED, feed_job(source_job_id=named, url=named, locations=[]))]
    for source, found in steps[::-1] if feed_first else steps:
        jobs.save(conn, source, [found], ROLES, NOW)
    assert len(rows(conn)) == 2


@pytest.mark.parametrize("page_first", [True, False])
def test_a_page_for_posting_124_and_a_board_listing_123_and_124_stay_two_fillable_jobs(conn, page_first):
    steps = [(SIMPLIFY, twin_page("124")), ("greenhouse:acme", None)]
    for source, found in steps if page_first else steps[::-1]:
        jobs.save(conn, source, [found] if found else two_postings(), ROLES, NOW)
    jobs.save(conn, SIMPLIFY, [twin_page("124")], ROLES, LATER)  # running again changes nothing
    jobs.save(conn, "greenhouse:acme", two_postings(), ROLES, LATER)
    held = "SELECT source_job_id, job_id FROM job_sources WHERE source = 'greenhouse:acme' ORDER BY source_job_id"
    (_, id_123), (_, id_124) = conn.execute(held).fetchall()
    assert id_123 != id_124 and len(rows(conn)) == 2
    link = "SELECT apply_url FROM jobs WHERE id = ?"
    assert conn.execute(link, (id_123,)).fetchone()[0] == BOARD_LINK  # 123 can be read and filled


@pytest.mark.parametrize("page_first", [True, False])
def test_a_list_entry_naming_a_posting_that_is_not_the_boards_never_takes_it_over(conn, page_first):
    steps = [(SIMPLIFY, twin_page("999")), ("greenhouse:acme", board_job())]
    for source, found in steps if page_first else steps[::-1]:
        jobs.save(conn, source, [found], ROLES, NOW)
    assert len(rows(conn)) == 2 and BOARD_LINK in links(conn)


def test_a_saved_job_with_two_greenhouse_entries_still_accepts_a_newcomer_naming_either_id(conn):
    jobs.save(conn, "greenhouse:acme", two_postings()[:1], ROLES, NOW)
    with conn:  # one job, legitimately both postings (as an earlier join could leave it)
        conn.execute(
            "INSERT INTO job_sources (job_id, source, source_job_id, listed) VALUES (1, 'greenhouse:acme', '124', 1)"
        )
    for number, source in (("123", SIMPLIFY), ("124", "simplify:Other-List")):  # one list's entries never share a job
        jobs.save(conn, source, [twin_page(number, source=source, source_job_id=f"s-{number}")], ROLES, NOW)
    assert len(rows(conn)) == 1


def test_the_link_repair_clears_the_open_by_hand_flag_and_leaves_jobs_that_are_not_free_alone(conn):
    jobs.save(conn, SIMPLIFY, [page_job()], ROLES, NOW)
    jobs.save(conn, "greenhouse:acme", [board_job()], ROLES, NOW)
    with conn:
        conn.execute("UPDATE jobs SET apply_url = ?, open_manually_only = 1", (PAGE,))
    jobs.save(conn, "greenhouse:acme", [board_job()], ROLES, LATER)
    assert one_row(conn, "SELECT apply_url, open_manually_only FROM jobs") == (BOARD_LINK, 0)
    for turned_off in ("status = 'closed'", "not_interested = 1"):
        with conn:
            conn.execute(f"UPDATE jobs SET apply_url = ?, {turned_off}", (PAGE,))  # noqa: S608 (test values)
        jobs.save(conn, "greenhouse:acme", [board_job()], ROLES, LATER)
        assert links(conn) == [PAGE]
        with conn:
            conn.execute("UPDATE jobs SET status = 'open', not_interested = 0")


def one_row(conn, sql):
    return conn.execute(sql).fetchone()


def test_a_link_naming_another_posting_is_never_replaced_by_this_boards(conn):
    jobs.save(conn, SIMPLIFY, [page_job()], ROLES, NOW)
    jobs.save(conn, "greenhouse:acme", [board_job()], ROLES, NOW)
    other = PAGE.replace("gh_jid=123", "gh_jid=999")
    with conn:
        conn.execute("UPDATE jobs SET apply_url = ?", (other,))
    jobs.save(conn, "greenhouse:acme", [board_job()], ROLES, LATER)
    assert links(conn) == [other]


def test_a_job_you_added_keeps_its_own_link(conn):
    jobs.save(conn, SIMPLIFY, [page_job()], ROLES, NOW)
    jobs.save(conn, "greenhouse:acme", [board_job()], ROLES, NOW)
    with conn:
        conn.execute("UPDATE jobs SET apply_url = ?, added_by_you = 1", (PAGE,))
    jobs.save(conn, "greenhouse:acme", [board_job()], ROLES, LATER)
    assert links(conn) == [PAGE]


# A job in Ready by its finished resume alone (no Tracker card, nothing sent) is repaired the same way

FINISHED_RESUME = """INSERT INTO preparations (job_id, kind, version, sources, writer, status, draft, created_on)
    VALUES (1, 'resume', 1, '[]', '{}', 'done', '{}', 'now')"""
RECORD = """INSERT INTO submissions (job_id, submitted_on, saved_on, how, address, fields, files)
    VALUES (1, '2026-10-20', 'then', 'by hand', 'x', '[]', '[]')"""
CARD = "INSERT INTO tracker (job_id, stage, round, applied_on, changed_on) VALUES (1, ?, ?, ?, 'then')"


def wrong_merge_in_ready(conn):
    """A page and its board posting merged the old way (the job kept the page's link), then a finished resume."""
    jobs.save(conn, SIMPLIFY, [page_job()], ROLES, NOW)
    jobs.save(conn, "greenhouse:acme", [board_job()], ROLES, NOW)
    with conn:
        conn.execute("UPDATE jobs SET apply_url = ?", (PAGE,))  # as an earlier version left it
        conn.execute(FINISHED_RESUME)


def test_a_job_in_ready_by_its_finished_resume_alone_is_repaired_and_keeps_all_it_has(conn):
    wrong_merge_in_ready(conn)
    with conn:
        conn.execute("INSERT INTO ai_scores (job_id, model, score, resume, scored_on) VALUES (1, 'm', 80, 'fp', 'now')")
        conn.execute("UPDATE jobs SET for_computer = 1")
    kept = """SELECT j.id, j.match_key, j.for_computer, s.score, s.changed, p.version, p.status
        FROM jobs j JOIN ai_scores s ON s.job_id = j.id JOIN preparations p ON p.job_id = j.id"""
    before = one_row(conn, kept)
    jobs.save(conn, "greenhouse:acme", [board_job()], ROLES, LATER)
    assert links(conn) == [BOARD_LINK] and one_row(conn, kept) == before
    repaired = rows(conn, "*")
    jobs.save(conn, "greenhouse:acme", [board_job()], ROLES, LATER)  # running again changes nothing
    assert rows(conn, "*") == repaired
    jobs.save(conn, SIMPLIFY, [page_job()], ROLES, LATER)  # and the page's own entry never moves the link back
    assert links(conn) == [BOARD_LINK] and one_row(conn, kept) == before


def card(stage):
    """A Tracker card in `stage`; one in Ready is a card moved back there."""
    return CARD, (stage, "1" if stage == "interview" else None, None if stage == "ready" else "2026-10-20")


@pytest.mark.parametrize(
    ("sql", "values"),
    [
        *map(card, tracker.STAGES),
        (RECORD, ()),
        ("UPDATE jobs SET not_interested = 1", ()),
        ("UPDATE jobs SET status = 'closed'", ()),
        ("UPDATE jobs SET added_by_you = 1", ()),
    ],
)
def test_a_job_with_a_tracker_card_or_a_record_or_turned_down_closed_or_yours_keeps_its_link(conn, sql, values):
    wrong_merge_in_ready(conn)
    with conn:
        conn.execute(sql, values)
    jobs.save(conn, "greenhouse:acme", [board_job()], ROLES, LATER)
    assert links(conn) == [PAGE]


def test_a_job_in_ready_never_takes_a_link_another_job_holds(conn):
    wrong_merge_in_ready(conn)
    other = simplify_job(source_job_id="s-9", title="Another Role", url=BOARD_LINK, locations=["Remote"])
    jobs.save(conn, SIMPLIFY, [other], ROLES, NOW)  # another job now holds the board's link (apply_url is UNIQUE)
    jobs.save(conn, "greenhouse:acme", [board_job()], ROLES, LATER)
    assert links(conn) == [PAGE, BOARD_LINK]


def test_a_job_in_ready_whose_link_names_another_posting_keeps_it(conn):
    wrong_merge_in_ready(conn)
    other = PAGE.replace("gh_jid=123", "gh_jid=999")
    with conn:
        conn.execute("UPDATE jobs SET apply_url = ?", (other,))
    jobs.save(conn, "greenhouse:acme", [board_job()], ROLES, LATER)
    assert links(conn) == [other]


def test_a_job_in_ready_only_on_a_feed_still_never_gives_way_to_a_board(conn):
    jobs.save(conn, FEED, [feed_job()], ROLES, NOW)
    with conn:
        conn.execute(FINISHED_RESUME)
    jobs.save(conn, "greenhouse:acme", [board_job()], ROLES, LATER)
    assert links(conn) == [LISTING, BOARD_LINK]  # two jobs: joins and a feed's take-over still need a free job


def test_a_feed_job_naming_another_posting_never_pairs_with_the_boards_posting_by_name(conn):
    named = "https://acme.example/careers/ml?gh_jid=124"
    jobs.save(conn, FEED, [feed_job(source_job_id=named, url=named, locations=[])], ROLES, NOW)
    jobs.save(conn, "greenhouse:acme", [board_job(locations=["New York, NY"])], ROLES, LATER)
    assert len(rows(conn)) == 2  # posting 123 is not 124


def test_of_two_feed_jobs_with_one_name_the_one_naming_no_posting_still_wins(conn):
    named = "https://acme.example/careers/ml?gh_jid=124"
    plain = "https://remoteok.com/remote-jobs/acme-2"
    both = [
        feed_job(source_job_id=named, url=named, locations=[]),
        feed_job(source_job_id=plain, url=plain, locations=[]),
    ]
    jobs.save(conn, FEED, both, ROLES, NOW)  # one list, so both stay listed
    jobs.save(conn, "greenhouse:acme", [board_job(locations=["New York, NY"])], ROLES, LATER)
    held = "SELECT job_id FROM job_sources WHERE source = 'greenhouse:acme'"
    assert conn.execute(held).fetchall() == [(2,)] and len(rows(conn)) == 2


def test_two_feed_jobs_with_one_name_and_no_ids_anywhere_still_join_the_older(conn):
    first, second = "https://remoteok.com/remote-jobs/acme-1", "https://remoteok.com/remote-jobs/acme-2"
    both = [
        feed_job(source_job_id=first, url=first, locations=[]),
        feed_job(source_job_id=second, url=second, locations=[]),
    ]
    jobs.save(conn, FEED, both, ROLES, NOW)
    jobs.save(conn, "greenhouse:acme", [board_job(locations=["New York, NY"])], ROLES, LATER)
    assert conn.execute("SELECT job_id FROM job_sources WHERE source = 'greenhouse:acme'").fetchall() == [(1,)]


def test_a_longer_or_different_id_is_not_the_same_job(conn):
    jobs.save(conn, SIMPLIFY, [page_job(url=PAGE.replace("123", "1234"))], ROLES, NOW)
    jobs.save(conn, "greenhouse:acme", [board_job()], ROLES, NOW)
    jobs.save(conn, SIMPLIFY, [page_job(source_job_id="s-2", url=PAGE.replace("gh_jid", "other_jid"))], ROLES, NOW)
    assert len(rows(conn)) == 3


@pytest.mark.parametrize("value", ["12a", "", "1" * 21, "-1", "１２３"])
def test_only_plain_digits_are_taken_as_the_id(value):
    assert gh_jid_of(f"https://careers.acme.example/jobs?gh_jid={value}") is None
    assert gh_jid_of("https://careers.acme.example/jobs?gh_jid=123&gh_jid=999") == "123"


def test_with_two_saved_pages_carrying_the_same_id_the_board_job_joins_the_oldest_every_time(conn):
    other = page_job(
        source_job_id="s-2", url="https://careers.other.example/apply?gh_jid=123", title="ML Intern (Fall)"
    )
    jobs.save(conn, SIMPLIFY, [page_job(source_job_id="s-1"), other], ROLES, NOW)  # one list: both stay open
    assert len(rows(conn)) == 2
    for _ in range(2):
        jobs.save(conn, "greenhouse:acme", [board_job()], ROLES, LATER)
    assert len(rows(conn)) == 2
    assert [row[0] for row in conn.execute("SELECT job_id FROM job_sources WHERE source = 'greenhouse:acme'")] == [1]


def test_a_description_that_has_text_is_never_blanked_by_a_page_without_text(conn):
    jobs.save(conn, "greenhouse:acme", [board_job()], ROLES, NOW)
    jobs.save(conn, SIMPLIFY, [page_job()], ROLES, LATER)
    assert rows(conn, "description") == [("Train models.",)]


def test_a_page_s_greenhouse_id_is_looked_up_by_the_entries_key_not_by_reading_every_entry(conn):
    plan = [row[3] for row in conn.execute(f"EXPLAIN QUERY PLAN {jobs.GH_BY_ID}", ("123", SIMPLIFY))]
    assert plan[0] == "SEARCH s USING INDEX sqlite_autoindex_job_sources_1 (source>? AND source<?)"
    assert [step for step in plan if step.startswith("SCAN")] == []


def test_a_board_s_new_jobs_read_the_saved_links_once_per_collection(conn):
    jobs.save(conn, SIMPLIFY, [page_job()], ROLES, NOW)
    said = []
    conn.set_trace_callback(said.append)
    jobs.save(conn, "greenhouse:acme", [board_job(source_job_id=str(n)) for n in range(100, 130)], ROLES, LATER)
    conn.set_trace_callback(None)
    assert sum(sql == jobs.GH_LINKED for sql in said) == 1
    assert len(rows(conn)) == 30  # board job 123 joined the page; the 29 others are new
    assert conn.execute("SELECT job_id FROM job_sources WHERE source_job_id = '123'").fetchone() == (1,)


@pytest.mark.parametrize("board_first", [True, False])
def test_a_link_with_a_board_s_id_from_another_company_never_joins_the_board_s_job_in_either_order(conn, board_first):
    crafted = page_job(company="Evil Corp", url="https://evil.example/apply?gh_jid=123", sponsorship="offers")
    steps = [("greenhouse:acme", board_job(sponsorship="no")), (SIMPLIFY, crafted)]
    for source, found in steps if board_first else reversed(steps):
        jobs.save(conn, source, [found], ROLES, NOW)
    assert sorted(rows(conn, "company, sponsorship, apply_url")) == [
        ("Acme", "no", "https://job-boards.greenhouse.io/acme/jobs/123"),
        ("Evil Corp", "offers", "https://evil.example/apply?gh_jid=123"),
    ]


@pytest.mark.parametrize("mark", ["added_by_you = 1", "not_interested = 1"])
def test_a_feed_link_with_a_board_s_id_never_joins_a_job_you_added_or_turned_down(conn, mark):
    jobs.save(conn, "greenhouse:acme", [board_job()], ROLES, NOW)
    with conn:
        conn.execute(f"UPDATE jobs SET {mark}")  # noqa: S608 (test values)
    listing = "https://acme.example/careers/ml?gh_jid=123"
    jobs.save(conn, FEED, [feed_job(source_job_id=listing, url=listing, salary="$1")], ROLES, LATER)
    assert rows(conn, "salary") == [(None,), ("$1",)]


@pytest.mark.parametrize("mark", ["added_by_you = 1", "not_interested = 1"])
def test_a_board_s_posting_never_joins_a_saved_page_you_added_or_turned_down(conn, mark):
    jobs.save(conn, SIMPLIFY, [page_job()], ROLES, NOW)
    with conn:
        conn.execute(f"UPDATE jobs SET {mark}")  # noqa: S608 (test values)
    jobs.save(conn, "greenhouse:acme", [board_job()], ROLES, LATER)
    assert rows(conn, "description") == [(None,), ("Train models.",)]  # the real posting is its own job, shown


@pytest.mark.parametrize("board_first", [True, False])
def test_a_page_naming_the_company_another_way_still_joins_a_free_board_job_in_either_order(conn, board_first):
    steps = [("greenhouse:acme", board_job()), (SIMPLIFY, page_job(company="ACME."))]
    for source, found in steps if board_first else reversed(steps):
        jobs.save(conn, source, [found], ROLES, NOW)
    assert rows(conn, "company, description") == [("ACME.", "Train models.")]


@pytest.mark.parametrize("board_first", [True, False])
def test_a_job_with_no_company_name_never_joins_through_a_link(conn, board_first):
    steps = [("greenhouse:acme", board_job(company="")), (SIMPLIFY, page_job(company=" "))]
    for source, found in steps if board_first else reversed(steps):
        jobs.save(conn, source, [found], ROLES, NOW)
    assert len(rows(conn)) == 2


def test_two_postings_of_one_board_never_land_on_one_job_through_a_saved_link(conn):
    listing = "https://acme.example/careers/ml?gh_jid=124"
    jobs.save(conn, FEED, [feed_job(source_job_id=listing, url=listing, locations=[])], ROLES, NOW)
    postings = [board_job(locations=["New York, NY"]), board_job(source_job_id="124")]  # same name, but 123 is not 124
    jobs.save(conn, "greenhouse:acme", postings, ROLES, LATER)
    held = "SELECT job_id FROM job_sources WHERE source = 'greenhouse:acme' ORDER BY source_job_id"
    assert [row[0] for row in conn.execute(held)] == [2, 1]  # 123 is its own job; 124 joins the feed job that names it


def test_two_entries_of_one_list_carrying_one_board_id_never_both_join_the_board_job(conn):
    jobs.save(conn, "greenhouse:acme", [board_job()], ROLES, NOW)
    other = page_job(source_job_id="s-2", url="https://careers.acme.example/apply?gh_jid=123")
    jobs.save(conn, SIMPLIFY, [page_job(), other], ROLES, LATER)
    held = "SELECT job_id FROM job_sources WHERE source = ? ORDER BY source_job_id"
    assert [row[0] for row in conn.execute(held, (SIMPLIFY,))] == [1, 2]


# A board's own posting that joins a list's job by name and places gives the job its link; each entry keeps the link
# and title it gave ("also listed at")

CAREERS = "https://careers.acme.example/jobs/ml-engineer"
LIST_TITLE = "MACHINE LEARNING ENGINEER"  # the board's title in other capitals: the same name
OTHER_LIST = "simplify:New-Grad-Positions"


def list_job(**changes):
    """A list's entry for job(): the same company, title and places, linked to the company's own site."""
    return simplify_job(**{"url": CAREERS, "title": LIST_TITLE} | changes)


def entry_links(conn):
    return conn.execute("SELECT source, url, title FROM job_sources ORDER BY source, source_job_id").fetchall()


@pytest.mark.parametrize("list_link", [CAREERS, "https://simplify.jobs/p/ml-engineer"])
@pytest.mark.parametrize("board_first", [False, True])
def test_the_boards_posting_gives_the_job_its_link_in_either_order_and_each_entry_keeps_its_own(
    conn, board_first, list_link
):
    steps = [(SIMPLIFY, list_job(url=list_link)), ("greenhouse:acme", job())]
    for source, found in steps[::-1] if board_first else steps:
        jobs.save(conn, source, [found], ROLES, NOW)
    assert rows(conn, "apply_url, open_manually_only") == [(BOARD_LINK, 0)]  # its form can be read and filled
    assert entry_links(conn) == [("greenhouse:acme", BOARD_LINK, job().title), (SIMPLIFY, list_link, LIST_TITLE)]


@pytest.mark.parametrize("kind", ["lever", "ashby"])
def test_a_lever_or_ashby_posting_gives_its_link_too(conn, kind):
    jobs.save(conn, SIMPLIFY, [list_job()], ROLES, NOW)
    jobs.save(conn, f"{kind}:acme", [job(source=f"{kind}:acme", source_job_id="abc")], ROLES, LATER)
    assert links(conn) == [jobs.BOARDS[kind].JOB_LINK.format("acme", "abc")]


@pytest.mark.parametrize("board_first", [False, True])
def test_reading_the_list_and_the_board_again_changes_nothing(conn, board_first):
    steps = [(SIMPLIFY, list_job()), ("greenhouse:acme", job())]
    steps = steps[::-1] if board_first else steps
    for source, found in steps:
        jobs.save(conn, source, [found], ROLES, NOW)
    before = rows(conn, "*"), entry_links(conn)
    again = [jobs.save(conn, source, [found], ROLES, NOW) for source, found in steps]
    assert (rows(conn, "*"), entry_links(conn)) == before
    assert [(counts.new, counts.updated) for counts in again] == [(0, 0), (0, 0)]


@pytest.mark.parametrize(
    ("sql", "values"),
    [
        card("applied"),
        card("ready"),
        (FINISHED_RESUME, ()),
        (RECORD, ()),
        ("UPDATE jobs SET added_by_you = 1", ()),
        ("UPDATE jobs SET not_interested = 1", ()),
    ],
    ids=["applied", "moved back to ready", "finished resume", "submitted", "added by you", "not interested"],
)
def test_a_job_on_the_tracker_in_ready_sent_yours_or_turned_down_keeps_the_lists_link(conn, sql, values):
    jobs.save(conn, SIMPLIFY, [list_job()], ROLES, NOW)
    with conn:
        conn.execute(sql, values)
    jobs.save(conn, "greenhouse:acme", [job()], ROLES, LATER)
    assert links(conn) == [CAREERS] and len(entry_links(conn)) == 2  # joined as before, its link untouched


def test_a_board_link_another_job_holds_is_never_taken(conn):
    jobs.save(conn, SIMPLIFY, [list_job()], ROLES, NOW)
    with conn:
        conn.execute("UPDATE jobs SET not_interested = 1")
    jobs.save(conn, "greenhouse:acme", [job()], ROLES, NOW)  # joins, but a turned-down job keeps its link
    jobs.save(conn, OTHER_LIST, [simplify_job(source=OTHER_LIST, locations=["New York, NY"])], ROLES, NOW)
    with conn:
        conn.execute("UPDATE jobs SET not_interested = 0")
    jobs.save(conn, "greenhouse:acme", [job()], ROLES, LATER)  # another job now holds the board's link
    assert links(conn) == [CAREERS, BOARD_LINK]


def test_a_list_entry_linking_to_the_board_is_not_the_boards_own_posting(conn):
    jobs.save(conn, SIMPLIFY, [list_job()], ROLES, NOW)
    jobs.save(conn, OTHER_LIST, [simplify_job(source=OTHER_LIST)], ROLES, NOW)  # its link is the board's
    assert links(conn) == [CAREERS] and len(entry_links(conn)) == 2
    jobs.save(conn, "greenhouse:acme", [job()], ROLES, LATER)  # the board's own posting
    assert links(conn) == [BOARD_LINK]


def test_a_board_posting_renamed_since_it_joined_leaves_the_lists_link_alone(conn):
    jobs.save(conn, SIMPLIFY, [list_job()], ROLES, NOW)
    with conn:
        conn.execute("UPDATE jobs SET not_interested = 1")
    jobs.save(conn, "greenhouse:acme", [job()], ROLES, NOW)  # joined by name and places while turned down
    with conn:
        conn.execute("UPDATE jobs SET not_interested = 0")
    jobs.save(conn, "greenhouse:acme", [job(title="Senior Machine Learning Engineer")], ROLES, LATER)
    assert links(conn) == [CAREERS]  # joined by its id now, not by name and places


def test_a_list_link_to_another_board_posting_is_never_replaced(conn):
    lever = "https://jobs.lever.co/acme/abc"  # where that list's form is read and filled
    jobs.save(conn, SIMPLIFY, [list_job(url=lever)], ROLES, NOW)
    jobs.save(conn, "greenhouse:acme", [job()], ROLES, LATER)
    assert links(conn) == [lever] and len(entry_links(conn)) == 2


def test_two_board_postings_sharing_name_and_places_leave_the_lists_link_alone(conn):
    second = "https://job-boards.greenhouse.io/acme/jobs/124"
    jobs.save(conn, SIMPLIFY, [list_job()], ROLES, NOW)
    for when in (NOW, LATER):  # which of the two is the list's entry can't be told, so neither takes its link
        jobs.save(conn, "greenhouse:acme", [job(), job(source_job_id="124", url=second)], ROLES, when)
    assert links(conn) == [CAREERS, second]


def test_an_old_list_entry_with_no_link_yet_keeps_the_jobs_link_until_the_list_is_read_again(conn):
    jobs.save(conn, SIMPLIFY, [list_job()], ROLES, NOW)
    with conn:
        conn.execute("UPDATE job_sources SET url = NULL, title = NULL")  # as saved before version 29
    jobs.save(conn, "greenhouse:acme", [job()], ROLES, NOW)
    assert links(conn) == [CAREERS]  # the old link would be lost
    jobs.save(conn, SIMPLIFY, [list_job()], ROLES, LATER)
    jobs.save(conn, "greenhouse:acme", [job()], ROLES, LATER)
    assert links(conn) == [BOARD_LINK] and entry_links(conn)[1] == (SIMPLIFY, CAREERS, LIST_TITLE)


def test_an_interrupted_save_keeps_the_lists_link_and_the_next_run_gives_the_boards(conn, monkeypatch):
    jobs.save(conn, SIMPLIFY, [list_job()], ROLES, NOW)

    def disk_full(*args):
        raise sqlcipher3.OperationalError("database or disk is full")

    with monkeypatch.context() as broken:
        broken.setattr(jobs, "_refresh_status", disk_full)
        with pytest.raises(sqlcipher3.OperationalError):
            jobs.save(conn, "greenhouse:acme", [job()], ROLES, LATER)
    assert links(conn) == [CAREERS] and entry_links(conn) == [(SIMPLIFY, CAREERS, LIST_TITLE)]
    jobs.save(conn, "greenhouse:acme", [job()], ROLES, LATER)
    assert links(conn) == [BOARD_LINK]


def test_a_job_only_on_a_feed_still_takes_the_boards_link_and_key_as_before(conn):
    jobs.save(conn, FEED, [feed_job(title=LIST_TITLE)], ROLES, NOW)
    jobs.save(conn, "greenhouse:acme", [job()], ROLES, LATER)
    assert rows(conn, "apply_url, match_key, open_manually_only") == [(BOARD_LINK, jobs.match_key(job()), 0)]
    assert entry_links(conn) == [(FEED, LISTING, LIST_TITLE), ("greenhouse:acme", BOARD_LINK, job().title)]


LONG = "word " * 30_000  # 150,000 characters


@pytest.mark.parametrize("make", [job, feed_job])
def test_a_long_text_from_a_board_or_a_feed_is_cut_at_a_space_and_marked(conn, make):
    found = make(description=LONG)
    jobs.save(conn, found.source, [found], ROLES, NOW)
    [(text,)] = rows(conn, "description")
    kept = text.removesuffix(jobs.CUT_NOTE)
    assert len(text) <= jobs.MAX_TEXT and text.endswith(jobs.CUT_NOTE)
    assert kept.endswith("word") and LONG.startswith(kept)  # cut between two words, nothing changed before it


@pytest.mark.parametrize(
    ("text", "saved"),
    [
        ("x" * jobs.MAX_TEXT, "x" * jobs.MAX_TEXT),  # up to the cap: kept whole
        ("x" * (jobs.MAX_TEXT + 1), "x" * (jobs.MAX_TEXT - len(jobs.CUT_NOTE)) + jobs.CUT_NOTE),  # no space: at the cap
    ],
)
def test_text_up_to_the_cap_is_whole_and_text_with_no_space_is_cut_at_the_cap(conn, text, saved):
    jobs.save(conn, "greenhouse:acme", [job(description=text)], ROLES, NOW)
    assert rows(conn, "description") == [(saved,)]


def test_text_you_pasted_is_never_cut(conn):
    link = "https://acme.example/jobs/1"
    jobs.save(conn, "manual", [job(source="manual", source_job_id=link, url=link, description=LONG)], ROLES, NOW,
              complete=False, chosen=True)  # fmt: skip
    assert rows(conn, "description") == [(LONG,)]


def test_a_long_text_saved_before_the_cap_is_never_cut_and_the_same_text_changes_nothing(conn):
    jobs.save(conn, "greenhouse:acme", [job()], ROLES, NOW)
    with conn:
        conn.execute("UPDATE jobs SET description = ?", (LONG,))  # as a save from before the cap left it
    assert jobs.save(conn, "greenhouse:acme", [job(description=LONG)], ROLES, LATER).updated == 0
    assert rows(conn, "description") == [(LONG,)]
    jobs.save(conn, "greenhouse:acme", [job(description="Short now.")], ROLES, LATER)
    assert rows(conn, "description") == [("Short now.",)]  # a real change of text still replaces it


def test_a_cut_text_read_again_changes_nothing(conn):
    jobs.save(conn, "greenhouse:acme", [job(description=LONG)], ROLES, NOW)
    assert jobs.save(conn, "greenhouse:acme", [job(description=LONG)], ROLES, LATER).updated == 0


PAY_COLUMNS = "salary_min, salary_max, salary_currency, salary_period, salary_yearly"
YEARLY = Pay(85000.0, 120000.0, "USD", "year")
OTHER_YEARLY = Pay(90000.0, 95000.0, "USD", "year")


@pytest.mark.parametrize(
    ("pay", "saved"),
    [
        (YEARLY, (85000.0, 120000.0, "USD", "year", 85000.0)),  # the sort key is the low end
        (Pay(45.0, 50.0, "USD", "hour"), (45.0, 50.0, "USD", "hour", None)),  # by the hour: kept, no sort key
        (Pay(60000.0, 70000.0, "EUR", "year"), (60000.0, 70000.0, "EUR", "year", None)),  # no exchange rate
        (None, (None,) * 5),
    ],
)
def test_pay_is_saved_with_a_sort_key_only_for_a_years_pay_in_dollars(conn, pay, saved):
    jobs.save(conn, "greenhouse:acme", [job(pay=pay)], ROLES, NOW)
    assert rows(conn, PAY_COLUMNS) == [saved]


def test_the_factor_table_is_where_hourly_pay_would_get_a_yearly_key(conn, monkeypatch):
    monkeypatch.setattr(jobs, "YEARLY_FACTOR", {"year": 1, "hour": 2080})
    jobs.save(conn, "greenhouse:acme", [job(pay=Pay(45.0, 50.0, "USD", "hour"))], ROLES, NOW)
    assert rows(conn, "salary_yearly") == [(93600.0,)]


def test_pay_is_one_unit_its_owner_states_and_others_only_fill_a_gap(conn):
    jobs.save(conn, FEED, [feed_job(pay=OTHER_YEARLY)], ROLES, NOW)
    jobs.save(conn, "greenhouse:acme", [job()], ROLES, NOW)
    assert rows(conn, PAY_COLUMNS) == [(90000.0, 95000.0, "USD", "year", 90000.0)]  # the board has none: the feed's
    jobs.save(conn, "greenhouse:acme", [job(pay=Pay(85000.0, 120000.0, "EUR", "year"))], ROLES, LATER)
    assert rows(conn, PAY_COLUMNS) == [(85000.0, 120000.0, "EUR", "year", None)]  # the owner's, whole: no key left
    jobs.save(conn, FEED, [feed_job(pay=OTHER_YEARLY)], ROLES, LATER)
    assert rows(conn, PAY_COLUMNS) == [(85000.0, 120000.0, "EUR", "year", None)]  # a feed never replaces the owner's


def test_a_source_with_no_figure_never_clears_one(conn):
    jobs.save(conn, "greenhouse:acme", [job(pay=YEARLY)], ROLES, NOW)
    assert jobs.save(conn, "greenhouse:acme", [job()], ROLES, LATER).updated == 0
    jobs.save(conn, SIMPLIFY, [simplify_job(url=job().url)], ROLES, LATER)
    assert rows(conn, PAY_COLUMNS) == [(85000.0, 120000.0, "USD", "year", 85000.0)]


def stage_a_checked(conn):
    with conn:
        conn.execute(
            "INSERT INTO stage_a (job_id, setup, keywords, job_skills, shared_skills, meaning, title_only, passed, "
            "checked_on) SELECT id, 'fp', '[]', 0, '[]', 0.5, 0, 1, 'now' FROM jobs"
        )


def test_new_pay_counts_as_an_update_and_never_sends_the_job_back_to_scoring(conn):
    jobs.save(conn, "greenhouse:acme", [job(pay=YEARLY)], ROLES, NOW)
    stage_a_checked(conn)
    assert jobs.save(conn, "greenhouse:acme", [job(pay=OTHER_YEARLY)], ROLES, LATER).updated == 1
    assert rows(conn, "salary_min") == [(90000.0,)]
    assert conn.execute("SELECT changed FROM stage_a").fetchall() == [(0,)]


def test_a_keyword_past_the_cap_still_matches_since_your_roles_read_the_whole_text(conn):
    text = "x " * 60_000 + "You will use RL daily."  # the keyword sits after the first 100,000 characters
    assert jobs.save(conn, "greenhouse:acme", [job(title="Data Engineer", description=text)], ROLES, NOW).new == 1
    assert rows(conn, "description")[0][0].endswith(jobs.CUT_NOTE)


LINE = "USD 85,000–120,000 per year salary"


@pytest.mark.parametrize(
    "new_line",
    ["$80K – $120K and a second tier", "USD 85,000–120,000 per semester"],  # Ashby's second tier; Lever's unknown word
)
def test_the_owners_new_line_with_no_figure_clears_its_old_figures(conn, new_line):
    jobs.save(conn, "greenhouse:acme", [job(salary=LINE, pay=YEARLY)], ROLES, NOW)
    assert jobs.save(conn, "greenhouse:acme", [job(salary=new_line)], ROLES, LATER).updated == 1
    assert rows(conn, f"salary, {PAY_COLUMNS}") == [(new_line, *(None,) * 5)]


def test_the_owners_same_line_with_no_figure_keeps_the_figures(conn):
    jobs.save(conn, "greenhouse:acme", [job(salary=LINE, pay=YEARLY)], ROLES, NOW)
    assert jobs.save(conn, "greenhouse:acme", [job(salary=LINE)], ROLES, LATER).updated == 0
    assert rows(conn, "salary_min") == [(85000.0,)]


def test_a_feeds_figures_give_way_to_the_owner_boards_new_line(conn):
    jobs.save(conn, FEED, [feed_job(salary="USD 90,000–95,000 per year", pay=OTHER_YEARLY)], ROLES, NOW)
    jobs.save(conn, "greenhouse:acme", [job(salary="$150K - $200K")], ROLES, LATER)
    assert rows(conn, f"salary, {PAY_COLUMNS}") == [("$150K - $200K", *(None,) * 5)]


def test_a_feeds_figures_never_go_under_the_owner_boards_line(conn):
    jobs.save(conn, "greenhouse:acme", [job(salary="$150K - $200K")], ROLES, NOW)
    jobs.save(conn, FEED, [feed_job(salary="USD 90,000–95,000 per year", pay=OTHER_YEARLY)], ROLES, LATER)
    assert rows(conn, f"salary, {PAY_COLUMNS}") == [("$150K - $200K", *(None,) * 5)]


def test_a_feeds_figures_fill_a_job_with_no_line_together_with_its_line(conn):
    jobs.save(conn, "greenhouse:acme", [job()], ROLES, NOW)
    jobs.save(conn, FEED, [feed_job(salary="USD 90,000–95,000 per year", pay=OTHER_YEARLY)], ROLES, LATER)
    assert rows(conn, "salary, salary_min, salary_yearly") == [("USD 90,000–95,000 per year", 90000.0, 90000.0)]


def test_a_cut_goes_back_to_a_space_only_near_the_cap(conn):
    text = "Intro text " + "字" * 150_000  # one early space, then none: never cut down to "Intro"
    jobs.save(conn, "greenhouse:acme", [job(description=text)], ROLES, NOW)
    assert rows(conn, "description") == [(text[: jobs.MAX_TEXT - len(jobs.CUT_NOTE)] + jobs.CUT_NOTE,)]


def test_one_character_over_the_cap_is_cut_at_a_space_near_it(conn):
    text = "x" * (jobs.MAX_TEXT - 150) + " " + "x" * 150  # MAX_TEXT + 1 in all, the space 151 from the end
    jobs.save(conn, "greenhouse:acme", [job(description=text)], ROLES, NOW)
    assert rows(conn, "description") == [("x" * (jobs.MAX_TEXT - 150) + jobs.CUT_NOTE,)]


def test_a_long_text_saved_before_the_cap_stays_when_the_board_changes_it_but_stays_over_the_cap(conn):
    jobs.save(conn, "greenhouse:acme", [job()], ROLES, NOW)
    with conn:
        conn.execute("UPDATE jobs SET description = ?", (LONG,))
    jobs.save(conn, "greenhouse:acme", [job(description="changed " * 20_000)], ROLES, LATER)
    assert rows(conn, "description") == [(LONG,)]  # the accepted trade-off (Manager 9): never shortened


BOXED_ROW = ("Annual Pay Range: $165,000–$210,000 USD", 165000.0, 210000.0, "USD", "year", 165000.0)


def test_a_greenhouse_pay_box_is_saved_with_its_figures_and_reading_it_again_changes_nothing(conn):
    jobs.save(conn, "greenhouse:acme", [boxed(pay_input())], ROLES, NOW)
    assert rows(conn, f"salary, {PAY_COLUMNS}") == [BOXED_ROW]
    again = jobs.save(conn, "greenhouse:acme", [boxed(pay_input())], ROLES, LATER)
    assert (again.new, again.updated) == (0, 0)
    assert rows(conn, f"salary, {PAY_COLUMNS}") == [BOXED_ROW]


def test_a_later_greenhouse_reply_without_the_box_keeps_the_salary_and_figures(conn):
    jobs.save(conn, "greenhouse:acme", [boxed(pay_input())], ROLES, NOW)
    unboxed, _ = greenhouse.parse({"jobs": [greenhouse_job()]}, "acme")
    assert jobs.save(conn, "greenhouse:acme", unboxed, ROLES, LATER).updated == 1  # the same job, its text now shorter
    assert rows(conn, f"salary, {PAY_COLUMNS}") == [BOXED_ROW]


@pytest.mark.parametrize("board_first", [True, False])
@pytest.mark.parametrize(
    "listed",
    [simplify_job(), feed_job(salary="USD 90,000–95,000 per year", pay=OTHER_YEARLY)],  # the real list states no pay
)
def test_the_greenhouse_pay_box_owns_the_line_and_figures_over_a_list_in_either_order(conn, listed, board_first):
    found = boxed(pay_input())
    entries = [found, replace(listed, title=found.title)]
    for entry in entries if board_first else reversed(entries):
        jobs.save(conn, entry.source, [entry], ROLES, NOW)
    assert rows(conn, f"salary, {PAY_COLUMNS}") == [BOXED_ROW]  # one row: the two joined


def test_pay_newly_read_from_a_greenhouse_box_never_sends_the_job_back_to_scoring(conn):
    found = boxed(pay_input())
    jobs.save(conn, "greenhouse:acme", [replace(found, salary=None, pay=None)], ROLES, NOW)  # before boxes were read
    stage_a_checked(conn)
    assert jobs.save(conn, "greenhouse:acme", [found], ROLES, LATER).updated == 1
    assert rows(conn, f"salary, {PAY_COLUMNS}") == [BOXED_ROW]
    assert conn.execute("SELECT changed FROM stage_a").fetchall() == [(0,)]
