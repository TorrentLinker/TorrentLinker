"""A copied picture keeps the film's time across restarts in Chromium (#45).

The film has keyframes 10 s apart, so every `sound` stream starts at a keyframe before the asked
position. Whatever restarts it (the first play, a seek outside the buffer, another audio track,
pause and play), the player shows the asked film position and the subtitle cue of that time."""

import os
import re
import shutil
import subprocess
import threading

import pytest

pytestmark = pytest.mark.skipif(os.getenv("TL_WEB_BROWSER") != "1", reason="opt-in browser test")

POSITION = """() => {
  const v = document.querySelector('#media-video');
  return {offset: Number(v.dataset.streamOffset || 0), film: mediaFilmPosition(v),
          quality: v.dataset.streamQuality || '', ready: v.readyState};
}"""
CUE = """text => [...document.querySelector('#media-video').textTracks]
  .some(t => t.mode === 'showing' && [...(t.activeCues || [])].some(c => c.text.includes(text)))"""


def film(path):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("FFmpeg is needed for the film")
    subprocess.run(
        [
            ffmpeg,
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=s=160x90:r=25",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=880",
            "-map",
            "0:v",
            "-map",
            "1:a",
            "-map",
            "2:a",
            "-t",
            "70",
            "-c:v",
            "libx264",
            "-g",
            "250",
            "-keyint_min",
            "250",
            "-sc_threshold",
            "0",
            "-c:a",
            "aac",
            str(path),
        ],
        check=True,
    )


def settled(page, near):
    """Wait for the stream to say where it begins, then read where the player stands."""
    page.wait_for_function(
        """near => { const v = document.querySelector('#media-video');
          return v.readyState >= 1 && v.dataset.streamOffset
            && Number(v.dataset.streamOffset) < near - 0.01
            && Math.abs(mediaFilmPosition(v) - near) < 0.5; }""",
        arg=near,
        timeout=30000,
    )
    return page.evaluate(POSITION)


def test_a_copied_picture_restarted_anywhere_keeps_the_film_time(tmp_path):
    from playwright.sync_api import sync_playwright

    from tests.test_media_api import media_app
    from tests.test_web_media_browser import (
        _open_media,
        _serve_media,
        media_locator,
        watch_control,
    )

    app, root = media_app(tmp_path)
    film(root / "Keyframes.2024.mkv")
    (root / "Keyframes.2024.srt").write_text(
        "1\n00:00:12,000 --> 00:00:14,000\nCue at twelve\n\n"
        "2\n00:00:53,000 --> 00:00:56,000\nCue at fifty-three\n"
    )
    app.state.agent_service.media.scan("default", threading.Event(), lambda _p: None)
    server, thread, listener = _serve_media(app)
    try:
        with sync_playwright() as pw:
            browser, page = _open_media(pw, listener)
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            media_locator(page, ".media-row-card").filter(has_text="Keyframes").first.click()
            media_locator(page, ".media-feature-actions .media-primary").click()
            page.wait_for_function("() => document.querySelector('#media-video').currentTime > 0")
            page.evaluate("() => document.querySelector('#media-video').pause()")
            # The picture with converted sound, from between two keyframes.
            page.evaluate("() => mediaChangeQuality({quality: 'sound', position: 12.5})")
            first = settled(page, 12.5)
            assert first["quality"] == "sound"
            assert 9.5 < first["offset"] <= 10.0, first
            watch_control(page, "#watch-settings").click()
            menu = media_locator(page, "#watch-settings-menu")
            menu.get_by_role("menuitem", name=re.compile("Subtitles")).click()
            menu.get_by_role("menuitemradio").last.click()
            # The cue of film second 12 shows, although the stream began at second 10.
            page.wait_for_function(CUE, arg="Cue at twelve")
            page.evaluate("() => document.querySelector('#media-video').play()")
            # Pause and play keep the place.
            page.wait_for_function(
                "() => mediaFilmPosition(document.querySelector('#media-video')) > 12.8"
            )
            page.evaluate("() => document.querySelector('#media-video').pause()")
            paused = page.evaluate(POSITION)["film"]
            page.evaluate("() => document.querySelector('#media-video').play()")
            page.wait_for_function(
                "at => mediaFilmPosition(document.querySelector('#media-video')) > at", arg=paused
            )
            # A seek beyond what is buffered starts a new stream at the keyframe of second 50.
            page.evaluate("() => document.querySelector('#media-video').pause()")
            page.evaluate("() => mediaSeek(54)")
            later = settled(page, 54)
            assert 49.5 < later["offset"] <= 50.0, later
            page.wait_for_function(CUE, arg="Cue at fifty-three")
            # Another audio track restarts the stream at the same place.
            page.evaluate("() => mediaChangeQuality({audio: 1})")
            page.wait_for_function(
                "() => mediaAudioChoice === 1"
                " && document.querySelector('#media-video').readyState >= 1"
            )
            other = settled(page, later["film"])
            assert other["offset"] <= later["film"] and abs(other["film"] - later["film"]) < 0.5
            assert not errors, errors
            browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        listener.close()
