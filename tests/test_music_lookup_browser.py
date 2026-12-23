"""The music lookup on the Web: turn it on, choose an album, see its missing tracks (#46)."""

import os
import re
import socket
import threading
import time

import pytest

from tests.shell_support import shell_navigate
from tests.test_media_api import media_app
from tests.test_music_lookup import LONDON, TITLES, Brainz, edition, no_picture, write_album

pytestmark = pytest.mark.skipif(os.getenv("TL_WEB_BROWSER") != "1", reason="opt-in browser test")


class Named(Brainz):
    """Every search finds an album of the title asked for; "Odd" has two."""

    def groups(self, album, artist=""):
        return [{"id": album}]

    def editions(self, group):
        first = edition(TITLES[:3] if group["id"] == "Odd" else TITLES, title=group["id"])
        longer = edition(TITLES[:4], id=LONDON.replace("1", "3"), title="Odd, longer")
        return [first, longer] if group["id"] == "Odd" else [first]


def test_the_owner_turns_the_lookup_on_checks_an_album_and_sees_what_is_missing(tmp_path):
    import uvicorn
    from playwright.sync_api import expect, sync_playwright

    app, root = media_app(tmp_path)
    (root / "track.flac").unlink()
    write_album(root, titles=[*TITLES[:3], *TITLES[4:]], numbers=[1, 2, 3, 5, 6])
    write_album(root, "Odd", ["Rain of Tins", "2nd Street", "Glas Harbor"], album="Odd")
    app.state.agent_service.media.scan("default", threading.Event(), lambda _p: None)
    lookup = app.state.music
    lookup.musicbrainz, lookup.fetch = Named, no_picture
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", log_config=None))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    try:
        while not server.started:
            time.sleep(0.02)
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={"width": 1280, "height": 900}, locale="en-US")
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            # Without Members, Médias must not ask for their requests ("Not found.").
            page.on("request", lambda r: "/api/requests" in r.url and errors.append(r.url))
            page.goto(f"http://127.0.0.1:{listener.getsockname()[1]}/")
            page.fill("input[type=password]", "test-password-long")
            page.keyboard.press("Enter")
            media = page.frame_locator("iframe[src*='media/view.html']")
            settings = page.frame_locator("iframe[src*='settings/view.html']")
            checks = media.locator('[data-media-music-view="check"]')

            shell_navigate(page, "setup")
            settings.get_by_role("tab", name="Music", exact=True).click()
            settings.locator("#music-on").check()
            settings.get_by_role("button", name="Save", exact=True).click()
            expect(settings.locator(".music-counts")).to_be_visible()
            while lookup.pending():
                assert lookup.step() == 0
            settings.locator(".music-open").click()

            expect(media.locator(".music-candidate")).to_have_count(2)
            expect(media.locator(".music-why")).to_have_text("Titles spelled differently")
            expect(checks).to_have_text("To check 1")
            media.get_by_role("button", name="This is the album").click()
            expect(media.locator(".music-end")).to_have_text("Every album is checked.")
            media.locator('[data-media-music-view="albums"]').click()
            expect(checks).to_be_hidden()

            expect(media.locator(".music-partial")).to_have_text(["5 of 6 tracks"])
            media.get_by_role("button", name="Incomplete 1").click()
            expect(media.locator(".media-music-card")).to_have_count(1)
            media.locator(".media-music-card .media-poster-button").click()
            expect(media.locator("#media-details li.missing")).to_contain_text("Night Ferry")
            media.get_by_role("button", name="Search for the album").click()
            query = page.frame_locator("iframe[src*='search/view.html']").locator("#search-query")
            expect(query).to_have_value("The Tides Harbour Songs")

            shell_navigate(page, "media")
            media.locator(".media-music-card .media-poster-button").click()
            media.get_by_role("button", name=re.compile("Other edition")).click()
            expect(media.locator(".music-why")).to_have_text("Edition to choose")
            assert errors == []
            browser.close()
    finally:
        server.should_exit = True
        thread.join(5)
