"""L16: episode autoplay and TV remote navigation against the isolated release candidate."""

import json
import re
from contextlib import contextmanager
from urllib.parse import urlsplit

import pytest

from tests.shell_support import shell_navigate
from tests.test_release_live import ENV, LIVE

pytest_plugins = ["tests.release_playback"]
pytestmark = pytest.mark.skipif(not LIVE, reason="requires the isolated release sandbox")


@contextmanager
def navigation_page(base_url, *, center=False):
    from playwright.sync_api import sync_playwright

    origin = urlsplit(base_url)

    def same_origin(route):
        url = urlsplit(route.request.url)
        if (url.scheme, url.netloc) == (origin.scheme, origin.netloc):
            route.continue_()
        else:
            route.abort()

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context = browser.new_context(
            base_url=base_url,
            viewport={"width": 1440, "height": 960},
            locale="fr-FR",
            service_workers="block",
        )
        try:
            context.route("**/*", same_origin)
            context.add_init_script("localStorage.setItem('tl-language', 'fr')")
            login = context.request.post(
                "/api/login",
                data={"password": ENV["TL_REL_PASSWORD"]},
                headers={"X-TorrentLinker": "1"},
                max_redirects=0,
            )
            assert login.status == 200
            page = context.new_page()
            streams = {}

            def record_stream(response):
                path = urlsplit(response.url).path
                if match := re.fullmatch(r"/api/media/items/([^/]+)/stream", path):
                    streams[match[1]] = {
                        "path": path,
                        "status": response.status,
                        "content_type": response.headers.get("content-type"),
                        "bytes": int(response.headers.get("content-length", 0)),
                    }

            page.on("response", record_stream)
            page.goto("/?mode=center" if center else "/")
            if not center:
                shell_navigate(page, "media")
            yield page, streams
        finally:
            context.close()
            browser.close()


def decoded_playback(page, item_id, streams):
    """Match the browser's real decoder and advancing clock to the requested media response."""
    video = page.locator("#media-video")
    page.wait_for_function(
        """id => {
            const v = document.querySelector('#media-video');
            return v.dataset.mediaId === id && !v.paused && v.currentTime > 0 && v.videoWidth > 0;
        }""",
        arg=item_id,
    )
    start = video.evaluate("v => v.currentTime")
    page.wait_for_function(
        """([id, start]) => {
            const v = document.querySelector('#media-video');
            return v.dataset.mediaId === id && v.currentTime >= start + 0.25;
        }""",
        arg=[item_id, start],
    )
    sample = video.evaluate("""v => ({
        path: new URL(v.currentSrc).pathname, position: v.currentTime, duration: v.duration,
        width: v.videoWidth, height: v.videoHeight,
        frames: v.getVideoPlaybackQuality().totalVideoFrames
    })""")
    response = streams[item_id]
    assert sample["path"] == response["path"]
    assert sample["frames"] > 0 and sample["height"] > 0
    assert response["status"] in {200, 206} and response["bytes"] > 0
    assert response["content_type"].startswith("video/")
    return {"start": start, **sample, "response": response}


def test_file_details_plays_next_episode(playback):
    from playwright.sync_api import expect

    first, second = (row["id"] for row in playback.episodes)
    with navigation_page(playback.url) as (page, streams):
        panel = page.frame_locator("#media-frame")
        panel.locator(".media-row-card").filter(has_text="Lighthouse Keepers").first.click()
        panel.locator(".media-selection-info > summary").click()
        panel.get_by_role("button", name="Détails du fichier").click()
        episodes = panel.locator("#media-details section").filter(
            has=panel.get_by_role("heading", name="Épisodes", exact=True)
        )
        first_choice = episodes.get_by_role("button", name=re.compile("S01E01", re.I))
        expect(episodes.get_by_role("button", name=re.compile("S01E02", re.I))).to_be_visible()
        page.screenshot(path=playback.proof / "episodes-fiche.png")
        page.locator("#media-video").evaluate("""video => {
            window.episodeEnd = null;
            video.addEventListener('ended', event => {
                window.episodeEnd = {id: video.dataset.mediaId, at: video.currentTime,
                    duration: video.duration, natural: event.isTrusted && video.ended};
            }, {capture: true, once: true});
        }""")
        first_choice.click()
        evidence = {"first": decoded_playback(page, first, streams)}
        evidence["second"] = decoded_playback(page, second, streams)
        ended = page.evaluate("window.episodeEnd")
        assert ended and ended["natural"] and ended["id"] == first
        assert ended["at"] == pytest.approx(ended["duration"], abs=0.1)
        evidence["ended"] = ended
        page.screenshot(path=playback.proof / "episodes-lecture-suivante.png")
        (playback.proof / "episodes.json").write_text(json.dumps(evidence, indent=2) + "\n")


def test_dpad_starts_film_without_pointer(playback):
    from playwright.sync_api import expect

    with navigation_page(playback.url, center=True) as (page, streams):
        panel = page.frame_locator("#media-frame")
        home = panel.locator('.media-browse-nav [data-media-view="recent"]')
        expect(home).to_have_text("Accueil")
        expect(home).to_be_focused()
        page.keyboard.press("ArrowRight")
        expect(panel.locator('.media-browse-nav [data-media-view="films"]')).to_be_focused()
        page.keyboard.press("ArrowLeft")
        expect(home).to_be_focused()

        item_id = playback.movie["id"]
        target = panel.locator(f'.media-home-row .media-row-card[data-id="{item_id}"]').first
        expect(target).to_be_visible(timeout=15000)
        shelf = target.locator("xpath=ancestor::section[1]")
        page.keyboard.press("ArrowDown")
        if panel.locator("#media-feature").evaluate("n => n.contains(document.activeElement)"):
            page.keyboard.press("ArrowDown")
        for _ in range(panel.locator(".media-home-row").count()):
            if shelf.evaluate("n => n.contains(document.activeElement)"):
                break
            page.keyboard.press("ArrowDown")
        assert shelf.evaluate("n => n.contains(document.activeElement)")
        for _ in range(shelf.locator(".media-row-card").count()):
            if target.evaluate("n => n === document.activeElement"):
                break
            page.keyboard.press("ArrowRight")
        expect(target).to_be_focused()
        page.screenshot(path=playback.proof / "telecommande-film.png")
        page.keyboard.press("Enter")
        evidence = decoded_playback(page, item_id, streams)
        page.screenshot(path=playback.proof / "telecommande-lecture.png")
        (playback.proof / "telecommande.json").write_text(
            json.dumps(
                {"focused_film": item_id, "keyboard_activation": "Enter", **evidence}, indent=2
            )
            + "\n"
        )
