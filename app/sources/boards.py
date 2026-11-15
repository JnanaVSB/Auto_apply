"""Every kind of company job board the app reads, each with its reader file in app/sources/.

The rest of the app takes its list of kinds from here; see docs/adding-a-board-type.md.
"""

from app.sources import Job, ashby, greenhouse, lever

BOARDS = {"greenhouse": greenhouse, "lever": lever, "ashby": ashby}


def reported_company(kind: str, jobs: list[Job], board: str) -> str | None:
    """The company name a board reports for itself; only Greenhouse boards report one."""
    return greenhouse.reported_company(jobs, board) if kind == "greenhouse" else None
