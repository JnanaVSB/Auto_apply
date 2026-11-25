"""The Collect page's two progress boxes, with made-up numbers set straight on the Collector and Scorer."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from helpers import csrf, log_in

from app.progress import Progress
from app.web import main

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
    ended = None if seconds is None else NOW + timedelta(seconds=seconds)
    run.progress = Progress(started=NOW, ended=ended, **progress)
    run._thread = ALIVE if running else None
    return run


def poll(client, which, seen=None, run=True):
    """A poll as a box sends it: from the run now in the box (True), another one (a number or text) or none (False)."""
    path = "/collect/progress" if which == "collector" else "/score/progress"
    query = {"seen": seen, "run": getattr(client.app.state, which).progress.run if run is True else run or None}
    return client.get(path, params={k: v for k, v in query.items() if v is not None}).text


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
    assert (
        "1,204 new jobs · 87 updated" in box
        and f'hx-get="/collect/progress?run={client.app.state.collector.progress.run}&seen=1"' in box
    )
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
    bar = box[box.index("<progress") : box.index("</progress>")]
    assert 'id="progress-sweep"' in bar and "hx-preserve" in bar and "value=" not in bar
    assert "Starting…" in box and "NaN" not in box and "%" not in box
    assert "<strong>4</strong> so far" in box
    set_run(client, "scorer", "running", running=True, done=12345)
    assert "<strong>12,345</strong> so far" in poll(client, "scorer")
    set_run(client, "collector", "running", running=True)
    assert "so far" not in poll(client, "collector")  # nothing counted yet


def test_run_text_is_escaped(client):
    set_run(client, "collector", "running", ["<script>alert(1)</script>", "x" * 5000], running=True)
    box = poll(client, "collector")
    assert "<script>" not in box and "&lt;script&gt;" in box
    set_run(client, "scorer", "running", ["<b>x</b>"], running=True, step="<i>step</i>")
    box = poll(client, "scorer")
    assert "<b>" not in box and "<i>" not in box and "&lt;b&gt;x&lt;/b&gt;" in box
    set_run(client, "collector", "failed", ["Error: <img src=x>"], 3)
    assert "<img" not in poll(client, "collector")
    set_run(client, "scorer", "running", ["<script>alert(1)</script>"], running=True)
    page = client.get("/collect").text
    details = page.split('<pre id="score-lines"')[1].split("</pre>")[0]
    assert "<script>" not in details and "&lt;script&gt;alert(1)&lt;/script&gt;" in details


def test_poll_carries_lines_and_the_said_sentence_only_at_the_end(client):
    set_run(client, "collector", "running", ["one", "two"], running=True)
    box = poll(client, "collector")
    assert '<pre id="progress-lines" class="lines" hx-swap-oob="beforeend">one\ntwo</pre>' in box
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
    client.app.state.collector.task = "collect"
    set_run(client, "collector", "done", ["Done."], 723, new=1204, updated=87)
    box = poll(client, "collector")
    assert "Collection finished" in box and "in 12 min 3 s" in box and "1,204</strong> new jobs · 87 updated" in box
    set_run(client, "collector", "cancelled", ["Stopped."], 720)
    box = poll(client, "collector")
    assert "Collection stopped" in box and "after 12 min 0 s" in box and "Everything finished" not in box
    set_run(client, "scorer", "done", seconds=3840, step="AI scoring", done=73, total=73)
    box = poll(client, "scorer")
    assert "Scoring finished" in box and "in 1 h 4 min" in box and "Scoring finished. AI scoring: 73 of 73." in box
    set_run(client, "scorer", "done", seconds=3, step="AI scoring")  # nothing waited for the AI: no "AI scoring: 0"
    assert "AI scoring" not in poll(client, "scorer").split("<p id=")[0]
    set_run(client, "scorer", "stopped", seconds=45, step="Quick check", done=40, total=73)
    box = poll(client, "scorer")
    assert "after 45 s" in box and "Quick check: <strong>40</strong> of 73" in box and "jobs scored" not in box
    assert "hx-trigger" not in box and "hx-trigger" not in poll(client, "collector")


def test_phone_book_refresh_view(client):
    client.app.state.collector.task = "refresh"
    set_run(client, "collector", "running", running=True, step="Reading lists", done=2, total=4)
    box = poll(client, "collector")
    assert "Refreshing the phone book" in box and "<strong>2</strong> of 4" in box and "new jobs" not in box
    set_run(client, "collector", "done", ["Done."], 30)
    box = poll(client, "collector")
    assert "Phone-book refresh finished" in box and "new jobs" not in box


def test_scoring_poll_tail(client):
    set_run(client, "scorer", "running", ["a", "b"], running=True)
    box = poll(client, "scorer")
    assert '<pre id="score-lines" class="lines" hx-swap-oob="beforeend">a\nb</pre>' in box and "score-said" not in box
    set_run(client, "scorer", "stopped", ["a"], 5, step="Quick check", done=1, total=2)
    box = poll(client, "scorer")
    assert '<p id="score-said" hx-swap-oob="innerHTML">Scoring stopped. Quick check: 1 of 2.</p>' in box


def test_poll_sends_only_the_lines_after_seen(client):
    set_run(client, "collector", "running", ["one", "two", "three"], running=True)
    box = poll(client, "collector", seen=1)
    assert 'hx-swap-oob="beforeend">\n\ntwo\nthree</pre>' in box and "one" not in box
    assert f'hx-get="/collect/progress?run={client.app.state.collector.progress.run}&seen=3"' in box
    assert "progress-lines" not in poll(client, "collector", seen=3)  # nothing new: no lines at all
    for seen in ("99", "99999999999999999999", "-2", "abc", "", "1.5", "٣"):
        box = poll(client, "collector", seen=seen)
        assert ("progress-lines" not in box) == (seen in ("99", "99999999999999999999")), seen
        if "progress-lines" in box:
            assert 'beforeend">one\ntwo\nthree</pre>' in box, seen


def test_a_new_run_between_two_polls_replaces_the_whole_list(client):
    old = set_run(client, "collector", "running", [f"old {n}" for n in range(50)], running=True).progress.run
    box = poll(client, "collector", seen=50, run=old)
    assert 'beforeend">' not in box  # same run, nothing new: nothing sent
    set_run(client, "collector", "running", ["new 1", "new 2"], running=True)
    box = poll(client, "collector", seen=50, run=old)
    assert '<pre id="progress-lines" class="lines" hx-swap-oob="true">new 1\nnew 2</pre>' in box and "old" not in box
    assert "&seen=2" in box and f"run={client.app.state.collector.progress.run}&" in box
    set_run(client, "collector", "running", [], running=True)  # a new run with no lines yet clears the old ones
    assert '<pre id="progress-lines" class="lines" hx-swap-oob="true"></pre>' in poll(client, "collector", 5, old)


def test_the_same_run_appends(client):
    set_run(client, "collector", "running", ["one", "two"], running=True)
    box = poll(client, "collector", seen=1)
    assert 'hx-swap-oob="beforeend">\n\ntwo</pre>' in box and 'oob="true"' not in box


@pytest.mark.parametrize("run", ["abc", "-1", "1.5", "99999999999999999999", "٣", False])
def test_an_odd_run_value_counts_as_another_run(client, run):
    set_run(client, "collector", "running", ["one", "two"], running=True)
    assert 'hx-swap-oob="true">one\ntwo</pre>' in poll(client, "collector", seen=2, run=run)


def test_an_empty_run_value_counts_as_another_run(client):
    set_run(client, "collector", "running", ["one", "two"], running=True)
    assert 'hx-swap-oob="true">one\ntwo</pre>' in client.get("/collect/progress?run=&seen=2").text


def test_scoring_poll_follows_seen_and_the_run(client):
    old = set_run(client, "scorer", "running", ["one", "two", "three"], running=True).progress.run
    box = poll(client, "scorer", seen=1)
    assert 'hx-swap-oob="beforeend">\n\ntwo\nthree</pre>' in box and "one" not in box
    assert f'hx-get="/score/progress?run={old}&seen=3"' in box
    set_run(client, "scorer", "running", ["fresh"], running=True)
    assert 'hx-swap-oob="true">fresh</pre>' in poll(client, "scorer", seen=1, run=old)


def test_the_poll_reads_the_state_and_clamps_seen(client):
    box = set_run(client, "collector", "running", ["a"], running=True)
    seen = main._seen(SimpleNamespace(query_params={}), box)
    assert (seen["running"], seen["state"]) == (True, "running")  # what the template then draws from
    assert main._seen(SimpleNamespace(query_params={"run": str(box.progress.run), "seen": "99"}), box)["seen"] == 1


def test_a_heading_without_a_failure_still_gets_its_sentence(client):
    problem = "Some sources had problems: Details lists them."
    aside = "Some boards were set aside or stopped hiring: Details lists them."
    cases = [
        (["Total: 1.", "2 sources failed:", "  - A: x"], problem),
        (
            ["Total: 1.", "No sources failed.", "Needs investigation (1 source; the data looks different):", "  - A"],
            problem,
        ),
        (["Total: 1.", "No sources failed.", "Company stopped hiring (1 board empty 3 runs):", "  - A"], aside),
        (
            ["Total: 1.", "No sources failed.", "Stopped reading 1 board not found 3 runs in a row:", "  - 1 failed:"],
            aside,
        ),
        (["Total: 1.", "No sources failed."], "No sources failed."),
    ]
    for lines, shown in cases:
        set_run(client, "collector", "done", lines, 9)
        box = poll(client, "collector").split("<pre")[0]
        assert shown in box, lines
        assert (problem in box) == (shown == problem) and (aside in box) == (shown == aside), lines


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
    assert "Paused while a collection or the Writer runs; continues afterwards." in poll(client, "scorer")


def test_stop_scoring_form_keeps_its_token(client):
    set_run(client, "scorer", "running", running=True)
    box = poll(client, "scorer")
    assert f'name="csrf_token" value="{csrf(client)}"' in box and "Stop scoring" in box


@pytest.mark.parametrize(
    ("which", "buttons"), [("collector", ("collect-now", "refresh-now")), ("scorer", ("score-now",))]
)
def test_a_box_whose_run_ended_brings_back_the_start_buttons(client, which, buttons):
    set_run(client, which, "running", running=True)
    running = poll(client, which)
    assert not any(f'id="{button}"' in running for button in buttons)  # still running: they stay greyed
    set_run(client, which, "done", seconds=60)
    ended, page = poll(client, which), client.get("/collect").text
    for button in buttons:  # the box's last poll: enabled again without a reload, by the page's own ids
        assert f'<button type="submit" id="{button}" hx-swap-oob="true">' in ended and f'id="{button}"' in page


@pytest.mark.parametrize(("which", "sentence"), [("collector", "Stopping. Everything finished stays saved."),
                                                  ("scorer", "Stopping after the current job.")])  # fmt: skip
def test_the_stopping_sentence_is_sent_once_and_the_ended_one_still_arrives(client, which, sentence):
    run = set_run(client, which, "running", running=True)
    run._stop.set()  # Stop was pressed: the run is stopping
    page = client.get("/collect").text
    assert sentence not in page  # the page starts with the line empty, so filling it is news
    first = poll(client, which)
    assert sentence in first and "told=1" in first  # sent, and the next poll address says so
    path = "/collect/progress" if which == "collector" else "/score/progress"
    again = client.get(path, params={"run": run.progress.run, "seen": 0, "told": 1}).text
    assert sentence not in again and "-said" not in again and "told=1" in again  # not repeated every 2 s
    set_run(client, which, "stopped" if which == "scorer" else "cancelled", seconds=30)
    ended = client.get(path, params={"run": run.progress.run, "seen": 0, "told": 1}).text
    assert 'hx-swap-oob="innerHTML">' in ended and " stopped" in ended.split('hx-swap-oob="innerHTML">')[-1]
