"""Settings → Saved keys, on a temporary settings file and the fake keychain (never the real ones)."""

import re
from html import unescape

import httpx
import pytest
from helpers import csrf, log_in
from keyring.errors import KeyringLocked
from test_web_settings import ORIGINAL, form

from app import config, llm
from app.config import ConfigError, SavedKeysSettings, load_config
from app.db import KEY_NAME
from app.fetch import Fetcher
from app.gmail.client import REFRESH
from app.keychain import SERVICE
from app.sources import usajobs
from app.web import actions, key_list, main, scoring_settings, writer_settings

PAGE = key_list.PAGE
FAKE_KEY = "fake-key-123"  # tests only
A, B, C = "https://a.example/v1", "https://b.example/v1", "https://c.example:8443/v1"
A_HERE, B_HERE, C_HERE = "https://a.example:443", "https://b.example:443", "https://c.example:8443"
SCORING = "https://scoring.example.net/v1"
SCORING_HERE = "https://scoring.example.net:443"
HOST_ONLY = key_list.host_key_name("scoring.example.net")
CODED = re.compile(r"own-(scoring-)?[0-9a-f]{16}|own-address")  # a keychain name of your own address's key


@pytest.fixture
def settings_file(tmp_path, data_dir, monkeypatch):
    path = tmp_path / "config.yaml"
    path.write_text(ORIGINAL.format(data_dir=data_dir, list="https://raw.githubusercontent.com/a/b/c.json"), "utf-8")
    monkeypatch.setattr(config, "CONFIG_PATH", path)
    monkeypatch.setattr(writer_settings.ollama, "installed", lambda role: [])
    return path


@pytest.fixture
def client(client, settings_file):
    log_in(client)
    return client


def post(client, path, /, **fields):
    return client.post(path, data=fields | {"csrf_token": csrf(client)})


def remove(client, kind, place, **more):
    return client.post(PAGE + "/remove", data={"kind": kind, "place": place, "csrf_token": csrf(client)} | more,
                       follow_redirects=False)  # fmt: skip


def own(address, key_name=None, **more):
    return {"service": "openai-compatible", "model": "my-model", "address": address} | (
        {"key_name": key_name} if key_name else {}
    ) | more  # fmt: skip


def roles(**ai):
    assert actions.update_settings(lambda old: old | {"ai": ai}) is None


def index():
    return load_config().saved_keys


def page(client):
    text = client.get(PAGE).text
    assert FAKE_KEY not in text and not CODED.search(text)  # never a key, never a keychain name
    return " ".join(unescape(re.sub(r"<[^>]*>", " ", text)).split())  # the words a reader sees


@pytest.mark.parametrize(
    "place",
    ["ftp://a.example:21", "https://a.example", "https://a.example:443/v1", "https://u@a.example:443",
     "https://a.example:443?x", "https://a .example:443", f"https://{'a' * 254}:443", "https://a.example:123456", ""],
)  # fmt: skip
def test_the_list_of_places_takes_only_places_as_the_app_writes_them(tmp_path, place):
    path = tmp_path / "config.yaml"
    path.write_text(f'data_dir: {tmp_path}\nsaved_keys:\n  writer: ["{place}"]\n', encoding="utf-8")
    with pytest.raises(ConfigError, match=r"saved_keys\.writer: Value error, each must look like https://host:port"):
        load_config(path)


def test_the_list_holds_at_most_50_places_each_keeps_one_of_each_and_an_older_file_loads(tmp_path):
    path = tmp_path / "config.yaml"
    many = [f"https://h{number}.example:443" for number in range(51)]
    path.write_text(f"data_dir: {tmp_path}\nsaved_keys:\n  scoring: {many}\n", encoding="utf-8")
    with pytest.raises(ConfigError, match=r"saved_keys\.scoring: List should have at most 50 items"):
        load_config(path)
    places = [A_HERE, A_HERE, "http://::1:80"]  # ::1, this computer, as where() writes it
    path.write_text(f"data_dir: {tmp_path}\nsaved_keys:\n  writer: {places}\n", encoding="utf-8")
    assert load_config(path).saved_keys.writer == [A_HERE, "http://::1:80"]
    path.write_text(f"data_dir: {tmp_path}\n", encoding="utf-8")
    assert load_config(path).saved_keys == SavedKeysSettings(writer=[], scoring=[])


@pytest.mark.parametrize(
    "address",
    [A, "https://A.example:443/v2", "http://192.168.1.5:8000/v1", "http://[fd00::5]:8000/v1", "https://[2001:db8::1]/v1"],
)  # fmt: skip
def test_a_place_names_the_same_keys_as_the_address_it_came_from(address):
    place = llm.where(address)
    assert config.PLACE.fullmatch(place)
    assert (llm.own_key_name(place), llm.scoring_key_name(place)) == (
        llm.own_key_name(address), llm.scoring_key_name(address)
    )  # fmt: skip


def test_a_key_saved_on_either_page_puts_its_place_on_the_list(client, fake_keychain):
    roles(writer=own(A, llm.own_key_name(A)))
    assert post(client, "/settings/keys/own", key=FAKE_KEY, origin=A_HERE, member="writer").history
    post(client, scoring_settings.PAGE + "/own", address=SCORING, model="my-model", needs_key="on", confirm="on")
    assert post(client, scoring_settings.PAGE + "/key", key=FAKE_KEY, origin=SCORING_HERE).history
    assert index() == SavedKeysSettings(writer=[A_HERE], scoring=[SCORING_HERE])
    post(client, "/settings/keys/own", key="fake-key-456", origin=A_HERE, member="writer")  # the same place again
    assert index() == SavedKeysSettings(writer=[A_HERE], scoring=[SCORING_HERE])
    text = page(client)
    assert "Writer and council key for https://a.example:443 In use by the Writer: tick" in text
    assert "Scoring key for https://scoring.example.net:443 In use by the scoring model: tick" in text
    assert 'href="/settings/saved-keys"' in client.get("/settings").text
    assert all('href="/settings/saved-keys"' in client.get(other).text
               for other in (writer_settings.PAGE, scoring_settings.PAGE))  # fmt: skip


def test_a_full_list_drops_the_places_whose_key_is_gone_then_the_oldest_so_a_new_place_is_listed(
    client, fake_keychain, monkeypatch
):
    roles(writer=own(A, llm.own_key_name(A)))
    full = [f"https://h{n}.example:443" for n in range(50)]
    fake_keychain.store |= {(SERVICE, llm.own_key_name(place)): FAKE_KEY for place in full[1::2]}  # half hold a key
    assert actions.update_settings(lambda old: old | {"saved_keys": {"writer": full}}) is None
    assert post(client, "/settings/keys/own", key=FAKE_KEY, origin=A_HERE, member="writer").history
    assert index().writer == [*full[1::2], A_HERE]
    fake_keychain.store |= {(SERVICE, llm.own_key_name(place)): FAKE_KEY for place in full}  # all hold a key
    assert actions.update_settings(lambda old: old | {"saved_keys": {"writer": full}}) is None
    key_list.remember("writer", B_HERE)
    assert index().writer == [*full[1:], B_HERE]  # still full: the oldest went
    del fake_keychain.store[(SERVICE, llm.own_key_name(full[3]))]
    monkeypatch.setattr(fake_keychain, "get_password", lambda *args: (_ for _ in ()).throw(KeyringLocked("locked")))
    key_list.remember("writer", C_HERE)  # which hold a key can't be told: none is dropped for that, the oldest go
    assert index().writer == [*full[2:], B_HERE, C_HERE]


def test_a_list_that_cant_be_written_never_fails_a_key_save(client, fake_keychain, monkeypatch, settings_file):
    roles(writer=own(A, llm.own_key_name(A)), evaluator=own(SCORING, llm.scoring_key_name(SCORING)))
    monkeypatch.setattr(key_list.actions, "update_settings", lambda change: "The settings could not be saved.")
    assert post(client, scoring_settings.PAGE + "/key", key=FAKE_KEY, origin=SCORING_HERE).history
    assert fake_keychain.store[(SERVICE, llm.scoring_key_name(SCORING))] == FAKE_KEY and index().scoring == []
    assert "Scoring key for https://scoring.example.net:443" in page(client)  # still listed: it is in use


def test_at_the_start_the_places_in_use_with_a_saved_key_go_on_the_list(settings_file, fake_keychain, data_dir):
    foreign = llm.own_key_name("https://d.example/v1")  # another address's key, named in the file by hand
    roles(writer=own(A, llm.own_key_name(A)), truth=own(B, llm.own_key_name(B)), hiring=own(C, foreign),
          editor=own("https://e.example/v1"), evaluator=own(SCORING, llm.scoring_key_name(SCORING)),
          extra=[{"id": "x1", "name": "Recruiter", "role": own(C, llm.own_key_name(C))}])  # fmt: skip
    saved = (llm.own_key_name(A), llm.own_key_name(C), llm.scoring_key_name(SCORING), foreign)
    fake_keychain.store |= {(SERVICE, name): FAKE_KEY for name in saved}
    asked = []
    get = fake_keychain.get_password
    fake_keychain.get_password = lambda service, name: asked.append(name) or get(service, name)
    main.create_app(data_dir, new_fetcher=lambda: Fetcher(httpx.MockTransport(lambda request: httpx.Response(404))))
    assert index() == SavedKeysSettings(writer=[A_HERE, C_HERE], scoring=[SCORING_HERE])  # B: no key; e: none
    assert asked.count(foreign) == 0  # a name that isn't its place's own is never read
    before = settings_file.read_bytes()
    key_list.remember_in_use()
    assert settings_file.read_bytes() == before  # nothing new: the file is not written again


def test_at_the_start_a_broken_file_or_a_locked_keychain_changes_nothing_and_never_stops_it(
    settings_file, fake_keychain, monkeypatch
):
    roles(writer=own(A, llm.own_key_name(A)))
    fake_keychain.store[(SERVICE, llm.own_key_name(A))] = FAKE_KEY
    before = settings_file.read_bytes()
    with monkeypatch.context() as patch:
        patch.setattr(fake_keychain, "get_password", lambda *args: (_ for _ in ()).throw(KeyringLocked("locked")))
        key_list.remember_in_use()
    assert settings_file.read_bytes() == before
    for broken in (b"ai: [", b"\xff not text"):
        settings_file.write_bytes(broken)
        key_list.remember_in_use()
        assert settings_file.read_bytes() == broken
    monkeypatch.setattr(config, "CONFIG_PATH", settings_file.with_name("missing.yaml"))
    key_list.remember_in_use()


def test_a_scoring_key_left_by_a_switch_is_listed_not_in_use_and_removing_it_deletes_only_that_entry(
    client, fake_keychain
):
    a = {"address": A, "model": "my-model", "needs_key": "on", "confirm": "on"}
    post(client, scoring_settings.PAGE + "/own", **a)
    post(client, scoring_settings.PAGE + "/key", key=FAKE_KEY, origin=A_HERE)
    post(client, scoring_settings.PAGE + "/local")  # then this computer: the key stays
    post(client, scoring_settings.PAGE + "/own", **a | {"address": B})  # then B: A was no longer in use
    fake_keychain.store[(SERVICE, "openai")] = FAKE_KEY
    before = dict(fake_keychain.store)
    assert "Scoring key for https://a.example:443 not in use" in page(client)
    response = remove(client, "scoring", A_HERE)
    assert (response.status_code, response.headers["location"]) == (303, f"{PAGE}?done=removed")
    assert fake_keychain.store == {entry: key for entry, key in before.items()
                                   if entry != (SERVICE, llm.scoring_key_name(A))}  # fmt: skip
    assert index().scoring == [] and "Key removed from this computer." in page(client) + client.get(
        response.headers["location"]).text  # fmt: skip
    again = remove(client, "scoring", A_HERE)  # a second press: same end, plain words
    assert again.headers["location"] == f"{PAGE}?done=gone" and fake_keychain.store == {
        entry: key for entry, key in before.items() if entry != (SERVICE, llm.scoring_key_name(A))
    }  # fmt: skip
    assert "Already removed: nothing was left to remove." in client.get(again.headers["location"]).text


def test_the_old_shared_key_kept_for_several_addresses_is_listed_and_removable(client, fake_keychain):
    roles(writer=own(A, llm.SHARED_KEY), truth=own("https://a.example:8443/v1", llm.SHARED_KEY))
    fake_keychain.store[(SERVICE, llm.SHARED_KEY)] = FAKE_KEY
    writer_settings.move_shared_key()  # several addresses: each gets its own name, the old entry stays
    assert fake_keychain.store[(SERVICE, llm.SHARED_KEY)] == FAKE_KEY
    assert "The old shared key (from before each address had its own key) not in use" in page(client)
    assert remove(client, "shared", "").headers["location"] == f"{PAGE}?done=removed"
    assert (SERVICE, llm.SHARED_KEY) not in fake_keychain.store
    assert remove(client, "shared", "").headers["location"] == f"{PAGE}?done=gone"


def test_the_first_scoring_key_from_before_keys_had_an_address_is_listed_and_removable(client, fake_keychain):
    fake_keychain.store[(SERVICE, key_list.FIRST_SCORING_KEY)] = FAKE_KEY
    text = page(client)
    assert "The first Scoring key (from before a key was tied to an address) not in use" in text
    assert key_list.FIRST_SCORING_KEY not in text and FAKE_KEY not in text
    assert remove(client, "scoring-first", "anything").status_code == 404  # only the line as the page names it
    assert remove(client, "scoring-first", "").headers["location"] == f"{PAGE}?done=removed"
    assert (SERVICE, key_list.FIRST_SCORING_KEY) not in fake_keychain.store
    assert remove(client, "scoring-first", "").headers["location"] == f"{PAGE}?done=gone"


def test_an_old_host_only_scoring_key_kept_by_its_move_is_listed_and_removable(client, fake_keychain):
    roles(evaluator=own(SCORING, HOST_ONLY))
    saved_later = llm.scoring_key_name(SCORING)
    fake_keychain.store |= {(SERVICE, HOST_ONLY): FAKE_KEY, (SERVICE, saved_later): "fake-key-saved-later"}
    scoring_settings.move_host_key()  # the new name held a different key: the old entry stays, unused
    assert fake_keychain.store[(SERVICE, HOST_ONLY)] == FAKE_KEY
    text = page(client)
    assert "Scoring key, old style, for scoring.example.net (any port) not in use" in text
    assert "Scoring key for https://scoring.example.net:443 In use by the scoring model" in text
    assert remove(client, "scoring-host", "scoring.example.net").headers["location"] == f"{PAGE}?done=removed"
    assert (SERVICE, HOST_ONLY) not in fake_keychain.store
    assert fake_keychain.store[(SERVICE, saved_later)] == "fake-key-saved-later"


def test_an_old_host_only_scoring_key_of_an_ipv6_address_is_listed_and_removable(client, fake_keychain):
    address, old = "https://[2001:db8::1]/v1", key_list.host_key_name("2001:db8::1")  # its host, without brackets
    roles(evaluator=own(address, llm.scoring_key_name(address)))
    fake_keychain.store[(SERVICE, old)] = FAKE_KEY
    assert "Scoring key, old style, for 2001:db8::1 (any port) not in use" in page(client)
    assert remove(client, "scoring-host", "2001:db8::1").headers["location"] == f"{PAGE}?done=removed"
    assert (SERVICE, old) not in fake_keychain.store


def test_a_key_in_use_is_removed_only_with_the_tick_as_the_settings_are_when_pressed(client, fake_keychain):
    name = llm.own_key_name(A)
    roles(writer=own(B, llm.own_key_name(B)))
    post(client, "/settings/keys/own", key=FAKE_KEY, origin=B_HERE, member="writer")
    fake_keychain.store[(SERVICE, name)] = FAKE_KEY
    assert actions.update_settings(lambda old: old | {"saved_keys": {"writer": [A_HERE, B_HERE]}}) is None
    assert "Writer and council key for https://a.example:443 not in use" in page(client)  # the page, opened now
    roles(writer=own(A, name), truth=own("https://A.example/v2", name),
          extra=[{"id": "x1", "name": "Recruiter", "role": own(A, name)}])  # then three use A  # fmt: skip
    refused = post(client, PAGE + "/remove", kind="writer", place=A_HERE)
    assert ("Not removed: this key is in use by the Writer, the Truth checker and the Recruiter. To remove it anyway, "
            "tick the box on its line.") in " ".join(refused.text.split())  # fmt: skip
    assert fake_keychain.store[(SERVICE, name)] == FAKE_KEY
    assert remove(client, "writer", A_HERE, anyway="on").headers["location"] == f"{PAGE}?done=removed"
    assert (SERVICE, name) not in fake_keychain.store and index().writer == [A_HERE, B_HERE]  # A is still in use
    assert llm.check(load_config().ai.writer)[1].startswith("No key is saved for a.example")
    assert remove(client, "writer", A_HERE).headers["location"] == f"{PAGE}?done=gone"  # gone: no tick needed


def test_a_locked_keychain_is_one_plain_line_and_removes_nothing(client, fake_keychain, monkeypatch, settings_file):
    roles(writer=own(A, llm.own_key_name(A)))
    fake_keychain.store[(SERVICE, llm.own_key_name(A))] = FAKE_KEY
    before = settings_file.read_bytes(), dict(fake_keychain.store)
    monkeypatch.setattr(fake_keychain, "get_password", lambda *args: (_ for _ in ()).throw(KeyringLocked("locked")))
    text = page(client)
    assert "The keychain can't be read: unlock it" in text.replace("&#39;", "'") and "Remove</button>" not in text
    refused = remove(client, "writer", A_HERE, anyway="on")
    assert refused.status_code == 200 and key_list.LOCKED in refused.text.replace("&#39;", "'")
    assert not CODED.search(refused.text) and (settings_file.read_bytes(), fake_keychain.store) == before


@pytest.mark.parametrize(
    ("kind", "place"),
    [("writer", "anthropic"), ("writer", "openai"), ("scoring", KEY_NAME), ("shared", "anthropic"),
     ("scoring-host", KEY_NAME), ("scoring-host", "other.example"), ("anthropic", ""), (KEY_NAME, ""), ("own", A_HERE),
     ("", ""), ("writer", llm.own_key_name(A))],
)  # fmt: skip
def test_a_forged_form_naming_anything_else_is_not_found_and_touches_nothing(
    client, fake_keychain, settings_file, kind, place
):
    roles(writer=own(A, llm.own_key_name(A)), evaluator=own(SCORING, llm.scoring_key_name(SCORING)))
    fake_keychain.store |= {(SERVICE, name): FAKE_KEY for name in ("anthropic", "openai", usajobs.KEY, REFRESH,
                            llm.own_key_name(A), llm.scoring_key_name(SCORING), HOST_ONLY)}  # fmt: skip
    before = settings_file.read_bytes(), dict(fake_keychain.store)
    assert (SERVICE, KEY_NAME) in fake_keychain.store  # the database's own key
    assert remove(client, kind, place, anyway="on", name=KEY_NAME).status_code == 404
    assert (settings_file.read_bytes(), fake_keychain.store) == before


def test_a_place_never_on_the_list_is_already_removed_and_touches_nothing(client, fake_keychain, settings_file):
    fake_keychain.store[(SERVICE, llm.own_key_name("https://never.example/v1"))] = FAKE_KEY  # saved, never listed
    before = settings_file.read_bytes(), dict(fake_keychain.store)
    response = remove(client, "writer", "https://never.example:443", anyway="on")
    assert response.headers["location"] == f"{PAGE}?done=gone"
    assert (settings_file.read_bytes(), fake_keychain.store) == before


def test_the_page_needs_the_forms_token(client, fake_keychain):
    roles(writer=own(A, llm.own_key_name(A)))
    fake_keychain.store[(SERVICE, llm.own_key_name(A))] = FAKE_KEY
    sent = client.post(PAGE + "/remove", data={"kind": "writer", "place": A_HERE, "anyway": "on"})
    assert sent.status_code == 403 and fake_keychain.store[(SERVICE, llm.own_key_name(A))] == FAKE_KEY


def test_saving_the_main_settings_keeps_the_list(client, settings_file):
    places = {"writer": [A_HERE], "scoring": [SCORING_HERE]}
    assert actions.update_settings(lambda old: old | {"saved_keys": places}) is None
    assert post(client, "/settings", **form()).status_code == 200
    assert index() == SavedKeysSettings(**places)
