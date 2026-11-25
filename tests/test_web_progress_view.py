"""The Collect page's two progress boxes, with made-up numbers set straight on the Collector and Scorer."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from helpers import csrf, log_in

from app.collect import Progress

NOW = datetime(2026, 10, 22, 12, 0, tzinfo=UTC)
ALIVE = SimpleNamespace(is_alive=lambda: True, join=lambda timeout=None: None)


@pytest.fixture
def client(client):
    log_in(client)
    return client


def set_run(client, which, state, lines=(), seconds=None, running=False, **progress):
    """Make the dashboard's collector or scorer look as it would mid-run or after a run."""
    run = getattr(client.app.state, which)
    run.state, run.lines = state, list(lines)
    run.started = None if seconds is None else NOW
    run.ended = None if seconds is None else NOW + timedelta(seconds=seconds)
    run.progress = Progress(**progress)
    run._thread = ALIVE if running else None
    return run


def poll(client, which):
    return client.get("/collect/progress" if which == "collector" else "/score/progress").text


def test_running_box_shows_bar_counts_and_polls(client):
    set_run(
        client,
        "collector",
        "running",
        ["Read 3 boards"],
        192,
        True,
        step="Reading company boards",
        done=212,
        total=340,
        new=1204,
        updated=87,
    )
    box = poll(client, "collector")
    assert 'hx-trigger="every 2s"' in box
    assert '<progress class="run-bar" aria-label="Progress" value="212" max="340">' in box
    assert "<strong>212</strong> of 340" in box
    assert "1,204 new jobs" in box and "87 updated" in box
    assert "3 min 12 s" in box and "Reading company boards" in box and "Collecting jobs" in box
    assert "said" not in box  # nothing for a screen reader while it runs


def test_done_above_total_is_clamped(client):
    for which in ("collector", "scorer"):  # jobs added mid-run: never past the end
        set_run(client, which, "running", running=True, done=9, total=5)
        box = poll(client, which)
        assert 'value="5" max="5"' in box and "<strong>5</strong> of 5" in box


def test_no_total_is_an_unfilled_moving_bar(client):
    set_run(client, "collector", "running", running=True, done=4)
    box = poll(client, "collector")
    assert 'id="progress-sweep"' in box and "hx-preserve" in box and "value=" not in box
    assert "Starting…" in box and "NaN" not in box and "%" not in box


def test_run_text_is_escaped(client):
    set_run(client, "collector", "running", ["<script>alert(1)</script>", "x" * 5000], running=True)
    box = poll(client, "collector")
    assert "<script>" not in box and "&lt;script&gt;" in box


def test_poll_carries_lines_and_the_said_sentence_only_at_the_end(client):
    set_run(client, "collector", "running", ["one", "two"], running=True)
    box = poll(client, "collector")
    assert '<pre id="progress-lines" class="lines" hx-swap-oob="true">one\ntwo</pre>' in box
    assert "progress-said" not in box
    set_run(client, "collector", "done", ["one"], 5, new=3, updated=1)
    box = poll(client, "collector")
    assert '<p id="progress-said" hx-swap-oob="innerHTML">Collection finished: 3 new jobs, 1 updated.</p>' in box
    assert "hx-trigger" not in box


def test_full_page_has_details_and_status_outside_the_box(client):
    set_run(client, "collector", "running", ["one"], running=True)
    page = client.get("/collect").text
    box = page[page.index('<div id="progress"') : page.index("</div>", page.index('<div id="progress"'))]
    assert "<details" not in box and "progress-lines" not in box
    assert '<details class="run-details" id="progress-details">' in page
    assert '<p id="progress-said" class="sr-only" role="status"></p>' in page


def test_end_states(client):
    set_run(client, "collector", "done", ["Done."], 723, new=1204, updated=87)
    box = poll(client, "collector")
    assert "Collection finished" in box and "in 12 min 3 s" in box and "1,204 new jobs, 87 updated" in box
    client.app.state.collector.task = "collect"
    set_run(client, "collector", "cancelled", seconds=720)
    box = poll(client, "collector")
    assert (
        "Collection stopped" in box
        and "after 12 min 0 s" in box
        and "Everything finished before it stopped is saved." in box
    )
    set_run(client, "scorer", "done", seconds=3840, step="AI scoring", done=73, total=73)
    box = poll(client, "scorer")
    assert "Scoring finished" in box and "in 1 h 4 min" in box and "AI scoring: 73 of 73" in box
    set_run(client, "scorer", "stopped", seconds=45, step="Quick check", done=40, total=73)
    box = poll(client, "scorer")
    assert "after 45 s" in box and "Quick check: 40 of 73" in box and "jobs scored" not in box  # never called scored
    for which in ("collector", "scorer"):
        assert "hx-trigger" not in box and "hx-trigger" not in poll(client, which)


def test_failed_shows_its_reason_without_the_prefix(client):
    set_run(client, "collector", "failed", ["Error: The web is down. Try again later."], 3)
    box = poll(client, "collector")
    assert "Could not finish" in box and '<p class="run-reason">The web is down. Try again later.</p>' in box
    assert "Could not finish: The web is down. Try again later." in box
    shown = box.split("<pre")[0]  # the lines keep the raw "Error: " text
    assert 'role="alert"' not in shown and "Error:" not in shown


def test_idle_is_one_quiet_line(client):
    set_run(client, "collector", "idle")
    set_run(client, "scorer", "idle")
    assert "Nothing has run since the dashboard opened." in poll(client, "collector")
    assert "No scoring has run since the dashboard opened." in poll(client, "scorer")
    assert "hx-trigger" not in poll(client, "scorer")


def test_paused_wording(client):
    run = set_run(client, "collector", "running", running=True)
    run.refresh_paused = True
    assert "phone-book refresh is paused while this collection runs" in poll(client, "collector")
    set_run(client, "scorer", "running", running=True, paused=True)
    assert "Paused while a collection runs; continues afterwards." in poll(client, "scorer")


def test_stop_scoring_form_keeps_its_token(client):
    set_run(client, "scorer", "running", running=True)
    box = poll(client, "scorer")
    assert f'name="csrf_token" value="{csrf(client)}"' in box and "Stop scoring" in box
