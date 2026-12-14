"""L16: a long film keeps playing when Chromium has a small real MSE buffer."""

from __future__ import annotations

import json
from urllib.parse import parse_qs, urlsplit

from tests.release_playback import playback as playback
from tests.shell_support import shell_navigate
from tests.test_release_live import ENV

QUOTA_MB = 4
# Observe Chrome's real quota exception, eviction and app retry without replacing any media data.
OBSERVE_MSE = """
localStorage.setItem("tl-language", "fr");
window.mseSample = {quotaExceptions: 0, evictions: 0};
const append = SourceBuffer.prototype.appendBuffer;
SourceBuffer.prototype.appendBuffer = function(chunk) {
    try { return append.call(this, chunk); }
    catch (error) {
        if (error.name === 'QuotaExceededError') window.mseSample.quotaExceptions++;
        throw error;
    }
};
const remove = SourceBuffer.prototype.remove;
SourceBuffer.prototype.remove = function(start, end) {
    window.mseSample.evictions++;
    return remove.call(this, start, end);
};
"""
SAMPLE = """v => {
  const {totalVideoFrames, droppedVideoFrames} = v.getVideoPlaybackQuality();
  return {
    time: v.currentTime,
    presented: totalVideoFrames - droppedVideoFrames,
    start: v.buffered.length ? v.buffered.start(0) : 0,
    end: v.buffered.length ? v.buffered.end(v.buffered.length - 1) : 0,
    quality: v.dataset.streamQuality, error: v.error?.message,
    mse: v.currentSrc.startsWith('blob:'), ...window.mseSample,
  };
}"""


def test_long_film_decodes_past_two_minutes_with_a_small_video_buffer(playback):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            args=[
                "--autoplay-policy=no-user-gesture-required",
                f"--mse-video-buffer-size-limit-mb={QUOTA_MB}",
            ]
        )
        context = browser.new_context(
            base_url=playback.url,
            viewport={"width": 1440, "height": 960},
            locale="fr-FR",
            service_workers="block",
        )
        try:
            origin = urlsplit(playback.url).netloc
            context.route(
                "**/*",
                lambda route: (
                    route.continue_()
                    if urlsplit(route.request.url).netloc == origin
                    else route.abort()
                ),
            )
            context.add_init_script(OBSERVE_MSE)
            response = context.request.post(
                "/api/login",
                data={"password": ENV["TL_REL_PASSWORD"]},
                headers={"X-TorrentLinker": "1"},
                max_redirects=0,
            )
            assert response.status == 200
            page = context.new_page()
            errors = []
            streams = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            stream_path = f"/api/media/items/{playback.long_movie['id']}/playback/stream"

            def observe(response):
                target = urlsplit(response.url)
                if target.path == stream_path:
                    query = parse_qs(target.query)
                    streams.append((response.status, query["quality"][0], query["start"][0]))

            page.on("response", observe)
            page.goto("/")
            shell_navigate(page, "media")
            frame = page.frame_locator("#media-frame")
            frame.locator(".media-row-card").filter(
                has_text=playback.long_movie["title"]
            ).first.click()
            frame.locator(".media-feature-actions .media-primary").click()
            video = page.locator("#media-video")
            page.wait_for_function(
                "() => document.querySelector('#media-video').currentTime > 0", timeout=30000
            )
            first = video.evaluate(SAMPLE)
            assert first["mse"] and first["quality"] == "sound" and first["time"] < 6, first
            # Speed up the clock only by decoding the film at a faster playback rate. Never seek.
            video.evaluate("v => { v.playbackRate = 3; }")
            samples = [first]
            for at in range(5, 131, 5):
                page.wait_for_function(
                    "t => document.querySelector('#media-video').currentTime >= t",
                    arg=at,
                    timeout=15000,
                )
                sample = video.evaluate(SAMPLE)
                assert sample["presented"] > samples[-1]["presented"], sample
                assert not sample["error"], sample
                assert sample["mse"] and sample["quality"] == "sound", sample
                samples.append(sample)
            final = samples[-1]
            assert final["start"] > 90 and final["evictions"] > 0, final
            assert final["quotaExceptions"] > 0, final
            assert max(s["end"] - s["time"] for s in samples) < 60
            assert [(s, q, t) for s, q, t in streams if s != 429] == [(200, "sound", "0")], streams
            assert not errors, errors
            page.screenshot(path=str(playback.proof / "long-film.png"))
            (playback.proof / "long-film.json").write_text(
                json.dumps(
                    {
                        "video_quota_mb": QUOTA_MB,
                        "requests": streams,
                        "samples": samples,
                    },
                    indent=2,
                )
            )
        finally:
            context.close()
            browser.close()
