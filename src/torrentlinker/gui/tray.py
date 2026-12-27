"""Torrents go on without the window (#59): the question asked when it closes, and the tray icon.

Only while the built-in client is one of the clients. Its engine is asked on a thread: it may be
busy, or still loading a very long list, and neither may hold the window.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

if TYPE_CHECKING:
    from torrentlinker.builtin_host import Host

log = logging.getLogger(__name__)
OFTEN, SELDOM = 1500, 10_000  # milliseconds between two looks: the menu is open, or not
STAY, QUIT = 1, 2  # the question's answers; 0 leaves the window open


class CloseQuestion(QDialog):
    """`active` torrents, or None while they are still being read from the disk."""

    def __init__(self, parent: QWidget, active: int | None, tray: bool) -> None:
        super().__init__(parent)
        self.setWindowTitle(self.tr("Close TorrentLinker"))
        self.setMinimumWidth(460)
        box = QVBoxLayout(self)
        box.setContentsMargins(24, 22, 24, 20)
        box.setSpacing(12)
        if active is None:
            said = self.tr("Your torrents are still starting")
        elif active == 1:
            said = self.tr("1 torrent is still active")
        else:
            said = self.tr("{0} torrents are still active").format(active)
        self.title = QLabel(said)
        font = self.title.font()
        font.setBold(True)
        self.title.setFont(font)
        text = QLabel(
            self.tr(
                "TorrentLinker can go on sharing them with its window closed. "
                "You find it again by its icon, near the clock."
            )
            if tray
            else self.tr(
                "TorrentLinker can go on sharing them with its window closed. "
                "To find the window again, open TorrentLinker once more."
            )
        )
        text.setWordWrap(True)
        self.again = QCheckBox(self.tr("Do not ask again"))
        self.again.setVisible(tray)  # without an icon, this question is the way to quit
        row = QHBoxLayout()
        row.setSpacing(10)
        row.addStretch()
        self.leave = QPushButton(self.tr("Quit"))
        self.leave.setAutoDefault(False)
        self.leave.clicked.connect(lambda: self.done(QUIT))
        self.stay = QPushButton(self.tr("Keep sharing"))
        self.stay.setProperty("primary", True)
        self.stay.setDefault(True)
        self.stay.clicked.connect(lambda: self.done(STAY))
        row.addWidget(self.leave)
        row.addWidget(self.stay)
        for widget in (self.title, text, self.again):
            box.addWidget(widget)
        box.addSpacing(6)
        box.addLayout(row)


def drawn(base: QIcon, state: str) -> QIcon:
    """The app's icon: greyed when everything is suspended, with a red dot when the torrents'
    connection is down."""
    side = 64
    image = QPixmap(side, side)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    if state == "suspended":
        painter.setOpacity(0.55)
        painter.drawPixmap(0, 0, base.pixmap(side, side, QIcon.Mode.Disabled))
    else:
        painter.drawPixmap(0, 0, base.pixmap(side, side))
    if state == "blocked":
        painter.setPen(QColor("white"))
        painter.setBrush(QColor("#d92d20"))
        painter.drawEllipse(36, 36, 26, 26)
    painter.end()
    return QIcon(image)


class Tray(QObject):
    """Follows the built-in client; its icon is there while that client is used, where the system
    shows such icons."""

    looked = Signal(object)

    def __init__(
        self,
        window: QWidget,
        host: Callable[[], Host | None],
        open_window: Callable[[], None],
        open_torrents: Callable[[], None],
        leave: Callable[[], None],
    ) -> None:
        super().__init__(window)
        self.host = host
        self.there = QSystemTrayIcon.isSystemTrayAvailable()  # read by server threads too
        self.last: dict[str, Any] | None = None  # the last summary; None: not used, or no answer
        self.known = False
        self._looking = False
        self._closed = False
        self.base = window.windowIcon()
        self._state = ""
        self.timer = QTimer(self)
        self.timer.setInterval(SELDOM)
        self.timer.timeout.connect(self.look)
        self.menu = QMenu(window)
        self.now, self.count = QAction(self.menu), QAction(self.menu)
        for line in (self.now, self.count):
            line.setEnabled(False)
            self.menu.addAction(line)
        self.menu.addSeparator()
        self.menu.addAction(self.tr("Open TorrentLinker")).triggered.connect(open_window)
        self.menu.addAction(self.tr("Show the torrents")).triggered.connect(open_torrents)
        self.menu.addSeparator()
        self.slow = self.menu.addAction(self.tr("Reduced speed"))
        self.slow.setCheckable(True)
        self.slow.triggered.connect(lambda on: self._do(lambda host: host.slow_down(on)))
        self.all = self.menu.addAction(self.tr("Suspend all"))
        self.all.triggered.connect(self._all)
        self.menu.addSeparator()
        self.menu.addAction(self.tr("Quit and stop sharing")).triggered.connect(leave)
        self.icon = QSystemTrayIcon(drawn(self.base, "on"), self)
        self.icon.setContextMenu(self.menu)
        trigger = QSystemTrayIcon.ActivationReason.Trigger
        self.icon.activated.connect(lambda why: open_window() if why == trigger else None)
        self.menu.aboutToShow.connect(self._opened)
        self.menu.aboutToHide.connect(lambda: self.timer.setInterval(SELDOM))
        self.looked.connect(self._show)

    # Following -----------------------------------------------------------------------------

    def start(self) -> None:
        self.timer.start()
        self.look()

    def _opened(self) -> None:
        self.timer.setInterval(OFTEN)
        self.look()

    def look(self) -> None:
        self.there = QSystemTrayIcon.isSystemTrayAvailable()
        if not self._looking and not self._closed:
            self._looking = True
            threading.Thread(target=self._ask, daemon=True, name="tray").start()

    def _ask(self, before: Callable[[Host], None] | None = None) -> None:
        found = None
        try:
            if (host := self.host()) is not None:
                if before is not None:
                    before(host)
                found = host.summary()
        except (ConnectionError, RuntimeError, ValueError) as error:
            log.warning("The built-in client did not answer the tray: %s", error)
        except Exception:  # noqa: BLE001 - the icon must go on
            log.warning("The tray could not read the built-in client.", exc_info=True)
        self.last, self.known, self._looking = found, True, False
        if not self._closed:
            try:
                self.looked.emit(found)
            except RuntimeError:  # the window has just gone
                log.debug("The tray closed while its torrents were read.")

    def active(self, wait: float = 1.5) -> int | None:
        """How many torrents run, as of now; None while the client is still loading them."""
        host = self.host()
        if host is None or not host.used():
            return 0
        asked = threading.Thread(target=self._ask, daemon=True, name="tray")
        asked.start()
        asked.join(wait)
        if asked.is_alive() and not self.known:
            return None
        return int(self.last["active"]) if self.last else 0

    # Showing -------------------------------------------------------------------------------

    def _show(self, said: dict[str, Any] | None) -> None:
        if self._closed:
            return
        if said is None:
            self.icon.setVisible(bool(self.host_used() and self.there))
            return
        way = said["way"]
        name = way["name"] or self.tr("The connection")
        moving = said["active"] or not said["suspended"]
        if way["state"] == "down":
            state, now = "blocked", self.tr("{0} is down: torrents wait").format(name)
        elif way["state"] == "unfit":
            state, now = "blocked", self.tr("{0} cannot carry torrents").format(name)
        elif not moving:
            state, now = "suspended", self.tr("Everything is suspended")
        else:
            state, now = "on", f"↓ {self.speed(said['down'])}   ↑ {self.speed(said['up'])}"
        downloads = (
            self.tr("{0} download") if said["downloads"] < 2 else self.tr("{0} downloads")
        ).format(said["downloads"])
        self.now.setText(now)
        self.count.setText(f"{downloads} · " + self.tr("{0} seeding").format(said["seeds"]))
        self.slow.setChecked(said["slow"])
        self.all.setText(self.tr("Suspend all") if moving else self.tr("Resume all"))
        self.all.setEnabled(bool(said["active"] or said["suspended"]))
        if state != self._state:
            self._state = state
            self.icon.setIcon(drawn(self.base, state))
        self.icon.setToolTip(f"TorrentLinker\n{now}")
        self.icon.setVisible(self.there)

    def host_used(self) -> bool:
        host = self.host()
        return host is not None and host.used()

    def speed(self, rate: float) -> str:
        if rate < 1024 * 1024:
            return f"{rate / 1024:.0f} " + self.tr("KiB/s")
        return f"{self.locale_number(rate / 1024 / 1024)} " + self.tr("MiB/s")

    def locale_number(self, value: float) -> str:
        return f"{value:.1f}".replace(".", self.tr(".", "decimal separator"))

    # Doing ---------------------------------------------------------------------------------

    def _do(self, work: Callable[[Host], None]) -> None:
        threading.Thread(target=self._ask, args=(work,), daemon=True, name="tray").start()

    def _all(self) -> None:
        said = self.last
        if said is not None:
            on = bool(said["active"])
            self._do(lambda host: host.suspend(on))

    def close(self) -> None:
        self._closed = True
        self.timer.stop()
        self.icon.hide()
