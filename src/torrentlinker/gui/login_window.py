"""c411's sign-in page in a window of the desktop app, where no ordinary browser can be used.

On Linux, the installed Chrome or Chromium is opened instead (`c411_browser`). Elsewhere those tie
their cookies to the system's own key store, so the page opens in the app's own web engine, as
itself and in an empty profile kept in memory. The person signs in; nothing drives the page.
"""

from __future__ import annotations

import os
import sys
import tempfile
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

from PySide6.QtCore import Qt, QUrl
from PySide6.QtNetwork import QNetworkProxy
from PySide6.QtWidgets import QVBoxLayout, QWidget

from torrentlinker import net
from torrentlinker.c411_browser import (
    LOGIN_URL,
    BrowserError,
    Found,
    LoginBrowser,
    browser_path,
    isolates_itself,
)
from torrentlinker.c411_session import CSRF_COOKIE, SESSION_COOKIE
from torrentlinker.gui.theme import desktop_environment


def ordinary_browser() -> bool:
    """Whether this computer's own Chrome or Chromium can be used, and its session read."""
    path = browser_path() if sys.platform == "linux" else None
    if path is None or "/snap/" in os.path.realpath(path) or path.startswith("/snap/"):
        return False  # a snap keeps its files where the app cannot read them
    return isolates_itself()


def open_browser(language: str, login: bytes, url: str = LOGIN_URL) -> LoginBrowser:
    around = {k: v for k, v in desktop_environment().items() if not k.startswith("TL_")}
    return LoginBrowser(
        f"--app={url}",
        ("--window-size=520,760", f"--lang={language}"),
        around | {"LANGUAGE": language, "TMPDIR": tempfile.gettempdir()},
        login=login,
    )


class EngineWindow:
    """The same page in the app's web engine. Built and closed on the GUI thread by `on_screen`."""

    saves_logins = False

    def __init__(
        self,
        on_screen: Callable[[Callable[[], Any]], Any],
        language: str,
        url: str = LOGIN_URL,
    ) -> None:
        self.on_screen, self.host = on_screen, urlsplit(url).hostname or ""
        self.cookies: dict[str, tuple[str, float | None]] = {}
        self.window: QWidget | None = None
        way = net.route("trackers", self.host)
        if way == net.BLOCKED:
            raise BrowserError("The VPN or proxy of c411 is not connected. Try again once it is.")
        self.relay = net.Relay("trackers") if way else None
        on_screen(lambda: self._show(language, url))

    def _show(self, language: str, url: str) -> None:
        from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile
        from PySide6.QtWebEngineWidgets import QWebEngineView

        if self.relay is not None:
            # The engine has one proxy for all its pages; the app's own, on this computer, skip it.
            QNetworkProxy.setApplicationProxy(
                QNetworkProxy(QNetworkProxy.ProxyType.HttpProxy, "127.0.0.1", self.relay.port)
            )
        window = QWidget(None, Qt.WindowType.Window)
        window.setWindowTitle(self.host)
        window.resize(520, 760)
        view = QWebEngineView(window)
        self.profile = QWebEngineProfile(window)  # without a name: in memory only
        self.profile.setHttpAcceptLanguage(language)
        page = QWebEnginePage(self.profile, view)
        page.urlChanged.connect(lambda at: window.setWindowTitle(at.host() or self.host))
        view.setPage(page)
        self.profile.cookieStore().cookieAdded.connect(self._kept)
        box = QVBoxLayout(window)
        box.setContentsMargins(0, 0, 0, 0)
        box.addWidget(view)
        self.window = window
        view.load(QUrl(url))
        window.show()
        window.raise_()
        window.activateWindow()

    def _kept(self, cookie: Any) -> None:
        name = bytes(cookie.name().data()).decode(errors="replace")
        if cookie.domain().lstrip(".") == self.host and name in (SESSION_COOKIE, CSRF_COOKIE):
            ends = cookie.expirationDate()
            until = ends.toSecsSinceEpoch() if ends.isValid() else None
            self.cookies[name] = (bytes(cookie.value().data()).decode(errors="replace"), until)

    @property
    def open(self) -> bool:
        return bool(self.on_screen(lambda: self.window is not None and self.window.isVisible()))

    def session(self) -> Found | None:
        session, until = self.cookies.get(SESSION_COOKIE, ("", None))
        if not session:
            return None
        return Found(session, self.cookies.get(CSRF_COOKIE, ("", None))[0], until)

    def login(self) -> None:
        return None

    def close(self) -> None:
        self.on_screen(self._gone)
        if self.relay is not None:
            self.relay.close()

    def _gone(self) -> None:
        if self.window is not None:
            self.window.close()
            self.window.deleteLater()
            self.window = None
        if self.relay is not None:
            QNetworkProxy.setApplicationProxy(QNetworkProxy(QNetworkProxy.ProxyType.DefaultProxy))
