"""#14 stories 11 and 12 on a real Radarr: the import screen in Chromium.

Run only with the seeded release sandbox (the L2 Radarr scenario) and TL_WEB_BROWSER=1. A clean
Radarr setup needs one click and asks nothing but the takeover choice; the dry run shows what is
imported, skipped, in conflict and unsupported, each with its reason, before anything is written.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import pytest

from tests.shell_support import shell_navigate
from tests.test_release_arr_resume_live import connect
from tests.test_release_live import ENV, FILM, LIVE, Owner, sandbox
from tests.test_release_radarr_live import INSTANCES, radarr, scenario  # noqa: F401

pytestmark = pytest.mark.skipif(
    not LIVE or os.getenv("TL_WEB_BROWSER") != "1",
    reason="requires the seeded release sandbox and TL_WEB_BROWSER=1",
)


def test_the_import_screen_on_a_real_radarr_asks_only_the_takeover(scenario):  # noqa: F811
    from playwright.sync_api import Route, expect, sync_playwright

    case, _old, _better = scenario
    proof = Path(ENV["TL_REL_EVIDENCE"]) / "arr-screen" / case.parent.name
    proof.mkdir(parents=True, exist_ok=True)
    app = f"http://{sandbox.ip(INSTANCES['tl'])}:8787"
    owner = Owner(app)
    key = radarr.arr_sandbox.api_key(case, "radarr")
    connect(owner, key)
    radarr_api = f"http://{sandbox.ip(INSTANCES['radarr'])}:7878/api/v3/"
    with httpx.Client(base_url=radarr_api, headers={"X-Api-Key": key}, trust_env=False) as api:
        commands_before = len(api.get("command").raise_for_status().json())
    origin = urlsplit(app)

    def same_origin(route: Route) -> None:
        url = urlsplit(route.request.url)
        if (url.scheme, url.netloc) == (origin.scheme, origin.netloc):
            route.continue_()
        else:
            route.abort()

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context = browser.new_context(
            base_url=app, viewport={"width": 1440, "height": 1020}, locale="fr-FR"
        )
        try:
            context.route("**/*", same_origin)
            login = context.request.post(
                "/api/login",
                data={"password": ENV["TL_REL_PASSWORD"]},
                headers={"X-TorrentLinker": "1"},
            )
            assert login.status == 200
            page = context.new_page()
            errors: list[str] = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto("/")
            shell_navigate(page, "setup")
            panel = page.frame_locator("#settings-frame")
            panel.get_by_role("tab", name="Imports", exact=True).click(timeout=10000)
            panel.get_by_role("tab", name="Radarr", exact=True).click()
            card = panel.locator(".settings-card", has_text="Adresse")
            card.get_by_role("button", name="Simuler l’importation").click()
            importer = card.get_by_role("button", name="Importer", exact=True)
            importer.wait_for(timeout=30000)
            # Story 12: the dry run names every bucket, with its count, before anything is written.
            for label in ("Prêts à importer", "Ignorés", "Conflits", "Non pris en charge"):
                expect(card.locator("summary", has_text=label + " · ")).to_have_count(1)
            expect(card.locator("summary", has_text="Prêts à importer · ")).not_to_have_text(
                "Prêts à importer · 0"
            )
            expect(
                card.get_by_role("button", name="Télécharger le rapport complet")
            ).to_be_visible()
            # Story 11: a clean setup asks only how to take over, already answered.
            expect(card.get_by_label("Attendre l’arrêt de Radarr")).to_be_checked()
            page.screenshot(path=str(proof / "dry-run.png"))
            assert owner.get("/api/arr/radarr/import").get("status") in (None, "")

            importer.click()  # the one click
            sheet = panel.locator("dialog.ai-sheet")
            expect(sheet.locator(".ai-badge")).to_have_text(
                "En attente de l’arrêt de Radarr", timeout=30000
            )
            expect(panel.locator("dialog.ai-confirm")).to_have_count(0)  # no further question
            expect(sheet.locator(".ai-b-imported strong")).not_to_have_text("0")
            page.screenshot(path=str(proof / "waiting.png"))
            assert errors == [], errors
        finally:
            context.close()
            browser.close()

    follows = [f for f in owner.get("/api/follows")["follows"] if f["tmdb"] == FILM["tmdb"]]
    assert len(follows) == 1 and follows[0]["held_source"] == "radarr"
    with httpx.Client(base_url=radarr_api, headers={"X-Api-Key": key}, trust_env=False) as api:
        clients = api.get("downloadclient").raise_for_status().json()
        commands_after = len(api.get("command").raise_for_status().json())
    assert [c["enable"] for c in clients] == [True]  # nothing was written to Radarr
    (proof / "screen.json").write_text(
        json.dumps({"commands_before": commands_before, "commands_after": commands_after}, indent=2)
    )
