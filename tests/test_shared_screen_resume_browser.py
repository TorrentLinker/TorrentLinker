"""Reopen Media Center from a fresh Chromium context with only its Shared Screen cookie."""

import os
import re
import shutil
import socket
import subprocess
import threading
import time
from urllib.parse import parse_qs, urlsplit

import pytest

from tests.test_media_api import media_app
from torrentlinker.accounts import OWNER, Permission

pytestmark = pytest.mark.skipif(os.getenv("TL_WEB_BROWSER") != "1", reason="opt-in browser test")


@pytest.mark.parametrize(
    "paused,position,converted", [(False, 0, False), (True, 12, False), (True, 9, True)]
)
def test_shared_screen_reopens_same_viewer_position_and_subtitle(
    tmp_path, paused, position, converted
):
    import uvicorn
    from playwright.sync_api import expect, sync_playwright

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("needs ffmpeg for a local video fixture")
    app, root = media_app(tmp_path, members_enabled=True)
    subprocess.run(
        [
            ffmpeg,
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=s=80x48:r=2",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=300",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=700",
            "-map",
            "0:v",
            "-map",
            "1:a",
            "-map",
            "2:a",
            "-c:a",
            "libopus",
            "-t",
            "40",
            "-c:v",
            "libvpx",
            "-threads",
            "1",
            str(root / "Night Walk.2024.webm"),
        ],
        check=True,
    )
    (root / "Night Walk.2024.en.srt").write_text("1\n00:00:00,000 --> 00:00:39,000\nNight walk\n")
    lib = app.state.agent_service.media
    lib.scan("default", threading.Event(), lambda _: None)
    [film] = lib.listing("default", kind="video")["rows"]
    [subtitle] = lib.detail("default", film["id"])["subtitles"]
    accounts = app.state.accounts
    accounts.set_pin(OWNER, "", "1357")
    viewer = accounts.add_viewer(OWNER, "Family", {Permission.FILMS, Permission.MEDIA_CENTER}, None)
    accounts.set_pin(OWNER, viewer, "2468")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        base = f"http://127.0.0.1:{sock.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", log_config=None))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(0.02)
            with sync_playwright() as pw:
                browser = pw.chromium.launch(args=["--autoplay-policy=no-user-gesture-required"])
                original = browser.new_context(base_url=base)
                api = original.request
                headers = {"X-TorrentLinker": "1"}

                def post(path, body):
                    result = api.post(path, headers=headers, data=body)
                    assert result.ok, result.text()
                    return result.json()

                post("/api/login", {"password": "test-password-long", "screen": "TV"})
                post("/api/screen/choose", {"viewer": viewer, "pin": "2468"})
                opened = post("/api/media/sessions", {"client_id": "default"})
                post(
                    "/api/media/sessions/" + opened["id"],
                    {
                        "token": opened["token"],
                        "report": {
                            "current_id": film["id"],
                            "queue": [film["id"]],
                            "position": position,
                            "duration": 40,
                            "paused": paused,
                            "track_state": {
                                "media_id": film["id"],
                                "source_token": "original",
                                "ready": True,
                                "audio_supported": False,
                                "subtitle_supported": True,
                                "converted_audio": 1 if converted else None,
                                "audio": [],
                                "subtitles": [
                                    {
                                        "id": "subtitle:1" if converted else "subtitle:0",
                                        "label": "Late subtitles"
                                        if converted
                                        else subtitle["label"],
                                        "language": subtitle.get("language") or "en",
                                        "selected": True,
                                    }
                                ],
                            },
                        },
                    },
                )
                cookies = original.cookies()
                original.close()
                fresh = browser.new_context(base_url=base)
                fresh.add_cookies(cookies)
                tab = fresh.new_page()
                requests = []
                tab.on("request", lambda request: requests.append(request.url))
                tab.goto(base)
                expect(tab.locator("body")).to_have_class(re.compile(r"media-center-mode"))
                player = tab.locator("#media-video")
                expect(player).to_have_attribute("data-media-id", film["id"])
                if converted:
                    for _ in range(100):
                        if player.evaluate("p => p.readyState >= 2"):
                            break
                        time.sleep(0.1)
                    else:
                        pytest.fail("The converted stream never became playable")
                    player.evaluate("p => p.addTextTrack('subtitles', 'Late subtitles', 'en')")
                tab.wait_for_function(
                    """({paused, position, converted}) => {
                      const p = document.querySelector('#media-video');
                      const at = p.currentTime + Number(p.dataset.streamOffset || 0);
                      return p.readyState >= 2 && p.paused === paused &&
                        Math.abs(at - position) < 5 &&
                        p.textTracks[converted ? 1 : 0]?.mode === 'showing';
                    }""",
                    arg={"paused": paused, "position": position, "converted": converted},
                )
                if converted:
                    assert any(
                        "/playback/stream" in url
                        and parse_qs(urlsplit(url).query)["audio"] == ["1"]
                        for url in requests
                    )
                    for _ in range(50):
                        snapshot = fresh.request.get("/api/media/screen-resume").json()["playback"]
                        if snapshot and snapshot["tracks"].get("converted_audio") == 1:
                            break
                        time.sleep(0.1)
                    else:
                        pytest.fail("The resumed player did not report its converted audio choice")
                assert fresh.request.get("/api/screen").json()["current"] == viewer
                assert not any(
                    "/api/media/items/" in url and "/prerolls" in url for url in requests
                )
                browser.close()
        finally:
            server.should_exit = True
            thread.join(10)


def test_a_browser_that_is_not_a_shared_screen_gets_no_resume(tmp_path):
    import uvicorn
    from playwright.sync_api import expect, sync_playwright

    from tests.test_media_conversion import video

    app, root = media_app(tmp_path)
    video(root / "Plain.Browser.2024.mkv", seconds=4)
    lib = app.state.agent_service.media
    lib.scan("default", threading.Event(), lambda _: None)
    [film] = lib.listing("default", kind="video")["rows"]
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        base = f"http://127.0.0.1:{sock.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", log_config=None))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(0.02)
            with sync_playwright() as pw:
                browser = pw.chromium.launch(args=["--autoplay-policy=no-user-gesture-required"])
                original = browser.new_context(base_url=base)
                headers = {"X-TorrentLinker": "1"}
                # A plain sign-in: no "screen" name, so this browser is not a Shared Screen.
                assert original.request.post(
                    "/api/login", headers=headers, data={"password": "test-password-long"}
                ).ok
                opened = original.request.post(
                    "/api/media/sessions", headers=headers, data={"client_id": "default"}
                ).json()
                assert original.request.post(
                    "/api/media/sessions/" + opened["id"],
                    headers=headers,
                    data={
                        "token": opened["token"],
                        "report": {
                            "current_id": film["id"],
                            "queue": [film["id"]],
                            "position": 2,
                            "duration": 4,
                            "paused": False,
                        },
                    },
                ).ok
                assert original.request.get("/api/media/screen-resume").json()["playback"] is None
                cookies = original.cookies()
                original.close()
                fresh = browser.new_context(base_url=base)
                fresh.add_cookies(cookies)
                tab = fresh.new_page()
                tab.goto(base)
                expect(tab.locator("#login-form, #shell-navigation-frame").first).to_be_attached()
                tab.wait_for_timeout(1500)
                assert not tab.locator("body.media-center-mode").count()
                assert not tab.locator("#media-video[data-media-id]").count()
                browser.close()
        finally:
            server.should_exit = True
            thread.join(10)
