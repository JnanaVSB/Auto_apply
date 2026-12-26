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


def test_every_url_is_a_file_here():
    assert all((STATIC / name).is_file() for name in re.findall(r'url\("?([^")]+)', CSS))
