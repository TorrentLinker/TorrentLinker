"""The missing albums of a followed artist, in RSS › Follows of an actual browser (#46)."""

import os
import re
import socket
import threading

import pytest

from tests.shell_support import shell_navigate, wait_for_server
from tests.test_follows import world  # noqa: F401
from tests.test_follows_music import ARTIST, discography, follow_music, listed, songs  # noqa: F401

pytestmark = pytest.mark.skipif(os.getenv("TL_WEB_BROWSER") != "1", reason="opt-in browser test")


@pytest.mark.parametrize("phone", [False, True], ids=["desktop", "phone"])
def test_the_owner_follows_the_albums_the_library_lacks(discography, phone):  # noqa: F811
    import uvicorn
    from playwright.sync_api import expect, sync_playwright

    world = discography  # noqa: F811
    follow_music(world, artist_mbid=ARTIST)
    world.follows.tick()
    name = "Daft.Punk.Human.After.All.2005.FLAC-GRP"
    world.music.add(name, group="", artist=None, album="Human After All", artistKey="")
    world.service.media.browse.refresh_albums()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        server = uvicorn.Server(
            uvicorn.Config(world.browser.app, lifespan="off", log_level="warning")
        )
        worker = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        worker.start()
        try:
            wait_for_server(server, worker)
            base = f"http://127.0.0.1:{sock.getsockname()[1]}/"
            with sync_playwright() as pw:
                browser = pw.chromium.launch()
                size = {"width": 390, "height": 844} if phone else {"width": 1280, "height": 900}
                page = browser.new_context(
                    viewport=size, has_touch=phone, is_mobile=phone, locale="en-US"
                ).new_page()
                page.set_default_timeout(8000)
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(base)
                page.locator("#login-password").fill("test-password-long")
                page.locator("#login-form button.primary").click()
                shell_navigate(page, "feeds")
                feeds = page.frame_locator("#feeds-frame")
                feeds.get_by_role("tab", name="Follows").click()
                feeds.get_by_role("button", name="3 missing albums").click()
                dialog = feeds.locator("dialog.follow-albums")
                expect(dialog.locator(".follow-sub")).to_have_text(
                    "Daft Punk · 0 in the library, 3 missing"
                )
                rows = dialog.locator(".follow-album")
                expect(rows).to_have_count(4)
                human = rows.filter(has_text="Human After All")
                expect(human).to_contain_text("c411 · FLAC · ")
                expect(rows.filter(has_text="Homework")).to_contain_text("Not on the Indexers yet")
                expect(rows.filter(has_text="Next Year")).to_contain_text("Followed")
                human.get_by_role("button").click()
                expect(human.get_by_role("button")).to_have_text("Followed")
                if shots := os.getenv("TL_WEB_SCREENSHOTS"):
                    page.screenshot(path=f"{shots}/missing-{'phone' if phone else 'desktop'}.png")
                dialog.get_by_role("button", name="Follow all 2").click()
                expect(dialog.locator(".follow-sub")).to_contain_text("0 missing")
                wide = "node => node.scrollWidth - node.clientWidth"
                assert dialog.evaluate(wide) <= 1
                dialog.get_by_role("button", name="Close").click()
                expect(feeds.get_by_text(name)).to_be_visible()
                expect(feeds.get_by_role("button", name=re.compile("missing album"))).to_have_count(
                    0
                )
                assert [t["release"]["name"] for t in listed(world)["targets"]] == [name]
                assert errors == []
                browser.close()
        finally:
            server.should_exit = True
            worker.join(5)
