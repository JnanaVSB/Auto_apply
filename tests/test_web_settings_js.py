"""The Settings page's script against the page it runs on. No JavaScript engine here, so its behaviour is checked in a
browser; these catch a renamed hook, a tab that isn't there and unsafe ways of building a page. Made-up settings."""

import re
from contextlib import closing

from helpers import log_in
from test_web_settings import settings_file  # noqa: F401 (settings_file is a fixture)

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
