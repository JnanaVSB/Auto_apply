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
        ".topbar",  # browsers that cannot tell when the bar is stuck
        ".topbar::after",  # the cost bar once it is stuck over the page, closed or open
        ".content:has(> .topbar)::before",  # the cost bar's strip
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
    layers = re.findall(r"(radial|linear)-gradient\((\S+ \S+ at [^,]+|light-dark)", rim)
    assert [kind for kind, _ in layers] == ["radial", "radial", "linear"]  # two arcs over a flat base
    assert [where for _, where in layers[:2]] == ["220px 150px at 0 0", "200px 130px at 100% 100%"]  # the two corners
    assert layers[2][1] == "light-dark"  # the base differs in light (grey, so white shows on a pale picture)
    css = re.sub(r"/\*.*?\*/", "", CSS, flags=re.S)
    rings = re.findall(r"padding: (\d)px;[^}]*background: var\(--rim\);", css)
    assert rings == ["2"]  # one rule draws every ring (the panels' too), 2 px wide
    ring = css[css.index("background: var(--rim)") :]
    assert "transition" not in ring[: ring.index("}")]  # no hover brightening to animate on every passing card
    for token in ("--shadow:", "--shadow-raised:"):  # the dark companion line just outside the white corners
        assert "var(--pane-outline)" in css[css.index(token) : css.index(";", css.index(token))], token


def test_the_bend_on_the_large_panes_needs_a_pointer_and_a_wide_window_and_stays_few():
    css = re.sub(r"/\*.*?\*/", "", CSS, flags=re.S)
    gate = "@media (width >= 70rem) and (hover: hover) {\n  .summary-page .panel, :is(.settings, .grouped) > section,"
    assert gate in css  # phones and touch screens: the ring alone, like the cards
    # measured with these counts (phase-19-G1.md): measure again before raising either
    assert (WEB / "templates" / "settings.html").read_text().count("<section") <= 15
    panels = re.findall(r'class="panel[ "]', (WEB / "templates" / "summary.html").read_text())
    assert len(panels) <= 6  # five panes and the figure tile (drawn four times)


def test_no_square_or_solid_pieces_and_both_stop_forms_share_their_layout():
    css = re.sub(r"/\*.*?\*/", "", CSS, flags=re.S)
    rules = {}
    for head, body in re.findall(r"([^{};]+)\{([^{}]*)\}", css):
        rules.setdefault(" ".join(head.split()), []).append(body)
    assert "border-radius: var(--radius-s)" in rules[".stacked > fieldset"][0]  # not the browser's square groove
    assert any("background: var(--lift)" in body for body in rules["button:disabled"])  # a clear capsule
    assert not any("--sunken" in body for body in rules["button:disabled"])
    assert "box-shadow: var(--pill-edge)" in rules[".rows li:hover"][0]  # a short row: the small pieces' edge
    assert "display: flex" in rules[".run > form"][0] and "#score-progress > form" not in css  # Collect's Stop too
    assert "color: var(--ink-muted)" in rules[".run > form button:disabled"][0]  # "Stopping…" stays readable
    assert "box-shadow: inset" in rules[".run-bar"][0]  # the track's recess on the element: every engine


def test_a_panes_body_is_clear_with_no_white_wash_inside():
    css = re.sub(r"/\*.*?\*/", "", CSS, flags=re.S)
    edge = css[css.index("--pane-edge:") : css.index(";", css.index("--pane-edge:"))]
    assert re.findall(r"inset ([^,]*?) light-dark", edge) == ["1px 1px 0", "-1px -1px 0"]  # two 1 px lines, no wash
    glows = [int(size) for size in re.findall(r"inset 0 0 (\d+)px light-dark\(rgb\(255 255 255", css)]
    assert glows and max(glows) <= 3  # the white glows at the rim stay within 3 px of the edge
    assert "--glass: light-dark(transparent," in css  # light mode: no tint at all in a pane's body


def test_the_cost_bar_is_clear_glass_with_the_ring_until_it_sticks_over_the_page():
    css = re.sub(r"/\*.*?\*/", "", CSS, flags=re.S)
    ring = css[: css.index("background: var(--rim)")]
    assert ".topbar," in ring[ring.rindex("@supports (mask-composite") :]  # it wears the lit ring like every pane
    assert re.search(r"\n\.topbar \{ position: relative;", css)  # below 40rem (not sticky) the ring sits on the bar
    clear = re.search(r"@supports \(container-type: scroll-state\) \{\s*\.topbar \{([^}]*)\}", css)[1]
    assert "background: var(--glass);" in clear  # clear (the tiles' tint), closed or open: no [open] fill any more
    assert ".topbar[open]" not in css
    stuck = re.search(r"@container scroll-state\(stuck: top\) \{\s*\.topbar::after \{([^}]*)\}", css)[1]
    assert "background: var(--glass-over);" in stuck  # the floor colour only once the page's words pass under it
    bar = re.search(r"\.topbar \{ position: sticky;([^}]*)\}", css)[1]
    assert "overflow" not in bar and "max-height" not in bar  # the bar does not scroll, so its ring stays on it...
    assert re.search(r"\.topbar > table \{ max-height: [^;]+; overflow-y: auto; \}", css)  # ...its table does


def test_the_phone_layout_hides_what_needs_a_computer_and_only_on_pages_through_the_phone_address():
    css = re.sub(r"/\*.*?\*/", "", CSS, flags=re.S)
    assert "\n.phone-only { display: none; }\n" in css
    hide = r"@media \(width < 40rem\) \{\s*\.computer-only \{ display: none; \}"
    show = r"\s*\.phone-only \{ display: revert; \}\s*\}"
    assert re.search(hide + show, css)  # the phone layout's own width (the bottom bar takes over below it)
    template = (WEB / "templates" / "form.html").read_text()
    marked = [line for line in template.splitlines() if "computer-only" in line or "phone-only" in line]
    # the two buttons, their notes and the one line said in their place, in each part; and "Do this on a computer"
    mark = '  {% else %}<div class="phone-only">{{ post("computer", "Do this on a computer", {"value": "1"}) }}</div>'
    assert len(marked) == 7 and marked.pop(-1) == mark + "{% endif %}"
    assert "{% if markable %}" in template and "markable=request.state.remote and" in (WEB / "submit.py").read_text()
    for line in marked:  # every mark only on a page that came through the phone address
        first = min(found for found in (line.find("computer-only"), line.find("phone-only")) if found >= 0)
        assert -1 < line.find("{% if remote") < first, line
