"""The first-time setup after the welcome screens (Your resume, What jobs, Scoring, Optional extras, Done), and the
Setup page: the seven steps, each with its state read from what is stored on this computer.

One mark says how far you went: the welcome table's `reached`, never lowered, is 1 to 6 for Next on welcome screens 1
to 6, then 7 to 11 for Next on these screens; Done also stores when setup was finished. Until then a login opens the
screen after the furthest Next. These screens save nothing but the mark, except the resume screen's own form, which
saves your resume.tex (resume.save_latex), and Next on What jobs, which saves your roles (actions.save_roles)."""

from collections.abc import Callable

import sqlcipher3
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException

from app import collect, db, llm
from app.config import Config, ConfigError, load_config
from app.llm import ollama
from app.resume import ResumeError, read_resume, save_latex
from app.scoring import files, stage_b
from app.web import actions, welcome

STEPS = {  # the progress line's steps, in order; the last five have a screen here, at /setup/<name>
    "password": "Create your password", "about": "About you", "resume": "Your resume", "jobs": "What jobs",
    "scoring": "Scoring", "extras": "Optional extras", "done": "Done",
}  # fmt: skip
SCREENS = tuple(STEPS)[2:]
FINISH = "UPDATE welcome SET finished_on = coalesce(finished_on, ?)"  # the first finish is kept
NO_JOBS = "No roles or no job sources are saved yet: which jobs to keep, and where to look for them."
NOT_FINISHED = "Not finished yet: until you press Finish on the Done step, a login opens the setup where you stopped."
NOT_CHECKED = "Model chosen; open Scoring to check that it answers."  # the checklist never waits for Ollama
SAVE_RESUME = "/setup/resume/file"  # main.py lets this one address take a big form: one resume's LaTeX
SAVED = {"saved": "Saved.", "same": "Already saved: resume.tex holds exactly this text, so nothing changed."}
TOO_BIG = "too_big"  # main.py sends a save over the form limit back here
TOO_BIG_LINE = (
    "Not saved: that file is too big to be a resume (a PDF or Word file?): choose your .tex file, or paste its LaTeX."
)


def continue_at(conn: sqlcipher3.Connection) -> str | None:
    """The address the setup continues at, or None once it was finished: the screen after the furthest one you pressed
    Next on. No mark (never started, or a database from before marks were kept) starts at the first welcome screen;
    a finish stored by the older seven welcome screens stays finished."""
    row = conn.execute("SELECT reached, finished_on FROM welcome").fetchone()
    if row is None:
        return "/welcome/1"
    reached, finished = row
    if finished:
        return None
    if reached < len(welcome.SCREENS):
        return f"/welcome/{reached + 1}"
    return f"/setup/{SCREENS[min(reached - len(welcome.SCREENS), len(SCREENS) - 1)]}"


def states(conn: sqlcipher3.Connection, model_ready: bool | None = None) -> list[dict]:
    """Each step's name, title, state ("done", "to do" or "optional") and the lines saying what is still open. Read on
    this computer only: nothing is sent, and Ollama is not asked. `model_ready` is the Scoring screen's own check of
    the model: False keeps Scoring "to do"; None (not checked) says so in Scoring's lines."""
    left = welcome.still_missing(conn)
    lacks = {"about": [f"Still missing: {', '.join(left)}."] if left else []}
    try:
        config = load_config()
    except ConfigError as error:  # the Settings page shows the same
        lacks |= dict.fromkeys(("resume", "jobs", "scoring"), [str(error)])
    else:
        try:
            read_resume(config.data_dir)
        except ResumeError as error:
            lacks["resume"] = [str(error)]
        try:
            collect.check_settings(config)
        except collect.CollectError:  # the step's own line; the Collect page gives the check's exact words
            lacks["jobs"] = [NO_JOBS]
        lacks["scoring"] = scoring_lacks(config, lacks.get("resume", []))  # the resume is read once
    if not (conn.execute("SELECT finished_on FROM welcome").fetchone() or (None,))[0]:
        lacks["done"] = [NOT_FINISHED]
    state = {"extras": "optional"}
    if model_ready is False:
        state["scoring"] = "to do"
    elif model_ready is None and not lacks.get("scoring"):  # done as far as this page can tell, and it says so
        lacks["scoring"], state["scoring"] = [NOT_CHECKED], "done"
    return [
        {"name": name, "title": title, "lines": lacks.get(name, []),
         "state": state.get(name) or ("to do" if lacks.get(name) else "done")}
        for name, title in STEPS.items()
    ]  # fmt: skip


def scoring_lacks(config: Config, resume: list[str] | None = None) -> list[str]:
    """What scoring still needs, each naming the page or command that fixes it. Read on this computer only: nothing
    is sent, and a scoring file's size is enough here (scoring itself checks its fingerprint). `resume`: the resume's
    problem lines when the caller has read it already."""
    lacks = list(resume or [])
    if resume is None:
        try:
            read_resume(config.data_dir)
        except ResumeError as error:
            lacks.append(str(error))
    folder = files.cache_dir()
    try:
        downloaded = all((folder / file.name).stat().st_size == file.size for file in files.FILES)
    except OSError:  # missing, or the cache folder can't be read
        downloaded = False
    if not downloaded:
        size = sum(file.size for file in files.FILES) / 1_000_000
        lacks.append(
            f"The scoring files (about {size:.0f} MB) are downloaded the first time scoring runs, or now with "
            "python -m app.score setup in the project folder."
        )
    try:
        stage_b.gate(config.ai.evaluator, config.scoring)
    except llm.StopScoring as error:
        lacks.append(str(error))
    return lacks


def add_routes(app: FastAPI, page: Callable[..., HTMLResponse]) -> None:
    @app.get("/setup")
    async def setup_page(request: Request) -> Response:
        return page(request, "setup.html", steps=states(request.app.state.conn))

    @app.get("/setup/{name}")
    async def setup_screen(request: Request, name: str) -> Response:
        if name not in SCREENS:  # also "password": the first-password page's own routes, added first, answer that
            raise HTTPException(404)
        role, ollama_line, ready = None, "", None
        if name == "scoring":
            try:
                role = load_config().ai.evaluator
            except ConfigError:
                pass  # the step's state line says what is wrong
            if role and role.service == "ollama":  # a cloud service is never asked from here
                ready, ollama_line = await run_in_threadpool(ollama.status, role)  # up to about 10 s if Ollama hangs
            elif role:
                ready = True  # nothing is sent from here: the screen points to the Test button instead
        boxes = {}
        if name == "jobs":
            try:
                roles = load_config().roles
            except ConfigError:
                pass  # the step's state line says what is wrong; the boxes start empty
            else:
                boxes = {"keywords": "\n".join(roles.keywords),
                         "simplify_categories": "\n".join(roles.simplify_categories)}  # fmt: skip
        return page(
            request, "setup_step.html", screen=name, title=STEPS[name], number=tuple(STEPS).index(name) + 1,
            steps=states(request.app.state.conn, ready), role=role, ollama_line=ollama_line,
            notice=next((text for key, text in SAVED.items() if key in request.query_params), ""),
            problem=TOO_BIG_LINE if TOO_BIG in request.query_params else "", too_big=TOO_BIG_LINE, boxes=boxes,
        )  # fmt: skip

    @app.post(SAVE_RESUME)
    async def save_resume(request: Request) -> Response:
        """The chosen .tex file's text, as upload.js sends it, or the pasted LaTeX, saved as resume.tex. The file's name
        is only checked, never used; a refusal never shows the text again."""
        form = request.state.form
        chosen, pasted = "file.0.name" in form, form.get("latex", "")
        try:
            if chosen and pasted.strip():
                raise ResumeError("choose a file or paste the text, not both.")
            if chosen and not form["file.0.name"].strip().lower().endswith(".tex"):
                raise ResumeError("only a .tex file can be saved here.")
            latex = form.get("file.0.latex", "") if chosen else pasted
            done = await run_in_threadpool(save_latex, load_config().data_dir, latex, form.get("replace") == "yes")
        except (ConfigError, ResumeError) as error:  # nothing written
            return page(
                request, "setup_step.html", screen="resume", title=STEPS["resume"],
                number=tuple(STEPS).index("resume") + 1, steps=states(request.app.state.conn),
                problem=f"Not saved: {error}", too_big=TOO_BIG_LINE,
            )  # fmt: skip
        return RedirectResponse(f"/setup/resume?{done}=1", 303)  # so reloading the page never saves again

    @app.post("/setup/{name}")
    async def setup_next(request: Request, name: str) -> Response:
        if name not in SCREENS:
            raise HTTPException(404)
        go, number = request.state.form.get("go"), SCREENS.index(name)
        if go == "later":
            return RedirectResponse("/summary", 303)
        if go == "back":  # the first of these screens goes back to the last welcome screen
            back = f"/setup/{SCREENS[number - 1]}" if number else f"/welcome/{len(welcome.SCREENS)}"
            return RedirectResponse(back, 303)
        if go != "next":
            return RedirectResponse(f"/setup/{name}", 303)
        if name == "jobs":  # Next saves the roles first; a refusal saves nothing and keeps the mark where it is
            form = request.state.form
            problem = actions.save_roles(form)  # on the loop, as Settings saves: never two writes at once
            if problem:
                return page(
                    request, "setup_step.html", screen=name, title=STEPS[name], number=tuple(STEPS).index(name) + 1,
                    steps=states(request.app.state.conn), problem=problem,
                    boxes={key: form.get(key, "") for key in ("keywords", "simplify_categories")},
                )  # fmt: skip
        conn, last = request.app.state.conn, number == len(SCREENS) - 1
        with conn:  # only Next raises the mark, never lowered: an older tab is behind
            conn.execute(welcome.REACHED, (len(welcome.SCREENS) + number + 1,))
            if last:  # Done: after the mark, so the row exists even when no Next was pressed before
                conn.execute(FINISH, (db.now(),))
        return RedirectResponse("/summary" if last else f"/setup/{SCREENS[number + 1]}", 303)
