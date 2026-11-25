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
        assert "--lens: none;" in block[: block.index("\n}\n")], opener  # one token for the bend


def test_nothing_blurs_and_the_floor_layer_turns_solid_where_glass_is_off():
    assert re.findall(r"blur\([^)]*\)", CSS) == ["blur(1px)", "blur(1px)"]  # only the support check (Phase 17)
    for opener in (
        "@media (prefers-contrast: more), (prefers-reduced-transparency: reduce) {",
        "@supports not (color: light-dark",
    ):
        block = CSS[CSS.rindex(opener) :]
        assert re.search(r"--glass-over: (var\(--slab\)|#ffffff);", block[: block.index("\n}\n")]), opener


def test_the_floor_layer_is_on_the_pieces_words_pass_under():
    css = re.sub(r"/\*.*?\*/", "", CSS, flags=re.S)
    found = {
        " ".join(head.split()) for head, body in re.findall(r"([^{};]+)\{([^{}]*)\}", css) if "--glass-over)" in body
    }
    assert found == {
        ".topbar",
        ".topbar::before",
        ".topbar[open]",
        ".content:has(> .topbar)::before",  # the cost bar and its strip
        "table.jobs th",
        ".tip",
        ".sheet, dialog.ask",
    }


def test_panes_wear_the_drawn_edge_and_only_the_few_large_panes_and_the_card_under_the_pointer_bend():
    assert "--shadow: var(--pane-edge)," in CSS and "--shadow-raised: var(--pane-edge)," in CSS  # every pane and tile
    css = re.sub(r"/\*.*?\*/", "", CSS, flags=re.S)
    rules = [(" ".join(head.split()), body) for head, body in re.findall(r"([^{};]+)\{([^{}]*)\}", css)]
    assert {head for head, body in rules if "backdrop-filter: var(--lens" in body} == {  # nothing else bends
        ".rail::before, .dock > summary, :is(.list-cards .jobs tr, .tcard:not(.stale, .sortable-ghost)):hover",
        ".summary-page .panel, :is(.settings, .grouped) > section, section.found::before",  # few panes, measured
        ".topbar",
        "body > main::after",
    }  # (each with Safari's none after it: test_bend_always_has_the_safari_line_after_it)
    found = [body for head, body in rules if head == ".found"]  # the job page's box itself never bends: it would
    assert found and not any("backdrop-filter" in body for body in found)  # trap the fixed dialog inside it
    for card in (".jobs tr", ".tcard"):  # no shadow fade on cards passing under a resting pointer while scrolling
        moves = [body.split("transition:")[1] for head, body in rules if head == card and "transition:" in body]
        assert moves and not any("box-shadow" in move for move in moves), card


def test_the_sign_in_card_wears_the_panes_edge_and_its_field_has_no_tint():
    assert "--glass-hero-shadow: var(--pane-edge)," in CSS  # the same lit edge as every pane
    css = re.sub(r"/\*.*?\*/", "", CSS, flags=re.S)
    fields = re.findall(r"(?:^|\n)\.login input \{([^}]*)\}", css)
    assert fields and not any("background" in field for field in fields)  # clear, like every field
    assert any("text-shadow: inherit;" in field for field in fields)  # the dots take the words' edge (no inheriting)
    assert re.search(r"body > main \{ text-shadow: 0 0 1px rgb\(0 0 0", css)  # the card's words have one to give


def test_the_ring_catches_light_at_two_corners_and_shows_on_a_pale_picture():
    rim = CSS[CSS.index("  --rim: ") : CSS.index(";", CSS.index("  --rim: "))]
    assert "radial-gradient(220px 150px at 0 0, #ffffff" in rim  # the top-left arc, white
    assert "radial-gradient(200px 130px at 100% 100%, light-dark(#ffffff" in rim  # the bottom-right arc
    assert "linear-gradient(light-dark(rgb(30 40 50 / 30%), rgb(255 255 255 / 22%)) 0 0)" in rim  # grey base in light
    css = re.sub(r"/\*.*?\*/", "", CSS, flags=re.S)
    rings = re.findall(r"inset: -1px; padding: (\d)px;[^}]*background: var\(--rim\); opacity: ([\d.]+);", css)
    assert rings == [("2", "0.92"), ("2", "0.92")]  # every ring (the edge-light rule and the panels'): 2 px, strong
    for token in ("--shadow:", "--shadow-raised:"):  # the dark companion line just outside the white corners
        body = css[css.index(token) : css.index(";", css.index(token))]
        assert "0 0 0 1px light-dark(rgb(0 0 0 / 22%), rgb(0 0 0 / 30%))" in body, token


def test_no_square_or_solid_pieces_in_the_glass():
    css = re.sub(r"/\*.*?\*/", "", CSS, flags=re.S)
    rules = dict((" ".join(head.split()), body) for head, body in re.findall(r"([^{};]+)\{([^{}]*)\}", css))
    assert "border-radius: var(--radius-s)" in rules[".stacked > fieldset"]  # not the browser's square groove
    assert "box-shadow: var(--pane-edge)" in rules[".stacked > fieldset"]
    assert "background: var(--lift)" in rules["button:disabled"] and "--sunken" not in rules["button:disabled"]
    assert "box-shadow: var(--pane-edge)" in rules[".rows li:hover"]
