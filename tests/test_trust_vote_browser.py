"""Tick Communauté torrents, review one vote for all of them, and requeue refused votes."""

import os
import socket
import threading
import time
from copy import deepcopy

import pytest

from tests.shell_support import shell_navigate
from tests.test_community import observation
from tests.test_web_profile import prepared
from torrentlinker.community import DEFAULTS

pytestmark = pytest.mark.skipif(os.getenv("TL_WEB_BROWSER") != "1", reason="opt-in browser test")

TITLES = ["Alien 1979", "Arrival 2016", "Blade Runner 2049", "Heat 1995"]
HASHES = [f"{index:040x}" for index in range(1, 5)]


def serve(tmp_path, monkeypatch):
    import uvicorn

    app, setup = prepared(tmp_path, monkeypatch)
    workspace = setup.profile_workspace()
    workspace.refresh(setup.settings.indexer.url, "fake-key")
    seen = observation()
    seen["candidates"] = [{"hash": h, "title": t} for h, t in zip(HASHES, TITLES, strict=True)]
    workspace.community.observe("42", seen)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.02)
    return workspace, server, thread, f"http://127.0.0.1:{port}/"


def open_community(page, base):
    page.goto(base)
    page.locator("#login-password").fill("test-password-long")
    page.locator("#login-form button").click()
    shell_navigate(page, "zen")
    page.locator("#zen-community-tab").click()
    return page.frame_locator("#community-frame")


@pytest.mark.parametrize("size", [(1280, 900), (390, 844)], ids=["desktop", "phone"])
def test_tick_approve_review_and_queue_for_the_companion(tmp_path, monkeypatch, size):
    from playwright.sync_api import expect, sync_playwright

    workspace, server, thread, base = serve(tmp_path, monkeypatch)
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={"width": size[0], "height": size[1]}, locale="en-US")
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            frame = open_community(page, base)
            expect(frame.locator(".torrent")).to_have_count(4)
            expect(frame.locator("#pick-bar")).to_have_count(0)  # no bar before a tick
            frame.locator(f'[id="pick-{HASHES[0]}"]').check()
            expect(frame.locator("#pick-bar")).to_contain_text("1 selected")
            frame.get_by_role("button", name="Select all").click()
            expect(frame.locator("#pick-bar")).to_contain_text("4 selected")
            frame.locator(f'[id="pick-{HASHES[3]}"]').uncheck()
            expect(frame.locator("#pick-bar")).to_contain_text("3 selected")
            frame.get_by_role("button", name="Approve", exact=True).click()
            drawer = frame.locator("#drawer")
            expect(drawer).to_contain_text("Approve · 3 torrents")
            expect(drawer).to_contain_text("Blade Runner 2049")
            assert not workspace.community.state("42")["items"]  # reviewing queues nothing
            drawer.get_by_role("button", name="Queue 3 vote(s)").click()
            expect(frame.locator("#pick-bar")).to_have_count(0)
            items = workspace.community.state("42")["items"]
            assert sorted((i["title"], i["vote"], i["state"]) for i in items) == [
                ("Alien 1979", "approve", "queued"),
                ("Arrival 2016", "approve", "queued"),
                ("Blade Runner 2049", "approve", "queued"),
            ]
            # A torrent with a vote can no longer be ticked.
            expect(frame.locator(f'[id="pick-{HASHES[0]}"]')).to_be_disabled()
            frame.locator(f'[id="pick-{HASHES[3]}"]').check()
            frame.get_by_role("button", name="Disapprove…").click()
            send = drawer.get_by_role("button", name="Queue 1 vote(s)")
            expect(send).to_be_disabled()
            drawer.locator("#bulk-reason").fill("Subtitles drift.")
            send.click()
            expect(frame.locator("#drawer")).not_to_be_visible()
            assert {i["title"]: i["vote"] for i in workspace.community.state("42")["items"]}[
                "Heat 1995"
            ] == "disapprove"
            assert not errors
            browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=5)


def test_votes_refused_for_permission_are_requeued_as_a_group(tmp_path, monkeypatch):
    from playwright.sync_api import expect, sync_playwright

    workspace, server, thread, base = serve(tmp_path, monkeypatch)
    journal = workspace.community
    rows = [{"hash": h, "title": t} for h, t in zip(HASHES[:2], TITLES[:2], strict=True)]
    queued = journal.queue_votes("42", journal.trust_candidates("42", rows), "approve", "")
    assert queued == {"queued": 2, "skipped": 0, "not_queued": []}
    journal.settings("42", {**deepcopy(DEFAULTS), "enabled": True})
    shift = [0.0]
    journal.clock = lambda: time.time() + shift[0]
    for _ in rows:
        shift[0] += 61  # past the interval between two votes
        journal.observe("42", {**observation(), "candidates": journal.discovered_torrents("42")})
        command = journal.claim("42")
        assert command
        journal.receipt("42", {**command, "outcome": "refused", "reason": "permission"})
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={"width": 1280, "height": 900}, locale="en-US")
            frame = open_community(page, base)
            expect(frame.locator("#requeue-line")).to_contain_text("2 vote(s) refused")
            frame.get_by_role("button", name="Requeue votes refused for permission").click()
            expect(frame.locator("#drawer")).to_contain_text("Requeue · 2 torrents")
            assert {i["state"] for i in journal.state("42")["items"]} == {"refused"}
            frame.locator("#drawer").get_by_role("button", name="Queue 2 vote(s)").click()
            expect(frame.locator("#requeue-line")).to_have_count(0)
            assert {i["state"] for i in journal.state("42")["items"]} == {"queued"}
            browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=5)


@pytest.mark.parametrize("size", [(1280, 900), (390, 844)], ids=["desktop", "phone"])
def test_recent_torrents_wait_and_a_full_waitlist_says_what_it_left(tmp_path, monkeypatch, size):
    from playwright.sync_api import expect, sync_playwright

    ages = dict(zip(HASHES, (30, 12, 5, 1), strict=True))
    live = [
        {"hash": h, "title": t, "seeding_time": ages[h] * 86400}
        for h, t in zip(HASHES, TITLES, strict=True)
    ]
    monkeypatch.setattr("torrentlinker.trust_votes.seeding_candidates", lambda *a: (live, []))
    monkeypatch.setattr("torrentlinker.community.MAX_ITEMS", 2)
    workspace, server, thread, base = serve(tmp_path, monkeypatch)
    shots = os.getenv("TL_WEB_SCREENSHOTS")
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={"width": size[0], "height": size[1]}, locale="en-US")
            page.set_default_timeout(8000)
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            frame = open_community(page, base)
            heat = frame.locator(".torrent-line", has_text="Heat 1995")
            expect(heat).to_contain_text("Vote possible in 2 d")
            expect(heat.locator("input")).to_be_disabled()
            frame.locator(f'[id="pick-{HASHES[0]}"]').check()
            frame.get_by_role("button", name="Select all (3)").click()
            if shots:
                page.screenshot(path=f"{shots}/votes-list-{size[0]}.png")
            frame.get_by_role("button", name="Approve", exact=True).click()
            frame.locator("#drawer").get_by_role("button", name="Queue 3 vote(s)").click()
            left = frame.locator("#left-out")
            expect(left).to_contain_text("Waitlist full")
            # The one seeded for longest is the one left for later.
            expect(left.locator("li")).to_have_text(["Alien 1979"])
            queued = [i["title"] for i in workspace.community.state("42")["items"]]
            assert queued == ["Blade Runner 2049", "Arrival 2016"]
            if shots:
                page.screenshot(path=f"{shots}/votes-left-{size[0]}.png")
            frame.get_by_role("button", name="Close").click()
            frame.get_by_role("button", name="Community settings").click()
            delay = frame.get_by_label("Days seeded before a vote")
            expect(delay).to_have_value("3")
            if shots:
                page.screenshot(path=f"{shots}/votes-settings-{size[0]}.png")
            delay.fill("1")
            frame.get_by_role("button", name="Save settings").click()
            expect(heat.locator("input")).to_be_enabled()
            assert workspace.community.state("42")["settings"]["vote_delay_days"] == 1
            assert not errors
            browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=5)
