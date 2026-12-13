from fastapi.testclient import TestClient

from tests.test_web_jobs import Client, login
from torrentlinker.web.app import create_app

HEADERS = {"X-TorrentLinker": "1"}
SERVER = "81713648d1d34a10b432268e74ec71db"
USER = "b3e54068cf714155809154d839d98be5"


def test_jellyfin_first_login_requires_owner_approval(tmp_path, monkeypatch):
    app = create_app(
        tmp_path,
        members_enabled=True,
        password="test-password-long",
        connector=lambda *args: Client(),
    )
    store = app.state.jellyfin_members
    monkeypatch.setattr(store, "address", lambda: "https://jellyfin.invalid")
    monkeypatch.setattr(store, "server_id", lambda url: SERVER)
    monkeypatch.setattr(
        store, "authenticate", lambda url, name, password: (SERVER, USER, "Camille")
    )
    credentials = {"provider": "jellyfin", "login": "camille", "password": "example"}
    member = TestClient(app)
    with TestClient(app) as owner:
        assert member.post("/api/login", json=credentials, headers=HEADERS).status_code == 404
        login(owner)
        assert owner.post(
            "/api/members/jellyfin/settings", json={"enabled": True}, headers=HEADERS
        ).is_success
        for _ in range(2):
            pending = member.post("/api/login", json=credentials, headers=HEADERS)
            assert pending.status_code == 202
            assert pending.json() == {"pending": True}
            assert "tl_session" not in member.cookies
        state = owner.get("/api/members/jellyfin/state").json()
        assert state["pending"] == [{"id": USER, "name": "Camille"}]
        approved = owner.post(
            "/api/members/jellyfin/review", json={"id": USER, "approve": True}, headers=HEADERS
        )
        assert approved.is_success
        assert member.post("/api/login", json=credentials, headers=HEADERS).json() == {"ok": True}
        assert "tl_session" in member.cookies
        assert member.get("/api/members/jellyfin/state").status_code == 403


def test_owner_approves_jellyfin_request_from_users_in_browser(tmp_path, monkeypatch):
    import os
    import socket
    import threading

    import pytest
    import uvicorn

    if os.getenv("TL_WEB_BROWSER") != "1":
        pytest.skip("opt-in browser test")
    from playwright.sync_api import expect, sync_playwright

    from tests.shell_support import shell_navigate, wait_for_server
    from tests.test_web_plan_execution import prepared

    config, setup, _, _ = prepared(tmp_path)
    app = create_app(
        config,
        members_enabled=True,
        password="test-password-long",
        service_override=setup,
        monitor_verifications=False,
    )
    store = app.state.jellyfin_members
    monkeypatch.setattr(store, "address", lambda: "http://jellyfin.invalid")
    monkeypatch.setattr(store, "server_id", lambda url: SERVER)
    monkeypatch.setattr(
        store, "authenticate", lambda url, user, password: (SERVER, USER, "Camille")
    )
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        service = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        worker = threading.Thread(target=service.run, kwargs={"sockets": [sock]}, daemon=True)
        worker.start()
        try:
            wait_for_server(service, worker)
            url = f"http://127.0.0.1:{sock.getsockname()[1]}"
            with sync_playwright() as pw:
                browser = pw.chromium.launch()
                owner = browser.new_page(locale="en-US")
                owner.goto(url)
                owner.get_by_role("button", name="I am the owner").click()
                owner.get_by_label("Server password").fill("test-password-long")
                owner.locator("#login-form button.primary").click()
                shell_navigate(owner, "setup")
                users = owner.frame_locator("#settings-frame")
                users.get_by_role("button", name="Users", exact=True).click()
                toggle = users.get_by_label("Allow members to sign in with Jellyfin")
                with owner.expect_response(
                    lambda r: r.url.endswith("/api/members/jellyfin/settings")
                ):
                    toggle.check()
                member = browser.new_page(locale="en-US")
                member.goto(url)
                member.get_by_role("button", name="Sign in with Jellyfin").click()
                member.get_by_label("Jellyfin username").fill("Camille")
                member.get_by_label("Jellyfin password").fill("example")
                member.locator("#login-form button.primary").click()
                expect(member.locator("#login-error")).to_contain_text("approval")
                owner.reload()
                shell_navigate(owner, "setup")
                users.get_by_role("button", name="Users", exact=True).click()
                users.get_by_role("button", name="Approve", exact=True).click()
                expect(users.get_by_role("heading", name="Camille")).to_be_visible()
                member.get_by_label("Jellyfin password").fill("example")
                member.locator("#login-form button.primary").click()
                expect(member.locator("#workspace")).to_be_visible()
                browser.close()
        finally:
            service.should_exit = True
            worker.join(timeout=5)
