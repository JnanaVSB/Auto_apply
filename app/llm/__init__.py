"""The one AI connector: ask a model for a JSON answer of a given shape, through Ollama on this computer, an
OpenAI-compatible service or the Anthropic API, as one role's settings say. Keys come only from the keychain.

Errors name the cause and the fix; they never include a key, the texts sent or the answer (a failure keeps what came
back apart, in `reply`, for the Failed tries page). Every answer comes with
the tokens the service counted, so its cost can be worked out (app/llm/prices.py), even for a failed answer that was
charged.
"""

import hashlib
from collections.abc import Iterator
from contextlib import contextmanager
from typing import NamedTuple
from urllib.parse import urlsplit

import httpx

from app.config import DEFAULT_ADDRESSES, OPENAI_HOST, AIRole
from app.keychain import KeychainError, get_secret

TIMEOUT_SECONDS = 120  # per answer; the first answer of the day also loads the model (about 20 s)
CHECK_SECONDS = 10
MAX_WAIT_DIGITS = 6  # a Retry-After longer than this (over 11 days) is not a number of seconds we believe
SHARED_KEY = "own-address"  # the key all own addresses once shared: never sent now, as each address has its own
UNUSABLE = "The model's address in the settings can't be used: check it there."
# Anthropic's and OpenAI's keys by keychain name: the company's name, and the one address its key is ever sent to
COMPANIES = {"anthropic": ("Anthropic", DEFAULT_ADDRESSES["anthropic"]), "openai": ("OpenAI", f"https://{OPENAI_HOST}")}


class Usage(NamedTuple):
    input: int = 0  # tokens read at the normal price
    cached: int = 0  # tokens read from the service's cache, at its lower price
    output: int = 0  # tokens written, thinking included


class Reply(NamedTuple):
    text: str  # meant to be JSON of the requested shape
    usage: Usage


NOTHING = Usage()  # a request the service refused, or never answered


class LLMError(Exception):
    """One request failed; the next one may work. `usage` is what the service still charged for it."""

    def __init__(self, message: str, usage: Usage = NOTHING) -> None:
        super().__init__(message)
        self.usage = usage
        self.reply: str | None = None  # what the service sent back, if anything (any key in it shown as [KEY])


class Busy(LLMError):  # noqa: N818
    """The service is busy or failing for now (OpenAI's half-price "resource unavailable" too): not charged; the
    council waits and sends it again, never at full price."""


class Limited(Busy):  # noqa: N818
    """The service says too many requests (status 429): not charged. `wait` is the seconds it asked for
    (Retry-After), else None; scoring's queue decides between waiting and stopping for the day."""

    def __init__(self, message: str, wait: float | None = None) -> None:
        super().__init__(message)
        self.wait = wait


class Expired(LLMError):  # noqa: N818
    """Anthropic didn't answer a batch request in time (24 hours), or no longer has its batch: send it again."""


class StopScoring(LLMError):  # noqa: N818 (an instruction, not just an error)
    """Every request will fail until this is fixed: Ollama not running, model missing, out of memory, key refused."""


class TooLong(LLMError):  # noqa: N818
    """The texts are longer than the model can read at once."""


class TimedOut(LLMError):  # noqa: N818
    """The request was sent, but no whole answer came (none in time, or the connection broke): one failed try for this
    request only, which a paid service may still have charged."""


def ask(
    role: AIRole,
    system: str,
    user: str,
    schema: dict,
    *,
    retry: bool = False,
    transport: httpx.BaseTransport | None = None,
) -> str:
    """One request with the usual limits; returns only the model's answer (see call)."""
    return call(role, system, user, schema, retry=retry, transport=transport).text


def call(
    role: AIRole,
    system: str,
    user: str,
    schema: dict,
    *,
    retry: bool = False,
    answer_limit: int | None = None,
    timeout: int = TIMEOUT_SECONDS,
    half: bool = False,
    transport: httpx.BaseTransport | None = None,
) -> Reply:
    """One request; returns the model's answer and the tokens counted for it.

    `retry` asks a little less strictly: the first try is fully predictable, so asking the same way again would give
    the same answer. `answer_limit` is the answer's room in tokens (thinking gets its own room on top), else the
    service's usual one; `timeout` is in seconds. `half`: OpenAI's half price (Flex); Anthropic's is its batches."""
    with connected(role, timeout, transport) as (client, key):
        return _service(role).answer(client, role, key, system, user, schema, retry, answer_limit, half)


@contextmanager
def connected(
    role: AIRole, timeout: int = TIMEOUT_SECONDS, transport: httpx.BaseTransport | None = None
) -> Iterator[tuple[httpx.Client, str | None]]:
    """A connection to the role's service and its key (None: Ollama, or your own address without one). Whatever
    fails inside comes out as one of the errors above, naming the cause and the fix, never the key."""
    key = None if role.service == "ollama" or role.key_name is None else _key(role)
    came: list[httpx.Response] = []  # what the service sent back, read once the answer fails
    with httpx.Client(
        transport=transport, timeout=timeout, follow_redirects=False, trust_env=False,
        event_hooks={"response": [came.append]},
    ) as client:  # fmt: skip
        try:  # trust_env=False: no proxy settings or other surprises from the environment
            yield client, key
        except LLMError as error:
            if came:
                error.reply = came[-1].text.replace(key, "[KEY]") if key else came[-1].text
            raise
        except (httpx.ConnectError, httpx.ConnectTimeout):  # never sent, so never charged
            if role.service == "ollama":
                raise StopScoring("Ollama isn't running: start it with `ollama serve`.") from None
            raise StopScoring(
                f"Could not reach {urlsplit(role.address).hostname}: check your internet connection."
            ) from None
        except (httpx.InvalidURL, httpx.UnsupportedProtocol):  # never sent either
            raise StopScoring(UNUSABLE) from None
        except httpx.TimeoutException:
            raise TimedOut(f"no answer within {timeout} seconds") from None
        except httpx.HTTPError:  # sent, then the connection broke or the answer came garbled
            raise TimedOut("the connection broke before the whole answer came") from None


def check(role: AIRole, transport: httpx.BaseTransport | None = None) -> tuple[bool, str]:
    """Whether the role's model can be used, and one line saying so or giving the fix. Free: it only asks whether
    the model exists for your key, and sends nothing of yours."""
    if role.service == "ollama":
        from app.llm import ollama

        return ollama.status(role, transport)
    try:
        key = None if role.key_name is None else _key(role)
    except StopScoring as error:
        return False, str(error)
    with httpx.Client(transport=transport, timeout=CHECK_SECONDS, follow_redirects=False, trust_env=False) as client:
        try:
            return _service(role).check(client, role, key)
        except httpx.TransportError:  # time-outs too
            return False, f"Could not reach {urlsplit(role.address).hostname}: check the address and your connection."


def most_output(role: AIRole, answer_limit: int | None = None) -> int:
    """The most tokens a request can write (its answer and thinking), for reserving its largest possible cost."""
    return _service(role).most_output(role, answer_limit)


def _service(role: AIRole):
    from app.llm import anthropic, ollama, openai_compatible  # the services import the errors above

    return {"ollama": ollama, "openai-compatible": openai_compatible, "anthropic": anthropic}[role.service]


def tokens(data: object, *names: str) -> int:
    """A token count in a service's answer, e.g. tokens(data, "usage", "output_tokens"); 0 when it isn't there."""
    for name in names:
        data = data.get(name) if isinstance(data, dict) else None
    return data if type(data) is int and data > 0 else 0


def answer_data(reply: httpx.Response) -> dict:
    """A cloud service's answer as JSON; anything else is one failed try."""
    try:
        data = reply.json()
    except (ValueError, RecursionError):  # RecursionError: nested too deep to read
        data = None
    if not isinstance(data, dict):
        raise LLMError("the service did not answer as expected")
    return data


def origin(address: str) -> tuple[str, str, int | None] | None:
    """Where an address sends its requests: scheme, host and port (the scheme's usual port when none is written);
    None when it can't be read. A key saved for your own address stays only where all three are the same."""
    try:
        parts = urlsplit(address)
        port = parts.port if parts.port is not None else {"https": 443, "http": 80}.get(parts.scheme)
    except ValueError:  # a broken address, or a port out of range
        return None
    return (parts.scheme, parts.hostname, port) if parts.hostname else None


def where(address: str) -> str:
    """Where an address sends its requests, as one text such as https://example.org:443; empty when it can't be read."""
    found = origin(address)
    return "{}://{}:{}".format(*found) if found else ""


def own_key_name(address: str) -> str:
    """The keychain name of your own address's key: one per scheme, host and port, so a key is only ever sent where it
    was saved. An address that can't be read (a port out of range, say) is named by its whole text instead, and is
    never sent a key (see _key)."""
    return "own-" + hashlib.sha256((where(address) or address).encode()).hexdigest()[:16]


def scoring_key_name(address: str) -> str:
    """The Scoring page's name for your own address's key: one per scheme, host and port, as own_key_name, but an entry
    of its own, apart from the Writer page's key for the same address."""
    return "own-scoring-" + hashlib.sha256((where(address) or address).encode()).hexdigest()[:16]


def key_label(role: AIRole) -> str:
    """A role's key as messages name it: by host for your own address (its key's name is a code), else by its name."""
    return f"key for {urlsplit(role.address).hostname}" if role.own else f"key '{role.key_name}'"


def _key(role: AIRole) -> str:
    host, place = urlsplit(role.address).hostname or "", where(role.address)
    # Anthropic's or OpenAI's model gets only that company's key, at the company's own scheme, host and port (the path
    # may differ), refused before the keychain is read: a name or address typed into the settings file goes nowhere.
    if not role.own:
        name = "anthropic" if role.service == "anthropic" else "openai"
        company, address = COMPANIES[name]
        if role.key_name != name or place != where(address):
            given = (
                "this Ollama model a key, which Ollama never uses"
                if role.service == "ollama"
                else f"this {company} model another key or another address than {company}'s own"
            )
            raise StopScoring(
                f"The settings file gives {given}, so nothing is sent to {host}. Open Settings and choose this model "
                "again on its page."
            )
    if role.key_name == SHARED_KEY:  # refused before the keychain is read: even while still saved, it goes nowhere
        raise StopScoring(
            "The key saved before was shared by every own address, so it is no longer sent. Open Settings, save the "
            f"address for {host} again where you chose it (Writer or Scoring model), then its key."
        )
    if role.own and not place:  # an address that can't be read: its key's name, from its whole text, is no place's
        raise StopScoring(UNUSABLE)
    # Your own address gets only a key saved for its scheme, host and port (Writer or Scoring page), refused before
    # the keychain is read too: a name typed into the settings file could be another service's key.
    if role.own and role.key_name not in (own_key_name(role.address), scoring_key_name(role.address)):
        raise StopScoring(
            f"The settings file names a key that is not this address's own, so nothing is sent to {host}. If you "
            "just updated the app, start the dashboard once: it renames keys an older version saved. Otherwise open "
            "Settings, save this address again, then its key."
        )
    try:
        key = get_secret(role.key_name)
    except KeychainError as error:  # the same error, but your own address's key named by its host, never its code
        raise KeychainError(
            str(error).replace(f"'{role.key_name}'", f"the key for {host}") if role.own else error
        ) from None
    if not key and role.own:
        raise StopScoring(f"No key is saved for {host}: save it in Settings, where you chose this address.")
    if not key:
        raise StopScoring(f"No key is saved in the keychain under the name '{role.key_name}'.")
    return key


def limited(reply: httpx.Response, role: AIRole) -> Limited:
    """A 429's error, with the wait it asks for: whole seconds only, as the date form is rare and ignored."""
    wait = reply.headers.get("Retry-After", "")
    seconds = float(wait) if wait.isascii() and wait.isdigit() and len(wait) <= MAX_WAIT_DIGITS else None
    return Limited(f"{urlsplit(role.address).hostname} says too many requests for now (status 429)", seconds)


def refused(service: str, status: int, model: str) -> LLMError:
    """The error for a cloud service's refusal, by its status code."""
    if status in (401, 403):
        return StopScoring(f"{service} refused the key (status {status}): check the key saved in the keychain.")
    if status == 404:
        return StopScoring(f"{service} does not know the model '{model}': check the model name in the settings.")
    if status in (429, 529) or status >= 500:
        return Busy(f"{service} is busy or failing (status {status}); try again later.")
    return LLMError(f"{service} refused the request (status {status}).")
