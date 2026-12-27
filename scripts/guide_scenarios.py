# ruff: noqa: E501  (inline JavaScript strings)
"""Guide screens that need their own example data, each on its own isolated server.

Used by capture_guide_ui.py. Every scenario serves a fixture app on a loopback port
and rewrites the temporary folder out of every answer, so the images show neutral
paths such as /Library/Films. Outbound connections are blocked by the caller.
"""

import hashlib
import re
import socket
import threading
import time
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path

import uvicorn
from playwright.sync_api import Page, expect, sync_playwright

from tests.shell_support import shell_navigate

PASSWORD = "test-password-long"


@contextmanager
def browsing(app, root: Path, language: str, *, lifespan="on", size=(1440, 1000), members=False):
    """A signed-in page on a throwaway server, with the machine's paths hidden."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", lifespan=lifespan))
        worker = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        worker.start()
        for _ in range(400):
            if server.started:
                break
            time.sleep(0.025)
        assert server.started
        try:
            with sync_playwright() as pw:
                browser = pw.chromium.launch()
                page = browser.new_page(
                    viewport={"width": size[0], "height": size[1]},
                    color_scheme="dark",
                    locale="en-US",
                )
                page.goto(f"http://127.0.0.1:{sock.getsockname()[1]}/")
                if members:
                    page.get_by_role("button", name="I am the owner").click()
                    page.get_by_label("Server password").fill(PASSWORD)
                    page.locator("#login-form button.primary").click()
                else:
                    page.locator("#login-password").fill(PASSWORD)
                    page.locator("#login-form button").click()
                nav = page.frame_locator("#shell-navigation-frame")
                nav.locator("#language").select_option(language)
                nav.locator("#theme").select_option("dark")
                page.hidden_prefix = str(root)  # type: ignore[attr-defined]
                yield page
                browser.close()
        finally:
            server.should_exit = True
            worker.join(5)


def neutralize(page: Page) -> None:
    """Show the machine's temporary folder as /data, in the text and inputs of every frame."""
    prefix = getattr(page, "hidden_prefix", "")
    if not prefix:
        return
    for frame in page.frames:
        frame.evaluate(
            """([prefix, shown]) => {
                if (!document.body) return;
                const clean = () => {
                    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
                    for (let n = walker.nextNode(); n; n = walker.nextNode())
                        if (n.nodeValue.includes(prefix))
                            n.nodeValue = n.nodeValue.split(prefix).join(shown);
                    for (const el of document.querySelectorAll("input, textarea"))
                        if (el.value.includes(prefix)) el.value = el.value.split(prefix).join(shown);
                };
                clean();
                if (!window.__neutral) {
                    window.__neutral = new MutationObserver(clean);
                    window.__neutral.observe(document.body,
                        { subtree: true, childList: true, characterData: true });
                }
            }""",
            [prefix, getattr(page, "shown_prefix", "")],
        )


def settle(page: Page, seconds: float = 1.0) -> None:
    """Wait until the page and its frames have stopped loading before a shot."""
    page.wait_for_load_state("networkidle")
    for frame in page.frames:
        frame.evaluate(
            # A lazy image out of view never loads, so its decoding would never end.
            """async () => {
                const shown = [...document.images].map(i => i.decode().catch(() => 0));
                await Promise.race([Promise.all(shown), new Promise(r => setTimeout(r, 3000))]);
            }"""
        )
    for frame in page.frames:
        frame.evaluate("() => window.scrollTo(0, 0)")
    page.evaluate("() => window.scrollTo(0, 0)")
    time.sleep(seconds)
    neutralize(page)
    time.sleep(0.3)


def scan(page: Page) -> None:
    """Run the Library scan through the app's own job API and wait for it."""
    page.evaluate(
        """async () => {
            const send = (path, body) => fetch(path, { method: body ? "POST" : "GET",
                headers: { "Content-Type": "application/json", "X-TorrentLinker": "1" },
                body: body ? JSON.stringify(body) : undefined }).then(r => r.json());
            const { id } = await send("api/jobs", { kind: "scan" });
            for (let i = 0; i < 200; i++) {
                const job = await send("api/jobs/" + id);
                if (["completed", "failed", "cancelled"].includes(job.status)) return job.status;
                await new Promise(r => setTimeout(r, 100));
            }
        }"""
    )


def library_review(root: Path, shoot: Callable[..., None]) -> None:
    """Library → Reseed with a Candidate's file comparison open."""
    from tests.test_web_library_review import EmptyClient
    from tests.torrents import make_torrent
    from torrentlinker.domain import ContentKind, LibraryFolder
    from torrentlinker.indexer import Candidate
    from torrentlinker.review import remember_candidates
    from torrentlinker.web.app import create_app
    from torrentlinker.web.security import ServerSecrets
    from torrentlinker.web.setup import Setup

    config, library = root / "config", root / "Library"
    books = library / "Books"
    for folder in (config, books):
        folder.mkdir(parents=True)
    local = books / "Example Novel.epub"
    local.write_bytes(b"book" * 100)
    setup = Setup(config, (library,), ServerSecrets(config), lambda *args: EmptyClient())
    setup.configured = True
    setup.settings.library_folders = [LibraryFolder(books, 1, ContentKind.EBOOK)]
    setup.secrets.update({"indexer-api-key": "fixture-key"})
    setup.save()
    indexer = setup.indexer()
    found = Candidate(
        "Example.Novel.1895.EN.EPUB",
        400,
        "https://c411.org/download/example",
        seeders=12,
        infohash="a" * 40,
    )
    remember_candidates(setup.store, indexer, local, [found])
    key = hashlib.sha1(indexer.redact(found.download_url).encode()).hexdigest()
    setup.store.cache_torrent(key, make_torrent(local))
    # The Catalogue holds the Candidate, so the footer count agrees with what the screen shows.
    from torrentlinker.store import CatalogueRow

    setup.store.save_catalogue(
        [CatalogueRow("a" * 40, found.title, 400, 12, 7000, found.download_url, "", 0)]
    )
    app = create_app(config, password=PASSWORD, service_override=setup)
    with browsing(app, root, "en", size=(1440, 1560)) as page:
        shell_navigate(page, "library")
        frame = page.frame_locator("#reseed-frame")
        scan(page)
        page.reload()
        shell_navigate(page, "library")
        frame = page.frame_locator("#reseed-frame")
        frame.locator(".torrent").filter(has_text="Example Novel.epub").click()
        check = frame.get_by_role("button", name="Check Candidate", exact=True)
        expect(check).to_be_enabled(timeout=20000)
        check.click()
        expect(frame.locator(".review-content")).to_contain_text("Full Match", timeout=15000)
        frame.get_by_role("tab", name="Files", exact=True).click()
        expect(frame.locator(".review-content")).to_contain_text("Present")
        settle(page)
        shoot(page, "en", "library-web", pause=0)
        shoot(page, "en", "reseed-workspace", pause=0)
        page.frame_locator("#shell-navigation-frame").locator("#language").select_option("fr")
        settle(page)
        shoot(page, "fr", "reseed-workspace", pause=0)


def archive_confirmation(root: Path, shoot: Callable[..., None]) -> None:
    """The preview before unpacking an archive and reseeding it, in both languages."""
    from tests.test_web_archives import archive_app

    with archive_app(root) as (api, archive, _source, _candidate, _client, _setup):
        with browsing(api.app, root, "en", lifespan="off", size=(1600, 1000)) as page:
            shell_navigate(page, "library")
            frame = page.frame_locator("#reseed-frame")
            frame.locator(".torrent").filter(has_text="Kaneda.zip").first.click()
            action = frame.get_by_role("button", name="Unpack and reseed…", exact=True)
            expect(action).to_be_enabled(timeout=20000)
            action.click()
            dialog = frame.locator("#recovery-dialog")
            expect(dialog).to_contain_text("Extraction on the TorrentLinker server")
            settle(page)
            shoot(page, "en", "web-archive-confirmation", pause=0)
            page.frame_locator("#shell-navigation-frame").locator("#language").select_option("fr")
            expect(dialog).to_contain_text("Extraction sur le serveur TorrentLinker")
            settle(page)
            shoot(page, "fr", "web-archive-confirmation", pause=0)


UPLOAD_TEXT = {
    "fr": {
        "file": "+ Choisir un fichier",
        "add": "Ajouter aux sources",
        "next": "Enregistrer et continuer →",
        "save": "Enregistrer",
        "tools": "Outils de préparation",
        "toast": "Brouillon enregistré localement.",
        "saved": "Enregistré",
        "source": "Création personnelle",
        "description": "Ma présentation personnelle.\\n",
    },
    "en": {
        "file": "+ Choose a file",
        "add": "Add to sources",
        "next": "Save and continue →",
        "save": "Save",
        "tools": "Preparation tools",
        "toast": "Draft saved locally.",
        "saved": "Saved",
        "source": "Personal creation",
        "description": "My own presentation.\\n",
    },
}


def upload_screens(root: Path, shoot: Callable[..., None]) -> None:
    """Upload: the guided steps and the preparation editor, from a local 3D model, once per
    language so that no saved text or message of one language shows in the other."""
    for language in ("fr", "en"):
        _upload_flow(root / language, shoot, language)


def _upload_flow(root: Path, shoot: Callable[..., None], language: str) -> None:
    from tests.test_upload_completeness import complete_description  # noqa: F401
    from tests.test_web_library_review import EmptyClient
    from tests.upload_fixtures import StubIndexer
    from torrentlinker.web.app import create_app
    from torrentlinker.web.security import ServerSecrets
    from torrentlinker.web.setup import Setup

    words = UPLOAD_TEXT[language]
    media, config = root / "media", root / "config"
    for folder in (media, config):
        folder.mkdir(parents=True)
    model = media / "Sculpture.stl"
    model.write_text(
        "solid sculpture\\nfacet normal 0 0 1\\nouter loop\\n"
        "vertex 0 0 0\\nvertex 1 0 0\\nvertex 0 1 0\\nendloop\\nendfacet\\nendsolid sculpture\\n"
    )
    setup = Setup(config, (media,), ServerSecrets(config), lambda *args: EmptyClient())
    setup._indexer = StubIndexer()
    setup.secrets.update(
        {"announce-url": "https://c411.org/announce/fixture-key", "indexer-api-key": "fixture-key"}
    )
    setup.configured = True
    setup.save()
    app = create_app(config, password=PASSWORD, service_override=setup)
    with browsing(app, root, language, size=(1560, 1050)) as page:
        shell_navigate(page, "upload")
        settle(page, 2)
        frame = page.frame_locator("#upload-frame")
        frame.locator('[data-tab="sources"]').click()
        frame.get_by_role("button", name=words["file"], exact=True).click()
        frame.locator("#manual-path").fill(str(model))
        frame.locator("#manual-kind").select_option("10")
        frame.get_by_role("button", name=words["add"], exact=True).click()
        expect(frame.locator("#confirm-existing")).to_be_visible()
        frame.locator("#confirm-existing").check()
        frame.get_by_role("button", name=words["next"]).click()
        expect(frame.locator("#release-name")).to_be_visible()
        frame.get_by_role("button", name=words["next"]).click()
        frame.locator("#description").fill(words["description"])
        frame.get_by_role("button", name=words["save"], exact=True).click()
        expect(frame.locator(".tl-toast", has_text=words["toast"])).to_be_visible()
        frame.locator('[data-step="2"]').click()
        frame.get_by_role("button", name=words["tools"], exact=True).click()
        expect(frame.locator("#prep-title-field")).to_have_value("Sculpture.NOTAG.STL")
        frame.locator("#prep-source").fill(words["source"])
        frame.locator('[data-prep="save"]').click()
        expect(frame.locator("#prep-status")).to_contain_text(words["saved"])
        frame.locator('[data-prep-tab="details"]').click()
        page.wait_for_timeout(4500)  # the toast and the saved note fade out
        settle(page)
        shoot(page, language, "web-upload-details", pause=0)
        if language == "en":
            frame.locator('[data-prep="close"]').first.click()
            frame.locator('[data-step="1"]').click()
            settle(page)
            shoot(page, language, "upload-guided", pause=0)


def follow_book(root: Path, shoot: Callable[..., None]) -> None:
    """RSS → Follows → a book searched by title in a tiny offline Open Library catalogue."""
    import json

    from tests.test_web_plan_execution import prepared
    from torrentlinker.edition_catalogue import import_editions
    from torrentlinker.openlibrary_books import OpenLibrary
    from torrentlinker.web.app import create_app

    root.mkdir(parents=True)
    records = [
        ("author", {"key": "/authors/OL2A", "name": "Example Author"}),
        ("work", {"key": "/works/OL1W", "authors": [{"author": {"key": "/authors/OL2A"}}]}),
        (
            "edition",
            {
                "key": "/books/OL1M",
                "title": "Example Novel",
                "first_publish_year": 1895,
                "works": [{"key": "/works/OL1W"}],
            },
        ),
    ]
    dump = root / "openlibrary.txt"
    dump.write_text(
        "".join(
            "\t".join(["/type/" + kind, item["key"], "1", "2026", json.dumps(item)]) + "\n"
            for kind, item in records
        )
    )
    catalogue = root / "editions.sqlite"
    import_editions(catalogue, "openlibrary", dump)
    config, setup, _client, _rows = prepared(root)
    app = create_app(config, password=PASSWORD, service_override=setup, monitor_verifications=False)
    app.state.agent_service.feed_control.follows.books.client = lambda: OpenLibrary(catalogue)
    with browsing(app, root, "en") as page:
        for language in ("en", "fr"):
            page.frame_locator("#shell-navigation-frame").locator("#language").select_option(
                language
            )
            shell_navigate(page, "feeds")
            frame = page.frame_locator("#feeds-frame")
            frame.get_by_role("tab").nth(1).click()
            frame.get_by_role("button", name=re.compile("^(Follow|Suivre)…?$")).click()
            dialog = frame.locator("dialog[open]").last
            dialog.get_by_text(re.compile("^(Books|Livres)$")).click()
            dialog.locator("input.follow-wide:not(.follow-isbn)").press_sequentially(
                "Example", delay=40
            )
            dialog.get_by_text("Example Novel").first.wait_for()
            settle(page)
            shoot(page, language, "book-follow", dialog, pause=0)
            dialog.get_by_role("button", name=re.compile("^(Cancel|Annuler)$")).click()


def audiobook_app(root: Path):
    """An app whose Library holds one generated two-chapter audiobook."""
    import wave

    from mutagen.id3 import TALB, TIT2, TPE1, TRCK
    from mutagen.wave import WAVE

    from torrentlinker.config import Settings
    from torrentlinker.domain import ContentKind, LibraryFolder
    from torrentlinker.web.app import create_app

    books, audio, config = root / "Books", root / "Audiobooks", root / "config"
    for folder in (books, audio, config):
        folder.mkdir(parents=True)
    for number, name in enumerate(("Departure", "Return"), 1):
        path = audio / f"{number}.wav"
        with wave.open(str(path), "wb") as track:
            track.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
            track.writeframes(bytes(8000 * 2 * 90))
        tagged = WAVE(path)
        tagged.add_tags()
        for frame in (
            TPE1(text="Example Author"),
            TALB(text="Example Journey"),
            TIT2(text=name),
            TRCK(text=str(number)),
        ):
            tagged.tags.add(frame)
        tagged.save()
    Settings(
        library_folders=[
            LibraryFolder(books, kind=ContentKind.EBOOK),
            LibraryFolder(audio, kind=ContentKind.AUDIOBOOK),
        ]
    ).save(config / "settings.json")
    app = create_app(config, password=PASSWORD, roots=(books, audio), monitor_verifications=False)
    app.state.agent_service.setup.secrets.update({"indexer-api-key": "example-key"})
    return app


def reading_audio(root: Path, shoot: Callable[..., None]) -> None:
    """Reading room → Audiobooks → Resume, after listening to two generated chapters."""
    import httpx

    from tests.test_media_api import login, scan

    app = audiobook_app(root)
    with browsing(app, root, "en") as page:
        base = page.url.split("#")[0].rstrip("/")
        with httpx.Client(base_url=base) as api:
            login(api)
            scan(api)
        page.reload()
        shell_navigate(page, "reading")
        room = page.locator("#view-reading")
        room.get_by_role("button", name="Audiobooks", exact=True).click()
        book = room.get_by_role("article").filter(has_text="Example Journey")
        book.get_by_role("button", name="Listen").click()
        player = room.locator("audio")
        player.wait_for()
        player.evaluate("audio => audio.play()")
        with page.expect_response(
            lambda r: (
                "/api/media/sessions/" in r.url
                and r.request.post_data_json.get("report", {}).get("position", 0) >= 12
            )
        ):
            player.evaluate("audio => {audio.currentTime = 12; audio.pause()}")
        room.get_by_role("combobox", name="Chapter").select_option(label="2. Return")
        player.evaluate("audio => audio.play()")
        with page.expect_response(
            lambda r: (
                "/api/media/sessions/" in r.url
                and r.request.post_data_json.get("report", {}).get("position", 0) >= 30
            )
        ):
            player.evaluate("audio => {audio.currentTime = 31; audio.pause()}")
        page.reload()
        shell_navigate(page, "reading")
        room.get_by_role("button", name="Audiobooks", exact=True).click()
        room.get_by_role("button", name="Resume", exact=True).click()
        room.get_by_role("button", name=re.compile("^Resume at")).wait_for()
        settle(page)
        shoot(page, "en", "reading-room-audio", pause=0)
        page.frame_locator("#shell-navigation-frame").locator("#language").select_option("fr")
        room.get_by_role("button", name=re.compile("^Reprendre à")).wait_for()
        settle(page)
        shoot(page, "fr", "reading-room-audio", pause=0)


def jellyfin_approval(root: Path, shoot: Callable[..., None]) -> None:
    """Settings → Users with a Jellyfin sign-in waiting for approval."""
    from tests.test_web_plan_execution import prepared
    from torrentlinker.web.app import create_app

    root.mkdir(parents=True)
    config, setup, _client, _rows = prepared(root)
    app = create_app(
        config,
        members_enabled=True,
        password=PASSWORD,
        service_override=setup,
        monitor_verifications=False,
    )
    server_id, user = "a" * 32, "b" * 32
    store = app.state.jellyfin_members
    store.address = lambda: "http://jellyfin.example"
    store.server_id = lambda url: server_id
    store.authenticate = lambda url, name, password: (server_id, user, "Alex")
    with browsing(app, root, "en", members=True) as owner:
        base = owner.url.split("#")[0]
        shell_navigate(owner, "setup")
        users = owner.frame_locator("#settings-frame")
        users.get_by_role("button", name="Users", exact=True).click()
        toggle = users.get_by_label("Allow members to sign in with Jellyfin")
        with owner.expect_response(lambda r: r.url.endswith("/api/members/jellyfin/settings")):
            toggle.check()
        member = owner.context.browser.new_context(locale="en-US").new_page()
        member.goto(base)
        member.get_by_role("button", name="Sign in with Jellyfin").click()
        member.get_by_label("Jellyfin username").fill("alex")
        member.get_by_label("Jellyfin password").fill("example")
        member.locator("#login-form button.primary").click()
        expect(member.locator("#login-error")).to_contain_text("approval")
        for language in ("en", "fr"):
            owner.frame_locator("#shell-navigation-frame").locator("#language").select_option(
                language
            )
            owner.reload()
            shell_navigate(owner, "setup")
            users.get_by_role("button", name=re.compile("^(Users|Utilisateurs)$")).click()
            users.get_by_role("button", name=re.compile("^(Approve|Approuver)$")).wait_for()
            card = (
                users.locator(".settings-card")
                .filter(has=users.get_by_role("button", name=re.compile("^(Approve|Approuver)$")))
                .first
            )
            settle(owner)
            shoot(owner, language, "jellyfin-approval", card, pause=0)


def radarr_preview(root: Path, shoot: Callable[..., None]) -> None:
    """Settings → Connections → Imports → Radarr after a dry run, against fake applications."""
    from unittest.mock import patch

    import httpx

    from tests.test_arr_import import HASH, KEY, SIZE, Radarr
    from tests.test_arr_import_sonarr import Sonarr, show
    from tests.test_follows import KEY as INDEXER_KEY
    from tests.test_follows import DownloadingClient, FakeTmdb, Indexers
    from tests.test_seerr_import import Seerr
    from tests.test_send import release
    from torrentlinker import net
    from torrentlinker.config import IndexerSettings
    from torrentlinker.domain import Torrent
    from torrentlinker.web.app import create_app

    root.mkdir(parents=True)
    indexers = Indexers(release(root))
    media = root / "media"
    media.mkdir()
    fake = Radarr("/data/" + media.name)
    sonarr = fake.sonarr = Sonarr()
    sonarr.resources["rootfolder"] = []
    sonarr.resources["importlistexclusion"] = []
    sonarr.resources["series"] = [show(1, "Example Show", "tv", "95396", [(1, True), (2, True)])]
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

    client = DownloadingClient()
    client.by_hash[HASH] = Torrent(
        HASH, "Example Film", Path("/downloads"), files={"Example Film (2024)/Film.mkv": SIZE}
    )
    film = media / "Example Film (2024)" / "Film.mkv"
    film.parent.mkdir()
    film.write_bytes(b"d" * SIZE)
    (media / "Another Film (2024)").mkdir()
    app = create_app(
        root / "config",
        password=PASSWORD,
        connector=lambda *a: client,
        roots=(media,),
        monitor_verifications=False,
    )
    transport = lambda **kw: httpx.Client(transport=httpx.MockTransport(route))  # noqa: E731
    with patch.object(net, "client", transport):
        with browsing(app, root, "fr") as page:
            base = page.url.split("#")[0]
            api = httpx.Client(base_url=base, headers={"X-TorrentLinker": "1"})
            assert api.post("/api/login", json={"password": PASSWORD}).is_success
            api.post(
                "/api/setup/client", json={"client": "qbittorrent", "host": "https://b.example"}
            )
            api.post(
                "/api/setup/indexer", json={"url": "https://c411.org/api", "api_key": "c411-key"}
            )
            api.post(
                "/api/setup/folder",
                json={"local": str(media), "client_path": "/downloads", "purpose": "download"},
            )
            service = app.state.agent_service
            service.setup.settings.indexers.append(
                IndexerSettings(
                    url="https://nebula.example/api", id="nebula", name="Nebula", source="prowlarr"
                )
            )
            service.setup.secrets.update(
                {"indexer-key-nebula": INDEXER_KEY, "tmdb-api-key": "tmdb"}
            )
            service.media.tmdb_client = lambda key: FakeTmdb()
            assert api.post(
                "/api/arr/radarr/connect", json={"url": "http://radarr:7878", "api_key": KEY}
            ).is_success
            page.reload()
            shell_navigate(page, "setup")
            panel = page.frame_locator("#settings-frame")
            panel.get_by_role("tab", name="Imports", exact=True).click(timeout=5000)
            panel.get_by_role("tab", name="Radarr", exact=True).click()
            card = panel.locator(".settings-card", has_text="Adresse")
            card.get_by_role("button", name="Simuler l’importation").click()
            card.get_by_role("button", name="Importer", exact=True).wait_for(timeout=15000)
            card.locator(".ai-flow").evaluate("e => e.scrollIntoView({block: 'center'})")
            settle(page)
            shoot(page, "fr", "radarr-import-preview", pause=0)


def active_players(root: Path, shoot: Callable[..., None]) -> None:
    """Media → Options → Active players on a phone, controlling a browser that plays."""
    import httpx

    from tests.shell_support import media_option
    from tests.test_media_api import login, scan

    app = audiobook_app(root)
    with browsing(app, root, "en") as tv:
        base = tv.url.split("#")[0].rstrip("/")
        with httpx.Client(base_url=base) as api:
            login(api)
            scan(api)
        tv.reload()
        shell_navigate(tv, "reading")
        room = tv.locator("#view-reading")
        room.get_by_role("button", name="Audiobooks", exact=True).click()
        room.get_by_role("button", name="Listen").click()
        output = room.locator("audio")
        expect(output).to_have_js_property("paused", False)
        for language, locale, title in (
            ("en", "en-US", "Active players"),
            ("fr", "fr-FR", "Lecteurs actifs"),
        ):
            phone = tv.context.browser.new_context(
                locale=locale, viewport={"width": 390, "height": 844}, color_scheme="dark"
            ).new_page()
            phone.goto(base + "/")
            phone.locator("#login-password").fill(PASSWORD)
            phone.locator("#login-form button").click()
            phone.locator("#workspace").wait_for(state="visible")
            shell_navigate(phone, "media")
            media_option(phone, "#media-live-players").click(timeout=5000)
            dialog = phone.get_by_role("dialog", name=title)
            expect(dialog).to_be_visible()
            expect(dialog.get_by_role("article")).to_have_count(1)
            settle(phone)
            shoot(phone, language, "web-active-players", dialog, pause=0)


def c411_notice(root: Path, shoot: Callable[..., None]) -> None:
    """Notifications → the c411 replacements line: two removals and one new version."""
    import time as clock

    from tests.test_c411_replacements import deleted, superseded
    from tests.test_web_plan_execution import prepared
    from torrentlinker.c411_replacements import parse
    from torrentlinker.web.app import create_app

    for language in ("en", "fr"):
        home = root / language
        home.mkdir(parents=True)
        config, setup, _client, _rows = prepared(home)
        app = create_app(
            config,
            members_enabled=True,
            password=PASSWORD,
            service_override=setup,
            monitor_verifications=False,
        )
        saved = [
            parse(deleted(101, "a" * 40)),
            parse(deleted(102, "b" * 40)),
            parse(superseded(103, "c" * 40, "d" * 40)),
        ]
        setup.store.save_c411_notifications("42040", clock.time() - 10, saved)
        with browsing(app, home, language, size=(1280, 420), members=True) as page:
            page.evaluate("location.hash = '#/notifications'")
            page.locator("#view-notifications .nf-entry").first.wait_for(timeout=10_000)
            settle(page)
            shoot(page, language, "c411-owner-notification", pause=0)


def album_cover(path: Path, number: int) -> None:
    """A drawn cover: a sky, a sun and hills, in the colours of its number."""
    from colorsys import hls_to_rgb

    from PIL import Image, ImageDraw

    def colour(hue: float, light: float) -> tuple[int, ...]:
        return tuple(int(part * 255) for part in hls_to_rgb(hue % 1, light, 0.45))

    hue = number * 0.17 + 0.05
    image = Image.new("RGB", (500, 500), colour(hue, 0.82))
    draw = ImageDraw.Draw(image)
    left = 60 + number * 97 % 300
    draw.ellipse((left, 70, left + 110, 180), fill=colour(hue + 0.5, 0.6))
    for layer in range(4):
        step = 90 + 37 * ((number + layer) % 4)
        hills = [(x, 260 + layer * 55 + abs(x % step - step / 2) * 0.6) for x in range(0, 501, 10)]
        draw.polygon([(0, 500), *hills, (500, 500)], fill=colour(hue, 0.6 - layer * 0.12))
    image.save(path, "PNG")


def music_pages(root: Path, shoot: Callable[..., None]) -> None:
    """Media → Music: its home page, then a playlist, with made-up albums and drawn covers."""
    import wave

    import httpx
    from mutagen.id3 import TALB, TCON, TDRC, TIT2, TPE1, TRCK
    from mutagen.wave import WAVE

    from tests.test_media_api import login
    from tests.test_media_api import scan as scan_media
    from torrentlinker.config import Settings
    from torrentlinker.domain import ContentKind, LibraryFolder
    from torrentlinker.web.app import create_app

    music = root / "Music"
    music.mkdir(parents=True)
    albums = (
        ("The Tides", "Harbour Songs", "Folk", "1998", ("Low Water", "Night Ferry", "Lanterns")),
        ("The Tides", "Second Light", "Folk", "2004", ("Breakwater", "Salt on Glass")),
        ("King Echo", "Dub Plates", "Dub", "1979", ("Version One", "Version Two")),
        ("Nora Vale", "Small Hours", "Jazz", "2011", ("Last Train", "Blue Kitchen")),
        ("Nora Vale", "Paper Moons", "Jazz", "2016", ("Paper Moons", "Slow Rain")),
        ("Copper Lane", "Signal Fires", "Rock", "1987", ("Signal Fires", "Long Road")),
        ("Owls at Noon", "Daylight", "Electronic", "2020", ("Daylight", "Glasshouse")),
        ("Marée Basse", "Grand Large", "Folk", "2019", ("Grand Large", "Les Digues")),
    )
    for n, (artist, album, genre, year, titles) in enumerate(albums):
        (music / album).mkdir()
        album_cover(music / album / "cover.png", n)
        for number, title in enumerate(titles, 1):
            path = music / album / f"{number:02} {title}.wav"
            with wave.open(str(path), "wb") as track:
                track.setparams((1, 1, 4000, 0, "NONE", "not compressed"))
                track.writeframes(bytes([128]) * 4000 * (170 + n * 7 + number * 23))
            tagged = WAVE(path)
            tagged.add_tags()
            for frame in (
                TPE1(text=artist),
                TALB(text=album),
                TCON(text=genre),
                TDRC(text=year),
                TIT2(text=title),
                TRCK(text=str(number)),
            ):
                tagged.tags.add(frame)
            tagged.save()
    for language, listening in (("en", "Evening listening"), ("fr", "Écoute du soir")):
        config = root / f"config-{language}"
        config.mkdir()
        Settings(library_folders=[LibraryFolder(music, kind=ContentKind.MUSIC)]).save(
            config / "settings.json"
        )
        app = create_app(config, password=PASSWORD, roots=(music,), monitor_verifications=False)
        app.state.agent_service.setup.secrets.update({"indexer-api-key": "example-key"})
        with browsing(app, root, language, size=(1280, 900)) as page:
            base = page.url.split("#")[0].rstrip("/")
            with httpx.Client(base_url=base, headers={"X-TorrentLinker": "1"}) as api:
                login(api)
                scan_media(api)
                tracks = api.get("/api/media/music", params={"client_id": "default"}).json()
                ids = [t[0] for a in tracks["albums"] for t in a["tracks"]]
                body = {"client_id": "default", "name": listening, "media_ids": ids[2:9]}
                assert api.post("/api/media/playlists", json=body).is_success
            page.goto(f"{base}/#/media/music")
            page.reload()
            media = page.frame_locator("#media-frame")
            media.locator(".ma-quick").first.wait_for()
            media.locator('[data-media-music-view="albums"]').click()
            media.locator(".mu-grid .mu-open").nth(3).click()
            media.locator(".mu-tracks .mu-t").first.click()
            page.wait_for_function("() => document.querySelector('#media-audio').currentTime > 0")
            page.locator("#media-audio").evaluate("node => { node.pause(); node.currentTime = 64 }")
            media.locator('[data-media-music-view="home"]').click()
            media.locator(".ma-quick").first.wait_for()
            settle(page)
            shoot(page, language, "media-music-home", pause=0)
            media.locator('[data-media-music-view="albums"]').click()
            media.locator(".ma-tabs button", has_text="Playlists").click()
            media.locator(".mu-card", has_text=listening).locator(".mu-open").click()
            media.locator(".mu-editable li").first.wait_for()
            settle(page)
            shoot(page, language, "media-music-playlist", pause=0)


def built_in_client(
    root: Path, shoot: Callable[..., None], languages: tuple[str, ...] = ("en", "fr")
) -> None:
    """The settings of the client built into TorrentLinker, then torrents moving to it. Its engine
    is a stand-in: nothing is downloaded or shared."""
    from dataclasses import replace
    from unittest.mock import patch

    from tests.test_builtin_host import Told
    from tests.test_torrent_move import Client, Fixture
    from torrentlinker import builtin_host
    from torrentlinker.config import Settings
    from torrentlinker.domain import TorrentClient
    from torrentlinker.downloads import DownloadFolders, IndexerCategory
    from torrentlinker.web.app import create_app

    for language in languages:
        films, series = "Films", "Séries" if language == "fr" else "Series"
        home = root / language
        disk = home / "disk"
        for name in ("series", "downloads"):
            (disk / name).mkdir(parents=True)
        f = Fixture(disk, 0)
        f.moves.close()
        shown = (
            ("Example.Film.2024.2160p.WEB-DL", 18.6),
            ("Example.Film.2019.1080p.BluRay", 9.8),
            ("Example.Documentary.2022.1080p", 5.9),
            ("Example.Concert.2019.BluRay", 23.1),
            ("Example.Short.Films.1080p", 3.2),
            ("Example.Film.2025.2160p.REMUX", 61.4),
        )
        for name, _ in shown:
            f.add(name)

        class Old(Client):
            data = f.data

            def export_torrent(self, hash: str) -> bytes:
                return self.data[hash]

            def folder_settings(self) -> list:
                return []

        old, own = Old(), Old()
        for number, (key, torrent) in enumerate(f.old.by_hash.items()):
            old.by_hash[key] = replace(
                torrent,
                size=int(shown[number][1] * 1024**3),
                category=films,
                ratio=1.2 + number / 4,
                state="downloading" if number == 5 else torrent.state,
                progress=0.4 if number == 5 else 1.0,
            )
        config = home / "config"
        config.mkdir()
        settings = Settings(
            language=language,
            theme="dark",
            indexer_categories={2000: IndexerCategory(films), 5000: IndexerCategory(series)},
        )
        settings.download_folders = DownloadFolders(
            {2000: str(disk / "films"), 5000: str(disk / "series")}, str(disk / "downloads")
        )
        settings.capture_client()
        settings.client_profiles[0].name = "qBittorrent"
        settings.add_client("TorrentLinker")
        settings.client_profiles[1].client = TorrentClient.BUILTIN
        settings.client_profiles[1].builtin = {"port": 54321}
        settings.client_profiles[1].download_folders = settings.download_folders
        settings.save(config / "settings.json")
        (config / "client.ready").touch()
        with (
            patch.object(builtin_host, "EngineProcess", Told),
            patch.object(builtin_host, "available", lambda: True),
        ):
            app = create_app(
                config,
                password=PASSWORD,
                roots=(disk,),
                connector=lambda kind, *_, old=old, own=own: (
                    own if kind is TorrentClient.BUILTIN else old
                ),
            )
            app.state.agent_service.setup.secrets.update({"indexer-api-key": "example-key"})
            with browsing(app, disk, language, size=(1280, 900)) as page:
                page.shown_prefix = "/data"  # type: ignore[attr-defined]
                shell_navigate(page, "torrents")
                # First: opening a client's settings also selects that client.
                rows = page.frame_locator("#torrents-frame")
                rows.locator("#list-rows input[type=checkbox]").first.check()
                rows.locator("#select-every").click()
                rows.locator("#transfer-selection").click()
                rows.locator("#move-start").wait_for()
                shoot(page, language, "move-torrents")
                rows.locator("#move-cancel").click()
                page.set_viewport_size({"width": 1280, "height": 1700})  # the card in one piece
                page.evaluate("location.hash = '#/setup/clients'")
                panel = page.frame_locator("#settings-frame")
                card = panel.locator(".client-card", has_text="TorrentLinker").last
                card.get_by_role("button", name=re.compile("Edit settings|Modifier les")).click()
                box = panel.locator("#client-box")
                box.locator(".engine-groups").wait_for()
                box.evaluate("node => node.scrollIntoView({ block: 'start' })")
                time.sleep(1)
                shoot(page, language, "built-in-client", locator=box)
