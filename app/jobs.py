"""Rules shared by every source (roles, US location, level, remote, links) and saving one source's jobs."""

import json
import re
from collections import Counter
from dataclasses import dataclass, field
from itertools import groupby
from operator import itemgetter
from typing import NamedTuple
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import sqlcipher3

from app import places
from app.config import RoleSettings
from app.sources import Job, Pay, gh_jid_of, is_simplify_site, posting_of
from app.sources.boards import BOARDS

LEVELS = (  # first match wins, so "Associate Director" is staff+ and "Engineer II" is mid
    ("intern", r"intern|internship|co-?op"),
    ("new grad", r"new grad|new graduate|university graduate|early career"),
    ("staff+", r"staff|principal|distinguished|director|head of"),
    ("senior", r"senior|sr\.?|lead"),
    ("mid", r"(?-i:II|III)"),
    ("entry", r"junior|jr\.?|entry level|associate|engineer (?-i:I)"),
)
LEVEL_PATTERNS = [(level, places.whole_words(words)) for level, words in LEVELS]
TRACKING = {"ref", "src", "source", "gh_src", "lever-source", "lever-origin", "trk"}
NOT_KNOWN = (None, "", "[]", "unknown", "unclear")  # never replace a known value when merging
SIMPLIFY_OWNS = {"company", "level", "role_category", "sponsorship", "terms"}  # company boards own the rest
MAX_TEXT = 100_000  # characters of a board's or a feed's text kept for one job, its mark included; never yours
CUT_NOTE = f"\n\n[The job's text was cut here: it is longer than {MAX_TEXT:,} characters. The rest is on its page.]"
CLEAN_CUT = 200  # a cut goes back at most this far to a space or line end; else it is made at the cap
FIELDS = (
    "company", "title", "locations", "us_location", "remote", "level", "role_category", "sponsorship", "terms",
    "description", "salary", "date_posted",
)  # fmt: skip
PAY = ("salary_min", "salary_max", "salary_currency", "salary_period", "salary_yearly")  # one unit: never mixed
SORTED_CURRENCY = "USD"  # only pay in this currency gets a sort key: there is no exchange rate
# A sort key is the range's low end times its period's factor. Only pay stated per year has one; adding
# "hour": 2080, "month": 12, "week": 52, "day": 260 here would give those a yearly key too (the owner's choice).
YEARLY_FACTOR = {"year": 1}
SELECT_FIELDS = f"""SELECT {", ".join(FIELDS + PAY)}, added_by_you, check_location, location_by_you, text_by_you
    FROM jobs WHERE id = ?"""  # noqa: S608 (fixed names)
INSERT_JOB = """INSERT INTO jobs (apply_url, match_key, first_seen, last_seen, status, open_manually_only,
    added_by_you, company, title, locations, us_location, remote, level, role_category, sponsorship, terms,
    description, salary, date_posted, text_by_you, salary_min, salary_max, salary_currency, salary_period,
    salary_yearly)
    VALUES (:apply_url, :match_key, :now, :now, 'open', :manual, :chosen, :company, :title, :locations, :us_location,
    :remote, :level, :role_category, :sponsorship, :terms, :description, :salary, :date_posted, :text_by_you,
    :salary_min, :salary_max, :salary_currency, :salary_period, :salary_yearly)"""
UPDATE_JOB = """UPDATE jobs SET last_seen = :now, company = :company, title = :title, locations = :locations,
    us_location = :us_location, remote = :remote, level = :level, role_category = :role_category,
    sponsorship = :sponsorship, terms = :terms, description = :description, salary = :salary,
    salary_min = :salary_min, salary_max = :salary_max, salary_currency = :salary_currency,
    salary_period = :salary_period, salary_yearly = :salary_yearly,
    date_posted = :date_posted, added_by_you = :added, check_location = :check, text_by_you = :text_by_you
    WHERE id = :id"""
# Who owns a job's details: the first Simplify entry / company-board entry that found it (see SIMPLIFY_OWNS),
# or, when the job has none of that kind, the first entry of any kind. Entries are job_sources rows. A feed is no board.
OWNERS = """SELECT
    (SELECT min(rowid) FROM job_sources WHERE job_id = :id AND source LIKE 'simplify:%'),
    (SELECT min(rowid) FROM job_sources WHERE job_id = :id AND source NOT LIKE 'simplify:%'
        AND source NOT LIKE 'feed:%'),
    (SELECT min(rowid) FROM job_sources WHERE job_id = :id),
    (SELECT rowid FROM job_sources WHERE source = :source AND source_job_id = :source_job_id)"""
# Why a source stopped listing a job; a job that is not open shows the reason of its deciding source.
REMOVED_FROM_BOARD, REMOVED_FROM_SIMPLIFY = "removed from its board", "removed from Simplify"
INACTIVE = "inactive on Simplify"  # only Simplify marks jobs inactive
NOT_IN_FEED, FEED_OFF = "no longer in the feed", "feed turned off"
BOARD_SHUT_DOWN, STOPPED_HIRING = "board shut down", "company stopped hiring"
NOT_RECORDED = "reason not recorded (before 2026-10-21)"  # filled in on the source's next successful read
SAVE_ENTRY = """INSERT INTO job_sources (source, source_job_id, job_id, listed, unlisted_on, unlisted_reason, url,
    title) VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (source, source_job_id) DO UPDATE SET job_id = excluded.job_id,
    listed = excluded.listed, unlisted_reason = excluded.unlisted_reason, url = excluded.url, title = excluded.title,
    unlisted_on = CASE WHEN excluded.listed THEN NULL WHEN job_sources.listed THEN excluded.unlisted_on
        ELSE job_sources.unlisted_on END"""  # the day it stopped being listed is kept on later runs
UNLIST = """UPDATE job_sources SET listed = 0, unlisted_reason = ?,
    unlisted_on = CASE WHEN listed THEN ? ELSE unlisted_on END WHERE source = ? AND source_job_id = ?"""
# Not on the Tracker: no card, nothing sent, no finished resume (which is what puts a job in the Ready lane).
NOT_ON_TRACKER = """NOT EXISTS (SELECT 1 FROM tracker WHERE job_id = {job})
    AND NOT EXISTS (SELECT 1 FROM submissions WHERE job_id = {job})
    AND NOT EXISTS (SELECT 1 FROM preparations WHERE job_id = {job} AND kind = 'resume' AND status = 'done')"""
# A job a new posting may join without hiding it or rewriting a job with a record: open, wanted, not on the Tracker.
FREE = f"j.status = 'open' AND j.not_interested = 0 AND {NOT_ON_TRACKER.format(job='j.id')}"
ON_FEEDS_ONLY = "NOT EXISTS (SELECT 1 FROM job_sources WHERE job_id = j.id AND source NOT LIKE 'feed:%')"
NOT_ADDED_BY_YOU = (
    "j.added_by_you = 0 AND NOT EXISTS (SELECT 1 FROM job_sources WHERE job_id = j.id AND source = 'manual')"
)
# Only another source's job: one source's separate postings with the same title stay separate. A job you add and a
# job on feeds stay apart, whichever came first: both often have no places, and two visible jobs beat a hidden join.
# A job only on feeds is joined only if it is free, and a feed joins only a free job.
SAME_PLACES = f"""SELECT id, apply_url FROM jobs j INDEXED BY jobs_match_key WHERE match_key = :key
    AND id NOT IN (SELECT job_id FROM job_sources WHERE source = :source)
    AND (NOT {ON_FEEDS_ONLY} OR (:source != 'manual' AND {FREE}))
    AND (:source NOT LIKE 'feed:%' OR ({FREE} AND {NOT_ADDED_BY_YOU}))"""  # noqa: S608 (fixed text)
# A Greenhouse job and a company page that carries its id (?gh_jid=) are one job: the ids are unique across boards.
# Whichever comes first, they join only if the saved job is one a feed may join, has the same company name and holds
# no entry of the newcomer's source yet (see _gh_twin): a link alone must not rewrite or hide a job, nor put two
# entries of one list on one job. By a range on the (source, source_job_id) key (; is the character after :), read
# first through CROSS JOIN: LIKE would read every entry, and starting from jobs every open job.
GH_BY_ID = f"""SELECT j.id, j.company FROM job_sources s CROSS JOIN jobs j ON j.id = s.job_id
    WHERE s.source >= 'greenhouse:' AND s.source < 'greenhouse;' AND s.source_job_id = ?
    AND j.id NOT IN (SELECT job_id FROM job_sources WHERE source = ?)
    AND {FREE} AND {NOT_ADDED_BY_YOU} ORDER BY j.id"""  # noqa: S608 (fixed text)
# Read once a save, with no index: a free job you didn't add, whose link carries an id
GH_LINKED = f"""SELECT id, company, apply_url FROM jobs j WHERE instr(apply_url, 'gh_jid=') > 0
    AND {FREE} AND {NOT_ADDED_BY_YOU} ORDER BY id"""  # noqa: S608 (fixed text)
# The oldest free job with a company and title, whatever its places (see _same_name): for a feed, one it doesn't list
# yet and you didn't add; for anything else, one on feeds and nothing else. By a range on match_key, on that index by
# name: left to itself, SQLite would read every open job for each posting.
FEED_JOINS = f"""SELECT id, apply_url FROM jobs j INDEXED BY jobs_match_key WHERE match_key >= ? AND match_key < ?
    AND {FREE} AND {NOT_ADDED_BY_YOU}
    AND id NOT IN (SELECT job_id FROM job_sources WHERE source = ?) ORDER BY id"""  # noqa: S608 (fixed text)
JOINS_A_FEED = f"""SELECT id, apply_url FROM jobs j INDEXED BY jobs_match_key WHERE match_key >= ? AND match_key < ?
    AND {FREE} AND {ON_FEEDS_ONLY} ORDER BY id"""  # noqa: S608 (fixed text)
# The Greenhouse ids a saved job has through its own board entries (its link's gh_jid is the other source of one)
GH_IDS_OF = (
    "SELECT source_job_id FROM job_sources WHERE job_id = ? AND source >= 'greenhouse:' AND source < 'greenhouse;'"
)
# A job whose company-page link the gh_jid repair may replace with its board's own (see _save_one): open, wanted, not
# yours, no Tracker card and nothing sent. Unlike FREE, a finished resume (the Ready lane) doesn't stop it: what the
# job has is kept by its id. Only this repair reads it; joins and a feed's take-over go by FREE.
REPAIRABLE = f"""SELECT apply_url FROM jobs j WHERE id = ? AND j.status = 'open' AND j.not_interested = 0
    AND NOT EXISTS (SELECT 1 FROM tracker WHERE job_id = j.id)
    AND NOT EXISTS (SELECT 1 FROM submissions WHERE job_id = j.id) AND {NOT_ADDED_BY_YOU}"""  # noqa: S608 (fixed text)
TAKES_THE_LINK = f"SELECT 1 FROM jobs j WHERE id = ? AND {FREE} AND {ON_FEEDS_ONLY}"  # noqa: S608 (fixed text)
# A list's job whose link gives way to the board's own posting that joined it by name and places (see _save_one): free
# and not yours; its link already kept on one of its Simplify entries, so it is never lost; and the board's link no
# other job's (apply_url is UNIQUE)
GIVES_WAY = f"""SELECT apply_url FROM jobs j WHERE id = :id AND apply_url != :url AND match_key = :key
    AND {FREE} AND {NOT_ADDED_BY_YOU}
    AND EXISTS (SELECT 1 FROM job_sources WHERE job_id = j.id AND source LIKE 'simplify:%' AND url = j.apply_url)
    AND NOT EXISTS (SELECT 1 FROM jobs WHERE apply_url = :url)"""  # noqa: S608 (fixed text)
# A feed's listed entries, but for jobs on the Tracker: switching a feed off must not turn a card closed.
OFF_THE_TRACKER = f"""SELECT source_job_id FROM job_sources s WHERE source = ? AND listed = 1
    AND {NOT_ON_TRACKER.format(job="s.job_id")}"""  # noqa: S608 (fixed text)
# Every source entry of the jobs `source` has. 'closed' is never set or changed here; it is left for a later phase.
ENTRIES = """SELECT j.id, j.status, j.status_reason, s.listed, s.unlisted_on, s.unlisted_reason,
        s.source NOT LIKE 'simplify:%' AND s.source NOT LIKE 'feed:%',
        s.source NOT LIKE 'simplify:%' AND s.source NOT LIKE 'feed:%' AND r.retired_on IS NULL,
        r.stopped_on IS NOT NULL
    FROM jobs j JOIN job_sources s ON s.job_id = j.id LEFT JOIN sources r ON r.name = s.source
    WHERE j.status != 'closed' AND j.id IN (SELECT job_id FROM job_sources WHERE source = ?) ORDER BY j.id"""


@dataclass(frozen=True)
class Roles:
    """The user's target roles: Simplify categories, and keywords matched as whole words."""

    categories: frozenset[str]
    keywords: re.Pattern | None

    @classmethod
    def from_settings(cls, roles: RoleSettings) -> "Roles":
        words = [re.escape(word.strip()) for word in roles.keywords if word.strip()]
        pattern = places.whole_words("|".join(words)) if words else None
        return cls(frozenset(roles.simplify_categories), pattern)

    def match(self, job: Job) -> bool:
        if job.category in self.categories:
            return True
        return self.keywords is not None and any(
            self.keywords.search(text or "") for text in (job.title, job.description)
        )


@dataclass
class Counts:
    kept: int = 0  # jobs from this source that are stored (new or already known)
    new: int = 0
    updated: int = 0
    unavailable: Counter = field(default_factory=Counter)  # became "no longer available", per reason
    skipped: int = 0  # unusable links


class _Entry(NamedTuple):
    """One source's state for a job."""

    listed: bool
    unlisted_on: str | None
    reason: str | None
    board: bool  # a company board (or a job you added), not a Simplify list or a feed
    live_board: bool  # ... that is still read (not retired)
    stopped: bool  # a board you stopped reading: it no longer decides


def us_location(job: Job) -> str:
    """'yes', 'unclear' (kept for the user to decide) or 'no': every location is clearly outside the US."""
    verdicts = {_judge(place, country) for place, country in job.place_checks or [(p, None) for p in job.locations]}
    if "us" in verdicts:
        return "yes"
    return "no" if verdicts == {"foreign"} else "unclear"


def _judge(place: str, country: str | None) -> str:
    """One location: by its own country field when the board gives one, otherwise by its text."""
    if country and not places.REMOTE_ONLY.fullmatch(country):
        return "us" if places.US_WORDS.search(country) else "foreign"
    return places.classify(place)


def wanted(job: Job, roles: Roles) -> bool:
    """A job a collection adds: still listed, one of the user's roles, and not clearly outside the US."""
    return job.listed and roles.match(job) and us_location(job) != "no"


def level(job: Job) -> str:
    if job.level:  # from the Simplify list or the board's own job type
        return job.level
    return next((name for name, pattern in LEVEL_PATTERNS if pattern.search(job.title)), "unknown")


def remote(job: Job) -> str:
    if job.remote:
        return job.remote
    text = " ".join(job.locations).lower()
    return "remote" if "remote" in text else "hybrid" if "hybrid" in text else "unknown"


def clean_link(job: Job) -> str | None:
    """One standard link per job, without tracking parts; None for anything but a web address."""
    kind, _, board = job.source.partition(":")
    posting = (kind, board, job.source_job_id) if kind in BOARDS else posting_of(job.url)
    if posting:
        return BOARDS[posting[0]].JOB_LINK.format(posting[1], posting[2])
    parts = urlsplit(job.url)
    if parts.scheme not in ("http", "https") or not parts.hostname or "@" in parts.netloc:
        return None
    query = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if key.lower() not in TRACKING and not key.lower().startswith("utm_")
    ]
    fragment = parts.fragment if parts.fragment.startswith(("/", "!/")) else ""  # "#/jobs/123" is the job's page
    host = parts.netloc.lower().removesuffix(".")  # "example.com." is the same site
    return urlunsplit(("https", host, parts.path.rstrip("/"), urlencode(query), fragment))


def clean_url(link: str) -> str | None:
    """A link typed or pasted by the user, cleaned the way saving cleans it."""
    link = link.strip()
    return clean_link(Job(source="manual", source_job_id=link, company="", title="", url=link, locations=[]))


def _squash(text: str) -> str:
    return "".join(char for char in text.lower() if char.isalnum())


def match_key(job: Job) -> str:
    """Company + title + locations, ignoring capitals, spaces and punctuation."""
    return "|".join((_squash(job.company), _squash(job.title), ",".join(sorted(map(_squash, job.locations)))))


def _pay_columns(pay: Pay | None) -> dict:
    """The five pay columns; a sort key only for pay in SORTED_CURRENCY whose period has a factor."""
    if pay is None:
        return dict.fromkeys(PAY)
    factor = YEARLY_FACTOR.get(pay.period) if pay.currency == SORTED_CURRENCY else None
    return dict(zip(PAY, (pay.low, pay.high, pay.currency, pay.period, factor and pay.low * factor), strict=True))


def _capped(text: str | None) -> str | None:
    """A source's text of at most MAX_TEXT characters: a longer one is cut at a space or line end near the cap (else
    at the cap itself), and marked."""
    if text is None or len(text) <= MAX_TEXT:
        return text
    head = text[: MAX_TEXT - len(CUT_NOTE)]
    end = max(head.rfind(" "), head.rfind("\n"))
    return (head[:end] if end > len(head) - CLEAN_CUT else head).rstrip() + CUT_NOTE


def save(
    conn: sqlcipher3.Connection,
    source: str,
    jobs: list[Job],
    roles: Roles,
    now: str,
    *,
    complete: bool = True,
    chosen: bool = False,
    reason: str | None = None,
) -> Counts:
    """Save one source's jobs all-or-nothing. When the list is `complete`, jobs it no longer lists are unlisted.

    `chosen` jobs were picked by the user, so the role and US filters do not apply to them. `reason` says why the
    missing jobs are gone; by default they were removed from that board, Simplify list or feed.
    """
    counts = Counts()
    gone_from = {"simplify": REMOVED_FROM_SIMPLIFY, "feed": NOT_IN_FEED}
    reason = reason or gone_from.get(source.partition(":")[0], REMOVED_FROM_BOARD)
    linked: dict = {}  # each saved link's Greenhouse id, read once if needed
    keys = Counter(match_key(job) for job in jobs if job.listed)  # of two postings alike, which a list means is unknown
    with conn:  # one transaction: saved together at the end, or not at all
        for job in jobs:
            _save_one(conn, job, roles, now, counts, chosen, linked, keys)
        if complete:
            seen = {job.source_job_id for job in jobs}
            rows = conn.execute(
                "SELECT source_job_id FROM job_sources WHERE source = ? AND (listed = 1 OR unlisted_reason IN (?, ?))",
                (source, NOT_RECORDED, FEED_OFF),  # gone while its feed was off: now it is known to be gone
            )
            gone = [(reason, now[:10], source, job_id) for (job_id,) in rows.fetchall() if job_id not in seen]
            conn.executemany(UNLIST, gone)
        _refresh_status(conn, source, counts)
    return counts


def switch_off(conn: sqlcipher3.Connection, source: str, now: str) -> Counts:
    """Unlist a feed you switched off, all-or-nothing; reading it again reopens what it still lists."""
    counts = Counts()
    with conn:
        gone = [
            (FEED_OFF, now[:10], source, job_id) for (job_id,) in conn.execute(OFF_THE_TRACKER, (source,)).fetchall()
        ]
        conn.executemany(UNLIST, gone)
        _refresh_status(conn, source, counts)
    return counts


def _save_one(
    conn: sqlcipher3.Connection,
    job: Job,
    roles: Roles,
    now: str,
    counts: Counts,
    chosen: bool,
    linked: dict,
    keys: Counter,
) -> None:
    url = clean_link(job)
    if url is None:
        counts.skipped += 1
        return
    job_id = _find(conn, job, url, linked)
    us = us_location(job)
    fields = {
        "company": job.company,
        "title": job.title,
        "locations": json.dumps(job.locations, ensure_ascii=False),
        "us_location": "unclear" if chosen and us == "no" else us,  # a job the user picked stays visible
        "remote": remote(job),
        "level": level(job),
        "role_category": job.category,
        "sponsorship": job.sponsorship,
        "terms": json.dumps(job.terms, ensure_ascii=False),
        "description": job.description if job.source == "manual" else _capped(job.description),
        "salary": job.salary,
        "date_posted": job.date_posted,
    }
    pay = _pay_columns(job.pay)
    new = job_id is None
    if not new and _leads(job, url) and conn.execute(TAKES_THE_LINK, (job_id,)).fetchone():
        # the application form is read from the company's own link, so a feed's link gives way; its key goes with it,
        # or a later source naming the same places would not find this job
        conn.execute("UPDATE jobs SET apply_url = ?, match_key = ? WHERE id = ?", (url, match_key(job), job_id))
    if not new and job.listed and job.source.startswith("greenhouse:"):
        row = conn.execute(REPAIRABLE, (job_id,)).fetchone()
        if (  # a company page with this posting's id: the board's own link is where the form is read and filled
            row and row[0] != url and gh_jid_of(row[0]) == job.source_job_id
            and not conn.execute("SELECT 1 FROM jobs WHERE apply_url = ?", (url,)).fetchone()  # apply_url is UNIQUE
        ):  # fmt: skip
            conn.execute(  # match_key stays as it is; the flag is only ever set for a link on simplify.jobs
                "UPDATE jobs SET apply_url = ?, open_manually_only = ? WHERE id = ?",
                (url, int(is_simplify_site(url)), job_id),
            )
    if not new and job.listed and job.source.partition(":")[0] in BOARDS and keys[match_key(job)] == 1:
        # the board's own posting, joined by name and places: its link is where the form is read and filled
        row = conn.execute(GIVES_WAY, {"id": job_id, "url": url, "key": match_key(job)}).fetchone()
        if row and posting_of(row[0]) is None:  # never another posting's link: its form may have been read
            conn.execute("UPDATE jobs SET apply_url = ?, open_manually_only = 0 WHERE id = ?", (url, job_id))
    if new:
        if not (job.listed and (chosen or wanted(job, roles))):
            return
        values = fields | pay | {"apply_url": url, "match_key": match_key(job), "now": now, "chosen": chosen}
        values["manual"] = is_simplify_site(url)
        values["text_by_you"] = job.source == "manual" and bool(job.description)  # only Add job makes a manual job
        job_id = conn.execute(INSERT_JOB, values).lastrowid
    unlisted = (None, None) if job.listed else (now[:10], INACTIVE)
    # recorded before merging, so a newly found company board owns its details at once
    conn.execute(SAVE_ENTRY, (job.source, job.source_job_id, job_id, job.listed, *unlisted, url, job.title))
    counts.kept += job.listed
    if new:
        counts.new += 1
        return
    *row, old_added, old_check, by_you, text_by_you = conn.execute(SELECT_FIELDS, (job_id,)).fetchone()
    old = dict(zip(FIELDS + PAY, row, strict=True))
    old_pay = {name: old.pop(name) for name in PAY}
    owners = {"id": job_id, "source": job.source, "source_job_id": job.source_job_id}
    first_simplify, first_board, first, this_entry = conn.execute(OWNERS, owners).fetchone()

    def may_replace(name: str) -> bool:  # the owner's value wins; other entries only fill gaps
        return this_entry == ((first_simplify if name in SIMPLIFY_OWNS else first_board) or first)

    added, check = old_added or chosen, old_check
    if added or by_you:  # the user picked this job or set its US label: runs never change that label
        fields["us_location"] = old["us_location"]
    elif fields["us_location"] == "no" and old["us_location"] != "no":  # a saved job is never hidden
        fields["us_location"] = "unclear"  # which never replaces a known label
        check = check or may_replace("us_location")  # its owner now says "not US": please check by hand

    merged = {
        name: value if value not in NOT_KNOWN and (old[name] in NOT_KNOWN or may_replace(name)) else old[name]
        for name, value in fields.items()
    }
    keep_text = text_by_you and old["description"] not in NOT_KNOWN  # an emptied text is no longer yours
    if keep_text:  # text you pasted is never replaced while it is there
        merged["description"] = old["description"]
    elif len(old["description"] or "") > MAX_TEXT and (merged["description"] or "").endswith(CUT_NOTE):
        merged["description"] = old["description"]  # a text saved whole before the cap is never cut afterwards
    yours = keep_text or (job.source == "manual" and merged["description"] != old["description"])  # pasted on a join
    # The five figures always belong to the stored pay line, and move all five or none
    owner = may_replace("salary")
    if job.pay is None:  # its owner's new line with no figure: the old figures were for the old line
        new_line = owner and job.salary not in NOT_KNOWN and job.salary != old["salary"]
        pay = dict.fromkeys(PAY) if new_line else old_pay
    elif not owner and (old_pay["salary_period"] is not None or merged["salary"] not in (*NOT_KNOWN, job.salary)):
        pay = old_pay  # another entry only fills a gap, and only under its own line
    marks = {"now": now, "id": job_id, "added": added, "check": check, "text_by_you": yours}
    conn.execute(UPDATE_JOB, merged | pay | marks)
    changed = (merged, pay, added, check, bool(yours)) != (old, old_pay, old_added, old_check, bool(text_by_you))
    counts.updated += changed


def _leads(job: Job, url: str) -> bool:
    """Whether this entry's link replaces a feed's: never a feed's own, a job you added, or a link on simplify.jobs."""
    return job.listed and job.source != "manual" and not job.source.startswith("feed:") and not is_simplify_site(url)


def _names_another(conn: sqlcipher3.Connection, job: Job, url: str, candidate: int, link: str) -> bool:
    """Whether a saved job is known to be another Greenhouse posting than this entry: this entry's id (its board id, or
    its link's gh_jid) is not among the ids the saved job has (its link's, its Greenhouse entries'). No id on either
    side: no, so the joins go as they always did."""
    mine = job.source_job_id if job.source.startswith("greenhouse:") else gh_jid_of(url)
    theirs = {gh_jid_of(link), *(row[0] for row in conn.execute(GH_IDS_OF, (candidate,)))} - {None}
    return bool(mine and theirs and mine not in theirs)


def _first_that_fits(conn: sqlcipher3.Connection, job: Job, url: str, rows: list) -> int | None:
    return next((found for found, link in rows if not _names_another(conn, job, url, found, link)), None)


def _same_name(conn: sqlcipher3.Connection, job: Job, url: str) -> int | None:
    """The same company and title when a feed is one of the two: feeds rarely name the board's places."""
    company, title = _squash(job.company), _squash(job.title)
    if not (company and title and job.listed) or job.source == "manual":
        return None
    first, last = f"{company}|{title}|", f"{company}|{title}}}"  # } is the character after |
    if job.source.startswith("feed:"):
        rows = conn.execute(FEED_JOINS, (first, last, job.source)).fetchall()
    else:
        rows = conn.execute(JOINS_A_FEED, (first, last)).fetchall()
    return _first_that_fits(conn, job, url, rows)


def _gh_twin(conn: sqlcipher3.Connection, job: Job, url: str, linked: dict) -> int | None:
    """The saved copy of a Greenhouse job found through a company page that carries its id; the lowest id if several do,
    so the same job always merges into the same one. Both ways, only a free job of the same company that holds no
    entry of this source yet (see GH_BY_ID). A board's job looks in `linked`, the free jobs each saved link's id points
    to, read once per save(): one read of every link, not one per new job."""
    company = _squash(job.company)
    if not company:  # an empty name never joins
        return None
    if job.source.startswith("greenhouse:"):
        if None not in linked:  # not read yet in this save(); a link whose id isn't plain digits goes under None too
            linked[None] = []
            for job_id, saved, link in conn.execute(GH_LINKED):
                linked.setdefault(gh_jid_of(link), []).append((job_id, _squash(saved)))  # by id, the lowest first
        held = "SELECT 1 FROM job_sources WHERE job_id = ? AND source = ?"  # asked now: this save may have joined it
        for job_id, saved in linked.get(job.source_job_id, ()):
            if saved == company and not conn.execute(held, (job_id, job.source)).fetchone():
                return job_id
        return None
    wanted = gh_jid_of(url)
    rows = conn.execute(GH_BY_ID, (wanted, job.source)) if wanted else ()
    return next((job_id for job_id, saved in rows if _squash(saved) == company), None)


def _find(conn: sqlcipher3.Connection, job: Job, url: str, linked: dict) -> int | None:
    """The stored copy of this job: same source id, else same link, else same company/title/places elsewhere, else
    (see _same_name) same company and title."""
    for sql, values in (
        ("SELECT job_id FROM job_sources WHERE source = ? AND source_job_id = ?", (job.source, job.source_job_id)),
        ("SELECT id FROM jobs WHERE apply_url = ?", (url,)),
    ):
        row = conn.execute(sql, values).fetchone()
        if row:
            return row[0]
    if (twin := _gh_twin(conn, job, url, linked)) is not None:
        return twin
    rows = conn.execute(SAME_PLACES, {"key": match_key(job), "source": job.source}).fetchall()
    found = _first_that_fits(conn, job, url, rows)
    return found if found is not None else _same_name(conn, job, url)


def _status(entries: list[_Entry]) -> tuple[str, str | None]:
    """Open while a deciding source lists the job: its company boards that are still read, else all its sources.

    Otherwise the reason is that of the deciding source that stopped listing it last (a board first on the same day).
    """
    deciding = [entry for entry in entries if entry.live_board] or entries
    if any(entry.listed for entry in deciding):
        return "open", None
    latest = max(deciding, key=lambda entry: (entry.unlisted_on or "", entry.board))
    return "no longer available", latest.reason


def _refresh_status(conn: sqlcipher3.Connection, source: str, counts: Counts) -> None:
    rows = conn.execute(ENTRIES, (source,)).fetchall()
    for (job_id, old_status, old_reason), rows_of_job in groupby(rows, key=itemgetter(0, 1, 2)):
        entries = [entry for entry in (_Entry(*row[3:]) for row in rows_of_job) if not entry.stopped]
        if not entries:  # only on boards you stopped: the job keeps its status
            continue
        status, reason = _status(entries)
        if (status, reason) != (old_status, old_reason):
            conn.execute("UPDATE jobs SET status = ?, status_reason = ? WHERE id = ?", (status, reason, job_id))
            if old_status == "open":
                counts.unavailable[reason] += 1
            else:
                counts.updated += 1  # reopened, or its reason is now known
