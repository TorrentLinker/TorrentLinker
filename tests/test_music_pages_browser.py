"""Musique in an actual browser: listening, the queue and playlists, desktop and phone (#46)."""

import os
import re
import socket
import threading
import time
import wave

import pytest

from tests.shell_support import shell_navigate
from tests.test_media_api import media_app

pytestmark = pytest.mark.skipif(os.getenv("TL_WEB_BROWSER") != "1", reason="opt-in browser test")

ALBUMS = {  # album: artist, genre, year, tracks
    "Harbour Songs": ("The Tides", "Folk", "1998", ["Low Water", "Night Ferry", "Lanterns"]),
    "Second Light": ("The Tides", "Folk", "2004", ["Breakwater", "Salt"]),
    "Dub Plates": ("King Echo", "Dub", "1979", ["Version One", "Version Two"]),
}


def write_albums(root):
    from mutagen.id3 import TALB, TCON, TDRC, TIT2, TPE1, TRCK
    from mutagen.wave import WAVE

    for album, (artist, genre, year, titles) in ALBUMS.items():
        (root / album).mkdir()
        for number, title in enumerate(titles, 1):
            path = root / album / f"{number:02} {title}.wav"
            with wave.open(str(path), "wb") as stream:
                stream.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
                stream.writeframes(bytes(8000 * 2 * (60 + number)))
            tags = WAVE(path)
            tags.add_tags()
            for tag in [
                TALB(text=album),
                TPE1(text=artist),
                TCON(text=genre),
                TDRC(text=year),
                TIT2(text=title),
                TRCK(text=str(number)),
            ]:
                tags.tags.add(tag)
            tags.save()


@pytest.mark.parametrize("phone", [False, True], ids=["desktop", "phone"])
def test_the_owner_listens_and_keeps_playlists(tmp_path, phone):
    import uvicorn
    from playwright.sync_api import expect, sync_playwright

    app, root = media_app(tmp_path)
    (root / "track.flac").unlink()
    write_albums(root)
    app.state.agent_service.media.scan("default", threading.Event(), lambda _p: None)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", log_config=None))
        worker = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        worker.start()
        try:
            while not server.started:
                time.sleep(0.02)
            base = f"http://127.0.0.1:{listener.getsockname()[1]}/"
            with sync_playwright() as pw:
                browser = pw.chromium.launch(args=["--autoplay-policy=no-user-gesture-required"])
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
                page.goto(base + "#/media/music")
                frame = page.frame_locator("#media-frame")
                music, bar = frame.locator(".mu-page"), frame.locator("#mu-bar")
                rows = music.locator(".mu-tracks:not(.mu-editable) li")
                dialog, menu = frame.locator("dialog[open]"), frame.locator(".mu-menu")
                audio = page.locator("#media-audio")

                def mine(section):
                    where = "#ma-nav button" if phone else "[data-media-music-view]"
                    frame.locator(where).filter(has_text="My music").click()
                    music.locator(".ma-tabs button", has_text=section).click()

                def more(place, choice):
                    place.get_by_role("button", name="More", exact=True).last.click()
                    menu.get_by_role("menuitem", name=choice).click()

                def titles():
                    return [
                        text.split("\n")[0]
                        for text in music.locator(".mu-editable .mu-t").all_inner_texts()
                    ]

                def host(code):
                    return page.evaluate(code)

                # Home, then an album: played, with its bar and the full-screen player.
                expect(music.locator("h1")).to_contain_text(re.compile("Good|Hello"))  # by the hour
                expect(music).to_contain_text("The Tides")
                mine("Albums")
                expect(music.locator(".mu-card")).to_have_count(3)
                music.get_by_role("button", name="Harbour Songs, The Tides").click()
                expect(rows).to_have_count(3)
                rows.nth(1).locator(".mu-t").click()
                expect(audio).to_have_js_property("paused", False)
                expect(bar).to_contain_text("Night Ferry")
                expect(rows.nth(1)).to_have_class(re.compile("now"))
                expect(page.locator("#media-player-shell")).to_be_hidden()
                bar.get_by_role("button", name="Open the player").click()
                full = frame.locator(".ma-full")
                expect(full.locator("h2")).to_have_text("Night Ferry")
                expect(full).to_contain_text("Playing from")
                full.get_by_role("button", name="Next", exact=True).click()
                expect(full.locator("h2")).to_have_text("Lanterns")
                full.get_by_role("button", name="Shuffle", exact=True).click()
                expect(full.get_by_role("button", name="Shuffle")).to_have_attribute(
                    "aria-pressed", "true"
                )
                # Shuffled, every track of the queue is still there once.
                assert host("new Set(media.queue).size === 3 && media.queue.length === 3")
                full.get_by_role("button", name="Favourite").click()
                full.get_by_role("button", name="Pause", exact=True).click()
                expect(audio).to_have_js_property("paused", True)
                page.keyboard.press("Escape")
                expect(full).to_have_count(0)

                # Leaving Médias and coming back finds the same album.
                page.goto(base + "#/setup")
                expect(page.locator("#media-player-shell")).to_be_visible()
                shell_navigate(page, "media")
                expect(music.locator("h1")).to_have_text("Harbour Songs")

                # A playlist from the album, then its order, its tracks, and what takes them back.
                more(music.locator(".mu-head"), "Add to a playlist…")
                dialog.get_by_role("button", name="+ New playlist").click()
                dialog.get_by_label("Name").fill("Evening")
                dialog.get_by_role("button", name="Create", exact=True).click()
                expect(dialog).to_have_count(0)
                mine("Playlists")
                expect(music.locator(".mu-card strong")).to_have_text(["Favourites", "Evening"])
                music.locator(".mu-card", has_text="Favourites").locator(".mu-open").click()
                expect(music.locator(".mu-editable li")).to_have_count(1)
                expect(music.locator(".mu-editable")).to_contain_text("Lanterns")
                music.get_by_role("button", name="‹ Back").click()
                music.locator(".mu-card", has_text="Evening").locator(".mu-open").click()
                expect(music.locator(".mu-editable li")).to_have_count(3)
                assert titles() == ["Low Water", "Night Ferry", "Lanterns"]
                grip, last = (music.locator(".mu-grip").nth(n) for n in (0, 2))
                grip.scroll_into_view_if_needed()
                start, end = grip.bounding_box(), last.bounding_box()
                page.mouse.move(start["x"] + 5, start["y"] + 5)
                page.mouse.down()
                page.mouse.move(start["x"] + 5, end["y"] + end["height"], steps=6)
                page.mouse.up()
                undo = frame.locator(".mu-undo")
                expect(undo).to_contain_text("Track moved")
                assert titles() == ["Night Ferry", "Lanterns", "Low Water"]
                undo.get_by_role("button", name="Undo").click()
                expect(undo).to_have_count(0)
                assert titles() == ["Low Water", "Night Ferry", "Lanterns"]
                for title in ("Low Water", "Lanterns"):
                    music.get_by_role("checkbox", name=f"Select {title}").check()
                music.locator(".mu-bulk").get_by_role("button", name="Remove").click()
                expect(music.locator(".mu-editable li")).to_have_count(1)
                music.locator(".mu-add").first.click()
                expect(music.locator(".mu-editable li")).to_have_count(2)

                # Out to a file and back: the same tracks.
                kept = titles()
                music.locator(".mu-head").get_by_role("button", name="More").click()
                with page.expect_download() as out:
                    menu.get_by_role("menuitem", name="Export (.m3u8)").click()
                file = tmp_path / "Exported.m3u8"
                out.value.save_as(file)
                mine("Playlists")
                music.locator(".mu-title-row").get_by_role("button", name="More").click()
                with page.expect_file_chooser() as chooser:
                    menu.get_by_role("menuitem", name="Import a file").click()
                chooser.value.set_files(file)
                expect(music.locator("h1")).to_have_text("Exported")
                assert titles() == kept
                more(music.locator(".mu-head"), "Delete")
                expect(undo).to_contain_text("Exported deleted")
                expect(music.locator(".mu-card strong")).to_have_text(["Favourites", "Evening"])

                # An automatic playlist counts its tracks before it is made, and fills itself.
                more(music.locator(".mu-title-row"), "Automatic playlist…")
                dialog.get_by_label("Name").fill("The nineties")
                dialog.get_by_label("Rule", exact=True).select_option("before")
                dialog.get_by_label("Value").fill("2000")
                expect(dialog.get_by_role("status")).to_contain_text("5 tracks")
                dialog.get_by_role("button", name="+ Add a rule").click()
                dialog.get_by_label("Rule", exact=True).nth(1).select_option("artist")
                dialog.get_by_label("Value").nth(1).fill("The Tides")
                expect(dialog.get_by_role("status")).to_contain_text("3 tracks")
                dialog.get_by_role("button", name="Create", exact=True).click()
                expect(music.locator("h1")).to_have_text("The nineties")
                expect(music.locator(".mu-editable li")).to_have_count(3)
                expect(music.locator(".mu-grip")).to_have_count(0)

                # The artist, and one search over titles, albums and artists.
                mine("Artists")
                music.locator(".mu-artist", has_text="King Echo").click()
                expect(music.locator("h1")).to_have_text("King Echo")
                if phone:
                    frame.locator("#ma-nav button", has_text="Search").click()
                    music.locator(".ex-find").fill("version")
                else:
                    frame.locator("#media-search").fill("version")
                expect(music).to_contain_text("Version Two")
                inside = page.query_selector("#media-frame").content_frame()
                assert inside.evaluate("document.documentElement.scrollWidth - innerWidth") <= 1
                assert errors == []
                browser.close()
        finally:
            server.should_exit = True
            worker.join(5)
