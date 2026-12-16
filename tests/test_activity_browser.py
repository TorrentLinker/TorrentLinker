"""The Activité page: live playback, figures, members, health and the grouped history."""

import os

import httpx
import pytest

from tests.shell_support import shell_navigate
from tests.test_app_shell_browser import sign_in
from tests.test_media_api import login, scan
from tests.test_reading_room_browser import library  # noqa: F401

pytestmark = pytest.mark.skipif(os.getenv("TL_WEB_BROWSER") != "1", reason="opt-in browser test")


def play(api):
    """Start a track on the server's side, as a player reporting every second would."""
    item = api.get("/api/media", params={"kind": "audiobook"}).json()["rows"][0]
    opened = api.post("/api/media/sessions", json={"client_id": "default"}).json()
    report = {
        "queue": [item["id"]],
        "current_id": item["id"],
        "index": 0,
        "position": 30,
        "duration": 90,
        "paused": False,
        "volume": 1,
    }
    body = {"token": opened["token"], "report": report}
    assert api.post("/api/media/sessions/" + opened["id"], json=body).is_success
    return item["title"]


def test_the_dashboard_shows_what_runs_the_figures_and_the_grouped_history(library):  # noqa: F811
    from playwright.sync_api import expect, sync_playwright

    with httpx.Client(base_url=library) as api, sync_playwright() as pw:
        login(api)
        scan(api)
        title = play(api)
        browser = pw.chromium.launch()
        page = browser.new_page(locale="fr-FR", viewport={"width": 1280, "height": 900})
        sign_in(page, library)
        shell_navigate(page, "jobs")
        view = page.locator("#activity-page")
        for heading in ("En ce moment", "Indicateurs", "Par membre", "Santé", "Historique"):
            expect(view.get_by_role("heading", name=heading, exact=True)).to_be_visible()
        expect(view.locator("#act-players")).to_contain_text(title)
        expect(view.locator("#act-players")).to_contain_text("Direct")
        expect(view.locator("#act-kpis .act-kpi").first).to_be_visible(timeout=10000)
        expect(view.locator("#act-kpis")).to_contain_text("Demandes satisfaites")
        # No history of its own yet: the card says since when it counts, not a made-up curve.
        expect(view.locator("#act-kpis")).to_contain_text("Données collectées depuis le")
        expect(view.locator("#act-members tbody tr")).to_have_count(1)
        expect(view.locator("#act-members")).to_contain_text("Propriétaire")

        month = view.get_by_role("button", name="30 j", exact=True)
        month.click()
        expect(month).to_have_attribute("aria-pressed", "true")
        expect(view.get_by_role("button", name="7 j", exact=True)).to_have_attribute(
            "aria-pressed", "false"
        )
        failures = view.get_by_role("button", name="Échecs seulement")
        failures.click()
        expect(view.locator("#act-history")).to_contain_text("Rien à afficher pour ce filtre.")
        view.get_by_role("button", name="Tout", exact=True).click()
        # The scan the test ran is the only history line, with its translated name.
        expect(view.locator("#act-history .job")).to_have_count(1)
        expect(view.locator("#act-history")).to_contain_text("Analyse")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

        page.set_viewport_size({"width": 390, "height": 844})
        cell = view.locator("#act-members td").nth(1)
        expect(cell).to_be_visible()
        assert cell.evaluate("n => getComputedStyle(n).display") == "flex"
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        browser.close()
