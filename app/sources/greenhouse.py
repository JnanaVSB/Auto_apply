"""Greenhouse public job boards (boards-api.greenhouse.io), with full descriptions."""

import html
import re
from typing import Any

from app.sources import (
    Job,
    Pay,
    TextOnly,
    cut_short,
    day_from_iso,
    html_to_text,
    parse_each,
    required_text,
    stated_pay,
    workplace,
)

BOARD_PAGE = "https://job-boards.greenhouse.io/{}"  # the board's public page, to check by hand
JOB_LINK = "https://job-boards.greenhouse.io/{}/jobs/{}"  # one standard link per job: board, then job id
PAY_SECTION = "content-pay-transparency"  # Greenhouse's own pay box in a job's text; it holds one or more "pay-input"
# "description" is never read, only tracked, so a title or range inside it is not taken
PAY_PARTS = ("description", "title", "pay-range")
MAX_PAY_LINE = 300
MIN_UNNAMED_YEARLY = 30_000  # from here up: a year's pay if the title names no period (USD only), never a month's
SIGNS = {"$": "USD CAD AUD NZD SGD HKD MXN", "£": "GBP", "€": "EUR", "¥": "JPY CNY", "₹": "INR"}
AMOUNT = rf"([{''.join(SIGNS)}]?) ?([1-9][0-9]{{0,2}}(?:,[0-9]{{3}})+(?:\.[0-9]{{2}})?|[1-9][0-9]*(?:\.[0-9]{{2}})?)"
PAY_RANGE = re.compile(rf"{AMOUNT} ?[—–-] ?{AMOUNT} ?([A-Z]{{3}})")
ALONE = r"(?<![\w-])(?<!\bbi )(?<!\bsemi )"  # "semi-annual" and "bi monthly" are other spans
HYPHENS = str.maketrans(dict.fromkeys("\u2010\u2011\u2012\u2013", "-"))  # look-alikes; an em dash separates
PERIODS = {
    period: re.compile(rf"{ALONE}(?:{words}|(?:per|an?)[ -](?:{unit}))\b|/ ?(?:{unit})\b", re.IGNORECASE)
    for period, words, unit in (
        ("year", "annual(?:ly|i[sz]ed)?|yearly|per annum", "year|yr"),
        ("month", "monthly", "month"),
        ("hour", "hourly", "hour|hr"),
    )
}
# Any span of time left once the period is taken out. A bare "MO" or "HR" is Missouri or human resources.
OTHER_SPAN = re.compile(
    r"year|annu|month|week|hour|fortnight|quarterl|mester|season|[0-9][ -]?(?:hr|mo)\b|/ ?mo\b"
    r"|\b(?:yrs?|mos|wks?|hrs|minutes?|days?|daily|nights?|nightly|overnight|shifts?|quarters?|terms?|contract"
    r"|summer|winter|spring|fall|autumn|half|once|one[ -]time|twice|per|each|every)\b",
    re.IGNORECASE,
)
OTHER_SUM = re.compile(
    r"bonus|commission|equit|stipend|target|incentive|variable|total|\bearning|\botes?\b|\b(?:stock|rsu|share)s?\b",
    re.IGNORECASE,
)
PAY_WORD = re.compile(r"\b(?:salar(?:y|ies)|(?:pay|compensation|base|wage)s?)\b", re.IGNORECASE)


def api_url(board: str) -> str:
    return f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs?content=true"


def parse(data: Any, board: str) -> tuple[list[Job], int]:
    """Turn one board's reply into jobs; also return how many broken entries were skipped."""
    return parse_each(data.get("jobs") if isinstance(data, dict) else None, lambda entry: _job(entry, board))


def reported_company(jobs: list[Job], board: str) -> str | None:
    """The company name the board itself reports, from its jobs; None when they give none (a job without one is
    stored under the board's own name, which the board did not report)."""
    return next((job.company for job in jobs if job.company != board), None)


def _job(entry: dict, board: str) -> Job:
    if not isinstance(entry["id"], int | str):
        raise ValueError("id is missing")
    offices = [office.get("location") for office in entry.get("offices") or [] if isinstance(office, dict)]
    metadata = [item.get("value") for item in entry.get("metadata") or [] if isinstance(item, dict)]
    location = (entry.get("location") or {}).get("name") or ""
    locations = [place.strip() for place in re.split(r"[|;]", location) if place.strip()]
    company = entry.get("company_name")
    content = html.unescape(entry.get("content") or "")  # sent HTML-escaped
    salary, pay = _stated_in_box(content)
    return Job(
        source=f"greenhouse:{board}",
        source_job_id=str(entry["id"]),
        company=company.strip() if isinstance(company, str) and company.strip() else board,
        title=required_text(entry, "title"),
        url=required_text(entry, "absolute_url"),
        locations=locations,
        place_checks=[(place, None) for place in [*locations, *offices] if isinstance(place, str) and place.strip()],
        remote=next(filter(None, map(workplace, metadata)), None),  # from the "Location Type" field
        description=html_to_text(content) or None,
        salary=salary,
        pay=pay,
        date_posted=day_from_iso(entry.get("first_published") or entry.get("updated_at")),
    )


class _PayBoxes(TextOnly):
    """The titles and ranges of each pay box, as plain text. A part that is never closed, or sits inside another part,
    is left out, so broken HTML loses a figure but never takes one from a neighbour."""

    def __init__(self) -> None:
        super().__init__()
        self.boxes: list[dict[str, list[str]]] = []
        self.open: list[list] = []  # [tag, depth] of the open section, its box and the box's part: never more than 3
        self.part = ""
        self.broken = False  # a section or box was still open when the next one began

    def handle_starttag(self, tag: str, attrs: list) -> None:
        super().handle_starttag(tag, attrs)
        for element in self.open:
            element[1] += element[0] == tag
        classes = (dict(attrs).get("class") or "").split()
        if PAY_SECTION in classes:
            self.broken |= bool(self.open)
            self.open = [[tag, 1]]
        elif "pay-input" in classes and self.open:
            self.broken |= len(self.open) > 1
            self.open[1:] = [[tag, 1]]
            self.boxes.append({part: [] for part in PAY_PARTS})
        elif len(self.open) == 2 and (part := next((name for name in PAY_PARTS if name in classes), None)):
            self.open.append([tag, 1])
            self.part = part
            self.parts.clear()

    def handle_endtag(self, tag: str) -> None:
        super().handle_endtag(tag)
        for level, element in enumerate(self.open):
            element[1] -= element[0] == tag
            if element[1] == 0:
                if level == 2:
                    seen = "".join(char for char in "".join(self.parts) if char.isprintable() or char.isspace())
                    self.boxes[-1][self.part].append(" ".join(seen.split()))
                self.broken |= len(self.open) > level + 1  # something inside what closes was left open
                del self.open[level:]
                break


def _stated_in_box(content: str) -> tuple[str | None, Pay | None]:
    """The pay line and figures from Greenhouse's own pay boxes; the text's sentences are never read."""
    if PAY_SECTION not in content:
        return None, None
    reader = _PayBoxes()
    reader.feed(content)
    reader.close()
    pairs = []
    for box in reader.boxes:
        titles, ranges = box["title"], box["pay-range"]
        title = titles[0] if len(titles) == len(ranges) == 1 else ""  # with two of either, which goes with which?
        pairs += [(title, amounts) for amounts in ranges or [""]]
    shown = [(title.rstrip(" :"), re.sub(" ?[—–] ?", "–", amounts)) for title, amounts in pairs
             if re.search("[0-9]", amounts)]  # fmt: skip
    line = "; ".join(dict.fromkeys(f"{title}: {amounts}" if title else amounts for title, amounts in shown))
    pays = {_figures(title, amounts) for title, amounts in pairs}
    whole = not (reader.broken or reader.open)  # a tag never closed: what belongs to which box is in doubt
    return cut_short(line, MAX_PAY_LINE, 40) or None, pays.pop() if whole and len(pays) == 1 else None


def _figures(title: str, amounts: str) -> Pay | None:
    """One box's pay; None on any doubt about its amounts, its currency, its period or what the sum is."""
    found = PAY_RANGE.fullmatch(amounts)
    if not found or OTHER_SUM.search(title):
        return None
    low_sign, low, high_sign, high, code = found.groups()
    if any(sign and code not in SIGNS[sign] for sign in (low_sign, high_sign)):
        return None
    low, high = float(low.replace(",", "")), float(high.replace(",", ""))
    named, rest = [], title.translate(HYPHENS)
    for period, words in PERIODS.items():
        rest, times = words.subn(" ", rest)
        named += [period] if times else []
    # a month's pay this high means "monthly" was part of a job's name, or the title is wrong
    if len(named) > 1 or OTHER_SPAN.search(rest) or (named == ["month"] and high >= MIN_UNNAMED_YEARLY):
        return None
    if not named and code == "USD" and min(low, high) >= MIN_UNNAMED_YEARLY and PAY_WORD.search(title):
        named = ["year"]
    return stated_pay(low, high, code, named[0] if named else None)
