"""Demandes member cards and capacity provenance (#225): quota states, source and freshness."""

import os
import socket
import threading
import time

import pytest

from tests.film_support import seed_index
from tests.shell_support import shell_navigate
from tests.test_web_plan_execution import prepared
from torrentlinker.accounts import Caps, Permission
from torrentlinker.member_requests import FilmAsk
from torrentlinker.web.app import create_app

pytestmark = pytest.mark.skipif(os.getenv("TL_WEB_BROWSER") != "1", reason="opt-in browser test")
GB = 1024**3


def test_member_quota_states_and_capacity_provenance(tmp_path):
    import json

    import uvicorn
    from playwright.sync_api import expect, sync_playwright

    config, setup, _, _ = prepared(tmp_path)
    movies = setup.download_folder()
    assert movies is not None
    setup.settings.capture_client()
    app = create_app(
        config, password="test-password-long", members_enabled=True, service_override=setup
    )
    seed_index(
        app.state.agent_service.media,
        {"1": ("Dune", "Dune", "2021", ["SF"], "12", 155)},
        [("c411", "a" * 40, "Dune.2021.1080p", 4 * GB, 30, "1")],
        poster=False,
    )
    caps = {
        "Lea": Caps(requests_per_week=1, bytes_per_week=8 * GB),
        "Hugo": Caps(),
        "Zoe": Caps(requests_per_week=5, bytes_per_week=40 * GB),
    }
    for name, limit in caps.items():
        account = app.state.accounts.create(name, name.lower(), {Permission.REQUEST})
        app.state.accounts.set_caps(account, limit)
        if name == "Lea":
            app.state.requests.ask_film(account, FilmAsk("tmdb-1", "Dune", "2021", 4 * GB))
    app.state.request_approval.refresh = lambda requests: None
    margin = {"capacity": 50 * GB, "stale": False, "updated_at": time.time() - 300}
    app.state.request_approval.margin = lambda pending, client_id="": {
        "uploaded": 5 * 1024 * GB,
        "upload_credit": 0,
        "downloaded": 0,
        "downloading": 0,
        "pending": pending,
        **margin,
    }
    disk = {"stale": False, "source": "sftp-statvfs", "measured_at": time.time() - 7200}

    def snapshot(client_id="", category=None, destination_id=""):
        disks = [
            {
                "id": "movies",
                "folders": [str(movies)],
                "available_bytes": 10 * GB,
                "total_bytes": 20 * GB,
                "free_bytes": 10 * GB,
                "reserved_bytes": 0,
                "margin_bytes": 0,
                **disk,
            }
        ]
        return {
            "clients": [{"id": "default", "name": "Local"}],
            "client_id": "default",
            "selected_id": "movies",
            "destinations": [
                {
                    "id": "movies",
                    "disk_id": "movies",
                    "client_path": str(movies),
                    "local_path": str(movies),
                    "verified": True,
                    "verify_on_accept": False,
                }
            ],
            "disks": disks,
            "available_bytes": 10 * GB,
            "total_bytes": 20 * GB,
            "transfers": [],
        }

    app.state.request_storage.snapshot = snapshot

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        worker = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        worker.start()
        try:
            with sync_playwright() as pw:
                browser = pw.chromium.launch()
                page = browser.new_page(viewport={"width": 1280, "height": 900}, locale="en-US")
                page.add_init_script("localStorage.setItem('tl-language','en')")

                def hide_zoe_quota(route):
                    answer = route.fetch()
                    body = json.loads(answer.text())
                    for member in body["members"]:
                        if member["name"] == "Zoe":
                            del member["bytes_limit"], member["count_limit"]
                    route.fulfill(response=answer, json=body)

                page.route("**/api/requests/review*", hide_zoe_quota)
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(f"http://127.0.0.1:{listener.getsockname()[1]}/")
                page.get_by_role("button", name="I am the owner").click()
                page.get_by_label("Server password").fill("test-password-long")
                page.locator("#login-form button.primary").click()
                shell_navigate(page, "requests")
                card = lambda name: page.locator(".request-member").filter(has_text=name)  # noqa: E731
                expect(card("Lea")).to_contain_text("Quota exhausted")
                expect(card("Lea")).to_contain_text("1 pending")
                expect(card("Hugo")).to_contain_text("Unlimited quota")
                expect(card("Hugo")).to_contain_text("0 pending")
                expect(card("Hugo")).not_to_contain_text("Unlimited requests left")
                expect(card("Zoe")).to_contain_text("Quota unknown")
                expect(card("Zoe")).not_to_contain_text("Unknown requests left")
                expect(card("Zoe")).not_to_contain_text("Quota exhausted")
                expect(card("Hugo")).not_to_contain_text("Quota exhausted")
                expect(card("Lea")).to_contain_text("4 / 8 GiB left")
                stats = page.locator("#request-capacity")
                # Three plain stat cards that keep their filling bar, sized without 3 decimals.
                expect(stats.locator("article.forecast-card.plain")).to_have_count(3)
                expect(stats.locator(".forecast-track")).to_have_count(3)
                expect(stats.locator(".forecast-card").nth(1)).to_contain_text("10 GiB free")
                details = page.locator("details.request-disks")
                details.locator("summary").click()
                expect(details).to_contain_text("Total")
                table = page.evaluate("""() => {
                  const options = [{hash: 'x', name: 'Dune.1080p', size: 5.2 * 2**30,
                    tracker: 'c411',
                    torrent_note: 1, estimated_zen_per_day: 0.151, score: 80}];
                  return requestReleaseTable(options, 'x', () => {}).innerText;
                }""")
                assert "ReleaseScore¹" in table and "C411 contribution" in table
                assert "Note 1.00 · ≈ 0.151 Zen/day" in table and "5.2 GiB" in table
                # Source and freshness of the measurements, from the client and the tracker.
                expect(stats).to_contain_text("Remote client (SFTP)")
                expect(stats).to_contain_text("2 h ago")
                expect(stats).to_contain_text("5 min ago")
                # A measured zero is not an unavailable reading.
                margin["capacity"] = 0
                page.get_by_role("button", name="Refresh", exact=True).click()
                expect(stats.locator(".forecast-card").nth(2)).to_contain_text("Measured")
                expect(stats.locator(".forecast-card").nth(2)).not_to_contain_text("required")
                margin["capacity"] = None
                page.get_by_role("button", name="Refresh", exact=True).click()
                expect(stats.locator(".forecast-card").nth(2)).to_contain_text(
                    "Tracker reading required"
                )
                expect(stats.locator(".forecast-card").nth(2)).not_to_contain_text("Measured")
                margin.update(capacity=50 * GB, stale=True)
                disk["stale"] = True
                page.get_by_role("button", name="Refresh", exact=True).click()
                expect(stats.locator(".forecast-card").nth(2)).to_contain_text("stale measurement")
                expect(stats.locator(".forecast-card").nth(1)).to_contain_text("stale measurement")
                assert not errors
                browser.close()
        finally:
            server.should_exit = True
            worker.join(timeout=5)
