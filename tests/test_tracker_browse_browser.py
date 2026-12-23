"""« Sur le tracker » in an actual browser: films, series and albums, on a desktop and a phone."""

import os
import socket
import threading
import time

import pytest

from tests.browse_support import seed
from tests.test_web_plan_execution import prepared
from torrentlinker.web.app import create_app

pytestmark = pytest.mark.skipif(os.getenv("TL_WEB_BROWSER") != "1", reason="opt-in browser test")


@pytest.mark.parametrize("phone", [False, True], ids=["desktop", "phone"])
def test_the_owner_browses_films_series_and_albums_on_one_page(tmp_path, phone, monkeypatch):
    import uvicorn
    from playwright.sync_api import expect, sync_playwright

    config, setup, _, _ = prepared(tmp_path)
    app = create_app(
        config, password="test-password-long", service_override=setup, monitor_verifications=False
    )
    media = seed(app)
    sent = []
    monkeypatch.setattr(media, "tracker_download", lambda *a: sent.append(a[2]) or {"ok": True})
    monkeypatch.setattr("torrentlinker.web.tracker_browse.start_films_index", lambda *a: None)
    monkeypatch.setattr("torrentlinker.web.tracker_browse.start_series_index", lambda *a: None)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        worker = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        worker.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(0.02)
            base = f"http://127.0.0.1:{listener.getsockname()[1]}/"
            with sync_playwright() as pw:
                browser = pw.chromium.launch()
                size = {"width": 390, "height": 844} if phone else {"width": 1280, "height": 900}
                page = browser.new_context(
                    viewport=size, has_touch=phone, is_mobile=phone, locale="en-US"
                ).new_page()
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(base)
                page.locator("#login-password").fill("test-password-long")
                page.locator("#login-form button.primary").click()
                page.goto(base + "#/media/video")
                frame = page.frame_locator("#media-frame")
                frame.locator('[data-media-view="tracker"]').click(timeout=15000)
                inside = page.query_selector("#media-frame").content_frame()
                body, tabs = frame.locator(".ex-body"), frame.locator(".ex-tabs button")

                def fits():
                    wide = "document.documentElement.scrollWidth - innerWidth"
                    assert inside.evaluate(wide) <= 1

                def cards(title):
                    row = frame.locator(f'section[aria-label="{title}"] .mu-card strong')
                    expect(row.first).to_be_visible(timeout=15000)
                    return row.all_text_contents()

                assert cards("New films") == ["Alien", "Dune"]
                assert cards("New series and episodes") == ["Dune : Prophecy"]
                assert cards("Music by your artists") == ["Hebron Gate"]
                fits()

                # One search over the titles and the people.
                frame.locator(".ex-find").fill("dune")
                expect(frame.locator('section[aria-label="Films · 1"]')).to_be_visible()
                expect(frame.locator('section[aria-label="Series · 1"]')).to_be_visible()
                frame.locator(".ex-find").fill("chalamet")
                body.get_by_role("button", name="Timothée Chalamet · 1").click()
                expect(body.get_by_role("heading", name="Timothée Chalamet")).to_be_visible()
                expect(body.locator(".mu-card strong")).to_have_text(["Dune"])

                # A film's panel, whose names lead on.
                body.get_by_role("button", name="Dune", exact=True).click()
                feature = frame.locator("#media-feature")
                expect(feature.get_by_role("button", name="Releases (3)")).to_be_visible()
                fits()
                feature.get_by_role("button", name="Denis Villeneuve").click()
                expect(body.get_by_role("heading", name="Denis Villeneuve")).to_be_visible()
                expect(feature).to_be_hidden()

                # The language and the quality of one same release.
                body.get_by_role("button", name="Clear").click()
                body.get_by_label("Quality").select_option("2160p")
                expect(body.locator(".ex-count strong")).to_have_text("1 film")
                body.get_by_label("Language").select_option("fr")
                expect(body.get_by_text("Nothing matches these filters.")).to_be_visible()

                # A series opens its seasons.
                tabs.filter(has_text="Series").click()
                body.get_by_role("button", name="Dune : Prophecy").first.click()
                expect(frame.locator("#media-episodes")).to_contain_text("Season 1")
                fits()

                # An album: each quality, the best first.
                tabs.filter(has_text="Music").click()
                expect(frame.locator("#media-episodes")).to_be_hidden()
                body.get_by_role("button", name="Hebron Gate, Groundation").first.click()
                menu = frame.locator(".mu-menu [role=menuitem]")
                expect(menu).to_have_count(3)
                expect(menu.nth(0)).to_contain_text("Download · FLAC")
                expect(menu.nth(1)).to_contain_text("Download · MP3 320")
                page.keyboard.press("Escape")
                expect(menu).to_have_count(0)
                body.get_by_role("button", name="Hebron Gate, Groundation").first.click()
                menu.nth(0).click()
                expect(frame.get_by_text("Sending Hebron Gate to the client.")).to_be_visible()
                assert sent == ["1" * 40]
                expect(page).to_have_url(base + "#/media/music/tracker")
                fits()

                # The tab chosen again is the page's first look.
                tabs.filter(has_text="Films").click()
                body.locator(".ex-tile", has_text="Horreur").click()
                expect(body.locator(".mu-card strong")).to_have_text(["Alien"])
                frame.locator('[data-media-view="tracker"]').click()
                assert cards("New films") == ["Alien", "Dune"]
                assert not errors, errors
                browser.close()
        finally:
            server.should_exit = True
