"""Opt-in browser coverage of the Radarr and Sonarr import (#256, #259, ADR-0036): the Importer
button, the takeover choice and its confirmation, the sheet that follows the run, and the held
follows of Suivis. Radarr and Sonarr are fakes at the network edge, as in tests/test_arr_import.py;
qBittorrent, TMDb and the Indexers are the fakes of the follows tests. Nothing reaches a real
client, Radarr, Sonarr or tracker."""

from __future__ import annotations

import json
import os
import socket
import threading
import time
from pathlib import Path

import httpx
import pytest

from tests.shell_support import shell_navigate, wait_for_server
from tests.test_arr_import import HASH, KEY, SIZE, Radarr
from tests.test_arr_import_sonarr import KEY as SONARR_KEY
from tests.test_arr_import_sonarr import Sonarr, show
from tests.test_arr_profiles import format_, profile, spec
from tests.test_follows import KEY as INDEXER_KEY
from tests.test_follows import DownloadingClient, FakeTmdb, Indexers
from tests.test_seerr_import import BODY as SEERR_CONNECTION
from tests.test_seerr_import import Seerr
from tests.test_send import release
from torrentlinker import net
from torrentlinker.arr_import import PROBE_EVERY, STOPPED_AFTER
from torrentlinker.config import IndexerSettings
from torrentlinker.domain import Torrent

pytestmark = pytest.mark.skipif(os.getenv("TL_WEB_BROWSER") != "1", reason="opt-in browser test")

SHOTS = Path(os.environ.get("TL_SHOTS", "")) if os.environ.get("TL_SHOTS") else None
URL = "http://radarr:7878"
SONARR_URL = "http://sonarr:8989"


class GatedRadarr(Radarr):
    """The fake Radarr, which can hold one read back so that the run stays « en cours »."""

    def __init__(self, root: str):
        super().__init__(root)
        self.gate: threading.Event | None = None
        self.client: DownloadingClient | None = None

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.gate is not None and request.url.path.endswith("/exclusions"):
            self.gate.wait(30)
        return super().handler(request)


@pytest.fixture
def served(tmp_path, monkeypatch, request):
    import uvicorn

    from torrentlinker.web.app import create_app

    indexers = Indexers(release(tmp_path))
    root = tmp_path / "media"
    root.mkdir()
    fake = GatedRadarr("/data/" + root.name)
    sonarr = fake.sonarr = Sonarr()
    sonarr.resources["rootfolder"] = []
    sonarr.resources["importlistexclusion"] = []
    sonarr.resources["series"] = [show(1, "Severance", "tv", "95396", [(1, True), (2, True)])]
    sonarr.resources["episode"] = [{"id": 11, "seriesId": 1, "seasonNumber": 1, "episodeNumber": 1}]

    seerr = fake.seerr = Seerr()

    def route(request):
        if request.url.host == "seerr.test":
            return seerr.handler(request)
        if request.url.host == "radarr":
            return fake.handler(request)
        if request.url.host == "sonarr":
            return sonarr.handler(request)
        return indexers.handler(request)

    monkeypatch.setattr(
        net, "client", lambda **kw: httpx.Client(transport=httpx.MockTransport(route))
    )
    client = fake.client = DownloadingClient()
    client.by_hash[HASH] = Torrent(
        HASH, "Dune", Path("/downloads"), files={"Dune (2024)/Dune.mkv": SIZE}
    )
    film = root / "Dune (2024)" / "Dune.mkv"
    film.parent.mkdir()
    film.write_bytes(b"d" * SIZE)
    (root / "Furiosa (2024)").mkdir()
    app = create_app(
        tmp_path / "config",
        password="test-password-long",
        members_enabled=getattr(request, "param", False),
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
    try:
        api = httpx.Client(base_url=f"http://127.0.0.1:{port}/", headers={"X-TorrentLinker": "1"})
        assert api.post("/api/login", json={"password": "test-password-long"}).is_success
        api.post("/api/setup/client", json={"client": "qbittorrent", "host": "https://b.example"})
        assert api.post(
            "/api/setup/indexer", json={"url": "https://c411.org/api", "api_key": "c411-key"}
        ).is_success
        api.post(
            "/api/setup/folder",
            json={"local": str(root), "client_path": "/downloads", "purpose": "download"},
        )
        service = app.state.agent_service
        service.setup.settings.indexers.append(
            IndexerSettings(
                url="https://nebula.example/api", id="nebula", name="Nebula", source="prowlarr"
            )
        )
        service.setup.secrets.update({"indexer-key-nebula": INDEXER_KEY, "tmdb-api-key": "tmdb"})
        service.media.tmdb_client = lambda key: FakeTmdb()
        service.feed_control.follows.libraries = lambda: [{"path": str(root), "kind": "films"}]
        assert api.post("/api/arr/radarr/connect", json={"url": URL, "api_key": KEY}).is_success
        yield app, f"http://127.0.0.1:{port}/", fake
    finally:
        if fake.gate:
            fake.gate.set()
        server.should_exit = True
        thread.join(timeout=10)


def shot(page, name):
    if SHOTS:
        for frame in page.frames:
            frame.evaluate("document.querySelectorAll('.tl-toasts > *').forEach(n => n.remove())")
        page.wait_for_timeout(800)
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(SHOTS / f"{name}.png"))


def open_import(page, base, source="Radarr"):
    page.goto(base)
    page.locator("#login-password").fill("test-password-long")
    page.locator("#login-form button").click()
    shell_navigate(page, "setup")
    panel = page.frame_locator("#settings-frame")
    panel.get_by_role("tab", name="Imports", exact=True).click(timeout=5000)
    panel.get_by_role("tab", name=source, exact=True).click()
    return panel


def dry_run(panel):
    radarr = panel.locator(".settings-card", has_text="Adresse")
    radarr.get_by_role("button", name="Simuler l’importation").click()
    importer = radarr.get_by_role("button", name="Importer", exact=True)
    importer.wait_for(timeout=15000)
    return radarr, importer


def stop_radarr(app, fake):
    """Radarr stops answering: the watcher counts the missed probes, as it does every 5 minutes."""
    now = [time.time() + 5_000]
    importer = app.state.arr_import
    importer.clock = lambda: now[0]
    fake.up = False
    for _ in range(STOPPED_AFTER):
        now[0] += PROBE_EVERY
        importer.watch()


def test_import_waits_for_radarr_to_stop_then_hands_over(served):
    from playwright.sync_api import expect, sync_playwright

    app, base, fake = served
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 1020}, locale="fr-FR")
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        panel = open_import(page, base)
        radarr, importer = dry_run(panel)
        expect(radarr.get_by_label("Attendre l’arrêt de Radarr")).to_be_checked()
        radarr.locator(".ai-flow").evaluate("e => e.scrollIntoView({block: 'center'})")
        shot(page, "B-ready")

        fake.gate = threading.Event()  # hold the run « en cours »
        importer.click()
        sheet = panel.locator("dialog.ai-sheet")
        expect(sheet).to_be_visible()
        expect(sheet.get_by_text("Import en cours").first).to_be_visible()
        expect(sheet.locator(".ai-badge")).to_have_text("En cours")
        shot(page, "B-running")
        fake.gate.set()

        expect(sheet.locator(".ai-badge")).to_have_text(
            "En attente de l’arrêt de Radarr", timeout=15000
        )
        app.state.arr_import.watch()  # the 5-minute probe: Radarr answered
        expect(sheet.get_by_text("Radarr répond encore · vérifié il y a")).to_be_visible(
            timeout=15000
        )
        # The stop hint of the run: a docker command in a code chip with its Copier button.
        expect(sheet.locator(".ai-hint code")).to_have_text("docker stop radarr")
        expect(sheet.locator(".ai-hint").get_by_role("button", name="Copier")).to_be_visible()
        expect(sheet.locator(".ai-b-imported strong")).not_to_have_text("0")
        assert fake.writes == []
        shot(page, "B-waiting")
        sheet.get_by_role("button", name="Fermer").click()
        card = radarr.locator(".ai-summary")
        expect(card).to_contain_text("Import de Radarr")
        expect(card).to_contain_text("En attente de l’arrêt de Radarr")

        # Suivis: the imported follows start when Radarr stops, and cannot be forced before.
        shell_navigate(page, "feeds")
        rss = page.frame_locator("#feeds-frame")
        rss.get_by_role("tab", name="Suivis").click()
        rows = rss.locator("#follows-body tbody tr")
        expect(rows.first).to_be_visible(timeout=15000)
        dune = rows.filter(has_text="Dune")
        expect(dune.locator(".follow-state")).to_have_text("Démarre quand Radarr s’arrête")
        expect(rss.locator("#follows-body thead th").first).to_have_text("Titre")
        shot(page, "B-suivis-held")
        dune.get_by_role("button", name="Plus").click()
        search = rss.get_by_role("menuitem", name="Chercher maintenant")
        expect(search).to_be_disabled()
        expect(search).to_have_attribute("title", "Démarre quand Radarr s’arrête")
        shot(page, "B-suivis-held-menu")

        stop_radarr(app, fake)
        shell_navigate(page, "setup")
        panel = page.frame_locator("#settings-frame")
        panel.get_by_role("tab", name="Imports", exact=True).click()
        panel.get_by_role("tab", name="Radarr", exact=True).click()
        card = panel.locator(".ai-summary")
        expect(card).to_contain_text("Terminé", timeout=15000)
        card.get_by_role("button", name="Voir l’import").click()
        sheet = panel.locator("dialog.ai-sheet")
        expect(sheet.get_by_text("TorrentLinker a pris la main")).to_be_visible()
        expect(sheet.locator(".ai-delete li")).to_have_count(3)
        expect(sheet.locator(".ai-delete")).to_contain_text("/config")
        shot(page, "B-done")
        assert fake.writes == [] and errors == []
        browser.close()


def test_disabling_the_clients_lists_them_and_sends_exactly_the_confirmed_write(served):
    from playwright.sync_api import expect, sync_playwright

    app, base, fake = served
    fake.allow_write = True
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 1020}, locale="fr-FR")
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        panel = open_import(page, base)
        radarr, importer = dry_run(panel)
        radarr.get_by_label("Désactiver les clients de Radarr maintenant").check()
        importer.click()
        dialog = panel.locator("dialog.ai-confirm")
        expect(dialog).to_be_visible()
        expect(importer).to_be_enabled()
        expect(importer).to_have_text("Importer")
        # Only the enabled clients are listed: qBittorrent, not the disabled Usenet one.
        expect(dialog.locator(".ai-clients li")).to_have_count(1)
        expect(dialog.locator(".ai-clients li")).to_contain_text("qBittorrent")
        expect(dialog.locator(".ai-clients")).not_to_contain_text("Usenet")
        shot(page, "B-confirm")
        dialog.get_by_role("button", name="Annuler").click()
        page.wait_for_timeout(500)
        assert fake.writes == [] and not any(m != "GET" for m, _ in fake.requests)
        assert app.state.arr_import.status("radarr") == {}

        importer.click()
        panel.locator("dialog.ai-confirm").get_by_role(
            "button", name="Désactiver les clients"
        ).click()
        sheet = panel.locator("dialog.ai-sheet")
        expect(sheet.get_by_text("TorrentLinker a pris la main")).to_be_visible(timeout=15000)
        expect(
            sheet.get_by_text("Les clients de Radarr ont été désactivés à l’import.")
        ).to_be_visible()
        assert [w[0] for w in fake.writes] == ["downloadclient/1"]
        assert [m for m, _ in fake.requests if m != "GET"] == ["PUT"]
        assert json.loads(json.dumps(fake.writes[0][1]))["enable"] is False
        assert errors == []
        browser.close()


def pending_downloads(fake, usenet=7):
    """Furiosa downloads in Radarr's category folder; `usenet` more rows are out of scope."""
    pending = "d" * 40
    fake.client.by_hash[pending] = Torrent(
        pending, "Furiosa.2024.1080p.WEB-GRP", Path("/downloads/radarr"),
        files={"Furiosa.2024.1080p.WEB-GRP.mkv": SIZE}, progress=0.5, state="downloading",
        category="radarr",
    )  # fmt: skip
    fake.resources["queue"] = [
        {"id": 7, "movieId": 2, "title": "Furiosa.2024.1080p.WEB-GRP", "protocol": "torrent",
         "downloadId": pending.upper(), "downloadClient": "qBittorrent"},
        *(
            {"id": 20 + n, "movieId": 1, "title": f"Usenet {n}", "protocol": "usenet",
             "downloadId": f"NZB{n}"}
            for n in range(usenet)
        ),
    ]  # fmt: skip
    fake.resources["qualityprofile"] = [profile(id=1, name="HD", formatItems=[
        {"format": 1, "score": 50}, {"format": 2, "score": 10}])]  # fmt: skip
    fake.resources["customformat"] = [
        format_(1, "Français", spec("LanguageSpecification", 2)),
        format_(2, "Anime Dual Audio", spec("ReleaseTitleSpecification", "dual")),
    ]


def test_profiles_adopted_downloads_and_the_rollback(served):
    from playwright.sync_api import expect, sync_playwright

    app, base, fake = served
    pending_downloads(fake)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 1020}, locale="fr-FR")
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        panel = open_import(page, base)
        radarr, importer = dry_run(panel)

        # #257: the quality profiles open in the sheet, from the dry run.
        sheet = panel.locator("dialog.ai-sheet")
        radarr.get_by_role("button", name="Profils de qualité · 1").click()
        expect(sheet.get_by_text("Ce que fera l’import. Rien n’est encore écrit.")).to_be_visible()
        expect(sheet.locator(".ai-badge")).to_have_text("Simulation")
        row = sheet.locator(".ai-profile")
        expect(row).to_have_count(1)
        expect(row.locator("summary")).to_contain_text("Radarr · HD")
        expect(row.locator("summary .ai-chip-warn")).to_have_text("1 abandonné")
        row.locator("summary").click()
        expect(row.locator(".ai-rules")).to_contain_text("Exige 1080p ou 720p")
        expect(row.locator(".ai-formats").first).to_contain_text("Français")
        expect(row.locator(".ai-dropped")).to_contain_text("Anime Dual Audio")
        expect(row.locator(".ai-dropped")).to_contain_text(
            "Expression régulière sur le titre : non reprise"
        )
        shot(page, "257-B")
        sheet.get_by_role("button", name="Fermer").click()

        # #258: the import adopts Furiosa's download; 8 are pending, 6 are listed.
        importer.click()
        expect(sheet.get_by_text("En attente de l’arrêt de Radarr").first).to_be_visible(
            timeout=15000
        )
        stop_radarr(app, fake)
        expect(sheet.get_by_text("TorrentLinker a pris la main")).to_be_visible(timeout=15000)
        expect(sheet.locator(".ai-profile")).to_have_count(1)
        adopted = sheet.locator(".ai-b-adopted")
        adopted.locator("summary").click()
        expect(adopted.locator("summary strong")).to_have_text("8")
        expect(adopted.locator(".ai-adopt")).to_have_count(6)
        expect(adopted.locator(".ai-more")).to_have_text("et 2 autres")
        furiosa = adopted.locator(".ai-adopt").filter(has_text="Furiosa")
        expect(furiosa.locator(".ai-adopt-text span")).to_have_text("Furiosa")
        expect(furiosa.locator("code")).to_have_text("Furiosa.2024.1080p.WEB-GRP")
        expect(furiosa.get_by_text("50 %", exact=True)).to_be_visible()
        expect(furiosa.get_by_text("Suivi", exact=True)).to_be_visible()
        expect(furiosa.get_by_text("Auto", exact=True)).to_be_visible()
        expect(adopted.locator(".ai-adopt").nth(1)).to_contain_text(
            "Téléchargement Usenet introuvable"
        )
        adopted.scroll_into_view_if_needed()
        shot(page, "258-adopted")

        # The owner changes a setting after the import: the rollback keeps it.
        follows = app.state.agent_service.feed_control.follows
        follows.set_settings({"daily_gb": 5})
        [furiosa_follow] = [f for f in follows.listing()["follows"] if f["tmdb"] == "786892"]
        follows.update(furiosa_follow["id"], {"auto": False})
        sheet.get_by_role("button", name="Annuler l’import").click()
        dialog = panel.locator("dialog.ai-confirm")
        expect(dialog).to_be_visible()
        expect(dialog.get_by_role("heading", name="Annuler l’import de Radarr ?")).to_be_visible()
        expect(dialog.locator(".ai-effects li")).to_have_count(4)
        shot(page, "258-rollback-confirm")
        dialog.get_by_role("button", name="Garder l’import").click()
        expect(dialog).to_have_count(0)
        assert app.state.arr_import.status("radarr")["status"] == "taken_over"

        sheet.get_by_role("button", name="Annuler l’import").click()
        panel.locator("dialog.ai-confirm").get_by_role("button", name="Annuler l’import").click()
        expect(sheet.locator(".ai-badge")).to_have_text("Annulé", timeout=15000)
        expect(sheet.get_by_text("Import annulé")).to_be_visible()
        expect(sheet.get_by_text("suivis retirés")).to_be_visible()
        expect(sheet.get_by_role("heading", name="Gardés car modifiés depuis")).to_be_visible()
        expect(sheet.locator(".ai-kept")).to_contain_text("Limites journalières levées")
        expect(sheet.locator(".ai-kept")).to_contain_text("Suivi mis en pause")
        expect(sheet.locator(".ai-kept")).not_to_contain_text("follows.")
        expect(sheet.locator(".ai-b-adopted")).to_have_count(0)
        expect(sheet.get_by_role("button", name="Annuler l’import")).to_have_count(0)
        status = app.state.arr_import.status("radarr")
        assert status["status"] == "rolled_back" and status["rollback"]["taken_over"] is True
        shot(page, "258-rollback-result")
        sheet.get_by_role("button", name="Fermer").click()
        expect(radarr.locator(".ai-summary")).to_contain_text("Annulé")
        assert fake.writes == [] and errors == []
        browser.close()


def test_the_sonarr_sheet_is_the_radarr_sheet_saying_sonarr(served):
    from playwright.sync_api import expect, sync_playwright

    from torrentlinker.arr_sources import SourceConnection

    app, base, fake = served
    app.state.arr_import.connections.connect(
        "sonarr", SourceConnection(url=SONARR_URL, api_key=SONARR_KEY), save=True
    )
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 1020}, locale="fr-FR")
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        panel = open_import(page, base, "Sonarr")
        sonarr = panel.locator(".settings-card", has_text="Adresse")
        sonarr.get_by_role("button", name="Simuler l’importation").click()
        importer = sonarr.get_by_role("button", name="Importer", exact=True)
        importer.wait_for(timeout=15000)
        expect(sonarr.locator("legend")).to_have_text("Reprise de Sonarr")
        expect(sonarr.get_by_label("Attendre l’arrêt de Sonarr")).to_be_checked()
        importer.click()
        sheet = sonarr.locator("dialog.ai-sheet")
        expect(sheet.locator(".ai-badge")).to_have_text(
            "En attente de l’arrêt de Sonarr", timeout=15000
        )
        expect(sheet.get_by_text("Sonarr répond encore")).to_be_visible()
        expect(sheet.get_by_text("Radarr")).to_have_count(0)
        expect(sheet.locator(".ai-hint")).to_contain_text("docker stop sonarr")
        expect(sheet.get_by_text("Réglages cochés")).to_be_visible()
        expect(sheet.get_by_text("Épisodes à la diffusion")).to_be_visible()
        expect(sheet.get_by_role("heading", name="Import de Sonarr")).to_be_visible()
        shot(page, "S-waiting")
        sheet.get_by_role("button", name="Fermer").click()
        assert fake.sonarr.writes == [] and not any(m != "GET" for m, _ in fake.sonarr.requests)
        # Suivis: the series follow starts when Sonarr stops.
        shell_navigate(page, "feeds")
        rss = page.frame_locator("#feeds-frame")
        rss.get_by_role("tab", name="Suivis").click()
        row = rss.locator("#follows-body tbody tr").filter(has_text="Severance")
        expect(row.locator(".follow-state")).to_have_text(
            "Démarre quand Sonarr s’arrête", timeout=15000
        )
        assert errors == []
        browser.close()


def test_offline_book_and_comic_imports_have_separate_settings(served):
    from playwright.sync_api import expect, sync_playwright

    _, base, _ = served
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(locale="fr-FR")
        panel = open_import(page, base, "Readarr")
        expect(panel.get_by_role("tab", name="Whisparr")).to_have_count(0)
        expect(panel.get_by_role("tab", name="Seerr / Ombi")).to_be_visible()
        expect(panel.get_by_role("tab", name="Lidarr")).to_be_visible()
        panel.get_by_label("Dossiers racines", exact=False).fill("/missing-books")
        panel.get_by_role("button", name="Importer", exact=True).click()
        sheet = panel.get_by_role("dialog")
        expect(sheet.get_by_text("/missing-books", exact=True)).to_be_visible()
        expect(sheet.get_by_text("Chemin introuvable", exact=True)).to_be_visible()
        expect(sheet.get_by_role("button", name="Annuler l’import")).to_have_count(0)
        sheet.get_by_role("button", name="Fermer").click()
        panel.get_by_role("tab", name="Mylar3 / Kapowarr").click()
        expect(panel.get_by_role("heading", name="Mylar3", exact=True)).to_be_visible()
        expect(panel.get_by_role("heading", name="Kapowarr", exact=True)).to_be_visible()
        browser.close()


@pytest.mark.parametrize("served", [True], indirect=True)
def test_seerr_import_uses_the_users_selected_in_the_preview(served):
    from playwright.sync_api import expect, sync_playwright

    app, base, fake = served
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(locale="fr-FR")
        panel = open_import(page, base, "Seerr / Ombi")
        panel.get_by_role("button", name="Importer depuis Seerr / Ombi").click()
        dialog = panel.get_by_role("dialog")
        dialog.get_by_label("Adresse").fill(SEERR_CONNECTION["url"])
        dialog.get_by_label("Clé API").fill(SEERR_CONNECTION["api_key"])
        dialog.get_by_role("button", name="Lire").click()
        expect(dialog.get_by_text("2 demandes / semaine")).to_be_visible()
        dialog.get_by_role("checkbox", name="Admin").uncheck()
        dialog.get_by_role("checkbox", name="hugo").uncheck()
        dialog.get_by_role("checkbox", name="Importer les demandes en attente").uncheck()
        dialog.get_by_role("button", name="Importer 1 membre", exact=True).click()
        expect(dialog.get_by_role("heading", name="Membres invités")).to_be_visible()
        expect(dialog.get_by_text("Léa", exact=True)).to_be_visible()
        expect(dialog.locator("code")).to_contain_text(base + "join#")
        assert [m["name"] for m in app.state.accounts.members()] == ["Léa"]
        # The existing member becomes eligible for linking when Seerr exposes the identity.
        fake.seerr.users[1]["jellyfinUserId"] = "2" * 32
        dialog.get_by_role("button", name="Fermer").click()
        panel.get_by_role("button", name="Importer depuis Seerr / Ombi").click()
        dialog.get_by_label("Adresse").fill(SEERR_CONNECTION["url"])
        dialog.get_by_label("Clé API").fill(SEERR_CONNECTION["api_key"])
        dialog.get_by_role("button", name="Lire").click()
        expect(dialog.get_by_text("Lier le membre existant à Jellyfin")).to_be_visible()
        expect(dialog.get_by_role("checkbox", name="Léa")).to_be_checked()
        expect(dialog.get_by_role("checkbox", name="Léa")).to_be_enabled()
        browser.close()
