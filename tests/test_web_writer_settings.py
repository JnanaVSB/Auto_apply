"""The Writer settings page, on a temporary settings file and the fake keychain (never the real ones)."""

import re

import httpx
import pytest
from helpers import csrf, log_in
from keyring.errors import KeyringLocked
from markupsafe import escape
from test_web_settings import ORIGINAL

from app import config, llm
from app.config import load_config
from app.fetch import Fetcher
from app.keychain import SERVICE
from app.web import actions, main, writer_settings

FAKE_KEY = "fake-key-123"  # tests only
DOWNLOADED = ["gemma4:26b-a4b-it-q8_0", "qwen3:14b"]
OWN = {"kind": "own", "address": "https://models.example.org/v1", "model": "my-model", "thinking": "off"}
OTHER = OWN | {"address": "https://other.example.org/v1"}
HERE, THERE = "https://models.example.org:443", "https://other.example.org:443"  # as their key forms name them
STALE = "Not saved: the address changed since this page was opened; reload it, then save the key."
SHARED = "own-address"  # the one key every own address used to share


@pytest.fixture
def settings_file(tmp_path, data_dir, monkeypatch):
    path = tmp_path / "config.yaml"
    path.write_text(ORIGINAL.format(data_dir=data_dir, list="https://raw.githubusercontent.com/a/b/c.json"), "utf-8")
    monkeypatch.setattr(config, "CONFIG_PATH", path)
    monkeypatch.setattr(writer_settings.ollama, "installed", lambda role: DOWNLOADED)
    return path


@pytest.fixture
def client(client, settings_file):
    log_in(client)
    return client


def post(client, path, /, **fields):
    return client.post(path, data=fields | {"csrf_token": csrf(client)})


def writer(settings_file):
    return load_config(settings_file).ai.writer


def test_a_new_install_has_no_writer_and_shows_the_four_kinds(client):
    text = client.get("/settings/writer").text
    assert "None chosen yet" in text and 'type="submit" disabled>Test' in text
    assert text.count('name="kind" value=') == 4
    assert "Claude Opus 5.5: $4 / $20" in text and "GPT-6.1 Sol: $2 / $10" in text and "checked 2026-10-30" in text
    assert "<option selected>gemma4:26b-a4b-it-q8_0</option>" in text  # the scorer's model first
    assert 'href="/settings/writer"' in client.get("/settings").text


def test_the_local_model_is_saved_and_a_different_one_warns_about_switching(client, settings_file):
    response = post(client, "/settings/writer", kind="local", model="gemma4:26b-a4b-it-q8_0", thinking="off",
                    context="16384")  # fmt: skip
    assert response.history and "Writer saved." in response.text and escape(writer_settings.SWAP) not in response.text
    role = writer(settings_file)
    assert (role.service, role.model, role.context) == ("ollama", "gemma4:26b-a4b-it-q8_0", 16384)
    for changes in ({"model": "qwen3:14b"}, {"context": "32768"}):
        fields = {"kind": "local", "model": "gemma4:26b-a4b-it-q8_0", "thinking": "off", "context": "16384"}
        assert escape(writer_settings.SWAP) in post(client, "/settings/writer", **fields | changes).text
    assert "keywords" in settings_file.read_text(encoding="utf-8")  # the rest of the file is kept


@pytest.mark.parametrize(
    ("fields", "problem"),
    [
        ({"kind": "local", "model": "llama9:70b", "context": "16384"}, "Choose a model Ollama has downloaded"),
        ({"kind": "local", "model": "qwen3:14b", "context": "99"}, "ai.writer.context"),
        ({"kind": "anthropic", "model": "claude-unknown-9"}, "Choose one of the listed models."),
        ({"kind": "openai", "model": "gpt-4"}, "Choose one of the listed models."),
        ({"kind": "cloud"}, "Choose one of the four kinds"),
        (
            OWN,
            "Tick the box to confirm that your entries (contact details hidden) and job ads go to models.example.org",
        ),
        (
            OWN | {"address": "http://8.8.8.8/v1", "confirm": "on"},
            escape("ai.writer: Value error, a cloud service's address"),
        ),
        (OWN | {"price_input": "0.5", "confirm": "on"}, "give both prices"),
        (OWN | {"price_input": "lots", "price_output": "1", "confirm": "on"}, "ai.writer.price_input"),
    ],
)
def test_a_writer_that_breaks_the_rules_is_not_saved(client, settings_file, fields, problem):
    before = settings_file.read_text(encoding="utf-8")
    text = post(client, "/settings/writer", **{"thinking": "off"} | fields).text
    assert problem in text and settings_file.read_text(encoding="utf-8") == before
    if fields.get("kind") == "own":
        assert f'value="{fields["address"]}"' in text  # what was typed stays on the page


def test_anthropic_and_openai_use_their_own_keys(client, settings_file):
    with settings_file.open("a", encoding="utf-8") as file:
        file.write("ai:\n  evaluator:\n    model: qwen3:14b\n")
    text = post(client, "/settings/writer", kind="anthropic", model="claude-sonnet-5-5", thinking="high").text
    role = writer(settings_file)
    assert (role.service, role.model, role.key_name, role.thinking) == ("anthropic", "claude-sonnet-5-5", "anthropic",
                                                                        "high")  # fmt: skip
    assert "No key &#39;anthropic&#39; is saved: add it in Keys below." in text
    assert "In use: <strong>Claude Sonnet 5.5</strong>" in text
    post(client, "/settings/writer", kind="openai", model="gpt-6.1-terra", thinking="off")
    role = writer(settings_file)
    assert (role.address, role.key_name, role.own) == ("https://api.openai.com/v1", "openai", False)
    assert load_config(settings_file).ai.evaluator.model == "qwen3:14b"  # the scorer's settings are kept


def test_openais_address_is_never_saved_as_your_own(client, settings_file):
    text = post(client, "/settings/writer", **OWN | {"address": "https://API.openai.com/v1"}, needs_key="on",
                confirm="on").text  # fmt: skip
    assert "Not saved: this is OpenAI&#39;s own address. For OpenAI, choose a model under OpenAI above." in text
    assert writer(settings_file) is None and not re.search(r"own-[0-9a-f]{16}", text)


def test_a_broken_own_address_is_asked_about_not_a_crash(client, settings_file):
    text = post(client, "/settings/writer", **OWN | {"address": "https://[x"}).text  # the tick is missing
    assert "Tick the box to confirm that your entries (contact details hidden) and job ads go to this address." in text


def test_your_own_address_is_confirmed_once_and_may_have_a_key_and_prices(client, settings_file):
    text = post(client, "/settings/writer", **OWN, confirm="on").text
    role = writer(settings_file)
    assert (role.address, role.key_name, role.price_input) == ("https://models.example.org/v1", None, None)
    assert escape(writer_settings.NOT_COUNTED) in text
    text = post(client, "/settings/writer", **OWN, needs_key="on", price_input="0.2", price_output="0.6").text
    role = writer(settings_file)  # the same address: no new confirmation needed
    assert (role.price_input, role.price_output) == (0.2, 0.6)
    assert role.key_name == writer_settings.own_key_name(OWN["address"])
    assert escape(writer_settings.NOT_COUNTED) not in text and 'name="needs_key" value="on" checked' in text
    changed = OWN | {"address": "http://192.168.1.5:8000/v1"}
    assert "Tick the box" in post(client, "/settings/writer", **changed).text
    post(client, "/settings/writer", **changed, confirm="on")
    assert writer(settings_file).address == "http://192.168.1.5:8000/v1"


def test_a_key_is_saved_only_in_the_keychain_and_never_shown(client, settings_file, fake_keychain):
    text = post(client, "/settings/keys/anthropic", key=FAKE_KEY).text
    assert fake_keychain.store[(SERVICE, "anthropic")] == FAKE_KEY
    assert "Key saved." in text and FAKE_KEY not in text and FAKE_KEY not in settings_file.read_text(encoding="utf-8")
    assert "Remove key" in text
    for bad in ("", "has spaces in it", "x" * 501, "tab\there"):
        assert "Not saved: paste the whole key" in post(client, "/settings/keys/openai", key=bad).text
    assert "Key removed." in post(client, "/settings/keys/anthropic", remove="1").text
    assert (SERVICE, "anthropic") not in fake_keychain.store
    assert post(client, "/settings/keys/db_key", key=FAKE_KEY).status_code == 404  # never the database's own key
    assert client.post("/settings/keys/openai", data={"key": FAKE_KEY}).status_code == 403  # no form token


def test_keychain_trouble_is_named_never_the_key(client, fake_keychain, monkeypatch):
    def locked(*args):
        raise KeyringLocked(f"locked while handling {FAKE_KEY}")

    monkeypatch.setattr(fake_keychain, "set_password", locked)
    text = post(client, "/settings/keys/openai", key=FAKE_KEY).text
    assert "Could not save &#39;openai&#39; in the OS keychain (KeyringLocked)" in text and FAKE_KEY not in text
    monkeypatch.setattr(fake_keychain, "get_password", locked)
    assert text.count("the keychain can&#39;t be read") == 0
    assert client.get("/settings/writer").text.count("the keychain can&#39;t be read") == 2  # Anthropic's, OpenAI's


def test_the_test_button_checks_the_chosen_writer(client, monkeypatch):
    assert "Choose a model first." in post(client, "/settings/writer/test").text
    post(client, "/settings/writer", kind="anthropic", model="claude-opus-5-5", thinking="high")
    checked = []
    monkeypatch.setattr(writer_settings.llm, "check", lambda role: checked.append(role.model) or (True, "It works."))
    assert '<p class="result" role="status">It works.</p>' in post(client, "/settings/writer/test").text
    assert checked == ["claude-opus-5-5"]


def test_the_limits_and_the_one_page_switch_are_saved_and_checked(client, settings_file):
    text = post(client, "/settings/limits", daily="5", monthly="80.5", one_page="off").text
    found = load_config(settings_file)
    assert "Saved." in text
    assert (found.spending.daily, found.spending.monthly, found.documents.one_page) == (5, 80.5, False)
    before = settings_file.read_text(encoding="utf-8")
    text = post(client, "/settings/limits", daily="900", monthly="80", one_page="on").text
    assert "spending.daily" in text and 'value="900"' in text and settings_file.read_text(encoding="utf-8") == before


@pytest.mark.parametrize(
    "other",
    ["https://other.example.org/v1", "https://models.example.org:8443/v1", "http://models.example.org/v1",
     "http://models.example.org:443/v1"],
)  # fmt: skip
def test_each_address_gets_a_key_name_of_its_own(other):
    assert writer_settings.own_key_name(other) != writer_settings.own_key_name(OWN["address"])


def test_the_same_address_gets_the_same_key_name_however_it_is_written():
    written = (OWN["address"], "https://models.example.org:443/v2", "HTTPS://Models.Example.org/v1/")
    names = {writer_settings.own_key_name(address) for address in written}
    assert len(names) == 1 and re.fullmatch(r"own-[0-9a-f]{16}", names.pop())  # as the settings' rule allows
    for broken in ("https://[x", "https://models.example.org:99999/v1", ""):  # refused when saved; never a crash
        assert re.fullmatch(r"own-[0-9a-f]{16}", writer_settings.own_key_name(broken))


def test_a_key_stays_with_its_address_and_a_new_address_starts_without_one(client, settings_file, fake_keychain):
    post(client, "/settings/writer", **OWN, needs_key="on", confirm="on")
    first = writer(settings_file).key_name
    text = client.get("/settings/writer").text
    assert "No key for models.example.org is saved: add it in Keys below." in text and "with its own key" in text
    assert f"Key for {HERE}" in text and f'name="origin" value="{HERE}"' in text and first not in text
    text = post(client, "/settings/keys/own", key=FAKE_KEY, origin=HERE).text
    assert fake_keychain.store[(SERVICE, first)] == FAKE_KEY and "Key saved." in text and "No key for" not in text
    assert FAKE_KEY not in text
    text = post(client, "/settings/writer", **OTHER, needs_key="on", confirm="on").text
    second = writer(settings_file).key_name
    assert second not in (first, None) and (SERVICE, second) not in fake_keychain.store
    assert "No key for other.example.org is saved" in text and fake_keychain.store[(SERVICE, first)] == FAKE_KEY
    sent = []
    with pytest.raises(llm.StopScoring, match="No key is saved for other.example.org"):
        llm.call(writer(settings_file), "rules", "texts", {}, transport=httpx.MockTransport(sent.append))
    assert sent == []  # nothing went to the new address, least of all the first address's key
    post(client, "/settings/writer", **OWN, needs_key="on", confirm="on")  # back to the first address: its key again
    assert writer(settings_file).key_name == first and "No key for" not in client.get("/settings/writer").text


def test_a_reviewer_at_another_address_never_gets_the_writers_key(client, settings_file):
    post(client, "/settings/writer", **OWN, needs_key="on", confirm="on")
    post(client, "/settings/writer", member="truth", **OTHER, needs_key="on", confirm="on")
    post(client, "/settings/keys/own", key=FAKE_KEY, origin=HERE)  # the Writer's
    sent = []

    def service(request):
        sent.append((request.url.host, request.headers.get("authorization")))
        return httpx.Response(200, json={"data": [{"id": "my-model"}]})

    ai, fake = load_config(settings_file).ai, httpx.MockTransport(service)
    llm.check(ai.writer, fake)
    with pytest.raises(llm.StopScoring, match="No key is saved for other.example.org"):
        llm.call(ai.truth, "rules", "texts", {}, transport=fake)
    assert sent == [("models.example.org", f"Bearer {FAKE_KEY}")]  # the Writer's key went to the Writer's address only


def test_the_key_form_saves_only_for_the_address_its_page_showed(client, settings_file, fake_keychain):
    assert STALE in post(client, "/settings/keys/own", key=FAKE_KEY, origin=HERE).text  # no own address yet
    post(client, "/settings/writer", **OWN, needs_key="on", confirm="on")
    post(client, "/settings/writer", member="truth", **OTHER, needs_key="on", confirm="on")
    before = dict(fake_keychain.store)
    for origin in (THERE, "https://models.example.org", ""):  # not what the Writer's page showed
        assert STALE in post(client, "/settings/keys/own", key=FAKE_KEY, origin=origin).text
    assert fake_keychain.store == before
    response = post(client, "/settings/keys/own", member="truth", key="fake-key-456", origin=THERE)
    assert "?member=truth&saved=key" in str(response.url) and "Model for the Truth checker" in response.text
    post(client, "/settings/keys/own", key=FAKE_KEY, origin=HERE)
    first, second = map(writer_settings.own_key_name, (OWN["address"], OTHER["address"]))
    assert (fake_keychain.store[(SERVICE, first)], fake_keychain.store[(SERVICE, second)]) == (FAKE_KEY, "fake-key-456")
    assert load_config(settings_file).saved_keys.writer == [THERE, HERE]
    assert "Key removed." in post(client, "/settings/keys/own", remove="1", origin=HERE).text
    assert (SERVICE, first) not in fake_keychain.store and fake_keychain.store[(SERVICE, second)] == "fake-key-456"
    assert load_config(settings_file).saved_keys.writer == [THERE]  # a removed key's place leaves Saved keys
    assert post(client, "/settings/keys/own-address", key=FAKE_KEY).status_code == 404  # the old shared name
    post(client, "/settings/writer", kind="anthropic", model="claude-opus-5-5", thinking="high")
    assert STALE in post(client, "/settings/keys/own", key=FAKE_KEY, origin=HERE).text  # no own address any more
    assert (SERVICE, first) not in fake_keychain.store


def test_keychain_trouble_names_your_own_address_by_its_host_never_its_coded_name(client, fake_keychain, monkeypatch):
    post(client, "/settings/writer", **OWN, needs_key="on", confirm="on")

    def locked(*args):
        raise KeyringLocked("locked")

    monkeypatch.setattr(fake_keychain, "set_password", locked)
    text = post(client, "/settings/keys/own", key=FAKE_KEY, origin=HERE).text
    assert "Could not save the key for models.example.org in the OS keychain (KeyringLocked)" in text
    assert writer_settings.own_key_name(OWN["address"]) not in text and FAKE_KEY not in text


def shared(**addresses):
    """Members on your own addresses (x1: one you added), all still on the key every own address used to share."""
    role = {"service": "openai-compatible", "model": "my-model", "key_name": SHARED}
    ai = {member: role | {"address": address} for member, address in addresses.items() if member != "x1"}
    if "x1" in addresses:
        ai["extra"] = [{"id": "x1", "name": "Recruiter", "role": role | {"address": addresses["x1"]}}]
    assert actions.update_settings(lambda old: old | {"ai": ai}) is None


def test_the_shared_key_moves_to_its_one_address_and_its_old_entry_goes(settings_file, fake_keychain):
    shared(writer="https://a.example/v1", truth="https://a.example:443/v2", x1="https://A.example/v3")
    fake_keychain.store[(SERVICE, SHARED)] = FAKE_KEY
    writer_settings.move_shared_key()
    ai, name = load_config(settings_file).ai, writer_settings.own_key_name("https://a.example/v1")
    assert ai.writer.key_name == ai.truth.key_name == ai.extra[0].role.key_name == name
    assert (ai.truth.address, ai.extra[0].name) == ("https://a.example:443/v2", "Recruiter")  # the rest is kept
    assert fake_keychain.store[(SERVICE, name)] == FAKE_KEY and (SERVICE, SHARED) not in fake_keychain.store
    before = settings_file.read_bytes(), dict(fake_keychain.store)
    writer_settings.move_shared_key()
    assert (settings_file.read_bytes(), fake_keychain.store) == before  # running again changes nothing


def test_with_several_addresses_the_shared_key_goes_to_none_of_them(settings_file, fake_keychain):
    shared(writer="https://a.example/v1", truth="https://a.example:8443/v1")
    fake_keychain.store[(SERVICE, SHARED)] = FAKE_KEY
    writer_settings.move_shared_key()
    ai = load_config(settings_file).ai
    assert (ai.writer.key_name, ai.truth.key_name) == tuple(
        map(writer_settings.own_key_name, ("https://a.example/v1", "https://a.example:8443/v1"))
    )
    assert [name for (_, name), key in fake_keychain.store.items() if key == FAKE_KEY] == [SHARED]  # kept, unused


def test_a_key_already_saved_for_the_address_is_never_overwritten(settings_file, fake_keychain):
    shared(writer="https://a.example/v1")
    name = writer_settings.own_key_name("https://a.example/v1")
    fake_keychain.store |= {(SERVICE, SHARED): FAKE_KEY, (SERVICE, name): "fake-key-saved-later"}
    writer_settings.move_shared_key()
    assert writer(settings_file).key_name == name and fake_keychain.store[(SERVICE, name)] == "fake-key-saved-later"
    assert fake_keychain.store[(SERVICE, SHARED)] == FAKE_KEY  # not moved, so not deleted: kept, unused
    fake_keychain.store[(SERVICE, name)] = FAKE_KEY  # the same key already there (a move stopped before the rewrite)
    shared(writer="https://a.example/v1")
    writer_settings.move_shared_key()
    assert fake_keychain.store[(SERVICE, name)] == FAKE_KEY and (SERVICE, SHARED) not in fake_keychain.store


def test_the_move_leaves_the_scoring_model_and_anthropics_or_openais_models_alone(settings_file, fake_keychain):
    shared(writer="https://a.example/v1", evaluator="https://a.example/v1")
    claude = {"service": "anthropic", "model": "claude-opus-5-5", "key_name": SHARED}
    gpt = {"service": "openai-compatible", "model": "gpt-6.1-sol", "address": writer_settings.OPENAI_ADDRESS,
           "key_name": SHARED}  # fmt: skip
    assert actions.update_settings(lambda old: old | {"ai": old["ai"] | {"truth": claude, "hiring": gpt}}) is None
    fake_keychain.store[(SERVICE, SHARED)] = FAKE_KEY
    writer_settings.move_shared_key()
    ai, name = load_config(settings_file).ai, writer_settings.own_key_name("https://a.example/v1")
    assert (ai.writer.key_name, ai.evaluator.key_name, ai.truth.key_name, ai.hiring.key_name) == (name, *[SHARED] * 3)
    assert [entry for entry, key in fake_keychain.store.items() if key == FAKE_KEY] == [(SERVICE, name)]
    sent, fake = [], httpx.MockTransport(lambda request: sent.append(request))
    for role, refused in ((ai.evaluator, "shared by every own address"), (ai.truth, "this Anthropic model another"),
                          (ai.hiring, "this OpenAI model another")):  # fmt: skip
        with pytest.raises(llm.StopScoring, match=refused):
            llm.call(role, "rules", "texts", {}, transport=fake)
    assert sent == []


def test_without_a_role_on_the_shared_key_nothing_is_touched(settings_file, fake_keychain):
    fake_keychain.store[(SERVICE, SHARED)] = FAKE_KEY
    before = settings_file.read_bytes()
    writer_settings.move_shared_key()
    assert settings_file.read_bytes() == before and fake_keychain.store[(SERVICE, SHARED)] == FAKE_KEY
    settings_file.write_text("ai: [", encoding="utf-8")  # a broken settings file: no crash, nothing changed
    writer_settings.move_shared_key()
    assert settings_file.read_text(encoding="utf-8") == "ai: [" and fake_keychain.store[(SERVICE, SHARED)] == FAKE_KEY


def test_an_unreadable_keychain_changes_nothing_until_the_next_start(settings_file, fake_keychain, monkeypatch):
    shared(writer="https://a.example/v1")
    fake_keychain.store[(SERVICE, SHARED)] = FAKE_KEY
    before = settings_file.read_bytes(), dict(fake_keychain.store)

    def locked(*args):
        raise KeyringLocked("locked")

    with monkeypatch.context() as patch:
        patch.setattr(fake_keychain, "get_password", locked)
        writer_settings.move_shared_key()
    assert (settings_file.read_bytes(), fake_keychain.store) == before
    writer_settings.move_shared_key()
    assert writer(settings_file).key_name == writer_settings.own_key_name("https://a.example/v1")


def test_a_move_stopped_after_the_copy_finishes_at_the_next_start(settings_file, fake_keychain, monkeypatch):
    shared(writer="https://a.example/v1")
    fake_keychain.store[(SERVICE, SHARED)] = FAKE_KEY
    before, name = settings_file.read_bytes(), writer_settings.own_key_name("https://a.example/v1")
    with monkeypatch.context() as patch:
        patch.setattr(writer_settings.actions, "update_settings", lambda change: "The settings could not be saved.")
        writer_settings.move_shared_key()
    assert settings_file.read_bytes() == before and fake_keychain.store[(SERVICE, SHARED)] == FAKE_KEY
    writer_settings.move_shared_key()
    assert writer(settings_file).key_name == name and fake_keychain.store[(SERVICE, name)] == FAKE_KEY
    assert (SERVICE, SHARED) not in fake_keychain.store


def test_the_dashboard_moves_the_shared_key_as_it_starts(settings_file, data_dir, fake_keychain):
    shared(writer="https://a.example/v1")
    fake_keychain.store[(SERVICE, SHARED)] = FAKE_KEY
    main.create_app(data_dir, new_fetcher=lambda: Fetcher(httpx.MockTransport(lambda request: httpx.Response(404))))
    name = writer_settings.own_key_name("https://a.example/v1")
    assert writer(settings_file).key_name == name and fake_keychain.store[(SERVICE, name)] == FAKE_KEY
