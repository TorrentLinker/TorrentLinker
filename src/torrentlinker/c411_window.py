"""c411's sign-in page inside the Web UI: an ordinary Chromium on a virtual screen of the server.

The Owner sees that screen and uses it with their own pointer and keys, as with any remote desktop.
The browser itself is under no program's control (see `c411_browser`): the anti-robot check and the
2FA code are c411's own and are answered by the person. The window ends when c411 accepts the
session, when it is closed, or when nobody looks at it any more; its profile goes with it.

The virtual screen is TigerVNC's Xvnc, reached through a socket only this user can open.
"""

from __future__ import annotations

import io
import logging
import os
import secrets
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit

from PIL import Image

from torrentlinker.c411_browser import (
    LOGIN_URL,
    BrowserError,
    Login,
    LoginBrowser,
    browser_path,
    walls,
)
from torrentlinker.c411_session import NotConfirmed

logger = logging.getLogger(__name__)
SCREENS = ("Xtigervnc", "Xvnc")
IDLE = 600.0  # seconds without a click or a key
UNSEEN = 45.0  # seconds without a picture asked for: the page was closed
OFFER = 180.0  # after the sign-in, to answer the browser's offer to save the login
AGAIN = 6.0  # between two questions to c411 about the same session
KEYS = {
    "Backspace": 0xFF08, "Tab": 0xFF09, "Enter": 0xFF0D, "Home": 0xFF50, "ArrowLeft": 0xFF51,
    "ArrowUp": 0xFF52, "ArrowRight": 0xFF53, "ArrowDown": 0xFF54, "End": 0xFF57, "Delete": 0xFFFF,
}  # fmt: skip
LEFT, WHEEL_UP, WHEEL_DOWN = 1, 8, 16
# Keeps a session c411 confirms; NotConfirmed when it does not yet (`C411Session.sign_in`).
Accept = Callable[[str, str, float | None], object]


class Logins(Protocol):
    """Where the login the person let the browser save is kept between two windows."""

    def saved_login(self) -> bytes: ...
    def keep_login(self, name: str, file: bytes) -> None: ...


def screen_path() -> str | None:
    """TL_XVNC, or the virtual screen installed."""
    chosen = os.environ.get("TL_XVNC", "")
    if chosen:
        return chosen if os.access(chosen, os.X_OK) else None
    return next((p for name in SCREENS if (p := shutil.which(name))), None)


def missing() -> str:
    """What keeps the window from opening here: programs, kernel, or nothing."""
    if sys.platform != "linux":
        return "programs"
    if not all((browser_path(), screen_path(), shutil.which("xauth"))):
        return "programs"
    return "" if walls() else "kernel"


class Screen:
    """One virtual screen: its picture, and the person's pointer and keys on their way in."""

    def __init__(self, width: int, height: int) -> None:
        program = screen_path()
        if program is None or shutil.which("xauth") is None:
            raise BrowserError("The virtual screen is not installed here.")
        self.folder = Path(tempfile.mkdtemp(prefix="tl-screen-"))
        self.process: subprocess.Popen[bytes] | None = None
        self.wire = socket.socket(socket.AF_UNIX)
        self.wire.settimeout(10)
        self.sending, self.changed = threading.Lock(), threading.Condition()
        self.count = self.shown = 0  # pictures received, and the last one given
        self.at, self.button = (0, 0), 0
        try:
            self._start(program, width, height)
            self._greet()
        except (OSError, struct.error, subprocess.SubprocessError, StopIteration) as error:
            self.close()
            raise BrowserError("The virtual screen did not start.") from error
        self.wire.settimeout(None)
        threading.Thread(target=self._follow, daemon=True, name="c411-screen").start()

    def _start(self, program: str, width: int, height: int) -> None:
        number = next(
            n
            for n in range(90, 200)
            if not Path(f"/tmp/.X11-unix/X{n}").exists() and not Path(f"/tmp/.X{n}-lock").exists()
        )
        self.name, self.cookies = f":{number}", self.folder / "xauth"
        # The key goes in through the input: an argument would show in the list of processes.
        subprocess.run(
            ["xauth", "-q", "-f", str(self.cookies), "source", "-"],
            input=f"add {self.name} . {secrets.token_hex(16)}\n".encode(),
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
        )
        door = self.folder / "vnc"
        self.process = subprocess.Popen(
            [
                *(program, self.name, "-geometry", f"{width}x{height}", "-depth", "24"),
                *(
                    "-auth",
                    str(self.cookies),
                    "-nolisten",
                    "tcp",
                    "-nolisten",
                    "local",
                    "-rfbport",
                    "-1",
                ),
                *("-rfbunixpath", str(door), "-rfbunixmode", "0600", "-SecurityTypes", "None"),
                "-nocursor",  # the person already sees their own pointer
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + 10
        while not door.exists():
            if self.process.poll() is not None or time.monotonic() > deadline:
                raise OSError("no screen")
            time.sleep(0.05)
        self.wire.connect(str(door))

    def _greet(self) -> None:
        """RFB 3.8, no password (the socket is private), whole uncompressed rectangles."""
        self._read(12)
        self.wire.sendall(b"RFB 003.008\n")
        self._read(self._read(1)[0])
        self.wire.sendall(b"\1")
        if self._read(4) != bytes(4):
            raise OSError("refused")
        self.wire.sendall(b"\1")
        self.width, self.height = struct.unpack(">HH", self._read(4))
        self._read(16)
        self._read(struct.unpack(">I", self._read(4))[0])
        pixels = struct.pack(">Bxxx4B3H3Bxxx", 0, 32, 24, 0, 1, 255, 255, 255, 16, 8, 0)
        self.wire.sendall(pixels + struct.pack(">BxHi", 2, 1, 0))
        self.image = Image.new("RGB", (self.width, self.height))
        self._ask(0)

    def _read(self, size: int) -> bytes:
        parts = bytearray()
        while len(parts) < size:
            part = self.wire.recv(min(1 << 20, size - len(parts)))
            if not part:
                raise OSError("screen closed")
            parts += part
        return bytes(parts)

    def _send(self, data: bytes) -> None:
        with self.sending:
            self.wire.sendall(data)

    def _ask(self, changes: int = 1) -> None:
        self._send(struct.pack(">BBHHHH", 3, changes, 0, 0, self.width, self.height))

    def _follow(self) -> None:
        try:
            while True:
                kind = self._read(1)[0]
                if kind == 0:
                    for _ in range(struct.unpack(">xH", self._read(3))[0]):
                        x, y, w, h, _ = struct.unpack(">HHHHi", self._read(12))
                        if w and h:
                            part = Image.frombytes(
                                "RGB", (w, h), self._read(w * h * 4), "raw", "BGRX"
                            )
                            with self.changed:
                                self.image.paste(part, (x, y))
                    with self.changed:
                        self.count += 1
                        self.changed.notify_all()
                    time.sleep(0.03)
                    self._ask()
                elif kind == 3:  # something was copied in the window: not ours to read
                    self._read(struct.unpack(">xxxI", self._read(7))[0])
        except (OSError, struct.error):
            return

    def pointer(self, x: float, y: float, button: int | None = None) -> None:
        self.at = (
            max(0, min(self.width - 1, round(x))),
            max(0, min(self.height - 1, round(y))),
        )
        self.button = self.button if button is None else button
        self._send(struct.pack(">BBHH", 5, self.button, *self.at))

    def wheel(self, distance: float) -> None:
        for _ in range(max(1, min(10, round(abs(distance) / 53)))):
            self.pointer(*self.at, WHEEL_DOWN if distance > 0 else WHEEL_UP)
            self.pointer(*self.at, 0)

    def key(self, symbol: int) -> None:
        self._send(b"".join(struct.pack(">BBxxI", 4, down, symbol) for down in (1, 0)))

    def text(self, words: str) -> None:
        for c in words:
            if c.isprintable():
                self.key(ord(c) if ord(c) < 256 else 0x1000000 + ord(c))

    def picture(self, wait: float = 1.0) -> bytes:
        """The screen as a JPEG, as soon as it differs from the last one given."""
        with self.changed:
            self.changed.wait_for(lambda: self.count != self.shown, wait)
            self.shown = self.count
            image = self.image.copy()
        out = io.BytesIO()
        image.save(out, "JPEG", quality=85)
        return out.getvalue()

    def close(self) -> None:
        self.wire.close()
        if self.process is not None:
            self.process.terminate()
            try:
                self.process.wait(5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        shutil.rmtree(self.folder, ignore_errors=True)


class LoginWindow:
    """The one sign-in window of the server. Opening it again closes the previous one."""

    def __init__(
        self, accept: Accept, url: str = LOGIN_URL, logins: Callable[[], Logins] | None = None
    ) -> None:
        self.accept, self.url, self.logins = accept, url, logins
        self.lock = threading.RLock()
        self.screen: Screen | None = None
        self.browser: LoginBrowser | None = None
        self.number, self.scale, self.used, self.seen = 0, 1.0, 0.0, 0.0
        self.result, self.error = "", ""
        self.offer = False
        self.answered = threading.Event()

    def state(self) -> dict[str, Any]:
        """`window` is open, done (signed in), failed (see `error`) or closed."""
        with self.lock:  # an ending window has cleaned up before anyone hears of it
            now = "open" if self.screen else self.result or "closed"
            return {"window": now, "error": self.error, "offer": self.offer}

    def open(self, width: int, height: int, scale: float = 1.0, language: str = "en") -> None:
        with self.lock:
            self._shut()
            self.result = self.error = ""
            self.answered.clear()
            self.scale = min(2.0, max(1.0, scale))
            width, height = max(280, min(1200, width)), max(300, min(1000, height))
            login = self.logins().saved_login() if self.logins else b""
            screen = Screen(round(width * self.scale), round(height * self.scale))
            try:
                self.browser = LoginBrowser(
                    f"--app={self.url}",
                    (
                        "--ozone-platform=x11",
                        "--window-position=0,0",
                        f"--window-size={width},{height}",
                        f"--force-device-scale-factor={self.scale}",
                        f"--lang={language}",
                        "--disable-dev-shm-usage",  # a container's shared memory is too small
                    ),
                    self._environment(screen, language),
                    (screen.cookies,),
                    (urlsplit(self.url).port or 443,),
                    login,
                )
            except BaseException:
                screen.close()
                raise
            self.screen = screen
            self.number += 1
            self.used = self.seen = time.monotonic()
            before = self.browser.login()
            threading.Thread(
                target=self._watch, args=(self.number, before), daemon=True, name="c411-sign-in"
            ).start()

    @staticmethod
    def _environment(screen: Screen, language: str) -> Mapping[str, str]:
        """What a browser needs to run, and none of the server's own settings or secrets."""
        kept = ("PATH", "HOME", "LANG", "LC_ALL", "TZ", "TMPDIR", "XDG_RUNTIME_DIR")
        return {
            **{name: os.environ[name] for name in kept if name in os.environ},
            "DISPLAY": screen.name,
            "XAUTHORITY": str(screen.cookies),
            "LANGUAGE": language,
        }

    def _watch(self, number: int, before: Login | None) -> None:
        """Until c411 accepts the session. Before the 2FA code it refuses it: ask again."""
        tried, asked = "", 0.0
        while True:
            time.sleep(1)
            with self.lock:
                if self.number != number or self.browser is None:
                    return
                now, browser = time.monotonic(), self.browser
                gone = not browser.open
                if now - self.used > IDLE or now - self.seen > UNSEEN:
                    return self._end(number, "", "")
            try:
                found = browser.session()
            except OSError:
                found = None
            if found and (gone or found.session != tried or now - asked > AGAIN):
                tried, asked = found.session, now
                try:
                    self.accept(found.session, found.csrf, found.expires)
                    self._save(number, browser, before)
                    return self._end(number, "done", "")
                except NotConfirmed:
                    pass
                except ValueError as error:  # another account than the API key's
                    return self._end(number, "failed", str(error))
                except Exception:  # noqa: BLE001 - the text could carry an address
                    logger.warning("The c411 session could not be kept.")
                    return self._end(number, "failed", "The session could not be saved.")
            if gone:
                return self._end(number, "", "")

    def _save(self, number: int, browser: LoginBrowser, before: Login | None) -> None:
        """Signed in: the browser's offer to save the login gets the time it needs. A login that
        was already saved and served again asks nothing."""
        if self.logins is None:
            return
        until = time.monotonic() + OFFER
        while time.monotonic() < until and not self.answered.is_set():
            with self.lock:
                if self.number != number or time.monotonic() - self.seen > UNSEEN:
                    return
                self.offer = True
            gone = not browser.open
            login = browser.login()
            if login and (before is None or login.used != before.used):
                if login.name:
                    try:
                        self.logins().keep_login(login.name, login.file)
                    except Exception:  # noqa: BLE001 - signed in all the same
                        logger.warning("The c411 login could not be saved.")
                return
            if gone:
                return
            self.answered.wait(0.3)

    def finish(self) -> None:
        """The person has answered the offer, or does not want it."""
        self.answered.set()

    def _end(self, number: int, result: str, error: str) -> None:
        with self.lock:
            if self.number == number:
                self.result, self.error = result, error
                self._shut()

    def frame(self) -> bytes | None:
        with self.lock:
            screen, self.seen = self.screen, time.monotonic()
        return screen.picture() if screen else None

    def input(self, event: Mapping[str, Any]) -> None:
        """The person's own pointer and keys, in the page's own measures."""
        with self.lock:
            screen, scale, self.used = self.screen, self.scale, time.monotonic()
        if screen is None:
            return
        kind = event.get("type")
        try:
            if kind in ("move", "down", "up"):
                button = {"down": LEFT, "up": 0}.get(str(kind))
                screen.pointer(float(event["x"]) * scale, float(event["y"]) * scale, button)
            elif kind == "wheel":
                screen.wheel(float(event["dy"]))
            elif kind == "text":
                screen.text(str(event["text"])[:500])
            elif kind == "key" and event.get("key") in KEYS:
                screen.key(KEYS[str(event["key"])])
        except (KeyError, TypeError, ValueError, OverflowError) as error:
            raise ValueError("Unknown input.") from error
        except OSError:
            return  # the window closed meanwhile

    def close(self) -> None:
        with self.lock:
            self._shut()

    def _shut(self) -> None:
        self.number += 1
        self.offer = False
        browser, self.browser = self.browser, None
        screen, self.screen = self.screen, None
        if browser is not None:
            browser.close()
        if screen is not None:
            screen.close()


class OwnWindow(LoginWindow):
    """The desktop app's: the browser opens on the person's own screen, beside the app."""

    def __init__(
        self, accept: Accept, logins: Callable[[], Logins], start: Callable[[str, bytes], Any]
    ) -> None:
        """`start(language, saved login)` opens the browser: a LoginBrowser, or what acts as one."""
        super().__init__(accept, logins=logins)
        self.start = start

    def state(self) -> dict[str, Any]:
        with self.lock:  # the settings page asks while its dialog is open: the person is there
            self.used = self.seen = time.monotonic()
            now = "open" if self.browser else self.result or "closed"
            return {"window": now, "error": self.error, "offer": self.offer}

    def open(self, width: int, height: int, scale: float = 1.0, language: str = "en") -> None:
        self.close()
        assert self.logins is not None
        browser = self.start(language, self.logins().saved_login())
        with self.lock:
            self.result = self.error = ""
            self.answered.clear()
            self.browser = browser
            self.number += 1
            self.used = self.seen = time.monotonic()
            threading.Thread(
                target=self._watch,
                args=(self.number, browser.login()),
                daemon=True,
                name="c411-sign-in",
            ).start()

    def _save(self, number: int, browser: Any, before: Login | None) -> None:
        if getattr(browser, "saves_logins", True):
            super()._save(number, browser, before)

    def frame(self) -> bytes | None:
        return None

    def input(self, event: Mapping[str, Any]) -> None:
        return None
