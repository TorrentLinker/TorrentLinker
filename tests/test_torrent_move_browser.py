"""« Transférer… » to the built-in client on the Torrents page, laptop and phone. Fake clients."""

import os
import socket
import threading
from pathlib import Path
from typing import Any

import pytest

from tests.shell_support import wait_for_server
from tests.test_builtin_host import Told
from tests.test_torrent_move import Client, Fixture
from torrentlinker import builtin_host
from torrentlinker.config import Settings
from torrentlinker.domain import TorrentClient

pytestmark = pytest.mark.skipif(os.getenv("TL_WEB_BROWSER") != "1", reason="opt-in browser test")


@pytest.mark.parametrize(("kind", "width", "height"), [("laptop", 1366, 860), ("phone", 390, 844)])
def test_moving_to_the_built_in_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, width: int, height: int
) -> None:
    import uvicorn
    from playwright.sync_api import expect, sync_playwright

    from torrentlinker.web.app import create_app

    monkeypatch.setattr(builtin_host, "EngineProcess", Told)
    monkeypatch.setattr(builtin_host, "available", lambda: True)
    f = Fixture(tmp_path, 5)
    f.moves.close()
    (tmp_path / "films/Film 1/a.mkv").write_bytes(bytes(90_000))  # damaged
    gate = threading.Event()

    class Old(Client):
        def export_torrent(self, hash: str) -> bytes:
            gate.wait(20)
            return f.data[hash]

        def folder_settings(self) -> list[Any]:
            return []

    old, own = Old(), Old()
    old.by_hash = f.old.by_hash
    config = tmp_path / "config"
    config.mkdir()
    settings = Settings(language="fr")
    settings.capture_client()
    settings.client_profiles[0].name = "qBittorrent"
    settings.add_client("TorrentLinker")
    settings.client_profiles[1].client = TorrentClient.BUILTIN
    settings.client_profiles[1].builtin = {"port": 54873}
    settings.save(config / "settings.json")
    (config / "client.ready").touch()
    app = create_app(
        config,
        password="test-password-long",
        connector=lambda kind, *_: own if kind is TorrentClient.BUILTIN else old,
    )
    door = socket.create_server(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
    thread = threading.Thread(target=server.run, args=([door],), daemon=True)
    thread.start()
    wait_for_server(server, thread)
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            phone = kind == "phone"
            context = browser.new_context(
                viewport={"width": width, "height": height}, locale="fr-FR", is_mobile=phone
            )
            page = context.new_page()
            errors: list[str] = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(f"http://127.0.0.1:{door.getsockname()[1]}/")
            page.locator("#login-form input[type=password]").fill("test-password-long")
            page.locator("#login-form button.primary").click()
            page.locator("#login-form").wait_for(state="hidden")
            page.evaluate("location.hash='#/torrents'")
            panel = page.frame_locator("iframe[src*='torrents/view']").first

            def shot(name: str) -> None:
                if folder := os.getenv("TL_SHOTS"):
                    page.wait_for_timeout(250)
                    page.screenshot(path=f"{folder}/real-move-{name}-{kind}.png")

            def pick_all() -> None:
                panel.locator("#list-rows input[type=checkbox]").first.check()
                panel.locator("#select-every").click()
                panel.locator("#transfer-selection").click()

            pick_all()
            dialog = panel.locator("dialog")
            expect(dialog).to_contain_text("Passer au client TorrentLinker")
            expect(dialog).to_contain_text("Port 54873")
            assert dialog.evaluate("d => d.scrollWidth <= d.clientWidth")
            shot("ask")
            # Today's copy to another client is still there.
            panel.locator("#move-copy").click()
            expect(dialog).to_have_class("transfer-dialog")
            page.keyboard.press("Escape")
            panel.locator("#transfer-selection").click()
            panel.locator("#move-start").click()
            expect(dialog).to_contain_text("0 / 5")
            shot("running")
            panel.locator("#move-pause").click()
            expect(dialog).to_contain_text("Suspendu")
            shot("paused")
            panel.locator("#move-continue").click()
            panel.locator("#move-cancel").click()
            expect(panel.locator("#move-status")).to_contain_text("Passage")
            shot("status")
            gate.set()
            expect(panel.locator("#move-status")).to_contain_text("terminé", timeout=20000)
            panel.locator("#move-status").click()
            expect(dialog).to_contain_text("4 torrents passés")
            expect(dialog).to_contain_text("Film 1")
            expect(dialog).to_contain_text("un morceau du fichier ne correspond pas")
            expect(dialog).to_contain_text("toujours dans qBittorrent")
            shot("done")
            panel.locator("#move-cancel").click()
            expect(panel.locator("#move-status")).to_have_count(0)
            expect(panel.locator("#list-rows tr[data-row]")).to_have_count(1, timeout=15000)
            assert not errors
            browser.close()
    finally:
        gate.set()
        server.should_exit = True
        thread.join(timeout=15)
    assert set(old.by_hash) == {f.hashes[1]} and len(own.by_hash) == 4
