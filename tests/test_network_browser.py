"""Settings > Connections > Network and VPN in an actual browser, with a WireGuard server run
here: added from a file, tested, used by the whole app, dropped, removed."""

import os
import socket
import threading

import pytest
import uvicorn

from tests.test_network_tunnels import SING_BOX, free, running, site, until, wireguard  # noqa: F401
from torrentlinker import net, network

pytestmark = [
    pytest.mark.skipif(os.getenv("TL_WEB_BROWSER") != "1", reason="opt-in browser test"),
    pytest.mark.skipif(not SING_BOX, reason="sing-box is not installed"),
]


@pytest.mark.parametrize("phone", [False, True])
def test_a_vpn_from_its_file_to_its_removal(
    tmp_path,
    site,  # noqa: F811
    running,  # noqa: F811
    monkeypatch,
    phone,
):
    from playwright.sync_api import expect, sync_playwright

    from torrentlinker.web.app import create_app

    monkeypatch.setenv("TL_SING_BOX", SING_BOX)
    monkeypatch.setattr(network, "WATCH", 1.0)
    monkeypatch.setattr(net, "TRACE_URL", "http://site.test/trace")
    provider, text = wireguard(tmp_path, site, free(socket.SOCK_DGRAM))
    running(provider)
    (tmp_path / "Proton VPN.conf").write_text(text)
    app = create_app(tmp_path / "config", password="test-password-long")
    shots = os.getenv("TL_SHOTS")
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
                page.on("dialog", lambda dialog: dialog.accept())

                def shot(name):
                    if shots:
                        kind = "phone" if phone else "laptop"
                        page.screenshot(path=f"{shots}/network-{name}-{kind}.png")

                page.goto(f"http://127.0.0.1:{port}/")
                page.locator("#login-form input[type=password]").fill("test-password-long")
                page.locator("#login-form button.primary").click()
                page.locator("#login-form").wait_for(state="hidden")
                page.evaluate("location.hash = '#/setup/network'")
                panel = page.frame_locator("#settings-frame")
                card = panel.locator("#network-card")
                expect(card).to_be_visible(timeout=15000)
                routes = panel.locator("#network-routes")
                add = card.get_by_role("button", name="Ajouter un VPN ou un proxy")

                # A proxy first, from its fields; a wrong address is said in French.
                add.click()
                dialog = panel.locator("dialog[open]")
                dialog.get_by_label("Type").select_option("socks5")
                dialog.get_by_label("Adresse").fill("http://proxy")
                dialog.get_by_role("button", name="Ajouter", exact=True).click()
                expect(dialog).to_contain_text("une adresse IP seulement")
                dialog.get_by_label("Adresse").fill("192.168.1.5")
                dialog.get_by_label("Nom", exact=True).fill("Proxy du serveur")
                dialog.get_by_label("Mot de passe").fill("a password")
                dialog.get_by_role("button", name="Ajouter", exact=True).click()
                row = card.locator(".net-row")
                expect(row).to_have_count(1)
                expect(row).to_contain_text("Non utilisé · 192.168.1.5:1080")

                # The VPN, from the provider's file; tested before it is added.
                add.click()
                dialog.locator("input[type=file]").set_input_files(tmp_path / "Proton VPN.conf")
                expect(dialog.get_by_label("Nom", exact=True)).to_have_value("Proton VPN")
                dialog.get_by_role("button", name="Tester").click()
                expect(dialog.locator(".test-result")).to_contain_text(
                    "185.107.56.12, Pays-Bas", timeout=20000
                )
                shot("dialog")
                dialog.get_by_role("button", name="Ajouter", exact=True).click()
                expect(row).to_have_count(2)
                routes.get_by_label("Toute l’application").select_option(label="Proton VPN")
                routes.get_by_role("button", name="Enregistrer").click()
                vpn = row.filter(has_text="WireGuard")
                expect(vpn).to_contain_text("Connecté", timeout=20000)
                vpn.get_by_role("button", name="Tester").click()
                expect(vpn).to_contain_text("Connecté · 185.107.56.12, Pays-Bas", timeout=20000)
                shot("connected")
                routes.get_by_label("Toute l’application").select_option("by")
                expect(routes.locator(".net-service")).to_have_count(5)
                routes.get_by_label("Assistant").select_option("")
                routes.get_by_role("button", name="Enregistrer").click()
                expect(vpn).to_contain_text("Connecté", timeout=20000)
                assert until(lambda: net.route("assistant", "example.org") is None)
                page.wait_for_timeout(300)  # the page draws the answer
                expect(routes.get_by_label("Assistant")).to_have_value("")
                if shots:
                    routes.scroll_into_view_if_needed()
                    shot("services")
                assert net.route("assistant", "example.org") is None
                assert net.route("trackers", "c411.org").startswith("socks5h://app:")

                # Edited without giving the file again.
                vpn.get_by_role("button", name="Modifier").click()
                dialog.get_by_label("Nom", exact=True).fill("Mon VPN")
                dialog.get_by_role("button", name="Enregistrer").click()
                expect(card).to_contain_text("Mon VPN")
                expect(vpn).to_contain_text("Connecté", timeout=20000)

                provider.kill()
                expect(vpn).to_contain_text("Déconnecté", timeout=45000)
                assert net.route("trackers", "c411.org") == net.BLOCKED
                shot("dropped")
                vpn.get_by_role("button", name="Retirer").click()
                expect(row).to_have_count(1)
                chosen = routes.get_by_label("c411 et les autres indexeurs")
                expect(chosen.locator("option:checked")).to_contain_text("Retirée")
                assert net.route("trackers", "c411.org") == net.BLOCKED

                # The older Proxy box is gone from Services.
                panel.get_by_role("tab", name="Services").click()
                expect(panel.get_by_label("Adresse du proxy")).to_have_count(0)
                assert page.evaluate(
                    "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
                )
                assert errors == []
                browser.close()
        finally:
            server.should_exit = True
            thread.join(timeout=10)
