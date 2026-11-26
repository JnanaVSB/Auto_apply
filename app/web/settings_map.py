"""Settings' map: every part of Settings, in groups by what you are doing there. The landing shows it as an index and
names the groups over the form's sections; each settings page shows its group under a breadcrumb. Entries for the main
form's sections keep their old anchors, so old links and bookmarks still land."""

from typing import NamedTuple
from urllib.parse import urlsplit

from fastapi import Request

from app.config import Config
from app.web import council_settings, queries, setup_flow

LANDING = "/settings"
OWN_MENU = {"/boards"}  # listed here, but with a place of its own in the left menu: it says nothing of Settings


class Entry(NamedTuple):
    words: str
    address: str  # "/settings#roles" for a section of the main form, else a page's own address
    laptop: str = ""  # what only the main laptop can do there, said beside it on the phone address

    @property
    def in_form(self) -> bool:
        """A section of the main form, which isn't there while the settings file can't be read (Look is its own)."""
        return self.address.startswith(LANDING + "#") and self.address != LANDING + "#look"


class Group(NamedTuple):
    name: str
    line: str
    entries: tuple[Entry, ...]

    @property
    def slug(self) -> str:
        """The group's part of an anchor: map-<slug> on its index pane, group-<slug> on its heading over the form."""
        return "-".join(self.name.lower().split())

    @property
    def in_form(self) -> bool:
        return any(entry.in_form for entry in self.entries)

    @property
    def pages(self) -> list[Entry]:
        """The group's pages of their own (not the main form's sections, nor Look)."""
        return [entry for entry in self.entries if not entry.address.startswith(LANDING + "#")]


GROUPS = (
    Group("Finding jobs", "What to collect, and where from.", (
        Entry("Roles", "/settings#roles"), Entry("Simplify lists", "/settings#lists"),
        Entry("Extra boards", "/settings#boards"), Entry("Phone-book lists", "/settings#phonebook"),
        Entry("Job feeds", "/settings#feeds"), Entry("USAJobs key", "/settings/usajobs"), Entry("Boards", "/boards"),
        Entry("Boards you stopped", "/settings#stopped"),
    )),
    Group("Scoring", "Which jobs are worth your time.", (
        Entry("Scoring rules", "/settings#scoring"), Entry("AI model", "/settings#model"),
        Entry("Scoring model", "/settings/scoring-model"),
    )),
    Group("Writing your application", "Who writes your resume and letters, and what it may spend.", (
        Entry("Writer settings", "/settings/writer"), Entry("Council settings", "/settings/council"),
    )),
    Group("Applying", "The plugin that fills job forms, and how many a day.", (
        Entry("Filling forms", "/settings#filling"), Entry("Browser plugin", "/settings/plugin"),
    )),
    Group("Tracking and e-mail", "Your applications after you send them.", (
        Entry("Tracker", "/settings#tracker"), Entry("Gmail sync", "/settings#gmail"),
        Entry("Gmail", "/settings/gmail", "Connect it on the main laptop"),
    )),
    Group("Running on its own", "When it collects, and how gently.", (
        Entry("Automatic collection and phone book", "/settings#automatic"),
        Entry("Politeness", "/settings#politeness"),
    )),
    Group("Devices", "Your phone and your other computers.", (
        Entry("Phone", "/settings/phone", "Change the address on the main laptop"),
    )),
    Group("You and your data", "About you, saved keys, export and the first-time checklist.", (
        Entry("About you", "/welcome"), Entry("Setup checklist", "/setup"), Entry("Saved keys", "/settings/saved-keys"),
        Entry("Export", "/settings/export", "Runs on the main laptop"), Entry("Data folder", "/settings#data"),
    )),
    Group("This browser", "Colours, picture and tile tint, for this browser only.", (Entry("Look", "/settings#look"),)),
)  # fmt: skip


def states(request: Request, config: Config | None) -> dict[str, str]:
    """A word or two beside some entries: on or off, counts, the line-up's name and where scoring runs (its host, as
    the Scoring section shows it); never anything else of yours, and no keychain or network. Without a readable
    settings file, only what doesn't need it."""
    conn = request.app.state.conn
    gmail = conn.execute("SELECT connected_on FROM gmail_sync").fetchone()
    browsers = conn.execute("SELECT count(*) FROM paired_browsers").fetchone()[0]
    stopped, boards = len(queries.stopped_boards(conn)), queries.board_counts(conn)
    found = {
        "/settings/phone": "On" if request.app.state.phone_host else "Off",
        "/settings/plugin": f"{browsers} browser{'' if browsers == 1 else 's'}" if browsers else "None added",
        "/settings/gmail": "Connected" if gmail and gmail[0] else "Not connected",
        "/setup": "Finished" if setup_flow.continue_at(conn) is None else "Not finished",
        "/boards": f"{boards['active'] + boards['discovered']:,} read",  # as the Boards page counts what is read
        "/settings#stopped": f"{stopped} stopped" if stopped else "None",
    }
    if config is not None:
        export, scorer = config.export, config.ai.evaluator
        days = export.every_days
        every = "Every day" if days == 1 else f"Every {days} days" if days else "On request" if export.folder else "Off"
        place = "This laptop" if scorer.service == "ollama" else urlsplit(scorer.address).hostname
        found |= {
            "/settings/writer": "Chosen" if config.ai.writer else "None chosen",
            "/settings/council": council_settings.tier(config),
            "/settings/scoring-model": place,
            "/settings/export": every,
        }
    return found
