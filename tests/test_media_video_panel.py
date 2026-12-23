"""Video browsing through the shared desktop panel and public Media services."""

import os
import re
import subprocess
import sys

from fastapi.testclient import TestClient

from tests.shell_support import media_option, shell_navigate
from tests.test_media_api import login, media_app, scan


def test_desktop_video_browsing_details_and_host_playback(qtbot, tmp_path, request):
    if not os.getenv("TL_VIDEO_PANEL_CHILD"):
        result = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", request.node.nodeid],
            env={
                **os.environ,
                "TL_VIDEO_PANEL_CHILD": "1",
                "XDG_CONFIG_HOME": str(tmp_path / "qt"),
            },
            capture_output=True,
            text=True,
            timeout=90,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        return
    from tests.test_community_interfaces import js, wait_js
    from torrentlinker.gui.media import MediaTab

    app, root = media_app(tmp_path)
    (root / "A Journey.2024.mp4").write_bytes(b"\0" * 64)
    from PIL import Image

    Image.new("RGB", (200, 300), "#cc5533").save(root / "poster.png")
    missing = root / "Missing artwork"
    missing.mkdir()
    (missing / "No.Cover.2025.mp4").write_bytes(b"\0" * 64)
    with TestClient(app) as browser:
        login(browser)
        scan(browser)
        item = next(
            row
            for row in browser.get("/api/media?client_id=default&kind=video").json()["rows"]
            if row["title"] == "A Journey"
        )
        library = app.state.agent_service.media
        session = library.open_session("default", "desktop")
        library.session(
            session["id"],
            session["token"],
            report={
                "current_id": item["id"],
                "queue": [item["id"]],
                "position": 589,
                "duration": 7200,
                "paused": True,
            },
        )
        actions = []
        tab = MediaTab(lambda: app.state.assistant, lambda: "default", lambda: None)
        qtbot.addWidget(tab)
        tab.resize(1280, 720)
        tab.show()
        tab.activate()
        panel = tab.browser
        panel.hostRequested.connect(lambda action, body: actions.append((action, body)))
        wait_js(
            qtbot,
            panel,
            "document.querySelector('#media-feature')?.innerText.includes('A Journey')",
        )
        wait_js(
            qtbot, panel, "document.querySelector('.media-feature-poster img')?.naturalWidth===200"
        )
        # The panel gets the small WebP of its size through the bridge, not the PNG or JPEG.
        assert js(
            qtbot,
            panel,
            "document.querySelector('.media-feature-poster img').src.startsWith('data:image/webp')",
        )
        wait_js(qtbot, panel, "document.querySelector('.media-resume-remove')?.textContent==='×'")
        js(qtbot, panel, "document.querySelector('.media-resume-remove').click()")
        wait_js(qtbot, panel, "document.querySelector('#media-continue').hidden")
        assert library.detail("default", item["id"])["position"] == 0
        assert not any(action == "play" for action, _ in actions)
        assert js(
            qtbot,
            panel,
            "document.querySelector('.media-feature-poster').getBoundingClientRect().right < "
            "document.querySelector('#media-feature h2').getBoundingClientRect().left",
        )
        assert (
            js(
                qtbot,
                panel,
                "document.querySelector('#media-feature').getBoundingClientRect().height",
            )
            == 380
        )
        js(
            qtbot,
            panel,
            "[...document.querySelectorAll('.media-row-card')]"
            ".find(n=>n.getAttribute('aria-label')==='No Cover').click()",
        )
        wait_js(qtbot, panel, "!!document.querySelector('.media-feature-poster.missing-art svg')")
        assert js(
            qtbot,
            panel,
            "document.querySelector('.media-feature-poster svg')"
            ".getBoundingClientRect().height > 0",
        )
        assert (
            js(
                qtbot,
                panel,
                "document.querySelector('#media-feature').getBoundingClientRect().height",
            )
            == 380
        )
        js(
            qtbot,
            panel,
            "[...document.querySelectorAll('.media-row-card')]"
            ".find(n=>n.getAttribute('aria-label')==='A Journey').click()",
        )
        wait_js(
            qtbot, panel, "document.querySelector('#media-feature h2').textContent==='A Journey'"
        )
        js(qtbot, panel, "document.querySelector('.media-seen').click()")
        wait_js(
            qtbot,
            panel,
            "document.querySelector('.media-seen').getAttribute('aria-pressed')==='true'",
        )
        assert (
            js(qtbot, panel, "getComputedStyle(document.querySelector('.media-seen')).color")
            == "rgb(110, 213, 154)"
        )
        assert library.detail("default", item["id"])["watched"]
        js(qtbot, panel, "document.querySelector('.media-seen').click()")
        wait_js(
            qtbot,
            panel,
            "document.querySelector('.media-seen').getAttribute('aria-pressed')==='false'",
        )
        assert (
            js(
                qtbot,
                panel,
                "document.querySelector('#media-feature').getBoundingClientRect().height",
            )
            == 380
        )
        js(
            qtbot,
            panel,
            "[...document.querySelectorAll('#media-feature button')]"
            ".find(b=>b.textContent==='File details').click()",
        )
        wait_js(qtbot, panel, "document.querySelector('#media-details')?.open")
        assert "A Journey" in js(qtbot, panel, "document.querySelector('#media-details').innerText")
        if os.getenv("QT_QPA_PLATFORM") == "wayland":
            qtbot.wait(250)
            panel.grab().save("/tmp/media108-wayland.png")
        js(
            qtbot,
            panel,
            "[...document.querySelectorAll('#media-details button')]"
            ".find(b=>b.textContent==='Mark watched').click()",
        )
        qtbot.waitUntil(
            lambda: browser.get(f"/api/media/items/{item['id']}?client_id=default").json()[
                "watched"
            ]
        )
        # The details are drawn again once the video is marked.
        play = (
            "[...document.querySelectorAll('#media-details button')]"
            ".find(b=>b.textContent==='Play')"
        )
        wait_js(
            qtbot,
            panel,
            f"!!{play} && !document.querySelector('#media-details')"
            ".innerText.includes('Mark watched')",
        )
        js(qtbot, panel, f"{play}.click()")
        qtbot.waitUntil(lambda: any(action == "play" for action, _ in actions))
        assert ("play", {"media_ids": [item["id"]], "index": 0}) in actions
        tab.stop()
        assert browser.get("/api/queue").json() == []


def test_web_video_library_uses_the_shared_panel(tmp_path):
    import socket
    import threading
    import time

    import pytest

    if os.getenv("TL_WEB_BROWSER") != "1":
        pytest.skip("opt-in browser test")
    import uvicorn
    from playwright.sync_api import expect, sync_playwright

    app, root = media_app(tmp_path)
    for name in ("A Journey.2024.mp4", "Show.S01E01.mkv", "Show.S02E01.mkv"):
        (root / name).write_bytes(b"\0" * 64)
    app.state.agent_service.media.scan("default", threading.Event(), lambda _: None)
    library = app.state.agent_service.media
    video = next(
        row
        for row in library.listing("default", kind="video")["rows"]
        if row["title"] == "A Journey"
    )
    session = library.open_session("default", "web")
    library.session(
        session["id"],
        session["token"],
        report={
            "current_id": video["id"],
            "queue": [video["id"]],
            "position": 589,
            "duration": 7200,
            "paused": True,
        },
    )
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    port = listener.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", log_config=None))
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
            page.goto(f"http://127.0.0.1:{port}")
            page.locator("#login-password").fill("test-password-long")
            page.locator("#login-form button").click()
            shell_navigate(page, "media")
            panel = page.frame_locator("#media-frame")
            expect(panel.locator("#media-feature")).to_contain_text("A Journey")
            remove = panel.get_by_role("button", name="Remove from Continue watching", exact=True)
            expect(remove).to_be_visible()
            expect(remove).to_have_text("×")
            panel.locator("#media-continue").screenshot(path="/tmp/media-resume-cross.png")
            remove.click()
            expect(panel.locator("#media-continue")).to_be_hidden()
            assert library.detail("default", video["id"])["position"] == 0
            assert (root / "A Journey.2024.mp4").exists()
            panel.get_by_label("About this selection", exact=True).click()
            panel.get_by_role("button", name="File details", exact=True).click()
            expect(panel.locator("#media-details")).to_be_visible()
            panel.locator("#media-details").get_by_role(
                "button", name="Mark watched", exact=True
            ).click()
            expect(
                panel.locator("#media-details").get_by_role(
                    "button", name="Mark unwatched", exact=True
                )
            ).to_be_visible()
            panel.get_by_role("button", name="Close details", exact=True).click()
            series = panel.locator('[data-media-view="series"]')
            series.click()
            expect(series).to_have_attribute("aria-current", "page")
            shelf = panel.locator('#media-home-rows [data-shelf="recent:"]')
            shelf.get_by_role("button", name="Show", exact=True).click()
            expect(
                panel.get_by_role("button", name=re.compile(r"^Season 2 .* watched$"))
            ).to_be_visible()
            page.frame_locator("#shell-navigation-frame").locator("#theme").select_option("dark")
            panel.locator("body").evaluate("() => window.scrollTo(0,0)")
            page.screenshot(path="/tmp/media108-web-dark.png")
            page.frame_locator("#shell-navigation-frame").locator("#theme").select_option("light")
            page.frame_locator("#shell-navigation-frame").locator("#language").select_option("fr")
            expect(media_option(page, "#media-music-tab")).to_have_text("Musique")
            panel.locator("#media-library-options > summary").click()
            expect(panel.get_by_role("button", name="Lire", exact=True)).to_be_visible()
            expect(
                panel.get_by_role("button", name=re.compile(r"^Saison 2 .* vus$"))
            ).to_be_visible()
            page.screenshot(path="/tmp/media108-web-light-fr.png")
            page.frame_locator("#shell-navigation-frame").locator("#language").select_option("en")
            media_option(page, "#media-music-tab").click()
            expect(page.locator("#media-frame")).to_be_visible()
            expect(panel.locator("#media-results")).to_contain_text("Recently added")
            media_option(page, "#media-video-tab").click()
            expect(page.locator("#media-frame")).to_be_visible()
            expect(panel.locator("#media-home-rows")).to_contain_text("Show")
            # Media navigation uses the same readable size as the shared panels.
            for selector in ("#media-video-tab", '[data-media-view="films"]'):
                assert (
                    panel.locator(selector).evaluate(
                        "node => parseFloat(getComputedStyle(node).fontSize)"
                    )
                    >= 14
                )
            assert not errors, errors
            browser.close()
    finally:
        server.should_exit = True
        thread.join(10)
        listener.close()


def test_a_long_series_shows_its_first_episodes_before_the_next_pages_come(tmp_path):
    # Doctor Who: 802 episodes in pages of 200. Nothing was drawn until every page had come,
    # which took a minute on a busy server.
    import socket
    import threading
    import time

    import pytest

    if os.getenv("TL_WEB_BROWSER") != "1":
        pytest.skip("opt-in browser test")
    import uvicorn
    from playwright.sync_api import expect, sync_playwright

    from torrentlinker.media import MediaLibrary

    app, root = media_app(tmp_path)
    for season in range(1, 9):
        for episode in range(1, 31):
            (root / f"Long.Show.S{season:02}E{episode:02}.mkv").write_bytes(b"\0" * 64)
    library = app.state.agent_service.media
    library.scan("default", threading.Event(), lambda _: None)
    held, detail = threading.Event(), MediaLibrary.detail

    def slow_next_pages(self, *args, episodes_offset=0, **options):
        if episodes_offset:
            held.wait(20)
        return detail(self, *args, episodes_offset=episodes_offset, **options)

    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    port = listener.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", log_config=None))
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
            page.goto(f"http://127.0.0.1:{port}")
            page.locator("#login-password").fill("test-password-long")
            page.locator("#login-form button").click()
            shell_navigate(page, "media")
            panel = page.frame_locator("#media-frame")
            series = panel.locator('[data-media-view="series"]')
            series.click()
            expect(series).to_have_attribute("aria-current", "page")
            MediaLibrary.detail = slow_next_pages  # type: ignore[method-assign]
            panel.locator("#media-home-rows").get_by_role("button", name="Long Show").first.click()
            episodes = panel.locator("#media-episodes")
            # The first page is on screen while the next one is held, and the season list
            # already names all 8 seasons.
            expect(episodes.locator(".media-episode-card").first).to_be_visible()
            episodes.locator(".media-season-current-button").click()
            expect(episodes.get_by_role("option")).to_have_count(8)
            held.set()
            episodes.get_by_role("option", name=re.compile(r"^Season 8 ")).click()
            expect(episodes.locator(".media-episode-card")).to_have_count(30)
            assert not errors, errors
            browser.close()
    finally:
        MediaLibrary.detail = detail  # type: ignore[method-assign]
        held.set()
        server.should_exit = True
        thread.join(10)
        listener.close()
