"""An ordinary Chrome or Chromium window on c411's sign-in page, for the owner alone to use.

Nothing drives this browser: no remote control, no script in the page, no changed identity. The
anti-robot check refuses a browser under a program's control and is right to; here it is answered by
the person, in a real browser. The app only opens the window, on a new empty profile it owns, then
reads the session from that profile's cookie file and deletes the profile. Tried on c411 by the
owner on 26 December 2026: accepted.

Linux only: elsewhere Chrome ties its cookies to the system's own key store.
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from torrentlinker import confine, net
from torrentlinker.c411_session import CSRF_COOKIE, ORIGIN, SESSION_COOKIE

LOGIN_URL = ORIGIN + "/login"
BROWSERS = (
    "chromium",
    "chromium-browser",
    "google-chrome",
    "google-chrome-stable",
    "brave-browser",
)
# What Chrome on Linux encrypts its cookies with when it is told not to use a key store
# (--password-store=basic): a fixed key, the same everywhere. The profile lives only while the
# window does, in a folder only this user can read.
_KEY = hashlib.pbkdf2_hmac("sha1", b"peanuts", b"saltysalt", 1, 16)
LOGINS = "Default/Login Data"  # the browser's saved logins, in its profile
_EPOCH = 11644473600  # Chrome counts from 1601


@functools.cache
def isolates_itself() -> bool:
    """Whether the browser can keep its own protection here: most containers refuse it."""
    program = "import os; os.unshare(os.CLONE_NEWUSER)"
    if getattr(sys, "frozen", False):
        return True  # an installed desktop app, on the person's own system
    done = subprocess.run(
        [sys.executable, "-I", "-c", program],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=20,
    )
    return done.returncode == 0


def walls() -> bool:
    """Whether a browser is ever kept apart from the app here, one way or the other."""
    return isolates_itself() or confine.version() >= confine.NEEDED


class BrowserError(ValueError):
    """The sign-in window could not open; the message is for the owner."""


@dataclass(frozen=True)
class Found:
    """The session c411 left in the window's profile."""

    session: str
    csrf: str
    expires: float | None


@dataclass(frozen=True)
class Login:
    """A login the browser saved for c411: its name, never its password, and the browser's file."""

    name: str  # empty when the person chose never to save it
    used: tuple[Any, ...]  # changes when it is saved, corrected or used
    file: bytes


def browser_path() -> str | None:
    """TL_BROWSER, or the first Chromium-based browser installed."""
    chosen = os.environ.get("TL_BROWSER", "")
    if chosen:
        return chosen if os.access(chosen, os.X_OK) else None
    return next((p for name in BROWSERS if (p := shutil.which(name))), None)


def _plain(value: str, hidden: bytes, host: str) -> str:
    if not hidden:
        return value
    if hidden[:3] != b"v10" or len(hidden) < 19 or (len(hidden) - 3) % 16:
        return ""
    opener = Cipher(algorithms.AES(_KEY), modes.CBC(b" " * 16)).decryptor()
    data = opener.update(hidden[3:]) + opener.finalize()
    data = data[: -data[-1]]
    # Recent versions put the cookie's host in front, hashed.
    data = data.removeprefix(hashlib.sha256(host.encode()).digest())
    with contextlib.suppress(UnicodeDecodeError):
        return data.decode()
    return ""


@contextlib.contextmanager
def _opened(source: Path) -> Iterator[sqlite3.Connection]:
    """A copy of one of the profile's databases: Chrome keeps its own file open."""
    with tempfile.TemporaryDirectory(dir=source.parent) as copy:
        for suffix in ("", "-journal", "-wal"):
            with contextlib.suppress(FileNotFoundError):
                shutil.copyfile(f"{source}{suffix}", f"{copy}/file{suffix}")
        with contextlib.closing(sqlite3.connect(f"{copy}/file")) as db:
            yield db


def read_session(profile: Path, host: str = "c411.org") -> Found | None:
    """c411's session in a profile, and only that: other cookies are not looked at."""
    places = (profile / "Default/Network/Cookies", profile / "Default/Cookies")
    source = next((p for p in places if p.exists()), None)
    if source is None:
        return None
    found: dict[str, tuple[str, float]] = {}
    try:
        with _opened(source) as db:
            rows = db.execute(
                "SELECT name, host_key, value, encrypted_value, expires_utc FROM cookies "
                "WHERE host_key=? AND name IN (?,?)",
                (host, SESSION_COOKIE, CSRF_COOKIE),
            ).fetchall()
    except sqlite3.DatabaseError:
        return None  # copied while Chrome was writing: the next look has it
    for name, key, value, hidden, ends in rows:
        found[name] = (_plain(value, hidden, key), ends / 1e6 - _EPOCH if ends else 0)
    session, ends = found.get(SESSION_COOKIE, ("", 0))
    if not session:
        return None
    return Found(session, found.get(CSRF_COOKIE, ("", 0))[0], ends if ends > 0 else None)


def read_login(profile: Path, origin: str = ORIGIN) -> Login | None:
    """What the person answered to the browser's offer to save their c411 login, if anything."""
    source = profile / LOGINS
    if not source.exists():
        return None
    try:
        with _opened(source) as db:
            row = db.execute(
                "SELECT username_value, blacklisted_by_user, date_last_used, "
                "date_password_modified FROM logins WHERE signon_realm=? "
                "ORDER BY blacklisted_by_user, date_last_used DESC LIMIT 1",
                (origin + "/",),
            ).fetchone()
            return Login("" if row[1] else row[0], row[2:], db.serialize()) if row else None
    except sqlite3.DatabaseError:
        return None


class LoginBrowser:
    """The window and its profile, from opening to deletion."""

    def __init__(
        self,
        url: str = LOGIN_URL,
        extra: tuple[str, ...] = (),
        environment: Mapping[str, str] | None = None,
        read: tuple[Path, ...] = (),
        ports: tuple[int, ...] = (443,),
        login: bytes = b"",
    ) -> None:
        """`read` and `ports`: what it may also reach when `confine` has to wall it off.
        `login`: the logins this browser saved in an earlier window, which it then fills in."""
        if sys.platform != "linux":
            raise BrowserError("This sign-in window works on Linux only.")
        path = browser_path()
        if path is None:
            raise BrowserError("No Chrome or Chromium is installed here.")
        way = net.route("trackers", urlsplit(url).hostname or "")
        if way == net.BLOCKED:
            raise BrowserError("The VPN or proxy of c411 is not connected. Try again once it is.")
        if not walls():
            raise BrowserError("This system cannot keep the browser apart from the app.")
        around = dict(os.environ if environment is None else environment)
        walled = not isolates_itself()
        self.relay = net.Relay("trackers") if way else None
        route = f"http://127.0.0.1:{self.relay.port}" if self.relay else ""
        self.profile = Path(tempfile.mkdtemp(prefix="tl-c411-"))
        try:
            # It may offer to save the login, as any browser does; not to translate the page.
            (self.profile / "Default").mkdir()
            (self.profile / "Default/Preferences").write_text('{"translate": {"enabled": false}}')
            if login:
                (self.profile / LOGINS).write_bytes(login)
            wall: list[str] = []
            if walled:
                # Without its own protection the browser runs only behind the kernel's wall: it
                # sees neither the app's files nor its memory, and reaches no local service.
                for name in ("home", "tmp"):
                    (self.profile / name).mkdir()
                around.update(HOME=f"{self.profile}/home", TMPDIR=f"{self.profile}/tmp")
                around.pop("XDG_RUNTIME_DIR", None)
                through = [urlsplit(route).port or 0] if route else list(ports)
                wall = [
                    *(sys.executable, "-I", str(Path(confine.__file__))),
                    f"--write={self.profile}",
                    *(f"--read={place}" for place in read),
                    *(f"--port={port}" for port in through),
                    "--",
                ]
            self.process = subprocess.Popen(
                [
                    *wall,
                    path,
                    *(["--no-sandbox"] if walled else []),
                    f"--user-data-dir={self.profile}",
                    "--no-first-run",
                    "--no-default-browser-check",
                    "--password-store=basic",
                    *([f"--proxy-server={route}"] if route else []),
                    *extra,
                    url,
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=around,
                start_new_session=True,
            )
        except OSError as error:
            shutil.rmtree(self.profile, ignore_errors=True)
            if self.relay:
                self.relay.close()
            raise BrowserError("The browser did not start.") from error

    @property
    def open(self) -> bool:
        return self.process.poll() is None

    def session(self) -> Found | None:
        """Chrome writes its cookies about 30 seconds after they change, and when it closes."""
        return read_session(self.profile)

    def login(self) -> Login | None:
        return read_login(self.profile)

    def close(self) -> None:
        # Chromium often ignores the first; the profile goes anyway, so it has nothing to finish.
        for sign, wait in ((signal.SIGTERM, 0.5), (signal.SIGKILL, 5.0)):
            with contextlib.suppress(OSError):
                os.killpg(self.process.pid, sign)
            try:
                self.process.wait(wait)
                break
            except subprocess.TimeoutExpired:
                continue
        if self.relay:
            self.relay.close()
        for _ in range(20):  # a helper of the browser can outlive it for a moment
            shutil.rmtree(self.profile, ignore_errors=True)
            if not self.profile.exists():
                return
            time.sleep(0.1)
