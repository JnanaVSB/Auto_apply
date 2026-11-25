"""Dashboard actions: not interested, fix location, add a job, find and add a company, stop reading a board,
save the settings.

Nothing here ever deletes anything. The two "add" actions contact job sites, so they run beside the dashboard with
their own database connection.
"""

import json
import re
import threading
import unicodedata
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

import sqlcipher3
import yaml

from app import collect, db, jobs, tracker
from app import config as settings_file
from app.config import AISettings, Config, ConfigError, ScoringSettings, SourceSettings, load_config
from app.fetch import Fetcher, FetchError, NotFound
from app.gmail.match import LEGAL, words
from app.keychain import KeychainError
from app.sources import BOARD_NAME, SourceError, closed_site, gh_jid_of, is_simplify_site, posting_of
from app.sources.boards import BOARDS, reported_company
from app.sources.feeds import FEEDS

MAX_NAME = 100
CANT_SAVE = (ConfigError, KeychainError, db.DatabaseError, collect.CollectError)  # said as they are
CANT_READ = (FetchError, SourceError)  # "The job's board could not be read (…)."
HAS_TEXT = "SELECT 1 FROM jobs WHERE id = ? AND description IS NOT NULL"
NEEDS_TEXT = "The app never reads this site: paste the job's text here so it can be scored."
BUSY = "The database is busy (a collection is saving). Try again in a moment."
ADDING = threading.Lock()  # the two "add" actions run one at a time, so a double click finds "Already saved"
LOOK_ALIKES = 10  # saved jobs shown at most, most likely first, when a job you add may be saved already
# Every saved job of one squashed company, by a range on the match_key index (company|title|places): "acme|" up to
# "acme}", as } is the character after |
SAME_COMPANY = "SELECT id, title FROM jobs INDEXED BY jobs_match_key WHERE match_key >= ? AND match_key < ?"
# Saved jobs with one Greenhouse id: a board entry with it (by a range on the entries' key, as jobs.GH_BY_ID), or a
# link that carries it as gh_jid= (every link read, as jobs.GH_LINKED is on each save; checked exactly afterwards)
SAME_GH_ID = """SELECT job_id, NULL FROM job_sources
    WHERE source >= 'greenhouse:' AND source < 'greenhouse;' AND source_job_id = :id
    UNION ALL SELECT id, apply_url FROM jobs WHERE instr(apply_url, 'gh_jid=' || :id) > 0"""
# A saved job as you read it: its place on the Tracker (where the board shows it), "Not interested" and its status
SHOWN_AS = f"""SELECT j.company, j.title, j.locations, coalesce(t.stage, 'ready'), coalesce({tracker.SHOWN}, 0),
    j.not_interested, j.status, j.status_reason {tracker.CARDS} WHERE j.id = ?"""  # noqa: S608 (fixed text)
LIST_ROW = re.compile(r"list_url_([0-9]{1,4})")  # one Simplify list on the settings form; there is no limit
# Whole numbers on the settings form
NUMBERS = (
    "collect_every_hours", "phonebook_every_days", "tracker_stale_days", "gmail_lookback_days", "gmail_every_minutes",
    "requests_per_second", "fills_per_day", "fill_pause_minutes",
)  # fmt: skip
NO_ROLES = "Not saved: write at least one keyword or Simplify category, one per line."
SETTINGS_HEADER = "# auto_apply settings, saved by the dashboard. Each setting is explained in config.example.yaml.\n"
SAVE_ANSWER = """INSERT INTO answer_key (job_id, label, marked_on) VALUES (?, ?, ?)
    ON CONFLICT (job_id) DO UPDATE SET label = excluded.label, marked_on = excluded.marked_on"""
NOT_FOUND_TIP = (
    "Tip: open the company's careers page; if its address contains greenhouse.io, lever.co or ashbyhq.com, type the "
    "name from that address (for example greenhouse:acme), or paste one job's link into Add job."
)


def set_not_interested(conn: sqlcipher3.Connection, job_id: int, value: bool) -> bool:
    """Hide the job from the default list, or show it again; False when there is no such job."""
    with conn:
        rows = conn.execute("UPDATE jobs SET not_interested = ? WHERE id = ?", (value, job_id))
    return rows.rowcount == 1


def set_location(conn: sqlcipher3.Connection, job_id: int, choice: str) -> bool:
    """'yes' or 'no' set by hand, which collections never change; 'auto' lets collections decide again."""
    with conn:
        if choice == "auto":
            rows = conn.execute("UPDATE jobs SET location_by_you = 0 WHERE id = ?", (job_id,))
        else:
            sql = "UPDATE jobs SET us_location = ?, location_by_you = 1, check_location = 0 WHERE id = ?"
            rows = conn.execute(sql, (choice, job_id))
    return rows.rowcount == 1


def set_prepare_anyway(conn: sqlcipher3.Connection, job_id: int, value: bool) -> bool:
    """Send a job on to preparation despite its score, or undo that; False if there is no such job."""
    with conn:
        changed = conn.execute("UPDATE jobs SET prepare_anyway = ? WHERE id = ?", (value, job_id))
    return changed.rowcount == 1


def set_for_computer(conn: sqlcipher3.Connection, job_id: int, value: bool) -> bool:
    """Mark a job "Do this on a computer", or take it off; False if there is no such job."""
    with conn:
        changed = conn.execute("UPDATE jobs SET for_computer = ? WHERE id = ?", (value, job_id))
    return changed.rowcount == 1


def set_personal(conn: sqlcipher3.Connection, job_id: int, value: bool) -> bool:
    """Mark a job "Apply personally", or take the mark off; False if there is no such job."""
    with conn:
        changed = conn.execute("UPDATE jobs SET personal = ? WHERE id = ?", (value, job_id))
    return changed.rowcount == 1


def set_answer(conn: sqlcipher3.Connection, job_id: int, label: str) -> bool:
    """Mark a job yes, maybe or no for the answer key, or clear the mark; False if there is no such job."""
    with conn:
        if not conn.execute("SELECT 1 FROM jobs WHERE id = ?", (job_id,)).fetchone():
            return False
        if label == "clear":
            conn.execute("DELETE FROM answer_key WHERE job_id = ?", (job_id,))  # your own mark, removed by you
        else:
            conn.execute(SAVE_ANSWER, (job_id, label, collect.now()))
    return True


def add_job(
    data_dir: Path, fetcher: Fetcher, link: str, company: str, title: str, text: str = ""
) -> tuple[str, int | None]:
    """`collect add` with its own rules; the message, and the job's number when it is saved."""
    try:
        with ADDING, closing(db.connect(data_dir)) as conn:
            message = collect.add(conn, fetcher, link, details=(company, title), text=text)
            job_id = collect.saved_job(conn, link)
            if job_id and message.startswith("Already saved"):  # and where that job is now
                message = f"{message.removesuffix('.')}. It is {shown_as(conn, job_id)['status']}"
            if job_id and closed_site(link) and not conn.execute(HAS_TEXT, (job_id,)).fetchone():
                message = f"{message}. {NEEDS_TEXT}"
            return message, job_id
    except CANT_SAVE as error:
        return str(error), None
    except CANT_READ as error:
        return f"The job's board could not be read ({error}).", None
    except sqlcipher3.OperationalError as error:
        if "locked" not in str(error):
            raise
        return BUSY, None  # said on the form, so what was typed stays


def shown_as(conn: sqlcipher3.Connection, job_id: int) -> dict:
    """A saved job's company, title, first places and status in plain words, e.g. "on the Tracker in Applied"."""
    company, title, places, stage, shown, hidden, status, reason = conn.execute(SHOWN_AS, (job_id,)).fetchone()
    said = []
    if shown:  # the board's own rule: a Not interested job is on it only past Ready
        said.append("in Ready" if stage == "ready" else f"on the Tracker in {tracker.STAGES[stage]}")
    if hidden:
        said.append("marked Not interested")
    if status != "open":
        said.append(f"{status} ({reason})" if reason else status)
    places = json.loads(places)
    where = ", ".join(places[:3]) + (f" and {len(places) - 3} more" if len(places) > 3 else "")
    return {"id": job_id, "company": company, "title": title, "places": where, "status": ", ".join(said) or "open"}


def look_alikes(conn: sqlcipher3.Connection, link: str, company: str, title: str) -> tuple[list[dict], int]:
    """Saved jobs that may be the one you add, most likely first, and how many more there are: the same Greenhouse
    posting under another link, then the same squashed company with the same title, then with a title whose words
    all appear in the other's. None for a link already saved (Add job says so) or one Add job refuses. Reads only, and
    never joins anything: you choose."""
    link = link.strip()
    if not link.lower().startswith(("https://", "http://")) or is_simplify_site(link) or collect.saved_job(conn, link):
        return [], 0
    rank = {}  # job id: 0 the same posting, 1 the same title, 2 a similar title
    posting = posting_of(link)
    gh_id = posting[2] if posting and posting[0] == "greenhouse" else gh_jid_of(link)
    if gh_id:
        for job_id, url in conn.execute(SAME_GH_ID, {"id": gh_id}):
            if url is None or gh_jid_of(url) == gh_id:  # gh_jid=12 is found in gh_jid=123 too
                rank.setdefault(job_id, 0)
    squashed, typed, mine = jobs._squash(company), jobs._squash(title), set(words(title))
    if squashed and typed:
        for job_id, saved in conn.execute(SAME_COMPANY, (f"{squashed}|", f"{squashed}}}")):
            theirs = set(words(saved))
            if jobs._squash(saved) == typed:
                rank.setdefault(job_id, 1)
            elif mine and theirs and (mine <= theirs or theirs <= mine):
                rank.setdefault(job_id, 2)
    found = sorted(rank, key=lambda job_id: (rank[job_id], -job_id))  # the newest first of each kind
    return [shown_as(conn, job_id) for job_id in found[:LOOK_ALIKES]], max(0, len(found) - LOOK_ALIKES)


def board_names(company: str) -> list[str]:
    """Likely board names: letters and digits joined, words joined by dashes, and without a legal ending (Inc...)."""
    plain = unicodedata.normalize("NFKD", company).encode("ascii", "ignore").decode().lower()  # Société -> societe
    words = re.findall(r"[a-z0-9]+", plain)
    shorter = list(words)
    while len(shorter) > 1 and shorter[-1] in LEGAL:
        shorter.pop()
    names = ("".join(words), "-".join(words), "".join(shorter))
    return [name for name in dict.fromkeys(names) if BOARD_NAME.fullmatch(name)]


@dataclass
class FoundBoard:
    """A board that may belong to the company the user typed; shown for confirmation, not saved yet."""

    board: str  # e.g. greenhouse:acme
    company: str | None  # the name the board reports; Lever and Ashby report none
    listed: int  # jobs on the board
    matching: int  # of those, jobs a collection would save (your roles, not clearly outside the US)
    titles: list[str]  # its first few job titles
    page: str  # the board's own public page, to check by hand
    known: bool  # already read on every collection
    stopped: bool  # stopped by you


def find_company(data_dir: Path, fetcher: Fetcher, text: str) -> tuple[list[FoundBoard], list[str]]:
    """Look for a company's boards on Greenhouse, Lever and Ashby. Saves nothing; returns every board found and notes.

    `text` is a company name, or one exact board such as greenhouse:acme.
    """
    text = text.strip()[:MAX_NAME]
    kind, _, name = text.lower().partition(":")
    tries = [(kind, name)] if kind in BOARDS and BOARD_NAME.fullmatch(name) else [
        (kind, name) for kind in BOARDS for name in board_names(text)
    ]  # fmt: skip
    if not tries:
        return [], ["Type a company name, for example Acme Bank, or one board such as greenhouse:acme."]
    try:
        config = load_config()
        with closing(db.connect(data_dir)) as conn:
            return _find_boards(conn, fetcher, config, tries, text)
    except (ConfigError, KeychainError, db.DatabaseError) as error:
        return [], [str(error)]


def _find_boards(
    conn: sqlcipher3.Connection, fetcher: Fetcher, config: Config, tries: list[tuple[str, str]], text: str
) -> tuple[list[FoundBoard], list[str]]:
    """Every name tried on its site, all sites at the same time; every board that exists is offered."""
    roles = jobs.Roles.from_settings(config.roles)
    names = [f"{kind}:{name}" for kind, name in tries]
    with closing(collect.download_boards(fetcher, names, set())) as downloads:  # a few names per site: none skipped
        replies = {board: download for _, board, download in downloads}
    boards, notes, failed = [], [], set()  # failed: sites that could not be read
    answered = False
    for board in names:  # in the order tried, so the page always lists them the same way
        kind, _, name = board.partition(":")
        download = replies[board]
        if isinstance(download, NotFound):
            continue
        if isinstance(download, FetchError | SourceError):
            if kind not in failed:  # one note per site
                notes.append(f"{kind.title()} could not be read ({download}).")
                failed.add(kind)
            continue
        if isinstance(download, BaseException):
            raise download  # a fault in the app
        found = download[0]
        answered = True
        if not found:  # a guessed name with no jobs may be another company's empty board
            notes.append(f"{board} exists but lists no jobs right now, so it cannot be added.")
            continue
        state = conn.execute("SELECT retired_on IS NULL, stopped_on IS NOT NULL FROM sources WHERE name = ?", (board,))
        read, stopped = state.fetchone() or (False, False)
        boards.append(
            FoundBoard(
                board,
                reported_company(kind, found, name),
                len(found),
                sum(jobs.wanted(job, roles) for job in found),
                [job.title for job in found[:3]],
                BOARDS[kind].BOARD_PAGE.format(name),
                bool(read and not stopped),
                bool(stopped),
            )
        )
    if not answered:
        tried = ", ".join(dict.fromkeys(name for _, name in tries))
        notes.append(f"No Greenhouse, Lever or Ashby board found for '{text}' (tried {tried}). {NOT_FOUND_TIP}")
    return boards, notes


def add_board(data_dir: Path, fetcher: Fetcher, board: str) -> str:
    """After the user confirmed it: save one board's matching jobs and read it on every collection."""
    kind, _, name = board.partition(":")
    if kind not in BOARDS or not BOARD_NAME.fullmatch(name):
        return "That is not a board name such as greenhouse:acme."
    try:
        config = load_config()
        roles = jobs.Roles.from_settings(config.roles)
        with ADDING, closing(db.connect(data_dir)) as conn:
            found, _ = collect.read_board(fetcher, kind, name)
            if not found:
                return f"{board} lists no jobs right now, so it was not added."
            counts = jobs.save(conn, board, found, roles, collect.now())
            with conn:  # remembered (no longer retired or stopped), so every collection reads it from now on
                conn.execute(collect.SAVE_SOURCE, (board, None, collect.now()))
                conn.execute("UPDATE sources SET stopped_on = NULL WHERE name = ?", (board,))
                conn.execute("UPDATE phonebook SET result = 'added' WHERE board = ? AND result != 'added'", (board,))
    except NotFound:
        return f"{board} was not found; it may have closed."
    except (FetchError, SourceError) as error:
        return f"{kind.title()} could not be read ({error})."
    except (ConfigError, KeychainError, db.DatabaseError) as error:
        return str(error)
    return (
        f"Added: {board} ({len(found):,} jobs on the board, {counts.kept:,} match your roles and are saved). "
        "It is read on every collection from now on."
    )


def set_board_stopped(conn: sqlcipher3.Connection, board: str, stopped: bool) -> bool:
    """Stop reading a company board, or read it again. Deletes nothing; False when there is no such board."""
    with conn:
        rows = conn.execute(
            "UPDATE sources SET stopped_on = ? WHERE name = ? AND name NOT LIKE 'simplify:%'",
            (collect.now()[:10] if stopped else None, board),
        )
    return rows.rowcount == 1


def decline_board(conn: sqlcipher3.Connection, board: str) -> bool:
    """A board the cross-check found is not the company you want: it is never offered again. Deletes nothing."""
    with conn:
        rows = conn.execute(
            "UPDATE phonebook SET result = 'declined' WHERE board = ? AND result = 'to confirm' "
            "AND NOT EXISTS (SELECT 1 FROM sources WHERE name = ?)",  # never one that is already read
            (board, board),
        )
    return rows.rowcount == 1


def whole(text: str) -> int | str:
    """A whole number typed in the form; anything else is kept as typed, so the settings check names it."""
    text = text.strip()
    return int(text) if re.fullmatch(r"[0-9]{1,9}", text) else text  # "²" is not a number


def _decimal(text: str) -> float | str:
    """A number like 0.5 typed in the form; anything else is kept as typed, so the settings check names it."""
    text = text.strip()
    return float(text) if re.fullmatch(r"[0-9]{1,3}(\.[0-9]{1,6})?", text) else text


def _lines(text: str) -> list[str]:
    """One entry per line: spaces trimmed, empty lines left out, repeats kept once."""
    return list(dict.fromkeys(line.strip() for line in text.splitlines() if line.strip()))


# The Scoring section's fields, and how each is read from the form. A field missing from the form keeps its value.
SCORING_FIELDS = {
    "automatic": lambda text: text == "on",
    "minutes_per_day": whole,
    "ready_threshold": whole,
    "meaning_threshold": _decimal,
    "skills_threshold": _decimal,
    "extra_skills": _lines,
}
EVALUATOR_FIELDS = {
    "ai_model": ("model", str.strip),
    "ai_thinking": ("thinking", str),
    "ai_context": ("context", whole),
}


def settings_form() -> dict[str, str]:
    """The settings file as the settings form shows it, values as written in the file."""
    raw = yaml.safe_load(settings_file.CONFIG_PATH.read_text(encoding="utf-8"))
    roles, sources = raw.get("roles") or {}, raw.get("sources") or {}
    form = {
        "data_dir": str(raw["data_dir"]),
        "simplify_categories": "\n".join(roles.get("simplify_categories") or []),
        "keywords": "\n".join(roles.get("keywords") or []),
        "extra_boards": "\n".join(sources.get("extra_boards") or []),
        "phonebook_lists": "\n".join(sources.get("phonebook_lists") or []),
    } | {name: str(raw.get(name, Config.model_fields[name].default)) for name in NUMBERS}  # defaults from Config
    form["gmail_read_all"] = "on" if raw.get("gmail_read_all", False) else "off"
    form["hacker_news"] = (
        "on" if sources.get("hacker_news", SourceSettings.model_fields["hacker_news"].default) else "off"
    )
    feeds = sources.get("feeds", SourceSettings.model_fields["feeds"].default)
    form |= {f"feed_{name}": "on" if name in feeds else "off" for name in FEEDS}
    for number, listing in enumerate(sources.get("simplify_lists") or []):
        form[f"list_url_{number}"], form[f"list_level_{number}"] = listing["url"], listing["level"]
    scoring, defaults = raw.get("scoring") or {}, ScoringSettings()
    evaluator = (raw.get("ai") or {}).get("evaluator") or {}
    numbers = ("minutes_per_day", "ready_threshold", "meaning_threshold", "skills_threshold")
    form |= {name: str(scoring.get(name, getattr(defaults, name))) for name in numbers}
    form["automatic"] = "on" if scoring.get("automatic", defaults.automatic) else "off"
    form["extra_skills"] = "\n".join(scoring.get("extra_skills") or [])
    role = AISettings().evaluator
    form |= {field: str(evaluator.get(name, getattr(role, name))) for field, (name, _) in EVALUATOR_FIELDS.items()}
    return form


def save_settings(form: dict[str, str]) -> str | None:
    """Check the form's settings with the usual rules, then swap them in all at once; returns the problem, or None.

    The data folder is kept exactly as written in the file; it is changed by hand only. So are the settings the form
    does not show (the Writer page's, a cloud evaluator's address and key name).
    """
    return update_settings(lambda old: _from_form(old, form))


def _roles(form: dict[str, str]) -> dict[str, list[str]]:
    """The Roles part of a form, as Settings and the setup step both send it: one entry per line in each box."""
    return {name: _lines(form.get(name, "")) for name in ("simplify_categories", "keywords")}


def save_roles(form: dict[str, str]) -> str | None:
    """Only the roles, from the setup step's form: every other setting stays as written. Nothing is saved without at
    least one keyword or category; returns the problem, or None. Starts nothing: the first collection waits for its
    own check (Collector.first_due)."""
    roles = _roles(form)
    if not any(roles.values()):
        return NO_ROLES
    try:
        if load_config().roles.model_dump() == roles:
            return None  # unchanged: the file, its comments included, stays as written
    except ConfigError:
        pass  # the save below reports the problem
    return update_settings(lambda old: old | {"roles": roles})


def update_settings(change: Callable[[dict], dict]) -> str | None:
    """The settings file as `change` makes it from the file as written, checked with the usual rules, then swapped in
    all at once; returns the problem, or None."""
    path = settings_file.CONFIG_PATH
    new = path.with_name(f"{path.name}.new")
    try:
        settings = change(yaml.safe_load(path.read_text(encoding="utf-8")))
        new.write_text(SETTINGS_HEADER + yaml.safe_dump(settings, sort_keys=False, allow_unicode=True), "utf-8")
        new.chmod(0o600)
        load_config(new)  # the very rules used when data/config.yaml is read
        new.replace(path)  # all at once: never a half-written settings file
    except ConfigError as error:
        return str(error)
    except (yaml.YAMLError, KeyError, TypeError):
        return "data/config.yaml could not be read. Fix it by hand (config.example.yaml shows the layout)."
    except OSError as error:  # only the file name, since full paths include the user's name
        return f"The settings could not be saved ({error.strerror or error}: {Path(error.filename or path).name})."
    finally:
        new.unlink(missing_ok=True)
    return None


def _from_form(old: dict, form: dict[str, str]) -> dict:
    rows = sorted(int(match[1]) for match in map(LIST_ROW.fullmatch, form) if match)  # every list on the form
    settings = {
        "data_dir": old["data_dir"],
        "roles": _roles(form),
        "sources": {
            "simplify_lists": [
                {"url": form[f"list_url_{number}"].strip(), "level": form.get(f"list_level_{number}", "")}
                for number in rows
                if form[f"list_url_{number}"].strip()
            ],
            "extra_boards": _lines(form.get("extra_boards", "")),
            "phonebook_lists": _lines(form.get("phonebook_lists", "")),
            "hacker_news": form.get("hacker_news") == "on",
            "feeds": [name for name in FEEDS if form.get(f"feed_{name}") == "on"],
        },
        **{name: whole(form.get(name, "")) for name in NUMBERS},
        "gmail_read_all": form.get("gmail_read_all") == "on",
    }
    scoring = dict(old.get("scoring") or {}) | {
        name: read(form[name]) for name, read in SCORING_FIELDS.items() if name in form
    }
    ai = dict(old.get("ai") or {})
    evaluator = dict(ai.get("evaluator") or {})
    if evaluator.get("service", "ollama") == "ollama":  # a cloud scorer changes only on Settings → Scoring model
        evaluator |= {name: read(form[field]) for field, (name, read) in EVALUATOR_FIELDS.items() if field in form}
    ai |= {"evaluator": evaluator} if evaluator else {}
    # on other pages
    kept = {name: dict(old.get(name) or {}) for name in ("documents", "spending", "council", "export", "saved_keys")}
    if "phone_address" in old:  # on its own page
        settings["phone_address"] = old["phone_address"]
    return settings | {name: section for name, section in {"scoring": scoring, "ai": ai, **kept}.items() if section}
