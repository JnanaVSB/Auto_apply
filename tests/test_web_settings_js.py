"""The Settings page's script against the page it runs on. No JavaScript engine here, so its behaviour is checked in a
browser; these catch a renamed hook, a tab that isn't there and unsafe ways of building a page. Made-up settings."""

import re
from contextlib import closing

from helpers import log_in
from test_web_settings import save, settings_file  # noqa: F401 (settings_file is a fixture)

from app import db
from app.web import main, settings_map

SCRIPT = (main.HERE / "static" / "settings.js").read_text(encoding="utf-8")
LOOKUP = re.compile(r"""(?:querySelector(?:All)?|getElementById|closest)\((["'])(.*?)\1\)""")


def test_everything_the_script_looks_up_is_on_the_page(client, data_dir, settings_file):  # noqa: F811
    with closing(db.connect(data_dir)) as conn, conn:  # a stopped board, for its "Read again" form
        conn.execute("INSERT INTO sources (name, stopped_on) VALUES ('greenhouse:wrongco', '2026-10-22')")
    log_in(client)
    page = client.get("/settings").text
    selectors = " ".join(selector for _, selector in LOOKUP.findall(SCRIPT))
    classes = set(re.findall(r"\.([a-z][\w-]*)", selectors))
    attributes = set(re.findall(r"\[(data-[\w-]+)", selectors))
    attributes |= {f"data-{name}" for name in re.findall(r"dataset\.(\w+)", SCRIPT)}
    ids = set(re.findall(r'getElementById\("([\w-]+)"\)', SCRIPT))
    starts = set(re.findall(r'\[id\^="([\w-]+)"\]', selectors))
    assert "set-panel" in classes and {"data-tab", "data-find", "data-save-count"} <= attributes and ids and starts
    for name in classes:
        assert re.search(rf'class="(?:[^"]* )?{name}[ "]', page), name
    for name in attributes:
        assert re.search(rf"<[^>]*\s{name}[\s=>]", page), name
    for name in ids:
        assert f'id="{name}"' in page, name
    for name in starts:
        assert f'id="{name}1"' in page, name


def test_a_page_without_panels_keeps_its_tabs_and_results_ordinary_links():
    guarded = re.search(r"\nif \(panels\.length\) \{\n(.*?)\n\}\n", SCRIPT, re.S)[1]
    for part in ("event.preventDefault()", '"popstate"', '"hashchange"', "sessionStorage.getItem", "follow();"):
        assert part in guarded, part
    assert 'if (!panels.length || pathname !== "/settings") return;' in SCRIPT


def test_old_anchors_open_tabs_that_exist():
    table = re.search(r"const OLD_GROUPS = \{(.*?)\};", SCRIPT, re.S)[1]
    opened = re.findall(r': "([\w-]+)"', table)
    assert len(opened) == 9 and set(opened) <= {tab.slug for tab in settings_map.TABS}


def test_the_script_builds_no_markup_and_runs_no_text_as_code():
    assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\b|\bFunction\(", SCRIPT)


def test_cancelling_the_changes_ends_the_leave_page_question():
    unsaved = (main.HERE / "static" / "unsaved.js").read_text(encoding="utf-8")
    assert 'form.addEventListener("reset", () => { changed = false; });' in unsaved


def test_the_form_and_an_unknown_hash_keep_the_address_s_tab():
    follow = SCRIPT.partition("function follow() {")[2].partition("\n}\n")[0]
    assert 'const asked = new URLSearchParams(location.search).get("tab");' in follow
    assert "let slug = named ?? asked;" in follow and "return" not in follow  # #main shows the tab too
    assert "if (slug !== asked) history.replaceState" in follow  # whatever tab is shown, the address says it
    assert "location.search}" not in follow and "querySelector(`" not in follow  # no address text in a selector


def test_the_search_list_closes_when_the_focus_leaves_it():
    assert 'search.addEventListener("focusout"' in SCRIPT and "search.contains(event.relatedTarget)" in SCRIPT
    # Tab goes past the results and the list; the arrows choose
    assert 'result.querySelector("a").tabIndex = -1;' in SCRIPT and "list.tabIndex = -1;" in SCRIPT


def test_on_general_the_form_shows_only_while_changes_wait():
    assert 'form.hidden = !form.querySelector(".set-panel:not([hidden])") &&' in SCRIPT
    assert SCRIPT.count("place();") == 2  # on changing tabs and on counting


def test_cancel_after_a_refused_save_loads_the_saved_settings(client, settings_file):  # noqa: F811
    assert 'if (form.hasAttribute("data-refused")) location.assign(form.getAttribute("action"));' in SCRIPT
    log_in(client)
    assert " data-refused" not in client.get("/settings").text
    assert " data-refused" in save(client, collect_every_hours="200").text


def test_a_refused_save_shows_the_tab_the_server_chose():
    chosen = 'if (form?.hasAttribute("data-refused")) history.replaceState(null, "", form.getAttribute("action"));'
    assert f"{chosen}\n  follow();" in SCRIPT


def test_a_field_refused_on_another_tab_takes_the_address_with_it():
    assert "panel.hidden) go(panel.dataset.tab);" in SCRIPT


def test_read_again_notes_the_tab_only_when_the_page_is_left():
    assert 'window.addEventListener("pagehide", note, { once: true });' in SCRIPT
    assert 'window.removeEventListener("pagehide", note)' in SCRIPT
