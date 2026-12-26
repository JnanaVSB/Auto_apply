"""The Settings stylesheet: the one place that blurs, solid where glass is off, still under reduce motion, and hidden
parts stay hidden."""

import re
from pathlib import Path

STATIC = Path(__file__).parent.parent / "app" / "web" / "static"
CSS = re.sub(r"/\*.*?\*/", "", (STATIC / "settings.css").read_text(), flags=re.S)


def block(opener: str) -> str:
    rest = CSS[CSS.index(opener) :]
    return rest[: rest.index("\n}\n")]


def test_only_settings_blurs_and_safari_gets_its_line():
    others = [path.read_text() for path in STATIC.glob("*.css") if path.name != "settings.css"]
    assert all(set(re.findall(r"blur\([^)]*\)", css)) <= {"blur(1px)"} for css in others)  # support checks only
    assert "--settings-blur: blur(" in CSS
    assert "backdrop-filter: var(--settings-blur); -webkit-backdrop-filter: var(--settings-blur);" in CSS


def test_panels_are_solid_where_glass_is_off():
    for opener in (
        "@media (prefers-contrast: more), (prefers-reduced-transparency: reduce) {",
        "@supports not ((backdrop-filter: blur(1px)) or (-webkit-backdrop-filter: blur(1px))) {",
        "@supports not (color: light-dark",
    ):
        for token in ("panel: var(--surface)", "solid: var(--surface)", "blur: none"):
            assert f"--settings-{token};" in block(opener), opener


def test_every_token_is_defined_and_has_a_value_without_light_dark():
    assert set(re.findall(r"var\((--settings-[\w-]+)", CSS)) <= set(re.findall(r"(--settings-[\w-]+):", CSS))
    tokens = re.findall(r"(--[\w-]+):([^;]+);", block(".set-page {"))
    modal = {name for name, value in tokens if "light-dark(" in value}
    plain = block("@supports not (color: light-dark")
    assert modal and all(f"{name}:" in plain for name in modal)
    # nowhere but in the tokens (the one more is the support check itself)
    assert CSS.count("light-dark(") == sum(value.count("light-dark(") for _, value in tokens) + 1


def test_nothing_moves_or_fades_under_reduce_motion():
    moving = r"@media \(prefers-reduced-motion: no-preference\) \{.*?\n\}\n"
    assert "set-target 2s" in re.search(moving, CSS, flags=re.S)[0]
    assert not re.search(r"(animation|transition)\s*:(?!\s*none)", re.sub(moving, "", CSS, flags=re.S))


def test_hidden_stays_hidden_except_a_linked_setting_without_the_script():
    # !important: a hidden button (app.css shows every button) or label stays hidden
    assert ".set-page [hidden] { display: none !important; }" in CSS
    shown = next(rule for rule in CSS.split("}") if "{ display: block !important;" in rule)
    for part in (".set-panel[hidden]:has(:target)", ".set-form:has(:target)", ".set-form:target"):
        assert f".set-page:has(.set-find[hidden]) {part}" in shown, part  # the script shows the search
    assert CSS.count("display: block !important") == 1


def test_a_tab_with_nothing_to_fill_in_shows_no_save_until_something_waits():
    hidden = ".set-form:not(:has(.set-panel:not([hidden]) :is(input, select, textarea)))"
    assert f"{hidden}\n  :is(.set-save:has([data-save-count]:empty), .set-save-note) {{ display: none; }}" in CSS


def test_a_wide_table_scrolls_sideways_inside_its_panel():
    assert ".set-table { overflow-x: auto; }" in CSS
    assert ".set-table table { display: table;" in CSS  # app.css would make the table its own scrolling box


def test_the_phone_address_box_is_not_sized_as_a_number_box():
    assert '.set-control input[inputmode]:not([inputmode="url"]) { width: 6rem;' in CSS
    assert 'input[type="url"], input[inputmode="url"]) { width: 100%;' in CSS


def test_about_you_s_form_is_one_panel_and_its_number_boxes_keep_their_width():
    assert ".set-save, form.stacked) {\n  border:" in CSS  # in the panels' rule
    assert ".set-page > form.stacked { grid-template-columns: minmax(0, 40rem); max-width: none;" in CSS
    assert '.set-page input[type="number"]:where(:not(.stacked *)) { width: 6rem;' in CSS


def test_a_list_of_rows_keeps_its_numbers():
    assert ".set-page ol.set-rows { padding: 0; list-style: none; counter-reset: step; }" in CSS
    assert 'ol.set-rows .set-name::before { content: counter(step) ". "; }' in CSS


def test_the_export_status_lines_are_the_panel_s_and_an_empty_one_draws_no_box():
    assert ".set-rows > :is(form, .set-status) > p {" in CSS and ".set-status > ul {" in CSS
    assert ".set-rows:has(> .set-status):not(:has(> .set-status > *)) { display: none; }" in CSS
    # browsers drop a whole rule whose :has() holds another one
    assert not [rule for rule in re.findall(r":has\((?:[^()]|\([^()]*\))*\)", CSS) if ":has(" in rule[5:]]


def test_a_row_with_no_control_gives_its_words_the_panel():
    assert ".set-row:has(> .set-control:empty) { grid-template-columns: minmax(0, 1fr); }" in CSS
    assert ".set-row:has(> .set-control:empty) .set-text > * { max-width: 76ch; }" in CSS


def test_small_controls_grow_on_a_narrow_screen():
    narrow = block("@media (width < 48rem) {")
    for rule in (".set-seg span { min-height: 2.5rem; }", ":is(.crumb, .set-table) a {", ".set-more summary { padding"):
        assert rule in narrow


def test_the_styles_fetch_nothing():
    assert "url(" not in CSS and "@import" not in CSS  # no file to go missing, nothing asked of another site


def test_nothing_is_focused_behind_the_sticky_bars():
    every = ".set-page :is(a, button, input, select, textarea, summary):where(:not(.set-tabs *, .set-find *))"
    assert f"{every} {{\n  scroll-margin-top:" in CSS
    # the save bar's room is the page's: a text box scrolls to its typing cursor, past a margin of its own
    assert ":root { scroll-padding-bottom: 6rem; }" in CSS
    assert ".set-page .set-save button { scroll-margin-bottom: -6rem; }" in CSS  # the bar's own buttons never jump
    assert ":root { scroll-padding-bottom: 11rem; }" in block("@media (width < 40rem) {")
    assert "scroll-margin-bottom: -11rem;" in block("@media (width < 40rem) {")


def test_on_general_the_form_s_box_goes_so_its_save_bar_stays_in_reach():
    assert ".set-form:not(:has(.set-panel:not([hidden]))) { display: contents; }" in CSS
