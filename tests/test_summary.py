"""The Summary page: what each part counts as of a fixed day, its windows on local dates, the page itself, and landing
there after sign-in."""

import re
from datetime import UTC, date, datetime, timedelta

import pytest
from helpers import CHANGED, add_job, log_in, settings, version
from test_web_scoring import CHOSEN, scored

from app.config import AIRole, AISettings
from app.scoring import files
from app.web import main, summary

TODAY = date(2026, 11, 12)
WEEK, MONTH, FIRST = date(2026, 11, 6), date(2026, 10, 14), date(2026, 8, 14)  # the first days of each window
FINISHED = """INSERT INTO collect_runs (started_at, finished_at, outcome)
    VALUES ('2026-11-16T09:00:00+00:00', '2026-11-16T09:05:00+00:00', 'done')"""  # a first collection that finished


def utc(day, *time):
    """This computer's local time on `day`, as the UTC text the app stores."""
    return datetime(day.year, day.month, day.day, *time).astimezone(UTC).isoformat(timespec="seconds")


def found(day):
    """A job's first_seen at the very start of a local day."""
    return {"first_seen": utc(day, 0, 0, 0)}


def gather(conn):
    return summary.gather(conn, CHOSEN, TODAY)


def written(conn, title="Written", **values):
    """A job the Ready to Apply page shows with a finished resume version: ready to review."""
    job = add_job(conn, title, **values)
    scored(conn, job, score=85)
    version(conn, job, on=utc(TODAY, 9, 0, 0))
    return job


def test_an_empty_database_counts_nothing_and_points_to_collect(conn):
    counts = gather(conn)
    assert {name: counts[name] for name in summary.NAMES} == dict.fromkeys(summary.NAMES, 0)
    assert counts["median"] is None and counts["to_review"] == [] and counts["moved"] == [] and not counts["gmail"]
    assert counts["next"] == ("Collect new jobs", "/collect")
    assert all(
        chart["collected"] == chart["sent"] == 0 and chart["per_100"] is None for chart in counts["charts"].values()
    )


def test_one_new_job_is_open_found_this_week_and_waiting(conn):
    with conn:
        add_job(conn, "Engineer", **found(TODAY))
    counts = gather(conn)
    assert (counts["open"], counts["open_week"], counts["collected"], counts["waiting"]) == (1, 1, 1, 1)
    assert counts["charts"][7]["columns"][-1]["collected"] == 1
    assert counts["next"] == ("Score 1 waiting job", "/collect#scoring")


def test_a_written_job_is_ready_to_review(conn):
    with conn:
        job = written(conn)
    counts = gather(conn)
    assert (counts["ready"], counts["ready_week"], counts["unwritten"]) == (1, 1, 0)
    assert counts["to_review"] == [(job, "Written", "Acme", 85)]
    assert counts["next"] == ("Review 1 ready application", "/ready")


@pytest.mark.parametrize(
    "exclude",
    [
        "UPDATE jobs SET not_interested = 1",
        "UPDATE jobs SET personal = 1",
        "UPDATE jobs SET status = 'closed'",
        "INSERT INTO tracker (job_id, stage, applied_on, changed_on) SELECT id, 'applied', '2026-11-10', 'x' FROM jobs",
        "INSERT INTO submissions (job_id, submitted_on, saved_on, how, address, fields, files) "
        "SELECT id, '2026-11-10', 'x', 'by hand', 'x', '[]', '[]' FROM jobs",
        "UPDATE ai_scores SET resume = 'resume-before'",
        "UPDATE preparations SET status = 'stopped'",
    ],
    ids=["skipped", "personal", "closed", "past Ready", "submitted", "stale score", "no finished resume"],
)
def test_ready_to_review_leaves_out(conn, exclude):
    with conn:
        written(conn)
        conn.execute(exclude)
    counts = gather(conn)
    assert counts["ready"] == 0 and counts["to_review"] == []


def test_a_ready_job_without_a_finished_resume_is_prepared_next(conn):
    with conn:
        scored(conn, add_job(conn, "Unwritten"), score=85)
    counts = gather(conn)
    assert (counts["ready"], counts["unwritten"]) == (0, 1)
    assert counts["next"] == ("Prepare 1 job ready for preparation", "/ready")


def test_the_pipeline_counts_each_stage_reached_by_jobs_found_in_30_days(conn):
    with conn:
        scored(conn, add_job(conn, "Scored", **found(MONTH)), score=40)
        written(conn, "Ready", **found(TODAY))
        for stage in ("applied", "interview", "rejected"):
            job = add_job(conn, stage, **found(TODAY))
            version(conn, job)
            conn.execute(CHANGED, (job, stage, "1" if stage == "interview" else None, "2026-11-10", utc(TODAY, 8)))
        add_job(conn, "Too old", **found(MONTH - timedelta(1)))
    counts = gather(conn)
    pipeline = [counts[name] for name in ("collected", "p_scored", "p_written", "p_ready", "p_applied", "p_replied",
                                          "p_rejected")]  # fmt: skip
    assert pipeline == [5, 2, 4, 1, 3, 1, 1]
    assert (counts["active"], counts["replies"], counts["replies_week"]) == (2, 1, 1)  # the rejected one is not active


def test_the_headline_counts_active_applications_only_but_sent_ones_all_count(conn):
    with conn:
        for stage in ("applied", "assessment", "interview", "offer", "rejected"):
            job = add_job(conn, stage, **found(TODAY))
            conn.execute(CHANGED, (job, stage, "1" if stage == "interview" else None, str(TODAY), utc(TODAY, 8)))
    counts = gather(conn)
    assert (counts["active"], counts["applied_week"], counts["p_applied"]) == (4, 5, 5)  # rejected was still sent
    assert counts["charts"][7]["sent"] == 5
    steps = [count for _, count, _ in counts["pipeline"]]
    assert steps[4:] == [5, 3, 1]  # Applied, Replied (assessment, interview, offer) and Rejected


@pytest.mark.parametrize(("stage", "active"), [("applied", 1), ("assessment", 1), ("interview", 1), ("offer", 1),
                                              ("rejected", 0), ("ready", 0)])  # fmt: skip
def test_each_active_stage_counts_once_and_the_others_not(conn, stage, active):
    with conn:
        job = add_job(conn, "One")
        on = None if stage == "ready" else str(TODAY)
        conn.execute(CHANGED, (job, stage, "1" if stage == "interview" else None, on, utc(TODAY, 8)))
    assert gather(conn)["active"] == active


def test_a_personal_job_leaves_the_open_and_scored_figures(conn):
    with conn:
        scored(conn, add_job(conn, "Mine", personal=1), score=85)
        scored(conn, add_job(conn, "Other"), score=85)
    counts = gather(conn)
    assert (counts["open"], counts["scored"]) == (1, 1)


def test_waiting_leaves_out_failed_scores_and_quick_check_turn_downs(conn):
    with conn:
        scored(conn, add_job(conn, "Waiting"))
        scored(conn, add_job(conn, "Quick"), passed=0)
        scored(conn, add_job(conn, "Failed"), failed="AI score failed twice")
    counts = gather(conn)
    assert (counts["waiting"], counts["failed"], counts["scored"]) == (1, 1, 0)


@pytest.mark.parametrize(("first_seen", "week", "month", "in_90"), [
    (utc(WEEK, 0, 0, 0), 1, 1, 1), (utc(WEEK - timedelta(1), 23, 59, 59), 0, 1, 1),
    (utc(MONTH, 0, 0, 0), 0, 1, 1), (utc(MONTH - timedelta(1), 23, 59, 59), 0, 0, 1),
    (utc(FIRST, 0, 0, 0), 0, 0, 1), (utc(FIRST - timedelta(1), 23, 59, 59), 0, 0, 0),
])  # fmt: skip
def test_windows_start_at_local_midnight(conn, first_seen, week, month, in_90):
    with conn:
        add_job(conn, "Edge", first_seen=first_seen)
    counts = gather(conn)
    assert (counts["open_week"], counts["charts"][7]["collected"]) == (week, week)
    assert (counts["collected"], counts["charts"][30]["collected"], counts["charts"][90]["collected"]) == (
        month,
        month,
        in_90,
    )


def test_local_days_follow_this_computer_s_time_zone(conn, phoenix):
    with conn:  # Phoenix is 7 hours behind UTC: its 6 November starts at 07:00 UTC
        add_job(conn, "Week's first second", first_seen="2026-11-06T07:00:00+00:00")
        add_job(conn, "The evening before", first_seen="2026-11-06T06:59:59+00:00")
    counts = gather(conn)
    assert counts["open_week"] == 1
    assert [column["collected"] for column in counts["charts"][30]["columns"][-8:-6]] == [1, 1]  # 5 and 6 November


def test_badges_and_sent_count_this_week_from_today_and_the_6_days_before(conn):
    with conn:
        for applied, moved in ((WEEK, utc(WEEK, 0, 0, 0)), (WEEK - timedelta(1), utc(WEEK - timedelta(1), 23, 59, 59))):
            job = add_job(conn, "Applied")
            conn.execute(CHANGED, (job, "offer", None, str(applied), moved))
    counts = gather(conn)
    assert (counts["active"], counts["applied_week"], counts["replies"], counts["replies_week"]) == (2, 1, 2, 1)
    assert (counts["charts"][7]["sent"], counts["charts"][30]["sent"]) == (1, 2)
    assert [row[3] for row in counts["moved"]] == ["Offer"]


def test_90_days_are_13_weeks_ending_today(conn):
    with conn:
        add_job(conn, "First day", **found(FIRST))
        add_job(conn, "Second week", **found(FIRST + timedelta(7)))
        job = add_job(conn, "Applied", **found(TODAY))
        conn.execute(CHANGED, (job, "applied", None, str(TODAY), utc(TODAY, 8)))
    chart = gather(conn)["charts"][90]
    assert len(chart["columns"]) == 13
    assert (chart["columns"][0]["start"], chart["columns"][-1]["end"]) == (FIRST, TODAY)
    assert [column["collected"] for column in chart["columns"]][:2] == [1, 1]
    assert (chart["collected"], chart["sent"], chart["per_100"]) == (3, 1, 33)


@pytest.mark.parametrize(("scores", "middle"), [([40], 40), ([90, 40, 70], 70), ([40, 71, 90, 70], 71)])
def test_the_middle_score_of_open_jobs(conn, scores, middle):
    with conn:
        for score in scores:
            scored(conn, add_job(conn, "Scored"), score=score)
        scored(conn, add_job(conn, "Closed", status="closed"), score=0)
    counts = gather(conn)
    assert counts["median"] == middle and counts["scored"] == len(scores)


def test_passed_and_scored_today_use_the_local_day(conn):
    with conn:
        for score, on in (
            (85, utc(TODAY, 0, 0, 0)),
            (40, utc(TODAY, 23, 0)),
            (90, utc(TODAY - timedelta(1), 23, 59, 59)),
        ):
            scored(conn, job := add_job(conn, "Scored"), score=score)
            conn.execute("UPDATE ai_scores SET scored_on = ? WHERE job_id = ?", (on, job))
    counts = gather(conn)
    assert (counts["passed"], counts["scored_today"], counts["passed_today"]) == (2, 2, 1)


def test_rejected_replies_show_as_not_moving_on(conn):
    with conn:
        conn.execute(CHANGED, (add_job(conn, "Turned down"), "rejected", None, "2026-11-01", utc(TODAY, 8)))
    moved = gather(conn)["moved"]
    assert [row[3] for row in moved] == ["Not moving on"]
    assert moved[0][4] is True


def test_the_page_needs_a_login_and_has_no_form_of_its_own(client):
    assert client.get("/summary", follow_redirects=False).headers["location"] == "/login"
    assert "<form" not in (main.HERE / "templates" / "summary.html").read_text()


def test_sign_in_on_a_new_database_opens_the_setup(client):
    assert log_in(client).headers["location"] == "/welcome/1"  # a new database: the setup first


def test_the_page_says_what_needs_attention_and_without_gmail_how_replies_count(client, conn, monkeypatch):
    monkeypatch.setattr(main, "_scoring", lambda: CHOSEN)
    log_in(client)
    with conn:
        written(conn)
    text = client.get("/summary").text
    assert "1 application is ready for your review." in text
    assert '<a class="button primary" href="/ready">Review 1 ready application</a>' in text
    assert "Gmail isn't connected" in text


def test_each_counted_figure_names_the_number_it_shows(client, conn):
    """data-n is the number the count-up ends on: the figure shown, commas aside, and never on a "–"."""
    log_in(client)
    with conn:
        for n in range(1000):
            add_job(conn, f"Job {n}")
    text = client.get("/summary").text
    counted = re.findall(r'data-n="(\d+)">([^<]*)<', text)
    assert ("1000", "1,000") in counted and len(counted) == text.count("data-n=")
    assert all(int(shown.replace(",", "")) == int(n) for n, shown in counted)
    assert ">–<" in text and not re.search(r'data-n="[^"]*">–', text)


def test_the_headline_is_labelled_active_and_its_badge_says_what_it_counts(client, conn):
    log_in(client)
    with conn:
        for stage, day in (("applied", date.today()), ("rejected", date.today())):
            job = add_job(conn, stage)
            conn.execute(CHANGED, (job, stage, None, str(day), utc(day, 8)))
    text = client.get("/summary").text
    assert "Active</p>" in text and "Applied</p>" not in text
    assert "+2 applied this week" in text  # sent this week, the rejected one too


def test_aa_opens_summary_and_the_phone_menu_starts_with_it(client):
    log_in(client)
    text = client.get("/summary").text
    assert re.search(r'<a class="brand-mark" href="/summary" aria-current="page"><span aria-hidden="true">aa</span>'
                     r'<span class="sr-only">Summary</span></a>', text)  # fmt: skip
    rail, sheet = re.findall(r'<nav class="(?:rail|sheet)" aria-label="Pages">(.*?)</nav>', text, re.S)
    assert '<a href="/summary"' not in rail  # no extra rail row: "aa" is the way there
    assert re.findall(r'<a href="([^"]+)"', sheet)[0] == "/summary"
    assert re.search(r'<span class="caption">Overview</span><strong>Summary</strong>', text)
    assert 'class="brand-mark" href="/summary">' in client.get("/").text  # not current elsewhere


def test_chart_lines_scale_to_the_higher_series_at_each_column_middle():
    chart = summary._chart([TODAY - timedelta(1), TODAY], 1, {str(TODAY): 10}, {str(TODAY): 5})
    assert [(column["y_collected"], column["y_sent"]) for column in chart["columns"]] == [(100, 100), (8, 54)]
    assert chart["line_collected"] == "0.5,100.0 1.5,8.0"
    assert chart["line_sent"] == "0.5,100.0 1.5,54.0"
    assert chart["band"] == "0.5,100.0 1.5,8.0 1.5,54.0 0.5,100.0"


def test_an_empty_chart_lies_flat_on_the_floor():
    chart = summary._chart([TODAY], 1, {}, {})
    assert chart["line_collected"] == chart["line_sent"] == "0.5,100.0"


@pytest.mark.parametrize(
    ("part", "whole", "percent", "reach"),
    [(0, 0, None, 0), (0, 5, 0, 0), (1, 3, 33, 34), (1, 200, 1, 0), (3, 3, 100, 100), (199, 200, 99, 100),
     (1, 1000, 1, 0)],
)  # fmt: skip
def test_a_gauge_rounds_half_up_never_overstates_and_never_divides_by_zero(part, whole, percent, reach):
    assert summary._gauge(part, whole) == {"percent": percent, "reach": reach}


@pytest.mark.parametrize(
    ("counts", "lit"), [([412, 297, 41, 3, 28, 6, 0], [12, 9, 2, 1, 1, 1, 0]), ([0, 0, 0], [0, 0, 0]), ([7], [12])]
)
def test_pipeline_blocks_are_in_proportion_rounded_up(counts, lit):
    assert summary._blocks(counts) == lit


def test_an_empty_database_shows_deliberate_empty_parts(client, monkeypatch):
    monkeypatch.setattr(main, "_scoring", lambda: CHOSEN)
    log_in(client)
    text = client.get("/summary").text
    for words in ("Nothing scored yet", "No open jobs", "Nothing to review yet", "No replies this week"):
        assert words in text


def test_the_page_wrapper_class_is_used_by_no_other_template():
    folder = main.HERE / "templates"
    wrapper = re.search(r'<div class="([\w-]+)">', (folder / "summary.html").read_text("utf-8"))[1]
    used = re.compile(rf'class="(?:[^"]* )?{wrapper}[ "]')
    others = [path.name for path in folder.glob("*.html") if path.name != "summary.html"]
    assert [name for name in others if used.search((folder / name).read_text("utf-8"))] == []


@pytest.mark.parametrize(
    ("state", "lines", "words"),
    [
        ("running", [], "Your first collection is running: jobs appear here as boards are read."),
        ("done", ["Finished."],
         "Your first collection is done. Scoring follows by itself while the dashboard is open."),
        ("failed", ["Error: No internet connection."],
         "Your first collection stopped: No internet connection. Press Collect now on the Collect page to try again."),
    ],
)  # fmt: skip
def test_the_page_says_how_the_first_collection_goes(client, conn, state, lines, words):
    log_in(client)
    worker = client.app.state.collector
    worker.task, worker.state, worker.lines = "collect", state, lines
    if state == "done":
        with conn:
            conn.execute(FINISHED)
    assert "Your first collection" not in client.get("/summary").text  # not one the dashboard started by itself
    worker.first = True
    text = client.get("/summary").text
    assert f'<p class="hint" role="status">{words} <a href="/collect">Open the Collect page</a></p>' in text


@pytest.fixture
def ready_to_score(data_dir, tmp_path, monkeypatch):
    """Settings with all scoring needs: a made-up resume, a small stand-in scoring file, the local evaluator."""
    (data_dir / "resume.tex").write_text("Made-up resume text for the tests only. " * 20, encoding="utf-8")
    fake = files.SetupFile("fake.bin", "a fake file", "https://files.example/fake.bin", 4, "0" * 64)
    (tmp_path / "cache").mkdir()
    (tmp_path / "cache" / fake.name).write_bytes(b"fake")
    monkeypatch.setattr(files, "FILES", (fake,))
    monkeypatch.setattr(files, "cache_dir", lambda: tmp_path / "cache")
    config = {"config": settings(data_dir)}
    monkeypatch.setattr(summary, "load_config", lambda: config["config"])
    return config


def test_the_page_says_nothing_of_scoring_when_it_has_all_it_needs(client, ready_to_score):
    log_in(client)
    assert "Scoring needs" not in client.get("/summary").text


def test_the_page_names_what_scoring_still_needs(client, data_dir, tmp_path, ready_to_score):
    log_in(client)
    (data_dir / "resume.tex").unlink()
    (tmp_path / "cache" / "fake.bin").unlink()
    claude = AIRole(service="anthropic", model="claude-sonnet-5-5", key_name="anthropic")  # cloud_ok not ticked
    ready_to_score["config"] = ready_to_score["config"].model_copy(update={"ai": AISettings(evaluator=claude)})
    text = client.get("/summary").text
    assert text.count("Scoring needs: ") == 3
    assert "Scoring needs: Resume not found: save your LaTeX resume as resume.tex in your data folder" in text
    assert text.count('<a href="/setup/resume">Open the resume step</a>') == 1  # on the resume line only
    size = sum(file.size for file in files.FILES) / 1_000_000
    files_line = (
        f"The scoring files (about {size:.0f} MB) are downloaded the first time scoring runs, or now with "
        "python -m app.score setup in the project folder."
    )
    assert f"Scoring needs: {files_line}" in text
    assert "Scoring needs: The box for sending your resume to api.anthropic.com" in text
    assert "Settings → Scoring model" in text
    (tmp_path / "cache" / "fake.bin").write_bytes(b"cut")  # a download cut short: the wrong size
    assert files_line in client.get("/summary").text


def test_the_first_collection_line_names_the_right_way_to_score_and_ends_with_a_second_run(
    client, conn, ready_to_score
):
    log_in(client)
    worker = client.app.state.collector
    worker.first, worker.task, worker.state = True, "collect", "done"
    with conn:
        conn.execute(FINISHED)
    assert (
        "Your first collection is done. Scoring follows by itself while the dashboard is open."
        in client.get("/summary").text
    )
    off = ready_to_score["config"].scoring.model_copy(update={"automatic": False})
    ready_to_score["config"] = ready_to_score["config"].model_copy(update={"scoring": off})
    assert "Your first collection is done. Score it with Score now on the Collect page." in client.get("/summary").text
    with conn:
        conn.execute("INSERT INTO collect_runs (started_at) VALUES ('2026-11-16T10:00:00+00:00')")
    assert "Your first collection" not in client.get("/summary").text  # a later Collect now is not the first


def test_the_first_collection_is_done_also_when_it_ran_inside_a_phone_book_refresh(client, conn):
    log_in(client)
    worker = client.app.state.collector
    worker.first, worker.task, worker.state = True, "refresh", "running"  # the refresh carries on after it
    assert "Your first collection" not in client.get("/summary").text  # no stored run yet
    with conn:
        conn.execute(FINISHED)
    assert "Your first collection is done." in client.get("/summary").text
