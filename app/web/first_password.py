"""The first dashboard password, made in the browser at the first start: on this computer only, with the setup code
the terminal shows. `python -m app.web --password-in-terminal` asks for it in the terminal instead."""

import hmac
from collections.abc import Callable

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException

from app import db
from app.web import security

PATH = "/setup/password"
MAX_CODE = 100  # the code is 43 characters; a far longer one is refused before it is compared
LOOPBACK = ("127.0.0.1", "::1")
# never replaces a password: of two presses at once, only the first is stored (the table holds one row at most)
SAVE_FIRST = "INSERT INTO dashboard_login (id, password_hash, set_on) VALUES (1, ?, ?) ON CONFLICT (id) DO NOTHING"
WRONG_CODE = "That setup code is not right. Use the one printed in the terminal where you started the dashboard."
TAKEN = (
    "A dashboard password was already made a moment ago. If you pressed the button twice, the password you typed "
    "works: log in with it. If another window or program on this computer made it, stop the dashboard and run: "
    "python -m app.web reset-password"
)


def _gate(request: Request) -> Response | None:
    """Login once a password exists; else "Page not found." unless this start made a code and the request comes from
    this computer itself. A wrong Host and another website's Origin were already refused in main._checked."""
    state = request.app.state
    if state.conn.execute("SELECT 1 FROM dashboard_login").fetchone():
        return RedirectResponse("/login", 303)
    client = request.client.host if request.client else ""
    if state.setup_code is None or request.state.remote or client not in LOOPBACK:
        raise HTTPException(404)
    return None


def _right_code(request: Request, sent: str) -> bool:
    # compared as bytes, so a code with non-English letters is simply wrong, never an error
    return len(sent) <= MAX_CODE and hmac.compare_digest(sent.encode(), request.app.state.setup_code.encode())


def add_routes(app: FastAPI, page: Callable[..., HTMLResponse]) -> None:
    @app.get(PATH)
    async def password_page(request: Request) -> Response:
        if elsewhere := _gate(request):
            return elsewhere
        sent = request.query_params.get("code", "")
        return page(request, "first_password.html", code=sent if _right_code(request, sent) else "")

    @app.post(PATH)
    async def save_password(request: Request) -> Response:
        if elsewhere := _gate(request):
            return elsewhere
        form = request.state.form
        code, password = form.get("code", ""), form.get("password", "")
        if not _right_code(request, code):
            return page(request, "first_password.html", 403, code="", error=WRONG_CODE)
        try:
            db.check_password(password, "dashboard password")
            if password != form.get("password_again", ""):
                raise db.DatabaseError("The two passwords do not match.")
        except db.DatabaseError as error:  # its words never hold the password
            return page(request, "first_password.html", 400, code=code, error=str(error))
        # the slow hash runs beside the server's own thread, as login's check does
        password_hash = await run_in_threadpool(security.hash_password, password)
        conn = request.app.state.conn
        with conn:
            if conn.execute(SAVE_FIRST, (password_hash, db.now())).rowcount == 1:
                request.app.state.setup_code = None
                return RedirectResponse("/login", 303)
        # another press stored a password first: the login page, with one warning, never silence
        return page(request, "login.html", 409, error=TAKEN, after="/summary")
