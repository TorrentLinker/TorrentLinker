"""Fichiers: the "Lier dans la bibliothèque" switch and the "lié" tag (#248)."""

import os
from pathlib import Path

import pytest

from tests.file_features import FILES_ON
from tests.shell_support import shell_navigate
from tests.test_app_shell_browser import sign_in
from tests.test_cross_seed_browser import Served
from torrentlinker.config import Settings
from torrentlinker.web.app import create_app

pytestmark = pytest.mark.skipif(os.getenv("TL_WEB_BROWSER") != "1", reason="opt-in browser test")

SHOTS = Path(os.environ.get("TL_SHOTS", "")) if os.environ.get("TL_SHOTS") else None


def shot(target, name):
    if SHOTS:
        SHOTS.mkdir(parents=True, exist_ok=True)
        target.page.wait_for_timeout(400) if hasattr(target, "page") else None
        target.screenshot(path=str(SHOTS / f"{name}.png"))


def test_link_into_library_switch_and_linked_tag(tmp_path, monkeypatch):
    from playwright.sync_api import expect, sync_playwright

    from torrentlinker import file_annotations
    from torrentlinker.domain import Torrent

    root = tmp_path / "disk"
    films, downloads = root / "Films", root / "Downloads"
    release = downloads / "Dune.2024.MULTi.1080p"
    for path in (films, release):
        path.mkdir(parents=True)
    source = release / "Dune.mkv"
    source.write_bytes(b"film")
    (films / "Dune (2024)").mkdir()
    os.link(source, films / "Dune (2024)" / "Dune (2024).mkv")
    (films / "Amelie (2001)").mkdir()
    (films / "Amelie (2001)" / "Amelie (2001).mkv").write_bytes(b"other")
    torrent = Torrent(
        "a" * 40, release.name, downloads, {f"{release.name}/Dune.mkv": 4}, ratio=2.31
    )
    seeds = file_annotations.seeds_of([("salon", "qBittorrent salon", torrent)])
    original = file_annotations.annotate
    monkeypatch.setattr(
        file_annotations,
        "annotate",
        lambda folder, entries, found, _: original(folder, entries, found, seeds),
    )
    config = tmp_path / "config"
    config.mkdir()
    Settings(feature_choices=FILES_ON).save(config / "settings.json")
    app = create_app(
        config, password="test-password-long", roots=(films, downloads), monitor_verifications=False
    )

    with Served(app) as url, sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(locale="fr-FR", viewport={"width": 1280, "height": 800})
        sign_in(page, url.rstrip("/"))
        shell_navigate(page, "files")
        panel = page.frame_locator("#files-frame")
        tag = panel.locator("tr", has_text="Dune (2024)").get_by_text("lié", exact=True)
        expect(tag).to_be_visible()
        expect(
            panel.locator("tr", has_text="Amelie (2001)").get_by_text("lié", exact=True)
        ).to_have_count(0)
        panel.locator("tr", has_text="Dune (2024)").get_by_role(
            "button", name="Aide sur lié"
        ).click()
        expect(panel.get_by_role("tooltip")).to_contain_text("Deux noms pour un même fichier")
        page.keyboard.press("Escape")
        shot(panel.locator("table").first, "lie-explorateur")

        panel.locator('[data-tab="organisation"]').click()
        switch = panel.get_by_role("switch", name="Lier dans la bibliothèque")
        expect(switch).to_have_attribute("aria-checked", "false")
        shot(panel.locator(".og-head"), "A-organisation-off")
        switch.click()
        expect(switch).to_have_attribute("aria-checked", "true")
        shot(panel.locator(".og-head"), "A-organisation-on")
        panel.get_by_role("button", name="Aide sur le lien").click()
        expect(panel.get_by_role("tooltip")).to_contain_text("un seul fichier, deux noms")
        shot(page, "A-organisation-aide")
        page.keyboard.press("Escape")

        page.reload()
        shell_navigate(page, "files")
        panel = page.frame_locator("#files-frame")
        panel.locator('[data-tab="organisation"]').click()
        switch = panel.get_by_role("switch", name="Lier dans la bibliothèque")
        expect(switch).to_have_attribute("aria-checked", "true")
        switch.click()
        expect(switch).to_have_attribute("aria-checked", "false")
        browser.close()
