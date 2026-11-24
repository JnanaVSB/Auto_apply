"""Open the dashboard: `python -m app.web [--port N] [--password-in-terminal]`; `reset-password` sets a new password.

At the first start the password is made in the browser, with a setup code shown here; the option asks for it here.
"""

import argparse
import secrets
import socket
import sqlite3
import sys
import threading
import webbrowser
from contextlib import closing

import sqlcipher3
import uvicorn

from app import db
from app.collect import CollectError, lock, now
from app.config import ConfigError, load_config
from app.keychain import KeychainError
from app.web import first_password, security
from app.web.main import create_app

HOST, DEFAULT_PORT = "127.0.0.1", 8765
DASHBOARD_LOCK = "dashboard-lock.db"
SAVE_LOGIN = """INSERT INTO dashboard_login (id, password_hash, set_on) VALUES (1, ?, ?)
    ON CONFLICT (id) DO UPDATE SET password_hash = excluded.password_hash, set_on = excluded.set_on"""
COUNT_LINKED = "SELECT count(*) FROM paired_browsers"
STILL_LINKED = "Browsers still linked: {}. If your password may have leaked, remove them in Settings → Browser plugin."


def _set_password(conn: sqlcipher3.Connection) -> None:
    password = db.ask_new_password(
        "New dashboard password (12+ characters; a 4-5 word passphrase, different from your master password): ",
        "dashboard password",
    )
    with conn:
        conn.execute(SAVE_LOGIN, (security.hash_password(password), now()))


def _port_free(port: int) -> bool:
    with socket.socket() as probe:
        try:
            probe.bind((HOST, port))
        except OSError:
            return False
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.web", description="Open the jobs dashboard on this computer.")
    parser.add_argument("command", nargs="?", choices=["reset-password"])
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"address number (default {DEFAULT_PORT})")
    parser.add_argument(
        "--password-in-terminal",
        action="store_true",
        help="at the first start, type the password here, not in the browser",
    )
    args = parser.parse_args(argv)
    try:
        config = load_config()
        data_dir = config.data_dir
        busy = "The dashboard is already running in another window. Use that one, or close it first."
        with closing(lock(data_dir, DASHBOARD_LOCK, busy)):
            with (  # the collection lock only while opening, so an upgrade never runs during a collection
                closing(lock(data_dir, busy="A collection is running; start the dashboard when it finishes.")),
                closing(db.connect(data_dir)) as conn,
            ):
                first = not conn.execute("SELECT 1 FROM dashboard_login").fetchone()
                if args.command or (first and args.password_in_terminal):
                    _set_password(conn)
                    print("Dashboard password saved.")
                    if args.command and (linked := conn.execute(COUNT_LINKED).fetchone()[0]):
                        print(STILL_LINKED.format(linked))
            if args.command:
                return 0
            if not _port_free(args.port):
                print(
                    f"Error: address number {args.port} is used by another program. "
                    f"Try: python -m app.web --port {args.port + 1}",
                    file=sys.stderr,
                )
                return 1
            url = f"http://{HOST}:{args.port}"
            print(f"Dashboard: {url}  (press Ctrl+C here to stop it)")
            setup_code = secrets.token_urlsafe(32) if first and not args.password_in_terminal else None
            if setup_code:  # shown here only: never logged, and dead once the password is saved or the dashboard stops
                print(f"Create your dashboard password in the page that opens. Setup code: {setup_code}")
                print(f"If no page opens, go to {url}{first_password.PATH} and type the code there.")
                print("No browser on this computer? Stop with Ctrl+C and run: python -m app.web --password-in-terminal")
            page = f"{url}{first_password.PATH}?code={setup_code}" if setup_code else url
            threading.Timer(1.0, webbrowser.open, [page]).start()  # once the server is listening
            uvicorn.run(
                create_app(data_dir, phone_address=config.phone_address, setup_code=setup_code),
                host=HOST,
                port=args.port,
                access_log=False,  # addresses can hold search words; nothing about your jobs goes to the terminal
                log_level="warning",
                proxy_headers=False,
                server_header=False,
            )
    except (
        ConfigError, KeychainError, db.DatabaseError, CollectError, sqlcipher3.Error, sqlite3.Error, OSError,
        EOFError, KeyboardInterrupt,
    ) as error:  # fmt: skip
        print(db.error_line(error), file=sys.stderr)
    else:
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
