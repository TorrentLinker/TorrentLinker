"""Opt-in browser coverage of #241: a refusal "<owner> manages this folder." opens a confirm
dialog naming the owner (Annuler by default) that sends the same request again with
override: true, in the user's language. The API is stubbed; nothing touches a disk."""

import json
import os
from pathlib import Path

import pytest

from tests.file_features import FILES_ON
from tests.shell_support import shell_navigate
from tests.test_app_shell_browser import sign_in
from tests.test_toast_errors_browser import serve
from torrentlinker.config import Settings

pytestmark = pytest.mark.skipif(os.getenv("TL_WEB_BROWSER") != "1", reason="opt-in browser test")

ROOT = Path("/mnt/films")
ENTRIES = [{"name": "Dune (2021)", "dir": True, "size": 0, "modified": 1}]


def stub(page, sent):
    """Refuse the first task naming Radarr, accept it once the request carries override."""

    def browse(route):
        path = route.request.url.split("path=")[-1] if "path=" in route.request.url else None
        if path is None:
            route.fulfill(json={"roots": [str(ROOT)]})
        else:
            route.fulfill(json={"path": str(ROOT), "entries": ENTRIES})

    def tasks(route):
        if route.request.method != "POST":
            return route.fulfill(json={"tasks": [], "owner": True})
        body = json.loads(route.request.post_data)
        sent.append(body)
        if not body.get("override"):
            return route.fulfill(status=409, json={"detail": "Radarr (Films) manages this folder."})
        return route.fulfill(json={"id": "t1"})

    page.route("**/api/files/browse*", browse)
    page.route("**/api/files/tasks", tasks)


@pytest.mark.parametrize(
    ("locale", "title", "question", "cancel", "go"),
    [
        (
            "fr-FR",
            "Radarr (Films) gère ce dossier.",
            "Le faire quand même, cette fois ?",
            "Annuler",
            "Le faire quand même",
        ),
        (
            "en-US",
            "Radarr (Films) manages this folder.",
            "Do it anyway, this once?",
            "Cancel",
            "Do it anyway",
        ),
    ],
)
def test_a_refused_trash_offers_to_do_it_once_anyway(tmp_path, locale, title, question, cancel, go):
    from playwright.sync_api import expect, sync_playwright

    Settings(feature_choices=FILES_ON).save(tmp_path / "config" / "settings.json")
    server, thread, base = serve(tmp_path)
    sent: list = []
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page(locale=locale, viewport={"width": 1280, "height": 800})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            stub(page, sent)
            sign_in(page, base)
            shell_navigate(page, "files")
            panel = page.frame_locator("#files-frame")
            panel.locator('[data-n="Dune (2021)"]').click()
            panel.locator('[data-f="trash"]').click()
            panel.locator("#yes").click()
            dialog = panel.locator(".tl-guard-dialog")
            expect(dialog).to_be_visible()
            expect(dialog.locator("h2")).to_have_text(title)
            expect(dialog).to_contain_text(question)
            expect(dialog.locator(".cancel")).to_have_text(cancel)
            expect(dialog.locator(".go")).to_have_text(go)
            expect(dialog.locator(".cancel")).to_be_focused()  # Annuler by default
            assert [b.get("override") for b in sent] == [None]
            # Cancel sends nothing more.
            dialog.locator(".cancel").click()
            expect(dialog).to_have_count(0)
            assert len(sent) == 1
            # Do it anyway sends the same request again with override: true.
            panel.locator('[data-f="trash"]').click()
            panel.locator("#yes").click()
            panel.locator(".tl-guard-dialog .go").click()
            expect(panel.locator(".tl-guard-dialog")).to_have_count(0)
            assert len(sent) == 3 and sent[2]["override"] is True
            assert {k: v for k, v in sent[2].items() if k != "override"} == sent[0]
            assert not errors
            browser.close()
    finally:
        server.should_exit = True
        thread.join(5)


def test_a_refused_ranger_offers_to_ranger_once_anyway(tmp_path):
    from playwright.sync_api import expect, sync_playwright

    from tests.test_cross_seed_browser import Served
    from torrentlinker.domain import ContentKind, LibraryFolder
    from torrentlinker.web.app import create_app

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
    sent: list = []

    with Served(app) as url, sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(locale="fr-FR", viewport={"width": 1280, "height": 900})
        sign_in(page, url.rstrip("/"))
        for path, role, kind in ((films, "lib", "films"), (source, "prov", "")):
            response = page.request.post(
                url + "api/files/organisation/role",
                headers={"X-TorrentLinker": "1", "Origin": url.rstrip("/")},
                data={"path": str(path), "role": role, "kind": kind},
            )
            assert response.ok, response.text()

        def ranger(route):
            body = json.loads(route.request.post_data)
            sent.append(body)
            if not body.get("override"):
                return route.fulfill(
                    status=409, json={"detail": "Radarr (Films) manages this folder."}
                )
            return route.fulfill(json={"job": "j1", "queued": 1})

        page.route("**/api/files/organisation/ranger", ranger)
        shell_navigate(page, "files")
        panel = page.frame_locator("#files-frame")
        panel.locator('[data-tab="organisation"]').click()
        panel.locator('.og-prov [data-o="ranger"]').click()
        panel.locator('[data-o="launch"]').click()
        dialog = panel.locator(".tl-guard-dialog")
        expect(dialog.locator("h2")).to_have_text("Radarr (Films) gère ce dossier.")
        expect(dialog.locator(".cancel")).to_be_focused()
        dialog.locator(".cancel").click()
        assert len(sent) == 1
        panel.locator('[data-o="ranger"]').first.click()
        panel.locator('[data-o="launch"]').click()
        panel.locator(".tl-guard-dialog .go").click()
        expect(panel.locator(".tl-guard-dialog")).to_have_count(0)
        assert [b.get("override") for b in sent] == [None, None, True]
        assert sent[2]["paths"] == sent[0]["paths"]
        browser.close()


GB = 1024**3
HASH = "d1" * 20
UPGRADE = {
    "id": "tracker-" + HASH,
    "kind": "video",
    "title": "Dune : Deuxième partie",
    "year": "2024",
    "rating": 8.1,
    "genre": "Science-fiction",
    "description": "Une meilleure version de ce film est disponible.",
    "duration": 8400,
    "artwork_url": "",
    "available": True,
    "tracker": {
        "site": "c411",
        "hash": HASH,
        "name": "Dune.2024.MULTi.2160p.HDR.x265-LAZY",
        "size": 38 * GB,
        "seeders": 214,
        "score": 880,
        "color": "",
        "published_at": 1,
        "own_score": 410,
    },
}


def test_a_refused_replace_offers_to_replace_once_anyway(tmp_path):
    from playwright.sync_api import expect, sync_playwright

    Settings(feature_choices=FILES_ON).save(tmp_path / "config" / "settings.json")
    server, thread, base = serve(tmp_path)
    sent: list = []

    def media(route):
        url = route.request.url
        path = url.split("/api/", 1)[1].split("?")[0]
        if path == "media/home" and "include=tracker" in url:
            return route.fulfill(
                json={
                    "rows": [
                        {
                            "key": "upgrades",
                            "title": "",
                            "filters": {"tracker": "upgrades", "view": "tracker-upgrades"},
                            "total": 1,
                            "rows": [UPGRADE],
                            "state": "ready",
                            "reason": "",
                            "threshold": 400,
                        }
                    ]
                }
            )
        if path == f"media/tracker/{HASH}/replace":
            return route.fulfill(
                json={
                    "available": True,
                    "film": "f-dune",
                    "old": {
                        "name": "Dune.2024.MULTi.1080p.x264",
                        "size": 14 * GB,
                        "own_score": 410,
                        "hash": "a" * 40,
                        "paths": ["/mnt/films/Dune"],
                        "seeding": True,
                        "hours": 412,
                        "ratio": 2.31,
                    },
                    "new": {"name": UPGRADE["tracker"]["name"], "size": 38 * GB},
                    "placement": {
                        "folder": "/mnt/films/Dune",
                        "fallback": False,
                        "reason": "together",
                        "free": 1e12,
                        "beside": "/mnt/films/Dune",
                        "beside_free": 1e12,
                    },
                    "problem": "",
                }
            )
        if path == f"media/tracker/{HASH}/download":
            body = json.loads(route.request.post_data)
            sent.append(body)
            if body.get("replace") and not body.get("override"):
                return route.fulfill(
                    status=409, json={"detail": "Radarr (Films) manages this folder."}
                )
            return route.fulfill(json={"ok": True})
        return route.fallback()

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page(locale="fr-FR", viewport={"width": 1280, "height": 900})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.route("**/api/media/**", media)
            sign_in(page, base)
            shell_navigate(page, "media")
            panel = page.frame_locator("#media-frame")
            panel.locator(".media-replace-toggle").first.click()
            panel.get_by_role("button", name="Télécharger", exact=True).click()
            dialog = panel.locator(".tl-guard-dialog")
            expect(dialog.locator("h2")).to_have_text("Radarr (Films) gère ce dossier.")
            expect(dialog.locator(".cancel")).to_be_focused()
            dialog.locator(".cancel").click()
            assert [b.get("override") for b in sent] == [None]
            panel.get_by_role("button", name="Télécharger", exact=True).click()
            panel.locator(".tl-guard-dialog .go").click()
            expect(panel.locator(".tl-guard-dialog")).to_have_count(0)
            assert [b.get("override") for b in sent] == [None, None, True]
            assert sent[2]["replace"] is True and sent[2]["client_id"] == sent[0]["client_id"]
            assert not errors
            browser.close()
    finally:
        server.should_exit = True
        thread.join(5)
