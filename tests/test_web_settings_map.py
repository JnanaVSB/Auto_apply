"""Settings' map, its eight tabs on the Settings page and the search over them: every place in Settings reachable from
one page, and each settings page saying where it sits. Made-up settings only."""

import re
from html import escape
from types import SimpleNamespace

import pytest
from helpers import log_in
from test_web_phone import laptop, phone, phone_login, serve  # noqa: F401 (laptop, phone and serve are fixtures)
from test_web_settings import save, settings_file  # noqa: F401 (settings_file is a fixture)

from app.config import ExportSettings, load_config
from app.web import main, queries, settings_map

SECTION = r'<section (?:class="set-group" )?id="(\w+)">'  # a group of rows, or a section not yet laid out as rows
TABS = settings_map.TABS
ENTRIES = [entry for tab in TABS for entry in tab.entries]
PAGES = [entry for tab in TABS for entry in tab.pages]
SIDE = {"/settings/gmail/connect", "/settings/gmail/callback", "/settings/export/status", "/settings/plugin/download"}
FORM = '<form method="post" action="/settings?tab='
LOOK = '<section class="set-group" id="look">'
LINK = re.compile(r'<a class="set-row set-link" href="([^"]+)">(.*?)</a>', re.S)
RESULT = re.compile(r'<li role="option" id="[\w-]+"><a href="([^"]+)" data-tab="([\w-]+)" data-find="([^"]+)">')
FINISHED = "INSERT OR REPLACE INTO welcome (id, reached, finished_on) VALUES (1, 7, '2026-11-20T10:00:00+00:00')"


def pages(app):
    return {route.path for route in app.routes if "GET" in getattr(route, "methods", ()) and "{" not in route.path}


def links(page):
    """Each link row: its address, its words, its state and what it says only the laptop can do."""
    found = {}
    for address, inside in LINK.findall(page):
        words, state, hint = (
            re.search(rf'<span class="{name}">([^<]+)</span>', inside) for name in ("set-name", "state", "hint")
        )
        found[address] = (words[1], state and state[1], hint and hint[1])
    return found


def panels(page):
    """Each panel's slug, and whether it is hidden."""
    found = re.findall(r'<div class="set-panel" id="tab-([\w-]+)" data-tab="\1"( hidden)?>', page)
    return {slug: bool(hidden) for slug, hidden in found}


def test_every_entry_leads_somewhere_real(client, settings_file):  # noqa: F811
    log_in(client)
    sections = set(re.findall(SECTION, client.get("/settings").text))
    writer = (main.HERE / "templates" / "writer_settings.html").read_text(encoding="utf-8")
    for entry in ENTRIES:
        path, _, anchor = entry.address.partition("#")
        assert path in pages(client.app), entry
        if anchor:
            assert anchor in sections if path == "/settings" else f'id="{anchor}"' in writer, entry


def test_no_settings_page_is_left_out_of_the_map(client):
    settings_pages = {path for path in pages(client.app) if path.startswith("/settings/")} - SIDE
    assert settings_pages | {"/boards", "/welcome", "/setup"} <= {entry.address for entry in ENTRIES}


def test_each_section_sits_in_its_tab_s_panel_and_there_is_one_form_and_one_save(client, settings_file):  # noqa: F811
    log_in(client)
    page = client.get("/settings").text
    assert list(panels(page)) == [tab.slug for tab in TABS]
    for tab, panel in zip(TABS, page.split('<div class="set-panel" ')[1:], strict=True):
        sections = [e.address.partition("#")[2] for e in tab.entries if e.address.startswith("/settings#")]
        assert re.findall(SECTION, panel) == sections, tab.slug
        assert f"<h2>{escape(tab.name)}</h2>" in panel
    assert page.count(FORM) == 1 and page.count("Save settings") == 1
    general, _, form = page.partition(FORM)
    assert LOOK in general and LOOK not in form  # Look keeps its own forms
    titles = dict(re.findall(SECTION + r"\s*<h3>([^<]+)</h3>", page))
    for entry in ENTRIES:  # each section has a heading with its entry's words
        if entry.address.startswith("/settings#"):
            assert titles[entry.address.partition("#")[2]] == entry.words, entry
    words = [words for _, words in re.findall(r"<h([1-6])[^>]*>([^<]+)</h\1>", page.partition("<main")[2])]
    assert words[0] == "Settings" and len(set(words)) == len(words)  # no two headings say the same


def test_every_page_of_the_map_has_a_link_row_with_its_state(client, settings_file):  # noqa: F811
    log_in(client)
    page = client.get("/settings").text
    found = links(page)
    assert list(found) == [entry.address for entry in PAGES]
    assert [words for words, _, _ in found.values()] == [entry.words for entry in PAGES]
    states = {address: state for address, (_, state, _) in found.items()}
    assert states["/settings/phone"] == "Off" and states["/settings/plugin"] == "None added"
    assert states["/settings/gmail"] == "Not connected" and states["/settings/export"] == "Off"
    assert states["/settings/writer"] in ("Chosen", "None chosen")
    assert states["/usage"] == "$0.00 this month" and states["/failed-tries"] is None
    assert states["/settings/writer#limits"] == "$15 a day, $150 a month"
    assert not any(hint for _, _, hint in found.values())  # what only the laptop can do: on the phone address only


@pytest.mark.parametrize(
    ("query", "shown"),
    [("", "general"), ("?tab=nothing", "general"), ("?tab=scoring-ai", "scoring-ai"), ("?tab=advanced", "advanced")],
)
def test_only_the_chosen_tab_s_panel_shows(client, settings_file, query, shown):  # noqa: F811
    log_in(client)
    page = client.get(f"/settings{query}").text
    assert panels(page) == {tab.slug: tab.slug != shown for tab in TABS}
    assert re.findall(r'<a href="/settings\?tab=([\w-]+)" data-tab="\1" aria-current="page">', page) == [shown]
    hidden = " hidden" if shown == "general" else ""  # General stands outside the form
    assert f'{FORM}{shown}" class="set-form" id="settings-form" data-unsaved{hidden}>' in page


def test_the_search_lists_every_entry_outside_every_form(client, settings_file):  # noqa: F811
    log_in(client)
    page = client.get("/settings").text
    results = RESULT.findall(page.partition("data-search-list")[2].partition("</ul>")[0])
    wanted = [
        (entry.address.replace("/settings#", f"/settings?tab={tab.slug}#"), tab.slug)
        for tab in TABS
        for entry in tab.entries
    ]
    assert [(address, slug) for address, slug, _ in results] == wanted
    assert all(words.startswith(escape(e.words.lower())) for e, (_, _, words) in zip(ENTRIES, results, strict=True))
    main_part = page.partition("<main")[2]  # the menu's Log out form stands before it
    assert main_part.index("data-search-list") < main_part.index('<nav class="set-tabs"') < main_part.index("<form")


def test_the_settings_page_alone_loads_its_styles_and_script(client, settings_file):  # noqa: F811
    log_in(client)
    head = client.get("/settings").text.partition("</head>")[0]
    for asset in ("/static/settings.css", "/static/settings.js"):
        assert asset in head and client.get(asset).status_code == 200
        assert asset not in client.get("/summary").text


def test_leaving_with_unsaved_typing_asks_first(client, settings_file):  # noqa: F811
    log_in(client)
    page = client.get("/settings").text
    assert 'id="settings-form" data-unsaved' in page
    assert '<script src="/static/unsaved.js" defer></script>' in page


def test_a_refused_save_keeps_the_tab_and_the_typing(client, settings_file):  # noqa: F811
    log_in(client)
    token = re.search(r'name="csrf_token" value="([^"]+)"', client.get("/settings").text)[1]
    typed = {"csrf_token": token, "collect_every_hours": "200", "keywords": "typed words"}
    refused = client.post("/settings?tab=automation", data=typed).text
    assert re.search(r'Not saved: [^\n]+ <a href="#settings-form">Back to the form</a>', refused)
    assert not panels(refused)["automation"] and f'{FORM}automation"' in refused
    assert 'value="200"' in refused and "typed words</textarea>" in refused
    assert '<a href="#settings-form">Back to the form</a>' in save(client, collect_every_hours="6").text


def test_through_the_phone_address_the_laptop_only_places_say_so(phone, settings_file):  # noqa: F811
    cookie, _ = phone_login(phone)
    found = links(phone.get("/settings", headers=cookie).text)
    assert {address: hint for address, (_, _, hint) in found.items() if hint} == {
        "/settings/gmail": "Connect it on the main laptop",
        "/settings/phone": "Change the address on the main laptop",
        "/settings/export": "Runs on the main laptop",
    }
    assert found["/settings/phone"][1] == "On"  # the phone address is on


def test_a_damaged_settings_file_still_leads_to_the_pages_that_don_t_need_it(client, settings_file):  # noqa: F811
    settings_file.write_text("data_dir: [unclosed\n", encoding="utf-8")
    log_in(client)
    page = client.get("/settings?tab=integrations").text
    assert {"/settings/plugin", "/settings/phone", "/setup"} <= set(links(page)) and LOOK in page
    assert FORM not in page and list(panels(page)) == [tab.slug for tab in TABS] and not panels(page)["integrations"]
    found = [address for address, _, _ in RESULT.findall(page)]  # no section of the missing form is searched
    assert [address for address in found if "#" in address] == [
        "/settings?tab=general#look",
        "/settings/writer#limits",
    ]


NO_PLACE = settings_map.OWN_MENU | {"/settings/writer#limits"}  # own menu entries, and a part of the Writer's page


@pytest.mark.parametrize("address", [entry.address for entry in PAGES if entry.address not in NO_PLACE])
def test_every_page_of_the_map_says_where_it_sits(client, settings_file, conn, address):  # noqa: F811
    with conn:
        conn.execute(FINISHED)  # About you sits in Settings once the setup is finished
    log_in(client)
    page = client.get(address).text
    tab = next(tab for tab in TABS if address in [entry.address for entry in tab.entries])
    crumb = '<a href="/settings">Settings</a> <span aria-hidden="true">›</span>'
    back = f"/settings?tab={tab.slug}"
    assert f'aria-label="Breadcrumb">{crumb}\n  <a href="{back}">{escape(tab.name)}</a></nav>' in page
    places = page.partition(f'<nav aria-label="Settings: {escape(tab.name)}">')[2].partition("</nav>")[0]
    sections = [back] if len(tab.pages) < len(tab.entries) else []
    wanted = ["/settings", *sections, *(entry.address for entry in tab.pages)]
    assert re.findall(r'href="([^"]+)"', places) == wanted  # pages of their own only, and the tab's sections once
    assert f'href="{address}" aria-current="page"' in places and places.count("aria-current") == 1
    assert "Back to Settings" not in page


def test_boards_keeps_its_own_place_and_the_setup_lights_settings(client, settings_file, conn):  # noqa: F811
    log_in(client)
    for address in ("/boards", "/usage", "/failed-tries"):
        page = client.get(address).text
        assert 'class="crumb"' not in page, address
    assert re.search(r'<a href="/boards"[^>]*aria-current="page"', client.get("/boards").text)
    assert "/boards" in links(client.get("/settings").text)  # still a row of the map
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


@pytest.mark.parametrize(
    ("macro", "values", "control"),
    [
        ("switch", {"on": True}, 'class="set-switch" role="switch" id="set-fern" name="fern" value="on"'),
        ("segmented", {"options": [("a", "Ay")], "value": "a"}, 'type="radio" name="fern" value="a" checked'),
        ("select", {"options": [("a", "Ay")], "value": "a"}, '<select id="set-fern" name="fern"'),
        ("number", {"value": 0, "unit": "days"}, 'aria-describedby="set-fern-about set-fern-unit"'),
        ("text", {"value": "<Pip>"}, 'value="&lt;Pip&gt;"'),
        ("area", {"value": "<Pip>"}, ">&lt;Pip&gt;</textarea>"),
    ],
)
def test_each_control_of_the_parts_is_labelled_described_and_keeps_its_limits(macro, values, control):
    parts = main.templates.env.get_template("settings_ui.html").module
    made = getattr(parts, macro)("fern", "Fern", "Water it.", id="fern-row", data_leaf=0, **values)
    assert control in made and 'data_leaf="0"' in made and 'id="fern-row"' in made
    assert ('for="set-fern"' in made) != ('aria-labelledby="set-fern-name"' in made)  # several radios: one group name
    assert 'id="set-fern-about">Water it.</p>' in made and "set-fern-about" in made.partition("set-control")[2]
    if macro == "switch":  # an unticked box sends nothing: the hidden "off" goes first
        assert made.index('<input type="hidden" name="fern" value="off">') < made.index('type="checkbox"')


def states(client, config):
    """The map's states, worked out in the dashboard's own thread (its database belongs to it)."""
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
