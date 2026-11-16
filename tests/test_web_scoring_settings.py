"""Settings → Scoring model, on a temporary settings file and the fake keychain (never the real ones)."""

import hashlib
from html import unescape

import httpx
import pytest
import yaml
from helpers import csrf, log_in
from keyring.errors import KeyringLocked
from markupsafe import escape
from test_web_settings import ORIGINAL

from app import config, llm
from app.config import AISettings, load_config
from app.fetch import Fetcher
from app.keychain import SERVICE
from app.llm import prices
from app.scoring import stage_b
from app.web import actions, main, scoring_settings, writer_settings

FAKE_KEY = "fake-key-123"  # tests only
PAGE = scoring_settings.PAGE
OWN = {"address": "https://scoring.example.net/v1", "model": "my-model"}
HERE = "https://scoring.example.net:443"  # the place OWN sends to, as its key form names it
STALE = "Not saved: the address changed since this page was opened; reload it, then save the key."


@pytest.fixture
def settings_file(tmp_path, data_dir, monkeypatch):
    path = tmp_path / "config.yaml"
    path.write_text(ORIGINAL.format(data_dir=data_dir, list="https://raw.githubusercontent.com/a/b/c.json"), "utf-8")
    monkeypatch.setattr(config, "CONFIG_PATH", path)
    return path


@pytest.fixture
def client(client, settings_file):
    log_in(client)
    return client


def post(client, path, /, **fields):
    return client.post(path, data=fields | {"csrf_token": csrf(client)})


def scoring(settings_file):
    found = load_config(settings_file)
    return found.ai.evaluator, found.scoring.cloud_ok


def test_a_new_install_scores_on_this_computer_and_nothing_is_chosen_or_ticked(client):
    text = client.get(PAGE).text
    assert "on this computer (free; nothing leaves it)" in text
    assert 'name="address" type="url" maxlength="300" value=""' in text and 'name="confirm" value="on">' in text
    assert "Send my resume to this address to score jobs." in " ".join(text.split())  # never ticked for you
    assert 'href="/settings/scoring-model"' in client.get("/settings").text


def test_your_own_address_is_saved_with_the_tick_and_writes_the_ticked_address_too(client, settings_file):
    text = post(client, PAGE + "/own", **OWN).text
    assert "Not saved: tick the box to confirm that your resume (contact details hidden) and job ads go to" in text
    assert "scoring.example.net." in text and 'value="https://scoring.example.net/v1"' in text  # what was typed
    assert scoring(settings_file)[1] == ""
    text = post(client, PAGE + "/own", **OWN | {"address": "https://scoring.example.net/v1/"}, confirm="on").text
    role, ticked = scoring(settings_file)
    assert (role.service, role.model, role.address, role.key_name, role.thinking) == (
        "openai-compatible", "my-model", "https://scoring.example.net/v1", None, "off"
    )  # fmt: skip
    assert ticked == "https://scoring.example.net/v1" and "Saved: jobs are scored through your own address." in text
    assert 'name="confirm" value="on" checked' in text  # shown as ticked for the same address
    post(client, PAGE + "/own", **OWN | {"model": "other-model"})  # the same address: not asked again
    assert scoring(settings_file)[0].model == "other-model"
    post(client, PAGE + "/own", **OWN | {"address": "https://other.example.net/v1"})  # a new address asks again
    assert scoring(settings_file) == (role.model_copy(update={"model": "other-model"}), ticked)


@pytest.mark.parametrize(
    ("fields", "problem"),
    [
        ({"address": scoring_settings.PRESETS["cloudflare"][1], "model": "@cf/meta/llama-3.1-8b-instruct"},
         "put your own Cloudflare account id where the address says YOUR-ACCOUNT-ID"),
        (OWN | {"model": "OpenRouter/free"}, "the model OpenRouter/free lets OpenRouter choose the model"),
        (OWN | {"address": "http://scoring.example.net/v1"}, "must start with https://"),
        (OWN | {"price_input": "0.2"}, "give both prices"),
        (OWN | {"model": ""}, "ai.evaluator.model"),
    ],
)  # fmt: skip
def test_what_the_settings_refuse_is_not_saved_and_keeps_what_was_typed(client, settings_file, fields, problem):
    text = post(client, PAGE + "/own", **fields, confirm="on").text
    assert escape(problem) in text and scoring(settings_file) == (AISettings().evaluator, "")
    assert f'value="{escape(fields["address"])}"' in text


def test_a_cloudflare_model_name_and_prices_are_saved_and_read_back(client, settings_file):
    address = "https://api.cloudflare.com/client/v4/accounts/fake-account-0000/ai/v1"
    fields = {"model": "@cf/meta/llama-3.1-8b-instruct", "price_input": "0.2", "price_output": "0.6"}
    post(client, PAGE + "/own", address=address, **fields, needs_key="on", confirm="on")
    role, ticked = scoring(settings_file)
    assert (role.model, role.price_input, role.price_output, role.key_name, ticked) == (
        "@cf/meta/llama-3.1-8b-instruct", 0.2, 0.6, scoring_settings.key_name(address), address
    )  # fmt: skip
    written = settings_file.read_text(encoding="utf-8")
    assert "model: '@cf/meta/llama-3.1-8b-instruct'" in written  # quoted: "@" can't start a bare value
    assert yaml.safe_load(written)["ai"]["evaluator"]["model"] == "@cf/meta/llama-3.1-8b-instruct"
    text = client.get(PAGE).text
    assert 'value="0.2"' in text and 'name="needs_key" value="on" checked' in text and "fake-account-0000" in text


def test_a_preset_fills_in_only_the_address_and_none_is_chosen_by_default(client, settings_file):
    for name, (_, address) in scoring_settings.PRESETS.items():
        text = client.get(f"{PAGE}?preset={name}").text
        assert f'name="address" type="url" maxlength="300" value="{address}"' in text
        assert 'name="model" maxlength="100" value=""' in text and 'name="confirm" value="on">' in text
    assert 'value=""' in client.get(f"{PAGE}?preset=nothing-like-it").text
    assert scoring(settings_file) == (AISettings().evaluator, "")  # a preset saves nothing


def test_scoring_on_this_computer_goes_back_to_the_usual_model_and_forgets_the_tick(client, settings_file):
    post(client, PAGE + "/own", **OWN, confirm="on")
    text = post(client, PAGE + "/local").text
    assert scoring(settings_file) == (AISettings().evaluator, "")
    assert "Saved: jobs are scored on this computer." in text
    post(client, PAGE + "/own", **OWN)
    assert scoring(settings_file)[0].service == "ollama"  # the address must be ticked again


def test_a_save_lets_a_run_the_old_setting_stopped_start_again(client):
    client.app.state.scorer.failed_at = "a minute ago"
    post(client, PAGE + "/local")
    assert client.app.state.scorer.failed_at is None


def test_the_key_is_saved_only_in_the_keychain_for_its_place_and_never_shown(client, settings_file, fake_keychain):
    text = post(client, PAGE + "/key", key=FAKE_KEY).text
    assert "Not saved: save your own address first, then its key." in text
    assert FAKE_KEY not in fake_keychain.store.values()
    post(client, PAGE + "/own", **OWN, needs_key="on", confirm="on")
    name = scoring_settings.key_name(OWN["address"])
    assert scoring(settings_file)[0].key_name == name
    text = post(client, PAGE + "/key", key=FAKE_KEY, origin=HERE).text
    assert fake_keychain.store[(SERVICE, name)] == FAKE_KEY
    assert (SERVICE, writer_settings.own_key_name(OWN["address"])) not in fake_keychain.store  # the Writer's: another
    assert "Key saved." in text and FAKE_KEY not in text and FAKE_KEY not in settings_file.read_text(encoding="utf-8")
    assert "<span>saved</span>" in text and f"Key for {HERE}" in text and "Remove key" in text
    assert f'name="origin" value="{HERE}"' in text  # the place this key form was shown for
    for bad in ("", "has spaces in it", "x" * 501):
        assert "Not saved: paste the whole key" in post(client, PAGE + "/key", key=bad, origin=HERE).text
    assert "Key removed." in post(client, PAGE + "/key", remove="1", origin=HERE).text
    assert (SERVICE, name) not in fake_keychain.store
    assert client.post(PAGE + "/key", data={"key": FAKE_KEY}).status_code == 403  # no form token


def test_keychain_trouble_is_named_never_the_key(client, fake_keychain, monkeypatch):
    post(client, PAGE + "/own", **OWN, needs_key="on", confirm="on")

    def locked(*args):
        raise KeyringLocked(f"locked while handling {FAKE_KEY}")

    monkeypatch.setattr(fake_keychain, "get_password", locked)
    text = unescape(client.get(PAGE).text)
    assert text.count("the keychain can't be read") == 3 and FAKE_KEY not in text  # yours, OpenAI's, Anthropic's


def test_a_keychain_failing_on_a_key_save_names_the_host_never_the_coded_name(client, fake_keychain, monkeypatch):
    post(client, PAGE + "/own", **OWN, needs_key="on", confirm="on")
    for method, words in (("set_password", "save the key for scoring.example.net in"),
                          ("delete_password", "remove the key for scoring.example.net from")):  # fmt: skip
        monkeypatch.setattr(fake_keychain, method, lambda *args: (_ for _ in ()).throw(KeyringLocked("locked")))
        text = unescape(post(client, PAGE + "/key", key=FAKE_KEY, remove="1" if "delete" in method else "",
                             origin=HERE).text)  # fmt: skip
        assert f"Could not {words} the OS keychain (KeyringLocked)." in text
        assert scoring_settings.key_name(OWN["address"]) not in text and FAKE_KEY not in text


def test_openais_address_is_never_saved_as_your_own(client, settings_file):
    text = unescape(post(client, PAGE + "/own", address="https://api.openai.com/v1", model="gpt-6.1-sol",
                         needs_key="on", confirm="on").text)  # fmt: skip
    assert "Not saved: this is OpenAI's own address. For OpenAI, choose a model under OpenAI below." in text
    assert scoring(settings_file) == (AISettings().evaluator, "")


def test_a_key_saved_for_one_host_never_goes_to_another(client, settings_file, fake_keychain, monkeypatch):
    sent = []

    def service(request):
        sent.append((request.url.host, request.headers.get("authorization")))
        return httpx.Response(200, json={"data": [{"id": "fake-model"}]})

    fake, check = httpx.MockTransport(service), llm.check
    monkeypatch.setattr(scoring_settings.llm, "check", lambda role: check(role, fake))  # the real check, fake service
    groq, openrouter = scoring_settings.PRESETS["groq"][1], scoring_settings.PRESETS["openrouter"][1]
    post(client, PAGE + "/own", address=groq, model="fake-model", needs_key="on", confirm="on")
    post(client, PAGE + "/key", key=FAKE_KEY, origin="https://api.groq.com:443")
    text = post(client, PAGE + "/test").text
    assert "<span>saved</span>" in text and "Key for https://api.groq.com:443" in text
    post(client, PAGE + "/own", address=openrouter, model="fake-model", needs_key="on", confirm="on")
    text = post(client, PAGE + "/test").text
    assert "<span>not saved</span>" in text and "Key for https://openrouter.ai:443" in text
    assert "No key is saved for openrouter.ai" in text
    with pytest.raises(llm.StopScoring, match="No key is saved for openrouter.ai"):
        llm.call(scoring(settings_file)[0], "Score this job.", "A job.", {}, transport=fake)
    assert sent == [("api.groq.com", f"Bearer {FAKE_KEY}")]  # the Groq key went to Groq only: nothing to openrouter.ai


def test_a_key_is_saved_only_for_the_address_the_page_showed(client, fake_keychain):
    groq, openrouter = scoring_settings.PRESETS["groq"][1], scoring_settings.PRESETS["openrouter"][1]
    groq_slot = (SERVICE, scoring_settings.key_name(groq))
    openrouter_slot = (SERVICE, scoring_settings.key_name(openrouter))
    at_groq, at_openrouter, changed = "https://api.groq.com:443", "https://openrouter.ai:443", STALE
    post(client, PAGE + "/own", address=groq, model="fake-model", needs_key="on", confirm="on")
    post(client, PAGE + "/key", key=FAKE_KEY, origin=at_groq)
    first = "Save this address first (with its tick), then paste its key here."
    for text in (
        client.get(f"{PAGE}?preset=openrouter").text,  # a preset, or a refused save keeping what was typed
        post(client, PAGE + "/own", address=openrouter, model="fake-model", needs_key="on").text,
    ):
        assert first in text and 'name="key"' not in text
    assert changed in post(client, PAGE + "/key", key="fake-openrouter-222", origin=at_openrouter).text
    assert fake_keychain.store[groq_slot] == FAKE_KEY and openrouter_slot not in fake_keychain.store
    post(client, PAGE + "/own", address=openrouter, model="fake-model", needs_key="on", confirm="on")  # another tab
    assert changed in post(client, PAGE + "/key", key=FAKE_KEY, origin=at_groq).text  # an older tab: Groq's page
    assert openrouter_slot not in fake_keychain.store
    post(client, PAGE + "/key", key="fake-openrouter-222", origin=at_openrouter)  # the page as it is now
    assert changed in post(client, PAGE + "/key", remove="1", origin=at_groq).text
    assert fake_keychain.store[openrouter_slot] == "fake-openrouter-222"  # an older tab's Remove removes nothing
    assert "Key removed." in post(client, PAGE + "/key", remove="1", origin=at_openrouter).text
    assert openrouter_slot not in fake_keychain.store
    assert groq_slot not in fake_keychain.store  # removed when the address moved to another host


def test_a_key_form_shown_for_another_port_or_before_the_update_saves_nothing(client, fake_keychain):
    other_port = OWN | {"address": "https://scoring.example.net:8443/v1"}
    post(client, PAGE + "/own", **other_port, needs_key="on", confirm="on")
    for old_page in ({"origin": HERE}, {"host": "scoring.example.net"}, {}):  # the usual port; a page from before
        assert STALE in post(client, PAGE + "/key", key=FAKE_KEY, **old_page).text
    assert FAKE_KEY not in fake_keychain.store.values()


def test_the_test_button_checks_the_scoring_model(client, monkeypatch):
    checked = []
    monkeypatch.setattr(scoring_settings.llm, "check", lambda role: checked.append(role.model) or (True, "It works."))
    assert '<p class="result" role="status">It works.</p>' in post(client, PAGE + "/test").text
    post(client, PAGE + "/own", **OWN, confirm="on")
    post(client, PAGE + "/test")
    assert checked == [AISettings().evaluator.model, "my-model"]


def test_whatever_was_typed_is_shown_as_text(client):
    sneaky = '"><script>alert(1)</script>'
    text = post(client, PAGE + "/own", address=f"https://scoring.example.net/{sneaky}", model=sneaky).text
    assert "<script>alert(1)</script>" not in text and escape(sneaky) in text


@pytest.mark.parametrize(
    ("kind", "service", "address"),
    [
        ("openai", "openai-compatible", "https://api.openai.com/v1"),
        ("anthropic", "anthropic", "https://api.anthropic.com"),
    ],
)
def test_openai_and_anthropic_are_saved_with_the_tick_and_the_scoring_gate_agrees(
    client, settings_file, kind, service, address
):
    model, host = next(iter(prices.models(kind))), address.split("/")[2]
    text = post(client, PAGE + "/paid", kind=kind, model=model).text
    assert f"job ads go to {host}." in text and f'<option value="{model}" selected>' in text  # what was chosen
    assert scoring(settings_file) == (AISettings().evaluator, "")
    text = post(client, PAGE + "/paid", kind=kind, model=model, confirm="on").text
    role, ticked = scoring(settings_file)
    assert (role.service, role.model, role.address, role.key_name, role.thinking, ticked) == (
        service, model, address, kind, "off", address
    )  # fmt: skip
    assert f"Saved: jobs are scored through {scoring_settings.PAID[kind][0]}." in text
    assert f"<strong>{model}</strong> through <code>{host}</code>" in text
    assert f'<option value="{model}" selected>' in text
    assert text.count('<option value="">Choose a model</option>') == 1  # the other service's only
    stage_b.gate(role, load_config(settings_file).scoring)  # the page and the gate agree on the address


def test_the_same_service_is_not_asked_again_but_another_one_is(client, settings_file):
    first, second, *_ = prices.models("openai")
    post(client, PAGE + "/own", **OWN, confirm="on")
    post(client, PAGE + "/paid", kind="openai", model=first)  # from your own address: asked again
    assert scoring(settings_file)[0].model == "my-model"
    post(client, PAGE + "/paid", kind="openai", model=first, confirm="on")
    post(client, PAGE + "/paid", kind="openai", model=second)  # the same address: not asked again
    assert (scoring(settings_file)[0].model, scoring(settings_file)[1]) == (second, "https://api.openai.com/v1")
    text = post(client, PAGE + "/paid", kind="anthropic", model=next(iter(prices.models("anthropic")))).text
    assert "job ads go to api.anthropic.com." in text and scoring(settings_file)[0].model == second


@pytest.mark.parametrize(
    ("kind", "model"),
    [("openai", "gpt-made-up"), ("openai", next(iter(prices.models("anthropic")))), ("anthropic", ""),
     ("made-up", "gpt-made-up"), ("", next(iter(prices.models("openai")))), ("ollama", AISettings().evaluator.model)],
)  # fmt: skip
def test_only_a_listed_model_of_openai_or_anthropic_is_saved(client, settings_file, kind, model):
    text = post(client, PAGE + "/paid", kind=kind, model=model, confirm="on").text
    assert "Not saved: choose one of the listed models." in text
    assert scoring(settings_file) == (AISettings().evaluator, "")


def test_no_model_is_chosen_for_you_and_the_writers_keys_are_named_never_asked_for(client, fake_keychain):
    text = client.get(PAGE).text
    assert text.count('<option value="">Choose a model</option>') == 2 and " selected>" not in text
    link = 'no key saved yet: add it in <a href="/settings/writer">Settings → Writer</a>'
    assert " ".join(text.split()).count(link) == 2
    fake_keychain.store[(SERVICE, "openai")] = FAKE_KEY
    text = " ".join(client.get(PAGE).text.split())
    assert "OpenAI key: saved" in text and "Anthropic key: no key saved yet" in text and FAKE_KEY not in text
    assert text.count('name="key"') == 1  # only your own address's key box: one key per service, on the Writer page


MOVED = OWN | {"address": "https://moved.example.net/v1"}
OLD_NAME = scoring_settings.key_name(OWN["address"])
NEW_NAME = scoring_settings.key_name(MOVED["address"])


@pytest.fixture
def keyed(client, fake_keychain):
    """Your own address saved with a key, and a key for another host that must never be touched."""
    post(client, PAGE + "/own", **OWN, needs_key="on", confirm="on")
    post(client, PAGE + "/key", key=FAKE_KEY, origin=HERE)
    fake_keychain.store[(SERVICE, NEW_NAME)] = "fake-other-key"
    return fake_keychain


def test_moving_to_another_host_removes_only_the_old_hosts_key_and_says_so(client, keyed):
    text = post(client, PAGE + "/own", **MOVED, confirm="on").text
    assert "The key for the old address was removed from this computer." in text
    assert (SERVICE, OLD_NAME) not in keyed.store and keyed.store[(SERVICE, NEW_NAME)] == "fake-other-key"
    assert FAKE_KEY not in text and OLD_NAME not in text
    assert "old address" not in client.get(PAGE).text  # a plain reload says nothing more


@pytest.mark.parametrize(
    "change",
    [{"model": "other-model"}, {"address": "https://scoring.example.net/v2"},
     {"address": "https://scoring.example.net:443/v1"}, {"address": "HTTPS://Scoring.Example.net/v1"}],
)  # fmt: skip
def test_the_same_place_keeps_its_key_however_it_is_written(client, settings_file, keyed, change):
    text = post(client, PAGE + "/own", **OWN | change, needs_key="on", confirm="on").text
    assert keyed.store[(SERVICE, OLD_NAME)] == FAKE_KEY and "old address" not in text
    assert scoring(settings_file)[0].key_name == OLD_NAME and "<span>saved</span>" in text


@pytest.mark.parametrize(
    ("saved", "moved", "host"),
    [("https://scoring.example.net/v1", "https://scoring.example.net:8443/v1", "scoring.example.net"),
     ("https://192.168.1.5/v1", "http://192.168.1.5/v1", "192.168.1.5")],  # http: only on a private numeric address
)  # fmt: skip
def test_another_port_or_scheme_is_another_place_its_old_key_goes_and_nothing_is_sent(
    client, settings_file, fake_keychain, saved, moved, host
):
    post(client, PAGE + "/own", **OWN | {"address": saved}, needs_key="on", confirm="on")
    post(client, PAGE + "/key", key=FAKE_KEY, origin=llm.where(saved))
    assert fake_keychain.store[(SERVICE, scoring_settings.key_name(saved))] == FAKE_KEY
    text = post(client, PAGE + "/own", **OWN | {"address": moved}, needs_key="on", confirm="on").text
    role = scoring(settings_file)[0]
    assert (role.address, role.key_name) == (moved, scoring_settings.key_name(moved))
    assert "The key for the old address was removed from this computer." in text and "<span>not saved</span>" in text
    assert FAKE_KEY not in fake_keychain.store.values() and f"Key for {llm.where(moved)}" in text
    sent = []
    with pytest.raises(llm.StopScoring, match=f"^No key is saved for {host}: save it in Settings"):
        llm.call(role, "Score this job.", "A job.", {}, transport=httpx.MockTransport(sent.append))
    assert sent == []


def test_the_place_of_a_removed_key_leaves_the_saved_keys_list(client, settings_file, keyed):
    def places():
        return load_config(settings_file).saved_keys.scoring

    assert places() == [HERE]
    post(client, PAGE + "/own", **MOVED, needs_key="on", confirm="on")  # its old key goes, and its place with it
    assert places() == [] and keyed.store[(SERVICE, NEW_NAME)] == "fake-other-key"
    post(client, PAGE + "/key", key=FAKE_KEY, origin="https://moved.example.net:443")
    assert places() == ["https://moved.example.net:443"]
    post(client, PAGE + "/key", remove="1", origin="https://moved.example.net:443")
    assert places() == [] and (SERVICE, NEW_NAME) not in keyed.store


def test_a_refused_save_keeps_the_old_key(client, keyed):
    text = post(client, PAGE + "/own", **MOVED).text  # the tick is missing
    assert "Not saved" in text and keyed.store[(SERVICE, OLD_NAME)] == FAKE_KEY


def test_a_key_never_pasted_says_nothing_about_the_old_key(client, fake_keychain):
    post(client, PAGE + "/own", **OWN, needs_key="on", confirm="on")  # "needs a key", but none saved
    text = post(client, PAGE + "/own", **MOVED, confirm="on").text
    assert "Saved: jobs are scored through your own address." in text and "old address" not in text


def test_an_old_address_without_a_key_deletes_nothing(client, fake_keychain):
    post(client, PAGE + "/own", **OWN, confirm="on")
    fake_keychain.store[(SERVICE, OLD_NAME)] = FAKE_KEY  # not this save's business: it said no key
    post(client, PAGE + "/own", **MOVED, confirm="on")
    assert fake_keychain.store[(SERVICE, OLD_NAME)] == FAKE_KEY


def test_a_paid_service_is_never_the_old_key(client, keyed, monkeypatch):
    model = next(iter(prices.models("openai")))
    post(client, PAGE + "/paid", kind="openai", model=model, confirm="on")
    keyed.store[(SERVICE, "openai")] = "fake-writer-key"
    deleted = []
    monkeypatch.setattr(scoring_settings, "delete_secret", deleted.append)
    text = post(client, PAGE + "/own", **MOVED, confirm="on").text
    assert deleted == [] and keyed.store[(SERVICE, "openai")] == "fake-writer-key" and "old address" not in text


@pytest.mark.parametrize("trouble", ["read", "delete"])
def test_a_keychain_that_fails_leaves_the_save_and_says_the_key_stayed_without_naming_it(
    client, settings_file, keyed, monkeypatch, trouble
):
    def locked(*args):
        raise KeyringLocked(f"locked while handling {FAKE_KEY}")

    monkeypatch.setattr(keyed, "get_password" if trouble == "read" else "delete_password", locked)
    text = unescape(post(client, PAGE + "/own", **MOVED, confirm="on").text)
    assert "Saved: jobs are scored through your own address." in text
    assert "The key for the old address could not be removed and is still in this computer's keychain." in text
    assert "save the old address again, then save the new one." in text
    assert scoring(settings_file)[0].address == MOVED["address"]
    assert FAKE_KEY not in text and "scoring.example.net" not in text and OLD_NAME not in text
    assert load_config(settings_file).saved_keys.scoring == [HERE]  # the key stayed, so its place is still listed


def test_the_way_the_page_gives_to_remove_a_key_that_stayed_really_works(client, settings_file, keyed, monkeypatch):
    with monkeypatch.context() as broken:
        broken.setattr(keyed, "delete_password", lambda *args: (_ for _ in ()).throw(KeyringLocked("locked")))
        assert "still in this computer's keychain" in unescape(post(client, PAGE + "/own", **MOVED, confirm="on").text)
    assert keyed.store[(SERVICE, OLD_NAME)] == FAKE_KEY
    post(client, PAGE + "/own", **OWN, needs_key="on", confirm="on")  # the old address again
    text = post(client, PAGE + "/own", **MOVED, confirm="on").text  # then the new one
    assert (SERVICE, OLD_NAME) not in keyed.store and "was removed from this computer." in text


HOST_ONLY = "own-scoring-" + hashlib.sha256(b"scoring.example.net").hexdigest()[:16]  # the page's old name: host only
SCORER = {"service": "openai-compatible", "model": "my-model", "address": OWN["address"], "thinking": "off"}


def scoring_on(role):
    """The scoring model written straight into the settings file, as an older version of the app left it."""
    assert actions.update_settings(lambda old: old | {"ai": {"evaluator": role}}) is None


def test_the_old_host_key_moves_to_its_place_and_its_old_entry_goes(settings_file, fake_keychain):
    scoring_on(SCORER | {"key_name": HOST_ONLY})
    fake_keychain.store[(SERVICE, HOST_ONLY)] = FAKE_KEY
    sent = []
    fake = httpx.MockTransport(lambda request: sent.append(request) or httpx.Response(200, json={"data": []}))
    assert "start the dashboard once" in llm.check(scoring(settings_file)[0], fake)[1] and sent == []
    before = yaml.safe_load(settings_file.read_text(encoding="utf-8"))
    scoring_settings.move_host_key()
    before["ai"]["evaluator"]["key_name"] = OLD_NAME
    assert yaml.safe_load(settings_file.read_text(encoding="utf-8")) == before  # only the key's name changed
    assert fake_keychain.store[(SERVICE, OLD_NAME)] == FAKE_KEY and (SERVICE, HOST_ONLY) not in fake_keychain.store
    llm.check(scoring(settings_file)[0], fake)
    assert [(request.url.host, request.headers["authorization"]) for request in sent] == [
        ("scoring.example.net", f"Bearer {FAKE_KEY}")
    ]
    again = settings_file.read_bytes(), dict(fake_keychain.store)
    scoring_settings.move_host_key()
    assert (settings_file.read_bytes(), fake_keychain.store) == again  # running again changes nothing


def test_a_key_already_saved_under_the_new_name_is_never_overwritten(settings_file, fake_keychain):
    scoring_on(SCORER | {"key_name": HOST_ONLY})
    fake_keychain.store |= {(SERVICE, HOST_ONLY): FAKE_KEY, (SERVICE, OLD_NAME): "fake-key-saved-later"}
    scoring_settings.move_host_key()
    assert scoring(settings_file)[0].key_name == OLD_NAME
    assert fake_keychain.store[(SERVICE, OLD_NAME)] == "fake-key-saved-later"
    assert fake_keychain.store[(SERVICE, HOST_ONLY)] == FAKE_KEY  # not moved, so not deleted: kept, unused


def test_without_a_saved_key_only_the_name_changes(settings_file, fake_keychain):
    scoring_on(SCORER | {"key_name": HOST_ONLY})
    before = dict(fake_keychain.store)
    scoring_settings.move_host_key()
    assert scoring(settings_file)[0].key_name == OLD_NAME and fake_keychain.store == before


@pytest.mark.parametrize(
    "role",
    [
        None,  # on this computer
        {"service": "openai-compatible", "model": "gpt-6.1-sol", "address": "https://api.openai.com/v1",
         "key_name": "own-scoring-" + hashlib.sha256(b"api.openai.com").hexdigest()[:16]},  # OpenAI: not your own
        {"service": "anthropic", "model": "claude-sonnet-5-5", "key_name": "anthropic"},
        SCORER | {"key_name": OLD_NAME},  # already moved
        SCORER | {"key_name": "own-scoring"},  # the name from before keys had a host
        SCORER | {"key_name": "own-scoring-" + hashlib.sha256(b"moved.example.net").hexdigest()[:16]},  # another host's
        SCORER | {"key_name": writer_settings.own_key_name(OWN["address"])},  # the Writer page's
        SCORER,  # no key
    ],
)  # fmt: skip
def test_any_other_scoring_model_or_key_name_is_left_alone(settings_file, fake_keychain, role):
    if role:
        scoring_on(role)
    fake_keychain.store |= {(SERVICE, HOST_ONLY): FAKE_KEY, (SERVICE, "own-scoring"): FAKE_KEY}
    before = settings_file.read_bytes(), dict(fake_keychain.store)
    scoring_settings.move_host_key()
    assert (settings_file.read_bytes(), fake_keychain.store) == before


def test_a_missing_or_broken_settings_file_changes_nothing_and_never_stops_the_start(
    settings_file, fake_keychain, monkeypatch
):
    fake_keychain.store[(SERVICE, HOST_ONLY)] = FAKE_KEY
    for broken in (b"ai: [", b"\xff not text"):
        settings_file.write_bytes(broken)
        scoring_settings.move_host_key()
        assert settings_file.read_bytes() == broken
    missing = settings_file.with_name("missing.yaml")
    monkeypatch.setattr(config, "CONFIG_PATH", missing)
    scoring_settings.move_host_key()
    assert fake_keychain.store[(SERVICE, HOST_ONLY)] == FAKE_KEY and not missing.exists()


def test_an_unreadable_keychain_changes_nothing_until_the_next_start(settings_file, fake_keychain, monkeypatch):
    scoring_on(SCORER | {"key_name": HOST_ONLY})
    fake_keychain.store[(SERVICE, HOST_ONLY)] = FAKE_KEY
    before = settings_file.read_bytes(), dict(fake_keychain.store)
    with monkeypatch.context() as patch:
        patch.setattr(fake_keychain, "get_password", lambda *args: (_ for _ in ()).throw(KeyringLocked("locked")))
        scoring_settings.move_host_key()
    assert (settings_file.read_bytes(), fake_keychain.store) == before
    scoring_settings.move_host_key()
    assert scoring(settings_file)[0].key_name == OLD_NAME and fake_keychain.store[(SERVICE, OLD_NAME)] == FAKE_KEY


def test_a_move_stopped_after_the_copy_finishes_at_the_next_start(settings_file, fake_keychain, monkeypatch):
    scoring_on(SCORER | {"key_name": HOST_ONLY})
    fake_keychain.store[(SERVICE, HOST_ONLY)] = FAKE_KEY
    before = settings_file.read_bytes()
    with monkeypatch.context() as patch:
        patch.setattr(scoring_settings.actions, "update_settings", lambda change: "The settings could not be saved.")
        scoring_settings.move_host_key()
    assert settings_file.read_bytes() == before and fake_keychain.store[(SERVICE, HOST_ONLY)] == FAKE_KEY
    assert fake_keychain.store[(SERVICE, OLD_NAME)] == FAKE_KEY  # copied: the old entry stays until the rewrite
    scoring_settings.move_host_key()
    assert scoring(settings_file)[0].key_name == OLD_NAME and fake_keychain.store[(SERVICE, OLD_NAME)] == FAKE_KEY
    assert (SERVICE, HOST_ONLY) not in fake_keychain.store


def test_the_dashboard_moves_the_scoring_key_as_it_starts(settings_file, data_dir, fake_keychain):
    scoring_on(SCORER | {"key_name": HOST_ONLY})
    fake_keychain.store[(SERVICE, HOST_ONLY)] = FAKE_KEY
    main.create_app(data_dir, new_fetcher=lambda: Fetcher(httpx.MockTransport(lambda request: httpx.Response(404))))
    assert scoring(settings_file)[0].key_name == OLD_NAME and fake_keychain.store[(SERVICE, OLD_NAME)] == FAKE_KEY
    assert (SERVICE, HOST_ONLY) not in fake_keychain.store
