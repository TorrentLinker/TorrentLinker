"""#237: ?mode=center opens Médias in Media Center at load, with no click (for a shared screen)."""

import os
import re
import socket
import threading
import time

import pytest

pytestmark = pytest.mark.skipif(os.getenv("TL_WEB_BROWSER") != "1", reason="opt-in browser test")


def test_the_url_opens_media_center_with_or_without_a_session(tmp_path):
    import uvicorn
    from playwright.sync_api import expect, sync_playwright

    from torrentlinker.config import Settings
    from torrentlinker.domain import LibraryFolder
    from torrentlinker.web.app import create_app

    root = tmp_path / "media"
    (root / "Film").mkdir(parents=True)
    (root / "Film" / "Film.2023.mp4").write_bytes(b"not a real video")
    config = tmp_path / "config"
    config.mkdir()
    settings = Settings(language="en")
    settings.library_folders = [LibraryFolder(root)]
    settings.save(config / "settings.json")
    app = create_app(
        config, password="test-password-long", roots=(root,), monitor_verifications=False
    )
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", log_config=None))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{listener.getsockname()[1]}/"
    try:
        for _ in range(100):
            if server.started:
                break
            time.sleep(0.02)
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            context = browser.new_context(viewport={"width": 1280, "height": 900}, locale="en-US")
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            centered = "document.body.classList.contains('media-center-mode')"

            # Signed out: the login screen first, then Media Center, with nothing clicked on Médias.
            page.goto(base + "?mode=center")
            expect(page.locator("#login-screen")).to_be_visible()
            assert not page.evaluate(centered)
            page.get_by_label("Server password").fill("test-password-long")
            page.locator("#login-form button.primary").click()
            page.wait_for_function(f"() => {centered}")
            expect(page.locator("#app-sidebar")).to_be_hidden()
            expect(page.locator("#media-frame")).to_be_visible()
            assert page.url.endswith("#/media") or "#/media/" in page.url
            # The login click may grant native fullscreen. Escape leaves either layout.
            page.keyboard.press("Escape")
            page.wait_for_function(f"() => !{centered}")
            expect(page.locator("#app-sidebar")).to_be_visible()
            # The parameter chooses the starting state only: no saved preference.
            assert not page.evaluate("Object.keys(localStorage).some(k => /center/i.test(k))")

            # A fresh tab shares the session but has received no user gesture.
            page = context.new_page()
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.add_init_script("""
                document.addEventListener('fullscreenerror', () => {
                    console.info('Media Center fullscreen refused');
                }, {once: true});
            """)
            with page.expect_console_message(lambda m: m.text == "Media Center fullscreen refused"):
                page.goto(base + "?mode=center")
            assert page.evaluate("document.fullscreenElement === null")
            assert page.evaluate(centered)
            expect(page.locator("#app-sidebar")).to_be_hidden()

            # An unrelated native fullscreen change does not own this layout.
            page.evaluate("document.dispatchEvent(new Event('fullscreenchange'))")
            assert page.evaluate(centered)
            center = page.frame_locator("#media-frame").locator("#media-center-mode")
            expect(center).to_have_attribute("aria-label", "Return to TorrentLinker")
            expect(center).to_have_attribute("title", "Return to TorrentLinker")
            expect(center).to_have_attribute("aria-pressed", "true")
            center.click()
            expect(page.locator("#app-sidebar")).to_be_visible()

            # A direct click requests native fullscreen and restores the layout on native exit.
            center.click()
            page.wait_for_function("() => document.fullscreenElement === document.documentElement")
            expect(page.locator("#app-sidebar")).to_be_hidden()
            page.evaluate("document.exitFullscreen()")
            expect(page.locator("#app-sidebar")).to_be_visible()
            expect(center).to_have_attribute("title", "Media Center mode")
            expect(center).to_have_attribute("aria-label", "Media Center mode")
            expect(center).to_have_attribute("aria-pressed", "false")
            assert not page.evaluate(centered)

            # Leaving the media view exits the mode.
            page.reload()
            page.wait_for_function(f"() => {centered}")
            page.evaluate("navigate('torrents')")
            page.wait_for_function(f"() => !{centered}")

            # Without the parameter nothing changes.
            page.goto(base)
            expect(page.locator("#app-sidebar")).to_be_visible()
            assert not page.evaluate(centered)
            assert not errors
            browser.close()
    finally:
        server.should_exit = True
        thread.join(5)


def test_center_remote_plays_a_poster_and_controls_video_without_a_pointer(tmp_path):
    import shutil
    import subprocess

    from playwright.sync_api import expect, sync_playwright

    from tests.test_media_tracker_browser import serve

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("ffmpeg is required for real player navigation")

    def seed(library):
        root = tmp_path / "media"
        film = root / "Oppenheimer/Oppenheimer.2023.mp4"
        subprocess.run(
            [
                ffmpeg,
                "-y",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                "color=s=128x72:r=5",
                "-t",
                "60",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                str(film),
            ],
            check=True,
        )
        for name in ("Other.2024.mp4", "Third.2025.mp4", "Fourth.2026.mp4"):
            shutil.copyfile(film, root / name)
        for video_path in root.rglob("*.mp4"):
            video_path.with_suffix(".en.srt").write_text(
                "1\n00:00:00,000 --> 00:00:20,000\nEnglish subtitles\n"
            )
        library.scan("default", threading.Event(), lambda _: None)

    server, thread, base = serve(tmp_path, "en", seed)
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={"width": 1280, "height": 800}, locale="en-US")
            page.add_init_script("""
                window.padButtons = Array.from({length: 17}, () => ({pressed: false}));
                Object.defineProperty(navigator, 'getGamepads', {value: () => [
                    {connected: true, mapping: 'standard', buttons: padButtons}
                ]});
            """)
            page.goto(base + "?mode=center")
            page.locator("#login-password").fill("test-password-long")
            page.locator("#login-form button.primary").click()
            panel = page.frame_locator("#media-frame")
            cards = panel.locator(".media-row-track").first.locator(".media-row-card")
            expect(cards.nth(2)).to_be_visible(timeout=15000)
            home = panel.locator('.media-browse-nav [data-media-view="recent"]')
            expect(home).to_be_focused()
            page.keyboard.press("ArrowRight")
            expect(panel.locator('.media-browse-nav [data-media-view="films"]')).to_be_focused()
            for _ in range(12):
                if cards.first.evaluate("card => card.parentNode.contains(document.activeElement)"):
                    break
                page.keyboard.press("ArrowDown")
            for _ in range(cards.count()):
                if cards.first.evaluate("card => card === document.activeElement"):
                    break
                page.keyboard.press("ArrowLeft")
            expect(cards.first).to_be_focused()
            frame = (
                page.frame(name="media-frame")
                or page.locator("#media-frame").element_handle().content_frame()
            )

            def gamepad(index, pressed):
                frame.evaluate(
                    """async ([index, pressed]) => {
                        padButtons[index].pressed = pressed;
                        const nextFrame = () => new Promise(requestAnimationFrame);
                        await nextFrame();
                        await nextFrame();
                    }""",
                    [index, pressed],
                )

            cards.nth(2).evaluate("""card => {
                const release = () => { padButtons[15].pressed = false; };
                card.addEventListener('focus', release, {once: true});
            }""")
            gamepad(15, True)
            expect(cards.nth(1)).to_be_focused()
            expect(cards.nth(2)).to_be_focused()  # A held D-pad repeats.
            gamepad(15, False)
            gamepad(0, True)
            gamepad(0, False)
            video = page.locator("#media-video")
            page.wait_for_function("() => document.querySelector('#media-video').currentTime > 0")
            gamepad(9, True)
            gamepad(9, False)
            expect(panel.locator("#watch-toggle")).to_have_attribute("aria-label", "Play")
            position = video.evaluate("node => node.currentTime")
            page.keyboard.press("ArrowRight")
            page.wait_for_function(
                "p => document.querySelector('#media-video').currentTime >= p + 9", arg=position
            )
            volume = video.evaluate("node => node.volume")
            page.keyboard.press("ArrowDown")
            page.wait_for_function(
                "v => document.querySelector('#media-video').volume < v", arg=volume
            )
            page.keyboard.press("t")
            tracks = panel.locator("#media-watch-tracks")
            expect(tracks).to_be_visible()
            caption = tracks.locator('[data-track-control="subtitle:subtitle:0"]')
            expect(caption).to_be_visible()
            page.keyboard.press("ArrowDown")
            for _ in range(4):
                if caption.evaluate("node => node === document.activeElement"):
                    break
                page.keyboard.press("ArrowRight")
            expect(caption).to_be_focused()
            page.keyboard.press("Enter")
            expect(caption).to_have_attribute("aria-pressed", "true")
            gamepad(1, True)
            gamepad(1, False)
            expect(panel.locator("#media-watch-tracks")).to_be_hidden()
            page.keyboard.press("Escape")
            expect(panel.locator("#media-watch-slot")).to_be_hidden()
            expect(page.locator("body")).to_have_class(re.compile("media-center-mode"))
            browser.close()
    finally:
        server.should_exit = True
        thread.join(5)


def _center_library(tmp_path):
    import shutil
    import subprocess

    from tests.test_media_tracker_browser import serve

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("ffmpeg is required for real player navigation")

    def seed(library):
        root = tmp_path / "media"
        film = root / "Oppenheimer/Oppenheimer.2023.mp4"
        subprocess.run(
            [ffmpeg, "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=s=128x72:r=5"]
            + ["-t", "30", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(film)],
            check=True,
        )
        for name in ("Other.2024.mp4", "Third.2025.mp4", "Fourth.2026.mp4"):
            shutil.copyfile(film, root / name)
        library.scan("default", threading.Event(), lambda _: None)

    return serve(tmp_path, "en", seed)


def test_center_remote_keeps_its_column_between_rows_and_enter_plays_the_banner(tmp_path):
    from playwright.sync_api import expect, sync_playwright

    server, thread, base = _center_library(tmp_path)
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={"width": 1280, "height": 800}, locale="en-US")
            page.goto(base + "?mode=center")
            page.locator("#login-password").fill("test-password-long")
            page.locator("#login-form button.primary").click()
            panel = page.frame_locator("#media-frame")
            shelves = panel.locator(".media-home-row")
            expect(shelves.first.locator(".media-row-card").nth(2)).to_be_visible(timeout=15000)
            page.wait_for_timeout(3000)  # Later shelves arrive after the first one.
            assert shelves.count() >= 2, shelves.count()
            expect(shelves.nth(1).locator(".media-row-card").nth(2)).to_be_visible()
            card = shelves.first.locator(".media-row-card").nth(2)
            card.focus()
            card.evaluate("node => node.dataset.remoteFocus = ''")
            page.keyboard.press("ArrowDown")
            expect(shelves.nth(1).locator(".media-row-card").nth(2)).to_be_focused()
            page.keyboard.press("ArrowUp")
            expect(card).to_be_focused()
            # From the menu, Down reaches the title banner and Enter on it plays.
            home = panel.locator('.media-browse-nav [data-media-view="recent"]')
            home.focus()
            page.keyboard.press("ArrowDown")
            assert panel.locator("#media-feature").evaluate(
                "node => node.contains(document.activeElement)"
            )
            page.keyboard.press("Enter")
            page.wait_for_function("() => document.querySelector('#media-video').currentTime > 0")
            browser.close()
    finally:
        server.should_exit = True
        thread.join(5)
