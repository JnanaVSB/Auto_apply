"""Settings' map: every part of Settings, in eight tabs by what you are doing there. The Settings page shows one tab at
a time and searches the whole map; each settings page shows its tab under a breadcrumb. Entries for the Settings page's
own sections keep their old anchors, so old links and bookmarks still land."""

from typing import NamedTuple
from urllib.parse import urlsplit

from fastapi import Request

from app.config import Config
from app.council import spending
from app.web import council_settings, queries, setup_flow

LANDING = "/settings"
# listed here, but with a place of their own in the left menu: they say nothing of Settings
OWN_MENU = {"/boards", "/usage", "/failed-tries"}


class Entry(NamedTuple):
    words: str
    address: str  # "/settings#roles" for a section of the Settings page, else a page's own address
    find: str = ""  # more words the search knows it by, also covering what a separate page holds
    line: str = ""  # what a page of its own holds, said on its link row
    laptop: str = ""  # what only the main laptop can do there, said beside it on the phone address

    @property
    def in_form(self) -> bool:
        """A section of the main form, which isn't there while the settings file can't be read (Look is its own)."""
        return self.address.startswith(LANDING + "#") and self.address != LANDING + "#look"


class Tab(NamedTuple):
    name: str
    slug: str  # /settings?tab=<slug>
    line: str
    entries: tuple[Entry, ...]

    @property
    def pages(self) -> list[Entry]:
        """The tab's pages of their own (not sections of the Settings page)."""
        return [entry for entry in self.entries if not entry.address.startswith(LANDING + "#")]


TABS = (
    Tab("General", "general", "How the dashboard looks in this browser, and about you.", (
        Entry("Look", "/settings#look",
              "colours theme light dark mode background picture wallpaper photo upload credit tile tint"),
        Entry("About you", "/welcome",
              "name e-mail phone address city availability locations work authorization visa salary questionnaire",
              "Your contact details and the answers job forms ask for."),
        Entry("Setup checklist", "/setup", "first time start resume latex jobs scoring extras",
              "The first-time steps, and what is left."),
    )),
    Tab("Job discovery", "job-discovery", "What to collect, and where from.", (
        Entry("Roles", "/settings#roles", "keywords simplify categories job titles"),
        Entry("Simplify lists", "/settings#lists", "github list address level intern new grad season"),
        Entry("Extra boards", "/settings#boards", "greenhouse lever ashby company board"),
        Entry("Phone-book lists", "/settings#phonebook", "github company boards address"),
        Entry("Job feeds", "/settings#feeds", "hacker news who is hiring remote ok usajobs government"),
        Entry("USAJobs key", "/settings/usajobs", "api key e-mail email government jobs save remove",
              "Your own free key for the USAJobs feed."),
        Entry("Boards", "/boards", "company boards search add stop reading waiting empty",
              "Every company board the dashboard knows."),
        Entry("Boards you stopped", "/settings#stopped", "read again stop reading blocked"),
    )),
    Tab("Scoring & AI", "scoring-ai", "Which jobs are worth your time.", (
        Entry("Scoring rules", "/settings#scoring",
              "automatic minutes per day ready threshold ai score meaning match extra skills o*net quick check"),
        Entry("AI model", "/settings#model", "ollama model name thinking working size context word-pieces"),
        Entry("Scoring model", "/settings/scoring-model",
              "cloud laptop openai anthropic groq own address api key thinking price paid test",
              "Which AI gives the score: this laptop or a cloud service."),
    )),
    Tab("Application writing", "application-writing", "Who writes your resume and letters.", (
        Entry("Writer settings", "/settings/writer",
              "model ollama anthropic openai own address thinking working size api keys spending limits budget daily "
              "monthly one-page resume cover letter test",
              "The model that writes your resume and cover letters."),
        Entry("Council settings", "/settings/council",
              "reviewers members instructions rounds discussion turns line-up preset automatic hours jobs a day",
              "The reviewers, their rounds and when they run."),
    )),
    Tab("Automation & applying", "automation", "What runs by itself, how forms are filled and what you track.", (
        Entry("Automatic collection and phone book", "/settings#automatic", "collect every hours days schedule"),
        Entry("Filling forms", "/settings#filling", "jobs filled per day pause minutes plugin limit apply"),
        Entry("Tracker", "/settings#tracker", "grey out stale cards days applied online assessment interview"),
    )),
    Tab("Integrations", "integrations", "Gmail, the browser plugin and your phone.", (
        Entry("Gmail", "/settings/gmail",
              "google client id client secret connect disconnect sync now period e-mail email inbox",
              "Connect your Gmail account.", "Connect it on the main laptop"),
        Entry("Gmail sync", "/settings#gmail", "first sync days back every minutes which e-mails sort read all emails"),
        Entry("Browser plugin", "/settings/plugin",
              "extension chrome add browser remove download pairing key recent fills",
              "Fills job forms in your browser."),
        Entry("Phone", "/settings/phone", "tailscale address mobile remote log out all devices",
              "Opens the dashboard on your phone.", "Change the address on the main laptop"),
    )),
    Tab("Usage & budget", "usage-budget", "What paid AI may cost, and what it has cost.", (
        Entry("Spending limits", "/settings/writer#limits", "budget money dollars daily monthly limit cap",
              "The most a day and a month of paid AI may cost."),
        Entry("Usage", "/usage", "spend cost calls tokens dollars today week month year history",
              "Calls, tokens and dollars over time."),
        Entry("Failed tries", "/failed-tries", "writer errors troubleshooting replies",
              "Writer tries that failed, with what came back."),
    )),
    Tab("Advanced", "advanced", "Gentleness with job sites, saved keys and your data.", (
        Entry("Politeness", "/settings#politeness", "requests per second rate speed job sites common crawl"),
        Entry("Saved keys", "/settings/saved-keys", "api keys keychain remove delete openai anthropic",
              "Every saved AI key, and what uses it."),
        Entry("Export", "/settings/export", "folder schedule every days export now backup files",
              "Copies your applications into a folder.", "Runs on the main laptop"),
        Entry("Data folder", "/settings#data", "where data is stored config.yaml path"),
    )),
)  # fmt: skip


def chosen(slug: str) -> str:
    """The tab an address asks for; General for none or one that isn't there."""
    return slug if any(tab.slug == slug for tab in TABS) else TABS[0].slug


def states(request: Request, config: Config | None) -> dict[str, str]:
    """A word or two beside some entries: on or off, counts, dollars spent and the limits, the line-up's name and where
    scoring runs (its host, as the Scoring section shows it); never anything else of yours, and no keychain or network.
    Without a readable settings file, only what doesn't need it."""
    conn = request.app.state.conn
    gmail = conn.execute("SELECT connected_on FROM gmail_sync").fetchone()
    browsers = conn.execute("SELECT count(*) FROM paired_browsers").fetchone()[0]
    boards = queries.board_counts(conn)
    found = {
        "/settings/phone": "On" if request.app.state.phone_host else "Off",
        "/settings/plugin": f"{browsers} browser{'' if browsers == 1 else 's'}" if browsers else "None added",
        "/settings/gmail": "Connected" if gmail and gmail[0] else "Not connected",
        "/setup": "Finished" if setup_flow.continue_at(conn) is None else "Not finished",
        "/boards": f"{boards['active'] + boards['discovered']:,} read",  # as the Boards page counts what is read
        "/usage": f"${spending.spent(conn, spending.today()).month:.2f} this month",
    }
    if config is not None:
        export, scorer, limits = config.export, config.ai.evaluator, config.spending
        days = export.every_days
        every = "Every day" if days == 1 else f"Every {days} days" if days else "On request" if export.folder else "Off"
        place = "This laptop" if scorer.service == "ollama" else urlsplit(scorer.address).hostname
        found |= {
            "/settings/writer": "Chosen" if config.ai.writer else "None chosen",
            "/settings/writer#limits": f"${limits.daily:g} a day, ${limits.monthly:g} a month",
            "/settings/council": council_settings.tier(config),
            "/settings/scoring-model": place,
            "/settings/export": every,
        }
    return found
