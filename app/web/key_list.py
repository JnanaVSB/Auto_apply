"""Settings → Saved keys (/settings/saved-keys), kept apart from main.py: the keys this computer's keychain holds for
your own addresses, one line each, with what uses them now, and a Remove button. A keychain can't be listed, so the
settings file keeps the places keys were saved for (scheme://host:port, never a key or its name), and the page looks
up those places, the places in use now and the three older names. The form names a line, never a keychain entry, and
only a name made here is ever removed: never the database's, Anthropic's, OpenAI's, Gmail's or USAJobs' key."""

import hashlib
from collections.abc import Callable
from contextlib import suppress

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException

from app import llm
from app.config import MOST_PLACES, PLACE, AIRole, AISettings, Config, ConfigError, load_config
from app.council import reviewers
from app.keychain import KeychainError, delete_secret, get_secret
from app.web import actions

PAGE = "/settings/saved-keys"
FIRST_SCORING_KEY = "own-scoring"  # the Scoring page's one key name before it was tied to a host: never sent now
KINDS = {"writer": llm.own_key_name, "scoring": llm.scoring_key_name}  # the kinds the settings file keeps places of
LABELS = {
    "writer": "Writer and council key for {}",
    "scoring": "Scoring key for {}",
    "scoring-host": "Scoring key, old style, for {} (any port)",
    "shared": "The old shared key (from before each address had its own key)",
    "scoring-first": "The first Scoring key (from before a key was tied to an address)",
}
USERS = {"writer": "the Writer", "evaluator": "the scoring model"}  # the council's members by their names
DONE = {"removed": "Key removed from this computer.", "gone": "Already removed: nothing was left to remove."}
LOCKED = "Not removed: the keychain can't be read. Unlock it (log out of the computer and back in), then try again."


def add_routes(app: FastAPI, page: Callable[..., HTMLResponse]) -> None:
    @app.get(PAGE)
    async def saved_keys_page(request: Request) -> Response:
        return await _view(request, page)

    @app.post(PAGE + "/remove")
    async def remove_key(request: Request) -> Response:
        form = request.state.form
        try:
            config = load_config()
        except ConfigError as error:
            return page(request, "saved_keys.html", file_problem=str(error))
        kind, place = form.get("kind", ""), form.get("place", "")
        name = _candidates(config).get((kind, place))
        if name is None:
            if kind in KINDS and PLACE.fullmatch(place):  # a second press: the place left the list with its key
                return RedirectResponse(f"{PAGE}?done=gone", 303)
            raise HTTPException(404)
        try:
            gone = get_secret(name) is None
            if not gone and (users := _users(config.ai, name)) and form.get("anyway") != "on":  # the settings now
                return await _view(request, page, f"Not removed: this key is in use by {users}. To remove it anyway, "
                                                  "tick the box on its line.")  # fmt: skip
            delete_secret(name)
        except KeychainError:  # its message would name the entry's coded name
            return await _view(request, page, LOCKED)
        if kind in KINDS and place in getattr(config.saved_keys, kind) and place not in _here(config.ai):
            _index(kind, lambda known: [found for found in known if found != place])  # if it stays: no key, no line
        return RedirectResponse(f"{PAGE}?done={'gone' if gone else 'removed'}", 303)


def remember(kind: str, *places: str) -> None:
    """Adds places to the settings file's list (kind: the page that saved their key, writer or scoring), writing it
    only when one is new. Places whose key is gone leave it then; if it is still full, the oldest go (the newest
    MOST_PLACES stay). Never fails a key save: a place not written now is added at a start while still in use."""
    try:
        known = getattr(load_config().saved_keys, kind)
        new = {place for place in places if PLACE.fullmatch(place)} - {*known}
    except (ConfigError, OSError, ValueError):  # ValueError: a settings file that isn't text
        return
    if not new:
        return
    try:
        gone = {place for place in known if get_secret(KINDS[kind](place)) is None}
    except KeychainError:  # which still hold a key can't be told: they all stay
        gone = set()
    _index(kind, lambda old: [*(place for place in old if place not in gone), *sorted(new)][-MOST_PLACES:])


def forget(kind: str, place: str) -> None:
    """Takes a place off the settings file's list once its key was removed, writing it only when the place was there."""
    with suppress(ConfigError, OSError, ValueError):
        if place in getattr(load_config().saved_keys, kind):
            _index(kind, lambda known: [found for found in known if found != place])


def remember_in_use() -> None:
    """Run once as the dashboard starts: the place of every role on your own address whose key is saved under that
    place's own name (either page's) goes on the list, so keys saved before it existed are found while still in use.
    Never stops the start: a settings file or keychain that can't be read leaves it for the next one."""
    try:
        roles = [role for role in _roles(load_config().ai).values() if role and role.own and role.key_name]
        found = {kind: [llm.where(role.address) for role in roles  # a name not its place's own is never read
                        if role.key_name == name(role.address) and get_secret(role.key_name) is not None]
                 for kind, name in KINDS.items()}  # fmt: skip
    except (ConfigError, OSError, ValueError, KeychainError):
        return
    for kind, places in found.items():
        remember(kind, *places)


def host_key_name(host: str) -> str:
    """The Scoring page's key name before keys were tied to scheme, host and port: by host only. Used only to move it,
    or to remove what is left of it."""
    return f"own-scoring-{hashlib.sha256(host.encode()).hexdigest()[:16]}"


def _candidates(config: Config) -> dict[tuple[str, str], str]:
    """Every line the page may show or remove, by (kind, place or host), with its keychain name: the places kept and
    those in use now, under each page's name, the old host-only Scoring name of their hosts, and the two old fixed
    names (the shared key and the first Scoring key)."""
    here = _here(config.ai)
    places = {kind: sorted({*getattr(config.saved_keys, kind), *here}) for kind in KINDS}
    found = {(kind, place): name(place) for kind, name in KINDS.items() for place in places[kind]}
    hosts = sorted({place.partition("://")[2].rpartition(":")[0] for place in places["scoring"]})
    old = {("shared", ""): llm.SHARED_KEY, ("scoring-first", ""): FIRST_SCORING_KEY}
    return found | {("scoring-host", host): host_key_name(host) for host in hosts} | old


def _roles(ai: AISettings) -> dict[str, AIRole | None]:
    return {"writer": ai.writer, "evaluator": ai.evaluator, **ai.members}


def _here(ai: AISettings) -> set[str]:
    """The places your own addresses send to now."""
    return {llm.where(role.address) for role in _roles(ai).values() if role and role.own} - {""}


def _users(ai: AISettings, name: str) -> str:
    """What uses the key saved under `name` now, in words ("the Writer and the Truth checker"); empty: nothing."""
    users = [USERS.get(member) or f"the {reviewers.name(member, ai.names)}"
             for member, role in _roles(ai).items() if role and role.key_name == name]  # fmt: skip
    return " and ".join(filter(None, [", ".join(users[:-1]), *users[-1:]]))


def _index(kind: str, change: Callable[[list[str]], list[str]]) -> None:
    """One kind's places in the settings file, changed; a write that fails is left: no key is ever lost by it."""

    def changed(old: dict) -> dict:
        saved = dict(old.get("saved_keys") or {})
        return old | {"saved_keys": saved | {kind: change(list(saved.get(kind) or []))}}

    actions.update_settings(changed)


async def _view(request: Request, page: Callable[..., HTMLResponse], problem: str | None = None) -> HTMLResponse:
    try:
        config = load_config()
    except ConfigError as error:
        return page(request, "saved_keys.html", file_problem=str(error))
    found = _candidates(config)
    try:  # beside the server's own thread: a keychain can be slow to answer
        saved = await run_in_threadpool(lambda: [line for line, name in found.items() if get_secret(name) is not None])
    except KeychainError:
        saved = None
    lines = None if saved is None else [
        (kind, place, LABELS[kind].format(place), _users(config.ai, found[kind, place])) for kind, place in saved
    ]  # fmt: skip
    done = DONE.get(request.query_params.get("done", ""))
    return page(request, "saved_keys.html", lines=lines, problem=problem, done=done)
