"""Paramètres → Fonctionnalités: a switch removes a page from the menu and brings it back."""

import os
import socket
import threading
import time

import pytest

from tests.shell_support import shell_navigate
from torrentlinker.web.app import create_app

pytestmark = pytest.mark.skipif(os.getenv("TL_WEB_BROWSER") != "1", reason="opt-in browser test")


def serve(tmp_path):
    import uvicorn

    root, config = tmp_path / "root", tmp_path / "config"
    root.mkdir()
    app = create_app(
        config, password="test-password-long", roots=(root,), monitor_verifications=False
    )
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
    return server, thread, f"http://127.0.0.1:{port}/"


def open_features(page, base):
    page.goto(base)
    page.locator("#login-password").fill("test-password-long")
    page.locator("#login-form button").click()
    shell_navigate(page, "setup")
    settings = page.frame_locator("#settings-frame")
    settings.locator("#settings-navigation button", has_text="Features").click()
    return settings, page.frame_locator("#shell-navigation-frame")


def row(settings, name):
    return settings.locator(f"label.feature-row:has(b:text-is('{name}')) input")


@pytest.mark.parametrize("size", [(1280, 900), (390, 844)], ids=["desktop", "phone"])
def test_a_switch_hides_a_page_and_its_dependants_and_brings_them_back(tmp_path, monkeypatch, size):
    from playwright.sync_api import expect, sync_playwright

    monkeypatch.delenv("TL_WEB_FEATURES_OFF", raising=False)
    server, thread, base = serve(tmp_path)
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={"width": size[0], "height": size[1]}, locale="en-US")
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            settings, menu = open_features(page, base)
            wide = size[0] > 900
            names = menu.locator("#pages button") if wide else menu.locator("#page-select option")
            expect(row(settings, "Search")).to_be_checked()
            expect(names.filter(has_text="Search")).to_have_count(1)
            row(settings, "Search").uncheck()
            expect(names.filter(has_text="Search")).to_have_count(0)
            row(settings, "Search").check()
            expect(names.filter(has_text="Search")).to_have_count(1)
            # Files starts off here; turning it on shows its page, off again removes it.
            expect(row(settings, "Files")).not_to_be_checked()
            expect(names.filter(has_text="Files")).to_have_count(0)
            row(settings, "Files").check()
            expect(names.filter(has_text="Files")).to_have_count(1)
            row(settings, "Files").uncheck()
            expect(names.filter(has_text="Files")).to_have_count(0)
            # Hiding Community removes Zen's tab as well.
            row(settings, "Community").uncheck()
            expect(page.locator("#zen-community-tab")).to_be_hidden()
            row(settings, "Community").check()
            assert not errors
            browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=5)


def test_a_feature_locked_by_the_server_cannot_be_turned_on(tmp_path, monkeypatch):
    from playwright.sync_api import expect, sync_playwright

    monkeypatch.setenv("TL_WEB_FEATURES_OFF", "files")
    server, thread, base = serve(tmp_path)
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={"width": 1280, "height": 900}, locale="en-US")
            settings, _ = open_features(page, base)
            for name in ("Files", "Organisation", "Ranger and Auto", "Disks"):
                expect(row(settings, name)).to_be_disabled()
            expect(settings.locator("label.feature-row", has_text="Files").first).to_contain_text(
                "Locked by the server"
            )
            expect(row(settings, "Search")).to_be_enabled()
            browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=5)
