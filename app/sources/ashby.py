"""Ashby public job boards (api.ashbyhq.com), with full descriptions and pay."""

from typing import Any

from app.sources import Job, Pay, day_from_iso, html_to_text, parse_each, required_text, stated_pay, workplace

BOARD_PAGE = "https://jobs.ashbyhq.com/{}"  # the board's public page, to check by hand
JOB_LINK = "https://jobs.ashbyhq.com/{}/{}"  # one standard link per job: board, then job id
PERIODS = {"1 YEAR": "year", "1 MONTH": "month", "1 WEEK": "week", "1 DAY": "day", "1 HOUR": "hour"}


def api_url(board: str) -> str:
    return f"https://api.ashbyhq.com/posting-api/job-board/{board}?includeCompensation=true"


def parse(data: Any, board: str) -> tuple[list[Job], int]:
    """Turn one board's reply into jobs; also return how many broken entries were skipped."""
    return parse_each(data.get("jobs") if isinstance(data, dict) else None, lambda entry: _job(entry, board))


def _job(entry: dict, board: str) -> Job | None:
    if entry.get("isListed") is False:
        return None
    secondary = [item for item in entry.get("secondaryLocations") or [] if isinstance(item, dict)]
    places = [entry.get("location"), *(item.get("location") for item in secondary)]
    addresses = [entry.get("address"), *(item.get("address") for item in secondary)]
    countries = [((address or {}).get("postalAddress") or {}).get("addressCountry") for address in addresses]
    checks = [  # each location with its own address country, when it has one
        (place.strip(), country if isinstance(country, str) else None)
        for place, country in zip(places, countries, strict=True)
        if isinstance(place, str) and place.strip()
    ]
    pay = entry.get("compensation") or {}
    salary = pay.get("scrapeableCompensationSalarySummary") or pay.get("compensationTierSummary")
    return Job(
        source=f"ashby:{board}",
        source_job_id=required_text(entry, "id"),
        company=board,  # Ashby does not send the company name
        title=required_text(entry, "title"),
        url=required_text(entry, "jobUrl"),
        locations=[place for place, _ in checks],
        place_checks=checks,
        remote=workplace(entry.get("workplaceType")) or ("remote" if entry.get("isRemote") is True else None),
        level="intern" if entry.get("employmentType") == "Intern" else None,
        description=html_to_text(entry.get("descriptionHtml") or "") or None,
        salary=salary if isinstance(salary, str) else None,
        pay=_pay(pay.get("summaryComponents")),
        date_posted=day_from_iso(entry.get("publishedAt")),
    )


def _pay(parts: Any) -> Pay | None:
    """The one Salary part of the job's pay summary; none, or more than one, gives no figure."""
    if not isinstance(parts, list):
        return None
    salaries = [part for part in parts if isinstance(part, dict) and part.get("compensationType") == "Salary"]
    if len(salaries) != 1:
        return None
    part, interval = salaries[0], salaries[0].get("interval")
    period = PERIODS.get(interval) if isinstance(interval, str) else None
    return stated_pay(part.get("minValue"), part.get("maxValue"), part.get("currencyCode"), period)
