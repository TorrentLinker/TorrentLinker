"""Read and listen through the Owner's real web library without a Torrent Client."""

import os
import time
import wave
from io import BytesIO
from zipfile import ZipFile

import httpx
import pytest
from mutagen.id3 import TALB, TIT2, TPE1, TRCK
from mutagen.wave import WAVE
from PIL import Image

from tests.shell_support import shell_navigate
from tests.test_app_shell_browser import sign_in
from tests.test_ebooks import make_epub
from tests.test_media_api import login, scan
from tests.test_toast_errors_browser import serve
from torrentlinker.config import Settings
from torrentlinker.domain import ContentKind, LibraryFolder

pytestmark = pytest.mark.skipif(os.getenv("TL_WEB_BROWSER") != "1", reason="opt-in browser test")


@pytest.fixture
def library(tmp_path, request):
    books = tmp_path / "Books"
    audio = tmp_path / "Audiobooks"
    config = tmp_path / "config"
    for folder in (books, audio, config):
        folder.mkdir()
    make_epub(books / "Stories.epub")
    png = BytesIO()
    Image.new("RGB", (20, 32)).save(png, "PNG")
    with ZipFile(books / "Album.cbz", "w") as archive:
        archive.writestr("page.png", png.getvalue())
    for number, name in enumerate(("Départ", "Retour"), 1):
        path = audio / f"{number}.wav"
        with wave.open(str(path), "wb") as track:
            track.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
            track.writeframes(bytes(8000 * 2 * 90))
        tagged = WAVE(path)
        tagged.add_tags()
        for frame in (
            TPE1(text="Camille"),
            TALB(text="Voyage"),
            TIT2(text=name),
            TRCK(text=str(number)),
        ):
            tagged.tags.add(frame)
        tagged.save()
    Settings(
        library_folders=[
            LibraryFolder(books, kind=ContentKind.EBOOK),
            LibraryFolder(audio, kind=ContentKind.AUDIOBOOK),
        ]
    ).save(config / "settings.json")
    server, thread, base = serve(
        tmp_path, roots=(books, audio), members_enabled=getattr(request, "param", False)
    )
    try:
        yield base
    finally:
        server.should_exit = True
        thread.join(5)


def test_open_read_and_resume_a_book_and_view_a_comic(library):
    from playwright.sync_api import expect, sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(locale="en-US")
        sign_in(page, library)
        shell_navigate(page, "reading")
        room = page.locator("#view-reading")
        room.get_by_role("button", name="Stories").click()
        expect(room.get_by_role("heading", name="A quiet library")).to_be_visible()
        expect(room.locator(".reading-page")).to_contain_text("A room full of stories.")
        expect(room.get_by_role("button", name="Previous")).to_be_disabled()
        room.get_by_role("button", name="Next").click()
        expect(room.locator(".reading-page")).to_contain_text("Chapter 2")
        expect(room.get_by_role("button", name="Next")).to_be_disabled()
        page.reload()
        room.get_by_role("button", name="Stories").click()
        expect(room.locator(".reading-page")).to_contain_text("Chapter 2")
        room.get_by_role("button", name="Comics", exact=True).click()
        room.get_by_role("button", name="Album").click()
        image = room.get_by_role("img", name="Page 1")
        expect(image).to_be_visible()
        assert image.evaluate("el => el.decode().then(() => el.naturalWidth)") == 20
        browser.close()


def test_audiobook_playback_and_resume_after_reloading(library):
    from playwright.sync_api import expect, sync_playwright

    with httpx.Client(base_url=library) as api, sync_playwright() as playwright:
        login(api)
        scan(api)
        query = {"kind": "audiobook", "client_id": "default"}
        chapters = api.get("/api/media", params=query).json()["rows"]
        assert {chapter["title"] for chapter in chapters} == {"Départ", "Retour"}
        assert len({chapter["book_id"] for chapter in chapters}) == 1
        browser = playwright.chromium.launch()
        page = browser.new_page(locale="fr-FR")
        sign_in(page, library)
        shell_navigate(page, "reading")
        room = page.locator("#view-reading")
        room.get_by_role("button", name="Livres audio", exact=True).click()
        book = room.get_by_role("article").filter(has_text="Voyage")
        expect(book).to_have_count(1)
        expect(book).to_contain_text("Camille · 2 chapitres")
        book.get_by_role("button", name="Écouter").click()
        player = room.locator("audio")
        expect(player).to_be_visible()
        player.evaluate("audio => audio.play()")
        with page.expect_response(
            lambda r: (
                "/api/media/sessions/" in r.url
                and r.request.post_data_json.get("report", {}).get("position", 0) >= 12
            )
        ):
            player.evaluate("audio => {audio.currentTime = 12; audio.pause()}")
        room.get_by_role("combobox", name="Chapitre").select_option(label="2. Retour")
        expect(player).to_have_attribute("aria-label", "Retour")
        player.evaluate("audio => audio.play()")
        with page.expect_response(
            lambda r: (
                "/api/media/sessions/" in r.url
                and r.request.post_data_json.get("report", {}).get("position", 0) >= 30
            )
        ):
            player.evaluate("audio => {audio.currentTime = 31; audio.pause()}")
        resume = api.get("/api/media", params={**query, "view": "continue", "resume_shelf": True})
        by_title = {chapter["title"]: chapter["position"] for chapter in resume.json()["rows"]}
        assert by_title["Départ"] >= 12 and by_title["Retour"] >= 30
        page.reload()
        room.get_by_role("button", name="Livres audio", exact=True).click()
        room.get_by_role("button", name="Reprendre", exact=True).click()
        book.get_by_role("button", name="Reprendre à", exact=False).click()
        expect(room.get_by_role("combobox", name="Chapitre")).to_have_value("1")
        deadline = time.monotonic() + 5
        while player.evaluate("audio => audio.currentTime") < 30:
            assert time.monotonic() < deadline, "The chapter did not resume at the saved position"
            time.sleep(0.05)
        player.evaluate("audio => audio.play()")
        reports = []
        page.on(
            "response", lambda r: reports.append(r) if "/api/media/sessions/" in r.url else None
        )
        shell_navigate(page, "documentation")
        final = reports[-1]
        assert final.json()["state"]["paused"] is True
        # A report already on the wire when the page closed arrives after its final keepalive.
        old = final.request.post_data_json
        report = {**old["report"], "position": 5, "paused": False}
        report["report_sequence"] -= 1
        replay = api.post(final.url, json={**old, "report": report}).json()["state"]
        assert replay["paused"] is True and replay["position"] >= 30
        browser.close()


def test_remote_controls_reach_the_playing_audiobook_without_confirmation(library):
    from playwright.sync_api import expect, sync_playwright

    with httpx.Client(base_url=library) as remote, sync_playwright() as pw:
        login(remote)
        scan(remote)
        browser = pw.chromium.launch()
        page = browser.new_page(locale="fr-FR")
        sign_in(page, library)
        shell_navigate(page, "reading")
        room = page.locator("#view-reading")
        room.get_by_role("button", name="Livres audio", exact=True).click()
        with page.expect_response(
            lambda r: (
                "/api/media/sessions/" in r.url
                and (r.request.post_data_json or {}).get("report", {}).get("current_id")
            )
        ):
            room.get_by_role("button", name="Écouter").click()
        [player] = remote.get("/api/media/players").json()["players"]
        assert player["title"] == "Départ" and player["has_next"]
        path = "/api/media/players/" + player["id"] + "/command"

        def send(action, **values):
            answer = remote.post(path, json={"action": action, **values})
            assert answer.is_success, answer.text

        output = room.locator("audio")
        send("pause")
        expect(output).to_have_js_property("paused", True, timeout=2500)
        send("seek", position=27)
        expect(output).to_have_js_property("currentTime", 27, timeout=2500)
        send("back")
        expect(output).to_have_js_property("currentTime", 17, timeout=2500)
        send("forward")
        expect(output).to_have_js_property("currentTime", 27, timeout=2500)
        send("volume", volume=0.25)
        expect(output).to_have_js_property("volume", 0.25, timeout=2500)
        send("play")
        expect(output).to_have_js_property("paused", False, timeout=2500)
        send("next")
        expect(room.get_by_role("combobox", name="Chapitre")).to_have_value("1", timeout=2500)
        send("stop")
        expect(room.locator("audio")).to_have_count(0, timeout=2500)
        deadline = time.monotonic() + 2.5
        while remote.get("/api/media/players").json()["players"]:
            assert time.monotonic() < deadline, "The stopped player stayed in the live list"
            time.sleep(0.05)
        browser.close()


@pytest.mark.parametrize("library", [True], indirect=True)
def test_shared_screen_reopens_playing_and_paused_book_in_reading_room(library):
    from playwright.sync_api import expect, sync_playwright

    with httpx.Client(base_url=library) as api, sync_playwright() as pw:
        login(api)
        scan(api)
        browser = pw.chromium.launch(args=["--autoplay-policy=no-user-gesture-required"])
        page = browser.new_page(base_url=library, locale="en-US")
        headers = {"X-TorrentLinker": "1"}
        assert page.request.post(
            "/api/login", headers=headers, data={"password": "test-password-long", "screen": "Den"}
        ).ok
        assert page.request.post("/api/screen/choose", headers=headers, data={"viewer": ""}).ok
        page.goto("/#/reading")
        room = page.locator("#view-reading")
        room.get_by_role("button", name="Audiobooks", exact=True).click()
        room.get_by_role("button", name="Listen").click()
        room.get_by_role("combobox", name="Chapter").select_option("1")
        player = room.get_by_label("Retour", exact=True)
        expect(player).to_have_js_property("paused", False)
        for paused in (False, True):

            def saved(response, paused=paused):
                if "/api/media/sessions/" not in response.url or response.request.method != "POST":
                    return False
                report = (response.request.post_data_json or {}).get("report") or {}
                return (
                    response.ok
                    and report.get("paused") is paused
                    and report.get("position", 0) >= 24
                )

            with page.expect_response(saved, timeout=5000):
                if paused:
                    player.evaluate("audio => audio.pause()")
                else:
                    player.evaluate("audio => { audio.currentTime = 24; }")
            before = player.evaluate("audio => audio.currentTime")
            page.reload()
            expect(room).to_be_visible()
            expect(room.get_by_role("combobox", name="Chapter")).to_have_value("1")
            expect(player).to_have_js_property("paused", paused)
            after = player.evaluate("""audio => audio.readyState ? audio.currentTime : new Promise(
                resolve => audio.addEventListener('loadedmetadata',
                  () => resolve(audio.currentTime), {once:true}))""")
            assert abs(after - before) <= 5
        browser.close()
