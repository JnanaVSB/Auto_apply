"""The liquid-glass bend: one filter on every page, nothing the safety header forbids, and the CSS fallbacks."""

import re
from pathlib import Path

from helpers import log_in

from app.web import security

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


def test_safety_header_is_unchanged_and_strict(client):
    csp = security.SAFETY_HEADERS["Content-Security-Policy"]
    assert client.get("/login").headers["Content-Security-Policy"] == csp
    assert "style-src 'self'" in csp and "script-src 'self'" in csp and "unsafe" not in csp


def test_bend_always_has_the_safari_line_after_it():
    rules = [r for r in re.findall(r"\{([^{}]*)\}", CSS) if "backdrop-filter: var(--lens" in r]
    assert len(rules) >= 6
    for rule in rules:
        assert rule.index("-webkit-backdrop-filter") > rule.index("backdrop-filter: var(--lens")


def test_fallbacks_reset_the_bend():
    for opener in (
        "@media (prefers-contrast: more), (prefers-reduced-transparency: reduce) {",
        "@supports not (color: light-dark",
        "@supports (-moz-appearance",
    ):
        block = CSS[CSS.rindex(opener) :]
        assert "--lens-deep:" in block[: block.index("\n}\n")]
