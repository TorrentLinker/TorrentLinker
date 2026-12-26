# ruff: noqa: F811
"""Opt-in browser coverage of the completion switches, Résultats d'Auto, Orphelins, Non enregistrés,
the subtitle tools and Nettoyage (#260-#264, #273, #281, #282). The clients, TMDb and the subtitle
providers are fakes; nothing reaches a real service."""

from __future__ import annotations

import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.file_features import FILES_ON
from tests.shell_support import settings_tab, shell_navigate
from tests.test_follows_browser import (  # noqa: F401 - `served` is the fixture
    DUNE,
    open_suivis,
    seed_follows,
    served,
    shot,
    until,
)
from torrentlinker.domain import Torrent

pytestmark = pytest.mark.skipif(os.getenv("TL_WEB_BROWSER") != "1", reason="opt-in browser test")

GB = 10**9


def signed_in(page, base, feature=None):
    page.goto(base)
    page.locator("#login-password").fill("test-password-long")
    page.locator("#login-form button").click()
    page.locator("#workspace").wait_for(state="visible")
    for name in {"files": list(FILES_ON)}.get(feature, [feature] if feature else []):
        assert page.request.post(
            base.rstrip("/") + "/api/settings/features/" + name,
            headers={"X-TorrentLinker": "1"},
            data={"enabled": True},
        ).ok
        page.reload()
        page.locator("#workspace").wait_for(state="visible")


def window(browser):
    page = browser.new_page(viewport={"width": 1280, "height": 1020}, locale="fr-FR")
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    return page, errors


def test_cross_seed_on_completion_switch_saves(served):  # noqa: F811
    from playwright.sync_api import expect, sync_playwright

    app, base, service, *_ = served
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page, errors = window(browser)
        signed_in(page, base, "cross-seed")
        shell_navigate(page, "setup")
        panel = page.frame_locator("#settings-frame")
        settings_tab(panel, "Indexeurs").click()
        rules = panel.locator("#cross-seed-rules")
        switch = rules.get_by_label("Cross-seed à la fin du téléchargement")
        expect(switch).not_to_be_checked()
        switch.check()
        until(lambda: service.setup.settings.cross_seed.on_completion is True)
        expect(rules.get_by_role("button", name="Aide sur le cross-seed à la fin")).to_be_visible()
        shot(page, "1-switches-cross-seed")
        switch.uncheck()
        until(lambda: service.setup.settings.cross_seed.on_completion is False)
        assert errors == []
        browser.close()


@pytest.mark.parametrize(
    ("locale", "message"),
    [
        ("fr-FR", "Radarr (Films) gère ce dossier."),
        ("en-US", "Radarr (Films) manages this folder."),
    ],
)
def test_auto_results_name_the_owner_in_the_readers_language(served, locale, message):
    from playwright.sync_api import expect, sync_playwright

    app, base, *_ = served
    film = SimpleNamespace(hash="a7" * 20, name="Metropolis.1927.1080p")
    app.state.auto_tidy._record("default", film, "skipped", "Radarr (Films) manages this folder.")
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(locale=locale)
        signed_in(page, base, "files")
        shell_navigate(page, "files")
        panel = page.frame_locator("#files-frame")
        panel.locator('[data-tab="organisation"]').click()
        row = panel.locator("#og-auto-results tbody tr").filter(has_text=film.name)
        expect(row.locator("td").nth(2)).to_have_text(message)
        browser.close()


def test_unpack_switch_saves_and_auto_results_name_each_release(served):  # noqa: F811
    from playwright.sync_api import expect, sync_playwright

    app, base, service, *_ = served
    tidy = app.state.auto_tidy
    seen = SimpleNamespace(hash="a1" * 20, name="Fallout.S02E04.MULTi.1080p.WEB.H264-NTb")
    failed = SimpleNamespace(hash="b2" * 20, name="Dune.Part.Two.2024.MULTi.1080p.BluRay-FW.rar")
    tidy._record("default", seen, "queued", "/mnt/series/Fallout/Saison 02")
    tidy._record(
        "default",
        failed,
        "failed",
        "Non dépaqueté, l'archive est intacte : le dossier existe déjà.",
    )
    assert {r["name"] for r in tidy.results()} == {seen.name, failed.name}
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page, errors = window(browser)
        signed_in(page, base, "files")
        shell_navigate(page, "files")
        panel = page.frame_locator("#files-frame")
        panel.locator('[data-tab="organisation"]').click()
        switch = panel.get_by_role("switch", name="Décompresser à la fin")
        expect(switch).to_have_attribute("aria-checked", "false")
        switch.click()
        expect(switch).to_have_attribute("aria-checked", "true")
        expect(panel.get_by_role("switch", name="Lier dans la bibliothèque")).to_be_visible()
        api = _api(base)
        assert api.get("/api/files/organisation").json()["unpack_on_completion"] is True
        shot(page, "2-switches-organisation")

        results = panel.locator("#og-auto-results")
        expect(results).to_contain_text("Résultats d’Auto")
        expect(results.locator("tbody tr")).to_have_count(2)
        expect(results).to_contain_text(seen.name)
        expect(results).to_contain_text(failed.name)
        expect(results.locator(".badge.bad")).to_have_text("Échec")
        expect(results).to_contain_text("l'archive est intacte")
        results.scroll_into_view_if_needed()
        shot(page, "6-raisons-auto")
        switch.click()
        expect(switch).to_have_attribute("aria-checked", "false")
        assert api.get("/api/files/organisation").json()["unpack_on_completion"] is False
        assert errors == []
        browser.close()


def _api(base):
    import httpx

    api = httpx.Client(base_url=base, headers={"X-TorrentLinker": "1"})
    assert api.post("/api/login", json={"password": "test-password-long"}).is_success
    return api


def test_the_stall_delay_saves_and_a_failed_follow_says_why_in_french(served):  # noqa: F811
    from playwright.sync_api import expect, sync_playwright

    app, base, service, indexers, infohash, library = served
    seed_follows(service, indexers, infohash, library)
    follows = service.feed_control.follows
    anatomie = next(r for r in follows._rows() if r["sent"])
    follows._note(anatomie["id"], "failed", "No progress for 72 hours.")
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page, errors = window(browser)
        rss = open_suivis(page, base)
        defaults = rss.locator(".follow-global .follow-defaults")
        retry = defaults.get_by_role("switch", name="Essayer une autre release")
        expect(retry).to_be_visible()
        stall = defaults.get_by_label("Sans progrès depuis (h)")
        expect(stall).to_have_value("72")
        stall.fill("48")
        stall.dispatch_event("change")
        until(lambda: follows.settings()["stall_hours"] == 48)
        shot(page, "3-switches-suivis-delai")
        row = rss.locator("#follows-body tbody tr").filter(has_text="Anatomie")
        expect(row.locator(".follow-failed")).to_have_text("Échec : Sans progrès depuis 72 h.")
        shot(page, "5-raisons-suivis")

        rss.locator("#follows-body tbody tr").filter(has_text="Furiosa").get_by_role(
            "button", name="Plus"
        ).click()
        rss.get_by_role("menuitem", name="Modifier…").click()
        dialog = rss.locator("dialog.follow-dialog")
        sheet = dialog.get_by_label("Sans progrès depuis (h)")
        expect(sheet).to_have_value("48")
        sheet.fill("24")
        sheet.dispatch_event("change")
        until(lambda: follows.settings()["stall_hours"] == 24)
        shot(page, "4-switches-modifier")
        assert errors == []
        browser.close()


def test_orphans_are_listed_and_sent_to_the_corbeille_as_a_task(served):  # noqa: F811
    from playwright.sync_api import expect, sync_playwright

    app, base, service, indexers, infohash, library = served
    root = library.parent
    stray = root / "Vieux.Film.1998.1080p.mkv"
    stray.write_bytes(b"s" * 2048)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page, errors = window(browser)
        signed_in(page, base, "files")
        shell_navigate(page, "files")
        panel = page.frame_locator("#files-frame")
        panel.locator('[data-tab="orphans"]').click()
        expect(panel.get_by_role("heading", name="Fichiers orphelins")).to_be_visible()
        rows = panel.locator(".x-list tbody tr")
        expect(rows).to_have_count(1)
        expect(rows).to_contain_text(stray.name)
        expect(panel.get_by_text("existing.epub")).to_have_count(0)  # a torrent uses it
        send = panel.get_by_role("button", name="Envoyer à la Corbeille")
        expect(send).to_be_disabled()
        panel.locator('[data-x="orph-pick"]').check()
        expect(send).to_be_enabled()
        shot(page, "7-orphelins")
        send.click()
        dialog = panel.locator("#dialog")
        expect(dialog).to_contain_text("1 fichier orphelin")
        dialog.get_by_role("button", name="Envoyer à la Corbeille").click()
        until(lambda: not stray.exists())
        panel.get_by_role("button", name="Actualiser").click()
        expect(panel.get_by_text("Aucun fichier orphelin.")).to_be_visible()
        panel.locator('[data-tab="tasks"]').click()
        expect(panel.get_by_text("Fichiers orphelins")).to_be_visible()
        assert (root / "existing.epub").exists()
        assert errors == []
        browser.close()


def test_the_unregistered_chip_opens_its_panel_and_opens_them_in_the_list(served):  # noqa: F811
    from playwright.sync_api import expect, sync_playwright

    app, base, service, *_ = served
    client = service.setup.client()
    for number, name in ((1, "Mickey.17.2025.MULTi.1080p"), (2, "Anatomie.d.une.chute.2023")):
        digest = f"{number:040x}"
        client.by_hash[digest] = Torrent(
            digest, name, Path("/downloads"), files={f"{name}.mkv": 1}, size=GB, state="uploading"
        )
    client.tracker_messages = lambda: {
        f"{1:040x}": ["Unregistered torrent"],
        f"{2:040x}": ["Torrent not registered with this tracker"],
        "a" * 40: ["Tracker responded: OK"],
    }
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page, errors = window(browser)
        signed_in(page, base)
        shell_navigate(page, "torrents")
        panel = page.frame_locator("#torrents-frame")
        panel.locator("#filters-toggle").click()
        chip = panel.locator("#unreg-chip")
        expect(chip).to_be_visible()
        chip.click()
        box = panel.locator(".unreg-panel")
        expect(box.locator("tbody tr")).to_have_count(2)
        expect(box).to_contain_text("Mickey.17.2025.MULTi.1080p")
        expect(box).to_contain_text("Torrent not registered with this tracker")
        expect(box.locator(".unreg-count")).to_have_text("2")
        expect(box).not_to_contain_text("Existing")
        shot(page, "8-non-enregistres")
        box.get_by_role("button", name="Ouvrir dans la liste").click()
        expect(panel.locator(".unreg-panel")).to_have_count(0)
        table = panel.locator("table.torrent-list tbody tr")
        expect(table).to_have_count(2)
        expect(panel.locator("table.torrent-list")).not_to_contain_text("Existing")
        assert errors == []
        browser.close()


def test_the_subtitle_tools_extract_a_track_and_search_the_providers(  # noqa: F811
    served, monkeypatch
):
    import json

    from playwright.sync_api import expect, sync_playwright

    app, base, service, indexers, infohash, library = served
    monkeypatch.setattr("torrentlinker.media.ffmpeg_available", lambda: True)
    media = service.media
    video = library / "Dune (2024)" / "dune.mkv"
    with media.db:
        media.db.execute(
            "INSERT INTO media_items VALUES (?,?,?,?,?,?,?,?)",
            (
                "lib-dune", "default", str(video), str(library), 12 * GB, 0, 1,
                json.dumps(
                    {
                        "kind": "video", "title": "Dune : Deuxième partie", "year": "2024",
                        "tmdb_id": DUNE, "duration": 9960, "language": "VF",
                        "release": "Dune.2024", "content_id": "c-dune", "series": "",
                        "embedded_subtitles": [
                            {"language": "fr", "format": "SubRip"},
                            {"language": "en", "format": "ASS", "sdh": True},
                            {"language": "en", "format": "PGS"},
                            {"language": "es", "format": "VobSub"},
                        ],
                    }
                ),
            ),
        )  # fmt: skip
    written = []

    def extract(client_id, identifier, number):
        written.append((identifier, number))
        return {"path": "Dune.Deuxieme.Partie.2024.fr.srt", "subtitles": []}

    monkeypatch.setattr(media, "extract_subtitle", extract)
    searched = []

    def search(client_id, identifier):
        searched.append(identifier)
        return {
            "added": [
                {"language": "fr", "provider": "OpenSubtitles", "hash_match": True,
                 "file": "Dune.Deuxieme.Partie.2024.fr.2.srt"}
            ],
            "missing": ["en"],
            "errors": [{"provider": "Podnapisi", "message": "Aucun résultat pour cette langue."}],
            "providers": [
                {"provider": "opensubtitles", "label": "OpenSubtitles", "configured": True,
                 "rate_limited_for": 0, "quota_remaining": 187, "quota_allowed": 200,
                 "quota_reset": "2026-12-12T00:00:00Z"},
            ],
        }  # fmt: skip

    monkeypatch.setattr(app.state.subtitles, "search_item", search)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page, errors = window(browser)
        signed_in(page, base)
        shell_navigate(page, "media")
        panel = page.frame_locator("#media-frame")
        # The panel answers only once it is connected to its host.
        panel.locator("body").evaluate(
            """async () => {
              while (!panelRequest) await new Promise((r) => setTimeout(r, 20));
              return mediaDetails('lib-dune');
            }"""
        )
        details = panel.locator("#media-details")
        tools = details.locator(".media-sub-tools")
        expect(tools).to_be_visible()
        expect(tools.get_by_role("heading", name="Pistes intégrées")).to_be_visible()
        tracks = tools.locator(".media-sub-track")
        expect(tracks).to_have_count(4)
        expect(tools.locator(".media-sub-track.image")).to_have_count(2)  # PGS and VobSub
        expect(tools.get_by_role("button", name="Extraire en .srt")).to_have_count(2)
        expect(tools.get_by_text("Image (PGS/VobSub) : non extractible")).to_have_count(2)
        tools.scroll_into_view_if_needed()
        shot(page, "9-sous-titres-extraire")
        tools.get_by_role("button", name="Extraire en .srt").first.click()
        expect(tools.locator(".media-sub-result").first).to_contain_text(
            "Dune.Deuxieme.Partie.2024.fr.srt"
        )
        assert written == [("lib-dune", 0)]
        tools.get_by_role("button", name="Chercher des sous-titres").click()
        found = tools.locator(".media-sub-search")
        expect(found).to_contain_text(
            "Ajouté : Français · OpenSubtitles · par empreinte du fichier"
        )
        expect(found).to_contain_text("Manquant : Anglais")
        expect(found).to_contain_text("Podnapisi : Aucun résultat pour cette langue.")
        expect(found).to_contain_text("Téléchargements restants : 187 sur 200")
        assert searched == ["lib-dune"]
        shot(page, "10-sous-titres-chercher")
        assert errors == []
        browser.close()


def test_nettoyage_adds_a_rule_and_keeps_a_listed_item(served):  # noqa: F811
    from playwright.sync_api import expect, sync_playwright

    app, base, service, *_ = served
    rules = app.state.cleanup
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page, errors = window(browser)
        signed_in(page, base, "files")
        shell_navigate(page, "files")
        panel = page.frame_locator("#files-frame")
        panel.locator('[data-tab="cleanup"]').click()
        expect(
            panel.get_by_text("Aucune règle : rien n’est jamais nettoyé tout seul.")
        ).to_be_visible()
        panel.get_by_role("button", name="Ajouter une règle").click()
        sheet = panel.locator("#dialog")
        sheet.locator('[data-f="older_days"]').fill("90")
        sheet.locator('[data-f="grace_days"]').fill("7")
        sheet.locator('[data-f="watched_by"]').select_option("any")
        shot(page, "14-nettoyage-regle")
        sheet.get_by_role("button", name="Enregistrer").click()
        until(lambda: len(rules.rules()) == 1)
        [rule] = rules.rules()
        assert (rule["older_days"], rule["watched_by"], rule["grace_days"]) == (90, "any", 7)
        assert rule["client"] == service.setup.settings.default_client_id
        expect(panel.locator(".x-rule")).to_have_count(1)
        expect(panel.locator(".x-rule")).to_contain_text("vus par au moins un compte")

        now = time.time()
        with rules._db:
            for key, label, kind, state, reason, size in (
                ("f:le-grand-bleu", "Le Grand Bleu (1988)", "film", "listed", "", 17 * GB),
                ("s:lost-s03", "Lost · Saison 3", "season", "waiting-share",
                 "Le torrent partage encore.", 24 * GB),
            ):  # fmt: skip
                rules._db.execute(
                    "INSERT INTO candidate (rule_id, client, key, label, kind, paths, size,"
                    " matched, state, reason) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (rule["id"], rule["client"], key, label, kind, "[]", size, now, state, reason),
                )
        with rules._db:
            rules._db.execute(
                "INSERT INTO candidate (rule_id, client, key, label, kind, paths, size, matched,"
                " state, reason, acted) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (rule["id"], rule["client"], "f:taken", "Taken (2008)", "film", "[]", 15 * GB,
                 now - 9 * 86400, "trashed", "", now - 86400),
            )  # fmt: skip
        panel.locator('[data-tab="orphans"]').click()
        panel.locator('[data-tab="cleanup"]').click()
        coming = panel.locator("section.sect", has=page.locator("h3", has_text="À venir"))
        expect(coming.locator("tbody tr")).to_have_count(2)
        expect(coming).to_contain_text("En attente de la fin du partage")
        expect(panel.locator("section.sect", has_text="Mis à la Corbeille")).to_contain_text(
            "Taken (2008)"
        )
        shot(page, "13-nettoyage")
        coming.locator("tbody tr", has_text="Le Grand Bleu").get_by_role(
            "button", name="Garder"
        ).click()
        kept = panel.locator("section.sect", has=page.locator("h3", has_text="Gardés"))
        expect(kept).to_contain_text("Le Grand Bleu (1988)")
        expect(coming.locator("tbody tr")).to_have_count(1)
        assert [k["label"] for k in rules.kept()] == ["Le Grand Bleu (1988)"]
        kept.get_by_role("button", name="Ne plus garder").click()
        expect(kept).to_contain_text("Rien de gardé.")
        assert rules.kept() == []

        # A media server the last pass could not read is named (#48), and only then.
        warning = panel.locator(".note.warn")
        expect(warning).to_have_count(0)
        rules.unreadable = ["plex"]
        panel.locator('[data-tab="orphans"]').click()
        panel.locator('[data-tab="cleanup"]').click()
        expect(warning).to_contain_text("Plex n’a pas pu être lu au dernier passage.")
        warning.locator("button.info").click()
        expect(panel.get_by_text("rien ne part à la Corbeille sur sa seule parole")).to_be_visible()
        rules.unreadable = []
        panel.locator('[data-tab="orphans"]').click()
        panel.locator('[data-tab="cleanup"]').click()
        expect(coming).to_be_visible()
        expect(warning).to_have_count(0)
        assert errors == []
        browser.close()
