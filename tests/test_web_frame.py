"""The page frame: the menu on every logged-in page with its current page marked, and the lone login and problem
pages."""

import re

import pytest
from helpers import add_job, log_in

from app import config
from app.web import main

MENUS = re.compile(r'<nav class="(?:rail|sheet)" aria-label="Pages">(.*?)</nav>', re.S)
ICONS = set(re.findall(r'<symbol id="(i-[a-z-]+)"', (main.HERE / "static" / "icons.svg").read_text()))


def marked(text):
    """The links marked as the current page in each menu: the rail, then the phone panel."""
    return [re.findall(r'<a href="([^"]+)" aria-current="page"', menu) for menu in MENUS.findall(text)]


@pytest.mark.parametrize(
    ("address", "current"),
    [
        ("/", "/"),
        (main.LOW_SCORE, "/"),  # the Low score list has no entry of its own: it is the Jobs page
        (main.HIGH_SCORE, main.HIGH_SCORE.replace("&", "&amp;")),
        ("/?f=1&status=open&scoring=ready", "/"),  # the Jobs page's "ready" link: not the High score tab's own view
        ("/jobs/{job}", "/"),
        ("/add", "/add"),
        ("/collect", "/collect"),
        ("/boards", "/boards"),
        ("/ready", "/ready"),
        ("/personal", "/personal"),
        ("/resume-profile", "/resume-profile"),
        ("/questionnaire", "/questionnaire"),
        ("/usage", "/usage"),
        ("/failed-tries", "/usage"),
        ("/settings", "/settings"),
        ("/settings/council", "/settings"),
        ("/settings/writer", "/settings"),
        ("/answer-key", "/answer-key"),
        ("/pilot", "/pilot"),
    ],
)
def test_every_page_has_the_menu_with_one_current_page(client, conn, data_dir, tmp_path, monkeypatch, address, current):
    settings = tmp_path / "config.yaml"
    settings.write_text(f"data_dir: {data_dir}\n", encoding="utf-8")  # the Pilot page needs a settings file
    monkeypatch.setattr(config, "CONFIG_PATH", settings)
    log_in(client)
    with conn:
        job = add_job(conn, "ML Intern")
    text = client.get(address.format(job=job)).text
    assert marked(text) == [[current], [current]]  # the rail and the phone panel
    assert '<details class="dock">' in text
    assert set(re.findall(r'icons\.svg#(i-[a-z-]+)"', text)) <= ICONS  # every icon shown is in the icon file


def test_login_and_problem_pages_have_no_menu(client):
    assert "<nav" not in client.get("/login").text
    log_in(client)
    text = client.get("/nowhere").text
    assert "Page not found." in text and "<nav" not in text


def test_rail_items_carry_their_full_names(client):
    log_in(client)
    rail = MENUS.search(client.get("/").text).group(1)
    labels = re.findall(r'<span class="label">([^<]+)</span>', rail)
    assert {"Ready to Apply", "Questionnaire", "Answer key", "Log out"} <= set(labels)
    assert len(labels) == rail.count("<a href") + 1  # every link and Log out ("aa" has its own words)
    assert "title=" not in rail


PUSH = "@media (width >= 70rem) and (hover: hover) {"  # a pointer that hovers, a window the Jobs table fits


def test_the_open_rail_slides_the_page_over_and_keeps_fixed_things_on_the_window():
    css = re.sub(r"/\*.*?\*/", "", (main.HERE / "static" / "app.css").read_text(), flags=re.S)
    rail = re.search(r"\n\.rail \{([^}]*)\}", css)[1]
    assert "max-height:" in rail and " height:" not in rail and "align-self: start" in rail  # only as tall as its items
    start = css.index(PUSH + "\n  .app {")  # the menu's push (the big panes' bend shares the same condition)
    block = css[start : css.index("\n}\n", start)]
    found = {
        " ".join(head.split()): " ".join(body.split()) for head, body in re.findall(r"([^{};]+)\{([^{}]*)\}", block)
    }
    has_fixed = ":has(dialog.ask[open], .sortable-fallback)"  # a question, a touch drag's copy
    assert found == {
        ".app": "--push: calc(var(--rail-open) - var(--rail)); overflow-x: clip;",  # the room, no sideways scroll
        ".content": "position: relative; left: 0; padding-right: calc(var(--push) + env(safe-area-inset-right));",
        f".app:not({has_fixed}) > .content": "will-change: translate;",  # no layer holding fixed things to the page
        ".app:has(> .rail:is(:hover, :focus-within)) > .content": "translate: var(--push) 0;",
        f".app:has(> .rail:is(:hover, :focus-within)){has_fixed} > .content": "translate: none; left: var(--push);",
    }
    motion = re.search(re.escape(PUSH[:-2]) + r" and \(prefers-reduced-motion: no-preference\) \{([^}]*)\}", css)[1]
    assert " ".join(motion.split()) == (  # reduced motion: an instant change
        ".content { transition: translate var(--settle) var(--ease-out), left var(--settle) var(--ease-out);"
    )
    rest = css.replace(block, "").replace(motion, "")
    for head, body in re.findall(r"([^{};]+)\{([^{}]*)\}", rest):  # nothing else moves the page
        if head.strip().endswith(".content"):
            assert not re.search(r"(?:^|;)\s*(?:translate|left|will-change)\s*:", body), head


def test_the_summary_fills_one_screen_at_the_page_width_it_had_and_the_menu_glass_has_a_fallback():
    css = re.sub(r"/\*.*?\*/", "", (main.HERE / "static" / "app.css").read_text(), flags=re.S)
    one_screen = next(q for q in re.findall(r"@media ([^{]*)\{\s*\.content:has\(> main > \.summary-page\)", css))
    assert {" ".join(part.split()) for part in one_screen.split(",")} == {
        "(hover: none) and (width >= 90rem) and (height >= 58rem)",  # touch: no room, the old thresholds
        "(hover: none) and (width >= 80rem) and (height >= 61rem)",
        "(hover: hover) and (width >= 99.25rem) and (height >= 58rem)",  # the room (9.25rem) added
        "(hover: hover) and (width >= 89.25rem) and (height >= 61rem)",
    }
    assert ".rail::before, .rail::after { bottom: calc(anchor(--rail bottom, 0px) + var(--inset)); }" in css
