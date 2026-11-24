"""The first dashboard password made in the browser: the setup code, this-computer-only checks and the one stored row,
with a throwaway database, fake passwords and a fake setup code."""

import html
import logging
from contextlib import ExitStack, closing

import httpx
import pytest
from fastapi.testclient import TestClient
from helpers import ADDRESS, PASSWORD, log_in

from app import db
from app.fetch import Fetcher
from app.web import first_password, main, preparer, security

PATH, CODE = first_password.PATH, "fake-setup-code-123"
NEW = "fake first passphrase"  # noqa: S105 (fake value, tests only)
OTHER = "another fake passphrase"  # noqa: S105 (fake value, tests only)
SHORT = "short fake"  # noqa: S105 (fake value, tests only)
MISTYPED = "fake first passphrasE"  # noqa: S105 (fake value, tests only)
LOOPBACK = ("127.0.0.1", 50000)  # TestClient's own default client address is "testclient"
PHONE, HOST = "https://laptop.tail0000.ts.net", "laptop.tail0000.ts.net"
THROUGH_SERVE = {"base_url": f"http://{HOST}", "headers": {"Host": HOST, "Tailscale-User-Login": "person@example.com"}}
WRONG_CODE = "That setup code is not right. Use the one printed in the terminal where you started the dashboard."


@pytest.fixture
def start(data_dir, clock, web, monkeypatch):
    """The dashboard at a first start (no password stored), seen from this computer; `start()` builds it."""
    monkeypatch.setattr(preparer.Preparer, "wake", lambda self: None)
    with closing(db.connect(data_dir)) as conn, conn:
        conn.execute("DELETE FROM dashboard_login")
    with ExitStack() as running:

        def build(setup_code=CODE, phone_address=""):
            app = main.create_app(
                data_dir,
                security.Logins(clock=clock),
                lambda: Fetcher(httpx.MockTransport(web)),
                phone_address=phone_address,
                setup_code=setup_code,
            )
            return running.enter_context(TestClient(app, base_url=ADDRESS, client=LOOPBACK))

        yield build


@pytest.fixture
def laptop(start):
    return start()


def other(laptop, **options):
    """Another client of the same running dashboard (its database belongs to that thread)."""
    client = TestClient(laptop.app, **{"base_url": ADDRESS} | options)
    client.portal = laptop.portal
    return client


def send(client, code=CODE, password=NEW, again=None, **options):
    data = {"code": code, "password": password, "password_again": password if again is None else again}
    return client.post(PATH, data=data, follow_redirects=False, **options)


def stored(data_dir):
    with closing(db.connect(data_dir)) as conn:
        return [row[0] for row in conn.execute("SELECT password_hash FROM dashboard_login")]


def test_the_right_code_and_a_good_password_store_it_once_and_close_the_page(laptop, data_dir):
    response = send(laptop)
    assert (response.status_code, response.headers["location"]) == (303, "/login")
    assert NEW not in response.headers["location"]
    hashes = stored(data_dir)
    assert len(hashes) == 1 and security.password_matches(NEW, hashes[0])
    assert laptop.app.state.setup_code is None
    assert laptop.get(f"{PATH}?code={CODE}", follow_redirects=False).headers["location"] == "/login"
    assert "auto_apply dashboard" in laptop.get("/login").text  # the login page now, no automatic sign-in
    assert log_in(laptop, NEW).status_code == 303


def test_a_second_press_stores_nothing_more(laptop, data_dir):
    send(laptop)
    response = send(laptop, OTHER)
    assert (response.status_code, response.headers["location"]) == (303, "/login")
    hashes = stored(data_dir)
    assert len(hashes) == 1 and security.password_matches(NEW, hashes[0])


def test_a_password_stored_while_this_one_was_hashed_is_kept(laptop, data_dir, monkeypatch):
    real = security.hash_password

    def other_press_first(password):  # two presses at once: the other one's row lands during this slow hash
        with closing(db.connect(data_dir)) as conn, conn:
            conn.execute(first_password.SAVE_FIRST, (real(PASSWORD), "then"))
        return real(password)

    monkeypatch.setattr(security, "hash_password", other_press_first)
    response = send(laptop)
    assert response.status_code == 409 and first_password.TAKEN in response.text
    assert 'action="/login"' in response.text and NEW not in response.text and CODE not in response.text
    hashes = stored(data_dir)
    assert len(hashes) == 1 and security.password_matches(PASSWORD, hashes[0])
    assert laptop.get(PATH, follow_redirects=False).headers["location"] == "/login"  # the warning shows once


def test_the_insert_never_replaces_a_stored_password(conn):
    conn.execute("DELETE FROM dashboard_login")
    with conn:
        assert conn.execute(first_password.SAVE_FIRST, ("first fake hash", "now")).rowcount == 1
    with conn:
        assert conn.execute(first_password.SAVE_FIRST, ("second fake hash", "now")).rowcount == 0
    assert conn.execute("SELECT password_hash FROM dashboard_login").fetchall() == [("first fake hash",)]


def test_the_right_code_in_the_address_goes_into_a_hidden_box(laptop):
    page = laptop.get(f"{PATH}?code={CODE}").text
    assert f'<input type="hidden" name="code" value="{CODE}">' in page
    assert 'autocomplete="new-password"' in page and "Setup code (printed in the terminal)" not in page
    assert "Step 1 of 7: Create your password" in page


@pytest.mark.parametrize(
    "password", ["fake long passphrase " * 1000, "fake pass\x00phrase words"], ids=["very long", "null character"]
)
def test_an_odd_but_allowed_password_is_stored_never_an_error_page(laptop, data_dir, password):
    response = send(laptop, password=password)
    assert (response.status_code, response.headers["location"]) == (303, "/login")
    hashes = stored(data_dir)
    assert len(hashes) == 1 and security.password_matches(password, hashes[0])


@pytest.mark.parametrize("address", [PATH, f"{PATH}?code=wrong-fake-code", f"{PATH}?code={CODE}x"])
def test_without_the_right_code_the_page_asks_for_it(laptop, address):
    page = laptop.get(address).text
    assert "Setup code (printed in the terminal)" in page and 'type="hidden"' not in page
    assert CODE not in page and "wrong-fake-code" not in page


@pytest.mark.parametrize(
    "code",
    ["", "wrong-fake-code", CODE[:-1], f"{CODE}x", CODE + "a" * 90, "x" * 101, "fake-sétup-cödé-123", None],
    ids=["empty", "wrong", "one less", "one more", "right then long", "over-long", "non-English", "missing"],
)
def test_a_wrong_code_stores_nothing_and_is_never_shown(laptop, data_dir, code):
    data = {"password": NEW, "password_again": NEW} | ({} if code is None else {"code": code})
    response = laptop.post(PATH, data=data, follow_redirects=False)
    assert (response.status_code, WRONG_CODE in response.text) == (403, True)
    assert "Setup code (printed in the terminal)" in response.text and 'type="hidden"' not in response.text
    assert CODE not in response.text and NEW not in response.text
    assert code is None or code == "" or code not in response.text
    assert stored(data_dir) == [] and laptop.app.state.setup_code == CODE


@pytest.mark.parametrize(
    ("password", "again", "message"),
    [
        (SHORT, SHORT, "The dashboard password must be at least 12 characters."),
        ("abcdefghijklmnop", "abcdefghijklmnop", "The dashboard password is too easy to guess"),
        (NEW, MISTYPED, "The two passwords do not match."),
    ],
    ids=["short", "simple sequence", "not the same"],
)
def test_a_refused_password_says_why_and_keeps_the_right_code(laptop, data_dir, password, again, message):
    response = send(laptop, CODE, password, again)
    assert (response.status_code, message in response.text) == (400, True)
    assert password not in response.text and again not in response.text
    assert f'<input type="hidden" name="code" value="{CODE}">' in response.text
    assert stored(data_dir) == [] and laptop.app.state.setup_code == CODE


@pytest.mark.parametrize(
    ("phone_address", "options"),
    [
        (PHONE, THROUGH_SERVE | {"client": LOOPBACK}),
        ("", {"client": ("10.0.0.5", 1)}),
        ("", {}),
    ],
    ids=["phone address", "another computer", "unknown client"],
)
def test_the_page_is_for_this_computer_only(start, data_dir, phone_address, options):
    client = other(start(phone_address=phone_address), **options)
    for response in (client.get(f"{PATH}?code={CODE}"), send(client)):
        assert (response.status_code, "Page not found." in response.text, CODE in response.text) == (404, True, False)
    assert stored(data_dir) == [] and client.app.state.setup_code == CODE


@pytest.mark.parametrize(
    "mark",
    [{"Forwarded": "for=10.0.0.5"}, {"X-Real-IP": "10.0.0.5"}, {"Via": "1.1 proxy.example"}],
    ids=["forwarded", "x-real-ip", "via"],
)
def test_a_request_through_a_proxy_never_reaches_the_page(laptop, data_dir, mark):
    for response in (laptop.get(f"{PATH}?code={CODE}", headers=mark), send(laptop, headers=mark)):
        text = html.unescape(response.text)
        assert (response.status_code, main.NOT_TAILNET in text, CODE in text) == (403, True, False)
    assert stored(data_dir) == [] and laptop.app.state.setup_code == CODE


def test_without_a_setup_code_there_is_no_page(start, data_dir):
    laptop = start(setup_code=None)
    for response in (laptop.get(f"{PATH}?code={CODE}"), send(laptop)):
        assert (response.status_code, "Page not found." in response.text) == (404, True)
    assert stored(data_dir) == []


def test_once_a_password_is_stored_the_page_sends_to_login(laptop, data_dir):
    with closing(db.connect(data_dir)) as conn, conn:
        conn.execute(first_password.SAVE_FIRST, (security.hash_password(PASSWORD), "then"))
    for response in (laptop.get(f"{PATH}?code={CODE}", follow_redirects=False), send(laptop)):
        assert (response.status_code, response.headers["location"]) == (303, "/login")
    hashes = stored(data_dir)
    assert len(hashes) == 1 and security.password_matches(PASSWORD, hashes[0])


def test_login_sends_to_the_page_while_no_password_is_stored(laptop):
    for response in (laptop.get("/login", follow_redirects=False), log_in(laptop)):
        assert (response.status_code, response.headers["location"]) == (303, PATH)  # never with the code


def test_login_without_a_setup_code_still_says_how_to_set_a_password(start):
    laptop = start(setup_code=None)
    assert laptop.get("/login").status_code == 200
    response = log_in(laptop)
    assert response.status_code == 503
    assert "No dashboard password is set. Run: python -m app.web reset-password" in response.text


def test_neither_the_password_nor_the_code_is_logged(laptop, caplog):
    caplog.set_level(logging.DEBUG)
    send(laptop, code="wrong-fake-code")
    send(laptop, CODE, SHORT)
    send(laptop, CODE, NEW, MISTYPED)
    send(laptop)
    assert all(secret not in caplog.text for secret in (CODE, NEW, SHORT, MISTYPED, "wrong-fake-code"))


def test_a_form_sent_from_another_website_is_refused(laptop, data_dir):
    response = send(laptop, headers={"Origin": "http://attacker.example"})
    assert (response.status_code, "This page has expired" in response.text) == (403, True)
    assert stored(data_dir) == [] and laptop.app.state.setup_code == CODE
