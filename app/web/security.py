"""Dashboard login: the password hash, sessions with lock-out and logout after inactivity, anti-forgery tokens."""

import hashlib
import hmac
import math
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from starlette.exceptions import HTTPException
from starlette.requests import Request

SCRYPT = {"n": 2**15, "r": 8, "p": 1}  # about 32 MB and 0.1 s per check, so guessing is slow
SCRYPT_MAXMEM = 64 * 2**20
IDLE_SECONDS = 30 * 60
PLUGIN_ACTIVE_SECONDS = 5 * 60  # the plugin works only while the dashboard was used this recently
MAX_SESSION_SECONDS = 12 * 60 * 60
MAX_WRONG = 5  # wrong passwords in a row before login is locked
LOCKOUT_SECONDS = 15 * 60
COOKIE = "auto_apply_session"  # not the common "session": cookies are shared by every web program on 127.0.0.1
PHONE_COOKIE = "__Host-auto_apply_session"  # the browser itself keeps this name to https and this exact address
SAFETY_HEADERS = {
    # only the dashboard's own files; no inline scripts, nothing from the internet, never inside another site's page
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
    "font-src 'self'; connect-src 'self'; manifest-src 'self'; form-action 'self'; frame-ancestors 'none'; "
    "base-uri 'none'",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    # job sites are not told where you came from; "no-referrer" would also hide where a form came from, which the
    # anti-forgery check needs
    "Referrer-Policy": "same-origin",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cache-Control": "no-store",
}


def hash_password(password: str) -> str:
    """scrypt with a random salt; the settings are stored too, so they can be raised later."""
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, maxmem=SCRYPT_MAXMEM, **SCRYPT)
    return f"scrypt${SCRYPT['n']}${SCRYPT['r']}${SCRYPT['p']}${salt.hex()}${digest.hex()}"


def password_matches(password: str, stored: str) -> bool:
    _, n, r, p, salt, digest = stored.split("$")
    tried = hashlib.scrypt(
        password.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p), maxmem=SCRYPT_MAXMEM
    )
    return hmac.compare_digest(tried, bytes.fromhex(digest))


@dataclass
class Session:
    csrf: str  # the anti-forgery token every change must carry
    started: float
    last_seen: float


@dataclass
class Logins:
    """Who is logged in, and wrong passwords in a row. Kept in memory: stopping the dashboard logs everyone out."""

    clock: Callable[[], float] = time.monotonic
    sessions: dict[str, Session] = field(default_factory=dict)
    wrong: int = 0
    locked_until: float = 0.0
    _checking: threading.Lock = field(default_factory=threading.Lock, repr=False)  # one password check at a time

    def locked_minutes(self) -> int:
        """Minutes left of a lock-out; 0 when login is allowed."""
        return max(0, math.ceil((self.locked_until - self.clock()) / 60))

    def log_in(self, password: str, stored: str) -> str | None:
        """A new session's cookie value for the right password, None for a wrong one.

        Checks run one at a time, so guesses sent all at once still lock login after MAX_WRONG.
        """
        with self._checking:
            if self.locked_minutes():
                return None
            if not password_matches(password, stored):
                self.wrong += 1
                if self.wrong >= MAX_WRONG:
                    self.wrong, self.locked_until = 0, self.clock() + LOCKOUT_SECONDS
                return None
            self.wrong, now = 0, self.clock()
            token = secrets.token_urlsafe(32)  # a fresh one at every login
            self.sessions[token] = Session(secrets.token_urlsafe(32), now, now)
            return token

    def session(self, token: str | None) -> Session | None:
        """The live session for this cookie, marked as used now; an ended one is forgotten."""
        session = self.sessions.get(token or "")
        if session and self._ended(session):
            del self.sessions[token]
            return None
        if session:
            session.last_seen = self.clock()
        return session

    def live(self, idle: int = PLUGIN_ACTIVE_SECONDS) -> bool:
        """Whether the dashboard was used in the last `idle` seconds, a few minutes unless said. It only looks, so the
        plugin can never keep a login alive, and the dashboard's own 30-minute session is untouched."""
        # a copy: a login can land from its thread
        return any(not self._ended(session, idle) for session in list(self.sessions.values()))

    def _ended(self, session: Session, idle: int = IDLE_SECONDS) -> bool:
        now = self.clock()
        return now - session.last_seen > idle or now - session.started > MAX_SESSION_SECONDS

    def log_out(self, token: str | None) -> None:
        self.sessions.pop(token or "", None)

    def log_out_all(self) -> None:
        """Every device, for a lost phone; wrong passwords and a lock-out stay as they are."""
        self.sessions.clear()


def cookie_name(remote: bool) -> str:
    return PHONE_COOKIE if remote else COOKIE


def laptop_only(request: Request, refusal: str) -> None:
    """Refused on the phone address: for what must be done on the laptop itself."""
    if request.state.remote:
        raise HTTPException(403, refusal)


def token_matches(sent: str | None, session: Session) -> bool:
    return hmac.compare_digest((sent or "").encode(), session.csrf.encode())
