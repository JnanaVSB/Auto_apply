"""Dashboard login and safety checks, with a throwaway database, a fake clock and the fake keychain."""

import hashlib
import json
import re
import threading
from contextlib import closing

import pytest
from helpers import PASSWORD, add_job, csrf, log_in

from app import collect, db
from app.config import Config
from app.web import __main__ as web_command
from app.web import background, main, security


def test_password_hash_is_salted_and_never_holds_the_password():
    first, second = security.hash_password(PASSWORD), security.hash_password(PASSWORD)
    assert first != second and PASSWORD not in first
    assert security.password_matches(PASSWORD, first)
    assert not security.password_matches(PASSWORD + "!", first)


def test_pages_need_a_login(client):
    assert client.get("/", follow_redirects=False).headers["location"] == "/login"
    assert client.get("/", headers={"HX-Request": "true"}).headers["HX-Redirect"] == "/login"
    assert client.get("/static/app.css").status_code == 200


def test_right_password_logs_in_with_a_safe_cookie(client):
    response = log_in(client)
    assert (response.status_code, response.headers["location"]) == (303, "/welcome/1")  # a new database: setup first
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    assert "<h1>Jobs</h1>" in client.get("/").text


def test_a_new_login_gets_a_new_session(client):
    log_in(client)
    first = client.cookies[security.COOKIE]
    log_in(client)
    assert client.cookies[security.COOKIE] != first


def test_wrong_passwords_lock_login_for_15_minutes(client, clock):
    for _ in range(security.MAX_WRONG - 1):
        assert "Wrong password." in log_in(client, "wrong guess").text
    response = log_in(client, "wrong guess")
    assert (response.status_code, "Try again in 15 minute(s)" in response.text) == (429, True)
    assert log_in(client).status_code == 429  # even the right password, while locked
    clock.now += security.LOCKOUT_SECONDS
    assert log_in(client).status_code == 303


def test_a_session_ends_after_30_idle_minutes(client, clock):
    log_in(client)
    clock.now += security.IDLE_SECONDS - 60
    assert client.get("/", follow_redirects=False).status_code == 200
    clock.now += security.IDLE_SECONDS + 1
    assert client.get("/", follow_redirects=False).status_code == 303


def test_the_plugin_sees_a_login_only_while_the_dashboard_was_used_in_the_last_5_minutes(client, clock):
    log_in(client)
    logins = client.app.state.logins
    clock.now += security.PLUGIN_ACTIVE_SECONDS - 1
    assert logins.live(security.PLUGIN_ACTIVE_SECONDS)
    clock.now += 2
    assert not logins.live(security.PLUGIN_ACTIVE_SECONDS)
    # the dashboard's own 30-minute session is untouched: a request at 6 minutes idle still works, and wakes the plugin
    assert client.get("/", follow_redirects=False).status_code == 200
    assert logins.live(security.PLUGIN_ACTIVE_SECONDS)


def test_the_plugin_can_be_asked_about_the_dashboard_s_own_30_minutes(client, clock):
    log_in(client)
    logins = client.app.state.logins
    clock.now += security.IDLE_SECONDS - 1
    assert logins.live(security.IDLE_SECONDS) and not logins.live(security.PLUGIN_ACTIVE_SECONDS)
    clock.now += 2
    assert not logins.live(security.IDLE_SECONDS)


def test_a_session_ends_after_12_hours_even_when_in_use(client, clock):
    log_in(client)
    for _ in range(security.MAX_SESSION_SECONDS // 1200):  # a page every 20 minutes for 12 hours
        clock.now += 1200
        assert client.get("/", follow_redirects=False).status_code == 200
    clock.now += 1200
    assert client.get("/", follow_redirects=False).status_code == 303


def test_logout_ends_the_session(client):
    log_in(client)
    token = client.cookies[security.COOKIE]
    assert client.post("/logout", data={"csrf_token": csrf(client)}, follow_redirects=False).status_code == 303
    client.cookies.set(security.COOKIE, token)  # an old cookie no longer works
    assert client.get("/", follow_redirects=False).status_code == 303


@pytest.mark.parametrize(
    ("form", "headers"),
    [
        ({}, {}),  # no anti-forgery token
        ({"csrf_token": "guessed"}, {}),
        ({"csrf_token": "OK"}, {"Origin": "https://evil.example"}),  # sent from another website
    ],
)
def test_changes_without_the_right_token_or_from_another_site_are_refused(client, form, headers):
    log_in(client)
    form = {name: csrf(client) if value == "OK" else value for name, value in form.items()}
    response = client.post("/logout", data=form, headers=headers)
    assert (response.status_code, "This page has expired" in response.text) == (403, True)
    assert client.get("/", follow_redirects=False).status_code == 200  # still logged in: nothing happened


def test_htmx_sends_the_token_in_a_header(client):
    log_in(client)
    assert 'hx-headers=\'{"X-CSRF-Token": "' in client.get("/").text
    response = client.post("/logout", headers={"X-CSRF-Token": csrf(client)}, follow_redirects=False)
    assert response.status_code == 303


def test_only_this_computers_address_is_served(client):
    response = client.get("/login", headers={"Host": "attacker.example:8765"})
    assert (response.status_code, "not allowed" in response.text) == (400, True)
    assert client.get("/login", headers={"Host": "localhost:8765"}).status_code == 200


def test_every_page_has_the_safety_headers(client):
    for response in (client.get("/login"), client.get("/", follow_redirects=False), client.get("/nowhere")):
        policy = response.headers["Content-Security-Policy"]
        assert "default-src 'none'" in policy and "script-src 'self'" in policy and "frame-ancestors 'none'" in policy
        assert "font-src 'self';" in policy
        assert response.headers["Referrer-Policy"] == "same-origin"
        assert response.headers["X-Content-Type-Options"] == "nosniff"


def test_too_much_form_data_is_refused(client):
    response = client.post("/login", content=b"password=" + b"x" * main.MAX_FORM_BYTES)
    assert response.status_code == 413 and "Too much data." in response.text  # elsewhere: the plain page


def test_unexpected_errors_show_one_line_and_no_details(client, monkeypatch, caplog):
    def broken(*args):
        raise ValueError("private job text")

    monkeypatch.setattr(security, "password_matches", broken)
    response = log_in(client)
    assert response.status_code == 500 and "Something went wrong (ValueError)" in response.text
    assert "private job text" not in response.text + caplog.text and "Traceback" not in response.text


def test_missing_page_says_so(client):
    log_in(client)
    assert "Page not found." in client.get("/nowhere").text


@pytest.fixture
def command(data_dir, monkeypatch, capsys):
    """Run `python -m app.web` with typed password answers; never starts a real server or browser."""
    served = []
    monkeypatch.setattr(web_command, "load_config", lambda: Config(data_dir=data_dir))
    monkeypatch.setattr(web_command.uvicorn, "run", lambda app, **options: served.append(options))
    monkeypatch.setattr(web_command.threading, "Timer", lambda *args: type("T", (), {"start": lambda self: None})())
    monkeypatch.setattr(web_command, "_port_free", lambda port: True)  # never ask what runs on this computer

    def run(argv=(), answers=()):
        replies = iter(answers)
        monkeypatch.setattr(db.getpass, "getpass", lambda prompt: next(replies))
        return web_command.main(list(argv)), capsys.readouterr(), served

    return run


def test_start_serves_this_computer_only_without_a_request_log(command):
    code, output, served = command()
    assert (code, served[0]["host"], served[0]["access_log"]) == (0, "127.0.0.1", False)
    assert "http://127.0.0.1:8765" in output.out


def test_first_start_asks_in_the_terminal_with_the_option(command, data_dir):
    with closing(db.connect(data_dir)) as conn, conn:
        conn.execute("DELETE FROM dashboard_login")
    new = "another fake passphrase"
    code, output, served = command(["--password-in-terminal"], [new, new])
    assert (code, "Dashboard password saved." in output.out, len(served)) == (0, True, 1)
    assert "Setup code" not in output.out
    with closing(db.connect(data_dir)) as conn:
        assert security.password_matches(new, conn.execute("SELECT password_hash FROM dashboard_login").fetchone()[0])


def test_first_start_opens_the_password_page_with_a_new_code(command, data_dir, monkeypatch):
    with closing(db.connect(data_dir)) as conn, conn:
        conn.execute("DELETE FROM dashboard_login")
    apps, opened = [], []
    monkeypatch.setattr(web_command.uvicorn, "run", lambda app, **options: apps.append(app))
    timer = type("T", (), {"start": lambda self: None})()
    monkeypatch.setattr(web_command.threading, "Timer", lambda delay, call, args: opened.extend(args) or timer)
    exit_code, output, _ = command()  # no typed answers: a question in the terminal would fail the test
    setup_code = apps[0].state.setup_code
    assert (exit_code, len(apps), len(setup_code)) == (0, 1, 43)
    assert opened == [f"http://127.0.0.1:8765/setup/password?code={setup_code}"]
    assert output.out.count(setup_code) == 1 and "go to http://127.0.0.1:8765/setup/password and type" in output.out
    assert (
        "No browser on this computer? Stop with Ctrl+C and run: python -m app.web --password-in-terminal" in output.out
    )
    with closing(db.connect(data_dir)) as conn:
        assert conn.execute("SELECT 1 FROM dashboard_login").fetchone() is None


@pytest.mark.parametrize(
    ("answers", "message"),
    [(["short"], "dashboard password must be at least 12"), (["fake passphrase 1", "fake passphrase 2"], "match")],
)
def test_reset_password_refuses_weak_or_mistyped_passwords(command, data_dir, answers, message):
    code, output, served = command(["reset-password"], answers)
    assert (code, message in output.err, served) == (1, True, [])
    with closing(db.connect(data_dir)) as conn:  # the old password still works
        assert security.password_matches(
            PASSWORD, conn.execute("SELECT password_hash FROM dashboard_login").fetchone()[0]
        )


def test_reset_password_does_not_start_the_dashboard(command):
    code, output, served = command(["reset-password"], ["new fake passphrase", "new fake passphrase"])
    assert (code, served) == (0, [])


STILL_LINKED = "Browsers still linked: {}. If your password may have leaked, remove them in Settings → Browser plugin."
NEW_PASSWORD = ["new fake passphrase", "new fake passphrase"]


def pair_browsers(data_dir, *names):
    with closing(db.connect(data_dir)) as conn, conn:
        for name in names:
            conn.execute(
                "INSERT INTO paired_browsers (name, key_hash, added_on) VALUES (?, ?, 'then')",
                (name, f"hash of {name}"),
            )


def paired(data_dir):
    with closing(db.connect(data_dir)) as conn:
        return conn.execute("SELECT * FROM paired_browsers").fetchall()


def test_reset_password_says_how_many_browsers_are_still_linked_and_leaves_them(command, data_dir):
    pair_browsers(data_dir, "Laptop Chrome", "Work Chrome")
    before = paired(data_dir)
    code, output, _ = command(["reset-password"], NEW_PASSWORD)
    assert code == 0 and output.out.splitlines()[-1] == STILL_LINKED.format(2)
    assert "Laptop Chrome" not in output.out
    assert paired(data_dir) == before


def test_reset_password_says_nothing_more_with_no_browser_linked(command):
    code, output, _ = command(["reset-password"], NEW_PASSWORD)
    assert (code, output.out) == (0, "Dashboard password saved.\n")


def test_a_first_start_says_nothing_about_linked_browsers(command, data_dir):
    pair_browsers(data_dir, "Laptop Chrome")
    with closing(db.connect(data_dir)) as conn, conn:
        conn.execute("DELETE FROM dashboard_login")
    code, output, served = command(["--password-in-terminal"], NEW_PASSWORD)
    assert (code, len(served), "still linked" in output.out) == (0, 1, False)


def test_a_refused_password_says_nothing_about_linked_browsers(command, data_dir):
    pair_browsers(data_dir, "Laptop Chrome")
    code, output, _ = command(["reset-password"], ["short"])
    assert (code, "still linked" in output.out + output.err) == (1, False)


def test_a_second_dashboard_is_refused(command, data_dir):
    with closing(collect.lock(data_dir, web_command.DASHBOARD_LOCK)):
        code, output, served = command()
    assert (code, "already running in another window" in output.err, served) == (1, True, [])


def test_dashboard_waits_for_a_running_collection(command, data_dir):
    with closing(collect.lock(data_dir)):
        code, output, _ = command()
    assert (code, "A collection is running" in output.err) == (1, True)


def test_address_number_in_use_suggests_another(command, monkeypatch):
    monkeypatch.setattr(web_command, "_port_free", lambda port: False)
    code, output, served = command(["--port", "9000"])
    assert (code, "python -m app.web --port 9001" in output.err, served) == (1, True, [])


def test_start_without_a_database_points_to_setup(command, data_dir):
    (data_dir / db.DB_FILE).unlink()
    code, output, served = command()
    assert (code, "python -m app.db setup" in output.err, served) == (1, True, [])


def test_start_with_the_keychain_entry_missing_says_how_to_recover(command, fake_keychain):
    fake_keychain.store.clear()
    code, output, served = command()
    assert (code, "Run: python -m app.db recover" in output.err, served) == (1, True, [])


@pytest.mark.parametrize("size", ["abc", "-5", "1e3", " 12"])
def test_a_form_size_that_is_not_a_number_is_refused(client, size):
    response = client.post("/login", content=b"password=x", headers={"Content-Length": size})
    assert (response.status_code, "The form could not be read." in response.text) == (400, True)


def test_a_huge_form_sent_in_pieces_is_refused_before_it_fills_memory(client):
    pieces = (b"x" * 16384 for _ in range(1000))  # 16 MB, with no size given in advance
    response = client.post("/login", content=pieces)
    assert response.status_code == 413


def test_logging_everyone_out_leaves_wrong_passwords_and_a_lock_alone(clock):
    logins, stored = security.Logins(clock=clock), security.hash_password(PASSWORD)
    logins.log_in(PASSWORD, stored), logins.log_in(PASSWORD, stored)
    logins.log_in("wrong guess", stored)
    logins.log_out_all()
    assert (logins.sessions, logins.wrong) == ({}, 1)
    for _ in range(security.MAX_WRONG):
        logins.log_in("wrong guess", stored)
    locked = logins.locked_until
    logins.log_out_all()
    assert logins.locked_until == locked and logins.locked_minutes() == 15


def test_guesses_sent_all_at_once_still_lock_login(clock):
    logins, stored = security.Logins(clock=clock), security.hash_password(PASSWORD)
    guesses = [threading.Thread(target=logins.log_in, args=("wrong guess", stored)) for _ in range(20)]
    for guess in guesses:
        guess.start()
    for guess in guesses:
        guess.join(10)
    assert logins.locked_minutes() == 15 and logins.log_in(PASSWORD, stored) is None


def test_every_page_has_htmx_wire_a_button_as_it_draws_it(client, conn):
    """By default htmx wires new content 20 ms late, and a press in that gap acts only as a plain link or form."""
    with conn:
        job = add_job(conn, "ML Intern")
    pages = [client.get("/login").text]
    log_in(client)
    pages += [client.get(path).text for path in ("/", f"/jobs/{job}", "/settings")]
    for page in pages:
        (settings,) = re.findall(r"""<meta name="htmx-config" content='(.*?)'>""", page)
        assert json.loads(settings)["defaultSettleDelay"] == 0
    with_a_head = [path.name for path in (main.HERE / "templates").glob("*.html") if "<head" in path.read_text("utf-8")]
    assert with_a_head == ["base.html"]  # every whole page gets its settings from there


def test_the_local_htmx_file_is_the_recorded_release():
    """README: htmx.org@2.0.11, dist/htmx.min.js. Any change to the file, by accident or not, fails here."""
    content = (main.HERE / "static" / "htmx.min.js").read_bytes()
    assert hashlib.sha256(content).hexdigest() == "d6fdc75f204e6bdefa99b69bf1e6d4ac69b8a364f77929f45c13476b4000f717"


def test_fonts_and_icons_are_served_with_their_licences(client):
    static = main.HERE / "static"
    found = re.findall(r'url\("([^"]+)"\)', (static / "app.css").read_text())
    routes = {path for path in found if path.startswith("/")}  # the dashboard's own addresses, not files
    assert routes <= {background.ROUTE, background.PHONE_ROUTE}  # written out: a new address is a decision
    assert found and all((static / path).is_file() for path in found if path not in routes)  # every file exists
    for path, kind in (
        ("fonts/SourceSans3VF-Upright.ttf.woff2", "font/woff2"),
        ("fonts/SourceSerif4-Regular.ttf.woff2", "font/woff2"),
        ("fonts/SourceSerif4-Semibold.ttf.woff2", "font/woff2"),
        ("icons.svg", "image/svg+xml"),
    ):
        response = client.get(f"/static/{path}")
        assert response.status_code == 200 and response.headers["content-type"] == kind
    assert all(
        (static / name).is_file()
        for name in ("fonts/OFL-SourceSans3.md", "fonts/OFL-SourceSerif4.md", "icons-LICENSE.txt")
    )


def test_the_stored_fonts_are_the_recorded_releases():
    """README: Source Sans 3 3.052, Source Serif 4 4.005. Any change to a font file, by accident or not, fails here."""
    fonts = main.HERE / "static" / "fonts"
    recorded = {
        "SourceSans3VF-Upright.ttf.woff2": "5f16566f7a40d39b339ad26be151fa5a1ab1f0c2574c7a2e619765584a1acbd8",
        "SourceSerif4-Regular.ttf.woff2": "6b053e98f0838afe81f3e784727be4583a7c13bb42f198dc5202ecffee0aaee0",
        "SourceSerif4-Semibold.ttf.woff2": "457a13ac92e977d82e376038a2daac7fdb5433610910bf5787bdf6c1c3781865",
    }
    assert {name: hashlib.sha256((fonts / name).read_bytes()).hexdigest() for name in recorded} == recorded


def test_only_public_files_may_be_kept_by_the_browser(client):
    font = client.get("/static/fonts/SourceSerif4-Regular.ttf.woff2")
    assert font.headers["Cache-Control"] == "private, max-age=86400"
    again = client.get(font.url, headers={"If-None-Match": font.headers["ETag"]})
    assert (again.status_code, again.headers["Cache-Control"]) == (304, "private, max-age=86400")
    for path in ("/login", "/static/nothing.css", "/static/fonts/missing.woff2", "/static/"):
        assert client.get(path).headers["Cache-Control"] == "no-store"


def test_program_files_are_kept_but_checked_with_the_dashboard_each_time(client):
    first = client.get("/static/app.css")
    assert (first.status_code, first.headers["Cache-Control"]) == (200, "no-cache")
    again = client.get("/static/app.css", headers={"If-None-Match": first.headers["ETag"]})
    assert (again.status_code, again.headers["Cache-Control"], again.content) == (304, "no-cache", b"")


def test_a_page_is_never_kept_even_if_its_address_looks_like_a_file(client):
    before_login = [client.get(path, follow_redirects=False) for path in ("/nothing.woff2", "/nothing.css")]
    assert [response.status_code for response in before_login] == [303, 303]
    log_in(client)
    missing = ("/nowhere", "/nothing.woff2", "/nothing.css", "/nothing/static/app.css")
    pages = [client.get("/")] + [client.get(path) for path in missing]
    assert [response.status_code for response in pages] == [200, 404, 404, 404, 404]
    for response in before_login + pages:
        assert response.headers["Cache-Control"] == "no-store"


def test_a_refused_request_for_a_public_file_is_never_kept(client):
    font = "/static/fonts/SourceSerif4-Regular.ttf.woff2"
    for path in ("/static/app.css", font):
        refused = client.get(path, headers={"Host": "attacker.example:8765"})
        assert (refused.status_code, refused.headers["Cache-Control"]) == (400, "no-store")
        posted = client.post(path)
        assert (posted.status_code, posted.headers["Cache-Control"]) == (405, "no-store")


def test_the_manifest_is_allowed_and_everything_else_stays_shut(client):
    refused = client.get("/login", headers={"Host": "attacker.example:8765"})
    log_in(client)
    for response in (client.get("/"), client.get("/static/app.css"), client.get("/nowhere"), refused):
        assert response.headers["Content-Security-Policy"] == (  # written out: any other change to it must fail here
            "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; font-src 'self'; "
            "connect-src 'self'; manifest-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
        )
