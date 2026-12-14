"""Owners open c411 proposals from Notifications. Members see their own notices."""

import os
import socket
import threading
import time

import pytest

from tests.test_c411_replacements import deleted, superseded
from tests.test_web_plan_execution import prepared
from torrentlinker.accounts import Permission
from torrentlinker.c411_replacements import parse
from torrentlinker.web.app import create_app

pytestmark = pytest.mark.skipif(os.getenv("TL_WEB_BROWSER") != "1", reason="opt-in browser test")


@pytest.fixture
def notice_server(tmp_path):
    import uvicorn

    config, setup, _, _ = prepared(tmp_path)
    app = create_app(
        config,
        members_enabled=True,
        password="owner-password-test",
        service_override=setup,
        monitor_verifications=False,
    )
    lea = app.state.accounts.create(
        "Lea", "lea", {Permission.REQUEST}, password="lea-password-test"
    )
    saved = [
        parse(deleted(101, "a" * 40)),
        parse(deleted(102, "b" * 40)),
        parse(superseded(103, "c" * 40, "d" * 40)),
    ]
    setup.store.save_c411_notifications("42040", time.time() - 10, saved)
    app.state.notifications.emit("owner", "locked", "Fixture sign-in notice", "locked")
    app.state.notifications.emit(lea, "accepted", "Private film", "accepted")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        worker = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        worker.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started and time.monotonic() < deadline:
                time.sleep(0.02)
            assert server.started
            yield f"http://127.0.0.1:{sock.getsockname()[1]}"
        finally:
            server.should_exit = True
            worker.join(timeout=10)


def open_notices(browser, url, *, language, login=""):
    page = browser.new_page(viewport={"width": 1400, "height": 1000}, locale=language)
    page.add_init_script(f"localStorage.setItem('tl-language', '{language[:2]}')")
    response = page.request.post(
        url + "/api/login",
        headers={"X-TorrentLinker": "1"},
        data={"password": (login or "owner") + "-password-test", "login": login},
    )
    assert response.ok
    notices = page.request.get(url + "/api/notifications")
    assert notices.ok
    page.goto(url + "/#/notifications")
    return page


@pytest.mark.parametrize(
    ("language", "title", "summary", "button"),
    [
        (
            "fr-FR",
            "Remplacements c411",
            "2 torrents retirés · 1 nouvelle version",
            "Voir les propositions",
        ),
        ("en-US", "c411 replacements", "2 torrents removed · 1 new version", "View proposals"),
    ],
)
def test_owner_opens_all_clients_c411_proposals(notice_server, language, title, summary, button):
    from playwright.sync_api import expect, sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            page = open_notices(browser, notice_server, language=language)
            view = page.locator("#view-notifications")
            expect(view.get_by_role("heading", name="Fixture sign-in notice")).to_be_visible()
            card = view.locator('[data-notice-kind="c411-replacements"]')
            expect(card.get_by_role("heading", name=title)).to_be_visible()
            expect(card.locator("p")).to_have_text(summary)
            expect(view.locator("section.card h3")).to_have_text(["Fixture sign-in notice", title])
            selector = page.frame_locator("#shell-header-frame").locator("#target-client")
            assert selector.input_value() != "all"
            card.get_by_role("button", name=button, exact=True).click()
            expect(page.locator("#view-torrents")).to_be_visible()
            expect(selector).to_have_value("all")
            selected = page.frame_locator("#torrents-frame").locator("#tab-repl")
            expect(selected).to_have_attribute("aria-selected", "true")
            expect(selected).to_contain_text(title)
        finally:
            browser.close()


def test_member_only_gets_their_private_notice(notice_server):
    from playwright.sync_api import expect, sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            page = open_notices(browser, notice_server, language="en-US", login="lea")
            notices = page.request.get(notice_server + "/api/notifications").json()["notices"]
            assert [n["title"] for n in notices] == ["Private film"]
            view = page.locator("#view-notifications")
            expect(view.locator("section.card h3")).to_have_text(["Private film"])
            expect(view.get_by_role("button", name="View proposals")).to_have_count(0)
        finally:
            browser.close()
