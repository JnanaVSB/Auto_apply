"""Settings' map, its eight tabs on the Settings page and the search over them: every place in Settings reachable from
one page, and each settings page saying where it sits. Made-up settings only."""

import re
from html import escape
from types import SimpleNamespace

import httpx
import pytest
from helpers import csrf, log_in
from test_web_phone import laptop, phone, phone_login, serve  # noqa: F401 (laptop, phone and serve are fixtures)
from test_web_settings import save, settings_file  # noqa: F401 (settings_file is a fixture)
from test_web_settings_contract import Tree, is_field, label_words

from app.config import ExportSettings, load_config
from app.gmail.client import REFRESH
from app.keychain import set_secret
from app.web import main, queries, settings_map

SECTION = r'<section class="set-group" id="(\w+)">'  # a group of rows
TABS = settings_map.TABS
ENTRIES = [entry for tab in TABS for entry in tab.entries]
PAGES = [entry for tab in TABS for entry in tab.pages]
SIDE = {
    "/settings/gmail/connect", "/settings/gmail/callback", "/settings/export/status", "/settings/plugin/download",
    "/settings/plugin/state",
}  # fmt: skip
FORM = '<form method="post" action="/settings?tab='
LOOK = '<section class="set-group" id="look">'
TAB = r'<a href="/settings\?tab=([\w-]+)" data-tab="\1"( aria-current="page")?>'
LIT = ' aria-current="page"'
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
    writer = client.get("/settings/writer").text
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
    back = f'<a href="/settings?tab={tab.slug}"><span aria-hidden="true">‹</span> {escape(tab.name)}</a>'
    assert f'<nav class="crumb" aria-label="Breadcrumb">{back}</nav>' in page
    assert re.findall(TAB, page) == [(other.slug, "") if other != tab else (other.slug, LIT) for other in TABS]
    assert "data-search-list" in page and "Back to Settings" not in page


KEYED = ["gmail", "phone", "plugin", "usajobs", "saved-keys"]


PLAIN = ["/settings/export", "/setup", "/welcome/1", "/welcome/2", "/welcome/5"]  # nothing there to remove


@pytest.mark.parametrize(
    "address", [f"/settings/{name}" for name in ["writer", "council", "scoring-model", *KEYED]] + PLAIN
)
def test_a_page_of_its_own_loads_the_styles_and_labels_each_control_once(
    client,
    settings_file,  # noqa: F811
    fake_keychain,
    conn,
    address,
):
    with conn:
        conn.execute(FINISHED)  # About you sits in Settings once the setup is finished
    log_in(client)
    token = csrf(client)
    own = {"address": "https://models.example.org/v1", "model": "pip-1", "needs_key": "on", "confirm": "on"}
    for path, fields in (  # the fullest state: every kind chosen, a key saved for each, two members added
        ("/settings/keys/anthropic", {"key": "made-up"}),
        ("/settings/keys/openai", {"key": "made-up"}),
        ("/settings/scoring-model/own", own),
        ("/settings/scoring-model/key", {"key": "made-up", "origin": "https://models.example.org:443"}),
        ("/settings/council/members", {"name": "Pip", "instructions": "Read it as Pip."}),
        ("/settings/council/members", {"name": "Fern", "instructions": "Read it as Fern."}),
        ("/settings/usajobs", {"key": "made-up", "email": "pip@example.org"}),
        ("/settings/plugin", {"name": "Pip's browser"}),
        ("/settings/export/schedule", {"every_days": "7", "tick": "on"}),
        ("/settings/gmail/client", {"client_id": "1-made-up.apps.googleusercontent.com", "client_secret": "made-up"}),
    ):
        assert client.post(path, data=fields | {"csrf_token": token}).status_code == 200
    set_secret(REFRESH, "made-up")  # Gmail connected, with a Google that answers nothing
    client.app.state.gmail_transport = httpx.MockTransport(lambda request: httpx.Response(500))
    client.app.state.phone_host = "laptop.tail0000.ts.net"  # phone access running
    page = client.get(address).text
    for asset in ("/static/settings.css", "/static/settings.js"):
        assert asset in page.partition("</head>")[0]
    assert '<div class="set-page">' in page
    nodes = list(Tree(page).root.walk())
    ids = [node.attrs["id"] for node in nodes if "id" in node.attrs]
    assert len(ids) == len(set(ids))
    for node in nodes:
        if is_field(node) and node.attrs.get("type") != "hidden":
            assert any(label_words(node)) or node.attrs.get("aria-label"), node.attrs
    forms = {node.attrs.get("id") for node in nodes if node.tag == "form"}
    assert {node.attrs["form"] for node in nodes if "form" in node.attrs} <= forms
    undoing = ("Remove", "Disconnect", "Log out all")  # the left menu's own "Log out" is not one of them
    removers = [node for node in nodes if node.tag == "button" and node.words().startswith(undoing)]
    assert bool(removers) == (address not in PLAIN)
    assert all(any(above.has_class("set-danger") for above in node.above()) for node in removers)


@pytest.mark.parametrize(
    "address", ["/settings/writer", "/settings/council", "/settings/scoring-model", "/settings/saved-keys"]
)
def test_a_damaged_settings_file_is_not_searched_from_a_page_of_its_own(client, settings_file, address):  # noqa: F811
    settings_file.write_text("data_dir: [unclosed\n", encoding="utf-8")
    log_in(client)
    found = [result for result, _, _ in RESULT.findall(client.get(address).text)]
    assert [result for result in found if "#" in result] == ["/settings?tab=general#look", "/settings/writer#limits"]


def test_a_key_is_removed_from_outside_its_form_and_enter_still_saves(client, settings_file, fake_keychain):  # noqa: F811
    log_in(client)
    client.post("/settings/keys/openai", data={"key": "made-up", "csrf_token": csrf(client)})
    page = client.get("/settings/writer").text
    form = page.partition('id="keys-openai"')[2].partition("</form>")[0]
    assert "Save key" in form and 'name="remove"' not in form
    assert 'form="keys-openai" name="remove" value="1"' in page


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
    for part in ("set-page", "/static/settings.css", "/static/settings.js"):  # the setup's screens stay as they were
        assert part not in mid_setup
    with conn:
        conn.execute(FINISHED)
    later = client.get("/welcome/1").text
    assert "<h1>About you</h1>" in later and 'aria-label="Breadcrumb"' in later
    form = next(node for node in Tree(later).root.walk() if node.tag == "form" and node.has_class("stacked"))
    assert next(iter(form.above())).has_class("set-page")  # settings.css makes a direct child a panel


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
    made = getattr(parts, macro)("fern", "Fern", "Water it.", **values)
    assert control in made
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


def test_a_refused_save_from_general_opens_a_tab_that_has_the_form(client, settings_file):  # noqa: F811
    log_in(client)
    typed = {"csrf_token": csrf(client), "collect_every_hours": "200"}
    for query in ("", "?tab=general"):
        refused = client.post(f"/settings{query}", data=typed).text
        assert "Not saved:" in refused and not panels(refused)["job-discovery"] and panels(refused)["general"]
        assert f'{FORM}job-discovery"' in refused


def test_no_warning_waits_in_a_fold(client, settings_file):  # noqa: F811
    log_in(client)
    page = client.get("/settings").text
    folds = " ".join(re.findall(r'<details class="set-more">(.*?)</details>', page, re.S))
    shown = " ".join(re.findall(r'<p class="set-desc"[^>]*>(.*?)</p>', page, re.S))
    for warning in ("key ever got out", "An upload replaces a picture", "asks more of each site"):
        sentence = " ".join(shown.split())
        assert warning in sentence and warning not in " ".join(folds.split()), warning


def test_two_members_of_one_name_are_told_apart_where_they_are_removed(client, settings_file):  # noqa: F811
    log_in(client)
    token = csrf(client)
    for instructions in ("Reads <b> first.", "Looks for numbers, and says when a claim has none behind it at all."):
        data = {"csrf_token": token, "name": "Pip", "instructions": instructions}
        assert client.post("/settings/council/members", data=data).status_code == 200
    page = client.get("/settings/council").text
    danger = page.partition('class="set-group set-danger"')[2]
    about = re.findall(r'<p class="set-desc" id="remove-x\d-about">(.*?)</p>', danger, re.S)
    assert len(about) == 2 and "Reads &lt;b&gt; first." in about[0] and about[1].endswith("...")


@pytest.mark.parametrize(
    ("template", "link"),
    [
        ("answer_key.html", 'href="/settings#scoring"'),
        ("boards.html", 'href="/settings#automatic"'),
        ("gmail_settings.html", 'href="/settings?tab=integrations"'),
    ],
)
def test_a_link_that_names_a_setting_lands_on_its_tab(template, link):
    text = (main.HERE / "templates" / template).read_text(encoding="utf-8")
    assert link in text and 'href="/settings">' not in text
