"""L17: a native Linux window drafts a seeded file and imports a real Radarr follow."""

import base64
import json
import socket
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import keyring
import pytest
from pytestqt.exceptions import TimeoutError as QtTimeoutError

from tests.conftest import MemoryKeyring
from tests.settings_support import open_tab
from tests.test_community_interfaces import js, wait_js
from tests.test_release_live import ENV, LIVE, sandbox, torrents, until
from tests.test_release_sandbox import load

radarr = load("release_radarr")
pytestmark = pytest.mark.skipif(not LIVE, reason="requires the isolated release sandbox on Linux")
INSTANCES = {"transmission": "l17-transmission", "radarr": "l17-radarr"}


@pytest.fixture
def desktop_apps(tmp_path):
    base = Path(ENV["TL_REL_DATA"]) / "scenarios" / tmp_path.parent.name
    base.mkdir(exist_ok=True)
    case = base / "desktop"
    case.mkdir()
    network = json.loads(sandbox.run("docker", "network", "inspect", sandbox.NETWORK))[0]
    assert network["Internal"] and network["Labels"]["tl.throwaway"] == "release-beta52"
    sandbox.prepare(case)
    created = []
    try:
        for role, name in INSTANCES.items():
            created.append(sandbox.run(*sandbox.command(role, case, instance=name)))
        sandbox.wait(list(INSTANCES), instances=INSTANCES)
        radarr.seed_radarr(case, role=INSTANCES["radarr"], downloader=INSTANCES["transmission"])
        yield case
    finally:
        for identifier in reversed(created):
            sandbox.run("docker", "rm", "-f", identifier)


def prepare_upload(case, host):
    source = case / "data/complete/Harbour lighthouse/Harbour lighthouse.stl"
    source.parent.mkdir()
    source.write_text("solid lighthouse\nendsolid lighthouse\n")
    metainfo, infohash = sandbox.release_media.make_torrent(source.parent, private=True)
    answer = sandbox.rpc(
        host,
        "torrent-add",
        metainfo=base64.b64encode(metainfo).decode(),
        **{"download-dir": "/downloads/complete", "paused": True},
    )
    added = answer["arguments"]["torrent-added"]
    assert added["hashString"] == infohash
    sandbox.rpc(host, "torrent-verify", ids=[added["id"]])
    until(
        lambda: any(
            row["hashString"] == infohash and row["percentDone"] == 1
            for row in torrents(host, "percentDone")
        ),
        "Transmission did not verify the upload source",
    )
    return source, infohash


def capture(qtbot, window, tab, path):
    # The JS bridge can reply before Qt WebEngine presents the updated page to X11.
    js(
        qtbot,
        tab,
        """
        window.releaseScreenPainted = false;
        requestAnimationFrame(() => requestAnimationFrame(() => {
            window.releaseScreenPainted = true;
        }));
    """,
    )
    wait_js(qtbot, tab, "window.releaseScreenPainted")
    assert window.screen().grabWindow(window.winId()).save(str(path))


def draft_upload(qtbot, window, source, proof, monkeypatch):
    from PySide6.QtWidgets import QFileDialog

    tab = window.upload_workspace
    window.tabs.setCurrentWidget(tab)
    wait_js(qtbot, tab, "document.querySelectorAll('.step').length === 6")
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (str(source), ""))
    js(qtbot, tab, "document.querySelector('[data-action=file]').click()")
    js(qtbot, tab, "document.querySelector('[data-picker=file]').click()")
    wait_js(
        qtbot, tab, f"document.querySelector('#manual-path').value === {json.dumps(str(source))}"
    )
    failures = []
    tab.bridge.response.connect(
        lambda _, result: (
            failures.append(json.loads(result)["error"])
            if json.loads(result).get("error")
            else None
        )
    )
    js(
        qtbot,
        tab,
        "document.querySelector('#manual-kind').value='10';"
        "document.querySelector('#manual-form').requestSubmit()",
    )
    qtbot.waitUntil(
        lambda: bool(
            failures or js(qtbot, tab, "Boolean(document.querySelector('#confirm-existing'))")
        ),
        timeout=20000,
    )
    assert not failures, failures
    (draft,) = window.store.local_drafts()
    assert Path(draft["path"]).samefile(source)
    capture(qtbot, window, tab, proof / "01-brouillon.png")


def click_button(qtbot, tab, text):
    selector = (
        "[...document.querySelectorAll('button')]"
        f".find(b => b.getClientRects().length && b.textContent.trim() === {json.dumps(text)})"
    )
    wait_js(qtbot, tab, f"Boolean({selector}?.getClientRects().length)")
    js(qtbot, tab, selector + ".click()")


def import_from_radarr(qtbot, window, url, key, proof):
    window.open_settings()
    tab = window._settings_page.view
    wait_js(qtbot, tab, "Boolean(document.querySelector('.conn-tabs button'))")
    open_tab(qtbot, tab, "Imports")
    wait_js(qtbot, tab, "Boolean(document.querySelector('button[data-app=radarr]'))")
    js(qtbot, tab, "document.querySelector('button[data-app=radarr]').click()")
    wait_js(qtbot, tab, "Boolean(document.querySelector('input[type=url]'))")
    js(qtbot, tab, f"document.querySelector('input[type=url]').value = {json.dumps(url)}")
    js(qtbot, tab, f"document.querySelector('input[type=password]').value = {json.dumps(key)}")
    click_button(qtbot, tab, "Enregistrer la connexion")
    click_button(qtbot, tab, "Simuler l’importation")
    wait_js(
        qtbot, tab, "document.querySelector('.ai-controls button.primary')?.getClientRects().length"
    )
    js(qtbot, tab, "document.querySelector('.ai-controls').scrollIntoView({block:'center'})")
    capture(qtbot, window, tab, proof / "02-simulation-radarr.png")
    failures = []

    def record_error(_identifier, raw):
        if error := json.loads(raw).get("error"):
            failures.append(str(error).replace(key, "…"))

    tab.bridge.response.connect(record_error)
    click_button(qtbot, tab, "Importer")
    expected = "En attente de l’arrêt de Radarr"
    badge = "document.querySelector('dialog.ai-sheet[open] .ai-badge')?.textContent"
    try:
        qtbot.waitUntil(lambda: bool(failures) or js(qtbot, tab, badge) == expected, timeout=30000)
    except QtTimeoutError:
        dialog = js(qtbot, tab, "document.querySelector('dialog.ai-sheet[open]')?.innerText")
        raise AssertionError(str(dialog).replace(key, "…")) from None
    assert not failures, failures
    capture(qtbot, window, tab, proof / "03-importation.png")
    click_button(qtbot, tab, "Fermer")
    window.close_settings()


def test_upload_import_and_follows_on_linux(desktop_apps, qtbot, monkeypatch):
    from PySide6.QtWidgets import QApplication

    from torrentlinker.config import IndexerSettings, Settings, TransmissionSettings
    from torrentlinker.credentials import set_secret
    from torrentlinker.domain import ContentKind, LibraryFolder, TorrentClient
    from torrentlinker.gui.main_window import MainWindow
    from torrentlinker.store import Store

    assert isinstance(keyring.get_keyring(), MemoryKeyring)
    assert QApplication.platformName() == "xcb", "run as bl-native-startup under the sandbox Xvfb"
    case = desktop_apps
    proof = Path(ENV["TL_REL_EVIDENCE"]) / "desktop" / case.parent.name
    proof.mkdir(parents=True)
    host = sandbox.ip(INSTANCES["transmission"])
    source, infohash = prepare_upload(case, host)
    address = f"http://{sandbox.ip(INSTANCES['radarr'])}:7878"
    key = radarr.arr_sandbox.api_key(case, "radarr")
    with httpx.Client(base_url=address, headers={"X-Api-Key": key}, trust_env=False) as api:
        movies = api.get("/api/v3/movie").raise_for_status().json()
        (movie,) = movies
        assert movie["title"] == "Nosferatu" and movie["monitored"]

    allowed = {
        host,
        urlsplit(address).hostname,
        urlsplit(ENV["TL_REL_INDEXER"]).hostname,
        "127.0.0.1",
        "::1",
        "localhost",
    }
    resolve = socket.getaddrinfo

    def resolve_in_sandbox(name, *args, **kwargs):
        if name not in allowed:
            raise OSError("Only this desktop fixture's release services are reachable")
        return resolve(name, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", resolve_in_sandbox)
    directory = case / "native"
    directory.mkdir()
    settings = Settings(
        language="fr",
        theme="dark",
        client=TorrentClient.TRANSMISSION,
        transmission=TransmissionSettings(host=f"http://{host}:9091"),
        indexers=[
            IndexerSettings(enabled=False),
            IndexerSettings(
                id="local-torznab", name="Torznab local", url=ENV["TL_REL_INDEXER"] + "/api"
            ),
        ],
        library_folders=[LibraryFolder(case / "data/Movies", kind=ContentKind.MOVIE)],
    )
    path = directory / "settings.json"
    settings.save(path)
    set_secret(settings.indexer_secret("local-torznab"), ENV["TL_REL_INDEXER_KEY"])
    window = MainWindow(settings, path, Store(directory / "state.db"))
    qtbot.addWidget(window)
    window.resize(1240, 880)
    window.show()
    try:
        draft_upload(qtbot, window, source, proof, monkeypatch)
        import_from_radarr(qtbot, window, address, key, proof)
        feeds = window.feeds_tab
        window.tabs.setCurrentWidget(feeds)
        wait_js(qtbot, feeds, "Boolean(document.querySelector('[data-tab=follows]'))")
        js(qtbot, feeds, "document.querySelector('[data-tab=follows]').click()")
        wait_js(
            qtbot,
            feeds,
            "document.querySelector('[data-tab=follows][aria-selected=true]') && "
            "document.querySelector('#follows-body')?.getClientRects().length && "
            "document.querySelector('#follows-body').textContent.includes('Nosferatu')",
        )
        (follow,) = window.assistant_service().agent.feed_control.follows.listing()["follows"]
        assert follow["tmdb"] == str(movie["tmdbId"]) and follow["held_until_takeover"]
        profile = follow["profile"]
        assert profile and profile in window.settings.release_score["profiles"]
        assert profile in Settings.load(path).release_score["profiles"]
        capture(qtbot, window, feeds, proof / "04-suivis.png")
        (proof / "screens.json").write_text(
            json.dumps(
                {
                    "draft": source.name,
                    "verified_torrent": infohash,
                    "radarr_film": movie["title"],
                    "follow_tmdb": follow["tmdb"],
                    "waiting_for_radarr": bool(follow["held_until_takeover"]),
                    "profile": profile,
                    "qt_platform": QApplication.platformName(),
                },
                indent=2,
            )
            + "\n"
        )
    finally:
        window.close()
