"""Destination and Ranger help explain the actual operation in the owner's language."""

import os

import pytest

from tests.file_features import FILES_ON
from tests.shell_support import shell_navigate
from tests.test_app_shell_browser import sign_in
from tests.test_cross_seed_browser import Served
from torrentlinker.config import Settings
from torrentlinker.domain import ContentKind, LibraryFolder
from torrentlinker.web.app import create_app

pytestmark = pytest.mark.skipif(os.getenv("TL_WEB_BROWSER") != "1", reason="opt-in browser test")


@pytest.mark.parametrize(
    ("locale", "destination", "why", "routing", "details"),
    [
        (
            "en-US",
            "Help on the destination",
            "Why this library",
            "picks the library by its kind",
            (
                "this is an estimate",
                "rechecked by its client",
                "their ratio is kept",
                "reads the file through a link",
            ),
        ),
        (
            "fr-FR",
            "Aide sur la destination",
            "Pourquoi cette bibliothèque",
            "choisit la bibliothèque selon son type",
            (
                "la durée est une estimation",
                "revérifié par son client",
                "leur ratio est conservé",
                "lit le fichier par un lien",
            ),
        ),
    ],
)
def test_organisation_help(tmp_path, locale, destination, why, routing, details):
    from playwright.sync_api import expect, sync_playwright

    root = tmp_path / "disk"
    source, films = root / "Arrivals", root / "Films"
    for path in (source, films):
        path.mkdir(parents=True)
    (source / "Moon.2009.720p.mkv").write_bytes(b"fixture")
    config = tmp_path / "config"
    config.mkdir()
    settings = Settings(feature_choices=FILES_ON)
    settings.library_folders = [LibraryFolder(p, None, ContentKind.MOVIE) for p in (source, films)]
    settings.save(config / "settings.json")
    app = create_app(
        config, password="test-password-long", roots=(root,), monitor_verifications=False
    )

    with Served(app) as url, sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(locale=locale)
        sign_in(page, url.rstrip("/"))
        for path, role, kind in ((films, "lib", "films"), (source, "prov", "")):
            response = page.request.post(
                url + "api/files/organisation/role",
                headers={"X-TorrentLinker": "1", "Origin": url.rstrip("/")},
                data={"path": str(path), "role": role, "kind": kind},
            )
            assert response.ok, response.text()
        shell_navigate(page, "files")
        panel = page.frame_locator("#files-frame")
        panel.locator('[data-tab="organisation"]').click()
        tooltip = panel.get_by_role("tooltip")

        def check(button, text):
            button.click()
            expect(tooltip).to_be_visible()
            expect(tooltip).to_contain_text(text)

        check(panel.get_by_role("button", name=destination, exact=True), routing)
        panel.locator('.og-prov [data-o="ranger"]').click()
        dialog = panel.get_by_role("dialog")
        check(dialog.get_by_role("button", name=why, exact=True), routing)
        buttons = dialog.locator(".og-stats button.info")
        expect(buttons).to_have_count(len(details))
        for index, explanation in enumerate(details):
            check(buttons.nth(index), explanation)
        browser.close()
