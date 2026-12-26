"""Settings → Browser plugin, the guided page: which step shows, what each browser's line says, and the Copy and Show
script's hooks. No JavaScript engine here. Made-up browsers and plugin folders only."""

import re
import time
from datetime import UTC, datetime, timedelta

import pytest
from helpers import csrf, log_in
from test_web_phone import PHONE, laptop, phone, phone_login, serve  # noqa: F401 (laptop, phone and serve are fixtures)
from test_web_plugin_download import fake_plugin

from app.web import main, plugin_settings

PAGE = plugin_settings.PAGE
SCRIPT = (main.HERE / "static" / "plugin-setup.js").read_text(encoding="utf-8")
ADD = "INSERT INTO paired_browsers (name, key_hash, plugin, version, last_used, added_on) VALUES (?, ?, ?, ?, ?, ?)"
CODE = re.compile(r'<code id="key" class="address">([\w-]+)</code>')


@pytest.fixture
def owner(client, tmp_path, monkeypatch):
    monkeypatch.setattr(plugin_settings, "PLUGIN_DIR", fake_plugin(tmp_path / "plugin", "0.5.0"))
    log_in(client)
    return client


def browser(conn, name="Laptop Chrome", version=None, ago=None, linked=None):
    used = None if ago is None else (datetime.now(UTC) - timedelta(days=ago)).isoformat()
    with conn:
        return conn.execute(ADD, (name, f"fake-hash {name}", linked, version, used, "2026-11-05T10:00:00")).lastrowid


def read(owner, address=PAGE):
    response = owner.get(address)
    assert response.status_code == 200
    return " ".join(response.text.split())


def stage(page):
    return re.findall(r'aria-current="step">(\d)\. ', page)


def test_with_no_browser_the_first_stage_shows(owner):
    page = read(owner)
    assert stage(page) == ["1"] and "Make a Chrome profile for the plugin alone" in page
    assert 'href="/settings/plugin?step=load">Next</a>' in page
    assert "Back to your browsers" not in page and "Danger zone" not in page


@pytest.mark.parametrize(
    ("step", "number", "marker"),
    [
        ("get", "1", "Make a Chrome profile"),
        ("load", "2", "Turn on Developer mode"),
        ("connect", "3", "Make my connect"),
    ],
)
def test_each_stage_shows_alone_and_works_without_a_script(owner, step, number, marker):
    page = read(owner, f"{PAGE}?step={step}")
    assert stage(page) == [number]
    markers = ("Make a Chrome profile", "Turn on Developer mode", "Make my connect")
    assert [other for other in markers if other in page] == [marker]
    # the stages are plain links and a plain form: the only hidden controls are the script's own Copy and Show
    assert all("data-copy" in tag or "data-show" in tag for tag in re.findall(r"<button[^>]* hidden>", page))


@pytest.mark.parametrize("asked", ["nonsense", "update", "update&id=999", "update&id=x", "status"])
def test_an_unknown_step_or_id_shows_the_usual_page(owner, conn, asked):
    assert stage(read(owner, f"{PAGE}?step={asked}")) == ["1"]
    browser(conn, version="0.5.0", ago=0)
    page = read(owner, f"{PAGE}?step={asked}")
    assert "Your browsers" in page and not stage(page)


def test_the_main_laptop_too_says_to_open_this_page_in_the_plugin_s_window(owner):
    page = read(owner, f"{PAGE}?step=get")
    assert "Open this page in the plugin&#39;s window" in page
    here = str(owner.base_url).rstrip("/")  # to copy into that window
    assert f'<code id="page-address" class="address">{here}{PAGE}?step=get</code>' in page


def test_the_added_day_is_this_computer_s_as_the_connected_day_is(owner, conn, monkeypatch):
    number = browser(conn)
    with conn:
        conn.execute("UPDATE paired_browsers SET added_on = '2026-11-05T23:30:00+00:00' WHERE id = ?", (number,))
    monkeypatch.setenv("TZ", "Etc/GMT-2")  # two hours ahead of UTC
    time.tzset()
    try:
        assert "Laptop Chrome: added 2026-11-06." in read(owner)
    finally:
        monkeypatch.undo()
        time.tzset()


def test_the_plugin_id_advice_is_seen_without_opening_anything(owner, conn):
    browser(conn, linked="chrome-extension://" + "a" * 32)
    folded = re.sub(r"<details.*?</details>", "", read(owner))
    assert "if it's different, remove that browser" in folded


def test_a_browser_that_never_connected_has_nothing_to_update(owner, conn):
    number = browser(conn)
    assert "Your browsers" in read(owner, f"{PAGE}?step=update&id={number}")


@pytest.mark.parametrize(("ago", "words"), [(0, "Connected today"), (1, "Connected yesterday"), (9, None)])
def test_the_list_says_when_each_browser_connected(owner, conn, ago, words):
    browser(conn, version="0.5.0", ago=ago)
    day = (datetime.now(UTC) - timedelta(days=ago)).astimezone().date()
    assert (words or f"Connected {day.isoformat()}") in read(owner)


def test_a_browser_that_never_connected_says_so(owner, conn):
    browser(conn)
    page = read(owner)
    assert "Not connected yet" in page and "An update is available" not in page and "didn't finish" not in page


@pytest.mark.parametrize(
    ("version", "old"),
    [("0.4.1", True), ("0.4.10", True), ("0.5", False), ("0.5.0.0", False), ("0.10.0", False), ("1", False)],
)
def test_versions_are_compared_as_numbers(owner, conn, version, old):
    number = browser(conn, version=version, ago=0)
    page = read(owner)
    assert ("An update is available" in page) == old and ("up to date" in page) != old
    assert (f'href="{PAGE}?step=update&amp;id={number}"' in page) == old


def test_the_update_steps_and_then_up_to_date(owner, conn):
    number = browser(conn, version="0.4.1", ago=0)
    page = read(owner, f"{PAGE}?step=update&id={number}")
    assert "Update the plugin in Laptop Chrome" in page and "Do not put one inside the other" in page
    assert 'href="/settings/plugin/download"' in page and "version 0.5.0" in page and "is up to date" not in page
    with conn:
        conn.execute("UPDATE paired_browsers SET version = '0.5.0'")
    assert "Laptop Chrome is up to date" in read(owner, f"{PAGE}?step=update&id={number}")


@pytest.mark.parametrize("damage", ["missing", "no manifest"])
def test_without_a_usable_plugin_folder_nothing_is_called_old(owner, conn, tmp_path, monkeypatch, damage):
    folder = tmp_path / "damaged"
    if damage == "no manifest":
        (fake_plugin(folder) / "manifest.json").write_text("not json", encoding="utf-8")
    monkeypatch.setattr(plugin_settings, "PLUGIN_DIR", folder)
    number = browser(conn, version="0.1", ago=0)
    page = read(owner)
    assert "version 0.1" in page and "An update is available" not in page and "up to date" not in page
    update = read(owner, f"{PAGE}?step=update&id={number}")
    assert "Update the plugin in Laptop Chrome" in update and "is up to date" not in update


def test_the_just_added_answer_shows_the_code_once_and_readable_without_a_script(owner):
    answer = owner.post(PAGE, data={"name": "Laptop Chrome", "csrf_token": csrf(owner)})
    page = " ".join(answer.text.split())
    code = CODE.search(page)[1]
    assert page.count(code) == 1 and stage(page) == ["3"] and "Start again with a new code" in page
    assert "Shown once, for this browser only. Give it to nobody." in page and "Make my connect code" not in page
    assert code not in read(owner) and code not in read(owner, f"{PAGE}?step=connect")


def fetched(page):
    """The browser ids the page fetches a state for."""
    return re.findall(r'<div id="plugin-state" hx-get="/settings/plugin/state\?id=(\d+)" hx-trigger="load"', page)


def test_only_a_just_added_browser_and_an_old_one_on_its_update_step_are_waited_for(owner, conn):
    old, new = browser(conn, "Old", version="0.4.1", ago=0), browser(conn, "New", version="0.5.0", ago=0)
    answer = owner.post(PAGE, data={"name": "Pip", "csrf_token": csrf(owner)}).text
    added = conn.execute("SELECT id FROM paired_browsers WHERE name = 'Pip'").fetchone()[0]
    assert fetched(answer) == [str(added)] and "aria-live" not in answer
    assert fetched(read(owner, f"{PAGE}?step=update&id={old}")) == [str(old)]
    for address in (PAGE, f"{PAGE}?step=update&id={new}", *(f"{PAGE}?step={step}" for step in plugin_settings.STAGES)):
        assert "plugin-state" not in read(owner, address)


def test_a_refused_name_stays_on_the_last_stage_with_a_free_name(owner, conn):
    browser(conn, "laptop chrome")
    browser(conn, "Laptop Chrome 2")
    answer = owner.post(PAGE, data={"name": "", "csrf_token": csrf(owner)})
    page = " ".join(answer.text.split())
    assert answer.status_code == 400 and stage(page) == ["3"] and 'value="Laptop Chrome 3"' in page
    assert f'href="{PAGE}">Your browsers</a>' in page


def test_the_main_laptop_says_one_line_about_other_computers(owner):
    for step in ("get", "load", "connect"):
        page = read(owner, f"{PAGE}?step={step}")
        assert "On a Mac" not in page and "this other computer" not in page
        assert page.count("another computer") == (step == "get")


def test_through_the_phone_address_the_words_are_for_that_computer(phone):  # noqa: F811
    cookie, _ = phone_login(phone)
    pages = {
        step: " ".join(phone.get(f"{PAGE}?step={step}", headers=cookie).text.split())
        for step in ("get", "load", "connect")
    }
    assert "These steps are for this other computer" in pages["get"] and "On a Mac" in pages["get"]
    assert "Open this page in the plugin&#39;s window" in pages["get"] and "To add another computer" not in pages["get"]
    assert f'<code id="page-address" class="address">{PHONE}{PAGE}?step=get</code>' in pages["get"]
    assert 'value="Other computer Chrome"' in pages["connect"]


def test_browser_names_are_escaped_everywhere(owner, conn):
    number = browser(conn, '<i>"x"</i>', version="0.1", ago=0)
    for address in (PAGE, f"{PAGE}?step=update&id={number}"):
        page = read(owner, address)
        assert "<i>" not in page and "&lt;i&gt;" in page


def test_every_hook_of_the_script_is_on_the_page(owner):
    answer = owner.post(PAGE, data={"name": "Pip", "csrf_token": csrf(owner)})
    for page in (answer.text, read(owner, f"{PAGE}?step=load")):
        assert '<script src="/static/plugin-setup.js" defer></script>' in page
        for kind, target in re.findall(r'data-(copy|show)="([\w-]+)"', page):
            assert f'id="{target}"' in page
            assert f'id="{target}-{"said" if kind == "copy" else "dots"}"' in page
    assert set(re.findall(r'data-(copy|show)="', answer.text)) == {"copy", "show"}


def test_the_script_sends_and_keeps_nothing():
    assert not re.search(r"fetch\(|XMLHttpRequest|sendBeacon|Storage|cookie|innerHTML|\beval\b|location", SCRIPT)
