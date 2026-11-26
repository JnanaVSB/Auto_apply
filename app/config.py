"""Load and validate the user's private settings from data/config.yaml."""

import ipaddress
import re
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

import yaml
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from app.sources import BOARD_NAME
from app.sources.boards import BOARDS
from app.sources.feeds import FEEDS

PROJECT_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = PROJECT_DIR / "data" / "config.yaml"
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
DEFAULT_ADDRESSES = {"ollama": "http://127.0.0.1:11434", "anthropic": "https://api.anthropic.com"}
OPENAI_HOST = "api.openai.com"  # OpenAI's own address; any other openai-compatible address is your own
# Your own address may use plain http only on these private networks, written as numbers: a name could quietly start
# pointing elsewhere. This computer, home and office networks, Tailscale, and IPv6 private networks.
PRIVATE_NETWORKS = tuple(
    ipaddress.ip_network(network)
    for network in (
        "127.0.0.0/8",
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "100.64.0.0/10",
        "::1/128",
        "fc00::/7",
    )
)
Price = Annotated[float, Field(ge=0, le=1000)]  # dollars per 1M tokens
Time = Annotated[str, Field(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")]  # 24-hour clock, e.g. 22:00
REVIEWERS = ("truth", "hiring", "editor", "ats", "domain")  # the council's five permanent members, besides the Writer
PHONE_ADDRESS = re.compile(r"https://(?:[a-z0-9-]+\.){2,}ts\.net(?::[1-9][0-9]{0,4})?")
MOST_PLACES = 50  # places kept for each page in saved_keys; app/web/key_list.py keeps the newest
PLACE = re.compile(r"https?://[^\s/?#@]{1,253}:[0-9]{1,5}")  # where a key was saved, as app/llm's where() writes it


class ConfigError(Exception):
    """Settings are missing or invalid. Messages name the setting but never include its value."""


def _github_file(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname != "raw.githubusercontent.com" or parts.path.count("/") < 3:
        raise ValueError("must be an https://raw.githubusercontent.com/<owner>/<repo>/... address")
    return url


GitHubFile = Annotated[str, AfterValidator(_github_file)]  # a file in a public GitHub repository


def _phone_address(address: str | None) -> str:
    """Pasted from a browser's address bar, so capitals and one last / are cleaned; "" or a blank line is off. Anything
    but a Tailscale name is refused: the guard in app/web/main.py depends on Tailscale."""
    address = address or ""
    cleaned = address.lower().removesuffix("/")
    if address and (not PHONE_ADDRESS.fullmatch(cleaned) or cleaned.endswith(":443")):
        raise ValueError("must look like https://<laptop>.<tailnet>.ts.net, as docs/phone-setup.md shows")
    return cleaned


class SimplifyList(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    url: GitHubFile
    level: Literal["intern", "new grad"]


class RoleSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    simplify_categories: list[str] = []
    keywords: list[str] = []


class SourceSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    simplify_lists: list[SimplifyList] = []
    extra_boards: list[str] = []
    phonebook_lists: list[GitHubFile] = []  # other public GitHub job lists the phone book reads; you approve each
    hacker_news: Annotated[bool, Field(strict=True)] = True  # the phone book reads the boards HN's threads link to
    feeds: list[str] = ["remoteok"]  # read on each collection; one left out is switched off

    @field_validator("feeds")
    @classmethod
    def _known_feeds(cls, feeds: list[str]) -> list[str]:
        for name in feeds:
            if name not in FEEDS:
                raise ValueError(f"no feed called {name}; the feeds are {', '.join(FEEDS)}")
        return feeds

    @field_validator("extra_boards")
    @classmethod
    def _board_names(cls, boards: list[str]) -> list[str]:
        cleaned = [board.strip().lower() for board in boards]
        for board in cleaned:
            kind, _, name = board.partition(":")
            if kind not in BOARDS or not BOARD_NAME.fullmatch(name):
                *others, last = (f"{kind}:<name>" for kind in BOARDS)
                raise ValueError(f"each must look like {', '.join(others)} or {last}")
        return cleaned


class ScoringSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    # Stage A passes a job with one of your keywords in its title, or with both of these reached (0 to 1).
    meaning_threshold: Annotated[float, Field(ge=0, le=1)] = 0.5
    skills_threshold: Annotated[float, Field(ge=0, le=1)] = 0.15  # share of the job's skills your resume has
    extra_skills: list[str] = []  # tool names the O*NET skills list lacks, looked for in your resume and in job ads
    minutes_per_day: Annotated[int, Field(ge=1, le=1440, strict=True)] = 120  # automatic AI scoring time per day
    ready_threshold: Annotated[int, Field(ge=0, le=100, strict=True)] = 70  # AI score from which a job is ready
    automatic: bool = True  # while the dashboard is open, score whenever there is something to do
    cloud_ok: str = ""  # the one address you ticked the box for; set only by the Scoring model page


class AIRole(BaseModel):
    """One role's AI model (the Evaluator, the Writer, later the council). Never holds a key itself."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    service: Literal["ollama", "openai-compatible", "anthropic"] = "ollama"
    model: Annotated[str, Field(pattern=r"^@?[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}$")]  # @: Cloudflare's, as @cf/...
    address: str = ""  # Ollama and Anthropic have defaults; an OpenAI-compatible service needs its own
    key_name: Annotated[str, Field(pattern=r"^[a-z0-9_-]{1,64}$")] | None = None  # the key's name in the keychain
    thinking: Literal["off", "low", "medium", "high", "xhigh"] = "off"  # xhigh: Anthropic and OpenAI only
    context: Annotated[int, Field(ge=2048, le=262144, strict=True)] = 16384  # Ollama's working size, in word-pieces
    # Your own address's prices, if you know them; Anthropic and OpenAI use the price list shipped with the app
    price_input: Price | None = None
    price_output: Price | None = None

    @model_validator(mode="before")
    @classmethod
    def _default_address(cls, values: object) -> object:
        if isinstance(values, dict) and not values.get("address"):
            return values | {"address": DEFAULT_ADDRESSES.get(values.get("service", "ollama"), "")}
        return values

    @model_validator(mode="after")
    def _safe_address(self) -> "AIRole":
        parts = urlsplit(self.address)
        if self.service == "ollama":
            if self.thinking == "xhigh":
                raise ValueError('thinking "xhigh" is for Anthropic and OpenAI models only')
            if parts.scheme != "http" or parts.hostname not in LOCAL_HOSTS or parts.username or parts.password:
                raise ValueError(
                    "Ollama must run on this computer (address http://127.0.0.1:11434): it has no password, so it "
                    "must never be reachable from elsewhere"
                )
            return self
        plain = self.own and parts.scheme == "http" and _private(parts.hostname)
        if not (parts.scheme == "https" or plain) or not parts.hostname or parts.username or parts.password:
            raise ValueError(
                "a cloud service's address must start with https:// (your own address may use http:// on a private "
                "network, written as numbers, such as http://192.168.1.5:8000) and hold no name or password"
            )
        if self.key_name is None and not self.own:  # your own server may need no key
            raise ValueError("a cloud service needs key_name: the name its key is saved under in the keychain")
        if (self.price_input is None) != (self.price_output is None):
            raise ValueError("give both prices (price_input and price_output), or neither")
        if self.price_input is not None and not self.own:
            raise ValueError("prices can be given only for your own address: the app knows Anthropic's and OpenAI's")
        return self

    @property
    def own(self) -> bool:
        """Your own address: an OpenAI-compatible service other than OpenAI itself."""
        return self.service == "openai-compatible" and urlsplit(self.address).hostname != OPENAI_HOST


def _private(host: str | None) -> bool:
    try:
        address = ipaddress.ip_address(host or "")
    except ValueError:  # a name, not a number
        return False
    return any(address in network for network in PRIVATE_NETWORKS)


class CustomMember(BaseModel):
    """A council member you added, with its own instructions (data/skills/<id>.md) and model."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: Literal["x1", "x2", "x3"]
    name: Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9 &'/-]{0,39}$")]  # as pages and the council name it
    letters: bool = False  # also reviews cover letters
    role: AIRole


class AISettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    evaluator: AIRole = AIRole(model="gemma4:26b-a4b-it-q8_0")  # scores jobs (Stage B)
    writer: AIRole | None = None  # tailors resumes and writes cover letters; none until you choose one in Settings
    # The council's reviewers: none until you choose them in Settings; all five are needed
    truth: AIRole | None = None  # Truth checker
    hiring: AIRole | None = None  # Hiring manager
    editor: AIRole | None = None  # Writing editor
    ats: AIRole | None = None  # ATS screener
    domain: AIRole | None = None  # Domain expert
    extra: Annotated[list[CustomMember], Field(max_length=3)] = []  # members you added
    tier: Literal["laptop", "low", "recommended", "high"] | None = None  # the preset the members were filled from

    @field_validator("extra")
    @classmethod
    def _one_each(cls, extra: list[CustomMember]) -> list[CustomMember]:
        if len({member.id for member in extra}) != len(extra):
            raise ValueError("each added member needs its own id (x1, x2 or x3)")
        return extra

    @property
    def council_chosen(self) -> bool:
        """Whether the Writer and all five reviewers are chosen."""
        return self.writer is not None and all(getattr(self, member) for member in REVIEWERS)

    @property
    def members(self) -> dict[str, AIRole | None]:
        """The council's members by id, besides the Writer: the five reviewers, then the members you added."""
        return {member: getattr(self, member) for member in REVIEWERS} | {added.id: added.role for added in self.extra}

    @property
    def names(self) -> dict[str, str]:
        """The names of the members you added, by id."""
        return {added.id: added.name for added in self.extra}


class SpendingSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    daily: Annotated[float, Field(ge=1, le=500)] = 15  # dollars a day for paid AI calls
    monthly: Annotated[float, Field(ge=1, le=5000)] = 150  # dollars a month


class CouncilSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    rounds: Annotated[int, Field(ge=1, le=5, strict=True)] = 3  # the round limit
    turns: Annotated[int, Field(ge=0, le=3, strict=True)] = 1  # discussion turns per round; 0: each reviews alone
    automatic: bool = False  # start ready jobs by itself, within the council hours and the daily job cap
    start: Time = "22:00"  # council hours: automatic preparation starts new jobs only from start to end
    end: Time = "08:00"
    any_time: bool = False  # no council hours: new jobs start at any time
    daily_jobs: Annotated[int, Field(ge=1, le=200, strict=True)] = 20  # new jobs a day

    @model_validator(mode="after")
    def _some_hours(self) -> "CouncilSettings":
        if self.start == self.end and not self.any_time:
            raise ValueError("council hours need a start and an end that differ (or any_time: true)")
        return self


class DocumentSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    one_page: bool = True  # the resume must fit on one page; a longer PDF is marked "over one page"


class ExportSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    folder: str = ""  # full path; empty until you choose one. Only text here: the export checks it before each run
    every_days: Annotated[int, Field(ge=0, le=365, strict=True)] = 0  # dashboard schedule; 0 = off


def _places(places: list[str]) -> list[str]:
    if not all(PLACE.fullmatch(place) for place in places):
        raise ValueError("each must look like https://host:port, as the app writes it")
    return list(dict.fromkeys(places))


Places = Annotated[list[str], Field(max_length=MOST_PLACES), AfterValidator(_places)]


class SavedKeysSettings(BaseModel):
    """The places (scheme://host:port) a key for your own address was saved for, by the page that saved it, so
    Settings → Saved keys finds them again: never a key, never its name. Written by the app only."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    writer: Places = []  # Settings → Writer, for the Writer and the council
    scoring: Places = []  # Settings → Scoring model


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    data_dir: Path
    roles: RoleSettings = RoleSettings()  # optional, so older settings files still work for app.db
    sources: SourceSettings = SourceSettings()
    collect_every_hours: Annotated[int, Field(ge=0, le=168, strict=True)] = 0  # dashboard schedule; 0 = off
    phonebook_every_days: Annotated[int, Field(ge=0, le=365, strict=True)] = 30  # dashboard schedule; 0 = off
    tracker_stale_days: Annotated[int, Field(ge=1, le=365, strict=True)] = 21  # Tracker: days unchanged before greying
    gmail_lookback_days: Annotated[int, Field(ge=1, le=365, strict=True)] = 60  # Gmail: days the first sync reads
    gmail_every_minutes: Annotated[int, Field(ge=0, le=1440, strict=True)] = 30  # Gmail: sync while open; 0 = off
    gmail_read_all: Annotated[bool, Field(strict=True)] = False  # Gmail: sort every e-mail, not only job-signed ones
    requests_per_second: Annotated[int, Field(ge=1, le=5, strict=True)] = 1  # to each job site; 1 is polite
    # different jobs filled a day, on the laptop's calendar; 0 = no limit. A job filled again the same day is free
    fills_per_day: Annotated[int, Field(ge=0, le=50, strict=True)] = 10
    fill_pause_minutes: Annotated[int, Field(ge=0, le=60, strict=True)] = 2  # between two different jobs; 0 = off
    phone_address: Annotated[str | None, AfterValidator(_phone_address)] = ""  # the phone's way in; "" = off
    scoring: ScoringSettings = ScoringSettings()
    ai: AISettings = AISettings()
    documents: DocumentSettings = DocumentSettings()
    spending: SpendingSettings = SpendingSettings()
    council: CouncilSettings = CouncilSettings()
    export: ExportSettings = ExportSettings()
    saved_keys: SavedKeysSettings = SavedKeysSettings()

    @field_validator("gmail_every_minutes")
    @classmethod
    def _not_too_often(cls, minutes: int) -> int:
        if 1 <= minutes <= 4:
            raise ValueError("at least 5 minutes, or 0 for off")
        return minutes

    @model_validator(mode="after")
    def _automatic_needs_a_council(self) -> "Config":
        if self.council.automatic and not self.ai.council_chosen:
            raise ValueError("council.automatic needs the Writer and all five council members chosen first")
        return self


def load_config(path: Path | None = None) -> Config:
    path = path or CONFIG_PATH  # looked up when called, so every part of the app reads the same file
    if not path.is_file():
        raise ConfigError(
            "Settings file not found at data/config.yaml. Copy config.example.yaml to data/config.yaml and fill it in."
        )
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as error:
        mark = getattr(error, "problem_mark", None)
        where = f" (line {mark.line + 1})" if mark else ""
        raise ConfigError(f"data/config.yaml is not valid YAML{where}.") from None
    try:
        config = Config.model_validate(raw)
    except ValidationError as error:
        problems = "; ".join(f"{'.'.join(map(str, e['loc'])) or 'settings'}: {e['msg']}" for e in error.errors())
        raise ConfigError(f"Invalid settings in data/config.yaml: {problems}") from None
    data_dir = (PROJECT_DIR / config.data_dir.expanduser()).resolve()
    if PROJECT_DIR.is_relative_to(data_dir) or Path.home().resolve().is_relative_to(data_dir):
        raise ConfigError(
            "Invalid settings in data/config.yaml: data_dir must be a folder of its own (for example: data), "
            "not the project folder, your home folder, or a folder above them."
        )
    return config.model_copy(update={"data_dir": data_dir})
