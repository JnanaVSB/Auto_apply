"""Collect jobs: `python -m app.collect`; `add "<job link>"` saves one job, `show "<job link>"` shows one."""

import argparse
import dataclasses
import json
import sqlite3
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import closing, suppress
from dataclasses import dataclass, field
from pathlib import Path
from queue import Empty, Queue
from urllib.parse import urlsplit

import sqlcipher3

from app import db, jobs
from app.config import Config, ConfigError, RoleSettings, SimplifyList, load_config
from app.fetch import BLOCKED_HINT, COLLECT_HOSTS, Fetcher, FetchError, NotFound, Unreachable
from app.keychain import KeychainError
from app.sources import (
    Job,
    Skipped,
    SourceError,
    host_of,
    is_simplify_site,
    plain_text,
    posting_of,
    simplify,
    untagged_json,
)
from app.sources.boards import BOARDS
from app.sources.feeds import FEEDS

LOCK_FILE = "collect-lock.db"  # held by a collection, or by a refresh except while it is paused
REFRESH_LOCK = "phonebook-lock.db"  # held by a phone-book refresh from start to end, paused or not
PAUSE_FILE = "collection-waiting"  # a collection waits for the refresh to pause: it stops at its next request
PAUSE_WAIT_SECONDS = (
    360  # longest wait for a refresh to pause (a request in its slowest retries); older flags are stale
)
PAUSE_POLL_SECONDS = 1
BUSY = "A collection or a phone-book refresh is already running. Wait for it to finish."
PAUSING = "Waiting for the phone-book refresh to pause (it stops at its next request, then continues afterwards)..."
PROGRESS_EVERY = 50
RETIRE_AFTER = 3  # runs in a row a board answers "not found" before it is no longer read
STOPPED_HIRING_AFTER = 3  # runs in a row a board that listed jobs sends none before its company stopped hiring
SKIP_SITE_AFTER = 5  # boards in a row with no answer at all before the rest of that site is skipped this run
IN_FLIGHT = 3  # downloads open at once per site for each request per second allowed, as replies often take 2-3 s
Output = Callable[[str], None]


@dataclass
class Progress:
    """What a running collection, phone-book refresh or scoring has done so far, for the dashboard's progress view.
    Fixed wording from the code only; the command line passes none and prints exactly as before."""

    step: str = ""  # plain words, e.g. "Reading company boards"
    done: int = 0
    total: int = 0  # 0: no total known
    new: int = 0  # a collection's new and updated jobs so far
    updated: int = 0
    paused: bool = False  # scoring waits for a collection


Download = tuple[list[Job], int] | BaseException  # a board's jobs and skipped entries, or why it failed
# A source first saved here is one you set or added: a Simplify list, extra_boards, Add job or Add company.
SAVE_SOURCE = """INSERT INTO sources (name, etag, last_ok, found_by) VALUES (?, ?, ?, 'you') ON CONFLICT (name)
    DO UPDATE SET etag = excluded.etag, last_ok = excluded.last_ok, misses = 0, empty_runs = 0, retired_on = NULL"""
# A board Simplify links to is remembered; a retired one is read again once Simplify links a job posted after
# the day it was retired.
LINK_BOARD = """INSERT INTO sources (name, found_by) VALUES (?, 'simplify') ON CONFLICT (name)
    DO UPDATE SET misses = 0, retired_on = NULL WHERE retired_on IS NOT NULL AND ? > retired_on"""
NO_ROLES = jobs.Roles.from_settings(RoleSettings())  # no target roles: the same empty set for every job you add
LISTED_BY = "SELECT count(*) FROM job_sources WHERE source = ? AND listed = 1"
SAVED_BY_LINK = """SELECT id, company, title, description FROM jobs WHERE id = coalesce(
    (SELECT id FROM jobs WHERE apply_url = ?1), (SELECT min(job_id) FROM job_sources WHERE url = ?1))"""
JOINED = """SELECT company, title, description FROM jobs WHERE id = (SELECT job_id FROM job_sources
    WHERE source = 'manual' AND source_job_id = ?)"""  # the saved job your entry joined
# Simplify's lists never give a job's text, so only a board or a feed can have written it
HAS_SOURCE_TEXT = "SELECT 1 FROM job_sources WHERE job_id = ? AND source != 'manual' AND source NOT LIKE 'simplify:%'"
MAX_PASTED = 20_000  # characters of a job's text
UNUSED = ". It already has a description, so the text you pasted was not used."
COUNT_MISS = """INSERT INTO sources (name, misses, found_by) VALUES (?, 1, 'you') ON CONFLICT (name)
    DO UPDATE SET misses = misses + 1 RETURNING misses"""  # only one of your extra_boards is new here
# A "discovered" board: found by the phone book, with no job saved from it yet (0 or 1, never NULL).
DISCOVERED = """ifnull(found_by, 'simplify') NOT IN ('simplify', 'you')
        AND NOT EXISTS (SELECT 1 FROM job_sources WHERE source = sources.name)"""
# Every board read on a collection (not retired, not stopped by you), and whether it is discovered: those are read
# after the others on their site.
BOARDS_TO_READ = f"""SELECT name, {DISCOVERED}
    FROM sources WHERE name NOT LIKE 'simplify:%' AND retired_on IS NULL AND stopped_on IS NULL"""  # noqa: S608
COUNT_EMPTY = """INSERT INTO sources (name, empty_runs) VALUES (?, 1) ON CONFLICT (name)
    DO UPDATE SET empty_runs = empty_runs + 1 RETURNING empty_runs"""


class CollectError(Exception):
    """A problem the user can fix; the message says what to do."""


ERRORS = (  # what a command reports in one line; score.ERRORS and the phone book's add to or reuse it
    ConfigError, KeychainError, db.DatabaseError, CollectError, sqlcipher3.Error, sqlite3.Error, OSError,
)  # fmt: skip


now = db.now  # tests replace it


def read_board(fetcher: Fetcher, kind: str, name: str) -> tuple[list[Job], int]:
    """Download one company board and read its jobs; also return how many broken entries were skipped."""
    data = untagged_json(fetcher, BOARDS[kind].api_url(name))
    return BOARDS[kind].parse(data, name)


def _add_up(total: jobs.Counts, counts: jobs.Counts) -> None:
    for count in dataclasses.fields(total):
        setattr(total, count.name, getattr(total, count.name) + getattr(counts, count.name))


def _plural(count: int, word: str) -> str:
    return f"{count:,} {word}{'' if count == 1 else 's'}"


def source_label(source: str) -> str:
    """A source as messages name it: Simplify Summer2027-Internships, Greenhouse board 'acme', added by you."""
    kind, _, name = source.partition(":")
    if kind == "simplify":
        return f"Simplify {name}"
    if kind == "feed":
        return FEEDS[name].LABEL if name in FEEDS else name
    return f"{kind.title()} board '{name}'" if name else "added by you"


def source_state(listed: bool, since: str | None, reason: str | None) -> str:
    """One source's state for a job: "listed", or why it stopped (with the day the app noticed, when known)."""
    return "listed" if listed else f"{reason} (since {since})" if since else str(reason)


def _unavailable(counts: jobs.Counts) -> str:
    """E.g. "4 no longer available: 3 removed from its board, 1 company stopped hiring"."""
    reasons = ", ".join(f"{count:,} {reason}" for reason, count in counts.unavailable.most_common())
    return f"{counts.unavailable.total():,} no longer available" + (f": {reasons}" if reasons else "")


def _describe(counts: jobs.Counts) -> str:
    text = f"{counts.kept:,} matching ({counts.new:,} new, {counts.updated:,} updated, {_unavailable(counts)})"
    entries = "entry" if counts.skipped == 1 else "entries"
    return text + (f", {counts.skipped:,} unusable {entries} skipped" if counts.skipped else "")


def lock(data_dir: Path, file: str = LOCK_FILE, busy: str = BUSY) -> sqlite3.Connection:
    """Hold an exclusive lock until closed; the operating system releases it if the program dies."""
    if not data_dir.is_dir():
        raise CollectError(
            "The data folder was not found. Check data_dir in data/config.yaml; "
            "for a brand-new install run: python -m app.db setup"
        )
    held = sqlite3.connect(data_dir / file, timeout=0, isolation_level=None)
    try:
        held.execute("BEGIN EXCLUSIVE")
    except sqlite3.OperationalError as error:
        held.close()
        if error.sqlite_errorcode != sqlite3.SQLITE_BUSY:
            raise
        raise CollectError(busy) from None
    return held


def collection_waiting(data_dir: Path) -> bool:
    """True while a collection waits for a refresh to pause; a flag older than the longest wait is a leftover."""
    try:
        return time.time() - (data_dir / PAUSE_FILE).stat().st_mtime < PAUSE_WAIT_SECONDS
    except FileNotFoundError:
        return False


def ask_refresh_to_pause(data_dir: Path) -> None:
    (data_dir / PAUSE_FILE).touch()


def lock_for_collection(data_dir: Path, waiting: Callable[[], None] = lambda: None) -> sqlite3.Connection:
    """The shared lock for a collection, which always goes first: a phone-book refresh holding it is asked to pause
    (`waiting` is told), and the lock is taken as soon as it does. Another collection holding it means BUSY."""
    try:
        return _taken(data_dir)
    except CollectError:
        if not data_dir.is_dir() or not refresh_running(data_dir):
            raise  # no data folder, or another collection is running
    ask_refresh_to_pause(data_dir)
    waiting()
    deadline = time.monotonic() + PAUSE_WAIT_SECONDS
    try:
        while time.monotonic() < deadline:
            time.sleep(PAUSE_POLL_SECONDS)
            with suppress(CollectError):
                return _taken(data_dir)
    finally:
        (data_dir / PAUSE_FILE).unlink(missing_ok=True)
    raise CollectError("The phone-book refresh did not pause in time. Try again in a few minutes.")


def refresh_running(data_dir: Path) -> bool:
    try:
        lock(data_dir, REFRESH_LOCK).close()
    except CollectError:
        return True
    return False


def _taken(data_dir: Path) -> sqlite3.Connection:
    held = lock(data_dir)
    (data_dir / PAUSE_FILE).unlink(missing_ok=True)  # this collection's own request to pause, now answered
    return held


def wait_for_collection(data_dir: Path, check: Callable[[], None] = lambda: None) -> sqlite3.Connection:
    """For a paused refresh: wait until the collection it paused for has run, then take the shared lock back.
    `check` is called while waiting and raises to stop."""
    while True:
        check()
        time.sleep(PAUSE_POLL_SECONDS)
        if not collection_waiting(data_dir):
            with suppress(CollectError):
                return lock(data_dir)


@dataclass
class _Run:
    """What one collection shares while it reads every source."""

    conn: sqlcipher3.Connection
    fetcher: Fetcher
    roles: jobs.Roles
    out: Output
    progress: Progress = field(default_factory=Progress)
    total: jobs.Counts = field(default_factory=jobs.Counts)
    failed: list[str] = field(default_factory=list)  # could not be downloaded
    investigate: list[str] = field(default_factory=list)  # downloaded, but the data looks wrong; nothing changed
    retired: list[str] = field(default_factory=list)
    stopped_hiring: list[str] = field(default_factory=list)
    unreachable: set[str] = field(default_factory=set)  # sites skipped for the rest of this run
    skipped: Counter = field(default_factory=Counter)  # sources skipped, per unreachable site

    def advance(self, step: str, done: int, total: int, part: jobs.Counts | None = None) -> None:
        """Show where the run is; part is a source group's counts not yet added to the run's total."""
        part = part or jobs.Counts()
        self.progress.step, self.progress.done, self.progress.total = step, done, total
        self.progress.new, self.progress.updated = self.total.new + part.new, self.total.updated + part.updated

    def check_internet(self) -> None:
        self.unreachable = {host for host in sorted(COLLECT_HOSTS) if not self.fetcher.reachable(host)}
        if self.unreachable == COLLECT_HOSTS:
            raise CollectError(
                "No internet connection: none of the job sites could be reached. Check your connection and try again."
            )

    def read_simplify(self, listing: SimplifyList) -> None:
        name, host = simplify.source_name(listing.url), urlsplit(listing.url).hostname
        label = source_label(name)
        if host in self.unreachable:
            self.skipped[host] += 1
            return
        row = self.conn.execute("SELECT etag FROM sources WHERE name = ?", (name,)).fetchone()
        try:
            result = self.fetcher.get_json(listing.url, row[0] if row else None)
            if result is None:
                self.out(f"{label}: unchanged since the last run")
                return
            data, etag = result
            found, skipped = simplify.parse(data, name, listing.level)
            counts = jobs.save(self.conn, name, found, self.roles, now())
        except FetchError as error:
            self.failed.append(f"{label}: {error}")
            return
        except SourceError as error:
            self.investigate.append(f"{label}: {error}")
            return
        with self.conn:  # only after a successful save, so a failed save means a fresh download next time
            self.conn.execute(SAVE_SOURCE, (name, etag, now()))
            self.conn.executemany(LINK_BOARD, simplify.linked_boards(found).items())
        counts.skipped += skipped
        _add_up(self.total, counts)
        self.out(f"{label}: {_describe(counts)}")

    def read_feed(self, name: str, keywords: list[str]) -> None:
        source = FEEDS[name].SOURCE
        label = source_label(source)
        try:
            found, skipped, complete = FEEDS[name].read(self.fetcher, keywords)
            listed = self.conn.execute(LISTED_BY, (source,)).fetchone()[0]
            if not found and listed:  # an empty reply must never close every job
                raise SourceError(f"sent no jobs, but its last good read listed {_plural(listed, 'job')}")
            # what could not be read is not known to be gone
            counts = jobs.save(self.conn, source, found, self.roles, now(), complete=complete and not skipped)
        except Skipped as why:
            self.out(f"{label}: {why}")
            return
        except FetchError as error:
            self.failed.append(f"{label}: {error}")
            return
        except SourceError as error:
            self.investigate.append(f"{label}: {error}")
            return
        counts.skipped += skipped
        _add_up(self.total, counts)
        cut_short = "" if complete else ", the list was cut short"
        self.out(
            f"{label}: {_describe(counts)}{cut_short}" + (", so nothing was closed" if skipped or cut_short else "")
        )

    def switch_off(self, name: str) -> None:
        source = FEEDS[name].SOURCE
        counts = jobs.switch_off(self.conn, source, now())
        _add_up(self.total, counts)
        if counts.unavailable:
            self.out(f"{source_label(source)}: switched off, {_unavailable(counts)}")

    def read_boards(self, extra_boards: list[str]) -> None:
        """Read every board that is not retired, plus extra_boards: one queue per site, all sites at the same time.

        Downloads run in the background, IN_FLIGHT per site; saving stays here, one board at a time, all-or-nothing.
        """
        rows = self.conn.execute(BOARDS_TO_READ).fetchall()  # boards you stopped are left out
        rows = [row for row in rows if row[0].partition(":")[0] in BOARDS]  # a row of another kind is no board to read
        later = {name for name, discovered in rows if discovered} - set(extra_boards)  # yours are never "discovered"
        boards = sorted({name for name, _ in rows} | set(extra_boards), key=lambda board: (board in later, board))
        busiest = max(Counter(map(site_of, boards)).values(), default=0)
        # about one board per allowed request on the site with the most boards
        minutes = _plural(busiest // (60 * self.fetcher.per_second) + 1, "minute")
        self.out(f"Reading {_plural(len(boards), 'company board')}, all sites at the same time (about {minutes})...")
        counts, read = jobs.Counts(), 0
        self.advance("Reading company boards", 0, len(boards))
        with closing(download_boards(self.fetcher, boards, self.unreachable)) as downloads:
            for number, (site, board, download) in enumerate(downloads, 1):
                if download is None:
                    self.skipped[site] += 1
                else:
                    read += self._read_board(board, download, board in extra_boards, counts) == "read"
                self.advance("Reading company boards", number, len(boards), counts)
                if number % PROGRESS_EVERY == 0:
                    self.out(f"  {number:,} of {len(boards):,} boards done")
        _add_up(self.total, counts)
        self.out(f"Company boards: {read:,} of {len(boards):,} read, {_describe(counts)}")

    def _read_board(self, board: str, download: Download, extra: bool, counts: jobs.Counts) -> str:
        """Save one downloaded board; return "read", "missing", "unreachable", "failed" or "investigate"."""
        label = source_label(board)
        try:
            if isinstance(download, BaseException):
                raise download  # a failed download, handled below exactly as before; Ctrl+C goes on up
            found, skipped = download
            reason = self._stopped_hiring(board, label) if not found and not skipped else None
            board_counts = jobs.save(self.conn, board, found, self.roles, now(), reason=reason)
        except NotFound as error:
            self.failed.append(f"{label}: {error}")
            self._count_miss(board, label, extra, counts)
            return "missing"
        except FetchError as error:
            self.failed.append(f"{label}: {error}")
            return "unreachable" if isinstance(error, Unreachable) else "failed"
        except SourceError as error:
            self.investigate.append(f"{label}: {error}")
            return "investigate"
        with self.conn:
            self.conn.execute(SAVE_SOURCE, (board, None, now()))
        board_counts.skipped += skipped
        _add_up(counts, board_counts)
        return "read"

    def _stopped_hiring(self, board: str, label: str) -> str | None:
        """An empty board that listed jobs needs investigation, until it stays empty STOPPED_HIRING_AFTER runs."""
        listed = self.conn.execute(LISTED_BY, (board,)).fetchone()[0]
        if not listed:  # a board that never had jobs, or whose jobs are already unlisted, may be empty
            return None
        with self.conn:
            empty = self.conn.execute(COUNT_EMPTY, (board,)).fetchone()[0]
        if empty < STOPPED_HIRING_AFTER:
            raise SourceError(
                f"sent no jobs, but its last good read listed {_plural(listed, 'job')} (empty {empty} of "
                f"{STOPPED_HIRING_AFTER} runs in a row; then its jobs are marked '{jobs.STOPPED_HIRING}')"
            )
        self.stopped_hiring.append(label)
        return jobs.STOPPED_HIRING

    def _count_miss(self, board: str, label: str, extra: bool, counts: jobs.Counts) -> None:
        with self.conn:
            misses = self.conn.execute(COUNT_MISS, (board,)).fetchone()[0]
            if misses >= RETIRE_AFTER and not extra:
                self.conn.execute("UPDATE sources SET retired_on = ? WHERE name = ?", (now()[:10], board))
                # in the same step: its jobs are no longer listed by it, so Simplify decides for them now
                _add_up(counts, jobs.save(self.conn, board, [], self.roles, now(), reason=jobs.BOARD_SHUT_DOWN))
                self.retired.append(label)

    def problems(self) -> list[str]:
        """Every source that failed, including one line per site that was skipped."""
        skipped = [
            f"{host}: could not be reached; {_plural(count, 'source')} skipped this run, closing nothing "
            f"({BLOCKED_HINT})"
            for host, count in sorted(self.skipped.items())
        ]
        return self.failed + skipped

    def summary(self) -> None:
        total, problems = self.total, self.problems()
        self.out(f"Total: {total.new:,} new, {total.updated:,} updated, {_unavailable(total)}.")
        if not problems:
            self.out("No sources failed.")
        sections = (
            (problems, f"{_plural(len(problems), 'source')} failed:"),
            (
                self.investigate,
                f"Needs investigation ({_plural(len(self.investigate), 'source')}; the data looks different from "
                "usual, so nothing was changed for them):",
            ),
            (
                self.retired,
                f"Stopped reading {_plural(len(self.retired), 'board')} not found {RETIRE_AFTER} runs in a row; "
                f"their jobs are marked '{jobs.BOARD_SHUT_DOWN}' and Simplify now decides for any it also lists "
                "(read again if Simplify links a newer job there, or if you add them to extra_boards):",
            ),
            (
                self.stopped_hiring,
                f"Company stopped hiring ({_plural(len(self.stopped_hiring), 'board')} empty "
                f"{STOPPED_HIRING_AFTER} runs in a row; their jobs are kept and marked '{jobs.STOPPED_HIRING}'):",
            ),
        )
        for lines, heading in sections:
            if lines:
                self.out(heading)
                for line in lines:
                    self.out(f"  - {line}")


def site_of(board: str) -> str:
    """The website a board is downloaded from, e.g. api.lever.co for lever:acme."""
    kind, _, name = board.partition(":")
    return urlsplit(BOARDS[kind].api_url(name)).hostname


def download_boards(fetcher: Fetcher, boards: list[str], unreachable: set[str]) -> Iterator[tuple]:
    """Download boards with one queue per site, all sites at the same time; yields (site, board, download) as each
    finishes, in any order. Saves nothing, so the database is only ever used by the caller.

    `download` is None for a board whose site is in `unreachable`; a site is added there after SKIP_SITE_AFTER boards
    in a row with no answer at all. Close the iterator (or finish it) to stop the downloads.
    """
    queues: dict[str, Queue] = {}
    for board in boards:  # in the given order within each site
        queues.setdefault(site_of(board), Queue()).put(board)
    results, stop, counting, silent = Queue(), threading.Event(), threading.Lock(), Counter()

    def download(site: str, todo: Queue) -> None:  # one of a site's IN_FLIGHT downloaders
        while not stop.is_set():
            try:
                board = todo.get_nowait()
            except Empty:
                return
            if site in unreachable:  # the site stopped answering: the rest of it is skipped
                results.put((site, board, None))
                continue
            kind, _, name = board.partition(":")
            try:
                result = read_board(fetcher, kind, name)
            except BaseException as error:  # even a stop from the dashboard: the caller raises it again
                result = error
            with counting:  # a site's downloaders share one count of boards in a row with no answer
                silent[site] = silent[site] + 1 if isinstance(result, Unreachable) else 0
                if silent[site] == SKIP_SITE_AFTER:  # the site went away mid-run: don't spend hours retrying it
                    unreachable.add(site)
            results.put((site, board, result))

    for site, todo in queues.items():
        for _ in range(IN_FLIGHT * fetcher.per_second):
            threading.Thread(target=download, args=(site, todo), daemon=True).start()
    try:
        for _ in boards:
            yield _next(results)
    finally:
        stop.set()  # after an error or Ctrl+C the downloads stop before their next board


def _next(results: Queue) -> tuple:
    """The next finished download; waits in short steps so Ctrl+C is noticed on every system (Windows too)."""
    while True:
        with suppress(Empty):
            return results.get(timeout=1)


def collect(
    conn: sqlcipher3.Connection,
    config: Config,
    fetcher: Fetcher,
    out: Output = print,
    progress: Progress | None = None,
) -> None:
    """Read Simplify's lists, every board with all sites at once, then the feeds; each source all-or-nothing."""
    progress = progress or Progress()
    run = _Run(conn, fetcher, jobs.Roles.from_settings(config.roles), out, progress)
    run.check_internet()
    with conn:
        run_id = conn.execute("INSERT INTO collect_runs (started_at) VALUES (?)", (now(),)).lastrowid
    outcome = "stopped"
    try:
        lists = config.sources.simplify_lists
        for number, listing in enumerate(lists):
            run.advance("Reading Simplify's lists", number, len(lists))
            run.read_simplify(listing)
        run.advance("Reading Simplify's lists", len(lists), len(lists))
        run.read_boards(config.sources.extra_boards)
        for number, name in enumerate(FEEDS):  # after the boards, so a board's job is known first
            run.advance("Reading job feeds", number, len(FEEDS))
            if name in config.sources.feeds:
                run.read_feed(name, config.roles.keywords)
            else:
                run.switch_off(name)
        run.advance("Reading job feeds", len(FEEDS), len(FEEDS))
        outcome = "done"
    except KeyboardInterrupt:
        outcome = "cancelled"
        raise
    finally:
        failures = run.problems() + [f"needs investigation: {line}" for line in run.investigate]
        unavailable = run.total.unavailable.total()
        with suppress(sqlcipher3.Error), conn:  # a broken database must not hide the original error
            conn.execute(
                "UPDATE collect_runs SET finished_at = ?, outcome = ?, new_jobs = ?, updated_jobs = ?, "
                "closed_jobs = ?, failures = ? WHERE id = ?",
                (now(), outcome, run.total.new, run.total.updated, unavailable, json.dumps(failures), run_id),
            )
    run.summary()


# The job a link was saved as: its board posting (or the typed link, for another site), else a job saved earlier with
# that link, else the oldest job one of whose sources gave it (a list's link, kept when the board's took its place).
# The saved address can differ from the typed one (the board's own link, or a job matched by its details).
SAVED_JOB = """SELECT coalesce((SELECT job_id FROM job_sources WHERE source = ? AND source_job_id = ?),
    (SELECT id FROM jobs WHERE apply_url = ?3), (SELECT min(job_id) FROM job_sources WHERE url = ?3))"""


def saved_job(conn: sqlcipher3.Connection, link: str) -> int | None:
    """The id of the saved job this link belongs to, or None."""
    link = link.strip()
    posting = posting_of(link)
    source = (f"{posting[0]}:{posting[1]}", posting[2]) if posting else ("manual", link)
    return conn.execute(SAVED_JOB, (*source, jobs.clean_url(link))).fetchone()[0]


def add(
    conn: sqlcipher3.Connection,
    fetcher: Fetcher,
    link: str,
    ask: Callable[[str], str] = input,
    details: tuple[str, str] | None = None,
    text: str = "",
) -> str:
    """Save one job the user found; their role and US filters do not apply. Returns what happened.

    For a link that is not on a job board, `details` gives the company and job title; without them, `ask` asks.
    `text` is the job's text pasted by the user, for such a link; a board's own text is better.
    """
    link = link.strip()
    if not host_of(link) or not link.lower().startswith(("https://", "http://")):
        raise CollectError("That is not a web link; it must start with https://")
    if is_simplify_site(link):
        raise CollectError(
            "This is a simplify.jobs link, which the app must not open. "
            "Open it in your browser, click Apply, and add the company's own link instead."
        )
    posting = posting_of(link)
    if posting:
        kind, board, job_id = posting
        source = f"{kind}:{board}"
        job = next((job for job in read_board(fetcher, kind, board)[0] if job.source_job_id == job_id), None)
        if job is None:
            raise CollectError(f"That job is no longer on the {kind.title()} board '{board}'; it may be closed.")
    else:  # another site: stored with its link, and the job's text if you pasted it
        pasted = plain_text(text)
        if len(pasted) > MAX_PASTED:
            raise CollectError(f"The job's text is too long: at most {MAX_PASTED:,} characters.")
        source = "manual"
        job = Job(source=source, source_job_id=link, company="", title="", url=link, locations=[])
        row = conn.execute(SAVED_BY_LINK, (jobs.clean_link(job),)).fetchone()
        if row:
            return _add_text(conn, row, pasted)
        company, title = details or (ask("Company: "), ask("Job title: "))
        job.company, job.title, job.description = company.strip(), title.strip(), pasted or None
        if not job.company or not job.title:
            raise CollectError("Both the company and the job title are needed.")
    counts = jobs.save(conn, source, [job], NO_ROLES, now(), complete=False, chosen=True)
    if counts.skipped:
        raise CollectError("That link cannot be used; copy the job's address straight from the browser.")
    if posting:
        with conn:  # remembered (and no longer retired), so later collections keep this job up to date
            conn.execute(SAVE_SOURCE, (source, None, now()))
    elif not counts.new:  # your entry joined a job saved from elsewhere (its board's id was in the link): name that job
        company, title, description = conn.execute(JOINED, (job.source_job_id,)).fetchone()
        unused = pasted and description != pasted
        return f"Already saved: {company}, {title}" + (UNUSED if unused else "")
    return f"{'Added' if counts.new else 'Already saved'}: {job.company}, {job.title}"


def _add_text(conn: sqlcipher3.Connection, row: tuple, pasted: str) -> str:
    """Pasted text for a saved job: it fills an empty job or replaces what you pasted, never a board's or a feed's."""
    job_id, company, title, description = row
    if not pasted or pasted == description:
        return f"Already saved: {company}, {title}"
    if description and conn.execute(HAS_SOURCE_TEXT, (job_id,)).fetchone():
        return f"Already saved: {company}, {title}. Its text comes from its board or feed, so the text was not changed."
    with conn:  # the job goes back through scoring, by the job_text_changed trigger
        conn.execute("UPDATE jobs SET description = ?, text_by_you = 1 WHERE id = ?", (pasted, job_id))
    return f"Text saved: {company}, {title}"


def show(conn: sqlcipher3.Connection, link: str) -> str:
    """One saved job's status, with each source's own state. Reads only."""
    sql = """SELECT id, company, title, status, status_reason FROM jobs
        WHERE apply_url = :link OR id IN (SELECT job_id FROM job_sources WHERE source_job_id = :link)"""
    job = conn.execute(sql, {"link": jobs.clean_url(link)}).fetchone()
    if job is None:
        raise CollectError("No saved job has that link. Copy the link exactly as it was added or collected.")
    job_id, company, title, status, reason = job
    lines = [f"{company}, {title}", f"Status: {status}" + (f" ({reason})" if reason else ""), "Sources:"]
    entries = conn.execute(
        "SELECT source, listed, unlisted_on, unlisted_reason FROM job_sources WHERE job_id = ? ORDER BY rowid",
        (job_id,),
    )
    for source, listed, since, why in entries:
        lines.append(f"  - {source_label(source)}: {source_state(listed, since, why)}")
    return "\n".join(lines)


def check_settings(config: Config) -> None:
    if not (config.roles.simplify_categories or config.roles.keywords):
        raise CollectError("No roles set in data/config.yaml. Copy the 'roles' section from config.example.yaml.")
    if not (config.sources.simplify_lists or config.sources.extra_boards):
        raise CollectError("No sources set in data/config.yaml. Copy the 'sources' section from config.example.yaml.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.collect", description="Collect matching jobs.")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("add", help="save one job by its link").add_argument("link")
    commands.add_parser("show", help="show one saved job's status and sources").add_argument("link")
    args = parser.parse_args(argv)
    try:
        config = load_config()
        if args.command is None:
            check_settings(config)
        with (
            closing(lock_for_collection(config.data_dir, lambda: print(PAUSING))),  # first: one upgrade at a time
            closing(db.connect(config.data_dir)) as conn,
            closing(Fetcher(per_second=config.requests_per_second)) as fetcher,
        ):
            if args.command == "add":
                print(add(conn, fetcher, args.link))
            elif args.command == "show":
                print(show(conn, args.link))
            else:
                collect(conn, config, fetcher)
    except ERRORS as error:
        print(db.error_line(error), file=sys.stderr)
    except (FetchError, SourceError) as error:  # only `add` lets these through; `collect` lists them per source
        print(f"Error: the job's board could not be read ({error}).", file=sys.stderr)
    except (EOFError, KeyboardInterrupt):
        saved = " Sources finished before you stopped are saved; run it again to continue." if not args.command else ""
        print(f"\nCancelled.{saved}", file=sys.stderr)
    else:
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
