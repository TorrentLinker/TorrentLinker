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
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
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


def read_session(profile: Path, host: str = "c411.org") -> Found | None:
    """c411's session in a profile, and only that: other cookies are not looked at."""
    places = (profile / "Default/Network/Cookies", profile / "Default/Cookies")
    source = next((p for p in places if p.exists()), None)
    if source is None:
        return None
    found: dict[str, tuple[str, float]] = {}
    with tempfile.TemporaryDirectory(dir=profile) as copy:  # Chrome keeps its own file open
        for suffix in ("", "-journal", "-wal"):
            with contextlib.suppress(FileNotFoundError):
                shutil.copyfile(f"{source}{suffix}", f"{copy}/cookies{suffix}")
        with contextlib.closing(sqlite3.connect(f"{copy}/cookies")) as db:
            try:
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


class LoginBrowser:
    """The window and its profile, from opening to deletion."""

    def __init__(
        self,
        url: str = LOGIN_URL,
        extra: tuple[str, ...] = (),
        environment: Mapping[str, str] | None = None,
        read: tuple[Path, ...] = (),
        ports: tuple[int, ...] = (443,),
    ) -> None:
        """`read` and `ports`: what it may also reach when `confine` has to wall it off."""
        if sys.platform != "linux":
            raise BrowserError("This sign-in window works on Linux only.")
        path = browser_path()
        if path is None:
            raise BrowserError("No Chrome or Chromium is installed here.")
        proxy = net.current()[0]
        if proxy and "@" in proxy:
            raise BrowserError("The sign-in window cannot use a proxy with a password.")
        route = proxy.replace("socks5h://", "socks5://") if proxy else ""
        if not walls():
            raise BrowserError("This system cannot keep the browser apart from the app.")
        around = dict(os.environ if environment is None else environment)
        walled = not isolates_itself()
        self.profile = Path(tempfile.mkdtemp(prefix="tl-c411-"))
        try:
            # Its offers to save the password or translate the page mean nothing here.
            (self.profile / "Default").mkdir()
            (self.profile / "Default/Preferences").write_text(
                '{"credentials_enable_service": false, "translate": {"enabled": false}}'
            )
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
            raise BrowserError("The browser did not start.") from error

    @property
    def open(self) -> bool:
        return self.process.poll() is None

    def session(self) -> Found | None:
        """Chrome writes its cookies about 30 seconds after they change, and when it closes."""
        return read_session(self.profile)

    def close(self) -> None:
        for sign, wait in ((signal.SIGTERM, 5.0), (signal.SIGKILL, 5.0)):
            with contextlib.suppress(OSError):
                os.killpg(self.process.pid, sign)
            try:
                self.process.wait(wait)
                break
            except subprocess.TimeoutExpired:
                continue
        for _ in range(20):  # a helper of the browser can outlive it for a moment
            shutil.rmtree(self.profile, ignore_errors=True)
            if not self.profile.exists():
                return
            time.sleep(0.1)
