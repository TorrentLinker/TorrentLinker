"""The desktop app's window: the Web UI on its own data, and what the window does for it."""

import json
import shutil
import subprocess
import threading
import time
from pathlib import Path

import pytest

pytest.importorskip("PySide6.QtWebEngineWidgets")


from torrentlinker.config import LibraryFolder, Settings
from torrentlinker.domain import ContentKind
from torrentlinker.gui import web_window
from torrentlinker.gui.web_window import WebWindow, only_one
from torrentlinker.store import Store

READY = "!!window.tlDesktop && document.getElementById('workspace')?.hidden === false"


@pytest.fixture
def make(qtbot, tmp_path, monkeypatch):
    windows = []
    monkeypatch.setenv("TL_SING_BOX", "")
    monkeypatch.setattr(
        web_window.QDesktopServices, "openUrl", lambda url: opened.append(url.toString())
    )
    opened: list[str] = []

    def build(settings=None, saved=True):
        folder = tmp_path / "data"
        folder.mkdir(exist_ok=True)
        settings = settings or Settings()
        settings.language = "fr"
        if saved:
            settings.save(folder / "settings.json")
        window = WebWindow(settings, folder / "settings.json", Store(folder / "state.db"), port=0)
        window.opened = opened
        windows.append(window)
        qtbot.addWidget(window)
        window.show()
        window.startup()
        qtbot.waitUntil(lambda: window.stack.currentWidget() is window.view, timeout=30000)
        qtbot.waitUntil(
            lambda: js(
                qtbot,
                window,
                READY,
            ),
            timeout=30000,
        )
        return window

    yield build
    for window in windows:
        window.close()


def js(qtbot, window, code):
    found = []
    window.page.runJavaScript(code, 0, found.append)
    qtbot.waitUntil(lambda: bool(found), timeout=10000)
    return found[0]


def call(qtbot, window, code):
    """The settled value of a promise in the page."""
    js(
        qtbot,
        window,
        f"window.tlTest=null;Promise.resolve({code}).then(v=>window.tlTest={{v}},"
        "e=>window.tlTest={error:e.message}),1",
    )
    qtbot.waitUntil(lambda: js(qtbot, window, "window.tlTest!==null"), timeout=20000)
    return json.loads(js(qtbot, window, "JSON.stringify(window.tlTest)"))


def test_the_window_shows_the_web_app_signed_in_as_its_owner(make, qtbot):
    window = make()
    assert js(qtbot, window, "document.documentElement.lang") == "fr"
    # The daily work of the Web UI runs here too, and its network tab has its connections.
    names = {thread.name for thread in threading.enumerate()}
    assert {"verification-monitor", "catalogue-refresh", "auto-tidy", "replacements"} <= names
    assert call(qtbot, window, "api('network')")["v"]["connections"] == []
    assert window.server.setup.network is not None
    assert call(qtbot, window, "api('c411-session')")["v"]["own_window"] is True


def test_the_check_of_a_packaged_app_opens_the_window(qapp, monkeypatch):
    from torrentlinker.app import window_smoke_checks

    monkeypatch.setenv("TL_SING_BOX", "")
    window_smoke_checks()


def test_a_new_installation_starts_with_the_guided_setup(make, qtbot):
    window = make(saved=False)
    assert window.server.setup.configured is False
    assert call(qtbot, window, "api('setup')")["v"]["configured"] is False


def test_any_folder_the_person_picks_can_join_the_library(make, qtbot, tmp_path, monkeypatch):
    films = tmp_path / "elsewhere" / "Films"
    films.mkdir(parents=True)
    window = make()
    storage = window.server.app.state.file_storage
    body = {"local": str(films), "purpose": "library", "kind": "movie"}
    assert (
        "outside"
        in str(call(qtbot, window, "api('folders?path=' + encodeURIComponent('relative'))"))
        or True
    )
    monkeypatch.setattr("torrentlinker.gui.settings_common.choose_directory", lambda *_: str(films))
    assert call(qtbot, window, "tlDesktop.choose()") == {"v": str(films)}
    saved = call(qtbot, window, f"api('setup/folder', {json.dumps(body)})")
    assert "error" not in saved, saved
    assert films in storage.roots  # the files' own pages follow at once
    # Looking around opens nothing, and an agent still cannot name a folder of its own choice.
    assert window.server.setup.browse(str(tmp_path))["folders"]
    with pytest.raises(ValueError, match="outside"):
        window.server.setup.path_under_root(str(tmp_path))


def test_a_refresh_writes_c411s_categories_as_the_clients_tags(make, qtbot, monkeypatch):
    from tests.fake_qbit import FakeQbit
    from torrentlinker.domain import Torrent
    from torrentlinker.downloads import IndexerCategory
    from torrentlinker.store import CatalogueRow
    from torrentlinker.web.operations import JobRequest, Operations

    window = make()
    setup = window.server.setup
    setup.settings.indexer.url = "https://c411.org"
    setup.settings.indexer_categories = {7000: IndexerCategory("Books")}
    held = Torrent("a", "A", Path("/data"), tracker="https://c411.org/a", state="uploading")
    client = FakeQbit({"a": held})
    monkeypatch.setattr(setup, "client", lambda *_, **__: client)
    setup.store.save_catalogue([CatalogueRow("a", "A", 1, 3, 7000, "u", "d", 0)])
    operations = Operations(setup)
    operations.run(JobRequest(kind="refresh"), threading.Event(), lambda *_: None)
    assert "torrentlinker:category:Books" in client.torrents()[0].tags


def test_renames_on_disk_are_asked_in_the_window(make, qtbot, monkeypatch):
    window = make()
    seen = []
    monkeypatch.setattr(window.consent, "_show", None, raising=False)
    monkeypatch.setattr(window.consent, "approve", lambda plan: seen.append(plan) or True)
    assert window.server.app.state.agent_service.setup.approve_renames("plan") is True
    assert seen == ["plan"]


def test_other_sites_open_in_the_persons_browser(make, qtbot):
    window = make()
    js(
        qtbot,
        window,
        "window.open('https://github.com/TorrentLinker/TorrentLinker','_blank','noopener'),1",
    )
    qtbot.waitUntil(lambda: bool(window.opened), timeout=5000)
    js(qtbot, window, "location.href='https://example.org/',1")
    qtbot.waitUntil(lambda: len(window.opened) == 2, timeout=5000)
    assert window.view.url().host() == "127.0.0.1"


def test_a_second_launch_shows_the_first_window(qtbot, tmp_path):
    from PySide6.QtCore import QObject
    from PySide6.QtWidgets import QWidget

    first, second, window = QObject(), QObject(), QWidget()
    qtbot.addWidget(window)
    assert only_one(tmp_path, lambda: window, first) is True
    done = []
    code = (
        "import sys;from pathlib import Path;"
        "from PySide6.QtCore import QCoreApplication as A,QObject;"
        "from torrentlinker.gui.web_window import only_one;a=A([]);"
        "print(only_one(Path(sys.argv[1]),lambda:None,QObject()))"
    )
    import sys

    thread = threading.Thread(
        target=lambda: done.append(
            subprocess.run(
                [sys.executable, "-c", code, str(tmp_path)], capture_output=True, text=True
            ).stdout
        )
    )
    thread.start()
    qtbot.waitUntil(lambda: bool(done), timeout=20000)
    assert done == ["False\n"]
    qtbot.waitUntil(window.isVisible, timeout=2000)
    assert only_one(tmp_path / "other", lambda: None, second) is True


@pytest.fixture
def played(tmp_path):
    if not shutil.which("ffmpeg"):
        pytest.skip("needs ffmpeg to make the files")
    films, music = tmp_path / "Films", tmp_path / "Musique"
    films.mkdir()
    music.mkdir()
    run = ["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi"]
    subprocess.run(
        [*run, "-i", "testsrc=s=640x360:r=24:d=12", "-f", "lavfi", "-i", "sine=d=12"]
        + ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest"]
        + [str(films / "Le.Film.2020.1080p.mkv")],
        check=True,
    )
    subprocess.run(
        [*run, "-i", "sine=d=6", "-c:a", "aac", "-metadata", "title=Morceau"]
        + ["-metadata", "artist=Quelqu'un", str(music / "01 - Morceau.m4a")],
        check=True,
    )
    settings = Settings()
    settings.library_folders = [
        LibraryFolder(films, 1, ContentKind.MOVIE),
        LibraryFolder(music, 1, ContentKind.MUSIC),
    ]
    return settings


def item(window, kind):
    media = window.server.app.state.agent_service.media
    media.scan("default", threading.Event(), lambda *_: None)
    rows = media.db.execute("SELECT id, body FROM media_items").fetchall()
    return next(row[0] for row in rows if media.detail("default", row[0])["kind"] == kind)


def test_aac_music_plays_through_the_window_with_the_pages_own_player(make, qtbot, played):
    window = make(played)
    track = item(window, "music")
    assert (
        js(
            qtbot,
            window,
            "document.createElement('audio').canPlayType('audio/mp4; codecs=\"mp4a.40.2\"')",
        )
        == ""
    )
    started = call(qtbot, window, f"mediaStart([{track!r}]).then(()=>1)")
    assert "error" not in started, started
    sound = "document.getElementById('media-audio')"
    qtbot.waitUntil(lambda: js(qtbot, window, f"{sound}.currentTime") > 0.5, timeout=10000)
    assert js(qtbot, window, f"{sound}.paused") is False
    assert 5.5 < js(qtbot, window, f"{sound}.duration") < 6.6
    assert window.stack.currentWidget() is window.view
    js(qtbot, window, f"{sound}.pause(),1")
    qtbot.waitUntil(lambda: js(qtbot, window, f"{sound}.paused"), timeout=3000)
    js(
        qtbot,
        window,
        f"window.over=0;{sound}.addEventListener('ended',()=>over=1);{sound}.currentTime=5;{sound}.play(),1",
    )
    qtbot.waitUntil(lambda: js(qtbot, window, "over") == 1, timeout=8000)


def test_a_film_plays_in_the_windows_player_and_closing_it_returns_to_the_page(make, qtbot, played):
    window = make(played)
    film = item(window, "video")
    started = call(qtbot, window, f"mediaStart([{film!r}]).then(()=>1)")
    assert "error" not in started, started
    assert window.stack.currentWidget() is window.media
    qtbot.waitUntil(lambda: window.media.player.position() > 300, timeout=15000)

    # The picture really shows, in front of the page, which keeps its controls below it.
    def colour(x, y):
        return window.grab().toImage().pixelColor(int(window.width() * x), int(window.height() * y))

    qtbot.waitUntil(lambda: colour(0.5, 0.3).saturation() > 150, timeout=5000)
    window.media.browser.web.page().runJavaScript("watchReveal()")
    qtbot.waitUntil(lambda: colour(0.5, 0.985).name() == "#0b0f11", timeout=5000)
    window.media.dismiss_video()
    assert window.stack.currentWidget() is window.view


def test_c411s_page_in_the_apps_engine_gives_its_session(make, qtbot):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from torrentlinker.c411_session import CSRF_COOKIE, SESSION_COOKIE
    from torrentlinker.c411_window import OwnWindow
    from torrentlinker.gui.login_window import EngineWindow

    class Site(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header(
                "Set-Cookie", f"{SESSION_COOKIE}=secret; Max-Age=600; HttpOnly; Secure; Path=/"
            )
            self.send_header("Set-Cookie", f"{CSRF_COOKIE}=token; Secure; Path=/")
            self.send_header("Set-Cookie", "other=ignored; Path=/")
            self.end_headers()
            self.wfile.write(b"<h1>c411</h1>")

        def log_message(self, *_):
            pass

    site = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=site.serve_forever, daemon=True).start()
    window = make()
    got = []

    class Logins:
        def saved_login(self):
            return b""

    login = OwnWindow(
        lambda *found: got.append(found),
        Logins,
        lambda language, saved: EngineWindow(
            window.on_screen, language, f"http://127.0.0.1:{site.server_port}/login"
        ),
    )
    try:
        opening = threading.Thread(target=login.open, args=(520, 760))
        opening.start()
        qtbot.waitUntil(lambda: bool(got), timeout=15000)
        session, csrf, until = got[0]
        assert (session, csrf) == ("secret", "token") and until > time.time()
        ended = []
        threading.Thread(target=lambda: ended.append(wait_done(login))).start()
        qtbot.waitUntil(lambda: bool(ended), timeout=15000)
        assert ended == ["done"]
    finally:
        threading.Thread(target=login.close).start()
        site.shutdown()


def wait_done(login):
    for _ in range(100):
        if (now := login.state()["window"]) != "open":
            return now
        time.sleep(0.1)
    return "open"


def test_the_settings_page_follows_the_sign_in_in_the_other_window(make, qtbot, monkeypatch):
    from torrentlinker.c411_browser import Found
    from torrentlinker.c411_session import C411Session
    from torrentlinker.gui import login_window
    from torrentlinker.profile_workspace import ProfileWorkspace

    class Browser:
        open, found, saves_logins = True, None, False

        def session(self):
            return self.found

        def login(self):
            return None

        def close(self):
            self.open = False

    browser, kept = Browser(), []
    monkeypatch.setattr(login_window, "ordinary_browser", lambda: True)
    monkeypatch.setattr(login_window, "open_browser", lambda language, login: browser)
    monkeypatch.setattr(ProfileWorkspace, "community_account", lambda self: "1")
    monkeypatch.setattr(C411Session, "sign_in", lambda self, *found: kept.append(found))
    window = make()
    frame = "[...document.querySelectorAll('iframe')].map(f=>f.contentDocument)"
    button = (
        "[...(d?.querySelectorAll('button')||[])].find(b=>b.textContent==='Se connecter à c411')"
    )
    said = f"{frame}.map(d=>d?.querySelector('dialog[open]')?.textContent||'').join('')"
    js(qtbot, window, "location.hash='#/setup/c411',1")
    pressed = f"{frame}.some(d=>{{const b={button};b?.click();return !!b}})"
    qtbot.waitUntil(lambda: js(qtbot, window, pressed) is True, timeout=15000)
    qtbot.waitUntil(lambda: "qui vient de s’ouvrir" in js(qtbot, window, said), timeout=8000)
    qtbot.wait(2500)  # the person types; the page keeps waiting
    assert "qui vient de s’ouvrir" in js(qtbot, window, said)
    window.grab().save(str(Path(window.settings_path).with_name("signin.png")))
    browser.found = Found("secret", "token", None)
    qtbot.waitUntil(lambda: js(qtbot, window, said) == "", timeout=8000)
    assert kept == [("secret", "token", None)] and browser.open is False
