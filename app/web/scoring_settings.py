"""Settings → Scoring model (/settings/scoring-model), kept apart from main.py: which model gives jobs their AI score.
On this computer (Ollama, the default), or through OpenAI, Anthropic or your own address once you ticked the box for
exactly that address. OpenAI and Anthropic use the Writer page's key; your own address's key goes only into the
keychain, under a name tied to its scheme, host and port. A save writes the model and the ticked address together,
or nothing."""

from collections.abc import Callable
from contextlib import suppress
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from app import llm
from app.config import DEFAULT_ADDRESSES, OPENAI_HOST, AISettings, ConfigError, load_config
from app.keychain import KeychainError, delete_secret, get_secret, set_secret
from app.llm import prices
from app.llm import scoring_key_name as key_name
from app.scoring.stage_b import CHOOSES_FOR_YOU
from app.web import actions, key_list
from app.web.writer_settings import KEY, OPENAI_ADDRESS, number, saved_keys

PAGE = "/settings/scoring-model"
ACCOUNT_ID = "YOUR-ACCOUNT-ID"
PRESETS = {  # each fills in only the address; you make your own account and key
    "groq": ("Groq", "https://api.groq.com/openai/v1"),
    "cloudflare": ("Cloudflare", f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT_ID}/ai/v1"),
    "openrouter": ("OpenRouter", "https://openrouter.ai/api/v1"),
}
PAID = {  # (shown name, service, address); the key is the Writer page's, under the same name as here
    "openai": ("OpenAI", "openai-compatible", OPENAI_ADDRESS),
    "anthropic": ("Anthropic", "anthropic", DEFAULT_ADDRESSES["anthropic"]),
}
SAVED = {
    "local": "Saved: jobs are scored on this computer.",
    "own": "Saved: jobs are scored through your own address.",
    "openai": "Saved: jobs are scored through OpenAI.",
    "anthropic": "Saved: jobs are scored through Anthropic.",
    "key": "Key saved.",
    "removed": "Key removed.",
}
OLD_KEY = {  # what became of the key of the address you moved away from
    "removed": "The key for the old address was removed from this computer.",
    "failed": "The key for the old address could not be removed and is still in this computer's keychain. To remove "
    "it: save the old address again, then save the new one.",
}
OWN_FIELDS = ("address", "model", "needs_key", "price_input", "price_output")
UNTICKED = "Not saved: tick the box to confirm that your resume (contact details hidden) and job ads go to {}."


def add_routes(app: FastAPI, page: Callable[..., HTMLResponse]) -> None:
    @app.get(PAGE)
    async def scoring_page(request: Request) -> Response:
        return await _view(request, page)

    @app.post(f"{PAGE}/local")
    async def score_here(request: Request) -> Response:
        default = {"model": AISettings().evaluator.model}  # the local model's name is changed on main Settings
        return await _saved(request, page, default, "", "local")

    @app.post(f"{PAGE}/own")
    async def score_through_own_address(request: Request) -> Response:
        old, (role, problem) = _keyed_address(), _own(request.state.form)  # the old address, read before the save
        response = await _cloud(request, page, role, problem, "own")
        return _forget_old_key(old, role["address"], response)

    @app.post(f"{PAGE}/paid")
    async def score_through_openai_or_anthropic(request: Request) -> Response:
        return await _cloud(request, page, *_paid(request.state.form), request.state.form.get("kind", ""))

    @app.post(f"{PAGE}/test")
    async def test_scoring(request: Request) -> Response:
        try:
            result = await run_in_threadpool(llm.check, load_config().ai.evaluator)
        except (ConfigError, KeychainError) as error:
            result = (False, str(error))
        return await _view(request, page, test=result)

    @app.post(f"{PAGE}/key")
    async def save_key(request: Request) -> Response:
        form = request.state.form
        remove = bool(form.get("remove"))
        try:
            scorer = load_config().ai.evaluator
        except ConfigError as error:
            return page(request, "scoring_settings.html", file_problem=str(error))
        if not scorer.own:
            return await _view(request, page, problem="Not saved: save your own address first, then its key.")
        place = llm.where(scorer.address)
        if not place or form.get("origin") != place:  # a page opened for another address, or before a switch
            problem = "Not saved: the address changed since this page was opened; reload it, then save the key."
            return await _view(request, page, problem=problem)
        if not remove and not KEY.fullmatch(form.get("key", "")):
            return await _view(request, page, problem="Not saved: paste the whole key, without spaces.")
        name = key_name(scorer.address)
        try:
            delete_secret(name) if remove else set_secret(name, form["key"])
        except KeychainError as error:  # your own address's key is named by its host, never by its coded name
            problem = str(error).replace(f"'{name}'", f"the key for {_host(scorer.address)}")
            return await _view(request, page, problem=problem)
        (key_list.forget if remove else key_list.remember)("scoring", place)  # Saved keys lists it while it is saved
        return RedirectResponse(f"{PAGE}?saved={'removed' if remove else 'key'}", 303)


async def _saved(
    request: Request, page: Callable[..., HTMLResponse], role: dict, ticked: str, saved: str, problem: str | None = None
) -> Response:
    """The scoring model and the address you ticked for, written together; or nothing, and the form keeps what was
    typed."""

    def change(old: dict) -> dict:
        ai, scoring = dict(old.get("ai") or {}), dict(old.get("scoring") or {})
        return old | {"ai": ai | {"evaluator": role}, "scoring": scoring | {"cloud_ok": ticked}}

    if problem := problem or actions.update_settings(change):
        return await _view(request, page, problem=problem, typed=request.state.form)
    request.app.state.scorer.failed_at = None  # a run the old setting stopped may start again at once
    return RedirectResponse(f"{PAGE}?saved={saved}", 303)  # reloading never saves twice


async def _cloud(
    request: Request, page: Callable[..., HTMLResponse], role: dict, problem: str | None, saved: str
) -> Response:
    """A cloud scoring model: asked once per address (the tick), after the form's own problems, then written as _saved
    does."""
    try:
        cloud_ok = load_config().scoring.cloud_ok
    except ConfigError as error:
        return page(request, "scoring_settings.html", file_problem=str(error))
    if not problem and not request.state.form.get("confirm") and role["address"] != cloud_ok:
        problem = UNTICKED.format(_host(role["address"]) or "this address")
    return await _saved(request, page, role, role["address"], saved, problem)


def _own(form: dict[str, str]) -> tuple[dict, str | None]:
    """Your own address's scoring model from the form, and why it can't be saved (or None). The settings' own rules
    (https://, both prices or neither, a model name) are checked when it is saved."""
    address, model = form.get("address", "").strip().removesuffix("/"), form.get("model", "").strip()
    role = {"service": "openai-compatible", "model": model, "address": address, "thinking": "off"}
    role |= {"key_name": key_name(address)} if form.get("needs_key") else {}
    role |= {name: number(form[name]) for name in ("price_input", "price_output") if form.get(name, "").strip()}
    if _host(address) == OPENAI_HOST:  # OpenAI's model, with OpenAI's key: never your own address
        return role, "Not saved: this is OpenAI's own address. For OpenAI, choose a model under OpenAI below."
    if ACCOUNT_ID in address:
        return role, f"Not saved: put your own Cloudflare account id where the address says {ACCOUNT_ID}."
    if model.lower().startswith(CHOOSES_FOR_YOU):  # the scoring gate refuses it too
        return role, f"Not saved: the model {model} lets OpenRouter choose the model and who runs it: name one model."
    return role, None


def _paid(form: dict[str, str]) -> tuple[dict, str | None]:
    """OpenAI's or Anthropic's scoring model from the form (kind, model), with the Writer page's key, and why it can't
    be saved (or None). The address is written out, so the ticked one is exactly the one the scoring gate compares."""
    kind, model = form.get("kind", ""), form.get("model", "")
    _, service, address = PAID.get(kind, ("", "", ""))
    role = {"service": service, "model": model, "address": address, "key_name": kind, "thinking": "off"}
    if kind not in PAID or model not in prices.models(kind):
        return role, "Not saved: choose one of the listed models."
    return role, None


def _forget_old_key(old: str, new: str, response: Response) -> Response:
    """After your own address was saved: when the place it sends to really changed (another scheme, host or port) and
    a key was saved for the old one, that key goes from the keychain and the page says so. The save stands whatever
    happens."""
    if response.status_code != 303 or not old or llm.where(old) == llm.where(new):  # not saved, no old key, same place
        return response
    outcome = ""
    try:
        if get_secret(name := key_name(old)) is not None:  # a key never pasted needs no line
            delete_secret(name)  # only the old place's own key, once the new address is saved
            outcome = "&old_key=removed"
    except KeychainError:  # the page says so, never the key's name
        outcome = "&old_key=failed"
    else:  # no key there now: its place leaves Settings → Saved keys
        key_list.forget("scoring", llm.where(old))
    return RedirectResponse(f"{PAGE}?saved=own{outcome}", 303)


def _keyed_address() -> str:
    """The saved own address when its key is this page's own key for that address (never the Writer page's)."""
    try:
        scorer = load_config().ai.evaluator
    except ConfigError:
        return ""
    return scorer.address if scorer.own and scorer.key_name == key_name(scorer.address) else ""


def move_host_key() -> None:
    """Run once as the dashboard starts: a scoring model on your own address still using this page's old key name, tied
    to its host only, is given the name for its scheme, host and port, and its key moves there (a different key already
    saved there is never overwritten: the old entry then stays, unused). Safe to stop at any point and to run again; a
    missing or broken settings file, or a keychain that can't be read, leaves it for the next start (meanwhile the old
    name is refused when sending, in app/llm)."""
    try:
        scorer = load_config().ai.evaluator
    except (ConfigError, OSError, ValueError):  # ValueError: a settings file that isn't text
        return
    old = key_list.host_key_name(_host(scorer.address))
    if not scorer.own or scorer.key_name != old:
        return  # any other model or key name is left alone
    target, moved = key_name(scorer.address), False  # moved: the key now sits under target, so its old entry may go
    try:
        if key := get_secret(old):
            if get_secret(target) is None:
                set_secret(target, key)
            moved = get_secret(target) == key
    except KeychainError:
        return

    def change(settings: dict) -> dict:
        ai = settings["ai"]
        return settings | {"ai": ai | {"evaluator": ai["evaluator"] | {"key_name": target}}}

    if actions.update_settings(change) is None and moved:
        with suppress(KeychainError):  # if it stays, nothing names it any more
            delete_secret(old)


def _host(address: str) -> str:
    try:
        return urlsplit(address).hostname or ""
    except ValueError:  # a broken address, such as https://[x
        return ""


async def _view(
    request: Request, page: Callable[..., HTMLResponse], problem: str | None = None,
    typed: dict[str, str] | None = None, test: tuple[bool, str] | None = None,
) -> HTMLResponse:  # fmt: skip
    try:
        config = load_config()
    except ConfigError as error:
        return page(request, "scoring_settings.html", file_problem=str(error))
    scorer = config.ai.evaluator
    own = dict.fromkeys(OWN_FIELDS, "")
    if scorer.own:
        found = scorer.model_dump(exclude_none=True)
        own |= {name: str(found[name]) for name in OWN_FIELDS if name in found}
        own["needs_key"] = "on" if scorer.key_name else ""
    if preset := PRESETS.get(request.query_params.get("preset", "")):
        own["address"] = preset[1]
    keys = saved_keys()
    paid = {
        kind: {
            "label": label, "host": _host(address), "models": prices.models(kind), "key": keys[kind],
            "model": scorer.model if scorer.address == address else "", "ticked": address == config.scoring.cloud_ok,
        }
        for kind, (label, _, address) in PAID.items()
    }  # fmt: skip
    if typed and typed.get("kind") in paid:  # OpenAI's or Anthropic's form keeps the model chosen
        paid[typed["kind"]]["model"] = typed.get("model", "")
    elif typed:
        own |= {name: typed.get(name, "") for name in OWN_FIELDS}
    key_place = llm.where(scorer.address) if scorer.own else ""  # a key belongs to the saved address's place only
    try:
        key = bool(key_place) and get_secret(key_name(scorer.address)) is not None
    except KeychainError:
        key = None
    return page(
        request, "scoring_settings.html", scorer=scorer, host=_host(scorer.address), own=own,
        own_host=_host(own["address"]), ticked=bool(own["address"]) and own["address"] == config.scoring.cloud_ok,
        own_place=llm.where(own["address"]), presets=PRESETS, key=key, key_place=key_place, paid=paid, problem=problem,
        test=test, saved=SAVED.get(request.query_params.get("saved", "")),
        old_key=OLD_KEY.get(request.query_params.get("old_key", "")),
    )  # fmt: skip
