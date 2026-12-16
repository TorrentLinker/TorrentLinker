# ruff: noqa: F811
"""The Remplacements c411 tab of Torrents in a real browser (#322): read-only, ordered by deadline.

The clients and c411 are fakes; nothing reaches a real service."""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from tests.file_features import FILES_ON
from tests.shell_support import shell_navigate
from tests.test_c411_replacements import Session, deleted, h, iso, superseded
from tests.test_files_media_browser import signed_in, window
from tests.test_follows_browser import served  # noqa: F401 - the fixture
from torrentlinker.domain import Torrent

pytestmark = pytest.mark.skipif(os.getenv("TL_WEB_BROWSER") != "1", reason="opt-in browser test")

DAY = 86400


def notifications(now):
    return [
        deleted(
            1,
            h("1"),
            torrentName="Furiosa.A.Mad.Max.Saga.2024.1080p.VOSTFR.BluRay.x264-LIB",
            reasonCode="uploader_request",
            publicNote="Subtitles are out of sync",
            replacement={"infoHash": h("9"), "name": "Furiosa.2024.1080p.VOSTFR.BluRay.x264-LIB"},
            freeDownloadUntil=iso(now + 7 * DAY),
        ),
        superseded(
            "s-2",
            h("2"),
            h("8"),
            reason="Remplacement : meilleure langue",
            supersededTorrent={
                "name": "Dune.Part.Two.2024.2160p.VFF.WEB-DL.x265-LIB",
                "infoHash": h("2"),
            },
            freeDownloadUntil=iso(now + 2 * DAY),
        ),
        deleted(3, h("3"), torrentName="Oppenheimer.2023.2160p.MULTI.Remux.x265-LIB"),
        deleted(
            4,
            h("4"),
            torrentName="Poor.Things.2023.1080p.MULTI.BluRay.x264-LIB",
            freeDownloadUntil=iso(now - 3 * DAY),
        ),
        deleted(5, h("7"), torrentName="Not.In.Any.Client.2020.1080p-LIB"),
    ]


def test_the_tab_lists_the_notified_torrents_by_deadline_and_changes_nothing(served):
    from playwright.sync_api import expect, sync_playwright

    app, base, service, *_ = served
    client = service.setup.client()
    for number, name in (
        (1, "Furiosa.A.Mad.Max.Saga.2024.1080p.VOSTFR.BluRay.x264-LIB"),
        (2, "Dune.Part.Two.2024.2160p.VFF.WEB-DL.x265-LIB"),
        (3, "Oppenheimer.2023.2160p.MULTI.Remux.x265-LIB"),
        (4, "Poor.Things.2023.1080p.MULTI.BluRay.x264-LIB"),
    ):
        client.by_hash[h(str(number))] = Torrent(
            h(str(number)), name, Path("/downloads"), files={name + ".mkv": 1}, size=10**9
        )
    session = Session([notifications(time.time())])
    service.torrents_workspace.session = session
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page, errors = window(browser)
        signed_in(page, base)
        shell_navigate(page, "torrents")
        panel = page.frame_locator("#torrents-frame")
        tab = panel.locator("#tab-repl")
        expect(tab).to_contain_text("Remplacements c411")
        expect(panel.locator("#tab-torrents")).to_have_attribute("aria-selected", "true")
        assert session.reads == []  # showing the tab strip never calls c411
        tab.click()
        rows = panel.locator(".repl-row")
        expect(rows).to_have_count(4)  # the fifth is held by no client: kept, not shown
        titles = rows.locator(".repl-title b")
        expect(titles).to_have_text(
            ["Dune", "Furiosa A Mad Max Saga", "Poor Things", "Oppenheimer"]
        )
        expect(rows.nth(0)).to_contain_text("Nouvelle version")
        expect(rows.nth(0)).to_contain_text("Gratuit jusqu’au")
        expect(rows.nth(0).locator(".repl-deadline")).to_have_class("repl-deadline soon")
        expect(rows.nth(1)).to_contain_text("Retiré")
        expect(rows.nth(1)).to_contain_text("Remplaçant : 1080p · VOSTFR · BluRay")
        expect(rows.nth(2).locator(".repl-deadline")).to_contain_text("dépassé")
        expect(rows.nth(3).locator(".repl-deadline")).to_have_count(0)
        expect(panel.locator(".repl-panel .unreg-count")).to_have_text("4")
        expect(tab.locator(".unreg-count")).to_have_text("4")
        # The reason and the uploader's note sit behind ⓘ.
        rows.nth(1).locator("button.info").click()
        expect(panel.locator("#tl-tip")).to_contain_text("retiré par son uploader")
        expect(panel.locator("#tl-tip")).to_contain_text("Note de l’uploader")
        expect(panel.locator("#tl-tip")).to_contain_text("Subtitles are out of sync")
        page.keyboard.press("Escape")
        # A torrent with a new version is replaced; one without is removed from its client.
        expect(panel.get_by_role("button", name="Remplacer")).to_have_count(2)
        expect(panel.get_by_role("button", name="Retirer du client")).to_have_count(2)
        expect(rows.nth(2).get_by_role("button", name="Retirer du client")).to_have_count(1)
        expect(rows.nth(0).get_by_role("button", name="Retirer du client")).to_have_count(0)
        expect(rows.nth(0).get_by_role("button", name="Remplacer")).to_have_count(1)
        assert len(session.reads) == 1  # read once, as the tab opened, never marked read
        assert all(p.startswith("/api/notifications?") for p in session.reads)
        panel.get_by_role("button", name="Actualiser").click()
        until(lambda: len(session.reads) == 2)
        expect(panel.get_by_text("Notifications c411 relues : rien de nouveau.")).to_be_visible()
        expect(panel.get_by_role("button", name="Actualiser")).to_be_enabled()
        # Back to the torrents.
        panel.locator("#tab-torrents").click()
        expect(panel.locator(".repl-tab-panel")).to_have_count(0)
        expect(panel.locator("table.torrent-list")).to_be_visible()
        assert errors == []
        browser.close()


def until(condition, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(0.05)
    raise AssertionError("condition not reached")


def test_without_the_companion_the_tab_says_how_to_connect_it(served):
    from playwright.sync_api import expect, sync_playwright

    app, base, service, *_ = served
    service.torrents_workspace.session = Session(paired=False)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page, errors = window(browser)
        signed_in(page, base)
        shell_navigate(page, "torrents")
        panel = page.frame_locator("#torrents-frame")
        panel.locator("#tab-repl").click()
        expect(panel.locator(".repl-panel")).to_contain_text("Connectez le companion")
        expect(panel.get_by_role("button", name="Actualiser")).to_be_disabled()
        assert errors == []
        browser.close()


def test_the_tab_fits_a_phone(served):
    from playwright.sync_api import expect, sync_playwright

    app, base, service, *_ = served
    client = service.setup.client()
    name = "Dune.Part.Two.2024.2160p.VFF.WEB-DL.x265-LIB"
    client.by_hash[h("2")] = Torrent(h("2"), name, Path("/downloads"), files={name: 1}, size=10**9)
    service.torrents_workspace.session = Session([notifications(time.time())])
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 800}, locale="fr-FR")
        signed_in(page, base)
        shell_navigate(page, "torrents")
        panel = page.frame_locator("#torrents-frame")
        panel.locator("#tab-repl").click()
        expect(panel.locator(".repl-row")).to_have_count(1)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        browser.close()


def test_removing_a_torrent_c411_deleted_asks_first_and_keeps_the_files(served):
    from playwright.sync_api import expect, sync_playwright

    app, base, service, *_ = served
    client = service.setup.client()
    name = "Oppenheimer.2023.2160p.MULTI.Remux.x265-LIB"
    client.by_hash[h("3")] = Torrent(
        h("3"), name, Path("/downloads"), files={name + ".mkv": 1}, size=10**9
    )
    service.torrents_workspace.session = Session([notifications(time.time())])
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page, errors = window(browser)
        signed_in(page, base)
        shell_navigate(page, "torrents")
        panel = page.frame_locator("#torrents-frame")
        panel.locator("#tab-repl").click()
        row = panel.locator(".repl-row")
        expect(row).to_have_count(1)
        row.get_by_role("button", name="Retirer du client").click()
        dialog = panel.locator("#dialog")
        expect(dialog).to_contain_text("Retirer du client ?")
        expect(dialog).to_contain_text("Oppenheimer")
        expect(dialog).to_contain_text("ne sont pas supprimés")
        assert client.removed == []  # asking sends nothing
        dialog.get_by_role("button", name="Annuler").click()
        assert client.removed == [] and h("3") in client.by_hash
        row.get_by_role("button", name="Retirer du client").click()
        dialog.get_by_role("button", name="Retirer du client").click()
        until(lambda: client.removed == [(h("3"), False)])  # the torrent, never its data
        expect(panel.locator(".repl-sub")).to_have_text("Terminés")
        done = panel.locator(".repl-row.done")
        expect(done).to_have_count(1)
        expect(done).to_contain_text("Retiré du client")
        expect(done.get_by_role("button")).to_have_count(1)  # only its info box
        expect(panel.locator(".repl-panel .unreg-count")).to_have_text("0")
        assert errors == []
        browser.close()


def test_a_refused_removal_is_shown_on_its_row(served):
    from playwright.sync_api import expect, sync_playwright

    app, base, service, *_ = served
    client = service.setup.client()
    name = "Oppenheimer.2023.2160p.MULTI.Remux.x265-LIB"
    client.by_hash[h("3")] = Torrent(h("3"), name, Path("/downloads"), files={name: 1}, size=10**9)

    def refuse(hash, *, delete_files=False):
        raise RuntimeError("client said no")

    client.remove = refuse
    service.torrents_workspace.session = Session([notifications(time.time())])
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page, errors = window(browser)
        signed_in(page, base)
        shell_navigate(page, "torrents")
        panel = page.frame_locator("#torrents-frame")
        panel.locator("#tab-repl").click()
        panel.get_by_role("button", name="Retirer du client").click()
        panel.locator("#dialog").get_by_role("button", name="Retirer du client").click()
        expect(panel.locator(".repl-row .repl-error")).to_contain_text("client said no")
        expect(panel.locator(".repl-sub")).to_have_count(0)
        expect(panel.get_by_role("button", name="Retirer du client")).to_have_count(1)
        browser.close()


def test_replacing_a_superseded_torrent_asks_first_then_shows_the_download_and_the_swap(
    served, monkeypatch
):
    from playwright.sync_api import expect, sync_playwright

    from torrentlinker import c411_replace

    app, base, service, *_ = served
    client = service.setup.client()
    old = "Dune.Part.Two.2024.2160p.VFF.WEB-DL.x265-LIB"
    new = "Dune.Part.Two.2024.2160p.MULTI.WEB-DL.x265-LIB"
    client.by_hash[h("2")] = Torrent(
        h("2"), old, Path("/downloads"), files={old + ".mkv": 1}, size=10**9
    )
    sent: list[tuple[str, str]] = []

    def fake_send(setup, infohash, name, folder):
        sent.append((infohash, str(folder)))
        client.by_hash[infohash] = Torrent(
            infohash, new, Path("/downloads"), files={new + ".mkv": 1}, progress=0.4,
            state="downloading", size=10**9,
        )  # fmt: skip
        return c411_replace.SENT, ""

    monkeypatch.setattr(c411_replace, "send", fake_send)
    service.setup.settings.feature_choices.update(FILES_ON)  # replacing swaps Library files
    service.torrents_workspace.session = Session([notifications(time.time())])
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page, errors = window(browser)
        signed_in(page, base)
        shell_navigate(page, "torrents")
        panel = page.frame_locator("#torrents-frame")
        panel.locator("#tab-repl").click()
        row = panel.locator(".repl-row")
        expect(row).to_have_count(1)
        row.get_by_role("button", name="Remplacer").click()
        dialog = panel.locator("#dialog")
        expect(dialog).to_contain_text("Remplacer par la nouvelle version ?")
        expect(dialog).to_contain_text("2160p")
        expect(dialog).to_contain_text(
            "L’ancien torrent n’est retiré qu’une fois le nouveau terminé"
        )
        expect(dialog).to_contain_text("ce téléchargement ne compte pas dans votre download")
        assert sent == []  # asking sends nothing
        dialog.get_by_role("button", name="Annuler").click()
        assert sent == [] and h("2") in client.by_hash
        row.get_by_role("button", name="Remplacer").click()
        dialog.get_by_role("button", name="Remplacer").click()
        until(lambda: len(sent) == 1)
        expect(row.locator(".repl-tag.work")).to_contain_text("Téléchargement du remplaçant · 40 %")
        expect(row.locator(".progress")).to_be_visible()
        expect(row).to_contain_text("L’ancien torrent sera retiré quand celui-ci sera terminé.")
        expect(row.get_by_role("button", name="Remplacer")).to_have_count(0)
        assert client.removed == [] and h("2") in client.by_hash
        # The new torrent completes: the runner swaps the files and removes the old torrent.
        client.by_hash[h("8")] = Torrent(
            h("8"), new, Path("/downloads"), files={new + ".mkv": 1}, progress=1.0,
            state="uploading", size=10**9,
        )  # fmt: skip
        app.state.replacements.tick(client, "default")
        expect(panel.locator(".repl-sub")).to_have_text("Terminés", timeout=10_000)
        done = panel.locator(".repl-row.done")
        expect(done).to_contain_text("Fichiers échangés")
        assert client.removed == [(h("2"), False)]
        expect(panel.locator(".repl-panel .unreg-count")).to_have_text("0")
        assert errors == []
        browser.close()


def test_a_failed_replacement_is_shown_on_its_row_and_the_old_torrent_stays(served, monkeypatch):
    from playwright.sync_api import expect, sync_playwright

    from torrentlinker import c411_replace

    app, base, service, *_ = served
    client = service.setup.client()
    old = "Dune.Part.Two.2024.2160p.VFF.WEB-DL.x265-LIB"
    client.by_hash[h("2")] = Torrent(
        h("2"), old, Path("/downloads"), files={old + ".mkv": 1}, size=10**9
    )
    monkeypatch.setattr(c411_replace, "send", lambda *args: (c411_replace.FAILED, "c411 said no"))
    service.setup.settings.feature_choices.update(FILES_ON)
    service.torrents_workspace.session = Session([notifications(time.time())])
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page, errors = window(browser)
        signed_in(page, base)
        shell_navigate(page, "torrents")
        panel = page.frame_locator("#torrents-frame")
        panel.locator("#tab-repl").click()
        panel.get_by_role("button", name="Remplacer").click()
        panel.locator("#dialog").get_by_role("button", name="Remplacer").click()
        expect(panel.locator(".repl-row .repl-error")).to_contain_text("c411 said no")
        expect(panel.locator(".repl-row .repl-error")).to_contain_text("n’ont pas été touchés")
        expect(panel.get_by_role("button", name="Remplacer")).to_have_count(1)
        assert client.removed == [] and h("2") in client.by_hash
        assert errors == []
        browser.close()


GROUP_NAMES = {
    1: "Furiosa.A.Mad.Max.Saga.2024.1080p.VOSTFR.BluRay.x264-LIB",
    2: "Dune.Part.Two.2024.2160p.VFF.WEB-DL.x265-LIB",
    3: "Oppenheimer.2023.2160p.MULTI.Remux.x265-LIB",
    4: "Poor.Things.2023.1080p.MULTI.BluRay.x264-LIB",
}


def group_client(service):
    client = service.setup.client()
    for number, name in GROUP_NAMES.items():
        client.by_hash[h(str(number))] = Torrent(
            h(str(number)), name, Path("/downloads"), files={name + ".mkv": 1}, size=10**9
        )
    service.torrents_workspace.session = Session([notifications(time.time())])
    return client


def test_group_remove_lists_the_titles_and_removes_the_selected_rows(served):
    from playwright.sync_api import expect, sync_playwright

    app, base, service, *_ = served
    client = group_client(service)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page, errors = window(browser)
        signed_in(page, base)
        shell_navigate(page, "torrents")
        panel = page.frame_locator("#torrents-frame")
        panel.locator("#tab-repl").click()
        expect(panel.locator(".repl-pick")).to_have_count(4)
        expect(panel.locator("#repl-bar")).to_be_hidden()
        panel.locator("#repl-pick-gone").click()
        bar = panel.locator("#repl-bar")
        expect(bar).to_contain_text("2 sélectionnés")
        expect(bar.get_by_role("button", name="Retirer du client (2)")).to_be_enabled()
        expect(bar.get_by_role("button", name="Remplacer (0)")).to_be_disabled()
        bar.get_by_role("button", name="Retirer du client (2)").click()
        dialog = panel.locator("#dialog")
        expect(dialog).to_contain_text("Retirer 2 torrents du client ?")
        expect(dialog).to_contain_text("Oppenheimer")
        expect(dialog).to_contain_text("Poor Things")
        expect(dialog).to_contain_text("ne sont pas supprimés")
        assert client.removed == []  # asking sends nothing
        dialog.get_by_role("button", name="Retirer (2)").click()
        until(lambda: sorted(client.removed) == sorted([(h("3"), False), (h("4"), False)]))
        expect(panel.locator(".repl-row.done")).to_have_count(2)
        expect(panel.locator("#repl-bar")).to_be_hidden()
        assert h("1") in client.by_hash and h("2") in client.by_hash
        assert errors == []
        browser.close()


def test_group_replace_runs_each_selected_row_and_the_selection_can_be_cleared(served, monkeypatch):
    from playwright.sync_api import expect, sync_playwright

    from torrentlinker import c411_replace

    app, base, service, *_ = served
    client = group_client(service)
    sent: list[str] = []

    def fake_send(setup, infohash, name, folder):
        sent.append(infohash)
        client.by_hash[infohash] = Torrent(
            infohash, name, Path("/downloads"), files={name + ".mkv": 1}, progress=0.1,
            state="downloading", size=10**9,
        )  # fmt: skip
        return c411_replace.SENT, ""

    monkeypatch.setattr(c411_replace, "send", fake_send)
    service.setup.settings.feature_choices.update(FILES_ON)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page, errors = window(browser)
        signed_in(page, base)
        shell_navigate(page, "torrents")
        panel = page.frame_locator("#torrents-frame")
        panel.locator("#tab-repl").click()
        panel.locator("#repl-all").check()
        bar = panel.locator("#repl-bar")
        expect(bar).to_contain_text("4 sélectionnés")
        expect(bar.get_by_role("button", name="Remplacer (2)")).to_be_enabled()
        expect(bar.get_by_role("button", name="Retirer du client (2)")).to_be_enabled()
        bar.get_by_role("button", name="Annuler la sélection").click()
        expect(bar).to_be_hidden()
        panel.locator("#repl-pick-replace").click()
        expect(bar).to_contain_text("2 sélectionnés")
        bar.get_by_role("button", name="Remplacer (2)").click()
        dialog = panel.locator("#dialog")
        expect(dialog).to_contain_text("Remplacer 2 torrents ?")
        expect(dialog).to_contain_text("Encore gratuits (2)")
        assert sent == []  # asking sends nothing
        dialog.get_by_role("button", name="Remplacer (2)").click()
        until(lambda: len(sent) == 2)
        expect(panel.locator(".repl-tag.work")).to_have_count(2)
        expect(bar).to_be_hidden()
        assert client.removed == []  # the old torrents stay until the new ones finish
        assert errors == []
        browser.close()
