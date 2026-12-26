"""The Look section on Settings: colours, mode and background picture kept in this browser's cookie, put on every
page's <html>, refused without the safety token or with a value not in the lists."""

import re

import pytest
from helpers import add_job, csrf, log_in

from app import config
from app.web import background, look, main

PINES = ' data-field="pines" data-ink="dark"'  # the default picture; every signed-in page names its picture
PLAIN = f'<html lang="en"{PINES}>'  # Teal, chosen on purpose: the stylesheet's own colours
FRESH = f'<html lang="en" data-palette="G"{PINES}>'  # nothing chosen yet


@pytest.fixture
def client(client, conn):
    with conn:
        add_job(conn, "ML Intern")
    log_in(client)
    return client


def choose(client, scheme, mode, picture="pines", token=True):
    """Posts the Look form; picture=None leaves that field out, as a form from before the picture choice would."""
    form = {"scheme": scheme, "mode": mode} | ({"picture": picture} if picture is not None else {})
    form |= {"csrf_token": csrf(client)} if token else {}
    return client.post("/look", data=form, follow_redirects=False)


def test_the_look_is_kept_and_every_page_carries_it(client):
    reply = choose(client, "E", "dark")
    assert reply.status_code == 303 and reply.headers["location"] == "/settings?look=changed#look"
    cookie = reply.headers["set-cookie"]
    assert cookie.startswith(f"{look.LOOK_COOKIE}=E.dark.pines;") and "Max-Age=31536000" in cookie
    assert "Path=/" in cookie and "HttpOnly" in cookie and "SameSite=lax" in cookie and "Secure" not in cookie
    for page in ("/", "/ready", "/jobs/1", "/settings", "/nowhere", "/login"):
        assert f'<html lang="en" data-palette="E" data-theme="dark"{PINES}>' in client.get(page).text, page
    assert not config.CONFIG_PATH.exists()  # the settings file is never written


@pytest.mark.parametrize(
    ("scheme", "mode", "html"),
    [("today", "auto", PLAIN), ("A", "auto", f'<html lang="en" data-palette="A"{PINES}>'),
     ("today", "light", f'<html lang="en" data-theme="light"{PINES}>')],
)  # fmt: skip
def test_a_fresh_browser_gets_g_and_the_stylesheets_own_look_adds_nothing(client, scheme, mode, html):
    assert FRESH in client.get("/").text  # nothing chosen yet
    choose(client, scheme, mode)
    assert html in client.get("/").text


@pytest.mark.parametrize(
    ("scheme", "mode", "picture"),
    [("H", "auto", "pines"), ("a", "dark", "pines"), ("today", "dim", "pines"), ("A", "Dark", "pines"), ("", "", ""),
     ("A.dark", "dark", "pines"), ("A", "dark.x", "pines"), ("A", "dark", "Pines"), ("A", "dark", "own"),
     ("A", "dark", "auto"), ("A", "dark", "pines.x"), ("A", "dark", ""), ("A", "dark", None)],
)  # fmt: skip
def test_a_value_not_in_the_lists_is_refused(client, scheme, mode, picture):
    reply = choose(client, scheme, mode, picture)
    assert reply.status_code == 400 and "set-cookie" not in reply.headers


def test_the_look_needs_the_safety_token(client):
    reply = choose(client, "A", "dark", token=False)
    assert reply.status_code == 403 and "set-cookie" not in reply.headers


@pytest.mark.parametrize(
    "value",
    ["", "E", "E.", ".dark", "e.dark", "E.Dark", "E dark", "E.dark.x", '"><b>.dark', "E.dark.", "E.dark.Pines",
     "E.dark.own", "E.dark.pines.x", "E.dark.pines.", ".dark.pines", "E.dark.login-ink.webp"],
)  # fmt: skip
def test_a_damaged_cookie_gives_the_defaults(client, value):
    client.cookies.set(look.LOOK_COOKIE, value)
    assert FRESH in client.get("/").text


def test_a_cookie_from_before_the_picture_choice_still_counts(client):
    client.cookies.set(look.LOOK_COOKIE, "E.dark")
    assert f'<html lang="en" data-palette="E" data-theme="dark"{PINES}>' in client.get("/").text
    assert '<option value="pines" selected>' in client.get("/settings").text


def test_a_chosen_picture_is_on_every_page_with_its_words_colour(client):
    choose(client, "G", "auto", "lake")
    for page in ("/", "/ready", "/jobs/1", "/settings", "/nowhere", "/login"):
        assert '<html lang="en" data-palette="G" data-field="lake" data-ink="dark">' in client.get(page).text, page
    choose(client, "today", "light", "mountains")  # the one pair of files: the mode picks, so no fixed ink
    assert '<html lang="en" data-theme="light" data-field="mountains" data-ink="mode">' in client.get("/").text
    choose(client, "today", "light", "ink")
    assert '<html lang="en" data-theme="light" data-field="ink" data-ink="dark">' in client.get("/").text


def test_the_own_picture_wins_while_it_is_set_and_the_choice_waits(client, data_dir):
    folder = data_dir / background.FOLDER
    folder.mkdir()
    (folder / "own.jpg").write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 200)  # made up: only its first bytes matter
    choose(client, "G", "auto", "storm")
    for page in ("/", "/settings"):
        text = client.get(page).text
        assert '<html lang="en" data-palette="G" data-own-field data-ink="dark">' in text and "data-field" not in text
    settings = client.get("/settings").text
    assert '<option value="storm" selected>' in settings  # the choice is kept for this browser
    assert "Your own picture is showing instead of the one chosen here" in settings and "Remove my picture" in settings
    (folder / "own.jpg").unlink()  # as Remove does
    assert '<html lang="en" data-palette="G" data-field="storm" data-ink="dark">' in client.get("/").text
    assert "Your own picture is showing instead" not in client.get("/settings").text


def test_every_listed_picture_has_its_rules_in_the_stylesheet():
    """A key with no rule would show the floor colour alone (a rule naming a missing file fails the static-files
    test); the first key is the default, the only pair of files is the mountains, and every other picture is dark."""
    css = (main.HERE / "static" / "app.css").read_text()
    assert next(iter(look.PICTURES)) == "pines" and look.DEFAULT_LOOK == ("G", "auto", "pines", "faint")
    for key, picture in look.PICTURES.items():
        rules = re.findall(rf':root\[data-field="{key}"\] \{{ --field: url\("([^"]+)"\)', css)
        if key == "mountains":
            assert picture.ink == "mode" and rules == []  # the stylesheet's own pair, picked by the mode rules
        else:
            assert picture.ink == "dark"
            assert [path.endswith("-phone.webp") for path in rules] == [False, True], key  # the file, its phone copy


def test_settings_shows_the_look_in_use_and_confirms_only_a_change(client):
    text = client.get("/settings").text
    assert '<option value="G" selected>' in text and 'name="mode" value="auto" checked>' in text
    assert 'value="G" selected>G · Forest and ochre (default)<' in text and ">Teal<" in text
    assert 'value="pines" selected>Pines in fog (default)<' in text and "Background picture" in text
    assert "Look saved for this browser." not in text and "Your own picture is showing instead" not in text
    text = client.get(choose(client, "C", "light", "mist").headers["location"]).text
    assert '<option value="C" selected>' in text and 'name="mode" value="light" checked>' in text
    assert '<option value="mist" selected>' in text
    assert "Look saved for this browser." in text and "Saved." not in text


@pytest.mark.parametrize(
    ("tint", "cookie", "attribute"),
    [("none", "E.dark.pines.none", ' data-tint="none"'), ("faint", "E.dark.pines", ""),
     ("medium", "E.dark.pines.medium", ' data-tint="medium"'),
     ("strong", "E.dark.pines.strong", ' data-tint="strong"')],
)  # fmt: skip
def test_the_tile_tint_is_kept_and_every_page_carries_it(client, tint, cookie, attribute):
    reply = client.post("/look", data={"scheme": "E", "mode": "dark", "picture": "pines", "tint": tint,
                                       "csrf_token": csrf(client)}, follow_redirects=False)  # fmt: skip
    assert reply.status_code == 303 and reply.headers["set-cookie"].startswith(f"{look.LOOK_COOKIE}={cookie};")
    for page in ("/", "/settings", "/login"):  # the default (faint, today's look) adds nothing
        assert f'<html lang="en" data-palette="E" data-theme="dark"{attribute}{PINES}>' in client.get(page).text, page
    assert f'<option value="{tint}" selected>' in client.get("/settings").text


def test_a_cookie_from_before_the_tint_keeps_its_look_with_the_faint_tint(client):
    client.cookies.set(look.LOOK_COOKIE, "E.dark.lake")
    page = client.get("/settings").text
    assert '<html lang="en" data-palette="E" data-theme="dark" data-field="lake" data-ink="dark">' in page
    assert '<option value="faint" selected>' in page


@pytest.mark.parametrize("value", ["E.dark.pines.x", "E.dark.pines.", "E.dark.pines.None", "E.dark.pines.none.x",
                                   "E.dark.pines.faint.", 'E.dark.pines."><b>'])  # fmt: skip
def test_an_unknown_or_damaged_tint_gives_the_defaults(client, value):
    client.cookies.set(look.LOOK_COOKIE, value)
    assert FRESH in client.get("/").text


@pytest.mark.parametrize("tint", ["", "None", "dark", "faint.x", "light"])
def test_a_tint_not_in_the_list_is_refused(client, tint):
    reply = client.post("/look", data={"scheme": "E", "mode": "dark", "picture": "pines", "tint": tint,
                                       "csrf_token": csrf(client)}, follow_redirects=False)  # fmt: skip
    assert reply.status_code == 400 and "set-cookie" not in reply.headers


def test_each_tint_has_its_rule_and_the_fallbacks_still_win():
    css = (main.HERE / "static" / "app.css").read_text()
    rules = dict(re.findall(r':root\[data-tint="(\w+)"\] \{ --glass: ([^;]+); \}', css))
    assert rules == {"none": "transparent", "medium": "light-dark(transparent, rgb(0 0 0 / 18%))",
                     "strong": "light-dark(transparent, rgb(0 0 0 / 28%))"}  # fmt: skip
    assert set(rules) | {"faint"} == set(look.TINTS)  # faint is the stylesheet's own --glass
    assert "--glass: light-dark(transparent, rgb(0 0 0 / 9%));" in css
    # no weightier variant could outrank the fallbacks unseen: the only other one is None's picture rule, below
    assert css.count(":root[data-tint") == 3 + NONE_CLEARS.count(":root[data-tint")
    first = css.index(':root[data-tint="none"]')  # before every fallback that turns the glass solid
    assert first < css.index("--glass: #ffffff;") and first < css.index("--glass: var(--slab);")


NONE_CLEARS = """@media not ((prefers-contrast: more) or (prefers-reduced-transparency: reduce)) {
  :root[data-tint="none"], :root[data-tint="none"][data-field] { --scrim: light-dark(transparent, transparent); }
}"""


def test_none_shows_the_picture_without_its_dimming_and_the_other_tints_keep_it():
    css = (main.HERE / "static" / "app.css").read_text()
    assert NONE_CLEARS in css  # kept out of the plain fallbacks; old browsers drop it as they drop every dimming
    # the per-picture dimmings weigh :root plus one attribute; None's second selector adds one more, so it wins by
    # weight wherever it is written, and the mode's own dimming on :root alone loses to the first
    dimmed = re.findall(r'^:root\[data-field="(\w+)"\] \{[^}]*--scrim:', css, re.M)
    assert sorted(dimmed) == ["clouds", "ice", "river"]
    assert re.findall(r"--scrim:[^;]+;", css) == [
        "--scrim: light-dark(transparent, rgb(0 0 0 / 16%));",
        "--scrim: light-dark(transparent, transparent);",
        "--scrim: light-dark(transparent, rgb(0 0 0 / 56%));",
        "--scrim: light-dark(transparent, rgb(0 0 0 / 43%));",
        "--scrim: light-dark(transparent, rgb(0 0 0 / 24%));",
    ]  # Faint, Medium and Strong, the own picture and the fallbacks never touch it
    assert not re.search(r"data-own-field[^{]*\{[^}]*--scrim", css)


def test_the_none_words_say_it_clears_the_dimming_too(client):
    assert look.TINTS["none"] == (
        "None: the picture as it is, without its dimming (words straight on a bright picture are harder to read)"
    )
    page = client.get("/settings").text
    assert "None also shows the picture without its dimming" in page and look.TINTS["none"] in page


def test_a_two_part_cookie_gets_the_default_picture_and_tint(client):
    client.cookies.set(look.LOOK_COOKIE, "E.dark")
    page = client.get("/settings").text
    assert f'<html lang="en" data-palette="E" data-theme="dark"{PINES}>' in page
    assert '<option value="faint" selected>' in page
