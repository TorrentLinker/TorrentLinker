"""Opt-in browser coverage of the Owner's film follows (#245, #246): the Suivre switch on a film's
panel and under a search (« Sur TMDb »), and the Suivis tab of the RSS page with its header. The
Indexers, TMDb, posters and the client are fakes; nothing reaches a real service."""

from __future__ import annotations

import json
import os
import re
import socket
import threading
from pathlib import Path

import httpx
import pytest

from tests.film_support import seed_index
from tests.shell_support import shell_navigate, wait_for_server
from tests.test_follows import (
    GB,
    KEY,
    DownloadingClient,
    FakeTmdb,
    Indexers,
    item,
)
from tests.test_send import release
from torrentlinker import net
from torrentlinker.config import IndexerSettings
from torrentlinker.domain import Torrent
from torrentlinker.downloads import IndexerCategory
from torrentlinker.torrent_meta import read_torrent

pytestmark = pytest.mark.skipif(os.getenv("TL_WEB_BROWSER") != "1", reason="opt-in browser test")

SHOTS = Path(os.environ.get("TL_SHOTS", "")) if os.environ.get("TL_SHOTS") else None
DUNE, FURIOSA, MICKEY, ANATOMIE = "693134", "786892", "696506", "915935"
DOOMSDAY, SECRET_WARS, SPIDER = "1003596", "1003598", "969681"
MONTE = "1084736"


class Films(FakeTmdb):
    FILMS = {
        **FakeTmdb.FILMS,
        DOOMSDAY: ("Avengers : Doomsday", "Avengers: Doomsday", "2026-12-18", "tt2", 150),
        SECRET_WARS: ("Avengers : Secret Wars", "Avengers: Secret Wars", "2027-12-17", "tt3", 150),
    }


def poster(url: str):
    """A coloured poster carrying the film's number, instead of one downloaded from TMDb."""
    from io import BytesIO

    from PIL import Image, ImageDraw

    seed = sum(ord(c) for c in url)
    image = Image.new(
        "RGB", (300, 450), (40 + seed * 7 % 120, 50 + seed * 13 % 100, 120 + seed % 100)
    )
    ImageDraw.Draw(image).text((20, 200), url.rsplit("/", 1)[-1][:14], fill=(255, 255, 255))
    out = BytesIO()
    image.save(out, "PNG")
    return out.getvalue(), "image/png"


@pytest.fixture
def served(tmp_path, monkeypatch):
    import uvicorn

    from torrentlinker.web.app import create_app

    data = release(tmp_path)
    infohash = read_torrent(data).infohash
    indexers = Indexers(data)
    monkeypatch.setattr(
        net, "client", lambda **kw: httpx.Client(transport=httpx.MockTransport(indexers.handler))
    )
    monkeypatch.setattr("torrentlinker.assistant.images.fetch_image", poster)
    root = tmp_path / "media"
    root.mkdir()
    (root / "existing.epub").write_bytes(b"book")
    client = DownloadingClient()
    client.by_hash["a" * 40] = Torrent(
        "a" * 40, "Existing", Path("/downloads"), files={"existing.epub": 4}
    )
    app = create_app(
        tmp_path / "config",
        password="test-password-long",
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
        api = httpx.Client(base_url=base, headers={"X-TorrentLinker": "1"})
        assert api.post("/api/login", json={"password": "test-password-long"}).is_success
        api.post("/api/setup/client", json={"client": "qbittorrent", "host": "https://b.example"})
        assert api.post(
            "/api/setup/indexer", json={"url": "https://c411.org/api", "api_key": "c411-key"}
        ).is_success
        api.post(
            "/api/setup/folder",
            json={"local": str(root), "client_path": "/downloads", "purpose": "download"},
        )
        library = root / "Films"
        library.mkdir()
        assert api.post(
            "/api/setup/folder",
            json={"local": str(library), "client_path": "/films", "purpose": "library"},
        ).is_success
        service = app.state.agent_service
        service.setup.settings.indexers.append(
            IndexerSettings(
                url="https://nebula.example/api", id="nebula", name="Nebula", source="prowlarr"
            )
        )
        service.setup.secrets.update({"indexer-key-nebula": KEY, "tmdb-api-key": "tmdb"})
        service.media.tmdb_client = lambda key: Films()
        yield app, base, service, indexers, infohash, library
    finally:
        server.should_exit = True
        thread.join(timeout=10)


def until(condition, timeout=10.0):
    """Wait for a server-side effect of a click."""
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(0.05)
    raise AssertionError("The page did not make the follow change in time.")


def shot(page, name):
    if SHOTS:
        for frame in page.frames:  # the toasts of other calls and the fade of a new panel
            frame.evaluate("document.querySelectorAll('.tl-toasts > *').forEach(n => n.remove())")
        page.wait_for_timeout(800)
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(SHOTS / f"{name}.png"))


def seed_follows(service, indexers, infohash, library):
    """Dune in the library, Furiosa and Mickey 17 found, Anatomie sent, two films waiting."""
    media, follows = service.media, service.feed_control.follows
    with media.db:
        media.db.execute(
            "INSERT INTO media_items VALUES (?,?,?,?,?,?,?,?)",
            (
                "lib-dune", "default", str(library / "Dune (2024)" / "dune.mkv"), str(library),
                12 * GB, 0, 1,
                json.dumps(
                    {
                        "kind": "video", "title": "Dune : Deuxième partie", "year": "2024",
                        "tmdb_id": DUNE, "duration": 9960, "language": "VF",
                        "genre": "Science-fiction",
                        "description": "Paul Atréides s’unit aux Fremen.", "release": "Dune.2024",
                        "content_id": "c-dune", "series": "",
                    }
                ),
            ),
        )  # fmt: skip
    with media.db:
        media.db.execute(
            "INSERT INTO media_items VALUES (?,?,?,?,?,?,?,?)",
            (
                "lib-amelie", "default", str(library / "Amelie (2001)" / "amelie.mkv"),
                str(library), 9 * GB, 0, 0,
                json.dumps(
                    {
                        "kind": "video", "title": "Le Fabuleux Destin d’Amélie Poulain",
                        "year": "2001", "tmdb_id": "194", "duration": 7320, "language": "VF",
                        "genre": "Comédie, Romance", "release": "Amelie.2001",
                        "description": "Une serveuse de Montmartre change la vie des autres.",
                        "content_id": "c-amelie", "series": "",
                    }
                ),
            ),
        )  # fmt: skip
    seed_index(
        media,
        {
            FURIOSA: ("Furiosa : Une saga Mad Max", "Furiosa", "2024", ["Action"], "12", 148),
            MONTE: ("Le Comte de Monte-Cristo", "The Count", "2024", ["Aventure"], "12", 178),
        },
        [
            ("c411", "f" * 40, "Furiosa.A.Mad.Max.Saga.2024.MULTi.1080p.BluRay.x264-TEAM",
             11 * GB, 120, FURIOSA),
            ("c411", "e" * 40, "Le.Comte.de.Monte-Cristo.2024.FRENCH.1080p.WEB.H264-FW",
             8 * GB, 190, MONTE),
        ],
        poster=False,
    )  # fmt: skip
    follows.create({"tmdb": DUNE})
    for tmdb, delay in ((FURIOSA, 0), (MICKEY, 0), (ANATOMIE, 0), (DOOMSDAY, 0), (SPIDER, 0)):
        follows.create({"tmdb": tmdb, "delay": delay})
    indexers.items["nebula.example"] = [
        item(
            "Mickey.17.2025.MULTi.1080p.WEB.H264-NTb", "b" * 40, indexers.url(),
            size=int(6.8 * GB), seeders=64, tmdb=MICKEY,
        ),
        item(
            "Anatomie.d.une.chute.2023.FRENCH.1080p.WEB.x264-FW", infohash, indexers.url(),
            size=int(5.1 * GB), seeders=77, tmdb=ANATOMIE,
        ),
    ]  # fmt: skip
    for row in follows._rows():
        follows.refresh(row["id"], live=True, force=True)
    anatomie = next(r for r in follows._rows() if r["tmdb"] == ANATOMIE)
    follows._mark_sent(anatomie, anatomie["found"], auto=True)


def test_suivre_on_the_film_panels_under_a_search_and_the_suivis_tab(served):
    from playwright.sync_api import expect, sync_playwright

    app, base, service, indexers, infohash, library = served
    seed_follows(service, indexers, infohash, library)
    follows = service.feed_control.follows
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 1020}, locale="fr-FR")
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(base)
        page.locator("#login-password").fill("test-password-long")
        page.locator("#login-form button").click()

        # -- Médias: the Suivre switch on a Tracker Film, and « Sur TMDb » under a search --------
        shell_navigate(page, "media")
        frame = page.frame_locator("#media-frame")
        expect(frame.locator("#view-media")).to_have_js_property("inert", False)
        frame.locator("#media-search").fill("avengers")
        section = frame.locator(".follows-tmdb")
        expect(section.get_by_role("heading", name="Sur TMDb")).to_be_visible(timeout=15000)
        expect(section.locator(".media-row-card")).to_have_count(2)
        expect(section.locator(".media-poster-badge.followed")).to_have_text("Suivi")  # Doomsday
        expect(section.get_by_text("Pas encore sorti")).to_have_count(1)  # Secret Wars
        section.locator(".media-row-card", has_text="Secret Wars").click()
        feature = frame.locator("#media-feature")
        switch = feature.get_by_role("switch", name="Suivre")
        expect(switch).to_have_attribute("aria-checked", "false")
        shot(page, "D1-B-tmdb")
        switch.click()
        expect(switch).to_have_attribute("aria-checked", "true")
        until(lambda: any(f["tmdb"] == SECRET_WARS for f in follows._rows()))
        followed = next(f for f in follows._rows() if f["tmdb"] == SECRET_WARS)
        assert (
            followed["library"] == "auto" and followed["delay"] == 0 and followed["profile"] == ""
        )
        switch.click()  # off again: the follow is gone
        expect(switch).to_have_attribute("aria-checked", "false")
        until(lambda: not any(f["tmdb"] == SECRET_WARS for f in follows._rows()))

        # -- the library film's panel ----------------------------------------------------------
        frame.locator("#media-search").fill("dune")
        expect(frame.locator("#media-feature h2")).to_have_text(
            "Dune : Deuxième partie", timeout=15000
        )
        expect(
            frame.locator("#media-feature").get_by_role("switch", name="Suivre")
        ).to_have_attribute("aria-checked", "true")  # Dune is followed, and in the library
        frame.locator("#media-search").fill("amélie")
        expect(frame.locator("#media-feature h2")).to_have_text(
            "Le Fabuleux Destin d’Amélie Poulain", timeout=15000
        )
        library_switch = frame.locator("#media-feature").get_by_role("switch", name="Suivre")
        expect(library_switch).to_have_attribute("aria-checked", "false")
        shot(page, "D1-B-bibliotheque")
        library_switch.click()
        until(lambda: any(f["tmdb"] == "194" for f in follows._rows()))
        assert (
            follows.follow(next(f["id"] for f in follows._rows() if f["tmdb"] == "194"))["state"]
            == "library"
        )

        # -- the Tracker Film's panel -------------------------------------------------------------
        frame.locator("#media-search").fill("")
        page.goto(base + "#/media/video/tracker")
        card = frame.locator(".mu-card", has_text="Monte-Cristo").first
        expect(card).to_be_visible(timeout=20000)
        card.click()
        expect(
            frame.locator("#media-feature").get_by_role("switch", name="Suivre")
        ).to_have_attribute("aria-checked", "false")
        shot(page, "D1-B-film-tracker")

        # -- RSS > Suivis -----------------------------------------------------------------------
        shell_navigate(page, "feeds")
        rss = page.frame_locator("#feeds-frame")
        rss.get_by_role("tab", name="Suivis").click()
        rows = rss.locator("#follows-body tbody tr")
        expect(rows).to_have_count(7, timeout=15000)
        expect(rss.locator("#follows-body").get_by_text("Trouvé – à valider")).to_have_count(2)
        expect(rss.get_by_role("tab", name="Suivis")).to_contain_text("2")
        shot(page, "D2-A-suivis")
        rss.get_by_role("button", name="Plus d’infos").last.hover()
        shot(page, "D3-B-entete-rss-info")
        rss.locator(".follow-global .follow-limits input").first.fill("80")
        rss.locator(".follow-global .follow-limits input").first.dispatch_event("change")
        until(lambda: follows.settings()["daily_gb"] == 80)
        rss.get_by_role("switch", name="Télécharger automatiquement").click()
        until(lambda: follows.settings()["auto"] is True)
        shot(page, "D3-B-entete-rss")
        rss.get_by_role("button", name="À valider").click()
        expect(rows).to_have_count(2)
        # Ignorer: the Mickey 17 release is remembered and the row leaves « À valider ».
        mickey = rows.filter(has_text="Mickey 17")
        mickey.get_by_role("button", name="Ignorer").click()
        expect(rows).to_have_count(1)
        # ⋯ > Modifier…: the sheet carries the library, the delay and the profile.
        rows.first.get_by_role("button", name="Plus").click()
        rss.get_by_role("menuitem", name="Modifier…").click()
        dialog = rss.locator("dialog.follow-dialog")
        expect(dialog).to_be_visible()
        dialog.locator("select").nth(1).select_option("360")
        shot(page, "D2-A-modifier")
        dialog.get_by_role("button", name="Enregistrer").click()
        until(lambda: next(f for f in follows._rows() if f["tmdb"] == FURIOSA)["delay"] == 360)
        assert errors == []
        browser.close()


def open_suivis(page, base):
    page.goto(base)
    page.locator("#login-password, #workspace").locator("visible=true").first.wait_for()
    if page.locator("#login-password").is_visible():  # a reload keeps the session
        page.locator("#login-password").fill("test-password-long")
        page.locator("#login-form button").click()
    shell_navigate(page, "feeds")
    rss = page.frame_locator("#feeds-frame")
    rss.get_by_role("tab", name="Suivis").click()
    return rss


def test_the_three_switches_in_the_header_and_the_sheet_of_a_follow(served):
    from playwright.sync_api import expect, sync_playwright

    app, base, service, indexers, infohash, library = served
    seed_follows(service, indexers, infohash, library)
    follows = service.feed_control.follows
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 1020}, locale="fr-FR")
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        rss = open_suivis(page, base)
        header = rss.locator(".follow-global")
        defaults = header.locator(".follow-defaults")
        expect(defaults).to_contain_text("Pour les nouveaux suivis")
        keep = defaults.get_by_role("switch", name="Chaque titre garde sa bibliothèque")
        upgrade = defaults.get_by_role("switch", name="Mise à niveau automatique")
        retry = defaults.get_by_role("switch", name="Essayer une autre release")
        for switch in (keep, upgrade, retry):
            expect(switch).to_have_attribute("aria-checked", "false")
        assert (
            defaults.get_by_role("button", name="Plus d’infos").count() == 5
        )  # the stall delay has its own (#262)
        keep.click()
        until(lambda: follows.settings()["keep_library"] is True)
        upgrade.click()
        until(lambda: follows.settings()["upgrade"] is True)
        retry.click()
        until(lambda: follows.settings()["retry"] is True)
        cutoff = defaults.get_by_label("Seuil", exact=True)
        expect(cutoff).to_have_value("90")
        cutoff.fill("80")
        cutoff.dispatch_event("change")
        until(lambda: follows.settings()["upgrade_cutoff"] == 80)
        expect(defaults.get_by_role("switch", name="Retry")).to_have_count(0)
        shot(page, "A-suivis-entete")

        # -- the header folds to one line, and the state is remembered after a reload -----------
        header.get_by_role("button", name="Replier les réglages").click()
        expect(header).to_have_class(re.compile("folded"))
        expect(header).to_contain_text("Nouveaux suivis : 3/4 options")
        expect(defaults).to_have_count(0)
        shot(page, "A-entete-replie")
        rss = open_suivis(page, base)
        header = rss.locator(".follow-global")
        expect(header).to_have_class(re.compile("folded"))
        header.get_by_role("button", name="Afficher les réglages").click()
        expect(rss.locator(".follow-defaults")).to_be_visible()
        shot(page, "A-entete-deplie")
        rss = open_suivis(page, base)
        expect(rss.locator(".follow-defaults")).to_be_visible()  # open: remembered as such

        # -- the sheet of one follow: its own switches and cutoff --------------------------------
        rows = rss.locator("#follows-body tbody tr")
        row = rows.filter(has_text="Furiosa")
        row.get_by_role("button", name="Plus").click()
        rss.get_by_role("menuitem", name="Modifier…").click()
        dialog = rss.locator("dialog.follow-dialog")
        expect(dialog).to_be_visible()
        # the follow was made before the defaults changed: it keeps its own values
        own_upgrade = dialog.get_by_role("switch", name="Mise à niveau automatique")
        expect(own_upgrade).to_have_attribute("aria-checked", "false")
        expect(dialog.get_by_label("Seuil", exact=True)).to_be_hidden()
        own_upgrade.click()
        threshold = dialog.get_by_label("Seuil", exact=True)
        expect(threshold).to_be_visible()
        expect(threshold).to_have_value("90")
        threshold.fill("70")
        threshold.dispatch_event("change")
        dialog.get_by_role("switch", name="Chaque titre garde sa bibliothèque").click()
        dialog.get_by_role("switch", name="Essayer une autre release").click()
        shot(page, "A-feuille-modifier")
        dialog.get_by_role("button", name="Enregistrer").click()
        until(
            lambda: (
                (f := next(r for r in follows._rows() if r["tmdb"] == FURIOSA))["upgrade"]
                and f["cutoff"] == 70
                and f["retry"]
                and f["keep_library"]
            )
        )
        other = next(r for r in follows._rows() if r["tmdb"] == MICKEY)
        assert not (other["upgrade"] or other["retry"] or other["keep_library"])
        assert errors == []
        browser.close()


def test_release_score_trusts_names_and_the_rule_editor_marks_them(served):
    from playwright.sync_api import expect, sync_playwright

    from tests.test_feeds import Source
    from tests.test_feeds import release as feed_release

    app, base, service, indexers, infohash, library = served
    source = Source()
    source.rows = [
        feed_release("a", title="Dune.Deuxieme.Partie.2024.MULTi.1080p.BluRay.x264-TEAM"),
        feed_release("b", title="Oppenheimer.2023.MULTi.1080p.WEB.H265-TEAM"),
        feed_release("c", title="Severance.S02E04.MULTi.720p.WEB.H264-TEAM"),
    ]
    app.state.agent_service.feed_control.feeds.indexer = lambda: source
    service.setup.settings.indexer_categories = {2030: IndexerCategory("Films")}
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 1020}, locale="fr-FR")
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(base)
        page.locator("#login-password").fill("test-password-long")
        page.locator("#login-form button").click()
        shell_navigate(page, "setup")
        settings = page.frame_locator("#settings-frame")
        settings.get_by_role("button", name="ReleaseScore", exact=True).click()
        trust = settings.get_by_label("Faire confiance aux noms des releases")
        expect(trust).not_to_be_checked()
        assert service.setup.settings.release_score.get("trust_names") in (None, False)
        trust.check()
        shot(page, "C-releasescore-noms")
        settings.get_by_role("button", name="Enregistrer ReleaseScore", exact=True).click()
        until(lambda: service.setup.settings.release_score.get("trust_names") is True)

        shell_navigate(page, "feeds")
        rss = page.frame_locator("#feeds-frame")
        rss.locator("#feeds-empty").get_by_role("button", name="Nouvel abonnement").click()
        editor = rss.locator("#dialog-content")
        page.wait_for_timeout(1500)  # includes the source debounce interval
        editor.get_by_role("button", name="Films", exact=True).click()
        chip = editor.locator(".feed-chip").filter(has_text="1080p")
        chip.click()
        editor.locator(".feed-chip.prefer").click()  # prefer -> required
        editor.get_by_role("button", name="Vérifier à nouveau", exact=True).click()
        strip = editor.locator(".feed-strip")
        expect(strip).to_contain_text("2 lues dans le nom")
        marks = editor.locator(".feed-strip-titles .feed-from-name")
        expect(marks).to_have_count(2)
        expect(marks.first).to_have_text("nom")
        editor.locator(".feed-strip-titles .info").first.hover()
        shot(page, "C-rss-fait-du-nom")
        assert errors == []
        browser.close()


def test_follow_by_book_name_in_the_owners_suivis(served):
    from playwright.sync_api import expect, sync_playwright

    from tests.test_follows_books import EDITIONS, LIVRE

    _, base, service, _, _, _ = served

    class Catalogue:
        def search(self, query, kind):
            assert kind == "book" and query == "Le livre"
            return [{"name": "Le livre", "detail": "Auteur · 2001", "ref": {"isbn": LIVRE}}]

        def book(self, isbn):
            return EDITIONS[isbn]

    service.feed_control.follows.books.client = Catalogue
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(locale="fr-FR")
        rss = open_suivis(page, base)
        rss.locator(".follow-kindtab[data-kind=books]").click()
        rss.get_by_role("button", name="Suivre…").click()
        dialog = rss.locator("dialog.follow-create")
        expect(dialog.get_by_text("Avancé")).to_be_visible()
        expect(dialog.get_by_role("textbox", name="ISBN")).to_be_hidden()
        follow_button = dialog.get_by_role("button", name="Suivre", exact=True)
        expect(follow_button).to_be_disabled()
        dialog.get_by_role("textbox", name="Titre du livre").fill("Le livre")
        dialog.get_by_role("button", name="Le livre", exact=False).click()
        follow_button.click()
        expect(rss.locator("#follows-body tbody")).to_contain_text("Le livre")
        expect(rss.locator(".follow-kindtab[data-kind=adult]")).to_have_count(0)
        browser.close()


def test_only_the_xxx_tab_loads_and_displays_adult_follows(served):
    from playwright.sync_api import expect, sync_playwright

    from tests.test_follows_adult import SCENE, FakeIdentities

    _, base, service, _, _, _ = served
    service.setup.set_adult_content(True)
    service.feed_control.follows.adult.client = FakeIdentities
    service.feed_control.follows.adult.create({"stash": SCENE})
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(locale="fr-FR")
        page.clock.install()
        page.add_init_script("""window.sceneResponses = 0;
            addEventListener("message", ({data}) => {
              if (data?.type === "feeds-response" &&
                  JSON.stringify(data.value ?? {}).includes("Summer Nights")) {
                window.sceneResponses++;
              }
            });""")
        rss = open_suivis(page, base)
        body = rss.locator("body")
        all_tab = rss.locator(".follow-kindtab[data-kind=all]")
        xxx_tab = rss.locator(".follow-kindtab[data-kind=adult]")
        expect(all_tab).to_have_attribute("aria-selected", "true")
        expect(body).not_to_contain_text("Summer Nights")
        assert body.evaluate("() => window.sceneResponses") == 0
        xxx_tab.click()
        expect(rss.get_by_role("row", name=re.compile("Summer Nights"))).to_be_visible()
        assert body.evaluate("() => window.sceneResponses") > 0
        all_tab.click()
        expect(all_tab).to_have_attribute("aria-selected", "true")
        expect(body).not_to_contain_text("Summer Nights")
        body.evaluate("() => { window.sceneResponses = 0; }")
        with page.expect_response(
            lambda response: (
                response.url.endswith("/api/feeds/workspace")
                and response.request.post_data_json.get("path") == "follows"
            )
        ):
            page.clock.fast_forward(31_000)
        expect(all_tab).to_have_attribute("aria-selected", "true")
        expect(body).not_to_contain_text("Summer Nights")
        assert body.evaluate("() => window.sceneResponses") == 0
        xxx_tab.click()
        expect(body).to_contain_text("Summer Nights")
        shell_navigate(page, "setup")
        expect(body).not_to_contain_text("Summer Nights")
        shell_navigate(page, "feeds")
        expect(all_tab).to_have_attribute("aria-selected", "true")
        expect(body).not_to_contain_text("Summer Nights")
        browser.close()
