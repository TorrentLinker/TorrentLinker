"""Opt-in browser coverage of the Settings cards of the newer backends: the Owner's webhooks in
Notifications (#265), IRC announces in an Indexer's dialog (#291), and the Usenet, Subtitles, Media
servers and Metadata tabs of Connections (#289, #282, #283, #284, #285, #287). Every service is a
local fake: the webhook receiver, the Usenet clients, the media servers and the IRC server answer on
127.0.0.1 or behind net.client; nothing reaches a real client or service."""

from __future__ import annotations

import os
import socket
import threading
import time
from pathlib import Path

import httpx
import pytest

from tests.fake_usenet import reach_local_fakes
from tests.shell_support import shell_navigate, wait_for_server
from tests.test_follows import DownloadingClient, Indexers
from tests.test_send import release
from torrentlinker import net
from torrentlinker.config import IndexerSettings

pytestmark = pytest.mark.skipif(os.getenv("TL_WEB_BROWSER") != "1", reason="opt-in browser test")

SHOTS = Path(os.environ.get("TL_SHOTS", "")) if os.environ.get("TL_SHOTS") else None
PASSWORD = "test-password-long"


@pytest.fixture
def served(tmp_path, monkeypatch):
    import uvicorn

    from torrentlinker.web.app import create_app

    indexers = Indexers(release(tmp_path))
    reach_local_fakes(monkeypatch, indexers.handler)
    root = tmp_path / "media"
    root.mkdir()
    client = DownloadingClient()
    app = create_app(
        tmp_path / "config",
        password=PASSWORD,
        connector=lambda *a: client,
        roots=(root,),
        monitor_verifications=False,
    )
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    wait_for_server(server, thread)
    base = f"http://127.0.0.1:{port}/"
    try:
        api = httpx.Client(base_url=base, headers={"X-TorrentLinker": "1"}, timeout=60)
        assert api.post("/api/login", json={"password": PASSWORD}).is_success
        api.post("/api/setup/client", json={"client": "qbittorrent", "host": "https://b.example"})
        assert api.post(
            "/api/setup/indexer", json={"url": "https://c411.org/api", "api_key": "c411-key"}
        ).is_success
        service = app.state.agent_service
        service.setup.settings.indexers.append(
            IndexerSettings(
                url="https://nebula.example/api", id="nebula", name="Nebula", source="prowlarr"
            )
        )
        service.setup.secrets.update({"indexer-key-nebula": "nebula-key"})
        yield app, base, api
    finally:
        server.should_exit = True
        thread.join(timeout=10)


def shot(page, name):
    if SHOTS:
        for frame in page.frames:
            frame.evaluate("document.querySelectorAll('.tl-toasts > *').forEach(n => n.remove())")
        page.wait_for_timeout(600)
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(SHOTS / f"{name}.png"))


def open_settings(pw, base, width=1280):
    browser = pw.chromium.launch()
    page = browser.new_page(
        viewport={"width": width, "height": 1020}, locale="fr-FR", color_scheme="light"
    )
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(base)
    page.locator("#login-password").fill(PASSWORD)
    page.locator("#login-form button").click()
    shell_navigate(page, "setup")
    return page, page.frame_locator("#settings-frame"), errors


def connection_tab(panel, name):
    import re

    tab = panel.get_by_role("tab", name=re.compile(rf"^{re.escape(name)}(?: \d+)?$"))
    tab.click(timeout=5000)
    return tab


def test_the_owner_adds_tests_and_removes_a_webhook_whose_address_stays_masked(served):
    from playwright.sync_api import expect, sync_playwright

    app, base, api = served
    sent: list[str] = []
    answers = [200]

    def receive(url, **request):
        sent.append(url)
        return httpx.Response(
            answers.pop(0) if answers else 429, request=httpx.Request("POST", url)
        )

    app.state.webhooks._post = receive  # the receiver is a fake: nothing leaves the machine
    address = "https://hooks.example/api/webhooks/SECRET-TOKEN-123"
    with sync_playwright() as pw:
        page, panel, errors = open_settings(pw, base)
        panel.get_by_role("button", name="Notifications", exact=True).click()
        card = panel.locator("#webhooks-card")
        expect(card.get_by_text("Aucun webhook.")).to_be_visible(timeout=5000)
        shot(page, "1-webhooks-empty")
        card.get_by_role("button", name="Ajouter un webhook").click()
        dialog = panel.locator("dialog[open]")
        dialog.get_by_label("Nom", exact=True).fill("Discord de la maison")
        dialog.get_by_label("Adresse (URL)", exact=True).fill(address)
        dialog.get_by_label("Format", exact=True).select_option("discord")
        expect(dialog.get_by_role("checkbox", name="Remplacements c411")).not_to_be_checked()
        dialog.get_by_role("checkbox", name="Échecs").uncheck()
        shot(page, "1b-webhooks-dialog")
        dialog.get_by_role("button", name="Ajouter", exact=True).click()
        row = card.locator(".hook-row")
        expect(row).to_have_count(1, timeout=5000)
        expect(row).to_contain_text("Discord de la maison")
        expect(row.locator(".hook-url")).to_have_text("https://hooks.example/…")
        assert "SECRET-TOKEN-123" not in page.content()
        assert "SECRET-TOKEN-123" not in panel.locator("body").inner_html()
        assert api.get("/api/webhooks").json()["webhooks"][0]["categories"] == [
            "downloads",
            "requests",
            "cross-seed",
        ]

        row.get_by_role("button", name="Envoyer une notification de test").click()
        expect(panel.locator(".tl-toasts")).to_contain_text("Reçue", timeout=5000)
        assert sent == [address]
        row.get_by_role("button", name="Envoyer une notification de test").click()
        expect(panel.locator(".tl-toasts")).to_contain_text("429", timeout=5000)

        # A notice that never arrived is listed under the webhook, and can be dismissed.
        hooks = app.state.webhooks
        hook_id = api.get("/api/webhooks").json()["webhooks"][0]["id"]
        with hooks._db:
            hooks._db.execute(
                "INSERT INTO deliveries (hook, category, title, message, created, attempts, state,"
                " error) VALUES (?, 'failures', ?, '', ?, 4, 'failed', ?)",
                (
                    hook_id,
                    "Cross-seed en échec : Dune.Part.Two.2024",
                    time.time() - 5 * 3600,
                    "Le récepteur a répondu 429.",
                ),
            )
        panel.get_by_role("button", name="Connexions", exact=True).click()
        panel.get_by_role("button", name="Notifications", exact=True).click()
        lost = card.locator(".hook-lost")
        expect(lost).to_contain_text("Cross-seed en échec : Dune.Part.Two.2024", timeout=5000)
        expect(card.locator(".hook-tags")).to_contain_text("1 non livrée")
        shot(page, "1-webhooks")
        lost.get_by_role("button", name="Ignorer").click()
        expect(lost).to_have_count(0, timeout=5000)
        assert api.get("/api/webhooks/failures").json()["failures"] == []

        # Editing keeps the saved address: the field shows only its masked host.
        row.get_by_role("button", name="Modifier").click()
        edit = panel.locator("dialog[open]")
        expect(edit.locator(".hook-masked code")).to_have_text("https://hooks.example/…")
        option = edit.get_by_role("checkbox", name="Remplacements c411")
        expect(option).not_to_be_checked()
        option.check()
        edit.get_by_label("Nom", exact=True).fill("Discord du salon")
        edit.get_by_role("button", name="Enregistrer", exact=True).click()
        expect(card.locator(".hook-row")).to_contain_text("Discord du salon", timeout=5000)
        hook = api.get("/api/webhooks").json()["webhooks"][0]
        assert hook["name"] == "Discord du salon" and hook["url"] == "https://hooks.example/…"
        expect(card.locator(".hook-tags")).to_contain_text("Remplacements c411")
        assert hook["categories"] == ["downloads", "requests", "cross-seed", "c411-replacements"]
        row.get_by_role("button", name="Modifier").click()
        expect(option).to_be_checked()
        edit.get_by_role("button", name="Annuler").click()
        assert app.state.webhooks.secrets.get(f"webhook:{hook['id']}") == address

        page.once("dialog", lambda dialog: dialog.accept())
        card.get_by_role("button", name="Retirer").click()
        expect(card.get_by_text("Aucun webhook.")).to_be_visible(timeout=5000)
        assert api.get("/api/webhooks").json()["webhooks"] == []
        assert not errors


def indexer_card(panel, name):
    return panel.locator(".indexer-card", has_text=name)


def test_the_irc_section_of_an_indexers_dialog_saves_and_the_row_shows_its_state(served):
    from playwright.sync_api import expect, sync_playwright

    from tests.fake_irc import FakeIrc

    app, base, api = served
    irc = FakeIrc()
    control = app.state.agent_service.feed_control
    control.irc.backoff = (0.05, 0.2)
    try:
        with sync_playwright() as pw:
            page, panel, errors = open_settings(pw, base)
            connection_tab(panel, "Indexeurs")
            card = indexer_card(panel, "Nebula")
            expect(card).to_be_visible(timeout=5000)
            expect(card.locator(".indexer-irc")).to_have_count(0)  # no channel listened to
            card.get_by_role("button", name="Modifier").click()
            dialog = panel.locator("dialog[open]")
            section = dialog.locator("details.irc-section")
            expect(section).not_to_have_attribute("open", "")
            section.locator("summary").first.click()
            section.get_by_label("Écouter le canal d’annonces").check()
            section.get_by_label("Serveur", exact=True).fill("127.0.0.1")
            section.get_by_label("Pseudo", exact=True).fill("tl_maison")
            section.get_by_label("Canal", exact=True).fill("#announce")
            section.get_by_label("Clé", exact=True).fill("irc-key-secret")
            shot(page, "6b-irc-dialog")
            section.locator("details.irc-advanced summary").click()
            section.get_by_label("Port", exact=True).fill(str(irc.port))
            section.get_by_label("Connexion chiffrée (TLS)").uncheck()
            section.get_by_label("Robots écoutés").fill("AnnounceBot")
            shot(page, "6c-irc-avance")
            dialog.get_by_role("button", name="Enregistrer", exact=True).click()
            assert irc.wait_for("JOIN #announce")
            saved = api.get("/api/indexers/nebula/irc").json()
            assert saved["settings"]["enabled"] and saved["settings"]["port"] == irc.port
            assert saved["settings"]["announcers"] == ["AnnounceBot"]
            assert saved["settings"]["has_key"] and "irc-key-secret" not in str(saved)
            irc.announce(
                "New Torrent: Dune.Part.Two.2024.1080p-GRP :: Category: Films :: Size: 1 GB"
            )
            control.irc.view("nebula")  # the status reads what the listener has seen
            page.reload()
            shell_navigate(page, "setup")
            panel = page.frame_locator("#settings-frame")
            connection_tab(panel, "Indexeurs")
            card = indexer_card(panel, "Nebula")
            expect(card.locator(".indexer-tag", has_text="IRC · Dans le canal")).to_be_visible(
                timeout=10000
            )
            expect(card.locator(".indexer-irc")).to_contain_text("Dernière annonce")
            shot(page, "6-irc-etat")
            # Switching the channel off from the dialog stops the listener and hides the chip.
            card.get_by_role("button", name="Modifier").click()
            dialog = panel.locator("dialog[open]")
            expect(dialog.locator("details.irc-section")).to_have_attribute("open", "")
            dialog.get_by_label("Écouter le canal d’annonces").uncheck()
            dialog.get_by_role("button", name="Enregistrer", exact=True).click()
            expect(card.locator(".indexer-irc")).to_have_count(0, timeout=5000)
            assert api.get("/api/indexers/nebula/irc").json()["settings"]["enabled"] is False
            assert not errors
    finally:
        control.irc.close()
        irc.close()


def test_the_usenet_tab_adds_tests_toggles_and_removes_clients_without_showing_their_secrets(
    served,
):
    from playwright.sync_api import expect, sync_playwright

    from tests.fake_usenet import FakeNzbget, FakeSabnzbd

    app, base, api = served
    sab, nzbget = FakeSabnzbd(), FakeNzbget()
    try:
        with sync_playwright() as pw:
            page, panel, errors = open_settings(pw, base)
            connection_tab(panel, "Usenet")
            card = panel.locator("#usenet-card")
            expect(card.get_by_text("Aucun client Usenet.")).to_be_visible(timeout=5000)
            card.get_by_role("button", name="Ajouter un client Usenet").click()
            dialog = panel.locator("dialog[open]")
            dialog.get_by_label("Nom", exact=True).fill("SABnzbd salon")
            dialog.get_by_label("Adresse", exact=True).fill(sab.url)
            dialog.get_by_label("Clé API", exact=True).fill(sab.KEY)
            dialog.get_by_role("button", name="Tester").click()
            expect(dialog.locator(".test-result")).to_contain_text("Connecté · 4.3.2", timeout=5000)
            dialog.get_by_label("Catégorie d’envoi").select_option("movies")
            dialog.get_by_role("button", name="Ajouter une correspondance").click()
            dialog.get_by_label("Chemin ici").fill("/mnt/usenet")
            dialog.get_by_label("Chemin chez le client").fill("/downloads")
            shot(page, "8b-usenet-dialog")
            dialog.get_by_role("button", name="Ajouter", exact=True).click()
            row = card.locator(".usenet-row", has_text="SABnzbd salon")
            expect(row).to_be_visible(timeout=5000)
            saved = api.get("/api/usenet-clients").json()["clients"][0]
            assert saved["category"] == "movies" and saved["has_api_key"]
            assert saved["path_mappings"] == [{"local": "/mnt/usenet", "qbit": "/downloads"}]
            assert sab.KEY not in page.content() + panel.locator("body").inner_html()

            # An NZBGet asks for a login and a password, not a key.
            card.get_by_role("button", name="Ajouter un client Usenet").click()
            dialog = panel.locator("dialog[open]")
            dialog.get_by_label("Type").select_option("nzbget")
            expect(dialog.get_by_label("Clé API", exact=True)).to_be_hidden()
            dialog.get_by_label("Nom", exact=True).fill("NZBGet cave")
            dialog.get_by_label("Adresse", exact=True).fill(nzbget.url)
            dialog.get_by_label("Identifiant").fill("nzbget")
            dialog.get_by_label("Mot de passe", exact=True).fill("tegbzn6789")
            dialog.get_by_role("button", name="Ajouter", exact=True).click()
            expect(card.locator(".usenet-row", has_text="NZBGet cave")).to_be_visible(timeout=5000)
            shot(page, "8-usenet")

            row.get_by_role("button", name="Tester").click()
            result = card.locator(".usenet-result").first
            expect(result).to_contain_text("Connecté · 4.3.2", timeout=5000)
            expect(result).to_contain_text("movies")
            row.get_by_role("checkbox").uncheck()
            for _ in range(50):
                if not api.get("/api/usenet-clients").json()["clients"][0]["enabled"]:
                    break
                page.wait_for_timeout(100)
            assert not api.get("/api/usenet-clients").json()["clients"][0]["enabled"]

            page.once("dialog", lambda dialog: dialog.accept())
            card.locator(".usenet-row", has_text="NZBGet cave").get_by_role(
                "button", name="Retirer"
            ).click()
            expect(card.locator(".usenet-row", has_text="NZBGet cave")).to_have_count(0)
            assert [c["name"] for c in api.get("/api/usenet-clients").json()["clients"]] == [
                "SABnzbd salon"
            ]
            assert not errors
    finally:
        sab.close()
        nzbget.close()


@pytest.mark.parametrize("width", [640, 1280])
def test_the_connection_tabs_stay_on_one_row_that_scrolls_and_follows_the_keyboard(served, width):
    from playwright.sync_api import expect, sync_playwright

    app, base, api = served
    with sync_playwright() as pw:
        page, panel, errors = open_settings(pw, base, width)
        bar = panel.locator(".conn-tabs")
        expect(bar).to_be_visible(timeout=5000)
        tabs = panel.locator(".conn-tabs [role=tab]")
        tops = {round(tabs.nth(i).bounding_box()["y"]) for i in range(tabs.count())}
        assert len(tops) == 1, "the tabs wrapped onto several rows"
        assert bar.evaluate("e => getComputedStyle(e).overflowX") == "auto"
        assert bar.evaluate("e => getComputedStyle(e).flexWrap") == "nowrap"
        assert tabs.count() == 11
        assert bar.evaluate("e => e.scrollWidth > e.clientWidth"), "eleven tabs scroll sideways"
        shot(page, f"7-onglets-{width}")

        # The last tab is reached by the keyboard, and the selected tab is brought into view.
        tabs.first.focus()
        page.keyboard.press("End")
        assert tabs.last.evaluate("e => document.activeElement === e")
        page.keyboard.press("Enter")
        expect(tabs.last).to_have_attribute("aria-selected", "true", timeout=5000)
        assert tabs.last.evaluate("e => document.activeElement === e")
        visible = tabs.last.evaluate(
            """e => {
                const bar = e.parentElement.getBoundingClientRect();
                const tab = e.getBoundingClientRect();
                return tab.left >= bar.left - 1 && tab.right <= bar.right + 1;
            }"""
        )
        assert visible
        page.keyboard.press("Home")
        assert tabs.first.evaluate("e => document.activeElement === e")
        page.keyboard.press("Enter")
        expect(tabs.first).to_have_attribute("aria-selected", "true", timeout=5000)
        assert not errors


def test_the_subtitles_tab_saves_languages_provider_order_keys_and_the_automatic_search(served):
    from playwright.sync_api import expect, sync_playwright

    app, base, api = served
    with sync_playwright() as pw:
        page, panel, errors = open_settings(pw, base)
        connection_tab(panel, "Sous-titres")
        card = panel.locator(".connection-card", has_text="Fournisseurs")
        providers = card.locator(".sub-provider")
        expect(providers).to_have_count(4, timeout=5000)
        expect(providers.nth(0)).to_contain_text("OpenSubtitles")
        shot(page, "9-sous-titres")

        add = card.get_by_placeholder("Ajouter : en, es…")
        add.fill("es")
        add.press("Enter")
        card.locator(".sub-chip", has_text="es").get_by_role("button").click()  # removed again
        add.fill("es")
        add.press("Enter")
        providers.nth(0).get_by_role("button", name="Descendre").click()
        expect(providers.nth(0)).to_contain_text("Podnapisi")
        providers.nth(0).get_by_label("Activé").uncheck()
        card.get_by_label("Clé API Subdl").fill("subdl-secret-key-9999")
        card.get_by_label("Recherche automatique des nouveaux téléchargements").uncheck()
        card.get_by_role("button", name="Enregistrer les sous-titres").click()
        expect(panel.locator(".tl-toasts")).to_contain_text("Sous-titres enregistrés", timeout=5000)

        saved = api.get("/api/subtitles/settings").json()
        assert saved["languages"][-1] == "es" and saved["automatic"] is False
        assert saved["providers"][:2] == ["podnapisi", "opensubtitles"]
        assert saved["disabled"] == ["podnapisi"]
        assert app.state.agent_service.setup.secrets.get("subdl-api-key") == "subdl-secret-key-9999"
        # The key is never read back whole: the field shows its last four characters.
        assert "subdl-secret-key-9999" not in page.content() + panel.locator("body").inner_html()
        expect(card.get_by_label("Clé API Subdl")).to_have_attribute("placeholder", "…9999")
        assert not errors


def test_the_media_servers_tab_tests_connects_and_disconnects_jellyfin_and_plex(
    served, monkeypatch
):
    from playwright.sync_api import expect, sync_playwright

    from tests.test_media_server_watch import KEY, Stub, jellyfin_routes, plex_routes, with_metadata

    app, base, api = served
    jellyfin = Stub(jellyfin_routes({}))
    plex_paths, metadata = plex_routes({}, accounts=False)
    plex = Stub(with_metadata(plex_paths, metadata))

    def servers(request):
        return (plex if request.url.host == "plex" else jellyfin)(request)

    monkeypatch.setattr(
        net, "client", lambda **kw: httpx.Client(transport=httpx.MockTransport(servers))
    )
    with sync_playwright() as pw:
        page, panel, errors = open_settings(pw, base)
        connection_tab(panel, "Serveurs multimédia")
        card = panel.locator("#media-servers-card")
        block = card.locator(".media-server", has_text="Jellyfin")
        expect(block.get_by_text("Hors ligne")).to_be_visible(timeout=5000)
        block.get_by_label("Adresse", exact=True).fill("http://jellyfin:8096")
        block.get_by_label("Clé API", exact=True).fill(KEY)
        block.get_by_role("button", name="Ajouter une correspondance").click()
        block.get_by_label("Dossier vu par le serveur").fill("/media/films")
        block.get_by_label("Dossier vu par TorrentLinker").fill("/mnt/films")
        block.get_by_role("button", name="Tester").click()
        expect(block.locator(".test-result")).to_contain_text("U1, U2", timeout=5000)
        assert api.get("/api/media-servers").json() == {}  # a test saves nothing
        block.get_by_role("button", name="Enregistrer", exact=True).click()
        expect(block.get_by_text("Connecté")).to_be_visible(timeout=5000)
        shown = api.get("/api/media-servers").json()["jellyfin"]
        assert shown["path_mappings"] == [{"server": "/media/films", "local": "/mnt/films"}]
        assert KEY not in page.content() + panel.locator("body").inner_html()
        expect(block.locator("input[type=password]")).to_have_attribute(
            "placeholder", f"{shown['key_hint']} · vide = la garder"
        )

        # A Plex token that sees only its own account says so.
        plex_block = card.locator(".media-server", has_text="Plex")
        plex_block.get_by_label("Adresse", exact=True).fill("http://plex:32400")
        plex_block.get_by_label("Jeton", exact=True).fill(KEY)
        plex_block.get_by_role("button", name="Tester").click()
        expect(plex_block.locator(".note-warn")).to_contain_text("ne voit que son propre compte")
        shot(page, "10-serveurs")

        block.get_by_role("button", name="Déconnecter").click()
        expect(block.get_by_text("Hors ligne")).to_be_visible(timeout=5000)
        assert api.get("/api/media-servers").json() == {}
        assert jellyfin.writes == [] and plex.writes == []  # a media server is only ever read
        assert not errors


@pytest.mark.parametrize("adult", [False, True])
def test_the_metadata_tab_offers_stashdb_and_tpdb_keys_only_with_adult_content(served, adult):
    from playwright.sync_api import expect, sync_playwright

    app, base, api = served
    service = app.state.agent_service
    service.setup.settings.adult_content = adult
    with sync_playwright() as pw:
        page, panel, errors = open_settings(pw, base)
        connection_tab(panel, "Métadonnées")
        comic = panel.get_by_label("Clé API ComicVine", exact=True)
        expect(comic).to_be_visible(timeout=5000)
        stash = panel.get_by_label("Clé API StashDB", exact=True)
        tpdb = panel.get_by_label("Clé API TPDB", exact=True)
        if adult:
            expect(stash).to_be_visible()
            expect(tpdb).to_be_visible()
            shot(page, "11-metadonnees")
        else:
            expect(stash).to_have_count(0)
            expect(tpdb).to_have_count(0)
            assert "StashDB" not in panel.locator("body").inner_text()
            shot(page, "11b-metadonnees-sans-adulte")
        comic.fill("comicvine-key-1234567890")
        if adult:
            stash.fill("stashdb-key-1234567890")
            tpdb.fill("tpdb-key-1234567890")
        panel.get_by_role("button", name="Enregistrer", exact=True).click()
        expect(panel.locator("#settings-status")).to_contain_text("enregistr", timeout=5000)
        secrets = service.setup.secrets
        assert secrets.get("comicvine-api-key") == "comicvine-key-1234567890"
        assert secrets.get("stashdb-api-key") == ("stashdb-key-1234567890" if adult else "")
        assert secrets.get("tpdb-api-key") == ("tpdb-key-1234567890" if adult else "")
        saved = api.get("/api/settings").json()["connections"]["secrets"]
        assert saved["comicvine_api_key"] is True and "comicvine-key" not in str(saved)
        assert not errors
