"""Apply personally: your mark on a job you apply to yourself, and the Personal page that lists those jobs. Kept apart
from main.py, which passes in its own way back to a job's page. Only your press sets or takes off the mark; nothing here
deletes anything."""

from collections.abc import Callable

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.exceptions import HTTPException

from app.web import actions, queries


def add_routes(
    app: FastAPI,
    page: Callable[..., HTMLResponse],
    scoring: Callable[[], queries.Scoring],
    to_job: Callable[[int, dict[str, str]], Response],
) -> None:
    @app.get("/personal")
    async def personal_page(request: Request) -> Response:
        return page(request, "personal.html", jobs=queries.personal(request.app.state.conn, scoring()))

    @app.post("/jobs/{job_id:int}/personal")
    async def apply_personally(request: Request, job_id: int) -> Response:
        """Apply personally (value 1) or Undo (value 0); pressing either again changes nothing."""
        form = request.state.form
        if form.get("value") not in ("0", "1"):
            raise HTTPException(400, "Choose Apply personally or Undo.")
        if not actions.set_personal(request.app.state.conn, queries.known(job_id), form["value"] == "1"):
            raise HTTPException(404)
        if form.get("to") == "personal":  # pressed in the Personal list: back to it
            return RedirectResponse("/personal", 303)
        return to_job(job_id, form)
