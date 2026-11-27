"""The browser plugin's door (/plugin/) and its routes, kept apart from main.py: a key and a pinned plugin in place of a
login. It reads no cookie, so the plugin can't keep a login alive, and adds no CORS header: that is what keeps job pages
out."""

import base64
import hashlib
import hmac
import json
import re
import secrets
from collections.abc import Callable
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from starlette.exceptions import HTTPException
from starlette.requests import ClientDisconnect

from app import collect
from app.config import ConfigError, load_config
from app.submit import MAX_FIELDS, add_problem, compare, fill_words, fills, preview
from app.web import queries
from app.web.security import IDLE_SECONDS, PLUGIN_ACTIVE_SECONDS
from app.web.submit import MAX_REMEMBERED, remember

PREFIX = "/plugin/"
HELLO = PREFIX + "hello"
PROOF = PREFIX + "proof"  # keyless: the gate lets it through without admit()
PROOF_LABEL = "auto_apply proof v1"  # the same words in plugin/background.js
NONCE = re.compile(r"[0-9a-f]{64}")
KEY_ID = re.compile(r"[0-9a-f]{16}")
_STRANGER = secrets.token_bytes(32)  # an unknown key id's stand-in hash is made with this, new at each start
PROTOCOL = 1
MAX_BODY = 1024 * 1024
MAX_PROOF = 512  # a real ask is about 120 bytes, and the proof is read before anything is known of the caller
MAX_VERSION = 32
MAX_TEXT = 2_000  # an address or a ticket
MAX_VALUE = 20_000  # one answer as a form shows it
BROWSER = "SELECT name FROM paired_browsers WHERE id = ?"
ORIGIN = re.compile(r"chrome-extension://[a-p]{32}")
VERSION = re.compile(r"[0-9]+(\.[0-9]+){0,3}")  # as Chrome writes one; \d would also take other scripts' digits
NO_KEY, WRONG_PLUGIN, OLD_PLUGIN = "no-key", "wrong-plugin", "old-plugin"
TOO_BIG, BAD_REQUEST, APP_ERROR = "too-big", "bad-request", "app-error"
NO_TICKET, NOT_LOGGED_IN, NOT_READY, NO_JOB, NO_FILE = "no-ticket", "not-logged-in", "not-ready", "no-job", "no-file"
# every refusal the plugin can get, from the agreement between the two; anything else is never passed on
KINDS = {
    NO_KEY, WRONG_PLUGIN, OLD_PLUGIN, TOO_BIG, BAD_REQUEST, APP_ERROR, NO_TICKET, NOT_LOGGED_IN, NOT_READY, NO_JOB,
    NO_FILE,
}  # fmt: skip
STOP = {"go": False, "reason": fill_words.UNEXPECTED_PAGE}
PAGE_STOPS = (fill_words.BOT_CHECK, fill_words.LIMIT, fill_words.UNEXPECTED_PAGE, fill_words.CANT_SET)


def key_hash(key: str) -> str:
    """A plain hash: a slow one protects guessable passwords, and nobody can guess 256 random bits."""
    return hashlib.sha256(key.encode()).hexdigest()


def key_id(stored: str) -> str:
    """A short, non-secret name for a kept key, made from its hash: the plugin makes the same from the pasted key."""
    return hashlib.sha256(f"{PROOF_LABEL}|id|{stored}".encode()).hexdigest()[:16]


def proof(stored: str, nonce: str, host: str) -> str:
    """HMAC-SHA-256 keyed by the kept key's hash, over a fresh number from the plugin and this dashboard's own host."""
    return hmac.new(stored.encode(), f"{PROOF_LABEL}|{nonce}|{host}".encode(), hashlib.sha256).hexdigest()


def refusal(status: int, message: str) -> JSONResponse:
    """A kind from the list, whatever the words were: an error here never holds page text."""
    kind = message if message in KINDS else APP_ERROR if status >= 500 else BAD_REQUEST
    return JSONResponse({"error": kind}, status)


def admit(request: Request) -> None:
    """The key, then the plugin, for every method and before any body is read; refuses by raising."""
    conn = request.app.state.conn
    scheme, _, key = request.headers.get("authorization", "").partition(" ")
    sent = key_hash(key)  # hashed first, so odd characters can't crash the compare
    browsers = conn.execute("SELECT id, key_hash, plugin FROM paired_browsers").fetchall()
    found = next((row for row in browsers if hmac.compare_digest(row[1], sent)), None)
    if scheme != "Bearer" or found is None:
        raise HTTPException(401, NO_KEY)
    browser_id, _, pinned = found
    origin = request.headers.get("origin", "")
    if not ORIGIN.fullmatch(origin):  # before pinning, so a web page with a stolen key never gets itself pinned
        raise HTTPException(403, WRONG_PLUGIN)
    if pinned is None:
        with conn:  # only if still free: of two first calls at once, one wins
            conn.execute("UPDATE paired_browsers SET plugin = ? WHERE id = ? AND plugin IS NULL", (origin, browser_id))
        pinned = conn.execute("SELECT plugin FROM paired_browsers WHERE id = ?", (browser_id,)).fetchone()[0]
    if pinned != origin:
        raise HTTPException(403, WRONG_PLUGIN)
    request.state.browser_id = browser_id


async def read_json(request: Request, limit: int = MAX_BODY) -> dict:
    """A JSON object, read piece by piece, so a huge body is refused before it fills memory."""
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > limit:
            raise HTTPException(413, TOO_BIG)
    try:
        parsed = json.loads(body.decode())
        json.dumps(parsed, ensure_ascii=False).encode()  # a lone surrogate like \ud800 would crash a later save
    except (ValueError, RecursionError):
        raise HTTPException(400, BAD_REQUEST) from None
    if not isinstance(parsed, dict):
        raise HTTPException(400, BAD_REQUEST)
    return parsed


async def read_call(request: Request) -> dict:
    """A call's body, from a plugin that speaks this protocol and a browser still paired once the body has arrived,
    which can take a while: its name is kept for the trail."""
    try:
        body = await read_json(request)
    except ClientDisconnect:  # nobody is left to answer, and nothing went wrong here
        raise HTTPException(400, BAD_REQUEST) from None
    if "protocol" not in body:
        raise HTTPException(400, BAD_REQUEST)
    if (type(body["protocol"]), body["protocol"]) != (int, PROTOCOL):  # type too: in Python, True == 1
        raise HTTPException(400, OLD_PLUGIN)
    found = request.app.state.conn.execute(BROWSER, (request.state.browser_id,)).fetchone()
    if found is None:
        raise HTTPException(401, NO_KEY)
    request.state.browser_name = found[0]
    return body


def unpair(request: Request, browser_id: int | None = None) -> None:
    """Removes this browser, or every browser, and ends its fills, all in one save: the delete goes first, so a busy
    database stops the press with nothing done."""
    conn, tickets = request.app.state.conn, request.app.state.tickets
    with conn:
        if browser_id is None:
            conn.execute("DELETE FROM paired_browsers")
            tickets.end_all(conn)
        else:
            conn.execute("DELETE FROM paired_browsers WHERE id = ?", (browser_id,))
            tickets.end_browser(conn, browser_id)


def add_routes(app: FastAPI, data_dir: Path) -> None:
    @app.post(PROOF)
    async def prove(request: Request) -> Response:
        """Before a plugin sends a key, it asks for proof that this dashboard holds it and is the host it dialed.
        No key and no login. An unknown id is answered as a known one is, from a stand-in hash of its own: within one
        run each id gets its own steady answer for each number, so a caller can't tell a known id from an unknown one.
        After a restart an unknown id's answer changes and a known one's doesn't, so asking across a restart does tell
        whether an id is paired here; that is all it tells."""
        if not ORIGIN.fullmatch(request.headers.get("origin", "")):  # web pages can't ask (they can't read it either)
            raise HTTPException(403, WRONG_PLUGIN)
        try:
            body = await read_json(request, MAX_PROOF)
        except ClientDisconnect:  # nobody is left to answer, and nothing went wrong here
            raise HTTPException(400, BAD_REQUEST) from None
        kid, nonce = body.get("kid"), body.get("nonce")
        if not (isinstance(kid, str) and KEY_ID.fullmatch(kid) and isinstance(nonce, str) and NONCE.fullmatch(nonce)):
            raise HTTPException(400, BAD_REQUEST)
        rows = request.app.state.conn.execute("SELECT key_hash FROM paired_browsers").fetchall()
        found = [stored for (stored,) in rows if hmac.compare_digest(key_id(stored), kid)]  # every row, every time
        host = request.headers.get("host", "")  # the gate has checked it: this computer, or the phone address itself
        stored = found[0] if found else hmac.new(_STRANGER, kid.encode(), hashlib.sha256).hexdigest()
        return JSONResponse({"proof": proof(stored, nonce, host)})

    @app.post(HELLO)
    async def hello(request: Request) -> Response:
        body = await read_call(request)
        version = body.get("version")
        if not (isinstance(version, str) and len(version) <= MAX_VERSION and VERSION.fullmatch(version)):
            raise HTTPException(400, BAD_REQUEST)
        conn = request.app.state.conn
        with conn:  # only hello writes here, so later calls never wait on a busy database for this
            conn.execute(
                "UPDATE paired_browsers SET version = ?, last_used = ? WHERE id = ?",
                (version, collect.now(), request.state.browser_id),
            )
        return JSONResponse({"app": "auto_apply", "protocol": PROTOCOL})

    @app.post(PREFIX + "start")
    async def start(request: Request) -> Response:
        body = await read_call(request)
        _logged_in(request)
        address = _text(body, "address")
        state = request.state
        ticket = request.app.state.tickets.take(request.app.state.conn, address, state.browser_id, state.browser_name)
        if ticket is None:
            raise HTTPException(404, NO_TICKET)
        thanks = fills.SITES[ticket.site].DRAWN.thanks or None
        return JSONResponse({"ticket": ticket.id, "mode": ticket.mode, "board": ticket.site, "thanks": thanks})

    @app.post(PREFIX + "known")
    async def known(request: Request) -> Response:
        body = await read_call(request)
        _logged_in(request)
        conn = request.app.state.conn
        job_id = fills.job_at(conn, _text(body, "address"))
        if job_id is None:
            return JSONResponse({"job": None})
        job = queries.job(conn, job_id)
        return JSONResponse({"job": f"/jobs/{job_id}", "title": job["title"], "company": job["company"]})

    @app.post(PREFIX + "fill")
    async def fill(request: Request) -> Response:
        body = await read_call(request)
        _logged_in(request)
        conn, state = request.app.state.conn, request.state
        job_id = fills.job_at(conn, _text(body, "address"))
        if job_id is None:
            raise HTTPException(404, NO_JOB)
        try:
            limits = load_config()
        except ConfigError:
            return _not_ready(job_id)
        job, found = queries.job(conn, job_id), preview.preview(conn, data_dir, job_id)
        reason = request.app.state.tickets.make(conn, job, found, limits, state.browser_id, state.browser_name)
        return JSONResponse({"ok": True}) if reason is None else _not_ready(job_id)

    @app.post(PREFIX + "form")
    async def form(request: Request) -> Response:
        body = await read_call(request)
        _logged_in(request)
        ticket_id = _text(body, "ticket")
        conn, tickets = request.app.state.conn, request.app.state.tickets
        ticket = tickets.running(ticket_id, request.state.browser_id)
        if ticket is None or ticket.answered or tickets.closed_by_record(conn, ticket):
            raise HTTPException(404, NO_TICKET)
        items = body.get("fields")
        if not isinstance(items, list):
            raise HTTPException(400, BAD_REQUEST)
        try:
            if ticket.mode == "read":
                return _read(request, ticket, items, data_dir)
            answers = tickets.answer(conn, data_dir, ticket, items)
        except fills.BadForm:
            raise HTTPException(400, BAD_REQUEST) from None
        if answers is None:
            return JSONResponse(STOP)
        return JSONResponse({"go": True, "pack": answers, "unsent": compare.counted(ticket.unsent)})

    @app.post(PREFIX + "more")
    async def more(request: Request) -> Response:
        """Questions that appeared after the first answer: the same checks as `form`, then only the keys not seen."""
        body = await read_call(request)
        _logged_in(request)
        ticket_id = _text(body, "ticket")
        conn, tickets = request.app.state.conn, request.app.state.tickets
        ticket = tickets.running(ticket_id, request.state.browser_id)
        if (
            ticket is None
            or ticket.mode != "fill"
            or not ticket.answered
            or ticket.reported
            or ticket.asked_again >= fills.MAX_MORE
            or tickets.closed_by_record(conn, ticket)
        ):
            raise HTTPException(404, NO_TICKET)
        items = body.get("fields")
        if not isinstance(items, list):
            raise HTTPException(400, BAD_REQUEST)
        try:
            pack = tickets.more(conn, data_dir, ticket, items)
        except fills.BadForm:
            raise HTTPException(400, BAD_REQUEST) from None
        return JSONResponse({"go": True, "pack": pack, "unsent": compare.counted(ticket.unsent)})

    @app.post(PREFIX + "report")
    async def report(request: Request) -> Response:
        body = await read_call(request)  # no live login: nothing goes out, and one that ran out mustn't lose the record
        conn, tickets = request.app.state.conn, request.app.state.tickets
        ticket = tickets.running(_text(body, "ticket"), request.state.browser_id)
        if ticket is None:
            raise HTTPException(404, NO_TICKET)
        state, stop = body.get("state"), body.get("kind")
        reading = state in ("reread", "clicked") and stop is None and ticket.answered
        leaving = state == "gone" and stop is None
        finished = state == "filled" and stop is None and ticket.answered
        thanked = state == "thanked" and stop is None and ticket.answered and tickets.can_thank(ticket)
        if not (reading or leaving or finished or thanked or (state == "stopped" and stop in PAGE_STOPS)):
            raise HTTPException(400, BAD_REQUEST)
        if thanked:  # the one report that writes what can't be erased, so it alone needs a login: the dashboard's own
            _logged_in(request, IDLE_SECONDS)  # 30 minutes, as Submit comes after a review that can take a while
        if (reading or thanked) and tickets.closed_by_record(conn, ticket):
            raise HTTPException(404, NO_TICKET)
        values = _lines(body.get("values"), "value", _is_value)
        left = _lines(body.get("left"), "why", _is_why)
        if thanked:
            return JSONResponse(
                {"ok": True, "recorded": tickets.thanked(conn, data_dir, ticket, queries.job(conn, ticket.job))}
            )
        if reading:
            tickets.reread(conn, ticket, values, state == "clicked")
        elif leaving:  # where it went counts only with the dashboard's own login, as a thank-you would
            tickets.gone(conn, ticket, body.get("after") if request.app.state.logins.live(IDLE_SECONDS) else None)
        elif not ticket.reported:
            said = tickets.report(conn, ticket, stop, list(values), left)  # only the keys: an answer goes no further
            if said:  # what the plugin left for you, in the app's own words; nothing to say, nothing sent
                return JSONResponse({"ok": True, "left": compare.counted(said)})
        return JSONResponse({"ok": True})

    @app.post(PREFIX + "file")
    async def file(request: Request) -> Response:
        body = await read_call(request)
        _logged_in(request)
        ticket_id = _text(body, "ticket")
        conn, tickets = request.app.state.conn, request.app.state.tickets
        ticket = tickets.running(ticket_id, request.state.browser_id)
        if ticket is None or not ticket.answered or tickets.closed_by_record(conn, ticket):
            raise HTTPException(404, NO_TICKET)
        slot = body.get("slot")
        if not isinstance(slot, str) or slot not in ticket.files or slot in ticket.handed:
            raise HTTPException(404, NO_TICKET)
        data = fills.named_pdf(data_dir, ticket, slot)
        if data is None:
            raise HTTPException(404, NO_FILE)
        tickets.hand(conn, ticket, slot)  # the trail first: if this can't be saved, nothing goes out
        return JSONResponse({"name": fills.PDF_NAMES[slot], "data": base64.b64encode(data).decode()})


def _text(body: dict, name: str) -> str:
    text = body.get(name)
    if not (isinstance(text, str) and len(text) <= MAX_TEXT):
        raise HTTPException(400, BAD_REQUEST)
    return text


def _lines(items: object, name: str, good: Callable[[object], bool]) -> dict:
    """A report's list as each key's `name`, hostile until checked: anything wrong refuses the whole body."""
    if not (isinstance(items, list) and len(items) <= MAX_FIELDS):
        raise HTTPException(400, BAD_REQUEST)
    for item in items:
        key = item.get("key") if isinstance(item, dict) else None
        if not (isinstance(key, str) and len(key) <= compare.MAX_KEY and good(item.get(name))):
            raise HTTPException(400, BAD_REQUEST)
    return {item["key"]: item[name] for item in items}


def _is_value(value: object) -> bool:
    texts = value if isinstance(value, list) else [value]
    return all(isinstance(text, str) and len(text) <= MAX_VALUE for text in texts)


def _is_why(why: object) -> bool:
    return isinstance(why, str) and why in fill_words.LEFT


def _read(request: Request, ticket: fills.Ticket, items: list, data_dir: Path) -> JSONResponse:
    """A read ticket's form: nothing goes back, whatever your answers are."""
    conn = request.app.state.conn
    stop = request.app.state.tickets.read_form(conn, ticket, items)
    if stop:
        return JSONResponse({"go": False, "reason": stop})
    note = remember(conn, data_dir, queries.job(conn, ticket.job), MAX_REMEMBERED)
    if note:
        add_problem(conn, ticket.job, note)
    return JSONResponse({"go": False, "reason": "read"})


def _logged_in(request: Request, idle: int = PLUGIN_ACTIVE_SECONDS) -> None:
    """Only looks: a key alone, or a key with a login unused for `idle` seconds, can't start anything."""
    if not request.app.state.logins.live(idle):
        raise HTTPException(403, NOT_LOGGED_IN)


def _not_ready(job_id: int) -> JSONResponse:
    """The one refusal with more than its kind: the job's page says why, so the plugin sends you there."""
    return JSONResponse({"error": NOT_READY, "job": f"/jobs/{job_id}"}, 409)
