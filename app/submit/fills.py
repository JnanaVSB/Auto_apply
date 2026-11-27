"""A fill (Phase 7): one press of Open and fill or the plugin's toolbar. Here are the form's address, the rules for a
fill, the `fills` row that records it (what the daily limit of different jobs and the pause between jobs read), its
ticket and the one-time pass a browser needs to start. Tickets live in memory: stopping the dashboard ends them all,
and the rows stay. fill_words.py says the rows in plain words."""

import hashlib
import json
import math
import re
import secrets
import stat
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from urllib.parse import unquote, urlsplit

import sqlcipher3

from app.collect import now
from app.config import Config
from app.council import runs
from app.resume import CONTROL
from app.sources import closed_site, is_simplify_site, posting_of
from app.sources.boards import BOARDS
from app.submit import MAX_FIELDS, Form, ashby, compare, greenhouse, lever, load, preview, record, save
from app.submit.fill_words import (
    BROWSER_REMOVED,
    CHANGED_FILE,
    GONE,
    LEFT,
    LOGGED_OUT,
    NOT_SENT,
    NOTHING_TO_FILL,
    REPLACED,
    SAME_FILE,
    SUBMITTED,
    THANKED,
    TOO_FEW,
    TOO_MANY_FIELDS,
    UNEXPECTED_PAGE,
)

SITES = {"greenhouse": greenhouse, "lever": lever, "ashby": ashby}
UNUSED_SECONDS = 5 * 60  # a ticket no browser has taken
RUNNING_SECONDS = 2 * 60 * 60  # a taken ticket
THANKS_SECONDS = 2 * 60  # how long after your press of Submit a thank-you page counts
MAX_PDF = 10 * 1024 * 1024  # bytes
SECRET_QUESTION = re.compile(r"password|passcode|\bpin\b", re.I)  # the same as plugin/watch.js
PDF_NAMES = {"resume": "Resume.pdf", "cover_letter": "Cover-letter.pdf"}  # by slot: no version, and no person's name
ANSWER_FIRST = "Answer the decisions above first, then Open and fill appears."
CONNECT_FIRST = "Connect a browser first: Settings → Browser plugin."
AT_LINK = "SELECT id, open_manually_only FROM jobs WHERE apply_url = ?"
CONNECTED = "SELECT 1 FROM paired_browsers WHERE plugin IS NOT NULL LIMIT 1"
# A started_on later than now, from a moved clock, counts as past: never in today's count, and it causes no wait
UNUSED = """SELECT id FROM fills WHERE job_id = ? AND state = 'waiting' AND started_on BETWEEN ? AND ?
    ORDER BY id DESC LIMIT 1"""
# A job with a fill started today is filled again for free: no count, no wait. Its every fill still has its row
FILLED_TODAY = "SELECT 1 FROM fills WHERE job_id = ? AND started_on BETWEEN ? AND ? LIMIT 1"
COUNTED = "SELECT count(DISTINCT job_id) FROM fills WHERE started_on BETWEEN ? AND ?"  # different jobs today
# only fills a browser that is still paired could have made: once every browser that was there is removed (a new key
# made, as the warning asks), they stop counting
TOOLBAR_COUNTED = """SELECT count(DISTINCT job_id), count(*) FROM fills WHERE toolbar = 1
    AND started_on BETWEEN ? AND ? AND EXISTS (SELECT 1 FROM paired_browsers WHERE added_on <= fills.started_on)"""
NEWEST = "SELECT max(started_on) FROM fills WHERE job_id != ? AND started_on <= ?"  # the pause: between different jobs
ALARM_WITHOUT_LIMIT = 10  # with no daily limit, the toolbar warning reads as at the default one
# toolbar fills today, of any jobs: one job filled again and again is free, so a key that got out could loop one job;
# three for each job of a full default day is far past refilling by hand
ALARM_FILLS = 30
NEW = """INSERT INTO fills (job_id, address, started_on, toolbar, browser, state)
    VALUES (?, ?, ?, ?, ?, 'waiting')"""
# started_on stays, so the pause doesn't move; a later button press never hides that a toolbar pressed, or which browser
REUSE = "UPDATE fills SET toolbar = max(toolbar, ?), browser = coalesce(?, browser) WHERE id = ?"
STARTED = "UPDATE fills SET state = 'started', browser = ?, taken_on = ? WHERE id = ?"
# A row that had its answers stays `sent` or `filled`, whatever ended it. Its read and the read's time go, unless the
# tab just left: that is how a real Submit ends, and "I submitted it" comes after
ENDED = """UPDATE fills SET state = iif(state IN ('sent', 'filled'), state, 'ended'), stop_kind = ?1,
    values_read = iif(?1 = 'gone', values_read, NULL), checked_on = iif(?1 = 'gone', checked_on, NULL) WHERE id = ?2"""
MAX_MORE = 2  # how many times one fill may ask again for questions that appeared late
MORE = "UPDATE fills SET changes = ? WHERE id = ?"
ANSWERED = "UPDATE fills SET state = ?, stop_kind = ?, changes = ? WHERE id = ?"
REPORTED = "UPDATE fills SET state = ?, stop_kind = ?, changes = ?, filled = ? WHERE id = ?"
HANDED = "UPDATE fills SET files = ?, pdfs = ? WHERE id = ?"
READ = "UPDATE fills SET values_read = ?, checked_on = ? WHERE id = ?"
CLICKED = "UPDATE fills SET clicked_on = ? WHERE id = ?"
ALL_WIPED = "UPDATE fills SET values_read = NULL, checked_on = NULL"
# The job looks sent: its newest fill moved on after your press, and you haven't said "I didn't send it"
LOOKS_SENT = """SELECT 1 FROM fills WHERE id = (SELECT max(id) FROM fills WHERE job_id = ?)
    AND left_on IS NOT NULL AND stop_kind IS NOT 'not-sent'"""
LEFT_TO = "UPDATE fills SET left_to = ?, left_on = ? WHERE id = ?"
LOOKED_SENT = "This application looks sent: below, say whether the site took it."
MAX_LEFT_TO = 500  # characters of the address a browser may give
KEPT_PART = re.compile(r"[a-z_-]{0,24}")  # a part of that path kept as it is: a short plain word; any other is *
# Only the job's newest row: a newer press that is still waiting is left alone
UNSENT = """UPDATE fills SET stop_kind = ?, values_read = NULL, checked_on = NULL WHERE state IN ('sent', 'filled')
    AND id = (SELECT max(id) FROM fills WHERE job_id = ?)"""


def form_address(job: dict) -> str | None:
    """Where the job's form is, built only from the job's record; None if the app must not open one."""
    posting = posting_of(job["apply_url"])
    if posting is None or job["open_manually_only"]:
        return None
    site, board, job_id = posting
    address = SITES[site].FORM_PAGE.format(board, job_id)
    return None if closed_site(address) or is_simplify_site(address) else address


def job_at(conn: sqlcipher3.Connection, address: str) -> int | None:
    """The job whose form is at exactly this address, as form_address writes it; anything else is no job."""
    try:
        posting = posting_of(address)
    except ValueError:  # an address that can't even be read
        return None
    if posting is None:
        return None
    site, board, job_id = posting
    link = BOARDS[site].JOB_LINK.format(board, job_id)
    row = conn.execute(AT_LINK, (link,)).fetchone()
    if row is None or form_address({"apply_url": link, "open_manually_only": row[1]}) != address:
        return None
    return row[0]


def why_not(conn: sqlcipher3.Connection, job: dict, found: preview.Preview | None, limits: Config) -> str | None:
    """None if the job can be filled now, else why not: a plain sentence, or "" where the box shows no button and says
    nothing new. `found` is the job's preview. The box, the press and /plugin/fill all ask here."""
    if form_address(job) is None or found is None or record.recorded(conn, job["id"]):
        return ""
    if conn.execute(LOOKS_SENT, (job["id"],)).fetchone():  # free repeats included: you say first
        return LOOKED_SENT
    if found.open:
        return ANSWER_FIRST
    if conn.execute(CONNECTED).fetchone() is None:
        return CONNECT_FIRST
    moment = now()
    if conn.execute(FILLED_TODAY, (job["id"], _midnight(moment), moment)).fetchone():  # a repeat: no count, no wait
        return None
    cap = limits.fills_per_day  # 0: no limit
    if cap and conn.execute(COUNTED, (_midnight(moment), moment)).fetchone()[0] >= cap:
        jobs = "1 job" if cap == 1 else f"{cap} different jobs"
        return (
            f"Today's limit of {jobs} is reached: a job already filled today can be filled again; others tomorrow, "
            "or raise or switch off the limit in Settings."
        )
    newest = conn.execute(NEWEST, (job["id"], moment)).fetchone()[0]
    if newest is None:
        return None
    passed = datetime.fromisoformat(moment) - datetime.fromisoformat(newest)
    minutes = math.ceil((limits.fill_pause_minutes * 60 - passed.total_seconds()) / 60)
    if minutes > 0:
        left = "1 minute" if minutes == 1 else f"{minutes} minutes"
        return f"This job's fill can start in {left}: that's the pause between different jobs you set in Settings."
    return None


def toolbar_started(conn: sqlcipher3.Connection) -> int:
    """How many different jobs the toolbar started a fill of today."""
    return _toolbar_today(conn)[0]


def toolbar_heavy(conn: sqlcipher3.Connection, cap: Callable[[], int]) -> bool:
    """Whether the toolbar started half of today's limit of different jobs or more, or ALARM_FILLS fills of any jobs:
    the key of its browser may not be only yours. With no limit it warns as at the default one. A warning only: it
    stops nothing. The limit is asked for only when some fill started, so a quiet day never reads the settings."""
    jobs, started = _toolbar_today(conn)
    return jobs > 0 and (started >= ALARM_FILLS or 2 * jobs >= (cap() or ALARM_WITHOUT_LIMIT))


def _toolbar_today(conn: sqlcipher3.Connection) -> tuple[int, int]:
    """The different jobs and the fills the toolbar started today, by browsers still paired."""
    moment = now()
    return conn.execute(TOOLBAR_COUNTED, (_midnight(moment), moment)).fetchone()


def why_not_read(conn: sqlcipher3.Connection, job: dict) -> str | None:
    """None if the plugin can read the job's form now, else why not: a plain sentence, or "" where the box shows no
    button and says nothing new. Only a form the app can't read itself is read this way."""
    address = form_address(job)
    if address is None or posting_of(address)[0] != "ashby" or record.recorded(conn, job["id"]):
        return ""
    if runs.last_done(conn, job["id"]) is None:
        return ""
    return None if conn.execute(CONNECTED).fetchone() else CONNECT_FIRST


class BadForm(Exception):  # noqa: N818 (a refusal)
    """The list a browser sent can't be read."""


@dataclass
class Ticket:
    id: str
    job: int
    address: str  # the exact address a browser must ask from
    site: str
    fill: int | None  # its row in `fills`; a read has none, so the row updates match nothing
    browser: int | None  # the paired browser; None for a button press until one takes it
    ends: float
    taken: bool = False
    answered: bool = False  # the browser has had its answer: it gets one, so a reload can't fill again
    changes: list[dict] = field(default_factory=list)  # all the compare said, uncut, so a report's count stays true
    # every key the form has shown so far, so a late question is told from a seen one
    drawn: frozenset[str] = frozenset()
    asked_again: int = 0  # how many times the browser asked again for questions that appeared late
    unsent: list[dict] = field(default_factory=list)  # the answers of yours the compare kept out, each with its reason
    questions: dict[str, str] = field(default_factory=dict)  # each key in the pack, with the app's own saved label
    reported: bool = False  # the browser has said how it went: it says so once
    files: dict[str, tuple[Path, dict]] = field(default_factory=dict)  # each PDF in the pack, with what `pdfs` keeps
    handed: list[str] = field(default_factory=list)  # the slots given out: each goes once
    known: frozenset[str] = frozenset()  # the keys a read may keep as they are
    names: dict[str, str] = field(default_factory=dict)  # each file key in the pack, with the name its PDF goes by
    read: dict = field(default_factory=dict)  # the read held on the row
    clicked: float | None = None  # when you last pressed the site's Submit
    mode: str = "fill"  # or "read": the plugin reads the form and fills nothing


@dataclass
class Tickets:
    """The fills that can start or are running, one per job. `end_*` mark the rows without saving, so the caller's own
    `with conn:` holds them with its change, which comes first: a busy database then drops nothing."""

    clock: Callable[[], float] = time.monotonic
    tickets: dict[int, Ticket] = field(default_factory=dict)  # by job

    def make(
        self,
        conn: sqlcipher3.Connection,
        job: dict,
        found: preview.Preview | None,
        limits: Config,
        browser_id: int | None = None,
        name: str | None = None,
    ) -> str | None:
        """The rules, then the row, then the ticket, with nothing to wait for in between, so two presses can't both
        slip under the cap; `browser_id` and `name` are the toolbar's. Why not (see why_not) if refused, else None. A
        busy database raises, and leaves no ticket."""
        reason = why_not(conn, job, found, limits)
        if reason is not None:
            return reason
        old, moment, address = self._live().get(job["id"]), now(), form_address(job)
        toolbar, unused = browser_id is not None, _unused(conn, job["id"], moment)
        with conn:
            conn.execute(record.WIPED, (job["id"],))
            if old and old.taken:
                conn.execute(ENDED, (REPLACED, old.fill))
            if unused is None:
                fill = conn.execute(NEW, (job["id"], address, moment, toolbar, name)).lastrowid
            else:
                fill = unused
                conn.execute(REUSE, (toolbar, name, fill))
        self.tickets[job["id"]] = Ticket(
            secrets.token_urlsafe(32), job["id"], address, posting_of(job["apply_url"])[0], fill, browser_id,
            self.clock() + UNUSED_SECONDS,
        )  # fmt: skip
        return None

    def make_read(self, conn: sqlcipher3.Connection, job: dict) -> str | None:
        """A ticket to read the job's form. It has no row, so no cap, pause or trail, but it is a newer press all the
        same: it ends a running fill and wipes the job's reads. Why not (see why_not_read) if refused, else None."""
        reason = why_not_read(conn, job)
        if reason is not None:
            return reason
        old, address = self._live().get(job["id"]), form_address(job)
        with conn:
            conn.execute(record.WIPED, (job["id"],))
            if old and old.taken:
                conn.execute(ENDED, (REPLACED, old.fill))
        self.tickets[job["id"]] = Ticket(
            secrets.token_urlsafe(32), job["id"], address, posting_of(address)[0], None, None,
            self.clock() + UNUSED_SECONDS, mode="read",
        )  # fmt: skip
        return None

    def take(self, conn: sqlcipher3.Connection, address: str, browser_id: int, name: str) -> Ticket | None:
        """The untaken ticket for exactly this address, once, now this browser's; a toolbar ticket only for its own
        browser. The row is saved first, so a busy database raises and uses nothing up."""
        for ticket in self._live().values():
            if ticket.address == address and not ticket.taken and ticket.browser in (None, browser_id):
                with conn:
                    conn.execute(STARTED, (name, now(), ticket.fill))
                ticket.browser, ticket.taken, ticket.ends = browser_id, True, self.clock() + RUNNING_SECONDS
                return ticket
        return None

    def running(self, ticket_id: str, browser_id: int) -> Ticket | None:
        """This browser's taken ticket with this id."""
        for ticket in self._live().values():
            if ticket.id == ticket_id and ticket.taken and ticket.browser == browser_id:
                return ticket
        return None

    def answer(self, conn: sqlcipher3.Connection, data_dir: Path, ticket: Ticket, items: list) -> list[dict] | None:
        """What goes to the browser, from the fields it says the form shows; None for a stop, and an empty list when
        the form matched with nothing to fill. Every ending is saved here. BadForm if the list can't be read."""
        if len(items) > MAX_FIELDS:  # none of them is read
            self.save_answer(conn, ticket, [], TOO_MANY_FIELDS)
            return None
        try:
            fields = compare.fields_from(items)
        except ValueError:
            raise BadForm from None
        found = preview.preview(conn, data_dir, ticket.job)
        ticket.known = frozenset(
            line.field.key
            for line in (found.lines if found else ())
            if line.status != "hidden" and line.field.kind != "file" and not SECRET_QUESTION.search(line.field.label)
        )
        ticket.drawn = frozenset(drawn.key for drawn in fields)
        passed, changes = compare.compare(found.lines if found else (), fields, SITES[ticket.site].DRAWN)
        if not passed:
            self.save_answer(conn, ticket, changes, UNEXPECTED_PAGE)
            return None
        documents = record.documents(conn, data_dir, ticket.job)
        answers, unsent = compare.pack(passed, documents)
        ticket.unsent = compare.not_sent(found.lines, changes) + unsent
        changes += unsent
        # the trail first: if this can't be saved, nothing goes out
        self.save_answer(conn, ticket, changes, None if answers else NOTHING_TO_FILL)
        labels = {line.field.key: line.field.label for line, _ in passed}
        ticket.questions = {answer["key"]: labels[answer["key"]] for answer in answers}
        slots = {answer["key"]: answer["value"]["slot"] for answer in answers if answer["kind"] == "file"}
        ticket.files = {
            slot: (
                documents[slot][1],
                {
                    "version": runs.last_done(conn, ticket.job, slot)["version"],
                    "sha256": record.sha256(documents[slot][1]),
                },
            )
            for slot in slots.values()
        }
        ticket.names = {key: PDF_NAMES[slot] for key, slot in slots.items()}
        return answers

    def more(self, conn: sqlcipher3.Connection, data_dir: Path, ticket: Ticket, items: list) -> list[dict]:
        """The lines for questions that appeared after the first answer: only keys the form hadn't shown yet, never a
        file, never one twice, and only MAX_MORE times. The trail is saved before they go out. BadForm if the list can't
        be read."""
        ticket.asked_again += 1
        if len(items) > MAX_FIELDS:
            return []
        try:
            fields = compare.fields_from(items)
        except ValueError:
            raise BadForm from None
        late = {drawn.key for drawn in fields} - ticket.drawn
        ticket.drawn |= late
        if not late or (found := preview.preview(conn, data_dir, ticket.job)) is None:
            return []
        passed, changes = compare.compare(found.lines, fields, SITES[ticket.site].DRAWN)
        failed = late - {drawn.key for _, drawn in passed}
        ticket.drawn -= failed  # a late question that failed the compare may come again, drawn right
        fresh = [(line, drawn) for line, drawn in passed if drawn.key in late and line.field.kind != "file"]
        answers, unsent = compare.pack(fresh, {})
        # the questions now seen: answered ones and failed ones, which say their real reason, not "didn't see it"
        asked = {line.field.label for line, _ in fresh} | {
            line.field.label for line in found.lines if line.field.key in failed
        }
        now_seen = [change for change in changes if change["question"] in asked]

        def kept(older: list[dict]) -> list[dict]:  # without the older notes of the questions just compared again
            return [change for change in older if change["question"] not in asked]

        updated = [*kept(ticket.changes), *now_seen, *unsent]
        with conn:
            conn.execute(MORE, (_json(compare.at_most(updated)), ticket.fill))
        ticket.changes = updated
        ticket.unsent = [*kept(ticket.unsent), *compare.not_sent(found.lines, now_seen), *unsent]
        labels = {line.field.key: line.field.label for line, _ in fresh}
        ticket.questions |= {answer["key"]: labels[answer["key"]] for answer in answers}
        return answers

    def read_form(self, conn: sqlcipher3.Connection, ticket: Ticket, items: list) -> str | None:
        """Saves the fields a browser says the form shows as the job's form; why not if it can't, and either way that
        uses the ticket up. BadForm if the list can't be read leaves it. Saved first: a busy database raises and uses
        nothing up. Saved answers stay, by their keys, unless a symbol changed what they answer; questions that have
        gone are counted, so the box says so, and with under half left the saved form stays."""
        if len(items) > MAX_FIELDS:  # none of them is read
            del self.tickets[ticket.job]
            return UNEXPECTED_PAGE
        try:
            fields = SITES[ticket.site].form(compare.fields_from(items)).fields
        except ValueError:
            raise BadForm from None
        saved = load(conn, ticket.job)
        had = {field.key: field for field in saved[0].fields if field.kind != "hidden"} if saved else {}
        still = [field for field in fields if field.key in had]
        enough = bool(fields) and 2 * len(still) >= len(had)  # a page half drawn never replaces a good form
        if enough:
            preview.asked_something_else(conn, ticket.job, had, fields)  # `save` commits this, or rolls it back
            save(conn, ticket.job, Form(fields), "browser", unread=len(had) - len(still))
        del self.tickets[ticket.job]
        return None if enough else TOO_FEW

    def closed_by_record(self, conn: sqlcipher3.Connection, ticket: Ticket) -> bool:
        """Whether the job has its record, which ends the ticket: a busy database can save "I submitted it" and not end
        its fill."""
        if not record.recorded(conn, ticket.job):
            return False
        with conn:
            self.end_job(conn, ticket.job)
        return True

    def save_answer(
        self, conn: sqlcipher3.Connection, ticket: Ticket, changes: list[dict], stop: str | None = None
    ) -> None:
        """Saves how the browser's answer ended, before it goes out: a busy database raises and uses nothing up. `stop`
        is why nothing goes out; that ends the ticket, so a later press can't overwrite why."""
        state = "sent" if stop is None else "stopped"
        with conn:
            conn.execute(ANSWERED, (state, stop, _json(compare.at_most(changes)), ticket.fill))
        ticket.answered, ticket.changes = True, changes
        if stop:
            del self.tickets[ticket.job]

    def report(
        self, conn: sqlcipher3.Connection, ticket: Ticket, stop: str | None, filled: list[str], left: dict[str, str]
    ) -> list[dict]:
        """How the fill went, from the browser: `filled` keys, and each `left` key with why, which wins, as a line that
        didn't stick is in both. Only the pack's keys count, each said in the app's own words, so nothing a page wrote
        is kept. What you must act on comes first, so it's never lost in the count. Saved first: a busy database raises
        and changes nothing. `stop` is why it stopped; that ends the ticket, and a row with its answers stays `sent`."""
        state = "filled" if stop is None else "sent" if ticket.answered else "stopped"
        questions = ticket.questions.items()
        lines = [{"question": question, "what": LEFT[left[key]]} for key, question in questions if key in left]
        done = [question for key, question in questions if key in filled and key not in left]
        # a pick that read back no longer says its choices weren't checked
        stale = [{"question": question, "what": compare.CHOICES_UNCHECKED} for question in done]
        changes = compare.at_most(lines + [change for change in ticket.changes if change not in stale])
        with conn:
            conn.execute(REPORTED, (state, stop, _json(changes), _json(done), ticket.fill))
        ticket.reported = True
        if stop:
            del self.tickets[ticket.job]
        return lines

    def hand(self, conn: sqlcipher3.Connection, ticket: Ticket, slot: str) -> None:
        """Saves that this PDF goes out, before it does: a busy database raises and uses nothing up."""
        handed = [*ticket.handed, slot]
        with conn:
            conn.execute(HANDED, (_json(handed), _json({name: ticket.files[name][1] for name in handed}), ticket.fill))
        ticket.handed = handed

    def reread(self, conn: sqlcipher3.Connection, ticket: Ticket, values: dict, clicked: bool) -> None:
        """What the form holds now, kept only for keys the app knows; of a file box only whether it still shows our PDF,
        as another file's name may hold a person's. It replaces the held read whole, or not at all: it must have
        something filled and at least half as many as the held one, so a form reset after Submit is ignored. `clicked`
        is your press of Submit, which counts even when the read doesn't. Saved first: a busy database raises and
        changes nothing."""
        read = {key: _clean(value) for key, value in values.items() if key in ticket.known}
        read |= {key: _file_verdict(values[key], name) for key, name in ticket.names.items() if key in values}
        count, held = sum(map(_filled, read.values())), sum(map(_filled, ticket.read.values()))
        accepted, moment = count >= 1 and 2 * count >= held, now()
        with conn:
            if accepted:
                conn.execute(READ, (_json(read), moment, ticket.fill))
            if clicked:
                conn.execute(CLICKED, (moment, ticket.fill))
        if accepted:
            ticket.read = read
        if clicked:
            ticket.clicked = self.clock()

    def can_thank(self, ticket: Ticket) -> bool:
        """Whether a thank-you page counts for this ticket: its site is switched on, and you pressed Submit just now."""
        pressed = ticket.clicked is not None and self.clock() - ticket.clicked <= THANKS_SECONDS
        return pressed and bool(SITES[ticket.site].DRAWN.thanks)

    def thanked(self, conn: sqlcipher3.Connection, data_dir: Path, ticket: Ticket, job: dict) -> bool:
        """The site's thank-you page after your press: records it as "I submitted it" would, with today's date, and says
        if it did. A refused record changes nothing, so the box still says it looks sent."""
        found = preview.preview(conn, data_dir, ticket.job)
        try:
            record.submit(conn, data_dir, job, date.today(), found.lines if found else None)
        except record.Refused:
            return False
        with conn:
            self._end(conn, [(ticket, THANKED)])
        return True

    def gone(self, conn: sqlcipher3.Connection, ticket: Ticket, left_to: str | None = None) -> None:
        """The form's tab closed or moved on: the fill ends, its read stays and nothing is recorded. Where it went is
        kept, and the job looks sent, only when your press of Submit was reported less than 2 minutes before and the
        browser says it went to another page of the form's own site (see moved_on)."""
        pressed = ticket.clicked is not None and self.clock() - ticket.clicked <= THANKS_SECONDS
        where = moved_on(ticket.address, left_to) if pressed else None
        with conn:
            if where:
                conn.execute(LEFT_TO, (where, now(), ticket.fill))
            self._end(conn, [(ticket, GONE)])

    def not_sent(self, conn: sqlcipher3.Connection, job_id: int) -> None:
        """I didn't send it: closes the job's newest fill if its answers went, with or without a ticket. Nothing is
        recorded, and the fill still counts: it went out."""
        with conn:
            closed = conn.execute(UNSENT, (NOT_SENT, job_id)).rowcount
        if closed:
            self.tickets.pop(job_id, None)

    def end_browser(self, conn: sqlcipher3.Connection, browser_id: int) -> None:
        """A removed browser's running and toolbar tickets; a button ticket nobody took stays for another browser. Every
        read goes, as a row names its browser only in words."""
        self._wipe_all(conn)
        self._end(conn, [(ticket, BROWSER_REMOVED) for ticket in self._live().values() if ticket.browser == browser_id])

    def end_all(self, conn: sqlcipher3.Connection) -> None:
        """Every ticket and read, for "Log out all devices"; a button ticket nobody took had no browser to remove."""
        self._wipe_all(conn)
        live = self._live().values()
        self._end(conn, [(ticket, LOGGED_OUT if ticket.browser is None else BROWSER_REMOVED) for ticket in live])

    def end_job(self, conn: sqlcipher3.Connection, job_id: int) -> None:
        """The job's ticket, if it has one, at "I submitted it"."""
        ticket = self._live().get(job_id)
        self._end(conn, [(ticket, SUBMITTED)] if ticket else [])

    def _end(self, conn: sqlcipher3.Connection, ended: list[tuple[Ticket, str]]) -> None:
        conn.executemany(ENDED, [(kind, ticket.fill) for ticket, kind in ended])
        for ticket, _ in ended:
            del self.tickets[ticket.job]

    def _wipe_all(self, conn: sqlcipher3.Connection) -> None:
        conn.execute(ALL_WIPED)
        for ticket in self.tickets.values():
            ticket.read = {}

    def _live(self) -> dict[int, Ticket]:
        """The tickets still in time; the others are forgotten, and their rows stay as they are."""
        moment = self.clock()
        self.tickets = {job: ticket for job, ticket in self.tickets.items() if moment <= ticket.ends}
        return self.tickets


def named_pdf(data_dir: Path, ticket: Ticket, slot: str) -> bytes | None:
    """The PDF the pack named, byte for byte, so a newer one can't slip in; None if it isn't a plain file in the job's
    own folder, is too big, isn't a PDF or has changed. A link can't lead out, as only real paths are compared."""
    path, handed = ticket.files[slot]
    folder = data_dir.resolve() / "documents" / str(ticket.job)
    try:
        real = path.resolve()
        found = real.stat()
        if not (real.is_relative_to(folder) and stat.S_ISREG(found.st_mode) and found.st_size <= MAX_PDF):
            return None
        data = real.read_bytes()
    except (OSError, RuntimeError):  # RuntimeError: a link that leads to itself
        return None
    return data if data.startswith(b"%PDF-") and hashlib.sha256(data).hexdigest() == handed["sha256"] else None


def _json(items: list | dict) -> str:
    return json.dumps(items, ensure_ascii=False)


def _clean(value: str | list[str]) -> str | list[str]:
    return CONTROL.sub("", value) if isinstance(value, str) else [CONTROL.sub("", text) for text in value]


def _file_verdict(value: str | list[str], name: str) -> str:
    shown = _clean(value)
    if not _filled(shown):
        return ""
    return SAME_FILE if shown == name else CHANGED_FILE


def _filled(value: str | list[str]) -> bool:
    return any(text.strip() for text in ([value] if isinstance(value, str) else value))


def _unused(conn: sqlcipher3.Connection, job_id: int, moment: str) -> int | None:
    """The row of the job's fill made today that no browser took, even if its ticket has gone: nothing went out."""
    row = conn.execute(UNUSED, (job_id, _midnight(moment), moment)).fetchone()
    return row[0] if row else None


def moved_on(form: str, address: object) -> str | None:
    """The page the form's tab moved on to, as kept: the form's own site, another path, no ? or # part, and each path
    part that isn't a short plain word (KEPT_PART) written as *, so a number, a name with a dot, an e-mail or a token
    stays out. None for anything else, a reload of the form's own page included, as the plugin compares it (_page)."""
    if not isinstance(address, str) or not address.isascii() or len(address) > MAX_LEFT_TO or "?" in address:
        return None
    if "#" in address or any(not 32 < ord(letter) < 127 for letter in address):
        return None
    try:
        went, came = urlsplit(address), urlsplit(form)
    except ValueError:
        return None
    if (went.scheme, went.netloc) != ("https", came.netloc) or not went.path.startswith("/"):
        return None
    if _page(went.path) == _page(came.path):
        return None
    path = "/".join(part if KEPT_PART.fullmatch(part) else "*" for part in went.path.split("/"))
    return f"https://{went.netloc}{path}"


def _page(path: str) -> str:
    """A path as the plugin's pageOf compares it too: each %XX read as that one character, no / at the end, in small
    letters. So the form's own page with a / added, in capitals or with a letter written as %XX is the same page."""
    return unquote(path, encoding="latin-1").rstrip("/").lower()


def _midnight(moment: str) -> str:
    """When the laptop's own day began, in UTC as `started_on` is, so an evening in Phoenix is still today."""
    day = datetime.fromisoformat(moment).astimezone().date()
    return datetime.combine(day, datetime.min.time()).astimezone(UTC).isoformat(timespec="seconds")
