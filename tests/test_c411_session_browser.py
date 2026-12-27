"""Settings > Connections > c411: the account card and the sign-in window, in an actual browser."""

import os
import re
import socket
import sys
import threading
import time

import pytest
import uvicorn

from tests.c411_window_support import stand_ins  # noqa: F401
from tests.shell_support import shell_navigate
from tests.test_c411_session import ready, site  # noqa: F401
from torrentlinker import c411_window
from torrentlinker.c411_session import NotSignedIn

pytestmark = [
    pytest.mark.skipif(os.getenv("TL_WEB_BROWSER") != "1", reason="opt-in browser test"),
    pytest.mark.skipif(sys.platform != "linux", reason="Linux only"),
]


@pytest.mark.parametrize("phone", [False, True])
def test_leaving_the_extension(ready, stand_ins, monkeypatch, phone):  # noqa: F811
    """The old extension's tab leads to the sign-in; signed in, the card offers to remove it."""
    from fastapi.testclient import TestClient
    from playwright.sync_api import expect, sync_playwright

    from tests.test_companion_downloads import pair

    app, _, workspace = ready
    pair(TestClient(app))
    with socket.create_server(("127.0.0.1", 0)) as door:
        port = door.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
        thread = threading.Thread(target=server.run, args=([door],), daemon=True)
        thread.start()
        try:
            with sync_playwright() as pw:
                browser = pw.chromium.launch()
                size = {"width": 390, "height": 844} if phone else {"width": 1366, "height": 900}
                context = browser.new_context(
                    viewport=size, locale="fr-FR", is_mobile=phone, has_touch=phone
                )
                page, errors = context.new_page(), []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(f"http://127.0.0.1:{port}/")
                page.locator("#login-form input[type=password]").fill("test-password-long")
                page.locator("#login-form button.primary").click()
                page.locator("#login-form").wait_for(state="hidden")
                page.evaluate("location.hash = '#/setup/companion'")  # an older link
                panel = page.frame_locator("#settings-frame")
                tab = panel.get_by_role("tab", name="Compagnon")
                leaving = panel.get_by_text("Cette extension n’est plus nécessaire")
                expect(leaving).to_be_visible(timeout=15000)
                panel.get_by_role("button", name="Se connecter à c411").click()
                card = panel.locator("#c411-session")
                expect(card).to_contain_text("Pour l’instant, l’extension de votre navigateur")
                expect(tab).to_have_count(1)
                expect(card.get_by_role("checkbox", name="Télécharger")).to_be_disabled()
                if phone:  # the section buttons stay above the page, never over it
                    nav = panel.locator("#settings-navigation")
                    assert nav.evaluate("e => getComputedStyle(e).position") == "static"
                workspace.session.sign_in("sess-0123456789")
                panel.locator("#settings-navigation").get_by_role(
                    "button", name="Connexions", exact=True
                ).click()
                expect(card.get_by_role("status")).to_contain_text("Connecté en tant que")
                expect(tab).to_have_count(0)
                box = card.get_by_role("checkbox", name="Télécharger")
                box.uncheck()
                expect(box).not_to_be_checked()
                deadline = time.monotonic() + 5
                while workspace.session_downloads and time.monotonic() < deadline:
                    page.wait_for_timeout(50)
                assert not workspace.session_downloads
                if shots := os.getenv("TL_SHOTS"):
                    page.screenshot(path=f"{shots}/leaving-{'phone' if phone else 'laptop'}.png")
                card.get_by_role("button", name="Retirer l’extension").click()
                panel.get_by_role("button", name="Dissocier", exact=True).click()
                expect(card.get_by_role("button", name="Retirer l’extension")).to_have_count(0)
                expect(card.get_by_role("status")).to_contain_text("Connecté en tant que")
                assert not workspace.extension_paired and workspace.session.active
                # The older link now leads to the account card.
                page.evaluate("location.hash = '#/zen'")
                page.evaluate("location.hash = '#/setup/companion'")
                expect(card).to_be_visible(timeout=15000)
                expect(tab).to_have_count(0)
                assert errors == []
                browser.close()
        finally:
            server.should_exit = True
            thread.join(timeout=10)


@pytest.mark.parametrize("phone", [False, True])
def test_signing_in_and_out_from_the_card(ready, stand_ins, monkeypatch, phone):  # noqa: F811
    from playwright.sync_api import expect, sync_playwright

    app, _, workspace = ready
    code, keep = threading.Event(), workspace.session.sign_in
    monkeypatch.setattr(c411_window, "AGAIN", 0.1)

    def sign_in(*found):  # c411 refuses the session until the 2FA code
        if not code.is_set():
            raise NotSignedIn("not complete yet")
        return keep(*found)

    workspace.session.sign_in = sign_in
    with socket.create_server(("127.0.0.1", 0)) as door:
        port = door.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
        thread = threading.Thread(target=server.run, args=([door],), daemon=True)
        thread.start()
        try:
            with sync_playwright() as pw:
                browser = pw.chromium.launch()
                size = {"width": 390, "height": 844} if phone else {"width": 1366, "height": 900}
                context = browser.new_context(
                    viewport=size, locale="fr-FR", is_mobile=phone, has_touch=phone
                )
                page, errors = context.new_page(), []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(f"http://127.0.0.1:{port}/")
                page.locator("#login-form input[type=password]").fill("test-password-long")
                page.locator("#login-form button.primary").click()
                shell_navigate(page, "setup")
                panel = page.frame_locator("#settings-frame")
                card = panel.locator("#c411-session")
                expect(card.get_by_role("status")).to_have_text("Non connecté", timeout=15000)
                card.get_by_role("button", name="Se connecter à c411").click()
                view = panel.locator(".session-page img")
                expect(view).to_be_visible(timeout=15000)
                box, spot = view.bounding_box(), {"x": 40, "y": 30}
                (view.tap if phone else view.click)(position=spot)
                page.keyboard.type("né")
                page.keyboard.press("Tab")
                deadline = time.monotonic() + 10
                while "key 0xff09" not in stand_ins() and time.monotonic() < deadline:
                    page.wait_for_timeout(50)
                lines = stand_ins()
                assert "pointer 1 40 30" in lines
                # The dialog shrinks: a click still lands where the person sees it.
                page.set_viewport_size({"width": size["width"], "height": size["height"] - 200})
                page.wait_for_timeout(300)
                now = view.bounding_box()
                zoom = min(now["width"] / box["width"], now["height"] / box["height"])
                assert zoom < 1
                side = (now["width"] - box["width"] * zoom) / 2
                spot = {"x": side + 100 * zoom, "y": 80 * zoom}
                (view.tap if phone else view.click)(position=spot)
                page.wait_for_timeout(500)
                last = [x.split() for x in stand_ins() if x.startswith("pointer 1")][-1]
                assert abs(int(last[2]) - 100) < 3 and abs(int(last[3]) - 80) < 3
                assert [x for x in lines if x.startswith("key")] == [
                    *("key 0x6e", "key 0xe9", "key 0xff09")
                ]
                assert f"screen {round(box['width'])}x{round(box['height'])}" in " ".join(lines)
                expect(panel.locator("dialog.session-dialog")).to_be_visible()  # it waits
                offer = panel.locator(".session-offer")
                expect(offer).to_be_hidden()
                code.set()
                # Signed in: the window's browser offers to save the login, as any browser does.
                expect(offer).to_be_visible(timeout=15000)
                assert view.bounding_box()["height"] == now["height"]  # c411's page keeps its size
                if not phone:
                    stand_ins.answer("save")
                else:
                    offer.get_by_role("button", name="Terminer").click()
                expect(panel.locator("dialog.session-dialog")).to_have_count(0, timeout=15000)
                expect(card.get_by_role("status")).to_have_text(
                    re.compile(r"^Connecté en tant que Demo account · jusqu’au ")
                )
                box = card.get_by_role("checkbox", name="Me prévenir la veille de la fin")
                expect(box).to_be_checked()
                box.uncheck()
                expect(box).not_to_be_checked()
                page.on("dialog", lambda dialog: dialog.accept())
                saved = card.locator(".session-saved")
                if phone:
                    expect(saved).to_have_count(0)
                else:
                    expect(saved).to_contain_text("Identifiant enregistré : Demo")
                    saved.get_by_role("button", name="Oublier").click()
                    expect(saved).to_have_count(0)
                    assert workspace.session.saved_login() == b""
                card.get_by_role("button", name="Se déconnecter").click()
                expect(card.get_by_role("status")).to_have_text("Non connecté")
                # Closing the window by hand ends it on the server too.
                code.clear()
                card.get_by_role("button", name="Se connecter à c411").click()
                expect(view).to_be_visible(timeout=15000)
                if shots := os.getenv("TL_SHOTS"):
                    page.screenshot(path=f"{shots}/card-{'phone' if phone else 'laptop'}.png")
                panel.get_by_role("button", name="Annuler", exact=True).click()
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline:
                    state = context.request.get(f"http://127.0.0.1:{port}/api/c411-session").json()
                    if state["window"] == "closed":
                        break
                    page.wait_for_timeout(100)
                assert state["window"] == "closed" and errors == []
                browser.close()
        finally:
            server.should_exit = True
            thread.join(timeout=10)
