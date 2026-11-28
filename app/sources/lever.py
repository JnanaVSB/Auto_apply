"""Lever public job boards (api.lever.co), with full descriptions."""

import html
from typing import Any

from app.sources import Job, Pay, day_from_timestamp, html_to_text, parse_each, required_text, stated_pay, workplace

BOARD_PAGE = "https://jobs.lever.co/{}"  # the board's public page, to check by hand
JOB_LINK = "https://jobs.lever.co/{}/{}"  # one standard link per job: board, then job id
PERIODS = {  # Lever's own interval words; any other gives no figure
    "per-year-salary": "year", "per-month-salary": "month", "per-week-salary": "week", "per-day-wage": "day",
    "per-hour-wage": "hour",
}  # fmt: skip


def api_url(board: str) -> str:
    return f"https://api.lever.co/v0/postings/{board}?mode=json"


def parse(data: Any, board: str) -> tuple[list[Job], int]:
    """Turn one board's reply into jobs; also return how many broken entries were skipped."""
    return parse_each(data, lambda entry: _job(entry, board))


def _job(entry: dict, board: str) -> Job:
    categories = entry.get("categories") or {}
    places = categories.get("allLocations") or [categories.get("location")]
    locations = [place.strip() for place in places if isinstance(place, str) and place.strip()]
    commitment, main, country = categories.get("commitment"), categories.get("location"), entry.get("country")
    sections = [entry.get("description") or ""]
    for item in entry.get("lists") or []:  # e.g. "What you'll do", with its bullet points
        if isinstance(item, dict):
            sections.append(f"<h3>{html.escape(str(item.get('text') or ''))}</h3><ul>{item.get('content') or ''}</ul>")
    sections.append(entry.get("additional") or "")
    return Job(
        source=f"lever:{board}",
        source_job_id=required_text(entry, "id"),
        company=board,  # Lever does not send the company name
        title=required_text(entry, "text"),
        url=required_text(entry, "hostedUrl"),
        locations=locations,
        # Lever's country belongs to the main location only; the others are judged by their text
        place_checks=[(place, country if place == main and isinstance(country, str) else None) for place in locations],
        remote=workplace(entry.get("workplaceType")),
        level="intern" if isinstance(commitment, str) and "intern" in commitment.lower() else None,
        description=html_to_text("".join(sections)) or None,
        salary=_salary(entry.get("salaryRange")),
        pay=_pay(entry.get("salaryRange")),
        date_posted=day_from_timestamp(entry.get("createdAt")),
    )


def _salary(pay: Any) -> str | None:
    """e.g. "USD 150,000–200,000 per year"."""
    if not isinstance(pay, dict) or not all(isinstance(pay.get(end), int | float) for end in ("min", "max")):
        return None
    interval = str(pay.get("interval") or "").removesuffix("-salary").replace("-", " ")
    return f"{pay.get('currency') or ''} {pay['min']:,.0f}–{pay['max']:,.0f} {interval}".strip()


def _pay(pay: Any) -> Pay | None:
    if not isinstance(pay, dict):
        return None
    interval = pay.get("interval")
    period = PERIODS.get(interval) if isinstance(interval, str) else None
    return stated_pay(pay.get("min"), pay.get("max"), pay.get("currency"), period)
