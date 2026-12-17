"""The Web Médias loads posters as plain lazy images of the right size, and keeps them."""

import asyncio
import os
import re
import socket
import threading
import time

import pytest
from fastapi import FastAPI
from PIL import Image

from tests.shell_support import media_option, shell_navigate
from tests.test_media_api import media_app

pytestmark = pytest.mark.skipif(os.getenv("TL_WEB_BROWSER") != "1", reason="opt-in browser test")


class Requests:
    """Counts what reaches the server, by artwork size."""

    def __init__(self, app):
        self.app, self.sizes = app, []
        self.hold_listing = threading.Event()
        self.hold_listing.set()

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"].endswith("/api/media"):
            while self.hold_listing.is_set():
                await asyncio.sleep(0.02)
        if scope["type"] == "http" and scope["path"].endswith("/artwork"):
            self.sizes.append(scope["query_string"].decode())
        await self.app(scope, receive, send)


@pytest.mark.parametrize("root_path", ["", "/tl"])
def test_posters_are_lazy_sized_images_and_survive_a_reload(tmp_path, root_path):
    import uvicorn
    from playwright.sync_api import expect, sync_playwright

    app, root = media_app(tmp_path, members_enabled=True)
    for title in ("A Journey", "Another Journey", "Last Journey"):
        (root / f"{title}.2024.mp4").write_bytes(b"\0" * 64)
    (root / "Example Show.S01E01.mp4").write_bytes(b"fixture")
    anime = root / "Anime"
    anime.mkdir()
    (anime / "Example Anime.S01E01.mp4").write_bytes(b"fixture")
    Image.new("RGB", (1000, 1500), "#cc5533").save(root / "poster.png")
    counted = Requests(app)
    served = counted
    if root_path:
        served = FastAPI()
        served.mount(root_path, counted)
    media = app.state.agent_service.media
    media.scan("default", threading.Event(), lambda _p: None)
    with media.db:
        media.db.execute(
            "UPDATE media_items SET body=json_set(body, '$.genre', 'Adventure') "
            "WHERE c_kind='video' AND coalesce(c_series,'')=''"
        )
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    server = uvicorn.Server(uvicorn.Config(served, log_level="warning", log_config=None))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    try:
        for _ in range(100):
            if server.started:
                break
            time.sleep(0.02)
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={"width": 1280, "height": 900}, locale="en-US")
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
            page.goto(f"http://127.0.0.1:{listener.getsockname()[1]}{root_path}/")
            page.locator("#login-password").fill("test-password-long")
            page.locator("#login-form button").click()
            shell_navigate(page, "media")
            panel = page.frame_locator("#media-frame")
            feature = panel.locator("#media-feature")
            genre = panel.get_by_role("region", name="Adventure", exact=True)
            expect(genre.locator(".media-row-card")).to_have_count(3)
            expect(feature.locator(".media-feature-poster img")).to_have_js_property(
                "naturalWidth", 342
            )
            with page.expect_response(
                lambda r: (
                    "/api/media/home?" in r.url
                    and "scope=films" in r.url
                    and "include=opening" in r.url
                )
            ):
                panel.locator('[data-media-view="films"]').click()
            expect(panel.locator('[data-media-view="films"]')).to_have_attribute(
                "aria-current", "page"
            )
            expect(genre.locator(".media-row-card")).to_have_count(3)
            first_title = feature.locator("h2").inner_text()
            row_button = genre.get_by_role("button", name=first_title, exact=True)
            row_button.click()
            expect(feature).to_contain_text(first_title)
            counted.hold_listing.clear()
            expect(feature.locator(".media-feature-poster img")).to_have_attribute(
                "src", re.compile("size=hero")
            )
            for selector in (".media-feature-art img", ".media-feature-poster img"):
                image = feature.locator(selector)
                assert "size=hero" in image.get_attribute("src")
                assert image.get_attribute("loading") == "lazy"
                assert image.get_attribute("decoding") == "async"
                expect(image).to_have_js_property("complete", True)
                assert image.evaluate("i => i.naturalWidth") == 780
            row = panel.locator("#media-home-rows img").first
            expect(row).to_have_attribute("src", re.compile("size=grid"))
            expect(row).to_have_js_property("complete", True)
            assert row.evaluate("i => i.naturalWidth") == 342
            # Give this card its own URL so an earlier row cannot satisfy its lazy request.
            row.evaluate("""image => {
                const url = new URL(image.src);
                url.searchParams.set("probe", "distant");
                const card = mediaArt({id: image.dataset.artId, title: "Distant",
                    artwork_url: url.pathname.slice(url.pathname.indexOf("api/")) + url.search});
                card.id = "distant-poster";
                card.style.cssText = "position:fixed;top:30000px;width:100px;height:150px";
                document.body.append(card);
                const missing = mediaArt({title: "No poster"});
                missing.id = "poster-placeholder";
                document.body.append(missing);
            }""")
            distant = panel.locator("#distant-poster")
            expect(panel.locator("#poster-placeholder.missing-art")).to_have_text("No poster")
            expect(distant).not_to_be_in_viewport()
            row.evaluate(
                "() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))"
            )
            assert all("probe=distant" not in query for query in counted.sizes)
            distant.evaluate("card => card.style.top = '20px'")
            expect(distant.locator("img")).to_have_js_property("naturalWidth", 342)
            assert any("probe=distant" in query for query in counted.sizes)
            first = len(counted.sizes)
            assert first >= 2 and any("size=grid" in q for q in counted.sizes)
            assert all("size=" in q and "&v=" in q for q in counted.sizes)
            page.reload()
            shell_navigate(page, "media")
            reloaded = page.frame_locator("#media-frame").locator("#media-feature img").first
            expect(reloaded).to_have_js_property("complete", True)
            assert len(counted.sizes) == first, (
                counted.sizes
            )  # kept by the browser, not fetched again
            assert not [e for e in errors if "401" not in e], errors
            # A signed-in reload on either shelf paints series cards with the full listing held.
            counted.hold_listing.set()
            media_option(page, '[data-media-view="series"]').click()
            for title in ("Example Show", "Example Anime"):
                expect(panel.locator(".media-row-card", has_text=title)).to_have_count(1)
            # The Animés chip narrows the series to the anime.
            panel.locator("#media-chips").get_by_role("button", name="Anime").click()
            expect(panel.locator(".media-row-card").first).to_contain_text("Example Anime")
            expect(panel.locator(".media-row-card", has_text="Example Show")).to_have_count(0)
            page.reload()
            expect(panel.locator(".media-row-card", has_text="Example Show")).to_have_count(1)
            counted.hold_listing.clear()
            browser.close()
    finally:
        counted.hold_listing.clear()
        server.should_exit = True
        thread.join(5)
