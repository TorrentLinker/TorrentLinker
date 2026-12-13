"""Shared owner Settings drafts and secret handling in an actual browser."""

import os
import socket
import threading
import time
from dataclasses import replace

import pytest

from tests.shell_support import settings_tab, shell_navigate
from tests.test_web_plan_execution import prepared
from torrentlinker.web.app import create_app

pytestmark = pytest.mark.skipif(os.getenv("TL_WEB_BROWSER") != "1", reason="opt-in browser test")


@pytest.mark.parametrize("configured", [True, False])
def test_connection_drafts_survive_section_changes_and_failed_save(
    tmp_path, configured, monkeypatch
):
    import uvicorn
    from playwright.sync_api import expect, sync_playwright

    config, setup, client, _ = prepared(tmp_path)
    monkeypatch.setattr(client, "check", lambda: "fixture-client", raising=False)
    setup.configured = configured
    if not configured:
        setup.marker.unlink(missing_ok=True)
    setup.secrets.update({"tmdb-api-key": "private-existing-key"})
    app = create_app(
        config, password="test-password-long", service_override=setup, monitor_verifications=False
    )
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        worker = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        worker.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(0.02)
            with sync_playwright() as pw:
                browser = pw.chromium.launch()
                page = browser.new_page(viewport={"width": 1280, "height": 900}, locale="en-US")
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(f"http://127.0.0.1:{listener.getsockname()[1]}/")
                assert not errors
                page.locator("#login-password").fill("test-password-long")
                page.locator("#login-form button").click()
                shell_navigate(page, "setup")
                panel = page.frame_locator("#settings-frame")
                settings_tab(panel, "Clients").click(timeout=5000)
                name = panel.get_by_label("Client name", exact=True)
                expect(name).to_be_visible(timeout=5000)
                # Navigate within Settings while the host refresh is still in flight.
                pending_setup = []
                page.evaluate("""() => {
                    const refresh = refreshSetup;
                    window.fixtureSetupDone = false;
                    refreshSetup = async () => {
                        await refresh(); window.fixtureSetupDone = true;
                    };
                }""")
                page.route(
                    "**/api/setup?*", lambda route: pending_setup.append((route, route.fetch()))
                )
                shell_navigate(page, "setup")
                for _ in range(100):
                    if pending_setup:
                        break
                    page.wait_for_timeout(20)
                assert pending_setup
                panel.get_by_role("button", name="General", exact=True).click()
                page.wait_for_function("() => state.settingsSection === 'general'")
                pending_setup[0][0].fulfill(response=pending_setup[0][1])
                page.wait_for_function("() => window.fixtureSetupDone")
                assert page.evaluate("state.settingsSection") == "general"
                page.unroute("**/api/setup?*")
                panel.get_by_role("button", name="Connections", exact=True).click()
                name.fill("Studio draft")
                panel.get_by_role("button", name="General", exact=True).click()
                panel.get_by_role("button", name="Connections", exact=True).click()
                expect(name).to_have_value("Studio draft")
                settings_tab(panel, "Services").click()
                secret = panel.get_by_label("TMDb API key", exact=True)
                expect(secret).to_have_value("••••••••")
                secret.fill("replacement-key")
                page.route(
                    "**/api/settings/connections",
                    lambda route: route.fulfill(
                        status=409,
                        content_type="application/json",
                        body='{"detail":"Wait for active jobs before changing settings."}',
                    ),
                )
                panel.get_by_role("button", name="Save", exact=True).click()
                expect(panel.locator("#settings-error")).to_contain_text("Wait for active jobs")
                expect(secret).to_have_value("replacement-key")
                settings_tab(panel, "Clients").click()
                expect(name).to_have_value("Studio draft")
                settings_tab(panel, "Services").click()
                page.unroute("**/api/settings/connections")
                panel.get_by_role("button", name="Save", exact=True).click()
                expect(panel.locator("#settings-status")).to_contain_text("Settings saved")
                expect(secret).to_have_value("••••••••")
                settings_tab(panel, "Clients").click()
                assert setup.configured
                if not configured:
                    assert setup.marker.read_text() == "connected"
                page.reload()
                shell_navigate(page, "setup")
                settings_tab(panel, "Clients").click()
                expect(name).to_have_value("Studio draft")
                assert "private-existing-key" not in panel.locator("body").inner_text()
                panel.get_by_label("New client name", exact=True).fill("Seedbox")
                panel.get_by_role("button", name="Add client", exact=True).click()
                card = panel.locator(".client-card").filter(has_text="Seedbox")
                expect(card).to_be_visible()
                card.get_by_role("button", name="Make default", exact=True).click()
                expect(card).to_contain_text("Default")
                if configured:
                    second = next(
                        p.id for p in setup.settings.client_profiles if p.name == "Seedbox"
                    )
                    panel.get_by_role("button", name="Connections", exact=True).click()
                    stale_save = panel.get_by_role(
                        "button", name="Save", exact=True
                    ).element_handle()
                    pending = []

                    def delay_client(route):
                        pending.append((route, route.fetch()))

                    pattern = f"**/api/settings?client_id={second}"
                    page.route(pattern, delay_client)
                    page.frame_locator("#shell-header-frame").locator(
                        "#target-client"
                    ).select_option(second)
                    expect(panel.locator("#settings-body")).to_have_text("Loading Settings…")
                    for _ in range(100):
                        if pending:
                            break
                        page.wait_for_timeout(20)
                    assert pending
                    stale_save.evaluate("button => button.click()")
                    expect(
                        panel.get_by_role("alert").filter(has_text="Wait for the selected client")
                    ).to_be_visible()
                    assert setup.settings.profile(second).name == "Seedbox"
                    pending[0][0].fulfill(response=pending[0][1])
                    expect(panel.get_by_label("Client name", exact=True)).to_have_value("Seedbox")
                    page.unroute(pattern, delay_client)
                    refreshes = []

                    def record_refresh(req):
                        if req.method == "POST" and req.url.endswith("/api/jobs"):
                            body = req.post_data_json
                            if body["kind"] == "refresh":
                                refreshes.append(body["client_id"])

                    page.on("request", record_refresh)
                    page.frame_locator("#shell-header-frame").locator(
                        "#target-client"
                    ).select_option("default")
                    expect(panel.get_by_label("Client name", exact=True)).to_have_value(
                        "Studio draft"
                    )
                    settings_tab(panel, "Clients").click()
                page.once("dialog", lambda dialog: dialog.accept())
                card.get_by_role("button", name="Remove client", exact=True).click()
                expect(panel.locator(".client-card")).to_have_count(1)
                if configured:
                    expect(
                        page.frame_locator("#shell-header-frame").locator("#target-client")
                    ).to_be_enabled()
                    assert not refreshes, (
                        "Switching profiles in Settings must allow immediate edits"
                    )
                    page.remove_listener("request", record_refresh)
                panel.get_by_role("button", name="General", exact=True).click()
                panel.get_by_label("Theme", exact=True).select_option("light")
                panel.get_by_label("Media interface", exact=True).select_option("focus")
                panel.get_by_role("button", name="Save", exact=True).click()
                expect(panel.locator("#settings-status")).to_contain_text("Settings saved")
                expect(panel.locator("html")).to_have_attribute("data-theme", "light")
                panel.get_by_role("button", name="Search & Matching", exact=True).click()
                panel.get_by_label("Ignored Files", exact=True).fill("*.nfo\n*.txt")
                panel.get_by_role("button", name="Save", exact=True).click()
                expect(panel.locator("#settings-status")).to_contain_text("Settings saved")
                panel.get_by_role("button", name="Zen", exact=True).click()
                panel.get_by_label("Seed hours per day", exact=True).fill("12")
                panel.get_by_role("button", name="Save", exact=True).click()
                expect(panel.locator("#settings-status")).to_contain_text("Settings saved")
                page.reload()
                shell_navigate(page, "setup")
                panel.get_by_role("button", name="Zen", exact=True).click()
                expect(panel.get_by_label("Seed hours per day", exact=True)).to_have_value("12")
                # Changes made elsewhere refresh clean sections; edited drafts survive reopening.
                shell_navigate(page, "torrents")
                setup.settings.zen = replace(setup.settings.zen, seed_hours=13)
                setup.save()
                shell_navigate(page, "setup")
                panel.get_by_role("button", name="Zen", exact=True).click()
                expect(panel.get_by_label("Seed hours per day", exact=True)).to_have_value("13")
                panel.get_by_label("Seed hours per day", exact=True).fill("9")
                shell_navigate(page, "torrents")
                setup.settings.zen = replace(setup.settings.zen, seed_hours=18)
                setup.save()
                shell_navigate(page, "setup")
                panel.get_by_role("button", name="Zen", exact=True).click()
                expect(panel.get_by_label("Seed hours per day", exact=True)).to_have_value("9")
                for section in ("Library Folders", "Download Folders", "Client Paths"):
                    panel.locator("#settings-navigation").get_by_role(
                        "button", name=section, exact=True
                    ).click()
                    expect(panel.get_by_role("button", name="Browse…", exact=True)).to_be_visible()
                panel.locator("#settings-navigation").get_by_role(
                    "button", name="Assistant", exact=True
                ).click()
                expect(
                    panel.get_by_role("button", name="Add connection", exact=True)
                ).to_be_visible()
                panel.locator("#settings-navigation").get_by_role(
                    "button", name="Connections", exact=True
                ).click()
                settings_tab(panel, "Companion").click()
                expect(
                    panel.get_by_role("button", name="Save extension…", exact=True)
                ).to_be_visible()
                panel.locator("#settings-navigation").get_by_role(
                    "button", name="Agent access", exact=True
                ).click()
                expect(panel.locator("#agents-endpoint")).to_contain_text("mcp/")
                panel.get_by_role("button", name="New connection", exact=True).click()
                panel.locator("#agent-name").fill("Fixture agent")
                panel.get_by_role("button", name="Create connection", exact=True).click()
                expect(panel.locator("#agent-token")).not_to_have_value("")
                panel.locator("#settings-navigation").get_by_role(
                    "button", name="General", exact=True
                ).click()
                panel.locator("#settings-navigation").get_by_role(
                    "button", name="Agent access", exact=True
                ).click()
                expect(panel.locator("#agent-token-box")).to_be_hidden()
                expect(panel.locator("#agent-connections")).to_contain_text("Fixture agent")
                assert not errors
                browser.close()
        finally:
            server.should_exit = True
            worker.join(10)


def test_clear_secrets_before_agent_settings_script_loads():
    """Host navigation can arrive between the deferred Settings scripts."""
    from pathlib import Path

    from playwright.sync_api import expect, sync_playwright

    static = Path(__file__).parents[1] / "src/torrentlinker/web/static/settings"
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.set_content(
            '<div id="agent-token-box"><input id="agent-token" value="temporary"></div>'
        )
        page.add_script_tag(path=str(static / "view.js"))
        page.evaluate("""window.dispatchEvent(new MessageEvent('message', {
            source: window, origin: location.origin, data: {type: 'settings-clear-secrets'}
        }))""")
        assert not errors, errors
        expect(page.locator("#agent-token")).to_have_value("")
        expect(page.locator("#agent-token-box")).to_be_hidden()
        page.add_script_tag(path=str(static / "agents.js"))
        assert page.evaluate("agentTokenGeneration") == 1
        browser.close()


def test_saved_secrets_show_a_mask_and_the_eye_reveals_them_and_extra_keys_edit_one_by_one(
    tmp_path,
):
    import uvicorn
    from playwright.sync_api import expect, sync_playwright

    config, setup, _, _ = prepared(tmp_path)
    setup.secrets.update(
        {
            "tmdb-api-key": "private-existing-key",
            "indexer-extra-key-1": "extra-one",
            "indexer-extra-key-2": "extra-two",
        }
    )
    app = create_app(
        config, password="test-password-long", service_override=setup, monitor_verifications=False
    )
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        worker = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        worker.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(0.02)
            with sync_playwright() as pw:
                browser = pw.chromium.launch()
                page = browser.new_page(viewport={"width": 1280, "height": 900}, locale="en-US")
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(f"http://127.0.0.1:{listener.getsockname()[1]}/")
                page.locator("#login-password").fill("test-password-long")
                page.locator("#login-form button").click()
                shell_navigate(page, "setup")
                panel = page.frame_locator("#settings-frame")
                settings_tab(panel, "Services").click()
                tmdb = panel.get_by_label("TMDb API key", exact=True)
                expect(tmdb).to_have_value("••••••••")
                expect(tmdb).to_have_attribute("type", "password")
                assert "private-existing-key" not in panel.locator("body").inner_text()
                panel.get_by_role("button", name="Show TMDb API key", exact=True).click()
                expect(tmdb).to_have_value("private-existing-key")
                expect(tmdb).to_have_attribute("type", "text")
                panel.get_by_role("button", name="Hide TMDb API key", exact=True).click()
                expect(tmdb).to_have_value("••••••••")
                # Typing replaces the mask; emptying the field keeps the saved key.
                tmdb.click()
                page.keyboard.type("typed")
                expect(tmdb).to_have_value("typed")
                tmdb.fill("")
                tmdb.blur()
                expect(tmdb).to_have_value("••••••••")
                # Each saved additional key is its own field.
                settings_tab(panel, "c411").click()
                first = panel.get_by_label("Additional API key 1", exact=True)
                second = panel.get_by_label("Additional API key 2", exact=True)
                expect(first).to_have_value("••••••••")
                expect(second).to_have_value("••••••••")
                panel.get_by_role("button", name="Show additional API key 2", exact=False).click()
                expect(second).to_have_value("extra-two")
                panel.get_by_role("button", name="Remove additional API key 1").click()
                expect(panel.get_by_label("Additional API key 2", exact=True)).to_have_count(0)
                panel.get_by_role("button", name="Add an API key", exact=True).click()
                panel.get_by_label("Additional API key 2", exact=True).fill("extra-new")
                panel.get_by_role("button", name="Save", exact=True).click()
                expect(panel.locator("#settings-status")).to_contain_text("Settings saved")
                assert setup.extra_indexer_keys() == ["extra-two", "extra-new"]
                assert setup.secrets.get("tmdb-api-key") == "private-existing-key"
                # Every result is a toast, never reaching the real Indexer.
                answers = iter(
                    [
                        {"body": '{"ok":true,"categories":38,"keys":5}', "status": 200},
                        {"body": '{"detail":"Indexer test failed."}', "status": 400},
                    ]
                )
                page.route(
                    "**/api/settings/test/indexer",
                    lambda route: route.fulfill(content_type="application/json", **next(answers)),
                )
                test = panel.get_by_role("button", name="Test Indexer", exact=True)
                test.scroll_into_view_if_needed()
                test.click()
                done = panel.locator(".tl-toast.ok").filter(has_text="c411 Torznab responded")
                expect(done).to_have_text("c411 Torznab responded · 38 categories · 5 keys")
                expect(done).to_be_in_viewport()
                expect(test).to_be_enabled()
                test.click()
                failed = panel.locator(".tl-toast.bad").filter(has_text="Indexer test failed.")
                expect(failed).to_be_in_viewport()
                expect(failed).to_have_attribute("role", "alert")
                expect(failed.get_by_role("button", name="Close")).to_be_visible()
                failed.get_by_role("button", name="Close").click()
                expect(failed).to_have_count(0)
                # Save: busy label, then a toast in view whatever the scroll; a failure keeps edits.
                settings_tab(panel, "Clients").click()
                name = panel.get_by_label("Client name", exact=True)
                name.fill("Scrolled")
                save = panel.get_by_role("button", name="Save", exact=True)
                page.route(
                    "**/api/settings/connections",
                    lambda route: route.fulfill(
                        status=409,
                        content_type="application/json",
                        body='{"detail":"Wait for active jobs."}',
                    ),
                )
                save.click()
                failure = panel.locator(".tl-toast.bad").filter(has_text="Wait for active jobs.")
                expect(failure).to_be_in_viewport()
                expect(name).to_have_value("Scrolled")
                expect(save).to_be_enabled()
                expect(save).to_have_text("Save")
                page.unroute("**/api/settings/connections")
                save.click()
                saved = panel.locator(".tl-toast.ok").filter(has_text="Settings saved")
                expect(saved.first).to_be_in_viewport()
                assert not errors
                browser.close()
        finally:
            server.should_exit = True
            worker.join(timeout=5)


def test_connection_tabs_tr4ker_takes_over_an_indexer_and_the_companion_stays_honest(tmp_path):
    import uvicorn
    from playwright.sync_api import expect, sync_playwright

    from torrentlinker.config import IndexerSettings, Settings

    config, setup, _, _ = prepared(tmp_path)
    setup.settings.indexers.append(IndexerSettings(url="https://tr4ker.net/api", id="ab12cd34"))
    setup.secrets.update({Settings.indexer_secret("ab12cd34"): "OLD-KEY"})
    setup.save()
    app = create_app(
        config,
        password="test-password-long",
        service_override=setup,
        monitor_verifications=False,
        companion_dir=tmp_path / "managed",
        public_url="https://tl.example",
    )
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        worker = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        worker.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(0.02)
            with sync_playwright() as pw:
                browser = pw.chromium.launch()
                page = browser.new_page(viewport={"width": 1280, "height": 900}, locale="en-US")
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(f"http://127.0.0.1:{listener.getsockname()[1]}/")
                page.locator("#login-password").fill("test-password-long")
                page.locator("#login-form button").click()
                shell_navigate(page, "setup")
                panel = page.frame_locator("#settings-frame")
                expect(panel.get_by_role("tab")).to_have_count(6)
                nav = panel.locator("#settings-navigation button")
                expect(nav.first).to_have_text("Connections")
                assert "Clients" not in nav.all_inner_texts()
                settings_tab(panel, "tr4ker").click()
                offer = panel.locator(".conn-offer")
                expect(offer).to_contain_text("points to tr4ker")
                offer.get_by_role("button", name="Take over this Indexer").click()
                expect(offer).to_have_count(0)
                assert [i.id for i in setup.settings.indexers] == ["c411", "tr4ker"]
                assert setup.secrets.get("indexer-key-tr4ker") == "OLD-KEY"
                works = panel.locator(".file-access-capabilities")
                expect(works).to_contain_text("Paired tr4ker session needed")
                expect(works).to_contain_text("tr4ker has no Zen")
                panel.get_by_label("tr4ker passkey", exact=True).fill("PASS-T4K")
                panel.get_by_role("button", name="Save", exact=True).click()
                expect(panel.locator("#settings-status")).to_contain_text("Settings saved")
                assert setup.secrets.get("announce-url-tr4ker") == (
                    "https://tk.tr4ker.net/announce/PASS-T4K"
                )
                assert "PASS-T4K" not in panel.locator("body").inner_text()
                settings_tab(panel, "Indexers").click()
                expect(panel.locator(".indexer-card")).to_have_count(1)
                expect(panel.locator(".indexer-card")).to_contain_text("c411")
                settings_tab(panel, "Companion").click()
                expect(panel.locator("#companion-root")).to_contain_text(
                    f"Managed folder: {tmp_path / 'managed'}"
                )
                expect(panel.locator("#companion-root")).to_contain_text(
                    "Load unpacked from this folder once; it updates itself afterwards."
                )
                row = panel.locator(".conn-row[data-tracker=tr4ker]")
                expect(row).to_contain_text("Not paired")
                expect(row.get_by_role("button", name="Pair", exact=True)).to_be_enabled()
                expect(panel.locator(".conn-row[data-tracker=c411]")).to_contain_text("Not paired")
                # Pair tr4ker the way the extension does: its tab names the account.
                from datetime import UTC, datetime

                workspace = setup.profile_workspace()
                code = workspace.pairing("tr4ker")["code"]
                origin = "chrome-extension://" + "a" * 32
                token = workspace.receive(
                    "/api/companion/pair",
                    origin,
                    "",
                    {"code": code, "accountId": "7", "username": "demo_t4k", "tracker": "tr4ker"},
                )["token"]
                workspace.receive(
                    "/api/companion/snapshot",
                    origin,
                    "Bearer " + token,
                    {
                        "schema": 1,
                        "source": "https://tr4ker.net",
                        "tracker": "tr4ker",
                        "capturedAt": datetime.now(UTC).isoformat(),
                        "account": {"id": "7", "username": "demo_t4k"},
                        "me": {"id": "7", "username": "demo_t4k"},
                    },
                )
                panel.get_by_role("button", name="Refresh", exact=True).click()
                expect(row).to_contain_text("demo_t4k")
                expect(row).to_contain_text("Paired")
                expect(row.get_by_role("button", name="Unpair")).to_be_visible()
                expect(panel.locator(".conn-row[data-tracker=c411]")).to_contain_text("Not paired")
                panel.get_by_role("tab", name="tr4ker on").click()
                expect(
                    panel.locator(".file-access-capabilities tr", has_text="Profile, torrent")
                ).to_contain_text("Available")
                settings_tab(panel, "Companion").click()
                row.get_by_role("button", name="Unpair").click()
                expect(row).to_contain_text("Not paired")
                assert not workspace.state()["tr4ker"]["paired"]
                assert not errors
                browser.close()
        finally:
            server.should_exit = True
            worker.join(timeout=5)
