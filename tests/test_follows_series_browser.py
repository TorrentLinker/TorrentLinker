"""Opt-in browser coverage of the Owner's series follows (#253, #254, #255): the Suivre switch on a
series' panel in Médias, the chips and the Valider / Ignorer of RSS > Suivis, the default of
"Épisodes à la diffusion" in the header and the Modifier sheet. The Indexers, TMDb, posters and
the client are fakes; nothing reaches a real service."""

# ruff: noqa: F811

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

from tests.shell_support import shell_navigate
from tests.test_follows_browser import (  # noqa: F401
    Films,
    open_suivis,
    served,
    shot,
    until,
)
from tests.test_follows_series import SHOW, Catalogue, SeriesTmdb, hold

pytestmark = pytest.mark.skipif(os.getenv("TL_WEB_BROWSER") != "1", reason="opt-in browser test")


class Everything(SeriesTmdb):
    """TMDb knows the films of the other tests and Severance."""

    FILMS = Films.FILMS


def seed_series(tmp_path, service, indexers, library):
    """Severance in the Tracker Series index: the Library holds S1 and S4, packs wait for S2, S3
    and S5."""
    service.media.tmdb_client = lambda key: Everything()
    world = SimpleNamespace(tmp=tmp_path, indexers=indexers, service=service, films=library)
    catalogue = Catalogue(world)
    packs = {n: catalogue.season(n) for n in (2, 3, 5)}
    hold(world, 1, [1, 2, 3, 4])
    hold(world, 4, [1, 2, 3, 4])
    media = service.media
    media._series_stamp("series-run:default")
    return world, packs


def series_row(follows, tmdb=SHOW):
    return next(r for r in follows.series.listing()["follows"] if r["tmdb"] == tmdb)


def test_suivre_on_a_series_panel_creates_a_follow_and_switching_off_removes_it(tmp_path, served):
    from playwright.sync_api import expect, sync_playwright

    app, base, service, indexers, infohash, library = served
    seed_series(tmp_path, service, indexers, library)
    follows = service.feed_control.follows
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 1020}, locale="fr-FR")
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(base)
        page.locator("#login-password").fill("test-password-long")
        page.locator("#login-form button").click()
        shell_navigate(page, "media")
        frame = page.frame_locator("#media-frame")
        frame.locator('[data-media-view="series"]').click()
        frame.locator(f'.media-row-card[data-id="tseries-tv-{SHOW}"]').first.click(timeout=15000)
        switch = frame.locator("#media-feature").get_by_role("switch", name="Suivre")
        expect(switch).to_have_attribute("aria-checked", "false", timeout=10000)
        shot(page, "1-panel")
        switch.hover()
        switch.click()
        expect(switch).to_have_attribute("aria-checked", "true")
        until(lambda: any(f["tmdb"] == SHOW for f in follows.series.listing()["follows"]))
        row = series_row(follows)
        assert row["specials"] is False and row["new_seasons"] is True
        assert row["episodes"] is follows.settings()["episodes"] is False
        expect(frame.locator(".tl-toasts")).to_contain_text("RSS", timeout=5000)
        switch.click()  # off again: the follow is gone
        expect(switch).to_have_attribute("aria-checked", "false")
        until(lambda: not follows.series.listing()["follows"])
        assert errors == []
        browser.close()


def no_overflow(rss, collapsed=False):
    """Nothing in a Suivis row reaches past the table, the sidebar open or collapsed."""
    if collapsed:
        page = rss.owner.page
        page.evaluate("document.body.classList.add('navigation-collapsed')")
    box = rss.locator("#follows-body table").bounding_box()
    for node in rss.locator("#follows-body tbody tr td *").all():
        inner = node.bounding_box()
        if inner:
            assert inner["x"] + inner["width"] <= box["x"] + box["width"] + 1, node.inner_text()
    if collapsed:
        page.evaluate("document.body.classList.remove('navigation-collapsed')")


def test_the_chips_valider_ignorer_the_header_default_and_the_sheet(tmp_path, served):
    from playwright.sync_api import expect, sync_playwright

    app, base, service, indexers, infohash, library = served
    world, packs = seed_series(tmp_path, service, indexers, library)
    follows = service.feed_control.follows
    made = follows.series.create({"tmdb": SHOW, "seasons": [1, 2, 3, 5, 6], "new_seasons": False})
    follows.series.refresh(made["id"])
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 1020}, locale="fr-FR")
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        rss = open_suivis(page, base)
        rows = rss.locator("#follows-body tbody tr")
        row = rows.filter(has_text="Severance")
        expect(row).to_have_count(1, timeout=15000)

        # -- a chip per season, and the releases awaiting review --------------------------------
        chips = row.locator(".follow-chip")
        expect(row.locator(".follow-chip", has_text="S1 ✓")).to_have_count(1)
        expect(row.locator(".follow-chip", has_text="S2 à valider")).to_have_count(1)
        expect(row.locator(".follow-chip", has_text="S4 non suivie")).to_have_count(1)
        expect(row.locator(".follow-chip", has_text="S6 en attente")).to_have_count(1)
        assert chips.count() >= 5
        expect(row.locator(".follow-release")).to_have_count(3)
        shot(page, "2A-suivis-chips")
        no_overflow(rss)
        no_overflow(rss, collapsed=True)
        page.emulate_media(color_scheme="dark")
        page.evaluate("localStorage.setItem('tl-theme','dark')")
        for frame in page.frames:
            frame.evaluate("document.documentElement.dataset.theme = 'dark'")
        shot(page, "2A-dark")
        no_overflow(rss)
        for frame in page.frames:
            frame.evaluate("document.documentElement.dataset.theme = 'light'")
        page.emulate_media(color_scheme="light")

        # -- the header default ----------------------------------------------------------------
        defaults = rss.locator(".follow-global .follow-defaults")
        episodes = defaults.get_by_role("switch", name="Épisodes à la diffusion")
        expect(episodes).to_have_attribute("aria-checked", "false")
        assert follows.settings()["episodes"] is False
        episodes.click()
        until(lambda: follows.settings()["episodes"] is True)
        shot(page, "3-header")
        episodes.click()
        until(lambda: follows.settings()["episodes"] is False)

        # -- Ignorer, then Valider ---------------------------------------------------------------
        row.locator('button[title="Ignorer S5"]').click()
        until(lambda: "s5" not in {t["target"] for t in series_row(follows)["targets"]})
        row = rows.filter(has_text="Severance")
        row.locator('button[title="Valider S2"]').click()
        until(lambda: [s["hash"] for s in series_row(follows)["sent"]] == [packs[2]])
        expect(row.locator(".follow-chip", has_text="S2 envoyé")).to_have_count(1)
        expect(row.locator(".follow-chip", has_text="S5 en attente")).to_have_count(1)  # ignored

        # -- the sheet ---------------------------------------------------------------------------
        row.get_by_role("button", name="Plus").click()
        rss.get_by_role("menuitem", name="Modifier…").click()
        dialog = rss.locator("dialog.follow-dialog")
        expect(dialog).to_be_visible()
        expect(dialog.get_by_role("heading", name="Suivi de la série")).to_be_visible()
        seasons = dialog.locator(".follow-season")
        expect(seasons.first).to_be_visible()
        dialog.get_by_label("Saison 2").uncheck()
        dialog.get_by_label("Saison 4").check()
        dialog.get_by_role("switch", name="Suivre les nouvelles saisons").click()
        dialog.get_by_role("switch", name="Épisodes spéciaux (saison 0)").click()
        dialog.get_by_role("switch", name="Épisodes à la diffusion").click()
        shot(page, "4-modifier")
        dialog.get_by_role("button", name="Enregistrer").click()
        until(lambda: series_row(follows)["episodes"] is True)
        saved = series_row(follows)
        assert saved["new_seasons"] is True and saved["specials"] is True
        assert 4 in saved["seasons"] and 2 not in saved["seasons"] and 1 in saved["seasons"]
        assert follows.settings()["episodes"] is False  # the default is not touched
        assert errors == []
        browser.close()
