"""The welcome screens: a few short steps that fill your Questionnaire, one screen at a time.

Each screen saves only its own fields into the same saved answers the Questionnaire page shows. A text box left empty
keeps its saved answer (clear one on the Questionnaire page); drop-down choices and tick boxes are saved as sent.
Next also marks how far you went: the screens are unfinished, and a login opens them there, until Next on the last."""

import copy
from collections.abc import Callable

import sqlcipher3
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app import db, questionnaire
from app.web import prepare

DONE = {  # the answers nearly every form asks, in the Summary's words: /welcome opens the first screen missing one
    "contact.full_name": "full name", "contact.email": "email", "contact.phone": "phone", "contact.city": "city",
    "contact.country": "country", "work.authorized_us": "whether you may work in the US",
    "work.sponsorship_now": "sponsorship now", "work.sponsorship_future": "sponsorship later",
}  # fmt: skip
SCREENS = (  # (title, the Questionnaire fields it shows); welcome.html draws each screen's fields
    ("You", ("contact.full_name", "contact.preferred_name", "contact.email", "contact.phone")),
    ("Where you are", (
        "contact.city", "contact.state", "contact.country", "contact.street", "availability.relocate",
        "availability.remote", "availability.hybrid", "availability.on_site", "availability.locations",
    )),
    ("Work authorization", (
        "work.authorized_us", "work.status", "work.status_other", "work.sponsorship_now", "work.sponsorship_future",
        "work.permit_end",
    )),
    ("Links and education", (
        "contact.linkedin", "contact.github", "contact.portfolio", "contact.scholar", "contact.other_link",
        "education.highest_degree", "education.graduation", "education.gpa",
    )),
    ("Pay and start date", (
        "salary.minimum", "salary.maximum", "salary.per", "salary.currency", "salary.prefer_to_discuss",
        "availability.earliest_start", "availability.notice_period", "other.over_18",
    )),
    ("Voluntary questions (optional)", (
        "eeo.gender", "eeo.race", "eeo.veteran", "eeo.disability", "other.clearance", "other.heard_about",
    )),
    ("Before collection starts", ()),
)  # fmt: skip
STEPS = tuple(str(number) for number in range(1, len(SCREENS) + 1))  # the only step an address may name
TICKS = {"availability.remote", "availability.hybrid", "availability.on_site", "salary.prefer_to_discuss"}
CHOICES = {
    "work.authorized_us", "work.status", "work.sponsorship_now", "work.sponsorship_future", "availability.relocate",
    "salary.per", "eeo.gender", "eeo.race", "eeo.veteran", "eeo.disability", "other.over_18",
}  # fmt: skip
REACHED = """INSERT INTO welcome (id, reached) VALUES (1, ?)
    ON CONFLICT (id) DO UPDATE SET reached = max(reached, excluded.reached)"""  # never lowered: an older tab is behind
FINISH = "UPDATE welcome SET finished_on = coalesce(finished_on, ?)"  # the first finish is kept


def missing(values: dict) -> list[str]:
    """The answers in DONE not saved yet."""
    return [key for key in DONE for section, name in [key.split(".")] if not (values.get(section) or {}).get(name)]


def still_missing(conn: sqlcipher3.Connection) -> list[str]:
    """The DONE answers not saved yet, in plain words: for the login's first page and the Summary's line."""
    return [DONE[key] for key in missing(questionnaire.load(conn)[0])]


def resume_step(conn: sqlcipher3.Connection) -> int | None:
    """The step (1 to 7) the welcome screens continue at, or None once Next was pressed on the last one: the screen
    after the furthest one you pressed Next on. A database without a mark (from before marks were kept) starts at 1:
    which screens were gone through cannot be told from the answers, as every answer is optional."""
    row = conn.execute("SELECT reached, finished_on FROM welcome").fetchone()
    if row is None:
        return 1
    return None if row[1] else min(row[0] + 1, len(SCREENS))


def first_open(values: dict) -> int:
    """The first screen holding a missing DONE answer, else the last screen."""
    left = set(missing(values))
    return next((number for number, (_, fields) in enumerate(SCREENS) if left & set(fields)), len(SCREENS) - 1)


def merge(saved: dict, form: dict[str, str], fields: tuple[str, ...]) -> dict:
    """The saved answers with this screen's `fields` as sent, nothing else: an empty or missing text box keeps its
    saved answer, a missing drop-down keeps its saved choice, and a tick box not sent is unticked."""
    values = copy.deepcopy(saved)
    for key in fields:
        section, name = key.split(".")
        sent = form.get(key, "").replace("\r\n", "\n")  # a browser sends a text area's new lines as \r\n
        if key in TICKS or sent.strip() or (key in CHOICES and key in form):
            values.setdefault(section, {})[name] = sent
    return values


def add_routes(app: FastAPI, page: Callable[..., HTMLResponse]) -> None:
    def screen(
        request: Request, number: int, values: dict, error: questionnaire.QuestionnaireError | None = None
    ) -> HTMLResponse:
        return page(
            request, "welcome.html", **prepare.CHOICES, step=number + 1, steps=len(SCREENS),
            title=SCREENS[number][0], values=values, problem=str(error or ""), errors=error.fields if error else {},
        )  # fmt: skip

    @app.get("/welcome")
    async def welcome(request: Request) -> Response:
        conn = request.app.state.conn
        values, _, _ = questionnaire.load(conn)
        step = resume_step(conn) or first_open(values) + 1  # once finished: the first screen missing a DONE answer
        return RedirectResponse(f"/welcome/{step}", 303)

    @app.get("/welcome/{step}")
    async def welcome_screen(request: Request, step: str) -> Response:
        if step not in STEPS:  # any other address ("0", "07", "x") starts again where answers are missing
            return RedirectResponse("/welcome", 303)
        values, _, _ = questionnaire.load(request.app.state.conn)
        return screen(request, STEPS.index(step), values)

    @app.post("/welcome/{step}")
    async def save_screen(request: Request, step: str) -> Response:
        if step not in STEPS:
            return RedirectResponse("/welcome", 303)
        conn, number = request.app.state.conn, STEPS.index(step)
        saved, _, _ = questionnaire.load(conn)
        values = merge(saved, request.state.form, SCREENS[number][1])
        try:
            answers = questionnaire.check(values)
        except questionnaire.QuestionnaireError as error:  # what was typed stays on the screen; nothing saved
            return screen(request, number, values, error)
        if answers.model_dump(mode="json") != saved:  # the same answers sent again are not saved again
            questionnaire.save(conn, answers)
        go, last = request.state.form.get("go"), number == len(SCREENS) - 1
        if go == "next":  # only Next marks a screen gone through: Back and Finish later leave the mark where it was
            with conn:
                conn.execute(REACHED, (number + 1,))
                if last:
                    conn.execute(FINISH, (db.now(),))
        if go == "later" or (go == "next" and last):  # Finish later: the screen is saved, then the Summary
            return RedirectResponse("/summary", 303)
        to = number - 1 if go == "back" else number + 1
        return RedirectResponse(f"/welcome/{STEPS[min(max(to, 0), len(SCREENS) - 1)]}", 303)
