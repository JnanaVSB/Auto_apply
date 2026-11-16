"""`python -m app.start_over`, on throwaway copies of the test database with the fake keychain and made-up files."""

import stat
import sys
from contextlib import closing
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from helpers import MASTER_PASSWORD
from keyring.errors import KeyringLocked

from app import collect, db, start_over
from app.config import Config
from app.keychain import set_secret

KEPT = {  # never moved
    "config.yaml": "data_dir: data\n# made-up settings\n",
    "resume.tex": "\\documentclass{article} Fake Person",
    "background/notes.md": "made-up background",
    "skills/editor.md": "made-up skill",
}
MOVED = {
    "app.db.bak-v3": "made-up upgrade copy",
    "app.db.bak-v4.partial": "made-up unfinished upgrade copy",
    "documents/1/resume-v1.pdf": "%PDF made-up",
    "collection-waiting": "",
}
ANSWERS = '{"first_name": "Ada"}'  # a made-up Questionnaire answer, to tell the old database from the new one


@pytest.fixture
def folder(data_dir, monkeypatch):
    """The test database with made-up files around it, as a data folder in use looks."""
    with closing(db.connect(data_dir)) as conn, conn:
        conn.execute("INSERT INTO questionnaire (id, answers, saved_on) VALUES (1, ?, 'now')", (ANSWERS,))
    for name, text in (KEPT | MOVED).items():
        (data_dir / name).parent.mkdir(parents=True, exist_ok=True)
        (data_dir / name).write_text(text)
    monkeypatch.setattr(start_over, "load_config", lambda: Config(data_dir=data_dir))
    return data_dir


@pytest.fixture
def run(monkeypatch, capsys):
    """Run the command, typing `answers` at its question (an exception is raised there instead); no answers left
    fails the test."""

    def run(*answers):
        replies = list(answers)

        def typed(prompt):
            reply = replies.pop(0) if replies else pytest.fail("asked to confirm")
            if isinstance(reply, BaseException):
                raise reply
            return reply

        monkeypatch.setattr("builtins.input", typed)
        code = start_over.main([])
        out = capsys.readouterr()
        return code, out.out, out.err

    return run


def files(folder):
    """Every file and folder with its bytes, leaving out the lock files a run makes."""
    return {
        path.relative_to(folder): path.read_bytes() if path.is_file() else None
        for path in folder.rglob("*")
        if "-lock.db" not in path.name
    }


def backups(folder):
    return sorted(path for path in folder.iterdir() if path.name.startswith("start-over-"))


def questionnaire(folder):
    with closing(db.connect(folder)) as conn:
        return conn.execute("SELECT answers FROM questionnaire").fetchall()


def interrupted(folder):
    """A run stopped just after it moved app.db into its backup folder."""
    partial = folder / "start-over-2026-11-15-090000.partial"
    partial.mkdir()
    (folder / db.DB_FILE).replace(partial / db.DB_FILE)
    return partial


@pytest.mark.parametrize("name", start_over.LOCKS)
def test_refuses_while_anything_of_the_app_runs_and_changes_nothing(folder, run, name):
    before = files(folder)
    with closing(collect.lock(folder, name)):
        assert run() == (1, "", f"Error: {start_over.BUSY}\n")
    assert files(folder) == before


@pytest.mark.parametrize(
    ("keys", "message"),
    [
        ("missing", "Database key not found in the keychain"),
        ("wrong", "could not be opened with the keychain key"),
        ("locked", "Could not read 'db_key' from the OS keychain (KeyringLocked)"),
    ],
)
def test_refuses_without_a_key_that_opens_the_database(folder, run, fake_keychain, monkeypatch, keys, message):
    def locked(service, name):
        raise KeyringLocked("made-up locked keychain")

    if keys == "missing":
        fake_keychain.store.clear()
    elif keys == "wrong":
        set_secret(db.KEY_NAME, "0" * 64)
    else:
        monkeypatch.setattr(fake_keychain, "get_password", locked)
    before = files(folder)
    code, out, err = run("start over")  # asked first; the key is checked after the words are typed
    assert code == 1 and "Done." not in out
    assert message in err
    assert files(folder) == before


@pytest.mark.parametrize("answer", ["", "yes", "START OVER", "start  over", "start over please", EOFError()])
def test_anything_but_the_exact_words_changes_nothing(folder, run, answer):
    before = files(folder)
    code, out, err = run(answer)
    assert code == 1
    assert "Nothing is deleted" in out
    assert err == f"{start_over.NOTHING}\n"
    assert files(folder) == before


def test_no_never_opens_the_database(folder, run, monkeypatch):
    def opened(where):
        pytest.fail("the database was opened before the words were typed")

    monkeypatch.setattr(db, "connect", opened)
    assert run("no")[::2] == (1, f"{start_over.NOTHING}\n")


def test_refuses_while_another_program_has_the_database_open(folder, run):
    with closing(db.connect(folder)):  # e.g. python -m app.db recover, which takes no lock
        code, out, err = run("start over")
    assert (code, err) == (1, f"Error: {start_over.OPEN_ELSEWHERE}\n")
    assert backups(folder) == [] and questionnaire(folder) == [(ANSWERS,)]
    assert all((folder / name).exists() for name in MOVED)


def test_ctrl_c_at_the_question_changes_nothing(folder, run):
    before = files(folder)
    assert run(KeyboardInterrupt())[::2] == (1, f"{start_over.NOTHING}\n")
    assert files(folder) == before


def test_a_full_run_moves_the_data_and_leaves_an_empty_database_with_the_same_key(folder, run, fake_keychain):
    keys = dict(fake_keychain.store)
    recovery = (folder / db.RECOVERY_FILE).read_bytes()
    code, out, err = run(" start over ")
    assert (code, err) == (0, "")
    [backup] = backups(folder)
    assert backup.name.startswith("start-over-")
    assert not backup.name.endswith(".partial")
    for name, text in KEPT.items():
        assert (folder / name).read_text() == text
    for name, text in MOVED.items():
        assert not (folder / name.split("/")[0]).exists()
        assert (backup / name).read_text() == text
    assert (backup / db.RECOVERY_FILE).read_bytes() == (folder / db.RECOVERY_FILE).read_bytes() == recovery
    assert all((folder / name).exists() for name in start_over.LOCKS)
    assert fake_keychain.store == keys
    with closing(db.connect(folder)) as conn:  # the same key opens the new database
        assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
        assert conn.execute("SELECT * FROM dashboard_login").fetchall() == []
        assert conn.execute("SELECT * FROM questionnaire").fetchall() == []
    assert questionnaire(backup) == [(ANSWERS,)]  # and the old one, where it was moved
    db.recover(folder, MASTER_PASSWORD)  # the master password still unlocks the key that opens the new database
    assert fake_keychain.store == keys
    back = ("app.db", "documents", "app.db.bak-v3", "app.db.bak-v4.partial")
    assert f"  mv -n {' '.join(f'{backup.name}/{name}' for name in back)} .\n" in out  # the known names only
    assert f"  mv -n app.db {backup.name}-fresh/\n" in out and "*" not in out


def test_unknown_files_in_the_data_folder_are_left_exactly_as_they_were(folder, run):
    unknown = {"app.db.before-reset": b"made-up older copy", "notes.txt": b"made-up notes", "extra/a.txt": b"made-up"}
    for name, data in unknown.items():
        (folder / name).parent.mkdir(exist_ok=True)
        (folder / name).write_bytes(data)
    code, out, err = run("start over")
    assert (code, err) == (0, "")
    assert {name: (folder / name).read_bytes() for name in unknown} == unknown
    assert not any(name in out for name in ("before-reset", "notes.txt", "extra"))


@pytest.mark.skipif(sys.platform == "win32", reason="Windows does not use Unix file permissions")
def test_the_backup_and_the_new_database_are_private_to_the_user(folder, run):
    assert run("start over")[0] == 0
    [backup] = backups(folder)
    assert stat.S_IMODE(backup.stat().st_mode) == 0o700
    assert stat.S_IMODE((backup / db.RECOVERY_FILE).stat().st_mode) == 0o600
    assert stat.S_IMODE((folder / db.DB_FILE).stat().st_mode) == 0o600


def test_a_run_stopped_after_moving_the_database_finishes_in_the_same_folder(folder, run):
    partial = interrupted(folder)
    (folder / "app.db-wal").write_text("made-up side file")  # not moved yet when the run stopped
    (folder / "app.db-shm").write_text("made-up side file")
    code, out, err = run("start over")
    assert (code, err) == (0, "")
    assert "stopped half way" in out
    assert backups(folder) == [folder / "start-over-2026-11-15-090000"]
    backup = backups(folder)[0]
    moved = {db.DB_FILE, "app.db-wal", "app.db-shm", db.RECOVERY_FILE} | {name.split("/")[0] for name in MOVED}
    assert {path.name for path in backup.iterdir()} == moved
    assert not partial.exists()
    assert questionnaire(folder) == []


def test_a_half_built_new_database_is_moved_into_the_backup_and_built_again(folder, run):
    interrupted(folder)
    (folder / "app.db.new").write_text("made-up half-built database")
    (folder / "app.db.new-journal").write_text("made-up journal")
    assert run("start over")[0] == 0
    [backup] = backups(folder)
    assert (backup / "unfinished-app.db.new").read_text() == "made-up half-built database"
    assert (backup / "unfinished-app.db.new-journal").read_text() == "made-up journal"
    assert questionnaire(backup) == [(ANSWERS,)]
    assert questionnaire(folder) == []
    assert not list(folder.glob("app.db.new*"))


def test_ctrl_c_while_building_then_running_again_finishes(folder, run, monkeypatch):
    built = db.new_empty

    def stopped_once(path):
        monkeypatch.setattr(db, "new_empty", built)
        path.write_text("made-up half-built database")
        raise KeyboardInterrupt

    monkeypatch.setattr(db, "new_empty", stopped_once)
    code, out, err = run("start over")
    assert (code, err) == (1, f"{start_over.STOPPED}\n")
    [partial] = backups(folder)
    assert partial.name.endswith(".partial")
    assert not (folder / db.DB_FILE).exists()
    assert run("start over")[0] == 0
    [backup] = backups(folder)
    assert backup.name == partial.name.removesuffix(".partial")
    assert (backup / "unfinished-app.db.new").read_text() == "made-up half-built database"
    assert questionnaire(backup) == [(ANSWERS,)]
    assert questionnaire(folder) == []


def test_a_run_stopped_before_renaming_its_folder_only_renames_it(folder, run):
    assert run("start over")[0] == 0
    [backup] = backups(folder)
    partial = backup.replace(backup.with_name(f"{backup.name}.partial"))
    before = files(folder)
    assert run("start over")[0] == 0
    renamed = {  # the same files, only the folder's name changed
        Path(backup.name, *path.parts[1:]) if path.parts[0] == partial.name else path: data
        for path, data in before.items()
    }
    assert files(folder) == renamed


def test_running_twice_keeps_two_backups_and_deletes_nothing(folder, run, monkeypatch):
    stamps = iter([datetime(2026, 11, 16, 9, 0, 0), datetime(2026, 11, 16, 9, 0, 1)])
    monkeypatch.setattr(start_over, "datetime", SimpleNamespace(now=lambda: next(stamps)))
    assert run("start over")[0] == 0
    assert run("start over")[0] == 0
    first, second = backups(folder)
    assert (first.name, second.name) == ("start-over-2026-11-16-090000", "start-over-2026-11-16-090001")
    assert questionnaire(first) == [(ANSWERS,)]
    assert questionnaire(second) == questionnaire(folder) == []
    assert (first / "documents/1/resume-v1.pdf").exists()
    assert (first / db.RECOVERY_FILE).exists() and (second / db.RECOVERY_FILE).exists()


def test_a_backup_folder_that_is_a_link_is_refused_and_nothing_moves(folder, run, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir(mode=0o755)
    mode = elsewhere.stat().st_mode
    (folder / "start-over-2026-11-15-090000.partial").symlink_to(elsewhere, target_is_directory=True)
    before = files(folder)
    code, out, err = run("start over")
    assert code == 1 and "is a link or not a folder of the data folder itself" in err
    assert list(elsewhere.iterdir()) == [] and elsewhere.stat().st_mode == mode
    assert files(folder) == before and (folder / db.DB_FILE).exists()


def test_a_link_pointing_nowhere_is_a_taken_name(tmp_path):
    (tmp_path / "moved").symlink_to(tmp_path / "nowhere")
    (tmp_path / "file").write_text("made-up")
    start_over._move(tmp_path / "file", tmp_path / "moved")
    assert (tmp_path / "moved").is_symlink() and (tmp_path / "moved.2").read_text() == "made-up"


def test_new_empty_never_replaces_a_file(tmp_path):
    path = tmp_path / "app.db.new"
    path.write_text("made-up")
    with pytest.raises(db.DatabaseError, match="left as it is"):
        db.new_empty(path)
    assert path.read_text() == "made-up"


def test_new_empty_needs_the_key_and_never_writes_the_keychain(tmp_path, fake_keychain):
    with pytest.raises(db.DatabaseError, match="not found in the keychain"):
        db.new_empty(tmp_path / "app.db.new")
    assert not (tmp_path / "app.db.new").exists()
    assert fake_keychain.store == {}
