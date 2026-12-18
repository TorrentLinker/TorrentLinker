"""The Notifications page and the shared bell in a browser, in French as the owner uses it."""

import os
import socket
import threading
import time

import pytest

from tests.shell_support import shell_navigate, wait_for_server
from tests.test_web_plan_execution import prepared
from torrentlinker.accounts import OWNER, Permission
from torrentlinker.member_requests import FilmAsk
from torrentlinker.web.app import create_app

pytestmark = pytest.mark.skipif(os.getenv("TL_WEB_BROWSER") != "1", reason="opt-in browser test")


def ask(requests, account, title, numbers, now, ask_id=""):
    ids = []
    for n in numbers:
        film = f"tv-{title}:{n}"
        row = requests.ask_film(
            account, FilmAsk(film, f"{title} · saison {n}", "2021", 0, ask_id=ask_id), now=now + n
        )
        ids.append(row["id"])
    return ids


@pytest.fixture
def served(tmp_path):
    import uvicorn

    config, setup, _, _ = prepared(tmp_path)
    app = create_app(
        config,
        members_enabled=True,
        password="owner-password-test",
        service_override=setup,
        monitor_verifications=False,
    )
    accounts, requests, notices = app.state.accounts, app.state.requests, app.state.notifications
    lea = accounts.create(
        "Léa", "lea", {Permission.FILMS, Permission.REQUEST}, password="lea-password-test"
    )
    now = time.time() - 120
    seasons = ask(requests, lea, "Invincible", (1, 2, 3, 4), now, ask_id="ask-invincible")
    old = ask(requests, lea, "Severance", (1, 2), now - 7 * 86400, ask_id="")
    notices.collect()
    for identifier in seasons:
        requests.move(identifier, "accepted", OWNER)
    requests.move(old[0], "refused", OWNER, "Déjà en 4K")
    notices.collect()
    notices.emit(OWNER, "invitation", "Alex", "Invitation accepted")
    notices.emit(OWNER, "locked", "Sam", "Sign-in locked")
    for n in range(3):
        notices.emit(OWNER, "cross-added", f"Torrent {n}", "Added and verified", dedup=f"c{n}")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        worker = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        worker.start()
        try:
            wait_for_server(server, worker)
            yield app, f"http://127.0.0.1:{sock.getsockname()[1]}/"
        finally:
            server.should_exit = True
            worker.join(timeout=10)


def sign_in(browser, url, *, owner=True, size=(1600, 900)):
    page = browser.new_page(viewport={"width": size[0], "height": size[1]}, locale="fr-FR")
    page.add_init_script("localStorage.setItem('tl-language', 'fr')")
    page.goto(url)
    if owner:
        page.get_by_role("button", name="Je suis le propriétaire").click()
        page.get_by_label("Mot de passe du serveur").fill("owner-password-test")
    else:
        page.get_by_label("Identifiant").fill("lea")
        page.get_by_label("Mot de passe", exact=True).fill("lea-password-test")
    page.locator("#login-form button.primary").click()
    return page


def test_the_owner_page_groups_asks_filters_expands_and_leads_to_the_ask(served):
    from playwright.sync_api import expect, sync_playwright

    app, url = served
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            page = sign_in(browser, url)
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            shell_navigate(page, "notifications")
            view = page.locator("#view-notifications")
            chips = view.locator(".nf-pill")
            expect(chips).to_have_text(
                ["Tout 5", "Demandes 2", "Membres 2", "Torrents 1", "Système 0"], timeout=15000
            )
            expect(view.get_by_text("Marquer comme lues")).to_have_count(0)
            expect(view.get_by_role("heading", name="Notifications")).to_have_count(0)
            expect(view.get_by_role("heading", name="Aujourd’hui")).to_be_visible()
            ask_line = view.locator(".nf-entry", has_text="Invincible")
            expect(ask_line).to_contain_text("Léa demande Invincible · saisons 1–4")
            expect(ask_line.locator(".nf-state")).to_have_text("acceptée")
            expect(ask_line.locator(".nf-dot.on")).to_have_count(1)
            expect(
                view.locator(".nf-entry", has_text="3 torrents ajoutés en cross-seed")
            ).to_be_visible()
            expect(view).not_to_contain_text("Invitation accepted")
            expect(view).not_to_contain_text("Added and verified")
            # Reading the page cleared the count; the dots stay until the next visit.
            expect(page.locator("#notice-count b")).to_be_hidden()
            ask_line.locator(".nf-caret").click()
            expect(ask_line.locator(".nf-item")).to_have_count(4)
            chips.filter(has_text="Membres").click()
            expect(view.locator(".nf-entry")).to_have_count(2)
            expect(view.locator(".nf-entry").first).to_contain_text("a été bloqué")
            chips.filter(has_text="Système").click()
            expect(view.locator(".nf-empty")).to_be_visible()
            view.locator(".nf-bar .info").click()
            expect(page.locator("#tl-tip")).to_contain_text("supprimées au bout de 90 jours")
            page.keyboard.press("Escape")
            chips.filter(has_text="Tout").click()
            view.locator(".nf-entry", has_text="Invincible").locator(".nf-open").click()
            expect(page.locator("#view-requests")).to_be_visible()
            page.wait_for_url("**#/requests")
            expect(page.locator("#view-requests .request-row[data-landed]")).to_have_count(1)
            expect(page.locator("#view-requests .request-row[data-landed]")).to_contain_text(
                "Invincible"
            )
            # The page is a second visit: nothing is new any more.
            shell_navigate(page, "notifications")
            expect(view.locator(".nf-dot.on")).to_have_count(0)
            assert not errors
        finally:
            browser.close()


def test_the_bell_panel_marks_its_lines_read_and_closes(served):
    from playwright.sync_api import expect, sync_playwright

    app, url = served
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            page = sign_in(browser, url)
            shell_navigate(page, "setup")
            bell = page.locator("#notice-count")
            expect(bell.locator("b")).to_have_text("5", timeout=15000)  # lines, not notices
            bell.click()
            panel = page.locator("#nf-panel")
            expect(panel.locator(".nf-pline")).to_have_count(5)
            expect(panel.locator(".nf-pline").first).to_contain_text("3 torrents ajoutés")
            expect(panel.locator(".nf-pline", has_text="Sam a été bloqué")).to_be_visible()
            expect(panel.locator(".nf-dot.on")).to_have_count(5)
            expect(panel.get_by_role("button", name="Mes demandes")).to_have_count(0)
            expect(bell.locator("b")).to_be_hidden()
            assert not any(g["new"] for g in app.state.notifications.grouped(OWNER)["groups"])
            page.keyboard.press("Escape")
            expect(panel).to_have_count(0)
            bell.click()
            expect(panel).to_be_visible()
            page.mouse.click(800, 600)
            expect(panel).to_have_count(0)
            bell.click()
            expect(panel).to_be_visible()
            page.frame_locator("#settings-frame").locator("body").click()
            expect(panel).to_have_count(0)
            bell.click()
            panel.get_by_role("button", name="Tout voir").click()
            page.wait_for_url("**#/notifications")
            bell.click()
            panel.locator(".nf-pline", has_text="3 torrents ajoutés").click()
            page.wait_for_url("**#/torrents")
        finally:
            browser.close()


def test_medias_has_the_shared_bell_and_a_member_keeps_mes_demandes(served):
    from playwright.sync_api import expect, sync_playwright

    app, url = served
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            owner = sign_in(browser, url)
            shell_navigate(owner, "media")
            frame = owner.frame_locator("#media-frame")
            expect(frame.locator("#media-notice-bell")).to_be_visible(timeout=15000)
            expect(frame.locator("#media-requests-bell")).to_have_count(0)
            expect(frame.locator("#media-notice-bell b")).to_have_text("5")
            frame.locator("#media-notice-bell").click()
            expect(frame.locator("#nf-panel .nf-pline")).to_have_count(5)
            expect(frame.locator("#media-notice-bell b")).to_be_hidden()
            owner.keyboard.press("Escape")
            frame.locator("#media-notice-bell").click()
            expect(frame.locator("#nf-panel")).to_be_visible()
            owner.locator("#shell-navigation-frame").click(position={"x": 5, "y": 300})
            expect(frame.locator("#nf-panel")).to_have_count(0)
            member = sign_in(browser, url, owner=False)
            member.wait_for_url("**#/media/video")
            mframe = member.frame_locator("#media-frame")
            expect(mframe.locator("#media-notice-bell")).to_be_visible(timeout=15000)
            expect(mframe.locator("#media-notice-bell b")).to_have_text("2")
            mframe.locator("#media-notice-bell").click()
            panel = mframe.locator("#nf-panel")
            expect(
                panel.locator(".nf-pline", has_text="Vous avez demandé Invincible · saisons 1–4")
            ).to_be_visible()
            expect(panel.locator(".nf-pline", has_text="Severance")).to_be_visible()
            expect(mframe.locator("#media-notice-bell b")).to_be_hidden()
            panel.get_by_role("button", name="Mes demandes").click()
            expect(mframe.locator("#media-requests")).to_be_visible()
            expect(mframe.locator("#media-requests")).to_contain_text("Invincible")
            mframe.locator("#media-requests").get_by_role("button", name="Fermer").click()
            # Léa's own page lists only her lines.
            shell_navigate(member, "notifications")
            expect(member.locator("#view-notifications .nf-entry")).to_have_count(2)
            expect(member.locator("#view-notifications")).not_to_contain_text("Alex")
        finally:
            browser.close()


def test_a_phone_has_no_bell_in_its_bars_and_finds_it_in_the_menu(served):
    from playwright.sync_api import expect, sync_playwright

    app, url = served
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            page = sign_in(browser, url, size=(375, 812))
            page.locator("#workspace").wait_for(state="visible")
            expect(page.locator("#navigation-toggle")).to_have_class(
                "nav-dot has-activity", timeout=15000
            )
            expect(page.locator("#notice-count")).to_be_hidden()
            page.locator("#navigation-toggle").click()
            entry = page.frame_locator("#shell-navigation-frame").locator(
                '[data-view="notifications"]'
            )
            expect(entry.locator(".nf-menu-count")).to_have_text("5")
            entry.click()
            page.wait_for_url("**#/notifications")
            expect(page.locator("#navigation-toggle")).not_to_have_class("nav-dot has-activity")
            shell_navigate(page, "media")
            frame = page.frame_locator("#media-frame")
            expect(frame.locator("#media-notice-bell")).to_be_hidden()
            for name in ("Accueil", "Films", "Séries", "Reprendre"):
                tab = frame.locator(".media-browse-nav").get_by_role("button", name=name)
                tab.scroll_into_view_if_needed()  # the tabs that do not fit scroll sideways
                expect(tab).to_be_in_viewport()
            expect(frame.locator("#media-center-mode")).to_be_visible()
        finally:
            browser.close()
