"""Explorer lists the affected client torrents across the entire selection."""

import os
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from tests.file_features import FILES_ON
from tests.shell_support import shell_navigate
from tests.test_app_shell_browser import sign_in
from tests.test_toast_errors_browser import serve
from torrentlinker.config import Settings
from torrentlinker.file_annotations import annotate

pytestmark = pytest.mark.skipif(os.getenv("TL_WEB_BROWSER") != "1", reason="opt-in browser test")


def test_bulk_move_lists_each_torrent_once_per_client(tmp_path):
    from playwright.sync_api import sync_playwright

    root = Path("/source")
    entries = [{"name": n, "dir": False, "size": 1, "modified": 1} for n in ("a", "b", "c")]
    seeds = []
    for file, client, torrent, title in (
        ("a", "one", "aa", "First"),
        ("a", "one", "bb", "Second"),
        ("b", "one", "aa", "First"),
        ("b", "two", "aa", "Other client"),
        ("c", "two", "cc", "Single"),
    ):
        seeds.append((root / file, dict(client=client, client_id=client, hash=torrent, name=title)))
    annotate(root, entries, [], seeds)

    def browse(route):
        path = parse_qs(urlsplit(route.request.url).query).get("path", [None])[0]
        if path is None:
            route.fulfill(json={"roots": [str(root), "/target"]})
        else:
            route.fulfill(json={"path": path, "entries": entries if path == str(root) else []})

    Settings(feature_choices=FILES_ON).save(tmp_path / "config" / "settings.json")
    server, thread, base = serve(tmp_path)
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page(locale="en-US")
            page.route("**/api/files/browse*", browse)
            sign_in(page, base)
            shell_navigate(page, "files")
            panel = page.frame_locator("#files-frame")
            for n in ("a", "b", "c"):
                panel.locator(f'[data-n="{n}"]').click(modifiers=["Control"])
            panel.locator('[data-f="move"]').click()
            panel.locator("#dialog .note").last.locator(".info").click()
            details = panel.locator("#tl-tip").inner_text()
            for name in ("First (one)", "Second (one)", "Other client (two)", "Single (two)"):
                assert details.count(name) == 1, details
            browser.close()
    finally:
        server.should_exit = True
        thread.join(5)


def test_member_queue_loads_without_requesting_the_owner_journal(tmp_path):
    from playwright.sync_api import expect, sync_playwright

    Settings(feature_choices=FILES_ON).save(tmp_path / "config" / "settings.json")
    server, thread, base = serve(tmp_path)
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page()
            journal = []
            page.route(
                "**/api/files/journal",
                lambda route: (journal.append(route.request.url), route.fulfill(status=403)),
            )
            page.route(
                "**/api/files/tasks",
                lambda route: route.fulfill(
                    json={
                        "owner": False,
                        "tasks": [
                            {
                                "id": "mine",
                                "kind": "move",
                                "actor": "member",
                                "state": "running",
                                "created": 0,
                                "items": [],
                            }
                        ],
                    }
                ),
            )
            sign_in(page, base)
            shell_navigate(page, "files")
            panel = page.frame_locator("#files-frame")
            panel.locator('[data-tab="tasks"]').click()
            expect(panel.locator('[data-cancel="mine"]')).to_be_visible()
            assert journal == []
            browser.close()
    finally:
        server.should_exit = True
        thread.join(5)
