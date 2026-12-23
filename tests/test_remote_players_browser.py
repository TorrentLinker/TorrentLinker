"""A phone controls a different browser's audio through the approved player cards (#295)."""

import os
import re

import httpx
import pytest

from tests.shell_support import media_option, shell_navigate
from tests.test_app_shell_browser import sign_in
from tests.test_media_api import login, scan
from tests.test_reading_room_browser import library  # noqa: F401

pytestmark = pytest.mark.skipif(os.getenv("TL_WEB_BROWSER") != "1", reason="opt-in browser test")


def test_a_phone_controls_another_browsers_player(library):  # noqa: F811
    from playwright.sync_api import expect, sync_playwright

    with httpx.Client(base_url=library) as api, sync_playwright() as pw:
        login(api)
        scan(api)
        browser = pw.chromium.launch()
        tv = browser.new_page(locale="fr-FR")
        phone = browser.new_page(locale="fr-FR", viewport={"width": 390, "height": 844})
        sign_in(tv, library)
        shell_navigate(tv, "reading")
        tv.get_by_role("button", name="Livres audio", exact=True).click()
        tv.get_by_role("button", name="Écouter").click()
        output = tv.locator("#view-reading audio")
        expect(output).to_have_js_property("paused", False)
        sign_in(phone, library)
        shell_navigate(phone, "media")
        media_option(phone, "#media-live-players").click(timeout=5000)
        dialog = phone.get_by_role("dialog", name="Lecteurs actifs")
        expect(dialog).to_be_visible()
        card = dialog.get_by_role("article")
        expect(card).to_have_count(1)
        expect(card).to_contain_text("Départ")
        expect(card).to_contain_text("En lecture")
        assert dialog.evaluate("node => node.scrollWidth <= node.clientWidth")
        card.get_by_role("button", name="Pause", exact=True).click()
        expect(output).to_have_js_property("paused", True, timeout=2500)
        expect(card).to_contain_text("En pause")
        volume = card.get_by_role("slider", name="Volume")
        volume.focus()
        volume.press("Home")
        expect(output).to_have_js_property("volume", 0, timeout=2500)
        expect(volume).to_be_focused()
        output.evaluate("node => { node.volume = .65; }")
        expect(volume).to_have_value("65", timeout=4000)
        expect(volume).to_be_focused()
        card.get_by_role("button", name="Suivant").click()
        expect(tv.get_by_role("combobox", name="Chapitre")).to_have_value("1", timeout=2500)
        expect(card).to_contain_text("Retour")
        card.get_by_role("button", name="Arrêter").click()
        expect(tv.locator("#view-reading audio")).to_have_count(0, timeout=2500)
        expect(dialog.get_by_text("Aucun lecteur actif.")).to_be_visible()
        dialog.get_by_role("button", name="Fermer").click()
        expect(dialog).to_have_count(0)
        browser.close()


def test_a_member_controls_a_named_shared_screen_from_my_account(tmp_path):
    import socket
    import threading
    import wave

    import uvicorn
    from mutagen.id3 import TALB, TIT2, TPE1
    from mutagen.wave import WAVE
    from playwright.sync_api import expect, sync_playwright

    from tests.shell_support import wait_for_server
    from tests.test_media_api import media_app
    from tests.test_members_signin import PASSWORD, member
    from torrentlinker.accounts import Permission

    app, root = media_app(tmp_path, members_enabled=True)
    track = root / "Evening.wav"
    with wave.open(str(track), "wb") as stream:
        stream.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        stream.writeframes(bytes(8000 * 2 * 65))
    tags = WAVE(track)
    tags.add_tags()
    for tag in [TALB(text="Night music"), TIT2(text="Evening"), TPE1(text="Jo")]:
        tags.tags.add(tag)
    tags.save()
    owner = member(app, "lea", Permission.MUSIC)
    app.state.accounts.add_viewer(owner, "Jo", {Permission.MUSIC}, None)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        base = f"http://127.0.0.1:{sock.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        worker = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        worker.start()
        try:
            wait_for_server(server, worker)
            with httpx.Client(base_url=base) as api, sync_playwright() as pw:
                login(api)
                scan(api)
                browser = pw.chromium.launch()
                tv, phone = (browser.new_page(locale="en-US") for _ in range(2))
                for device in (tv, phone):
                    device.goto(base)
                    device.get_by_label("Sign-in name").fill("lea")
                    device.get_by_label("Password", exact=True).fill(PASSWORD)
                    if device is tv:
                        device.get_by_label("This screen is shared").check()
                        device.get_by_label("Name of this screen").fill("Kitchen TV")
                    device.locator("#login-form button.primary").click()
                picker = tv.locator("#who-screen")
                picker.get_by_role("button", name="Jo", exact=True).click()
                picker.get_by_role("button", name="Open Media").click()
                media_option(tv, "#media-music-tab").click()
                panel = tv.frame_locator("#media-frame")
                expect(panel.locator("#media-live-players")).to_be_hidden()
                panel.locator('[data-media-music-view="albums"]').click()
                panel.locator(".mu-grid").get_by_role("button", name="Play Night music").click()
                audio = tv.locator("#media-audio")
                expect(audio).to_have_js_property("paused", False)
                shell_navigate(phone, "setup")
                settings = phone.frame_locator("#settings-frame")
                settings.get_by_role("button", name="My account", exact=True).click()
                settings.get_by_role("button", name="Active players", exact=True).click()
                card = phone.get_by_role("article").filter(has_text="Kitchen TV")
                expect(card).to_contain_text("Jo")
                expect(card).to_contain_text("Evening")
                card.get_by_role("button", name="Pause", exact=True).click()
                expect(audio).to_have_js_property("paused", True, timeout=2500)
                card.get_by_role("button", name="Stop", exact=True).click()
                expect(audio).not_to_have_attribute("src", re.compile(".+"), timeout=2500)
                expect(phone.get_by_text("No active players.")).to_be_visible()
                browser.close()
        finally:
            server.should_exit = True
            worker.join(5)


def test_a_shared_screen_returns_to_media_after_an_audiobook(tmp_path):
    import shutil
    import wave

    from playwright.sync_api import expect, sync_playwright

    from tests.test_toast_errors_browser import serve
    from torrentlinker.config import Settings
    from torrentlinker.domain import ContentKind, LibraryFolder

    music, books = tmp_path / "Music", tmp_path / "Audiobooks"
    music.mkdir()
    books.mkdir()
    song = music / "Evening.wav"
    with wave.open(str(song), "wb") as stream:
        stream.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        stream.writeframes(bytes(8000 * 2 * 90))
    shutil.copyfile(song, books / "Story.wav")
    config = tmp_path / "config"
    config.mkdir()
    Settings(
        library_folders=[LibraryFolder(music), LibraryFolder(books, kind=ContentKind.AUDIOBOOK)]
    ).save(config / "settings.json")
    server, thread, base = serve(tmp_path, roots=(music, books), members_enabled=True)
    try:
        with httpx.Client(base_url=base) as api, sync_playwright() as pw:
            login(api)
            scan(api)
            assert api.post(
                "/api/account/pin", json={"pin": "1357", "password": "test-password-long"}
            ).is_success
            browser = pw.chromium.launch(args=["--autoplay-policy=no-user-gesture-required"])
            page = browser.new_page(base_url=base, locale="en-US")
            headers = {"X-TorrentLinker": "1"}
            assert page.request.post(
                "/api/login",
                headers=headers,
                data={"password": "test-password-long", "screen": "TV"},
            ).ok
            assert page.request.post(
                "/api/screen/choose", headers=headers, data={"viewer": "", "pin": "1357"}
            ).ok
            page.goto("/#/media")
            media_option(page, "#media-music-tab").click()
            panel = page.frame_locator("#media-frame")
            panel.locator('[data-media-music-view="albums"]').click()
            start = panel.locator(".mu-grid .mu-play")
            start.click()
            normal = page.locator("#media-audio")
            expect(normal).to_have_js_property("paused", False)
            denied = []
            page.on(
                "response",
                lambda r: (
                    denied.append(r.status)
                    if "/api/media/sessions/" in r.url and r.status >= 400
                    else None
                ),
            )
            shell_navigate(page, "reading")
            page.get_by_role("button", name="Audiobooks", exact=True).click()
            page.get_by_role("button", name="Listen").click()
            expect(page.locator("#view-reading audio")).to_have_js_property("paused", False)
            shell_navigate(page, "media")
            start.click()
            expect(normal).to_have_js_property("paused", False)
            with page.expect_response(
                lambda r: "/api/media/sessions/" in r.url and r.request.method == "POST",
                timeout=3500,
            ) as heartbeat:
                pass
            assert heartbeat.value.ok and not denied
            [remote] = api.get("/api/media/players").json()["players"]
            assert remote["screen"] == "TV" and remote["title"] == "Evening"
            browser.close()
    finally:
        server.should_exit = True
        thread.join(5)
