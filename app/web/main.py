"""The dashboard web app: safety checks on every request, login, and the pages."""

import asyncio
import email.parser
import hashlib
import logging
import mimetypes
import re
from collections.abc import Callable
from contextlib import asynccontextmanager, closing
from functools import partial
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

import sqlcipher3
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException

from app import collect, db
from app.collect import MAX_PASTED
from app.config import AISettings, ConfigError, ScoringSettings, load_config
from app.fetch import Fetcher
from app.llm import ollama
from app.resume import ResumeError, read_resume
from app.sources.feeds import FEEDS
from app.submit import fill_words, fills
from app.web import (
    actions,
    answer_key,
    background,
    council_settings,
    council_view,
    drafts,
    emails,
    export_settings,
    first_password,
    gmail_settings,
    key_list,
    look,
    personal,
    phone_settings,
    pilot,
    plugin,
    plugin_settings,
    prepare,
    queries,
    scoring_settings,
    security,
    settings_map,
    setup_flow,
    submit,
    summary,
    tracker,
    usajobs_settings,
    welcome,
    writer_settings,
)
from app.web.collector import Collector
from app.web.mailer import Mailer
from app.web.preparer import Preparer
from app.web.scorer import Scorer

HERE = Path(__file__).parent
LOCAL_HOSTS = {"127.0.0.1", "localhost"}  # the dashboard listens on this computer only
MAX_FORM_BYTES = 64 * 1024
# Uploaded resumes are sent as form text (app/web/static/upload.js): up to 5 files of 1 MB, which form encoding can
# make up to three times longer. Only this one address accepts that much.
UPLOAD = "/resume-profile/upload"
MAX_UPLOAD_BYTES = 16 * 1024 * 1024
MAX_FIELDS = 500
# The Questionnaire sends up to 300 More answers, two fields each, with up to 3,000 characters a row
# /add/job and /add/check (the same form): a job's pasted text, at most 12 bytes a character once a form has encoded it
FORM_LIMITS = {
    UPLOAD: (MAX_UPLOAD_BYTES, MAX_FIELDS),
    background.UPLOAD: (background.MAX_BYTES + 64 * 1024, 20),  # one picture file, as sent, with its few fields
    "/questionnaire": (8 * 1024 * 1024, 1000),
    "/add/job": (256 * 1024, MAX_FIELDS),
    "/add/check": (256 * 1024, MAX_FIELDS),
    setup_flow.SAVE_RESUME: (4 * 1024 * 1024, 20),  # one resume of up to 1 MB, up to three times longer once encoded
}
DIGITS = re.compile(r"[0-9]+")  # plain digits only: Python's isdigit() also accepts "²"
# A request that came through a proxy: Serve adds the first four, other proxies the last three
SERVE_MARKS = ("tailscale-user-login", "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "forwarded",
               "x-real-ip", "via")  # fmt: skip
FUNNEL = "tailscale-funnel-request"
NOT_ALLOWED = "This address is not allowed. Open the dashboard at the address shown in the terminal."
UNKNOWN_PHONE = (
    "This is a Tailscale address the dashboard doesn't know. On the laptop, add it in Settings → Phone, then "
    "restart the dashboard."
)
PUBLIC = "The dashboard can't be opened from the public internet. On the laptop, run: tailscale funnel reset"
NOT_TAILNET = (
    "Open this from a phone signed in to your Tailscale. On the laptop itself, use the address shown in the terminal."
)
EXPIRED = "This page has expired; reload it and try again."
UNREADABLE = "The form could not be read."
MAX_PART_HEADERS = 8192  # a file-upload form's headers for one part: a name, a file name and a type
SHARED_LINK = re.compile(r"https?://\S+", re.I)
MAX_SHARED_LINK = 2000  # the Job link box's limit on Add
MAX_WAY_BACK = 4000
BUSY_WAIT_MS = 1000  # a dashboard change waits at most this long for a collection's save, then says "busy"
log = logging.getLogger("app.web")
SCHEDULE_CHECK_SECONDS = 60
templates = Jinja2Templates(directory=HERE / "templates")  # escapes every value shown in a page
ANSWERS = ("yes", "maybe", "no", "clear")
LOW_SCORE = "/?f=1&status=open&scoring=low&scoring=quick&sort=score"  # the Low score list: the Jobs list, filtered
HIGH_SCORE = "/?f=1&status=open&scoring=ready&sort=score"  # the High score tab: the ready jobs, highest first
SCORE_THESE = 500  # jobs per press of "Score these", so a mis-click cannot queue every job
templates.env.globals |= {
    "US_LABELS": queries.US_LABELS,
    "SCORING_LABELS": queries.SCORING_LABELS,
    "LOW_SCORE": LOW_SCORE,
    "HIGH_SCORE": HIGH_SCORE,
    "SCORE_THESE": SCORE_THESE,
    "SOURCE_LABELS": queries.SOURCE_LABELS,  # the filter form's words, shared with its "Filters" summary
    "MAX_PASTED": MAX_PASTED,
    "SORT_LABELS": queries.SORT_LABELS,
    "NO_SALARY": queries.NO_SALARY,  # shown muted in the jobs list
    "SALARY_SORT": queries.SALARY_SORT,
    "HIDDEN_LABELS": queries.HIDDEN_LABELS,
    "SCHEMES": look.SCHEMES,  # the Look form on Settings
    "MODES": look.MODES,
    "PICTURES": look.PICTURES,  # the Look form, and base.html for the chosen picture's words colour
    "TINTS": look.TINTS,  # the Look form's tile tint
    "SETTINGS_MAP": settings_map.TABS,  # Settings' tabs, and where each settings page sits
}
# Python has no type of its own for .woff2 and takes it from the computer, where it can be missing (sent as text);
# the computer's list could also change the manifest's type, which Python does know
mimetypes.add_type("font/woff2", ".woff2")
mimetypes.add_type("application/manifest+json", ".webmanifest")


def create_app(
    data_dir: Path,
    logins: security.Logins | None = None,
    new_fetcher: Callable[[], Fetcher] = Fetcher,
    phone_address: str = "",
    setup_code: str | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        with closing(db.connect(data_dir)) as conn:  # opened here, so pages use it from the server's own thread
            conn.execute(f"PRAGMA busy_timeout = {BUSY_WAIT_MS}")
            app.state.conn = conn
            schedule = asyncio.create_task(_schedule(app))
            app.state.preparer.wake()  # carries on with whatever an earlier dashboard or the terminal left
            try:
                yield
            finally:  # the dashboard is closing: so are the schedule, any collection and any scoring
                schedule.cancel()
                await asyncio.to_thread(app.state.collector.stop)
                await asyncio.to_thread(app.state.scorer.stop)
                app.state.collector.fetcher.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.logins = logins or security.Logins()
    app.state.tickets = fills.Tickets(app.state.logins.clock)
    app.state.phone_host = urlsplit(phone_address).netloc  # read once: a new address applies at the next start
    app.state.setup_code = setup_code  # first start only: proves the first-password page is opened from this computer
    app.state.collector = Collector(data_dir, new_fetcher())  # one downloader for everything the dashboard reads
    app.state.scorer = Scorer(data_dir, app.state.collector.fetcher)
    app.state.preparer = Preparer(data_dir)  # the council's runner
    app.state.mailer = Mailer(data_dir)  # the Gmail sync
    writer_settings.move_shared_key()  # once, before anything can send a key; it never stops the dashboard starting
    scoring_settings.move_host_key()  # the same for the Scoring page's key, once named by its host only
    key_list.remember_in_use()  # keys saved before Settings → Saved keys existed, while still in use
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")

    @app.exception_handler(HTTPException)
    async def refused(request: Request, error: HTTPException) -> Response:
        return _error(request, error.status_code, error.detail)

    @app.middleware("http")
    async def guard(request: Request, call_next) -> Response:
        """The address check, login, anti-forgery check and safety headers, for every request."""
        try:
            response = await _checked(request, call_next)
        except HTTPException as refusal:
            response = _error(request, refusal.status_code, refusal.detail)
        except Exception as error:  # never a crash report in the browser, nor job data in the terminal
            if isinstance(error, sqlcipher3.OperationalError) and "locked" in str(error):
                response = _error(request, 503, actions.BUSY)  # a collection is saving; waited BUSY_WAIT_MS already
            else:
                log.error("Unexpected error: %s", type(error).__name__)
                response = _error(
                    request,
                    500,
                    f"Something went wrong ({type(error).__name__}); nothing was saved. "
                    "Try again; if it keeps happening, restart the dashboard.",
                )
        response.headers.update(security.SAFETY_HEADERS)
        if request.scope["path"] in (background.ROUTE, background.PHONE_ROUTE) and response.status_code in (200, 304):
            response.headers["Cache-Control"] = "private, no-cache"  # the person's own file: kept, checked each time
        # public program files: kept, but checked with the dashboard each time; fonts: kept a day, not re-sent per page
        if request.scope["path"].startswith("/static/") and response.status_code in (200, 304):
            font = request.scope["path"].endswith(".woff2")
            response.headers["Cache-Control"] = "private, max-age=86400" if font else "no-cache"
        return response

    @app.get("/login")
    async def login_page(request: Request) -> Response:
        state = request.app.state
        if state.setup_code and not state.conn.execute("SELECT 1 FROM dashboard_login").fetchone():
            return RedirectResponse(first_password.PATH, 303)  # first start: no password to log in with yet
        return _page(request, "login.html", after=_after_login(request, request.query_params.get("next", "")))

    @app.post("/login")
    async def log_in(request: Request) -> Response:
        logins: security.Logins = request.app.state.logins
        after = _after_login(request, request.state.form.get("next", ""))
        if not logins.locked_minutes():
            row = request.app.state.conn.execute("SELECT password_hash FROM dashboard_login").fetchone()
            if row is None:
                if request.app.state.setup_code:
                    return RedirectResponse(first_password.PATH, 303)
                raise HTTPException(503, "No dashboard password is set. Run: python -m app.web reset-password")
            # the slow password check runs beside the server's own thread, so other pages keep answering
            token = await run_in_threadpool(logins.log_in, request.state.form.get("password", ""), row[0])
            if token:
                if after == "/summary" and (go := setup_flow.continue_at(request.app.state.conn)):
                    after = go  # the setup first, where you stopped, until its Done step is finished
                response, remote = RedirectResponse(after, 303), request.state.remote
                name = security.cookie_name(remote)
                response.set_cookie(name, token, httponly=True, samesite="strict", path="/", secure=remote)
                return response
        minutes = logins.locked_minutes()
        error = f"Too many wrong passwords. Try again in {minutes} minute(s)." if minutes else "Wrong password."
        return _page(request, "login.html", 429 if minutes else 401, error=error, after=after)

    @app.post("/logout")
    async def log_out(request: Request) -> Response:
        remote = request.state.remote
        name = security.cookie_name(remote)
        request.app.state.logins.log_out(request.cookies.get(name))
        response = RedirectResponse("/login", 303)
        response.delete_cookie(name, path="/", secure=remote)
        return response

    @app.get("/")
    async def jobs_list(request: Request) -> Response:
        conn, view, scoring = request.app.state.conn, queries.Filters.from_address(request.url.query), _scoring()
        page, choices = queries.list_jobs(conn, view, scoring), queries.choices(conn)
        # the Low score list: its heading, reasons and "Prepare anyway" buttons
        low = bool(view.scoring) and set(view.scoring) <= {"low", "quick"}
        # the High score tab's own view only: its heading, reasons and the menu's current page
        high = view.address(page=1) == HIGH_SCORE
        return _page(
            request, "jobs.html", view=view, page=page, choices=choices, options=queries.OPTIONS, low=low, high=high,
            counts=queries.counts(conn, scoring), toolbar_fills=fill_words.toolbar_fills(conn),
            sign_days=fill_words.SIGN_DAYS,
        )  # fmt: skip

    @app.get("/jobs/{job_id:int}")
    async def job_page(request: Request, job_id: int) -> Response:
        conn = request.app.state.conn
        job = queries.job(conn, queries.known(job_id))
        if job is None:
            raise HTTPException(404)
        job["scoring"] = queries.job_scoring(conn, job_id, _scoring())
        return _page(request, "job.html", job=job, back=_back(request.query_params.get("back", "")),
                     tracker_box=tracker.job_box(conn, job_id), like=fill_words.applied_like(conn, job_id))  # fmt: skip

    @app.post("/jobs/{job_id:int}/prepare")
    async def prepare_anyway(request: Request, job_id: int) -> Response:
        form = request.state.form
        if not actions.set_prepare_anyway(request.app.state.conn, queries.known(job_id), form.get("value") == "1"):
            raise HTTPException(404)
        if form.get("to") == "list":  # pressed in the Low score list: back to that list
            return RedirectResponse(_back(form.get("back", "")), 303)
        return _to_job(job_id, form)

    @app.post("/jobs/{job_id:int}/score")
    async def score_job(request: Request, job_id: int) -> Response:
        if queries.job(request.app.state.conn, queries.known(job_id)) is None:
            raise HTTPException(404)
        request.app.state.scorer.notice = request.app.state.scorer.start([job_id])
        return _to_scoring()

    @app.post("/score")
    async def score_now(request: Request) -> Response:
        request.app.state.scorer.notice = request.app.state.scorer.start()
        return _to_scoring()  # so reloading the page never starts another run

    @app.post("/score/these")
    async def score_these(request: Request) -> Response:
        view = queries.Filters.from_address(urlsplit(_back(request.state.form.get("back", ""))).query)
        ids = queries.job_ids(request.app.state.conn, view, _scoring(), SCORE_THESE)
        request.app.state.scorer.notice = request.app.state.scorer.start(ids) if ids else "No jobs to score."
        return _to_scoring()

    @app.post("/score/stop")
    async def stop_scoring(request: Request) -> Response:
        request.app.state.scorer.cancel()
        return _to_scoring()

    @app.get("/score/progress")
    async def score_progress(request: Request) -> Response:
        scorer = request.app.state.scorer
        return _page(request, "score_progress.html", scorer=scorer, oob=True, **_seen(request, scorer))

    @app.get("/answer-key")
    async def answer_key_page(request: Request) -> Response:
        conn, scoring = request.app.state.conn, _scoring()
        try:
            found = load_config()
            settings, scorer = found.scoring, found.ai.evaluator
        except ConfigError:  # shown on the Settings page; the defaults meanwhile
            settings, scorer = ScoringSettings(), AISettings().evaluator
        return _page(
            request, "answer_key.html", marks=answer_key.marks(conn), suggestions=answer_key.suggestions(conn),
            ai=answer_key.ai_agreement(conn, scoring.resume), quick=answer_key.quick_agreement(conn, settings),
            routes=answer_key.pass_through(conn, scoring), scoring=scoring, settings=settings, scorer=scorer,
            scorer_host=urlsplit(scorer.address).hostname,
            models=await _installed(), labels=answer_key.LABELS, thresholds=answer_key.AI_THRESHOLDS,
        )  # fmt: skip

    @app.post("/answer-key/score")
    async def score_marked(request: Request) -> Response:
        model = request.state.form.get("model", "")
        if model not in await _installed():  # only a model Ollama on this computer has downloaded
            raise HTTPException(400, "Choose a model that is downloaded in Ollama.")
        ids, scorer = answer_key.marked_open(request.app.state.conn), request.app.state.scorer
        scorer.notice = scorer.start(ids, model) if ids else "No marked open jobs to score: mark some jobs first."
        return _to_scoring()

    @app.post("/jobs/{job_id:int}/answer")
    async def answer(request: Request, job_id: int) -> Response:
        form = request.state.form
        if form.get("label") not in ANSWERS:
            raise HTTPException(400, "Choose yes, maybe or no, or clear the mark.")
        if not actions.set_answer(request.app.state.conn, queries.known(job_id), form["label"]):
            raise HTTPException(404)
        return _to_job(job_id, form)

    @app.post("/jobs/{job_id:int}/not-interested")
    async def not_interested(request: Request, job_id: int) -> Response:
        form = request.state.form
        if not actions.set_not_interested(request.app.state.conn, queries.known(job_id), form.get("value") == "1"):
            raise HTTPException(404)
        return _to_job(job_id, form)

    @app.post("/jobs/{job_id:int}/location")
    async def fix_location(request: Request, job_id: int) -> Response:
        form = request.state.form
        if form.get("choice") not in ("yes", "no", "auto"):
            raise HTTPException(400, "Choose US, not US, or let collections decide again.")
        if not actions.set_location(request.app.state.conn, queries.known(job_id), form["choice"]):
            raise HTTPException(404)
        return _to_job(job_id, form)

    @app.get("/add")
    async def add_page(request: Request) -> Response:
        return _page(request, "add.html", form={"link": _shared_link(request)})

    def shown(link: str, company: str, title: str) -> str:
        """The mark of the link, company and title a look-alike list was shown for: "None of these" sends it back, and
        an edited one is checked again. Not a secret (you are logged in, and the anti-forgery check stays): only "what
        you saw"."""
        return hashlib.sha256(repr((link, company, title)).encode()).hexdigest()

    @app.post("/add/job")
    async def add_job(request: Request) -> Response:
        form = request.state.form
        link, company, title = form.get("link", ""), form.get("company", ""), form.get("title", "")
        seen = shown(link, company, title)
        if form.get("seen") != seen:
            alikes, more = actions.look_alikes(request.app.state.conn, link, company, title)
            if alikes:  # shown first, and nothing is saved: opening one of them is "it's this one"
                return _page(request, "add.html", form=form, alikes=alikes, more=more, seen=seen)
        message, job_id = await run_in_threadpool(  # beside the dashboard: sites can take a while to answer
            actions.add_job, data_dir, request.app.state.collector.fetcher, link, company, title,
            form.get("job_text", ""),
        )  # fmt: skip
        return _page(request, "add.html", form=form, job_message=message, job_id=job_id)

    @app.post("/add/check")
    async def check_job(request: Request) -> Response:
        form, conn = request.state.form, request.app.state.conn  # reads only: nothing is ever added or changed here
        link, company, title = form.get("link", ""), form.get("company", ""), form.get("title", "")
        alikes, more = actions.look_alikes(conn, link, company, title)  # none for a link already saved
        known = collect.saved_job(conn, link)
        message = "" if alikes else "No saved job looks like this one."
        if known:  # and where that job is now, as "Already saved" says
            job = actions.shown_as(conn, known)
            message = f"You already have this job: {job['company']}, {job['title']}. It is {job['status']}."
        return _page(
            request, "add.html", form=form, checked=True, alikes=alikes, more=more, seen=shown(link, company, title),
            job_message=message, job_id=known,
        )  # fmt: skip

    @app.post("/add/company")
    async def find_company(request: Request) -> Response:
        form = request.state.form
        fetcher = request.app.state.collector.fetcher  # finds only; nothing is saved until "Add" is pressed
        boards, notes = await run_in_threadpool(actions.find_company, data_dir, fetcher, form.get("name", ""))
        return _page(request, "add.html", form=form, found=boards, company_lines=notes)

    @app.post("/add/board")
    async def add_board(request: Request) -> Response:
        fetcher, board = request.app.state.collector.fetcher, request.state.form.get("board", "")
        line = await run_in_threadpool(actions.add_board, data_dir, fetcher, board)
        return _page(request, "add.html", form={}, company_lines=[line])

    @app.post("/boards/stop")
    async def stop_board(request: Request) -> Response:
        form = request.state.form
        if not actions.set_board_stopped(request.app.state.conn, form.get("board", ""), form.get("value") == "1"):
            raise HTTPException(404)
        job, back = form.get("job", ""), form.get("back", "")
        if DIGITS.fullmatch(job):
            return _to_job(queries.known(int(job)), form)
        return RedirectResponse(_boards_back(back) if back.startswith("/boards") else "/settings", 303)

    @app.get("/boards")
    async def boards_page(request: Request) -> Response:
        return _boards_page(request)

    @app.post("/boards/confirm")
    async def confirm_board(request: Request) -> Response:
        fetcher, board = request.app.state.collector.fetcher, request.state.form.get("board", "")
        line = await run_in_threadpool(actions.add_board, data_dir, fetcher, board)  # the same as Add
        return _boards_page(request, line=line)

    @app.post("/boards/decline")
    async def decline_board(request: Request) -> Response:
        form = request.state.form
        if not actions.decline_board(request.app.state.conn, form.get("board", "")):
            raise HTTPException(404)
        return RedirectResponse(_boards_back(form.get("back", "")), 303)

    @app.get("/collect")
    async def collect_page(request: Request) -> Response:
        collector, scorer = request.app.state.collector, request.app.state.scorer
        notice, collector.notice = collector.notice, None  # shown once
        score_notice, scorer.notice = scorer.notice, None
        return _collect_page(request, refused=notice, score_refused=score_notice)

    @app.post("/collect")
    async def collect_now(request: Request) -> Response:
        request.app.state.collector.notice = request.app.state.collector.start()
        return RedirectResponse("/collect", 303)  # so reloading the page never starts another collection

    @app.post("/phonebook/refresh")
    async def refresh_now(request: Request) -> Response:
        request.app.state.collector.notice = request.app.state.collector.start("refresh")
        return RedirectResponse("/collect", 303)  # so reloading the page never starts another refresh

    @app.post("/collect/stop")
    async def stop_collecting(request: Request) -> Response:
        request.app.state.collector.cancel()  # never waits: the run stops at its next request
        return RedirectResponse("/collect", 303)

    @app.get("/collect/progress")
    async def collect_progress(request: Request) -> Response:
        collector = request.app.state.collector
        return _page(request, "collect_progress.html", collector=collector, oob=True, **_seen(request, collector))

    @app.get("/settings")
    async def settings_page(request: Request) -> Response:
        return await _settings_page(request)

    @app.post("/settings")
    async def save_settings(request: Request) -> Response:
        problem, scorer = actions.save_settings(request.state.form), request.app.state.scorer
        if not problem and scorer.automatic and not load_config().scoring.automatic:
            scorer.cancel()  # automatic scoring switched off: its run stops after the current job
        typed = request.state.form if problem else None  # a refused save keeps what was typed
        return await _settings_page(request, problem=problem, typed=typed)

    prepare.add_routes(app, _page, data_dir, lambda: _scoring())  # looked up at each call, as the routes above do
    writer_settings.add_routes(app, _page)
    council_settings.add_routes(app, _page)
    gmail_settings.add_routes(app, _page)
    export_settings.add_routes(app, _page, data_dir)
    phone_settings.add_routes(app, _page)
    usajobs_settings.add_routes(app, _page)
    scoring_settings.add_routes(app, _page)
    key_list.add_routes(app, _page)
    plugin.add_routes(app, data_dir)
    plugin_settings.add_routes(app, _page)
    emails.add_routes(app, _page)
    council_view.add_routes(app, _page, lambda: _scoring())
    summary.add_routes(app, _page, lambda: _scoring())
    personal.add_routes(app, _page, lambda: _scoring(), _to_job)
    pilot.add_routes(app, _page)
    drafts.add_routes(app, _page, data_dir)
    submit.add_routes(app, _page, data_dir)
    look.add_routes(app)
    background.add_routes(app, data_dir)
    tracker.add_routes(app, _page, data_dir)
    welcome.add_routes(app, _page)
    first_password.add_routes(app, _page)
    setup_flow.add_routes(app, _page)  # after first_password: its /setup/password is matched first
    return app


async def _schedule(app: FastAPI) -> None:
    """The schedule's check, once a minute while the dashboard is open."""
    while True:
        await asyncio.sleep(SCHEDULE_CHECK_SECONDS)
        # collections first
        for runner in (app.state.collector, app.state.scorer, app.state.preparer, app.state.mailer, app.state.exporter):
            try:
                runner.tick(app.state.conn)
            except Exception as error:  # e.g. the database busy for a moment: try again next minute
                log.error("Schedule check failed: %s", type(error).__name__)


def _scoring() -> queries.Scoring:
    """The chosen model, the ready threshold and the resume's fingerprint, as they are now."""
    try:
        config = load_config()
    except ConfigError:  # shown on the Settings page; the defaults meanwhile
        return queries.Scoring()
    try:
        resume = read_resume(config.data_dir).fingerprint
    except ResumeError:
        resume = None
    return queries.Scoring(config.ai.evaluator.model, config.scoring.ready_threshold, resume)


async def _installed() -> list[str]:
    """The models downloaded in Ollama on this computer; none when Ollama is off or the evaluator is a cloud service."""
    try:
        role = load_config().ai.evaluator
    except ConfigError:
        return []
    return await run_in_threadpool(ollama.installed, role) if role.service == "ollama" else []


def _collect_page(request: Request, refused: str | None = None, score_refused: str | None = None) -> HTMLResponse:
    resume_problem = missing = None
    try:
        config, settings_error = load_config(), None
        every, refresh_every, automatic = config.collect_every_hours, config.phonebook_every_days, config.scoring
        try:
            collect.check_settings(config)
        except collect.CollectError as error:  # said up front, before anyone presses Collect now
            missing = str(error)
        read_resume(config.data_dir)
    except ConfigError as error:
        every, refresh_every, automatic, settings_error = 0, 0, None, str(error)
    except ResumeError as error:  # why nothing scores, before anyone presses Score now
        resume_problem = str(error)
    conn = request.app.state.conn
    return _page(
        request, "collect.html", collector=request.app.state.collector, refused=refused, runs=queries.last_runs(conn),
        every=every, refresh_every=refresh_every, refreshes=queries.last_refreshes(conn), settings_error=settings_error,
        scorer=request.app.state.scorer, score_refused=score_refused, scoring=automatic, resume_problem=resume_problem,
        missing=missing,
    )  # fmt: skip


def _boards_page(request: Request, line: str | None = None) -> HTMLResponse:
    conn, view = request.app.state.conn, queries.BoardView.from_address(dict(request.query_params))
    boards, total, number, pages = queries.list_boards(conn, view)
    return _page(
        request, "boards.html", view=view, boards=boards, total=total, number=number, pages=pages,
        counts=queries.board_counts(conn), waiting=queries.waiting_boards(conn), empty=queries.empty_boards(conn),
        line=line,
        collector=request.app.state.collector,
    )  # fmt: skip


def _boards_back(address: str) -> str:
    """The Boards view to go back to: only the page's own addresses, else its first view."""
    return address if address.startswith("/boards?") and len(address) <= 1000 else "/boards"


async def _settings_page(
    request: Request, problem: str | None = None, typed: dict[str, str] | None = None
) -> HTMLResponse:
    chosen = settings_map.chosen(request.query_params.get("tab", ""))  # a refused save stays on its tab
    if problem and chosen == settings_map.TABS[0].slug:  # General has none of the form's fields: the first that has
        chosen = settings_map.TABS[1].slug
    try:
        config = load_config()  # a settings file that breaks the rules is shown as a problem, never edited
        form = actions.settings_form() | {name: value for name, value in (typed or {}).items() if name != "data_dir"}
    except ConfigError as error:  # the tabs still lead to the pages that don't need the file
        states = settings_map.states(request, None)
        return _page(request, "settings.html", file_problem=str(error), chosen=chosen, states=states)
    rows = sum(1 for name in form if actions.LIST_ROW.fullmatch(name)) + 1  # every list, plus one empty row
    scorer, ollama_line = config.ai.evaluator, ""
    if scorer.service == "ollama":  # a cloud service is never asked from here
        _, ollama_line = await run_in_threadpool(ollama.status, scorer)  # waits up to 5 s for Ollama
    return _page(
        request, "settings.html", form=form, problem=problem, saved=request.method == "POST" and not problem,
        rows=rows, stopped=queries.stopped_boards(request.app.state.conn), ollama_line=ollama_line,
        scorer=scorer, scorer_host=urlsplit(scorer.address).hostname,
        feeds={name: feed.LABEL for name, feed in FEEDS.items()},
        usajobs_missing=usajobs_settings.still_missing(config), states=settings_map.states(request, config),
        chosen=chosen,
    )  # fmt: skip


async def _checked(request: Request, call_next) -> Response:
    host, phone_host = request.headers.get("host", ""), request.app.state.phone_host
    request.state.remote = remote = bool(phone_host) and host == phone_host
    if FUNNEL in request.headers:  # the public internet, and the Host can say anything: Serve passes it on as sent
        raise HTTPException(403, PUBLIC)
    if remote:
        if not request.headers.get("tailscale-user-login"):
            raise HTTPException(403, NOT_TAILNET)
    else:
        try:
            name = urlsplit(f"//{host}").hostname
        except ValueError:  # a broken host such as "[": refused like any other wrong host
            name = None
        if name not in LOCAL_HOSTS:  # stops "DNS rebinding" by other websites
            raise HTTPException(400, UNKNOWN_PHONE if (name or "").endswith(".ts.net") else NOT_ALLOWED)
        if any(mark in request.headers for mark in SERVE_MARKS):  # through a proxy with a made-up Host
            raise HTTPException(403, NOT_TAILNET)
    if request.scope["path"].startswith(plugin.PREFIX):  # its own check: a key, not a login, and no form to read
        request.state.session = None
        if request.scope["path"] != plugin.PROOF:  # the proof is what a plugin asks before it sends any key
            plugin.admit(request)
        return await call_next(request)
    post = request.method == "POST"
    origin = f"{'https' if remote else 'http'}://{host}"
    if post and request.headers.get("origin", origin) != origin:  # sent from another website
        raise HTTPException(403, EXPIRED)
    request.state.session = None
    path = request.scope["path"]  # as the server received it: request.url is built partly from the Host header
    # Everything else needs a login. Google sends you back to the Gmail callback without the login cookie (it is
    # SameSite=Strict); the one-time state is the check there. The first-password page checks its setup code.
    if path not in ("/login", first_password.PATH, gmail_settings.CALLBACK) and not path.startswith("/static/"):
        request.state.session = request.app.state.logins.session(request.cookies.get(security.cookie_name(remote)))
        if request.state.session is None:
            return _to_login(request)
    if post:
        request.state.form = await _form(request)
        sent = request.state.form.get("csrf_token") or request.headers.get("x-csrf-token")
        if request.state.session and not security.token_matches(sent, request.state.session):
            raise HTTPException(403, EXPIRED)
    return await call_next(request)


async def _form(request: Request) -> dict[str, str]:
    """A small text form, read with Python's own parser; the last value wins for a repeated name."""
    size = request.headers.get("content-length", "0")
    if not DIGITS.fullmatch(size):
        raise HTTPException(400, "The form could not be read.")
    limit, most = FORM_LIMITS.get(request.scope["path"], (MAX_FORM_BYTES, MAX_FIELDS))
    if int(size) > limit:
        raise HTTPException(413, "Too much data.")
    body = bytearray()
    async for chunk in request.stream():  # piece by piece, so a huge upload is refused before it fills memory
        body += chunk
        if len(body) > limit:
            raise HTTPException(413, "Too much data.")
    kind = request.headers.get("content-type", "")
    if request.scope["path"] == background.UPLOAD and kind.startswith("multipart/form-data"):
        fields, request.state.files = _multipart(body, kind, most)
        return fields
    try:
        fields = parse_qs(body.decode(), keep_blank_values=True, max_num_fields=most)
    except (UnicodeDecodeError, ValueError):
        raise HTTPException(400, "The form could not be read.") from None
    return {name: values[-1] for name, values in fields.items()}


def _multipart(body: bytearray, content_type: str, most: int) -> tuple[dict[str, str], dict[str, bytes]]:
    """A file-upload form, read with Python's own header parser: text fields and files (as bytes), each by its field
    name. The file name the browser sends is read for nothing: the app names what it keeps. The body is walked by
    position, so one copy is made of each part and nothing else, however the parts are shaped; at most `most`
    parts, each with at most MAX_PART_HEADERS bytes of headers, are looked at before it is given up as unreadable."""
    boundary = email.message_from_string(f"Content-Type: {content_type}").get_param("boundary")
    if not isinstance(boundary, str) or not 0 < len(boundary) <= 70:  # the standard's longest
        raise HTTPException(400, UNREADABLE)
    delimiter = b"--" + boundary.encode()
    at, fields, files = body.find(delimiter), {}, {}
    if at < 0:
        raise HTTPException(400, UNREADABLE)
    for _ in range(most):
        at += len(delimiter)
        if body[at : at + 2] == b"--":
            return fields, files  # the closing delimiter
        end = body.find(b"\r\n\r\n", at, at + MAX_PART_HEADERS)
        if end < 0:
            raise HTTPException(400, UNREADABLE)
        headers = email.parser.BytesHeaderParser().parsebytes(bytes(body[at:end]).strip(b"\r\n"))
        name = headers.get_param("name", header="content-disposition")
        start, at = end + 4, body.find(b"\r\n" + delimiter, end + 4)
        if not isinstance(name, str) or at < 0:
            raise HTTPException(400, UNREADABLE)
        data = bytes(memoryview(body)[start:at])  # the one copy
        at += 2
        if headers.get_filename() is None:
            fields[name] = data.decode(errors="replace")
        else:
            files[name] = data
    raise HTTPException(400, UNREADABLE)


def _back(address: str) -> str:
    """The list view to go back to: only the dashboard's own list addresses (or the Tracker), else the first view."""
    return address if (address.startswith("/?") and len(address) <= 4000) or address == "/tracker" else "/"


def _to_job(job_id: int, form: dict[str, str]) -> Response:
    """Back to the job's page after a change, keeping the way back to the list."""
    return RedirectResponse(f"/jobs/{job_id}?back={quote(_back(form.get('back', '')), safe='')}", 303)


def _to_scoring() -> Response:
    """Back to the scoring part of the Collect page after pressing a score button."""
    return RedirectResponse("/collect#scoring", 303)


def _to_login(request: Request) -> Response:
    if request.headers.get("hx-request"):  # HTMX swaps answers into the page, so it is told to load the login page
        return Response(status_code=204, headers={"HX-Redirect": "/login"})
    query = request.scope["query_string"].decode("latin-1")
    if request.state.remote and request.method == "GET" and request.scope["path"] == "/add" and query:
        return RedirectResponse(f"/login?next={quote(f'/add?{query}', safe='')}", 303)  # a share, kept through login
    return RedirectResponse("/login", 303)


def _after_login(request: Request, address: str) -> str:
    """Only back to a shared link on Add, on the phone, else the Summary page."""
    wanted = request.state.remote and address.startswith("/add?") and len(address) <= MAX_WAY_BACK
    return address if wanted else "/summary"


def _shared_link(request: Request) -> str:
    """What an Android share sent, on the phone only: the link, else the first in the text. It only fills the box."""
    if not request.state.remote:
        return ""
    params = request.query_params
    found = SHARED_LINK.search(f"{params.get('link', '')} {params.get('text', '')}")
    return found[0][:MAX_SHARED_LINK] if found else ""


def _seen(request: Request, worker) -> dict:
    """What a polling box needs of a collector or scorer: whether it runs and its state (read first, so a last line
    is never missed), one snapshot of its lines, and how many of them the box already shows (?seen=). A box that
    shows another run (?run=) has seen none and gets the whole list. Anything but a whole number counts as none or
    another run, a seen number too big as all."""
    # the run (Progress) before its lines: a run that starts in between sets its lines first, so at worst this answer
    # pairs the old run's number with new lines, and the next poll sees the change and replaces the whole list
    running, state, progress = worker.running, worker.state, worker.progress
    lines, params = list(worker.lines), request.query_params

    def whole(name: str) -> int:
        text = params.get(name, "")
        return int(text[:9]) if text.isascii() and text.isdigit() else -1

    fresh = whole("run") != progress.run
    seen = 0 if fresh else min(max(whole("seen"), 0), len(lines))
    return {"running": running, "state": state, "progress": progress, "lines": lines, "seen": seen, "fresh": fresh}


def _page(request: Request, name: str, status: int = 200, **values) -> HTMLResponse:
    session = getattr(request.state, "session", None)
    values["csrf"] = session.csrf if session else None
    values["remote"] = getattr(request.state, "remote", False)
    # worked out only by a page that shows it (base.html), never by the boxes it redraws
    values["topbar"] = partial(council_view.topbar, request.app.state.conn) if session else None
    values["list_view"], values["look"] = look.of(request)
    values["toolbar_alarm"] = partial(_toolbar_alarm, request.app.state.conn) if session else None
    values["background"] = partial(background.of, request.app.state.background) if session else background.Own
    return templates.TemplateResponse(request, name, values, status_code=status)


def _toolbar_alarm(conn: sqlcipher3.Connection) -> bool:
    try:
        return fills.toolbar_heavy(conn, lambda: load_config().fills_per_day)
    except ConfigError:
        return False


def _error(request: Request, status: int, message: str) -> Response:
    if request.scope["path"].startswith(plugin.PREFIX):
        return plugin.refusal(status, message)
    if status == 413 and request.scope["path"] == setup_flow.SAVE_RESUME:  # shown on its own screen, not a bare page
        return RedirectResponse(f"/setup/resume?{setup_flow.TOO_BIG}=1", 303)
    if status == 404:
        message = "Page not found."
    return _page(request, "error.html", status, message=message)
