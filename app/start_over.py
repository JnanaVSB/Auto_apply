"""Start over: `python -m app.start_over` sets your data aside in a dated backup folder inside the data folder and
leaves a new, empty database, as on the first day.

Nothing is deleted or overwritten: files are only moved (renamed on the same disk). The keychain, the master password,
recovery.key (only copied), the settings file, resume.tex and the background and skills folders are never touched. A
run stopped half way finishes when run again.
"""

import argparse
import shlex
import shutil
import sqlite3
import sys
from contextlib import ExitStack, closing
from datetime import datetime
from pathlib import Path

import sqlcipher3

from app import collect, db, score
from app.collect import CollectError
from app.config import ConfigError, load_config
from app.council import runner
from app.keychain import KeychainError
from app.web import exporter, mailer
from app.web.__main__ import DASHBOARD_LOCK

# Every lock the app takes: the dashboard's, and that of each job it or a terminal command runs
LOCKS = (
    DASHBOARD_LOCK,
    collect.LOCK_FILE,
    collect.REFRESH_LOCK,
    score.SCORE_LOCK,
    mailer.LOCK,
    runner.LOCK,
    exporter.LOCK,
)
BUSY = "The dashboard or another job of the app is running: close it (or let it finish), then run this again."
CONFIRM = "start over"
UNFINISHED = ".partial"  # the backup folder's name ends with it until the new database is in place
NEW_DB = f"{db.DB_FILE}.new"
NOTHING = "Nothing was changed."
OPEN_ELSEWHERE = (
    "Another program has the database open (for example python -m app.db recover or change-password): close it, "
    "then run this again."
)
STOPPED = "\nStopped. Nothing was deleted; to finish, run python -m app.start_over again."


def _folder(data_dir: Path) -> Path:
    """The backup folder: the one a stopped run left, else a new dated one."""
    unfinished = sorted(data_dir.glob(f"start-over-*{UNFINISHED}"))
    return unfinished[0] if unfinished else data_dir / f"start-over-{datetime.now():%Y-%m-%d-%H%M%S}{UNFINISHED}"


def _confirmed(final: Path, unfinished: bool) -> bool:
    print(
        ("An earlier start-over was stopped half way; this finishes it.\n" if unfinished else "")
        + f"This moves your data into the folder {final.name} inside the data folder and starts again from an empty "
        "database, as on the first day. Nothing is deleted.\n"
        "Moved: the database (jobs, scores, Questionnaire answers, uploaded resumes, prepared applications, the "
        "tracker, the dashboard password and linked browsers), its earlier upgrade copies and the documents folder "
        "(the PDFs made for each job). A copy of recovery.key goes with them.\n"
        "Left as they are: the keychain, your master password, recovery.key, the settings file (data/config.yaml), "
        "resume.tex, and the background and skills folders.\n"
        "Afterwards the dashboard opens the page for a new password, and the browser plugin must be linked again."
    )
    try:
        return input(f'To go ahead, type "{CONFIRM}" and press Enter: ').strip() == CONFIRM
    except (EOFError, KeyboardInterrupt):
        print()
        return False


def _move(path: Path, target: Path) -> None:
    """Rename into the backup folder (the same disk, so nothing is copied); a name already taken gets a number."""
    free, number = target, 1
    while free.exists(follow_symlinks=False):  # a link, even one pointing nowhere, is a taken name too
        number += 1
        free = target.with_name(f"{target.name}.{number}")
    path.replace(free)


def _set_aside(data_dir: Path, folder: Path) -> None:
    """Move the database and what is kept for its rows into the folder, then put a new, empty database in place.

    Each step is skipped once done, so a run stopped at any point finishes when run again.
    """
    folder.mkdir(mode=0o700, exist_ok=True)
    folder.chmod(0o700)
    if (folder / db.DB_FILE).exists() and (data_dir / db.DB_FILE).exists():
        return  # stopped after the new database was in place: only the folder's name is left to change
    recovery, kept = data_dir / db.RECOVERY_FILE, folder / db.RECOVERY_FILE
    if recovery.exists() and not kept.exists():  # copied whole, then named, so a stopped copy is never taken as done
        copying = folder / f"{db.RECOVERY_FILE}.copying"
        shutil.copy2(recovery, copying)
        copying.chmod(0o600)
        copying.replace(kept)
    names = (db.DB_FILE, f"{db.DB_FILE}-wal", f"{db.DB_FILE}-shm", "documents", collect.PAUSE_FILE)
    for path in [data_dir / name for name in names] + sorted(data_dir.glob(f"{db.DB_FILE}.bak-v*")):
        if path.exists():
            _move(path, folder / path.name)
    for path in sorted(data_dir.glob(f"{NEW_DB}*")):  # a new database a stopped run did not finish
        _move(path, folder / f"unfinished-{path.name}")
    db.new_empty(data_dir / NEW_DB)
    if (data_dir / db.DB_FILE).exists():
        raise db.DatabaseError(
            f"A new {db.DB_FILE} appeared in the data folder while this ran; nothing was replaced. "
            "Close every window of the app, then run this again."
        )
    (data_dir / NEW_DB).replace(data_dir / db.DB_FILE)


def _done(data_dir: Path, final: Path) -> str:
    """The closing lines, with restore lines that name only the files this command moves (never a file of yours)."""
    backup, fresh = shlex.quote(final.name), shlex.quote(f"{final.name}-fresh")
    side = (f"{db.DB_FILE}-wal", f"{db.DB_FILE}-shm", "documents")  # there only while in use, or once made
    kept = sorted(path.name for path in final.glob(f"{db.DB_FILE}.bak-v*"))
    old = [name for name in (db.DB_FILE, *side) if (final / name).exists()] + kept
    return "\n".join(
        (
            f"Done. Your old data is in the folder {final.name} inside the data folder; nothing was deleted.",
            "The export folder chosen in Settings is left as it is and still holds the applications exported before.",
            "Next, python -m app.web opens the page for a new dashboard password; then link the browser plugin again "
            "(Settings → Browser plugin).",
            "To bring the old data back later, first stop the dashboard (Ctrl+C in its window) and every other "
            "command of the app, then run these lines one at a time:",
            f"  cd {shlex.quote(str(data_dir))}",
            f"  mkdir {fresh}",
            f"  mv -n {db.DB_FILE} {fresh}/",
            *(f"  [ ! -e {name} ] || mv -n {name} {fresh}/" for name in side),
            "  mv -n " + " ".join(f"{backup}/{shlex.quote(name)}" for name in old) + " .",
        )
    )


def main(argv: list[str] | None = None) -> int:
    argparse.ArgumentParser(
        prog="python -m app.start_over",
        description="Move your data into a dated backup folder and start again from an empty database.",
    ).parse_args(argv)
    try:
        data_dir = load_config().data_dir
        with ExitStack() as held:
            for name in LOCKS:  # all held to the end, so nothing of the app runs meanwhile
                held.enter_context(closing(collect.lock(data_dir, name, BUSY)))
            folder = _folder(data_dir)
            if folder.is_symlink() or (
                folder.exists() and not (folder.is_dir() and folder.resolve().parent == data_dir.resolve())
            ):  # never a write outside the data folder
                raise db.DatabaseError(
                    f"{folder.name} is a link or not a folder of the data folder itself: "
                    "move it away, then run this again."
                )
            final = folder.with_name(folder.name.removesuffix(UNFINISHED))
            if final.exists(follow_symlinks=False):
                raise db.DatabaseError(
                    f"A folder named {final.name} is already in the data folder: rename it, then run this again."
                )
            if not _confirmed(final, folder.exists()):  # asked first: "no" changes nothing, not even an upgrade
                print(NOTHING, file=sys.stderr)
                return 1
            # The keychain key must open the database before anything moves; after a stopped run it may already be
            # in the backup folder. Closing the last connection removes the -wal file: one still there means another
            # program has the database open.
            checked = data_dir if (data_dir / db.DB_FILE).exists() else folder
            db.connect(checked).close()
            if (checked / f"{db.DB_FILE}-wal").exists():
                raise db.DatabaseError(OPEN_ELSEWHERE)
            _set_aside(data_dir, folder)
            folder.replace(final)
        print(_done(data_dir, final))
    except (
        ConfigError,
        KeychainError,
        CollectError,
        db.DatabaseError,
        sqlcipher3.Error,
        sqlite3.Error,
        OSError,
    ) as error:
        print(db.error_line(error), file=sys.stderr)
    except (EOFError, KeyboardInterrupt):
        print(STOPPED, file=sys.stderr)
    else:
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
