# ruff: noqa: F811
"""The Trackers disparus tab of Torrents in a real browser (#50): two ticked groups, a bar pinned
under the list, a short confirmation before a removal, and a separate one for the obsolete tags.

The clients are fakes; nothing reaches a real client, a tracker or c411."""

from __future__ import annotations

import os
import time
from dataclasses import replace
from pathlib import Path

import pytest

from tests.shell_support import shell_navigate
from tests.test_files_media_browser import signed_in, window
from tests.test_follows_browser import served  # noqa: F401 - the fixture
from torrentlinker.domain import Torrent

pytestmark = pytest.mark.skipif(os.getenv("TL_WEB_BROWSER") != "1", reason="opt-in browser test")

DAY = 86400
GB = 10**9
C411, TR4KER, DEAD = (
    f"https://{host}/announce" for host in ("c411.org", "tr4ker.net", "tracker.example")
)


def h(number):
    return f"{number:040x}"


def held(number, name, url, *, tags=(), size=GB, save="/downloads", answered=None):
    files = {f"{name}/{name}.mkv": size}
    return Torrent(
        h(number),
        name,
        Path(save),
        files=files,
        size=size,
        tags=frozenset(tags),
        tracker=url,
        trackers=(url,),
        answered=(url,) if answered is None else answered,
        state="uploading",
    )


def fill(service, crossseeds=2):
    """Cross-seeds of tr4ker with their originals on c411, a sole holder, a host that went
    silent, and a c411 torrent that still carries tr4ker's tag."""
    client = service.setup.client()
    for number in range(crossseeds):
        name = f"Film.{number:02d}.2024.1080p-LIB"
        client.by_hash[h(10 + number)] = held(10 + number, name, C411, size=2 * GB)
        client.by_hash[h(100 + number)] = replace(
            held(100 + number, name, TR4KER, tags={"cross-seed", "tr4ker"}, size=2 * GB),
            answered=(),
        )
    sole = held(300, "Les.Choses.Simples.2023-TK", TR4KER, tags={"tr4ker"}, size=3 * GB)
    client.by_hash[h(300)] = replace(sole, save_path=Path("/downloads/choses"), answered=())
    silent = held(301, "Un.Petit.Truc.2024-XT", DEAD, size=GB, answered=())
    client.by_hash[h(301)] = replace(silent, save_path=Path("/downloads/petit"))
    client.by_hash[h(400)] = held(400, "Poor.Things.2023-LIB", C411, tags={"tr4ker", "keep"})
    for ago in (20, 15, 10, 5):  # listed every few days since, never answering
        service.setup.store.note_tracker_hosts(
            {"tracker.example": False}, time.time() - ago * DAY, 10 * DAY
        )
    return client


def test_the_tab_lists_both_groups_and_removes_only_what_is_ticked_after_confirming(served):
    from playwright.sync_api import expect, sync_playwright

    app, base, service, *_ = served
    client = fill(service)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page, errors = window(browser)
        signed_in(page, base)
        shell_navigate(page, "torrents")
        panel = page.frame_locator("#torrents-frame")
        tab = panel.locator("#tab-gone")
        expect(tab).to_contain_text("Trackers disparus")
        expect(tab.locator(".unreg-count")).to_have_text("4")
        tab.click()
        expect(panel.locator("#tab-gone")).to_have_attribute("aria-selected", "true")
        expect(panel.locator("#tab-torrents")).to_have_attribute("aria-selected", "false")
        groups = panel.locator(".gone-sub")
        expect(groups.nth(0)).to_contain_text("Cross-seeds")
        expect(groups.nth(1)).to_contain_text("Seuls à détenir leurs fichiers")
        expect(groups.nth(2)).to_contain_text("Étiquettes obsolètes")
        expect(groups.nth(0).locator("button.info")).to_have_count(1)  # explained behind ⓘ
        rows = panel.locator(".gone-tab-panel .repl-row")
        expect(rows.filter(has_text="Film.00.2024.1080p-LIB").first).to_contain_text("tr4ker.net")
        expect(rows.filter(has_text="Film.00.2024.1080p-LIB").first).to_contain_text("c411.org")
        expect(panel.locator("#gone-days")).to_have_value("14")
        remove = panel.locator("#gone-remove")
        expect(remove).to_be_disabled()
        expect(panel.locator(".gone-bar")).to_contain_text("Cochez les torrents à retirer.")
        # Ticking a group counts its torrents and their size in the pinned bar.
        panel.locator('[data-gone-all="crossseed"]').check()
        expect(panel.locator(".gone-bar")).to_contain_text("2 sélectionné(s)")
        expect(panel.locator(".gone-bar")).to_contain_text("3,7 Go")
        expect(remove).to_have_text("Retirer du client (2)")
        remove.click()
        dialog = panel.locator("#dialog")
        expect(dialog).to_contain_text("Retirer 2 torrent(s) du client ?")
        expect(dialog).to_contain_text("2 cross-seed(s)")
        expect(dialog).to_contain_text("Aucun fichier n’est supprimé.")
        expect(dialog).to_contain_text("qBittorrent")
        assert not dialog.locator(".gone-details").evaluate("e => e.open")  # the names are folded
        dialog.locator("summary").click()
        expect(dialog.locator(".gone-dlg li")).to_have_count(2)
        assert client.removed == []  # nothing before the confirmation
        dialog.get_by_role("button", name="Annuler").click()
        assert client.removed == []
        remove.click()
        dialog.get_by_role("button", name="Retirer du client").click()
        expect(panel.locator(".gone-sub")).to_have_count(2)  # the cross-seeds are gone
        assert sorted(client.removed) == [(h(100), False), (h(101), False)]
        assert h(10) in client.by_hash and h(11) in client.by_hash  # the originals keep seeding
        expect(tab.locator(".unreg-count")).to_have_text("2")
        assert errors == []
        browser.close()


def test_the_days_field_changes_which_silent_hosts_are_listed(served):
    from playwright.sync_api import expect, sync_playwright

    app, base, service, *_ = served
    fill(service)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page, errors = window(browser)
        signed_in(page, base)
        shell_navigate(page, "torrents")
        panel = page.frame_locator("#torrents-frame")
        panel.locator("#tab-gone").click()
        expect(panel.locator(".gone-tab-panel .repl-row", has_text="Un.Petit.Truc")).to_have_count(
            1
        )
        expect(panel.locator(".gone-tab-panel")).to_contain_text("sans réponse depuis 20 jours")
        panel.locator("#gone-days").fill("30")
        panel.locator("#gone-days").dispatch_event("change")
        expect(panel.locator(".gone-tab-panel .repl-row", has_text="Un.Petit.Truc")).to_have_count(
            0
        )
        expect(panel.locator("#gone-days")).to_have_value("30")
        assert errors == []
        browser.close()


def test_the_action_bar_stays_pinned_while_a_long_list_scrolls(served):
    from playwright.sync_api import expect, sync_playwright

    app, base, service, *_ = served
    fill(service, crossseeds=40)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page, errors = window(browser)
        signed_in(page, base)
        shell_navigate(page, "torrents")
        panel = page.frame_locator("#torrents-frame")
        panel.locator("#tab-gone").click()
        bar = panel.locator(".gone-bar")
        expect(bar).to_be_visible()
        expect(panel.locator(".gone-tab-panel .repl-row")).to_have_count(43)
        assert bar.evaluate("e => getComputedStyle(e).position") == "sticky"
        assert (
            panel.locator(".gone-tab-panel").evaluate("e => getComputedStyle(e).overflow")
            == "visible"
        )
        panel.locator(".gone-sub").first.scroll_into_view_if_needed()
        panel.locator(".gone-tab-panel .repl-row").nth(20).scroll_into_view_if_needed()
        expect(bar).to_be_in_viewport()
        panel.locator(".gone-tab-panel .repl-row").nth(40).scroll_into_view_if_needed()
        expect(bar).to_be_in_viewport()
        assert errors == []
        browser.close()


def test_the_obsolete_tags_have_their_own_confirmation_and_the_torrents_stay(served):
    from playwright.sync_api import expect, sync_playwright

    app, base, service, *_ = served
    client = fill(service)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page, errors = window(browser)
        signed_in(page, base)
        shell_navigate(page, "torrents")
        panel = page.frame_locator("#torrents-frame")
        panel.locator("#tab-gone").click()
        expect(panel.locator("#gone-untag")).to_have_text("Retirer ces étiquettes (1)")
        panel.locator("#gone-untag").click()
        dialog = panel.locator("#dialog")
        expect(dialog).to_contain_text("Retirer les étiquettes obsolètes ?")
        expect(dialog).to_contain_text("restent dans leur client")
        assert client.by_hash[h(400)].tags == {"tr4ker", "keep"}  # nothing before the confirmation
        dialog.get_by_role("button", name="Annuler").click()
        assert client.by_hash[h(400)].tags == {"tr4ker", "keep"}
        panel.locator("#gone-untag").click()
        dialog.get_by_role("button", name="Retirer les étiquettes").click()
        expect(panel.locator("#gone-untag")).to_have_count(0)
        assert client.by_hash[h(400)].tags == {"keep"}
        assert client.removed == [] and h(400) in client.by_hash
        assert errors == []
        browser.close()
