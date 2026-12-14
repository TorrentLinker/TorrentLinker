"""Opt-in browser coverage of Search, the download queue and the RSS editor with an imported
Indexer beside c411 (ADR-0032, #278). A fake c411 and a fake Torznab stand behind net.client."""

import os
import socket
import threading
from pathlib import Path

import httpx
import pytest

from tests.shell_support import shell_navigate, wait_for_server
from tests.test_indexers_everywhere import KEY, DownloadingClient, Nebula, route

pytestmark = pytest.mark.skipif(os.getenv("TL_WEB_BROWSER") != "1", reason="opt-in browser test")


def serve(tmp_path, monkeypatch):
    import uvicorn

    from tests.test_send import release
    from torrentlinker.config import IndexerSettings
    from torrentlinker.domain import Torrent
    from torrentlinker.torrent_meta import read_torrent
    from torrentlinker.web.app import create_app

    data = release(tmp_path)
    nebula = Nebula(data, read_torrent(data).infohash)
    route(monkeypatch, nebula, [])
    root = tmp_path / "media"
    root.mkdir()
    (root / "existing.epub").write_bytes(b"book")
    client = DownloadingClient()
    client.by_hash["a" * 40] = Torrent(
        "a" * 40, "Existing", Path("/downloads"), files={"existing.epub": 4}
    )
    app = create_app(
        tmp_path / "config",
        password="test-password-long",
        connector=lambda *a: client,
        roots=(root,),
        monitor_verifications=False,
    )
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    wait_for_server(server, thread)
    base = f"http://127.0.0.1:{port}"
    with httpx.Client(base_url=base, headers={"X-TorrentLinker": "1"}) as setup:
        assert setup.post("/api/login", json={"password": "test-password-long"}).status_code == 200
        setup.post(
            "/api/setup/client", json={"client": "qbittorrent", "host": "https://box.example"}
        )
        saved = setup.post(
            "/api/setup/indexer", json={"url": "https://c411.org/api", "api_key": "private-key"}
        )
        assert saved.status_code == 200, saved.text
        folder = setup.post(
            "/api/setup/folder",
            json={"local": str(root), "client_path": "/downloads", "purpose": "download"},
        )
        assert folder.status_code == 200, folder.text
    held = app.state.agent_service.setup
    held.settings.indexers.append(
        IndexerSettings(
            url="https://nebula.example/api", id="nebula", name="Nebula", source="prowlarr"
        )
    )
    held.secrets.update({"indexer-key-nebula": KEY})
    return server, base, nebula


def open_app(playwright, base, view, locale="en-US"):
    browser = playwright.chromium.launch()
    page = browser.new_page(viewport={"width": 1280, "height": 900}, locale=locale)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(base + "/")
    page.locator("#login-password").fill("test-password-long")
    page.locator("#login-form button").click()
    shell_navigate(page, view)
    return browser, page, errors


def test_search_chooses_indexers_badges_each_result_and_queues_one(tmp_path, monkeypatch):
    from playwright.sync_api import expect, sync_playwright

    server, base, nebula = serve(tmp_path, monkeypatch)
    try:
        with sync_playwright() as playwright:
            browser, page, errors = open_app(playwright, base, "search")
            panel = page.frame_locator("#search-frame")
            chips = panel.locator("#search-trackers")
            expect(chips.locator(".label")).to_have_text("INDEXERS")
            expect(chips.locator("[data-tracker=c411]")).to_contain_text("c411")
            expect(chips.locator("[data-tracker=nebula]")).to_contain_text("Nebula (Prowlarr)")
            expect(chips.locator("[data-tracker=nebula]")).to_have_attribute(
                "aria-pressed", "false"
            )
            chips.locator("[data-tracker=nebula]").click()
            panel.locator("#search-query").fill("film")
            panel.locator("#search-form .primary").click()
            rows = panel.locator("#search-table .sr-row")
            expect(rows).to_have_count(3)
            expect(rows.locator(".tag.tracker.c411")).to_have_count(2)
            expect(rows.locator(".tag.tracker.nebula")).to_have_count(1)
            expect(rows.locator(".tag.tracker.nebula")).to_have_text("Nebula")
            expect(panel.locator("#search-summary")).to_have_text("3 results · c411 2 · Nebula 1")
            expect(panel.locator("#search-unavailable")).to_contain_text("Not on the Indexers")
            # Hold the reply from an older search while a new selection wins.
            summary = panel.locator("#search-summary")
            summary.evaluate("""async (summary) => {
                const send = await window.searchTransport;
                let oldJob;
                const held = new Promise(resolve => { window.releaseOldSearch = resolve; });
                window.searchTransport = async (action, body) => {
                    const reply = await send(action, body);
                    if (action === "job" && body.kind === "search" && !oldJob) oldJob = reply.job;
                    const isOld = action === "job-status" && body.job === oldJob;
                    if (isOld && reply.status === "completed") {
                        summary.dataset.olderReady = "true";
                        await held;
                    }
                    return reply;
                };
                window.olderSearch = runSearch();
            }""")
            expect(summary).to_have_attribute("data-older-ready", "true", timeout=10000)
            # c411 off: only the Indexer's rows stay.
            chips.locator("[data-tracker=c411]").click()
            expect(rows).to_have_count(1)
            expect(panel.locator("#search-summary")).to_have_text("1 results · Nebula 1")
            # Queue the Indexer's result; the queue shows where it comes from.
            rows.first.locator("input[type=checkbox]").check()
            summary.evaluate("() => { window.releaseOldSearch(); return window.olderSearch; }")
            expect(summary).to_have_text("1 results · Nebula 1")
            expect(rows.first.locator("input[type=checkbox]")).to_be_checked()
            panel.locator("#queue-search").click()
            expect(panel.locator("#search-tab-queue")).to_contain_text("(1)")
            panel.locator("#search-tab-queue").click()
            queue = panel.locator("#queue-table")
            expect(queue).to_contain_text("Film.2020.1080p.Nebula")
            expect(queue.locator(".tag.tracker.nebula")).to_have_text("Nebula")
            assert not errors
            browser.close()
    finally:
        server.should_exit = True


def test_the_rss_editor_lists_every_indexer_and_requires_a_title_for_a_query_only_one(
    tmp_path, monkeypatch
):
    from playwright.sync_api import expect, sync_playwright

    server, base, nebula = serve(tmp_path, monkeypatch)
    try:
        with sync_playwright() as playwright:
            browser, page, errors = open_app(playwright, base, "feeds")
            frame = page.frame_locator("#feeds-frame")
            frame.locator("#feeds-empty").get_by_role("button", name="New subscription").click()
            editor = frame.locator("#dialog-content")
            source = editor.get_by_label("Source", exact=True)
            expect(source).to_have_value("c411")
            expect(source.locator("option")).to_have_text(["c411", "Nebula (Prowlarr)"])
            expect(editor.locator(".feed-field.needed")).to_have_count(0)
            source.select_option("nebula")
            expect(editor.locator(".feed-field.needed")).to_have_count(1)
            editor.get_by_label("Title contains", exact=True).fill("film")
            expect(frame.locator(".feed-strip").first).to_contain_text(
                "1 of 1 releases", timeout=15000
            )
            editor.get_by_label("Title contains", exact=True).fill("")
            editor.get_by_role("button", name="Save").click()
            expect(frame.locator("[role=alert]").first).to_contain_text("has no feed")
            assert not errors
            browser.close()
    finally:
        server.should_exit = True
