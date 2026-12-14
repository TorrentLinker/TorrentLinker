"""L16: an audiobook bookmark survives signing in from another Chromium context."""

import json
from contextlib import contextmanager
from urllib.parse import urlsplit

import pytest

from tests.release_playback import playback  # noqa: F401
from tests.shell_support import shell_navigate
from tests.test_release_live import ENV, LIVE

pytestmark = pytest.mark.skipif(not LIVE, reason="requires the isolated release sandbox")


@contextmanager
def audiobook_shelf(browser, library):
    with browser.new_context(base_url=library.url, locale="fr-FR", service_workers="block") as ctx:
        origin = urlsplit(library.url)
        ctx.route(
            "**/*",
            lambda route: (
                route.continue_()
                if urlsplit(route.request.url)[:2] == origin[:2]
                else route.abort()
            ),
        )
        response = ctx.request.post(
            "/api/login",
            data={"password": ENV["TL_REL_PASSWORD"]},
            headers={"X-TorrentLinker": "1"},
        )
        assert response.status == 200
        page = ctx.new_page()
        page.goto("/")
        shell_navigate(page, "reading")
        room = page.locator("#view-reading")
        room.get_by_role("button", name="Livres audio", exact=True).click()
        title = library.book.get("book") or library.book["title"]
        card = room.get_by_role("article").filter(
            has=page.get_by_role("heading", name=title, exact=True)
        )
        yield page, room, card


def start_chapter(page, button, book_id):
    path = f"/api/media/items/{book_id}/stream"
    with page.expect_response(
        lambda r: urlsplit(r.url).path == path and r.status in (200, 206)
    ) as stream:
        button.click()
    return {
        "path": path,
        "status": stream.value.status,
        "type": stream.value.headers["content-type"],
    }


def playback_time(page, minimum):
    return page.wait_for_function(
        """min => {
          const audio = document.querySelector('#view-reading audio');
          return audio && !audio.paused && audio.readyState >= 2 && audio.currentTime >= min
            && {position: audio.currentTime, duration: audio.duration};
        }""",
        arg=minimum,
        timeout=30_000,
    ).json_value()


def test_audiobook_resumes_in_a_fresh_browser_context(playback):  # noqa: F811
    from playwright.sync_api import sync_playwright

    book_id = playback.book["id"]
    with (
        sync_playwright() as pw,
        pw.chromium.launch(
            args=["--autoplay-policy=no-user-gesture-required", "--disable-dev-shm-usage"]
        ) as browser,
    ):
        with audiobook_shelf(browser, playback) as (page, room, card):
            first = start_chapter(page, card.get_by_role("button", name="Écouter"), book_id)
            before = playback_time(page, 10)
            assert before["duration"] > 60
            # Switching shelves withdraws the player after its final bookmark is saved.
            with page.expect_response(
                lambda r: (
                    "/api/media/sessions/" in r.url
                    and r.request.method == "POST"
                    and r.status == 200
                    and r.request.post_data_json.get("report", {}).get("queue") == []
                )
            ):
                room.get_by_role("navigation", name="Étagères").get_by_role(
                    "button", name="Livres", exact=True
                ).click()

        rows = playback.owner.get(
            "/api/media",
            params={
                "client_id": playback.client,
                "kind": "audiobook",
                "view": "continue",
                "resume_shelf": True,
            },
        )["rows"]
        saved = next(row["position"] for row in rows if row["id"] == book_id)
        assert before["position"] - 0.1 <= saved < before["position"] + 3

        with audiobook_shelf(browser, playback) as (page, room, card):
            room.get_by_role("button", name="Reprendre", exact=True).click()
            minutes, seconds = divmod(int(saved), 60)
            label = f"Reprendre à {minutes} min {seconds:02d} s"
            resume = card.get_by_role("button", name=label, exact=True)
            resume.wait_for()
            page.screenshot(path=playback.proof / "06-livre-reprendre.png")
            second = start_chapter(page, resume, book_id)
            after = playback_time(page, 0.01)
            assert abs(after["position"] - saved) < 2
            assert after["duration"] == pytest.approx(before["duration"])
            advanced = playback_time(page, after["position"] + 2)
            page.screenshot(path=playback.proof / "06-livre-lecture.png")
    (playback.proof / "06-audiobook.json").write_text(
        json.dumps(
            {
                "first_stream": first,
                "first_playback": before,
                "bookmark_seconds": saved,
                "resume_button": label,
                "second_stream": second,
                "resumed": after,
                "advanced": advanced,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
