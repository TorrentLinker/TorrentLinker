"""The desktop without its window (#59): the question asked at closing, the tray icon and its menu,
and the start with the computer. The windows are the real ones; the engine writes down what it is
asked."""

import os
import shlex
import sys
import threading
import time

import pytest

pytest.importorskip("PySide6.QtWebEngineWidgets")

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QDialog

from tests.test_builtin_host import Told
from tests.test_web_window import call, js, make  # noqa: F401 - its fixture
from torrentlinker import app, autostart, builtin_host
from torrentlinker.config import Settings
from torrentlinker.domain import TorrentClient
from torrentlinker.gui import tray
from torrentlinker.gui.tray import QUIT, STAY, CloseQuestion

command_file = autostart._file  # the real one: `conftest` gives every test a folder of its own


answering: list = []


class Summed(Told):
    """An engine with torrents."""

    now = {"active": 5, "suspended": 0, "downloads": 1, "seeds": 4, "down": 4_400_000, "up": 1200}
    asked: list = []
    slow = 0.0

    def ask(self, name, **values):
        found = super().ask(name, **values)
        if name != "summary":
            if name != "status":
                self.asked.append((name, values["on"]))
            return found
        time.sleep(self.slow)
        return {**self.now, "slow": False}


@pytest.fixture
def opened(make, qtbot, monkeypatch):  # noqa: F811
    """The desktop's window with the built-in client in use, on a system with or without a tray."""
    monkeypatch.setattr(builtin_host, "EngineProcess", Summed)
    monkeypatch.setattr(builtin_host, "available", lambda: True)
    monkeypatch.setattr(Summed, "now", dict(Summed.now))
    monkeypatch.setattr(Summed, "asked", [])

    def build(there, **options):
        monkeypatch.setattr(
            tray.QSystemTrayIcon, "isSystemTrayAvailable", staticmethod(lambda: there)
        )
        settings = Settings(client=TorrentClient.BUILTIN)
        settings.builtin.options = {"port": 54321, **options}
        settings.capture_client()
        window = make(settings)
        qtbot.waitUntil(lambda: window.tray_icon.known, timeout=10000)
        return window

    # At the end of a test, its windows are closed and nobody is there to answer.
    execute = CloseQuestion.exec
    monkeypatch.setattr(CloseQuestion, "exec", lambda q: execute(q) if answering else QUIT)
    yield build
    QApplication.setQuitOnLastWindowClosed(True)


def closing(window, answer, again=False):
    """Close the window, and answer its question. Returns what was asked, or None."""
    asked = []

    def reply():
        found = [w for w in QApplication.topLevelWidgets() if isinstance(w, CloseQuestion)]
        for question in (q for q in found if q.isVisible()):
            asked.append((question.title.text(), question.again.isVisible()))
            if shots := os.getenv("TL_SHOTS"):
                question.grab().save(f"{shots}/question-{len(os.listdir(shots))}.png")
            question.again.setChecked(again)
            question.done(answer)

    timer = QTimer()
    timer.setInterval(100)
    timer.timeout.connect(reply)
    timer.start()
    answering.append(window)
    window.close()
    answering.clear()
    timer.stop()
    return asked[0] if asked else None


def ended(window):
    return window.on_screen.closed.is_set()


def test_without_the_client_closing_quits_as_before(make, qtbot):  # noqa: F811
    window = make()
    assert closing(window, QDialog.DialogCode.Rejected) is None
    assert ended(window) and not window.tray_icon.icon.isVisible()


def test_torrents_go_on_without_a_tray(opened, qtbot):
    window = opened(there=False)
    js(qtbot, window, "location.hash='#/torrents',1")
    for name in ("first", "second"):
        assert closing(window, 0) == ("5 torrents are still active", False), name
        assert window.isVisible() and not ended(window)
    assert closing(window, STAY)
    assert not window.isVisible() and not ended(window)
    assert window.server.thread.is_alive()
    qtbot.wait(1200)  # unloaded, and not taken for a page that crashed
    assert window.page.lifecycleState() == window.page.LifecycleState.Discarded
    assert not QApplication.quitOnLastWindowClosed()
    window.appear()  # opened again
    qtbot.waitUntil(
        lambda: js(qtbot, window, "document.getElementById('workspace')?.hidden === false"),
        timeout=30000,
    )
    assert js(qtbot, window, "location.hash").startswith("#/torrents")
    assert QApplication.quitOnLastWindowClosed()
    assert closing(window, QUIT)
    assert ended(window)


def test_the_choice_is_kept_only_where_an_icon_can_undo_it(opened, qtbot, monkeypatch):
    window = opened(there=True)
    assert closing(window, STAY, again=True) == ("5 torrents are still active", True)
    host = window.server.setup.builtin
    assert not window.isVisible() and host.on_close() == "stay"
    saved = Settings.load(window.settings_path)
    assert builtin_host.holder(saved).builtin["on_close"] == "stay"
    window.appear()
    assert closing(window, 0) is None
    assert not window.isVisible() and not ended(window)
    # The system no longer shows icons: nothing but this question could quit.
    monkeypatch.setattr(tray.QSystemTrayIcon, "isSystemTrayAvailable", staticmethod(lambda: False))
    window.tray_icon.look()
    window.appear()
    assert closing(window, QUIT) is not None
    assert ended(window)


def test_nothing_active_or_quit_chosen_closes_at_once(opened, qtbot):
    window = opened(there=True, on_close="stay")
    Summed.now["active"] = 0
    assert closing(window, 0) is None
    assert ended(window)


def test_quit_is_followed_without_a_question(opened, qtbot):
    window = opened(there=False, on_close="quit")
    assert closing(window, 0) is None
    assert ended(window)


def test_the_end_of_the_session_is_never_held(opened, qtbot):
    window = opened(there=False)
    window._session_ends()
    assert closing(window, 0) is None
    assert ended(window)


def test_an_engine_that_still_loads_is_not_taken_for_an_empty_one(opened, qtbot, monkeypatch):
    window = opened(there=True)
    monkeypatch.setattr(Summed, "slow", 3.0)
    window.tray_icon.known = False
    assert closing(window, 0) == ("Your torrents are still starting", True)
    assert window.isVisible()


def test_the_menu_says_and_does(opened, qtbot):
    window = opened(there=True)
    icon = window.tray_icon
    qtbot.waitUntil(icon.icon.isVisible, timeout=5000)
    lines = [action.text() for action in icon.menu.actions() if action.text()]
    assert lines == [
        "↓ 4.2 MiB/s   ↑ 1 KiB/s",
        "1 download · 4 seeding",
        "Open TorrentLinker",
        "Show the torrents",
        "Reduced speed",
        "Suspend all",
        "Quit and stop sharing",
    ]
    icon.slow.trigger()
    icon.all.trigger()
    qtbot.waitUntil(lambda: sorted(Summed.asked) == [("slow", True), ("suspend", True)])
    Summed.now.update(active=0, suspended=5)
    qtbot.waitUntil(lambda: icon.look() or icon.all.text() == "Resume all", timeout=5000)
    assert icon.now.text() == "Everything is suspended"
    icon.all.trigger()
    qtbot.waitUntil(lambda: ("suspend", False) in Summed.asked)
    # Its connection is down: said, and seen on the icon.
    window.server.setup.builtin.way = lambda: {"name": "Proton VPN", "state": "down"}
    qtbot.waitUntil(lambda: icon.look() or icon._state == "blocked", timeout=5000)
    assert icon.now.text() == "Proton VPN is down: torrents wait"
    # From the menu: the torrents of a window put away, then the way out, without a question.
    Summed.now.update(active=5)
    assert closing(window, STAY)
    window._torrents()
    qtbot.waitUntil(
        lambda: str(js(qtbot, window, "location.hash")).startswith("#/torrents"), timeout=30000
    )
    window.leave()
    assert ended(window) and not icon.icon.isVisible()


def test_started_without_its_window_the_pages_wait(opened, qtbot, tmp_path, monkeypatch):
    from torrentlinker.gui.web_window import WebWindow
    from torrentlinker.store import Store

    settings = Settings(client=TorrentClient.BUILTIN)
    settings.builtin.options = {"port": 54321}
    settings.capture_client()
    path = tmp_path / "data" / "settings.json"
    settings.save(path)
    window = WebWindow(settings, path, Store(tmp_path / "data" / "state.db"), port=0)
    qtbot.addWidget(window)
    window.startup()
    qtbot.waitUntil(lambda: window.tray_icon.known, timeout=30000)
    assert not window.isVisible() and window.page.url().isEmpty()
    window._torrents()
    qtbot.waitUntil(
        lambda: str(js(qtbot, window, "location.hash")).startswith("#/torrents"), timeout=30000
    )
    assert closing(window, QUIT)
    assert ended(window)


def test_the_card_has_the_windows_two_choices(opened, qtbot):
    window = opened(there=False, on_close="stay")
    frame = "document.querySelector('#settings-frame').contentDocument"
    js(qtbot, window, "location.hash='#/setup/clients',1")
    field = f"{frame}?.querySelector('.engine-login input')"
    qtbot.waitUntil(lambda: js(qtbot, window, f"!!{field}"), timeout=30000)
    choices = js(
        qtbot,
        window,
        f"(()=>{{const s=[...{frame}.querySelectorAll('#client-box select')]"
        ".find(s=>[...s.options].some(o=>o.value==='quit'));"
        "return JSON.stringify([s.value,...[...s.options].map(o=>o.value)])})()",
    )
    assert choices == '["ask", "ask", "quit"]'.replace(", ", ",")
    assert not autostart.on()
    js(qtbot, window, f"{field}.click(),1")
    save = f"{frame}.querySelector('.settings-form > .settings-actions button.primary')"
    js(qtbot, window, f"{save}.click(),1")
    qtbot.waitUntil(autostart.on, timeout=10000)
    if shots := os.getenv("TL_SHOTS"):
        js(qtbot, window, f"{field}.scrollIntoView({{block:'center'}}),1")
        qtbot.wait(500)
        window.grab().save(f"{shots}/card.png")
    # The client leaves: nothing is left to share at the next start.
    setup = window.server.setup
    with setup.lock:
        setup.settings.client = TorrentClient.QBITTORRENT
        setup.settings.profile().client = TorrentClient.QBITTORRENT
        setup.save()
    qtbot.waitUntil(lambda: not autostart.on(), timeout=5000)


@pytest.mark.parametrize("system", ["linux", "darwin"])
def test_the_start_with_the_computer_is_written_for_the_system(tmp_path, monkeypatch, system):
    import plistlib

    monkeypatch.setattr(autostart, "_file", command_file)
    monkeypatch.setattr(sys, "platform", system)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("APPIMAGE", "/home/me/My apps/100% Torrent$Linker.AppImage")
    file = command_file()
    assert file.is_relative_to(tmp_path) and not autostart.on()
    autostart.choose(True)
    assert autostart.on()
    wanted = ["/home/me/My apps/100% Torrent$Linker.AppImage", "--hidden"]
    if system == "darwin":
        assert plistlib.loads(file.read_bytes())["ProgramArguments"] == wanted
    else:
        lines = dict(line.split("=", 1) for line in file.read_text().splitlines()[1:])
        unescaped = lines["Exec"].replace("\\\\", "\\").replace("%%", "%").replace("\\$", "$")
        assert shlex.split(unescaped) == wanted
    autostart.choose(False)
    autostart.choose(False)
    assert not autostart.on()


def test_a_start_with_the_computer_needs_the_client(monkeypatch):
    monkeypatch.setattr(builtin_host, "available", lambda: True)
    autostart.choose(True)
    settings = Settings(client=TorrentClient.BUILTIN)
    settings.capture_client()
    assert app.without_window(settings) and autostart.on()
    assert not app.without_window(Settings()) and not autostart.on()


def test_no_thread_outlives_the_window(opened, qtbot):
    window = opened(there=True, on_close="quit")
    window.close()
    qtbot.waitUntil(lambda: not any(t.name == "tray" for t in threading.enumerate()), timeout=5000)
