"""The Plan view filters by leechers and upload age, and saves a daily schedule."""

import os
import socket
import threading
import time
from dataclasses import replace

import pytest

from tests.shell_support import shell_navigate
from tests.test_web_plan_execution import prepared
from torrentlinker.web.app import create_app

pytestmark = pytest.mark.skipif(os.getenv("TL_WEB_BROWSER") != "1", reason="opt-in browser test")


@pytest.mark.usefixtures("roomy_test_disk")
def test_leechers_and_age_limits_shape_the_plan_and_a_schedule_is_saved(tmp_path):
    import uvicorn
    from playwright.sync_api import expect, sync_playwright

    config, setup, client, rows = prepared(tmp_path)
    now = time.time()
    # Alpha: busy and fresh. Beta: busy but old. Gamma: leechers unknown.
    setup.store.save_catalogue(
        [
            replace(rows[0], leechers=9, published_at=now - 3600),
            replace(rows[1], leechers=9, published_at=now - 5 * 86400),
            replace(rows[2], published_at=now - 3600),
        ]
    )
    app = create_app(
        config, password="test-password-long", service_override=setup, monitor_verifications=False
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
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            errors: list[str] = []
            for width, height in ((1280, 1000), (390, 844)):
                page = browser.new_page(viewport={"width": width, "height": height}, locale="en-US")
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.goto(f"http://127.0.0.1:{port}/")
                page.locator("#login-password").fill("test-password-long")
                page.locator("#login-form button").click()
                shell_navigate(page, "zen")
                page.locator("#zen-plan-tab").click()
                plan = page.frame_locator("#plan-frame")
                plan.locator("#plan-limit-min-leechers").check()
                plan.locator("#plan-min-leechers").fill("5")
                plan.locator("#plan-limit-age").check()
                plan.locator("#plan-age-unit").select_option("1")
                plan.locator("#plan-age").fill("2")
                expect(plan.locator("#plan-unknown-note")).to_contain_text("does not know")
                plan.locator("#plan-cached").check()
                plan.locator("#plan").click()
                expect(plan.locator("#plan-result")).to_contain_text("Alpha")
                expect(plan.locator("#plan-result")).not_to_contain_text("Beta")
                expect(plan.locator("#plan-result")).not_to_contain_text("Gamma")
                # The schedule follows the form's limits, and saving never sends at once.
                plan.locator("#plan-schedule summary").click()
                plan.locator("#plan-schedule-on").check()
                plan.locator("#plan-schedule-at").fill("00:01")
                plan.locator("#plan-schedule-limit").fill("2")
                plan.locator("#plan-schedule-save").click()
                expect(plan.locator("#plan-schedule-status")).to_contain_text("Next send")
                saved = page.evaluate("fetch('api/zen/plan/schedule').then(r => r.json())")
                assert saved["enabled"] and saved["daily_limit"] == 2
                assert saved["options"]["min_leechers"] == 5
                assert saved["options"]["max_age_hours"] == 2
                assert not client.downloads
                # The desktop Plan has no schedule block.
                hidden = plan.locator("body").evaluate(
                    "async () => { planEnvironment.mode = 'desktop'; scheduleLoaded = false;"
                    " await loadSchedule();"
                    " return document.getElementById('plan-schedule').hidden; }"
                )
                assert hidden
                assert not errors
                page.close()
            browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=5)
