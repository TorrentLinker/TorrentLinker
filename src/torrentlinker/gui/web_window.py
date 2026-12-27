"""The desktop app's window: the Web UI, served to it alone by this same process.

The pages, their work and their data are those of the server, on the desktop's own settings and
keyring. The window adds what a page cannot do: the system's folder dialog, a player for every film,
sound in AAC, c411's sign-in in a real browser window, and the question asked before files are
renamed on disk.
"""

from __future__ import annotations

import errno
import json
import logging
import threading
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QObject, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QCloseEvent, QDesktopServices, QKeyEvent
from PySide6.QtNetwork import QNetworkCookie
from PySide6.QtWebEngineCore import (
    QWebEngineDownloadRequest,
    QWebEngineFullScreenRequest,
    QWebEnginePage,
    QWebEnginePermission,
    QWebEngineProfile,
)
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QFileDialog, QLabel, QMainWindow, QStackedWidget, QWidget
from shiboken6 import delete, isValid

from torrentlinker.agent.desktop import DesktopServer
from torrentlinker.config import Settings
from torrentlinker.store import Store
from torrentlinker.updates import installed_version

if TYPE_CHECKING:
    from torrentlinker.c411_window import Accept, Logins, OwnWindow
    from torrentlinker.disk_rename import DiskRenamePlan

log = logging.getLogger(__name__)
SIGNED_IN_AGAIN = 3600 * 1000  # the page's session lasts 12 hours; a new one comes every hour


class _Job:
    def __init__(self, work: Callable[[], Any]) -> None:
        self.work, self.done = work, threading.Event()
        self.result: Any = None
        self.error: BaseException | None = None

    def run(self) -> None:
        try:
            self.result = self.work()
        except BaseException as error:  # noqa: BLE001 - raised again where it was asked
            self.error = error
        finally:
            self.done.set()


class Screen(QObject):
    """Run work on the GUI thread for a server thread, which waits for its result."""

    asked = Signal(object)

    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self.closed = threading.Event()
        self.asked.connect(lambda job: job.run(), Qt.ConnectionType.QueuedConnection)

    def __call__(self, work: Callable[[], Any]) -> Any:
        job = _Job(work)
        if QThread.currentThread() == self.thread():
            job.run()
        else:
            if not self.closed.is_set():
                self.asked.emit(job)
            while not job.done.wait(0.1):
                if self.closed.is_set():
                    raise ValueError("TorrentLinker is closing.")
        if job.error is not None:
            raise job.error
        return job.result


class Page(QWebEnginePage):
    """TorrentLinker's own pages only: every other address opens in the person's browser."""

    def __init__(self, profile: QWebEngineProfile, parent: QObject) -> None:
        super().__init__(profile, parent)
        self.home = QUrl()

    def ours(self, url: QUrl) -> bool:
        return (url.scheme(), url.host(), url.port()) == (
            self.home.scheme(),
            self.home.host(),
            self.home.port(),
        )

    def acceptNavigationRequest(self, url: QUrl | str, kind: Any, main: bool) -> bool:
        url = QUrl(url)
        if not main or self.ours(url) or url.scheme() in ("about", "blob", "data"):
            return True
        if url.scheme() in ("http", "https", "mailto", "magnet"):
            QDesktopServices.openUrl(url)
        return False

    def createWindow(self, _kind: QWebEnginePage.WebWindowType) -> QWebEnginePage:
        return Leaving(self)

    def javaScriptConsoleMessage(self, level: Any, text: str, line: int, source: str) -> None:
        if level == QWebEnginePage.JavaScriptConsoleMessageLevel.ErrorMessageLevel:
            log.warning("page: %s (%s:%s)", text[:300], QUrl(source).path(), line)


class Leaving(QWebEnginePage):
    """A page's request for a new window: its address goes to the person's browser."""

    def __init__(self, opener: Page) -> None:
        super().__init__(opener.profile(), opener)
        self.opener = opener
        QTimer.singleShot(60_000, self, self.deleteLater)  # one that never went anywhere

    def acceptNavigationRequest(self, url: QUrl | str, kind: Any, main: bool) -> bool:
        url = QUrl(url)
        if url.scheme() == "about":
            return True
        if self.opener.ours(url):
            # A guide, an archive, a file: the window keeps the session, so it serves it itself.
            if url.path().startswith("/api/"):
                self.opener.download(url)
            else:
                self.opener.setUrl(url)
        elif url.scheme() in ("http", "https"):
            QDesktopServices.openUrl(url)
        QTimer.singleShot(0, self, self.deleteLater)
        return False


class WebWindow(QMainWindow):
    started = Signal()
    failed = Signal(str)

    def __init__(
        self, settings: Settings, settings_path: Path, store: Store, *, port: int = 8790
    ) -> None:
        super().__init__()
        from torrentlinker.gui.reseed_consent import ReseedConsent
        from torrentlinker.gui.theme import pages_without_gpu

        pages_without_gpu()

        settings.ensure_profiles()
        self.settings, self.settings_path = settings, settings_path
        self.setWindowTitle(f"TorrentLinker {installed_version()}")
        available = self.screen().availableGeometry()
        self.resize(min(1360, available.width() - 40), min(860, available.height() - 60))
        self.on_screen = Screen(self)
        self.server = DesktopServer(settings, settings_path, store, port=port, host=self)
        self.consent = ReseedConsent(self, lambda: self.server.setup.settings.client.display_name)
        self.media: Any = None
        self.player: Any = None
        self.receiver: Any = None
        self.client = settings.active_client_id
        self.full_screen_before = False

        folder = settings_path.parent / "web"
        self.profile = QWebEngineProfile("torrentlinker", self)
        self.profile.setPersistentStoragePath(str(folder / "storage"))
        self.profile.setCachePath(str(folder / "cache"))
        self.profile.setPersistentCookiesPolicy(
            QWebEngineProfile.PersistentCookiesPolicy.NoPersistentCookies
        )
        self.profile.downloadRequested.connect(self._download)
        self.view = QWebEngineView(self)
        self.page = Page(self.profile, self)
        self.page.permissionRequested.connect(self._permission)
        self.page.fullScreenRequested.connect(self._full_screen)
        self.page.renderProcessTerminated.connect(self._page_died)
        attributes = self.page.settings()
        for wanted in (
            attributes.WebAttribute.FullScreenSupportEnabled,
            attributes.WebAttribute.JavascriptCanAccessClipboard,
        ):
            attributes.setAttribute(wanted, True)
        attributes.setAttribute(attributes.WebAttribute.PlaybackRequiresUserGesture, False)
        self.view.setPage(self.page)
        self.waiting = QLabel(self.tr("Starting TorrentLinker…"))
        self.waiting.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.waiting.setWordWrap(True)
        self.stack = QStackedWidget()
        for widget in (self.waiting, self.view):
            self.stack.addWidget(widget)
        self.setCentralWidget(self.stack)
        self.renewal = QTimer(self)
        self.renewal.setInterval(SIGNED_IN_AGAIN)
        self.renewal.timeout.connect(self._sign_in)
        self.started.connect(self._open)
        self.failed.connect(self.waiting.setText)
        self.starting: threading.Thread | None = None

    # The server ----------------------------------------------------------------------------

    def startup(self) -> None:
        if self.starting is None:
            self.starting = threading.Thread(target=self._start, daemon=True, name="desktop-start")
            self.starting.start()

    def _start(self) -> None:
        try:
            try:
                self.server.start()
            except OSError as error:
                if error.errno != errno.EADDRINUSE and getattr(error, "winerror", 0) != 10048:
                    raise
                # Another program has the usual port. Agents will look for it there; the window not.
                log.warning("Port %s is taken; another one is used.", self.server.port)
                self.server.port = 0
                self.server.start()
        except Exception as error:  # noqa: BLE001 - shown in the window
            log.exception("The desktop app could not start.")
            self.failed.emit(self.server.setup.secrets.redact(str(error)))
            return
        self.started.emit()

    @property
    def address(self) -> str:
        return self.server.url.removesuffix("mcp/")

    def _sign_in(self) -> None:
        """The window is the owner's: no password to type. It is made anew at each start."""
        cookie = QNetworkCookie(b"tl_session", self.server.app.state.owner_session().encode())
        cookie.setPath("/")
        cookie.setHttpOnly(True)
        cookie.setSameSitePolicy(QNetworkCookie.SameSite.Strict)
        self.profile.cookieStore().setCookie(cookie, QUrl(self.address))

    def _open(self) -> None:
        self.page.home = QUrl(self.address)
        self._sign_in()
        self.renewal.start()
        self.view.load(QUrl(self.address))
        self.stack.setCurrentWidget(self.view)
        self._start_receiver()

    def _page_died(self, *_: Any) -> None:
        log.warning("The page's process ended; it is loaded again.")
        QTimer.singleShot(500, self, self.view.reload)

    def _start_receiver(self) -> None:
        """An extension paired before still answers here, until c411 is signed in to."""
        from torrentlinker.companion import CompanionReceiver

        setup = self.server.setup
        workspace = setup.profile_workspace()
        if self.receiver is not None or not workspace.extension_paired:
            return
        try:
            self.receiver = CompanionReceiver(
                workspace,
                lambda: (setup.settings.indexer.url, setup.secrets.get("indexer-api-key")),
                port=workspace.receiver_port(),
            )
        except OSError:
            log.warning("The browser extension's port is taken.")

    # What the page asks of the window (web/desktop.py) ---------------------------------------

    def choose(self, start: str, file: bool) -> str:
        from torrentlinker.gui.settings_common import choose_directory

        def ask() -> str:
            if not file:
                return choose_directory(self, self.tr("Choose folder"), start)
            path, _ = QFileDialog.getOpenFileName(self, self.tr("Choose a file"), start)
            return path

        return self.on_screen(ask)

    def approve_renames(self, plan: DiskRenamePlan) -> bool:
        return self.consent.approve(plan)

    def sound(self, command: dict[str, Any]) -> None:
        def work() -> None:
            from torrentlinker.gui.sound import Sound

            if self.player is None:
                self.player = Sound(self._sound_event, self)
            self.player.command(command)

        self.on_screen(work)

    def _sound_event(self, event: dict[str, Any]) -> None:
        if not self.on_screen.closed.is_set() and isValid(self.page):
            self.page.runJavaScript(f"window.tlDesktop?.event({json.dumps(event)})")

    def play(self, client: str, ids: list[str], index: int) -> None:
        self.on_screen(lambda: self._film(client).command("play", media_ids=list(ids), index=index))

    def preview(self, client: str, identifier: str) -> None:
        self.on_screen(lambda: self._film(client).start_preview(identifier))

    def login_window(self, accept: Accept, logins: Callable[[], Logins]) -> OwnWindow:
        from torrentlinker.c411_window import OwnWindow
        from torrentlinker.gui.login_window import EngineWindow, open_browser, ordinary_browser

        def start(language: str, login: bytes) -> Any:
            if ordinary_browser():
                return open_browser(language, login)
            return EngineWindow(self.on_screen, language)

        return OwnWindow(accept, logins, start)

    # Films -------------------------------------------------------------------------------------

    def _film(self, client: str) -> Any:
        """The film player over the pages, for this Torrent Client's library."""
        from torrentlinker.gui.media import MediaTab

        self.client = client
        if self.media is None:
            self.media = MediaTab(
                lambda: self.server.app.state.assistant,
                lambda: self.client,
                lambda: self.go("#/setup/library"),
            )
            self.media.alone = True
            self.media.video_left.connect(self.show_pages)
            self.media.center_mode_requested.connect(self._center)
            self.media.connections_requested.connect(lambda: self.go("#/setup/assistant"))
            self.media.discussion_requested.connect(lambda _: self.go("#/assistant"))
            self.stack.addWidget(self.media)
        self.stack.setCurrentWidget(self.media)
        self.media.activate()
        return self.media

    def show_pages(self) -> None:
        if self.stack.currentWidget() is self.media:
            self.stack.setCurrentWidget(self.view)
            self.page.runJavaScript("document.dispatchEvent(new Event('visibilitychange'))")

    def go(self, route: str) -> None:
        self.show_pages()
        self.page.runJavaScript(f"location.hash = {json.dumps(route)}")

    def _center(self, enabled: bool) -> None:
        self.media.set_center_mode(enabled)
        self._fill_screen(enabled)

    # The page's own requests -------------------------------------------------------------------

    def _fill_screen(self, enabled: bool) -> None:
        if enabled and not self.isFullScreen():
            self.full_screen_before = self.isMaximized()
            self.showFullScreen()
        elif not enabled and self.isFullScreen():
            self.showMaximized() if self.full_screen_before else self.showNormal()

    def _full_screen(self, request: QWebEngineFullScreenRequest) -> None:
        request.accept()
        self._fill_screen(request.toggleOn())

    def _permission(self, permission: QWebEnginePermission) -> None:
        kinds = QWebEnginePermission.PermissionType
        wanted = permission.permissionType() in (kinds.ClipboardReadWrite, kinds.Notifications)
        if wanted and self.page.ours(permission.origin()):
            permission.grant()
        else:
            permission.deny()

    def _download(self, request: QWebEngineDownloadRequest) -> None:
        folder = Path(request.downloadDirectory())
        path, _ = QFileDialog.getSaveFileName(
            self, self.tr("Save"), str(folder / request.downloadFileName())
        )
        if not path:
            request.cancel()
            return
        request.setDownloadDirectory(str(Path(path).parent))
        request.setDownloadFileName(Path(path).name)
        request.accept()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape and self.isFullScreen():
            if self.media is not None and self.stack.currentWidget() is self.media:
                self._center(False)
            else:
                self._fill_screen(False)
            event.accept()
        else:
            super().keyPressEvent(event)

    def closeEvent(self, event: QCloseEvent) -> None:
        self.stop()
        super().closeEvent(event)

    def stop(self) -> None:
        if self.on_screen.closed.is_set():
            return
        self.renewal.stop()
        if self.media is not None:
            self.media.stop()
        if self.player is not None:
            self.player.stop()
        self.consent.cancel()
        if self.receiver is not None:
            self.receiver.stop()
            self.receiver = None
        self.on_screen.closed.set()
        if self.starting is not None:
            self.starting.join(timeout=10)
        self.server.close()
        # The engine's order: its page first, then the profile the page uses.
        self.stack.setCurrentWidget(self.waiting)
        if self.media is not None:
            delete(self.media)  # its own pages too: left to the end of the program, they crash it
            self.media = None
        delete(self.view)
        delete(self.page)
        delete(self.profile)


def only_one(directory: Path, window: Callable[[], QWidget | None], parent: QObject) -> bool:
    """False when TorrentLinker already runs on this data: its window comes to the front instead.

    Two would do the same background work twice, on the same files.
    """
    import hashlib

    from PySide6.QtNetwork import QLocalServer, QLocalSocket

    name = "torrentlinker-" + hashlib.sha256(str(directory.resolve()).encode()).hexdigest()[:16]
    other = QLocalSocket()
    other.connectToServer(name)
    if other.waitForConnected(500):
        other.disconnectFromServer()
        return False
    QLocalServer.removeServer(name)  # left by one that crashed
    server = QLocalServer(parent)
    server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)

    def show() -> None:
        while (caller := server.nextPendingConnection()) is not None:
            caller.deleteLater()
        front = window()
        if front is not None:
            front.setWindowState(front.windowState() & ~Qt.WindowState.WindowMinimized)
            front.show()
            front.raise_()
            front.activateWindow()

    server.newConnection.connect(show)
    server.listen(name)
    return True
