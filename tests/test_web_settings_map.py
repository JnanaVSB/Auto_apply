"""Settings' map and its index on the landing: every place in Settings reachable from one page. Made-up settings."""

import re

import pytest
from helpers import log_in
from test_web_phone import laptop, phone, phone_login, serve  # noqa: F401 (laptop, phone and serve are fixtures)
from test_web_settings import settings_file  # noqa: F401 (a fixture)

from app.web import main, settings_map

TEMPLATE = (main.HERE / "templates" / "settings.html").read_text(encoding="utf-8")
ENTRIES = [entry for group in settings_map.GROUPS for entry in group.entries]
INDEX = '<nav class="settings-index" aria-label="All settings">'
SIDE = {"/settings/gmail/connect", "/settings/gmail/callback", "/settings/export/status", "/settings/plugin/download"}


def pages(app):
    return {route.path for route in app.routes if "GET" in getattr(route, "methods", ()) and "{" not in route.path}


def index(page):
    return page.partition(INDEX)[2].partition("</nav>")[0]


def test_every_entry_leads_somewhere_real(client):
    sections = set(re.findall(r'<section id="(\w+)">', TEMPLATE))
    for entry in ENTRIES:
        path, _, anchor = entry.address.partition("#")
        assert path in pages(client.app) and (not anchor or anchor in sections), entry


def test_no_settings_page_is_left_out_of_the_map(client):
    settings_pages = {path for path in pages(client.app) if path.startswith("/settings/")} - SIDE
    assert settings_pages | {"/boards", "/welcome", "/setup"} <= {entry.address for entry in ENTRIES}


def test_the_form_follows_the_map_s_order_and_keeps_every_old_anchor():
    in_form = [entry.address.partition("#")[2] for entry in ENTRIES if entry.in_form]
    assert re.findall(r'<section id="(\w+)">', TEMPLATE) == [*in_form, "look"]
    assert TEMPLATE.count('<form method="post" action="/settings"') == 1 and TEMPLATE.count("Save settings") == 1


def test_the_landing_opens_with_the_index_and_its_states(client, settings_file):  # noqa: F811
    log_in(client)
    page = client.get("/settings").text
    found = index(page)
    assert re.findall(r"<h2>([^<]+)</h2>", found) == [group.name for group in settings_map.GROUPS]
    assert '<a href="#roles">' in found and '<a href="/settings/plugin">' in found and '<a href="/welcome">' in found
    for state in ("Off", "None added", "Not connected", "None"):  # phone, browsers, Gmail, stopped boards
        assert f'<span class="state">{state}</span>' in found
    assert "main laptop" not in found  # what only the laptop can do is said on the phone address only
    assert page.index(INDEX) < page.index('<form method="post" action="/settings"')


def test_through_the_phone_address_the_laptop_only_places_say_so(phone, settings_file):  # noqa: F811
    cookie, _ = phone_login(phone)
    found = index(phone.get("/settings", headers=cookie).text)
    for words in ("Connect it on the main laptop", "Change the address on the main laptop", "Runs on the main laptop"):
        assert f'<span class="hint">{words}</span>' in found
    assert '<span class="state">On</span>' in found  # the phone address is on


PAGES = [entry.address for entry in ENTRIES if not entry.address.startswith("/settings#")]


@pytest.mark.parametrize("address", PAGES)
def test_every_page_of_the_map_says_where_it_sits(client, settings_file, address):  # noqa: F811
    log_in(client)
    page = client.get(address).text
    group = next(group for group in settings_map.GROUPS if address in [entry.address for entry in group.entries])
    assert f'<p class="crumb"><a href="/settings">Settings</a> › {group.name}</p>' in page
    places = page.partition(f'<nav class="places" aria-label="{group.name}">')[2].partition("</nav>")[0]
    assert re.findall(r'href="([^"]+)"', places) == ["/settings", *(entry.address for entry in group.entries)]
    assert f'href="{address}" aria-current="page"' in places and places.count("aria-current") == 1
    assert "Back to Settings" not in page


def test_the_landing_lists_the_pages_once_not_in_a_sentence(client, settings_file):  # noqa: F811
    log_in(client)
    page = client.get("/settings").text.partition(INDEX)[2].partition("</nav>")[2]  # below the index
    assert "Settings → Saved keys" not in page and "Settings → Browser plugin" not in page


def test_a_damaged_settings_file_still_leads_to_the_pages_that_don_t_need_it(client, settings_file):  # noqa: F811
    settings_file.write_text("data_dir: [unclosed\n", encoding="utf-8")
    log_in(client)
    found = index(client.get("/settings").text)
    for kept in ("/settings/plugin", "/settings/phone", "/setup", "#look"):
        assert f'<a href="{kept}">' in found
    assert '<a href="#roles">' not in found and '<a href="#data">' not in found  # the form isn't there
