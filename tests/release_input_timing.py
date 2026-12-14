"""L19 Chromium Event Timing measurements for the actual desktop and touch players."""

from __future__ import annotations

import json
import math
import re
import time
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlsplit

from tests.shell_support import shell_navigate
from tests.test_release_live import ENV
from tests.test_web_media_browser import media_locator, watch_control

if TYPE_CHECKING:
    from playwright.sync_api import Page

VIEWPORTS = (390, 1280)
CPU_RATES = (1, 4)
MODES = ("direct", "mse")
FLOOR_MS = 16  # Chromium's minimum Event Timing reporting threshold.
# Capture all same-origin frames, including the shell and the active panel. Trusted input
# counts distinguish a fast interaction below the reporting threshold from a missing input.
OBSERVE = """
localStorage.setItem("tl-language", "fr");
const timing = window.inputTiming = {events: [], tasks: [], frames: [], trusted: {}};
for (const name of ["pointerdown", "pointerup", "click", "keydown", "input"]) {
    addEventListener(name, e => {
        if (e.isTrusted) timing.trusted[name] = (timing.trusted[name] || 0) + 1;
    }, true);
}
for (const [type, key] of [
    ["event", "events"], ["longtask", "tasks"], ["long-animation-frame", "frames"]
]) {
    const observer = new PerformanceObserver(list => {
        for (const e of list.getEntries()) {
            if (type !== "event") timing[key].push(e.duration);
            else if (e.interactionId) timing.events.push(e.duration);
        }
    });
    observer.observe(type === "event" ? {type, durationThreshold: 16} : {type});
}
"""
DRAIN = """() => {
    const t = window.inputTiming;
    if (!t) return null;
    const r = {events: t.events.splice(0), tasks: t.tasks.splice(0),
               frames: t.frames.splice(0), trusted: t.trusted};
    t.trusted = {};
    return r;
}"""
VIDEO = """v => {
    const q = v.getVideoPlaybackQuality();
    return { position_s: v.currentTime, duration_s: Number.isFinite(v.duration) ? v.duration : null,
        width: v.videoWidth, height: v.videoHeight, paused: v.paused, ended: v.ended,
        presented_frames: q.totalVideoFrames - q.droppedVideoFrames,
        item_id: v.dataset.mediaId, mse: v.currentSrc.startsWith('blob:'),
        volume: v.volume, offset_s: Number(v.dataset.streamOffset) || 0 };
}"""


def observations(page):
    result = {"events": [], "tasks": [], "frames": [], "trusted": Counter()}
    for frame in page.frames:
        row = frame.evaluate(DRAIN)
        if row:
            for key in ("events", "tasks", "frames"):
                result[key].extend(row[key])
            result["trusted"].update(row["trusted"])
    return result


def percentile(values, fraction):
    ordered = sorted(values)
    return ordered[math.ceil(fraction * len(ordered)) - 1]


def batch(page, label, count, action, *, playback_page=None):
    video = (playback_page or page).locator("#media-video")
    observations(page)
    before = video.evaluate(VIDEO)
    start = time.time()
    start_ns = time.monotonic_ns()
    # With no events over the reporting threshold, an actual trusted input is <=16 ms.
    maxima, recorded, tasks, frames = [], [], [], []
    trusted = Counter()
    for _ in range(count):
        action()
        page.wait_for_timeout(350)
        sample = observations(page)
        assert sum(sample["trusted"].values()) > 0, f"{label} produced no trusted input"
        maxima.append(max(sample["events"], default=FLOOR_MS))
        recorded.extend(sample["events"])
        tasks.extend(sample["tasks"])
        frames.extend(sample["frames"])
        trusted.update(sample["trusted"])
    return {
        "label": label,
        "start_ns": start_ns,
        "end_ns": time.monotonic_ns(),
        "started_at": start,
        "ended_at": time.time(),
        "video_before": before,
        "video_after": video.evaluate(VIDEO),
        "repetitions": count,
        "trusted": dict(trusted),
        "event_durations_ms": recorded,
        "event_p95_ms": percentile(recorded, 0.95) if recorded else FLOOR_MS,
        "repetition_maxima_ms": maxima,
        "p50_ms": percentile(maxima, 0.50),
        "p95_ms": percentile(maxima, 0.95),
        "max_ms": max(maxima),
        "long_tasks_ms": tasks,
        "long_frames_ms": frames,
    }


def library_typing(page, playback_page):
    page.evaluate("location.hash = '#/library/reseed'")
    box = page.frame_locator("#reseed-frame").locator("#search")
    box.wait_for()

    def type_query():
        box.fill("")
        box.press_sequentially("cobra kai", delay=40)
        assert box.input_value() == "cobra kai"

    row = batch(page, "library_typing", 6, type_query, playback_page=playback_page)
    box.fill("")
    row["input_window"] = "library"
    row["video_window"] = "player"
    return row


def drag(page, selector, start, end):
    slider = watch_control(page, selector)
    rect = slider.bounding_box()
    assert rect and rect["width"] > 0
    x, y = rect["x"], rect["y"] + rect["height"] / 2
    page.mouse.move(x + rect["width"] * start, y)
    page.mouse.down()
    page.mouse.move(x + rect["width"] * end, y, steps=8)
    page.mouse.up()


@dataclass
class InputMeasurement:
    page: Page
    typing_page: Page
    session_id: str = field(repr=False)
    report_body: dict = field(repr=False)
    receipt: dict
    proof: Path

    def __call__(self):
        page, receipt = self.page, self.receipt
        touch = receipt["width"] == 390
        name = f"input-{receipt['width']}-{receipt['cpu']}x-{receipt['mode']}"
        video = page.locator("#media-video")

        def tap(selector):
            button = watch_control(page, selector)
            button.tap() if touch else button.click()

        def skip():
            tap("#watch-fwd")
            page.wait_for_timeout(200)
            tap("#watch-rew")

        def settings():
            tap("#watch-settings")
            media_locator(page, "#watch-settings-menu").wait_for(state="visible")
            tap("#watch-settings")
            media_locator(page, "#watch-settings-menu").wait_for(state="hidden")

        measured = receipt["batches"] = []
        for label, count, action in (
            ("play_pause", 14, lambda: tap("#watch-toggle")),
            ("seek_drag", 6, lambda: drag(page, "#watch-seek", 0.2, 0.41)),
            ("skip_buttons", 6, skip),
            ("volume_drag", 6, lambda: drag(page, "#watch-volume", 0.3, 0.78)),
            ("settings_menu", 6, settings),
        ):
            measured.append(batch(page, label, count, action))
        observations(page)
        start = time.time()
        start_ns = time.monotonic_ns()
        before = video.evaluate(VIDEO)
        assert not before["paused"]
        page.wait_for_timeout(20000)
        after = video.evaluate(VIDEO)
        idle = observations(page)
        assert after["presented_frames"] > before["presented_frames"]
        assert after["position_s"] > before["position_s"] + 15
        measured.append(
            {
                "label": "no_input",
                "start_ns": start_ns,
                "end_ns": time.monotonic_ns(),
                "started_at": start,
                "ended_at": time.time(),
                "video_before": before,
                "video_after": after,
                "trusted": dict(idle["trusted"]),
                "long_tasks_ms": idle["tasks"],
                "long_frames_ms": idle["frames"],
            }
        )
        assert not idle["trusted"]
        self.typing_page.bring_to_front()
        row = library_typing(self.typing_page, page)
        assert not row["video_after"]["paused"], row
        assert row["video_after"]["presented_frames"] > row["video_before"]["presented_frames"], row
        page.bring_to_front()
        measured.append(row)
        if receipt["cpu"] == 4:
            watch_control(page, "#watch-settings").click()
            page.screenshot(path=self.proof / (name + ".png"), animations="disabled")
        receipt["complete"] = True
        return receipt


@contextmanager
def playing_input(case, *, width, cpu, mode):
    from playwright.sync_api import sync_playwright

    assert width in VIEWPORTS and cpu in CPU_RATES and mode in MODES
    movie = case.long_movie if mode == "mse" else case.movie
    height = 844 if width == 390 else 900
    origin = urlsplit(case.url)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--autoplay-policy=no-user-gesture-required"])
        with browser.new_context(
            base_url=case.url,
            locale="fr-FR",
            viewport={"width": width, "height": height},
            has_touch=width == 390,
            service_workers="block",
        ) as context:

            def same_origin(route):
                url = urlsplit(route.request.url)
                if (url.scheme, url.netloc) == (origin.scheme, origin.netloc):
                    route.continue_()
                else:
                    route.abort()

            context.route("**/*", same_origin)
            context.add_init_script(OBSERVE)
            response = context.request.post(
                "/api/login",
                data={"password": ENV["TL_REL_PASSWORD"]},
                headers={"X-TorrentLinker": "1"},
                max_redirects=0,
            )
            assert response.status == 200
            page = context.new_page()
            cdp = context.new_cdp_session(page)
            cdp.send("Emulation.setCPUThrottlingRate", {"rate": cpu})
            streams, heartbeat = [], {}

            def observe(response):
                url = urlsplit(response.url)
                if (url.scheme, url.netloc) != (origin.scheme, origin.netloc):
                    return
                if session := re.fullmatch(r"/api/media/sessions/([^/]+)", url.path):
                    if response.request.method == "POST" and response.ok:
                        body = response.request.post_data_json
                        report = body.get("report") or {}
                        if (
                            report.get("current_id") == movie["id"]
                            and not report["paused"]
                            and report["position"] > 0
                        ):
                            heartbeat.update(session=session[1], body=body)
                elif url.path in (
                    f"/api/media/items/{movie['id']}/stream",
                    f"/api/media/items/{movie['id']}/playback/stream",
                ):
                    streams.append(
                        {
                            "path": url.path,
                            "status": response.status,
                            "quality": parse_qs(url.query).get("quality", ["original"])[0],
                        }
                    )

            page.on("response", observe)
            page.goto("/")
            supported = page.evaluate("PerformanceObserver.supportedEntryTypes")
            assert {"event", "longtask", "long-animation-frame"} <= set(supported)
            # Navigating the active film away from Médias intentionally pauses it. A second
            # Library window accepts real typing while the original video keeps decoding.
            typing_page = context.new_page()
            typing_cdp = context.new_cdp_session(typing_page)
            typing_cdp.send("Emulation.setCPUThrottlingRate", {"rate": cpu})
            typing_page.goto("/#/library/reseed")
            idle_typing = library_typing(typing_page, page)
            page.bring_to_front()
            shell_navigate(page, "media")
            frame = page.frame_locator("#media-frame")
            frame.locator(".media-row-card").filter(has_text=movie["title"]).first.click()
            frame.locator(".media-feature-actions .media-primary").click()
            video = page.locator("#media-video")
            page.wait_for_function(
                """id => { const v = document.querySelector('#media-video');
                return v.dataset.mediaId === id && !v.paused && v.videoWidth && v.currentTime > 0;
                }""",
                arg=movie["id"],
                timeout=35000,
            )
            first = video.evaluate(VIDEO)
            page.wait_for_function(
                """t => document.querySelector('#media-video').currentTime >= t""",
                arg=max(22, first["position_s"] + 1),
                timeout=60000,
            )
            warmed = video.evaluate(VIDEO)
            assert warmed["presented_frames"] > first["presented_frames"]
            assert warmed["mse"] == (mode == "mse") and not warmed["paused"], warmed
            assert any(
                r["status"] in {200, 206}
                and r["quality"] == ("sound" if mode == "mse" else "original")
                for r in streams
            ), streams
            assert heartbeat and heartbeat["body"].get("token"), "No playing session heartbeat"
            receipt = {
                "complete": False,
                "width": width,
                "height": height,
                "cpu": cpu,
                "mode": mode,
                "chromium": browser.version,
                "event_floor_ms": FLOOR_MS,
                "warmup": {"first": first, "last": warmed},
                "streams": streams,
                "idle_typing": idle_typing,
            }
            try:
                yield InputMeasurement(
                    page, typing_page, heartbeat["session"], heartbeat["body"], receipt, case.proof
                )
            finally:
                path = case.proof / f"input-{width}-{cpu}x-{mode}.json"
                path.write_text(json.dumps(receipt, indent=2) + "\n")
        browser.close()
