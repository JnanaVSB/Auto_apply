"""Settings → Browser plugin (/settings/plugin), kept apart from main.py: each browser's name and the hash of its key.
A key is shown once, in the answer to the Add press, and is never kept or logged. The plugin itself can be downloaded
here, as one zip of its own program files."""

import io
import json
import os
import re
import secrets
import stat
import unicodedata
import zipfile
from collections.abc import Callable
from datetime import date, datetime

import sqlcipher3
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app import collect
from app.config import PROJECT_DIR
from app.submit import fill_words
from app.web import actions, plugin

PAGE = "/settings/plugin"
MAX_NAME = 40
BAD_NAME = f"Not added: type a name of 1 to {MAX_NAME} characters, with no tabs or line breaks."
NAME_TAKEN = (
    "That name is already in the list. Choose another. If you didn't copy its code, remove it and add it again."
)
BROWSERS = "SELECT id, name, added_on, last_used, version, plugin FROM paired_browsers ORDER BY id"
BROWSER = "SELECT id, name, added_on, last_used, version, plugin FROM paired_browsers WHERE id = ?"
ADD = "INSERT INTO paired_browsers (name, key_hash, added_on) VALUES (?, ?, ?)"
DOWNLOAD = PAGE + "/download"
STATE = PAGE + "/state"
WAIT_SECONDS = 10 * 60  # how long a page goes on asking for a browser's state
# The guided steps and their words, one shown; ?step=update&id=N is the fourth
STAGES = {"get": "Get the plugin", "load": "Load it in Chrome", "connect": "Connect"}
PLUGIN_DIR = PROJECT_DIR / "plugin"  # fixed: nothing from a request names a file, a folder or a version
# What the zip holds, listed by hand so nothing hidden or stray is ever sent: the manifest, every file it names, and
# the script and style its two pages load (a test checks this list against them).
PLUGIN_FILES = (
    "manifest.json", "background.js", "popup.html", "popup.js", "options.html", "options.js", "plugin.css",
    "boards/greenhouse.js", "boards/lever.js", "boards/ashby.js", "watch.js", "dropdown.js", "page.js",
)  # fmt: skip
MAX_PLUGIN = 1024 * 1024  # all of them together; about 100 KB today
# Chrome's rule for a manifest version: 1 to 4 numbers from 0 to 65535 with dots between, no leading 0, not all 0
VERSION = re.compile(r"(0|[1-9][0-9]{0,4})(\.(0|[1-9][0-9]{0,4})){0,3}")
# The folder inside, the same at every version: Chrome names an unpacked plugin by where its folder is, so a fix
# replaces the same folder and the key stays good.
FOLDER = "auto-apply-plugin"
STAMP = (1980, 1, 1, 0, 0, 0)  # every entry's time: two downloads of the same plugin are the same bytes
NO_PLUGIN = (
    "This copy of the dashboard has no plugin to download. Copy the plugin folder from the project to the other "
    "computer instead."
)


def add_routes(app: FastAPI, page: Callable[..., HTMLResponse]) -> None:
    @app.get(PAGE)
    async def plugin_page(request: Request) -> Response:
        return _view(request, page)

    @app.post(PAGE)
    async def add_browser(request: Request) -> Response:
        name = request.state.form.get("name", "").strip()
        if not 1 <= len(name) <= MAX_NAME or any(unicodedata.category(letter) == "Cc" for letter in name):
            return _view(request, page, 400, problem=BAD_NAME, step="connect")
        key, conn = secrets.token_urlsafe(32), request.app.state.conn
        try:
            with conn:
                new_id = conn.execute(ADD, (name, plugin.key_hash(key), collect.now())).lastrowid
        except sqlcipher3.IntegrityError:  # also a reload: no redirect after Add, or the key would be lost
            return _view(request, page, 400, problem=NAME_TAKEN, step="connect")
        # Through the phone address the code names it too: the saved one, which the gate has just matched, never text
        # from the request. In an address bar by mistake it opens your own dashboard; what follows # is never sent.
        code = f"https://{request.app.state.phone_host}#{key}" if request.state.remote else key
        return _view(request, page, code=code, added=name, new_id=new_id, step="connect")

    @app.get(STATE)
    async def plugin_state(request: Request) -> Response:
        """How one browser's plugin stands, for a step that waits for it: no key, no hash, no name, no other browser.
        `since` is when the waiting began, on the clock the logins use; without a usable one it begins now."""
        params, now = request.query_params, int(request.app.state.logins.clock())
        row = request.app.state.conn.execute(BROWSER, (actions.whole(params.get("id", "")),)).fetchone()
        since, built = actions.whole(params.get("since", "")), plugin_zip()
        since, latest = since if isinstance(since, int) else now, built[0] if built else None
        browser = row and _browser(row, latest, date.today())
        asking = 0 <= now - since < WAIT_SECONDS
        # 200 for an unknown browser too: HTMX shows nothing of a refusal, and would go on asking
        return page(request, "plugin_state.html", browser=browser, latest=latest, since=since, asking=asking)

    @app.post(PAGE + "/remove")
    async def remove_browser(request: Request) -> Response:
        browser_id = actions.whole(request.state.form.get("id", ""))
        if isinstance(browser_id, int):  # anything else, from the form, is no browser
            plugin.unpair(request, browser_id)
        return RedirectResponse(PAGE, 303)

    @app.get(DOWNLOAD)
    async def download_plugin(request: Request) -> Response:
        built = plugin_zip()
        if built is None:
            return _view(request, page, 404, problem=NO_PLUGIN, step="get")
        version, data = built
        saved_as = f'attachment; filename="auto-apply-plugin-{version}.zip"'  # the manifest's, checked against VERSION
        return Response(data, media_type="application/zip", headers={"Content-Disposition": saved_as})


def plugin_zip() -> tuple[str, bytes] | None:
    """The plugin as one zip in memory, all in one folder: (the version, the bytes), or None if
    a file is missing, isn't a plain file, the whole is too big or the manifest has no usable version."""
    files, left = {}, MAX_PLUGIN
    try:
        for name in PLUGIN_FILES:
            files[name] = _read(name, left)
            left -= len(files[name])
        version = json.loads(files["manifest.json"])["version"]
    except (OSError, ValueError, KeyError, TypeError, RecursionError):  # missing, unreadable, too big, not a manifest
        return None
    well_formed = isinstance(version, str) and VERSION.fullmatch(version)
    numbers = [int(part) for part in version.split(".")] if well_formed else []
    if not numbers or max(numbers) > 65535 or not any(numbers):
        return None
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for name, data in files.items():
            entry = zipfile.ZipInfo(f"{FOLDER}/{name}", STAMP)
            entry.compress_type, entry.external_attr = zipfile.ZIP_DEFLATED, 0o644 << 16  # a plain, readable file
            archive.writestr(entry, data)
    return version, out.getvalue()


def _read(name: str, most: int) -> bytes:
    """One plugin file, opened one folder at a time from the plugin folder down, following no link at any step; only
    a plain file of at most `most` bytes. Non-blocking, so a pipe put in its place can't hold the page."""
    *folders, last = name.split("/")
    folder = os.open(PLUGIN_DIR, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for inner in folders:
            step = os.open(inner, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=folder)
            os.close(folder)
            folder = step
        found = os.open(last, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    finally:
        os.close(folder)
    if not stat.S_ISREG(os.fstat(found).st_mode):  # checked before wrapping it: a folder can't be wrapped
        os.close(found)
        raise OSError("not a plain file")
    with os.fdopen(found, "rb") as file:
        data = file.read(most + 1)
    if len(data) > most:
        raise OSError("too big")
    return data


def _numbers(version: str) -> list[int]:
    """A version as Chrome compares one: number by number, a missing one as 0."""
    numbers = [int(part) for part in version.split(".")]
    while numbers and not numbers[-1]:
        numbers.pop()
    return numbers


def _day(stamp: str) -> date:
    """The day of a kept time, on this computer's clock."""
    return datetime.fromisoformat(stamp).astimezone().date()


def _browser(row: tuple, latest: str | None, today: date) -> dict:
    """One browser as the page shows it. "old" only when both versions are known."""
    browser_id, name, added_on, last_used, version, linked = row
    when = None
    if last_used:
        day = _day(last_used)
        when = {0: "today", 1: "yesterday"}.get((today - day).days, day.isoformat())
    return {
        "id": browser_id, "name": name, "added": _day(added_on).isoformat(),
        "when": when, "version": version if when else None,
        "old": bool(when and latest) and _numbers(version) < _numbers(latest),
        "plugin": linked and linked.removeprefix("chrome-extension://"),
    }  # fmt: skip


def _free_name(browsers: list[dict], base: str) -> str:
    """`base`, or with the first number that makes it a name not in the list."""
    taken = {browser["name"].casefold() for browser in browsers}
    names = (base, *(f"{base} {number}" for number in range(2, len(taken) + 3)))
    return next(name for name in names if name.casefold() not in taken)


def _view(
    request: Request,
    page: Callable[..., HTMLResponse],
    status: int = 200,
    problem: str | None = None,
    code: str | None = None,
    added: str | None = None,
    new_id: int | None = None,
    step: str | None = None,
) -> HTMLResponse:
    conn, built = request.app.state.conn, plugin_zip()
    latest = built[0] if built else None
    browsers = [_browser(row, latest, date.today()) for row in conn.execute(BROWSERS)]
    step = step or request.query_params.get("step")
    updating = None
    if step == "update":  # only a browser that has connected has a version to replace
        wanted = actions.whole(request.query_params.get("id", ""))
        updating = next((b for b in browsers if b["id"] == wanted and b["when"]), None)
    if step not in STAGES and not updating:  # none asked, or one that doesn't exist
        step = "status" if browsers else "get"
    return page(
        request, "plugin_settings.html", status, stages=STAGES, step=step, browsers=browsers, updating=updating,
        latest=latest,
        suggested=_free_name(browsers, "Other computer Chrome" if request.state.remote else "Laptop Chrome"),
        recent=fill_words.recent(conn), all_fills=fill_words.total(conn), problem=problem, code=code, added=added,
        new_id=new_id,
    )  # fmt: skip
