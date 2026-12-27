"""Settings > Connections > Clients, the card of the client built into TorrentLinker, in an actual
browser: chosen, its folders, its options, saved with a Save button nothing covers."""

import json
import os
import socket
import threading

import pytest
import uvicorn

from tests.test_builtin_host import PASSWORD, Told, web
from torrentlinker import builtin_host

pytestmark = pytest.mark.skipif(os.getenv("TL_WEB_BROWSER") != "1", reason="opt-in browser test")

# What is really under the middle, the top and the bottom of a button, as a finger finds it.
UNCOVERED = """button => { const b = button.getBoundingClientRect();
  return [b.top + 2, (b.top + b.bottom) / 2, b.bottom - 2].every(
    y => button.contains(document.elementFromPoint((b.left + b.right) / 2, y))); }"""


@pytest.mark.parametrize("phone", [False, True])
def test_the_built_in_client_is_set_up(tmp_path, monkeypatch, phone):
    from playwright.sync_api import expect, sync_playwright

    monkeypatch.setattr(builtin_host, "EngineProcess", Told)
    monkeypatch.setattr(builtin_host, "available", lambda: True)
    made = web(tmp_path)
    engine = builtin_host.current().engine
    shots = os.getenv("TL_SHOTS")
    with socket.create_server(("127.0.0.1", 0)) as door:
        address = f"http://127.0.0.1:{door.getsockname()[1]}/"
        server = uvicorn.Server(uvicorn.Config(made.app, log_level="error"))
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

                def shot(name, whole=None):
                    if shots:
                        kind = "phone" if phone else "laptop"
                        (whole or page).screenshot(path=f"{shots}/card-{name}-{kind}.png")

                page.goto(address)
                page.locator("#login-form input[type=password]").fill(PASSWORD)
                page.locator("#login-form button.primary").click()
                page.locator("#login-form").wait_for(state="hidden")
                page.evaluate("location.hash = '#/setup/clients'")
                panel = page.frame_locator("#settings-frame")
                second = panel.locator(".client-card", has_text="Second")
                expect(second).to_be_visible(timeout=15000)
                second.get_by_role("button", name="Modifier les paramètres").click()
                kind = panel.get_by_label("Type de client")
                expect(panel.locator(".selected-client")).to_contain_text("Second")
                kind.select_option("builtin")

                # No address or password; the folders of the client in use, ready.
                card = panel.locator("#client-box")
                expect(card.get_by_label("Port", exact=True)).to_be_visible()
                expect(card.get_by_label("Adresse", exact=True)).to_have_count(0)
                expect(card.get_by_label("Mot de passe", exact=True)).to_have_count(0)
                folders = card.locator(".client-folders")
                expect(folders).to_contain_text(f"Films : {made.disk / 'films'}")
                expect(card.locator(".client-network")).to_contain_text("connexion directe")
                groups = card.locator(".engine-group > summary strong")
                expect(groups).to_have_text(
                    [
                        "Fichiers",
                        "Connexions",
                        "Vitesse",
                        "File d’attente",
                        "Limites de partage",
                        "Confidentialité",
                        "Avancé",
                    ]
                )
                card.locator(".engine-groups").scroll_into_view_if_needed()
                shot("folded")

                single = card.get_by_label("Dossier de téléchargement", exact=True)
                expect(single).to_be_hidden()
                usual = card.get_by_label("Utiliser mes dossiers de téléchargement")
                usual.uncheck()
                expect(folders).to_be_hidden()
                expect(single).to_have_value(str(made.disk / "usual"))
                single.fill(str(made.disk / "one"))

                speed = card.locator(".engine-group", has_text="Vitesse").first
                speed.locator("summary").click()
                speed.get_by_label("Réception (Kio/s)").fill("500")
                expect(speed.locator("summary")).to_contain_text("↓ 500 Kio/s")
                speed.get_by_label("Vitesse réduite à certaines heures").check()
                expect(speed.locator("summary")).to_contain_text("réduite 08:00–20:00")
                shot("speed")
                more = card.locator(".engine-group", has_text="Avancé").last
                more.locator("summary").click()
                more.get_by_label("Chercher une option").fill("gardés ouverts")
                more.get_by_label("Fichiers gardés ouverts").fill("80")
                expect(more.locator("summary")).to_contain_text("1 modifié")
                shot("advanced")

                # The unsaved mark is there, and does not cover the button.
                bar = panel.locator(".settings-form > .settings-actions").last
                button = bar.get_by_role("button", name="Enregistrer", exact=True)
                expect(bar.locator("#settings-status")).to_have_text(
                    "Modifications non enregistrées"
                )
                assert button.evaluate(UNCOVERED)
                shot("unsaved")
                card.get_by_role("button", name="Tester le port").click()
                expect(panel.locator(".tl-toast").last).to_contain_text("Ce port est libre")
                button.click()
                expect(panel.locator("#settings-status")).to_have_text("Paramètres enregistrés")
                expect(speed.locator("summary")).to_contain_text("↓ 500 Kio/s")

                kept = json.loads(made.path.read_text())["client_profiles"][1]
                assert kept["client"] == "builtin" and kept["builtin"]["down"] == 500
                assert kept["builtin"]["advanced"] == {"file_pool_size": 80}
                assert kept["download_folders"]["default"] == str(made.disk / "one")
                assert engine.said[0][1]["save_path"] == str(made.disk / "one")

                # A hidden field that cannot be saved is shown, not refused in silence.
                queue = card.locator(".engine-group", has_text="File d’attente").first
                queue.locator("summary").click()
                queue.get_by_label("Vérifications simultanées").fill("0")
                queue.locator("summary").click()
                button.click()
                expect(queue).to_have_attribute("open", "")
                queue.get_by_label("Vérifications simultanées").fill("2")

                usual.check()
                expect(folders).to_contain_text(f"Films : {made.disk / 'films'}")
                button.click()
                expect(panel.locator("#settings-status")).to_have_text("Paramètres enregistrés")
                kept = json.loads(made.path.read_text())["client_profiles"][1]
                assert kept["download_folders"]["default"] == str(made.disk / "usual")
                mine = panel.locator(".client-card.selected")
                expect(mine).to_contain_text("Intégré à TorrentLinker")
                shot("saved")

                panel.locator(".client-card", has_not_text="Intégré").get_by_role(
                    "button", name="Modifier les paramètres"
                ).click()
                expect(panel.locator(".selected-client")).not_to_contain_text("TorrentLinker")
                expect(kind.locator("option[value=builtin]")).to_have_count(0)  # one per app
                overflow = "document.documentElement.scrollWidth - innerWidth"
                assert panel.locator("body").evaluate(f"() => {overflow}") <= 0
                assert errors == []
                browser.close()
        finally:
            server.should_exit = True
            thread.join(20)
