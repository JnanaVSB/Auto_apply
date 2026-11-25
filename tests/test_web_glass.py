"""The liquid-glass bend: one filter on every page, no inline style or script in a template, nothing blurs, and the CSS
fallbacks."""

import re
from pathlib import Path

from helpers import log_in

WEB = Path(__file__).parent.parent / "app" / "web"
CSS = (WEB / "static" / "app.css").read_text()


def test_every_page_has_the_one_filter(client):
    assert client.get("/login").text.count('<filter id="lens"') == 1
    log_in(client)
    assert client.get("/summary").text.count('<filter id="lens"') == 1


def test_templates_have_no_inline_style_or_script():
    for page in (WEB / "templates").rglob("*.html"):
        text = page.read_text()
        assert not re.search(r"\sstyle\s*=", text), page.name
        assert not re.search(r"<script(?![^>]*\ssrc=)", text), page.name
        assert not re.search(r"\son[a-z]+\s*=", text), page.name  # no event attribute
        assert not re.search(r"\|\s*safe\b", text), page.name
        assert not re.search(r"\shx-on", text), page.name  # hx-on:... runs script too
        assert not re.search(r"\{%-?\s*autoescape\s+false", text), page.name


def test_bend_always_has_the_safari_line_after_it():
    rules = [r for r in re.findall(r"\{([^{}]*)\}", CSS) if "backdrop-filter: var(--lens" in r]
    assert len(rules) >= 3  # the grouped clear pieces, the cost bar, the sign-in card
    for rule in rules:
        assert rule.index("-webkit-backdrop-filter") > rule.index("backdrop-filter: var(--lens")


def test_fallbacks_reset_the_bend():
    for opener in (
        "@media (prefers-contrast: more), (prefers-reduced-transparency: reduce) {",
        "@supports not (color: light-dark",
        "@supports (-moz-appearance",
    ):
        block = CSS[CSS.rindex(opener) :]
        for token in ("--lens-clear:", "--lens-hero:"):
            assert token in block[: block.index("\n}\n")], (opener, token)


def test_nothing_blurs_and_the_floor_layer_turns_solid_where_glass_is_off():
    assert re.findall(r"blur\([^)]*\)", CSS) == ["blur(1px)", "blur(1px)"]  # only the support check (Phase 17)
    for opener in (
        "@media (prefers-contrast: more), (prefers-reduced-transparency: reduce) {",
        "@supports not (color: light-dark",
    ):
        block = CSS[CSS.rindex(opener) :]
        assert re.search(r"--glass-over: (var\(--slab\)|#ffffff);", block[: block.index("\n}\n")]), opener
