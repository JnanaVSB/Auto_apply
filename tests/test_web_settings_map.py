"""Settings' map, its index on the landing and the group headings over the form: every place in Settings reachable
from one page, and a way back to the map from anywhere on it. Made-up settings only."""

import re
from types import SimpleNamespace

import pytest
from helpers import log_in
from test_web_phone import laptop, phone, phone_login, serve  # noqa: F401 (laptop, phone and serve are fixtures)
from test_web_settings import save, settings_file  # noqa: F401 (settings_file is a fixture)

from app.config import ExportSettings, load_config
from app.web import main, queries, settings_map

TEMPLATE = (main.HERE / "templates" / "settings.html").read_text(encoding="utf-8")
GROUPS = settings_map.GROUPS
ENTRIES = [entry for group in GROUPS for entry in group.entries]
INDEX = '<nav class="settings-index" id="map" aria-label="All settings">'
SIDE = {"/settings/gmail/connect", "/settings/gmail/callback", "/settings/export/status", "/settings/plugin/download"}
ROW = re.compile(r'<li><a href="([^"]+)"[^>]*><span>([^<]+)(.*?)</a></li>', re.S)
FINISHED = "INSERT OR REPLACE INTO welcome (id, reached, finished_on) VALUES (1, 7, '2026-11-20T10:00:00+00:00')"


def pages(app):
    return {route.path for route in app.routes if "GET" in getattr(route, "methods", ()) and "{" not in route.path}


def index(page):
    return page.partition(INDEX)[2].partition("</nav>")[0]


def rows(found):
    """Each row of the index: its address, its words, the words a screen reader hears after them, and its state."""
    out = {}
    for address, words, rest in ROW.findall(found):
        state = re.search(r'<span class="state"><span class="sr-only">: </span>([^<]+)</span>', rest)
        out[address] = (words, rest, state[1] if state else None)
    return out


def test_every_entry_leads_somewhere_real(client):
    sections = set(re.findall(r'<section id="(\w+)">', TEMPLATE))
    for entry in ENTRIES:
        path, _, anchor = entry.address.partition("#")
        assert path in pages(client.app) and (not anchor or anchor in sections), entry


def test_no_settings_page_is_left_out_of_the_map(client):
    settings_pages = {path for path in pages(client.app) if path.startswith("/settings/")} - SIDE
    assert settings_pages | {"/boards", "/welcome", "/setup"} <= {entry.address for entry in ENTRIES}


def test_the_form_sits_under_the_map_s_group_headings_in_the_right_order():
    in_form = [entry.address.partition("#")[2] for entry in ENTRIES if entry.in_form]
    assert re.findall(r'<section id="(\w+)">', TEMPLATE) == [*in_form, "look"]
    assert TEMPLATE.count('<form method="post" action="/settings"') == 1 and TEMPLATE.count("Save settings") == 1
    heads = re.findall(r'<div class="group-head" id="group-([\w-]+)"><h2>([^<]+)</h2> <a href="#map">', TEMPLATE)
    assert heads == [(group.slug, group.name) for group in GROUPS if group.in_form or group.name == "This browser"]
    # h1 the page, h2 a group, h3 a section, h4 a part of one; no two headings say the same
    found = re.findall(r"<h([1-6])[^>]*>([^<]+)</h\1>", TEMPLATE)
    assert [level for level, _ in found][:3] == ["1", "2", "3"] and len({words for _, words in found}) == len(found)
    titles = dict(re.findall(r'<section id="(\w+)">\s*<h3>([^<]+)</h3>', TEMPLATE))
    for entry in ENTRIES:  # each row lands on a heading with its own words
        if entry.address.startswith("/settings#"):
            assert titles[entry.address.partition("#")[2]] == entry.words, entry


def test_the_landing_opens_with_the_index_and_its_states(client, settings_file):  # noqa: F811
    log_in(client)
    page = client.get("/settings").text
    found = rows(index(page))
    assert [entry.address.replace("/settings#", "#") for entry in ENTRIES] == list(found)
    assert re.findall(r'<p class="group-name">([^<]+)</p>', index(page)) == [group.name for group in GROUPS]
    states = {address: state for address, (_, _, state) in found.items()}
    assert states["/settings/phone"] == "Off" and states["/settings/plugin"] == "None added"
    assert states["/settings/gmail"] == "Not connected" and states["#stopped"] == "None"
    assert states["/settings/export"] == "Off" and states["/settings/writer"] in ("Chosen", "None chosen")
    assert "main laptop" not in index(page)  # what only the laptop can do is said on the phone address only
    assert page.index(INDEX) < page.index('<form method="post" action="/settings"')


def test_a_row_says_whether_it_jumps_down_or_opens_a_page(client, settings_file):  # noqa: F811
    log_in(client)
    found = index(client.get("/settings").text)
    assert '<a href="#roles" class="down"><span>Roles<span class="sr-only">, on this page</span>' in found
    assert '<a href="/settings/plugin"><span>Browser plugin' in found  # a page of its own: the chevron, no class
    for address, (_, rest, _) in rows(found).items():
        assert ("on this page" in rest) == address.startswith("#"), address


def test_the_way_back_to_the_map_is_always_at_hand(client, settings_file):  # noqa: F811
    log_in(client)
    page = client.get("/settings").text
    stays = '<a class="button to-map" href="#map"><span aria-hidden="true">↑</span> All settings</a>'
    assert page.count(stays) == 1 and page.index(stays) < page.index('<form method="post" action="/settings"')
    assert page.count('</h2> <a href="#map">All settings</a>') == 7  # beside every group heading over the form
    css = (main.HERE / "static" / "app.css").read_text(encoding="utf-8")
    assert ".to-map { position: sticky; top: var(--stick);" in css  # under the cost bar, whatever the layout


def test_leaving_with_unsaved_typing_asks_first(client, settings_file):  # noqa: F811
    log_in(client)
    page = client.get("/settings").text
    assert 'action="/settings" class="stacked grouped" id="settings-form" data-unsaved>' in page
    assert '<script src="/static/unsaved.js" defer></script>' in page


def test_after_a_save_the_message_leads_back_to_the_form(client, settings_file):  # noqa: F811
    log_in(client)
    refused = save(client, collect_every_hours="200").text
    assert re.search(r'Not saved: [^\n]+ <a href="#settings-form">Back to the form</a>', refused)
    assert '<a href="#settings-form">Back to the form</a>' in save(client, collect_every_hours="6").text


def test_through_the_phone_address_the_laptop_only_places_say_so(phone, settings_file):  # noqa: F811
    cookie, _ = phone_login(phone)
    found = index(phone.get("/settings", headers=cookie).text)
    for words in ("Connect it on the main laptop", "Change the address on the main laptop", "Runs on the main laptop"):
        assert f'<span class="hint"><span class="sr-only">: </span>{words}</span>' in found
    assert rows(found)["/settings/phone"][2] == "On"  # the phone address is on


def test_a_damaged_settings_file_still_leads_to_the_pages_that_don_t_need_it(client, settings_file):  # noqa: F811
    settings_file.write_text("data_dir: [unclosed\n", encoding="utf-8")
    log_in(client)
    found = rows(index(client.get("/settings").text))
    assert {"/settings/plugin", "/settings/phone", "/setup", "#look"} <= set(found)
    assert not [address for address in found if address.startswith("#") and address != "#look"]  # no form there


PAGES = [entry.address for entry in ENTRIES if entry in [page for group in GROUPS for page in group.pages]]


@pytest.mark.parametrize("address", [page for page in PAGES if page not in settings_map.OWN_MENU])
def test_every_page_of_the_map_says_where_it_sits(client, settings_file, conn, address):  # noqa: F811
    with conn:
        conn.execute(FINISHED)  # About you sits in Settings once the setup is finished
    log_in(client)
    page = client.get(address).text
    group = next(group for group in GROUPS if address in [entry.address for entry in group.entries])
    crumb = '<a href="/settings">Settings</a> <span aria-hidden="true">›</span>'
    assert f'aria-label="Breadcrumb">{crumb}\n  <a href="/settings#map-{group.slug}">{group.name}</a></nav>' in page
    places = page.partition(f'<nav aria-label="Settings: {group.name}">')[2].partition("</nav>")[0]
    sections = [f"/settings#group-{group.slug}"] if group.in_form else []
    wanted = ["/settings", *sections, *(entry.address for entry in group.pages)]
    assert re.findall(r'href="([^"]+)"', places) == wanted  # pages of their own only, and the group's sections once
    assert f'href="{address}" aria-current="page"' in places and places.count("aria-current") == 1
    assert "Back to Settings" not in page


def test_boards_keeps_its_own_place_and_the_setup_lights_settings(client, settings_file, conn):  # noqa: F811
    log_in(client)
    boards = client.get("/boards").text
    assert 'class="crumb"' not in boards and re.search(r'<a href="/boards"[^>]*aria-current="page"', boards)
    assert '<a href="/boards"><span>Boards' in index(client.get("/settings").text)  # still a row of the map
    for address in ("/setup", "/welcome/1"):
        assert re.search(r'<a href="/settings"[^>]*aria-current="page"', client.get(address).text), address


def test_about_you_is_a_step_of_the_setup_until_it_is_finished(client, settings_file, conn):  # noqa: F811
    log_in(client)
    with conn:
        conn.execute("DELETE FROM welcome")
    mid_setup = client.get("/welcome/1").text
    assert "<h1>Setup</h1>" in mid_setup and 'class="crumb"' not in mid_setup and "places" not in mid_setup
    with conn:
        conn.execute(FINISHED)
    later = client.get("/welcome/1").text
    assert "<h1>About you</h1>" in later and 'aria-label="Breadcrumb"' in later


def states(client, config):
    """The index's states, worked out in the dashboard's own thread (its database belongs to it)."""
    return client.portal.call(settings_map.states, SimpleNamespace(app=client.app), config)


def test_every_state_belongs_to_a_row_and_the_damaged_case_needs_no_file(client, settings_file):  # noqa: F811
    addresses = {entry.address for entry in ENTRIES}
    assert set(states(client, load_config())) <= addresses
    settings_file.write_text("data_dir: [unclosed\n", encoding="utf-8")
    assert set(states(client, None)) <= addresses  # no file read, nothing raised


def test_the_state_words_are_true(client, settings_file, monkeypatch):  # noqa: F811
    counts = {"all": 9, "active": 2, "discovered": 3, "stopped": 1, "retired": 3}
    monkeypatch.setattr(queries, "board_counts", lambda conn: counts)
    config = load_config()
    found = states(client, config)
    assert found["/boards"] == "5 read"  # read on every collection: active and discovered, as the Boards page says
    for days, words in ((1, "Every day"), (7, "Every 7 days")):
        every = config.model_copy(update={"export": ExportSettings(every_days=days)})
        assert states(client, every)["/settings/export"] == words


def test_the_collect_page_s_links_land_on_the_setting_they_name():
    collect = (main.HERE / "templates" / "collect.html").read_text(encoding="utf-8")
    assert '<a href="/settings">' not in collect
    assert collect.count('href="/settings#automatic"') == 6 and collect.count('href="/settings#scoring"') == 1
