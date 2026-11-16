"""The Writer page (/settings/writer), kept apart from main.py: which model writes your resumes, its keys, a free
test, the spending limits and the one-page switch. With ?member=, the same picker chooses a council member's model
(app/web/council_settings.py). Keys go only into the keychain: never shown back, never in a file."""

import hashlib
import re
from collections.abc import Callable
from contextlib import suppress
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException

from app import llm
from app.config import OPENAI_HOST, AIRole, Config, ConfigError, load_config
from app.council import reviewers
from app.keychain import KeychainError, delete_secret, get_secret, set_secret
from app.llm import ollama, prices
from app.web import actions, security

PAGE = "/settings/writer"
ON_THE_LAPTOP = "Change your keys on the laptop."
ADDRESS_ON_THE_LAPTOP = "Change the address of a service that uses a key on the laptop."
KEYS = {"anthropic": "Anthropic", "openai": "OpenAI"}  # keychain name: shown name (your own address's: own_key_name)
KEY = re.compile(r"[\x21-\x7e]{1,500}")  # a key as services give them: visible characters, no spaces
NUMBER = re.compile(r"[0-9]{1,5}(\.[0-9]{1,6})?")  # a price or a limit; anything else is kept, so the check names it
WHOLE = re.compile(r"[0-9]{1,9}")
OPENAI_ADDRESS = f"https://{OPENAI_HOST}/v1"
OLLAMA = AIRole(model="any")  # only its address is used: to list the models Ollama on this computer has downloaded
SAVED = {"writer": "Writer saved.", "key": "Key saved.", "removed": "Key removed.", "limits": "Saved."}
SWAP = (
    "The Writer's local model or working size differs from the scorer's: Ollama will switch between them while "
    "scoring and writing, which can take a minute each time."
)
NOT_COUNTED = "Your own address has no price: its costs are not counted, so your spending limits can't protect you."


def add_routes(app: FastAPI, page: Callable[..., HTMLResponse]) -> None:
    @app.get(PAGE)
    async def writer_page(request: Request) -> Response:
        return await _view(request, page)

    @app.post(PAGE)
    async def choose_writer(request: Request) -> Response:
        form = request.state.form
        try:
            config = load_config()
        except ConfigError as error:
            return page(request, "writer_settings.html", file_problem=str(error))
        member = _member(request, config)
        role, problem = _role(form, _role_of(config, member), await run_in_threadpool(ollama.installed, OLLAMA))
        if not problem and request.state.remote and _moves_a_key(form, role, _role_of(config, member)):
            problem = ADDRESS_ON_THE_LAPTOP  # the key would go to a host it was not saved for: nothing is saved
        problem = problem or actions.update_settings(lambda old: old | {"ai": _with(old.get("ai") or {}, member, role)})
        if problem:
            return await _view(request, page, problem=problem, typed=form)
        request.app.state.preparer.resume()  # a paused service is tried again
        return RedirectResponse(f"{PAGE}?member={member}&saved=writer", 303)  # reloading never saves twice

    @app.post(f"{PAGE}/test")
    async def test_writer(request: Request) -> Response:
        try:
            config = load_config()
            role = _role_of(config, _member(request, config))
            result = (False, "Choose a model first.") if role is None else await run_in_threadpool(llm.check, role)
        except (ConfigError, KeychainError) as error:
            result = (False, str(error))
        return await _view(request, page, test=result)

    @app.post("/settings/keys/{name}")
    async def save_key(request: Request, name: str) -> Response:
        security.laptop_only(request, ON_THE_LAPTOP)  # before the form's key is read or the keychain touched
        if name not in (*KEYS, "own"):
            raise HTTPException(404)
        form, back, shown = request.state.form, "", f"'{name}'"
        remove = bool(form.get("remove"))
        if name == "own":  # the key of the member's saved own address, under that address's name only
            try:
                config = load_config()
            except ConfigError as error:
                return page(request, "writer_settings.html", file_problem=str(error))
            member = _member(request, config)
            role = _role_of(config, member)
            where = _where(role.address) if _own_key(role) else ""
            if not where or form.get("origin") != where:  # a page opened for another address, or before a change
                problem = "Not saved: the address changed since this page was opened; reload it, then save the key."
                return await _view(request, page, problem=problem)
            name, back, shown = role.key_name, f"member={member}&", f"the {key_label(role)}"
        if not remove and not KEY.fullmatch(form.get("key", "")):
            return await _view(request, page, problem="Not saved: paste the whole key, without spaces.")
        try:
            delete_secret(name) if remove else set_secret(name, form["key"])
        except KeychainError as error:  # your own address's key is named by its host, never by its coded name
            return await _view(request, page, problem=str(error).replace(f"'{name}'", shown))
        request.app.state.preparer.resume()  # a service paused for its key is tried again
        return RedirectResponse(f"{PAGE}?{back}saved={'removed' if remove else 'key'}", 303)

    @app.post("/settings/limits")
    async def save_limits(request: Request) -> Response:
        form = request.state.form
        spending = {name: number(form.get(name, "")) for name in ("daily", "monthly")}
        one_page = {"one_page": form.get("one_page") == "on"}
        problem = actions.update_settings(
            lambda old: old | {"spending": spending, "documents": dict(old.get("documents") or {}) | one_page}
        )
        if problem:
            return await _view(request, page, problem=problem, typed=form)
        return RedirectResponse(f"{PAGE}?saved=limits", 303)


def _member(request: Request, config: Config) -> str:
    """Which member the page chooses a model for: the Writer, a reviewer, or a member you added (else not found)."""
    member = request.query_params.get("member") or getattr(request.state, "form", {}).get("member") or "writer"
    if member not in ("writer", *config.ai.members):
        raise HTTPException(404)
    return member


def _moves_a_key(form: dict[str, str], role: dict, current: AIRole | None) -> bool:
    """Whether this save of your own address could send the own-address key somewhere it was not saved for: a key
    turned on where the saved role used none (the key may be one saved for another host), or any other scheme, host or
    port while a key is on now or was used before. Decided by the form's kind: no address (OpenAI's too) can be typed
    to receive it."""
    if form.get("kind") != "own":
        return False
    saved = current is not None and current.own
    used_before, on_now = bool(saved and current.key_name), bool(role.get("key_name"))
    same_host = saved and _origin(role["address"]) == _origin(current.address)
    return (on_now and not (used_before and same_host)) or (used_before and not same_host)


def _origin(address: str) -> tuple[str, str, int | None] | None:
    """Where an address sends its requests: scheme, host and port (the scheme's usual port when none is written);
    None when it can't be read. On the phone a key stays only where all three are the same."""
    try:
        parts = urlsplit(address)
        port = parts.port if parts.port is not None else {"https": 443, "http": 80}.get(parts.scheme)
    except ValueError:  # a broken address, or a port out of range
        return None
    return (parts.scheme, parts.hostname, port) if parts.hostname else None


def _where(address: str) -> str:
    """Where an address sends its requests, as one text such as https://example.org:443; empty when it can't be read."""
    origin = _origin(address)
    return "{}://{}:{}".format(*origin) if origin else ""


def own_key_name(address: str) -> str:
    """The keychain name of your own address's key: one per scheme, host and port, so a key is only ever sent where it
    was saved. An address that can't be read (a port out of range, say) is named by its whole text instead."""
    return "own-" + hashlib.sha256((_where(address) or address).encode()).hexdigest()[:16]


def _own_key(role: AIRole | None) -> bool:
    """Whether the role is your own address using the key saved for that address."""
    return bool(role and role.own and role.key_name == own_key_name(role.address))


def key_label(role: AIRole) -> str:
    """A role's key as messages name it: by its name, or by host for your own address's key (whose name is a code)."""
    return f"key for {urlsplit(role.address).hostname}" if _own_key(role) else f"key '{role.key_name}'"


def _role_of(config: Config, member: str) -> AIRole | None:
    return config.ai.writer if member == "writer" else config.ai.members[member]


def _with(ai: dict, member: str, role: dict) -> dict:
    """The settings file's ai section with one member's model replaced."""
    if member.startswith("x"):
        return ai | {"extra": [added | ({"role": role} if added["id"] == member else {}) for added in ai["extra"]]}
    return ai | {member: role}


def _role(form: dict[str, str], current: AIRole | None, installed: list[str]) -> tuple[dict, str | None]:
    """The Writer's settings from one of the page's four forms, and why they can't be saved (or None)."""
    kind, model, thinking = form.get("kind"), form.get("model", "").strip(), form.get("thinking", "off")
    if kind == "local":
        if model not in installed:
            return {}, f"Choose a model Ollama has downloaded (run `ollama pull <model>` first): {model or 'none'}."
        return {
            "service": "ollama",
            "model": model,
            "thinking": thinking,
            "context": _whole(form.get("context", "")),
        }, None
    if kind in ("anthropic", "openai"):
        if model not in prices.models(kind):
            return {}, "Choose one of the listed models."
        if kind == "anthropic":
            return {"service": "anthropic", "model": model, "key_name": "anthropic", "thinking": thinking}, None
        return {"service": "openai-compatible", "model": model, "address": OPENAI_ADDRESS, "key_name": "openai",
                "thinking": thinking}, None  # fmt: skip
    if kind != "own":
        return {}, "Choose one of the four kinds of model."
    address = form.get("address", "").strip().rstrip("/")
    role = {"service": "openai-compatible", "model": model, "address": address, "thinking": thinking}
    role |= {"key_name": own_key_name(address)} if form.get("needs_key") else {}
    role |= {name: number(form[name]) for name in ("price_input", "price_output") if form.get(name, "").strip()}
    confirmed = current is not None and current.own and current.address == address
    if not confirmed and not form.get("confirm"):
        try:
            host = urlsplit(address).hostname or "this address"
        except ValueError:  # a broken address such as https://[x
            host = "this address"
        return role, f"Tick the box to confirm that your entries (contact details hidden) and job ads go to {host}."
    return role, None


def number(text: str) -> float | str:
    text = text.strip()
    return float(text) if NUMBER.fullmatch(text) else text


def _whole(text: str) -> int | str:
    text = text.strip()
    return int(text) if WHOLE.fullmatch(text) else text


def _kind(role: AIRole) -> str:
    return {"ollama": "local", "anthropic": "anthropic"}.get(role.service) or ("own" if role.own else "openai")


def saved_keys(*names: str | None) -> dict[str, bool | None]:
    """Whether Anthropic's and OpenAI's keys, and the keys named, are saved; None when the keychain can't be read."""
    every = dict.fromkeys([*KEYS, *filter(None, names)])
    try:
        return {name: get_secret(name) is not None for name in every}
    except KeychainError:
        return dict.fromkeys(every)


def move_shared_key() -> None:
    """Run once as the dashboard starts: every role still on the key all own addresses used to share is given its own
    address's key name. When those roles all use one address, the shared key moves there and its old entry goes (a
    different key already saved there is never overwritten: the old entry then stays, unused); with several, none is
    guessed: each says "not saved" and the old entry stays, unused. Safe to stop at any point and to run again; a
    missing or broken settings file, or a keychain that can't be read, leaves it for the next start (meanwhile the
    shared key is refused when sending, in app/llm)."""
    try:
        ai = load_config().ai
    except (ConfigError, OSError, ValueError):  # ValueError: a settings file that isn't text
        return
    roles = {"writer": ai.writer, "evaluator": ai.evaluator, **ai.members}
    names = {member: own_key_name(role.address) for member, role in roles.items()
             if role and role.key_name == llm.SHARED_KEY}  # fmt: skip
    if not names:
        return  # nothing uses it: an old entry, if any, is left alone
    target, *others = set(names.values())  # others: several addresses, so none gets the shared key
    moved = False  # whether the shared key now sits under its one address's name: only then may its old entry go
    try:
        if not others and (key := get_secret(llm.SHARED_KEY)):
            if get_secret(target) is None:
                set_secret(target, key)
            moved = get_secret(target) == key
    except KeychainError:
        return

    def change(old: dict) -> dict:
        section = old["ai"]
        for member, name in names.items():
            section = _with(section, member, roles[member].model_dump(exclude_none=True) | {"key_name": name})
        return old | {"ai": section}

    if actions.update_settings(change) is None and moved:
        with suppress(KeychainError):  # if it stays, no role names it any more
            delete_secret(llm.SHARED_KEY)


def _values(writer: AIRole | None, evaluator: AIRole, typed: dict[str, str] | None) -> dict[str, dict[str, str]]:
    """What each of the four forms shows: the Writer in use, or what was just typed, else a sensible start."""
    values = {
        "local": {"model": evaluator.model, "thinking": "off", "context": str(evaluator.context)},
        "anthropic": {"model": "claude-opus-5-5", "thinking": "high"},
        "openai": {"model": "gpt-6.1-sol", "thinking": "high"},
        "own": {"address": "", "model": "", "thinking": "off", "needs_key": "", "price_input": "", "price_output": ""},
    }
    if writer:
        role = writer.model_dump(exclude_none=True)
        values[_kind(writer)] |= {name: str(role[name]) for name in values[_kind(writer)] if name in role}
        values["own"]["needs_key"] = "on" if writer.own and writer.key_name else ""
    if typed and (kind := typed.get("kind")) in values:
        values[kind] |= {name: typed.get(name, "") for name in values[kind]}
    return values


async def _view(
    request: Request, page: Callable[..., HTMLResponse], problem: str | None = None,
    typed: dict[str, str] | None = None, test: tuple[bool, str] | None = None,
) -> HTMLResponse:  # fmt: skip
    try:
        config = load_config()
    except ConfigError as error:
        return page(request, "writer_settings.html", file_problem=str(error))
    member = _member(request, config)
    writer, evaluator = _role_of(config, member), config.ai.evaluator
    keys = saved_keys(writer and writer.key_name)
    own_origin = _where(writer.address) if _own_key(writer) else ""
    key_rows = [(name, label, keys[name]) for name, label in KEYS.items()]  # each key form: name, label, saved
    key_rows += [("own", f"Key for {own_origin}", keys.get(writer.key_name))] if own_origin else []
    name = reviewers.name(member, config.ai.names) if member != "writer" else ""
    local_scorer = evaluator.service == "ollama"
    warnings = [
        SWAP if writer and writer.service == "ollama" and local_scorer
        and (writer.model, writer.context) != (evaluator.model, evaluator.context) else "",
        NOT_COUNTED if writer and writer.own and writer.price_input is None else "",
        f"No {key_label(writer)} is saved: add it in Keys below."
        if writer and writer.key_name and keys.get(writer.key_name) is False else "",
    ]  # fmt: skip
    return page(
        request, "writer_settings.html", writer=writer, kind=writer and _kind(writer), key_rows=key_rows,
        own_origin=own_origin, member=member, member_name=name, on_the_laptop=ON_THE_LAPTOP,
        values=_values(writer, evaluator, typed), installed=await run_in_threadpool(ollama.installed, OLLAMA),
        models={kind: prices.models(kind) for kind in ("anthropic", "openai")}, checked=prices.checked(),
        spending=config.spending, one_page=config.documents.one_page, warnings=[line for line in warnings if line],
        problem=problem, test=test, saved=SAVED.get(request.query_params.get("saved", "")),
        limits=typed if typed and "daily" in typed else None,
    )  # fmt: skip
