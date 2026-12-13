"""Owner's rebalance preview of the destination margin and source trash."""

import os

import pytest

from tests.file_features import FILES_ON
from tests.shell_support import shell_navigate
from tests.test_app_shell_browser import sign_in
from tests.test_cross_seed_browser import Served
from torrentlinker.config import Settings
from torrentlinker.web.app import create_app

pytestmark = pytest.mark.skipif(os.getenv("TL_WEB_BROWSER") != "1", reason="opt-in browser test")


@pytest.mark.parametrize(
    ("locale", "warning", "trash"),
    [
        ("en-US", "This selection exceeds", "until the trash is purged"),
        ("fr-FR", "Cette sélection dépasse", "jusqu’à la purge de la corbeille"),
    ],
)
def test_owner_sees_the_margin_and_when_space_is_reclaimed(tmp_path, locale, warning, trash):
    from playwright.sync_api import expect, sync_playwright

    library = tmp_path / "library"
    library.mkdir()
    Settings(feature_choices=FILES_ON).save(tmp_path / "config" / "settings.json")
    app = create_app(
        tmp_path / "config",
        password="test-password-long",
        roots=(library,),
        monitor_verifications=False,
    )
    films = [
        {"path": name, "size": 90, "title": name, "id": name, "partial": False}
        for name in ("Moon", "Solaris")
    ]
    proposal = {
        "state": "proposal",
        "target": {"name": "Library", "folder": str(library), "usable": 95},
        "speed": 1,
        "sources": [{"disk": {"name": "Source"}, "films": films}],
    }
    with Served(app) as url, sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(locale=locale)
        page.route("**/api/files/rebalance", lambda route: route.fulfill(json=proposal))
        sign_in(page, url.rstrip("/"))
        shell_navigate(page, "files")
        panel = page.frame_locator("#files-frame")
        panel.locator('[data-tab="disks"]').click()
        start = panel.locator('[data-k="rebgo"]')
        expect(start).to_be_disabled()
        expect(panel.get_by_text(warning, exact=False)).to_be_visible()
        panel.locator('[data-k="rebview"]').click()
        panel.locator('[data-k="reb"][data-p="Solaris"]').uncheck()
        expect(start).to_be_enabled()
        row = panel.locator(".row").filter(has=start)
        row.locator("button.info").click()
        expect(panel.get_by_role("tooltip")).to_contain_text(trash)
        browser.close()
