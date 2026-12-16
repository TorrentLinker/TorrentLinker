"""Media Home: tracker rows say why they are empty (#158); job cards stay on their page and
Activity speaks plainly (#159)."""

import os
import re
import socket
import threading
import time

import pytest

from tests.shell_support import media_option, shell_navigate
from tests.test_web_media_browser import media_locator

pytestmark = pytest.mark.skipif(os.getenv("TL_WEB_BROWSER") != "1", reason="opt-in browser test")


def serve(tmp_path, language, seed=None):
    import uvicorn

    from torrentlinker.config import Settings
    from torrentlinker.domain import LibraryFolder
    from torrentlinker.web.app import create_app

    root = tmp_path / "media"
    root.mkdir()
    folder = root / "Oppenheimer"
    folder.mkdir()
    (folder / "Oppenheimer.2023.mp4").write_bytes(b"not a real video")
    (folder / "movie.nfo").write_text("<movie><title>Oppenheimer</title></movie>")
    config = tmp_path / "config"
    config.mkdir()
    settings = Settings(language=language)
    settings.library_folders = [LibraryFolder(root)]
    settings.save(config / "settings.json")
    app = create_app(
        config, password="test-password-long", roots=(root,), monitor_verifications=False
    )
    if seed:
        seed(app.state.agent_service.media)
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", log_config=None))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.02)
    return server, thread, f"http://127.0.0.1:{listener.getsockname()[1]}/"


@pytest.mark.parametrize(
    ("locale", "language", "reason", "settings_button"),
    [
        ("en-US", "en", "Add your c411 API key in Settings", "Open Settings"),
        ("fr-FR", "fr", "Ajoutez votre clé API c411", "Ouvrir les paramètres"),
    ],
)
def test_tracker_rows_without_a_c411_key_say_so_and_open_settings(
    tmp_path, locale, language, reason, settings_button
):
    from playwright.sync_api import expect, sync_playwright

    server, thread, base = serve(tmp_path, language)
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={"width": 1280, "height": 900}, locale=locale)
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(base)
            page.locator("#login-password").fill("test-password-long")
            page.locator("#login-form button.primary").click()
            shell_navigate(page, "media")
            media_option(page, "#media-refresh").click()
            media_locator(page, "#media-library-options > summary").click()
            rows = media_locator(page, "#media-home-rows")
            expect(rows.locator(".media-row-note").first).to_contain_text(reason, timeout=20000)
            expect(rows.locator(".media-row-skeleton")).to_have_count(0)
            expect(rows.get_by_role("button", name=settings_button).first).to_be_visible()
            assert not errors
            browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=5)


@pytest.mark.parametrize(
    ("locale", "language", "title"),
    [("fr-FR", "fr", "Analyse des médias"), ("en-US", "en", "Media scan")],
)
def test_a_media_scan_card_stays_off_torrents_and_activity_has_no_raw_json(
    tmp_path, locale, language, title
):
    from playwright.sync_api import expect, sync_playwright

    server, thread, base = serve(tmp_path, language)
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={"width": 1280, "height": 900}, locale=locale)
            page.goto(base)
            page.locator("#login-password").fill("test-password-long")
            page.locator("#login-form button.primary").click()
            shell_navigate(page, "media")
            media_option(page, "#media-refresh").click()
            media_locator(page, "#media-library-options > summary").click()
            expect(media_locator(page, "#media-home-rows .media-row-note").first).to_be_visible(
                timeout=20000
            )
            shell_navigate(page, "torrents")
            page.wait_for_timeout(1500)
            assert page.locator("#page-jobs").is_hidden()
            shell_navigate(page, "jobs")
            # A film-index job may finish after the scan and take the first slot.
            card = page.locator("#act-history .job").filter(has_text=title).first
            expect(card).to_contain_text(title)
            text = page.locator("#act-history").inner_text()
            assert "{" not in text and "media scan" not in text
            card.get_by_role("button", name=re.compile("Details|Détails")).click()
            dialog = page.locator("#dialog-content")
            expect(dialog.locator("h2")).to_have_text(title)
            assert "{" not in dialog.inner_text()
            browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=5)


@pytest.mark.parametrize(
    ("locale", "language", "one", "many"),
    [("fr-FR", "fr", "1 élément", "2 éléments"), ("en-US", "en", "1 item", "2 items")],
)
def test_activity_status_line_agrees_the_item_count(tmp_path, locale, language, one, many):
    from playwright.sync_api import sync_playwright

    server, thread, base = serve(tmp_path, language)
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(locale=locale)
            page.goto(base)
            page.locator("#login-password").fill("test-password-long")
            page.locator("#login-form button.primary").click()
            page.locator("#workspace").wait_for(state="visible")
            line = "n => jobStatus({status: 'running', progress: {items: n}})"
            assert page.evaluate(line, 1).endswith(f"· {one}")
            assert page.evaluate(line, 2).endswith(f"· {many}")
            browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=5)


def test_owner_sees_missing_episode_before_the_season_pack(tmp_path):
    from playwright.sync_api import expect, sync_playwright

    from tests.test_series_requests import TKEY, add

    server, thread, base = serve(tmp_path, "en")
    try:
        media = server.config.app.state.agent_service.media
        directory = tmp_path / "media" / "Severance"
        directory.mkdir()
        (directory / "Severance.S01E01.mkv").write_bytes(b"fixture episode")
        media.scan("default", threading.Event(), lambda _: None)
        with media.lock, media.db:
            add(media.db, 1, "Severance.S01.Pack", "season", [1])
            for n in (1, 2):
                add(media.db, n + 1, f"Severance.S01E0{n}", "episode", [1], 1, n)
            media.db.execute(
                "INSERT INTO series_title VALUES (?, '95396', 0, ?)", (TKEY, time.time())
            )
            media.db.execute(
                "INSERT INTO series_meta (tmdb,title,year,genres,poster,fetched) "
                "VALUES ('95396','Severance','2022','[]','',0)"
            )
            media.db.execute("INSERT INTO series_season VALUES ('95396',1,'Season 1',2)")
        media._series_changed()
        assert media.series_index(fresh=True)[0]["title"] == "Severance"
        media._series_stamp("series-sync:default")
        media._series_stamp("series-run:default")
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(locale="en-US")
            page.goto(base)
            page.locator("#login-password").fill("test-password-long")
            page.locator("#login-form button.primary").click()
            shell_navigate(page, "media")
            frame = page.frame_locator("#media-frame")
            frame.locator('[data-media-view="series"]').click()
            frame.locator('.media-row-card[data-id="tseries-tv-95396"]').first.click(timeout=10000)
            season = frame.locator(".ts-season").first
            expect(season.get_by_role("button", name="Download episode 2")).to_be_visible()
            season.locator(".ts-toggle").click()
            offers = season.locator(".ts-releases")
            expect(offers).to_contain_text("Missing episode 2")
            text = offers.inner_text()
            assert text.index("Severance.S01E02") < text.index("Severance.S01.Pack")
            assert "Severance.S01E01" not in text
            browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=5)


def test_web_opens_both_populated_tracker_grids(tmp_path, monkeypatch):
    from playwright.sync_api import expect, sync_playwright

    from tests.test_media_tracker import seed_shelves

    server, thread, base = serve(tmp_path, "en", seed_shelves)
    # Entering Media schedules a disk scan. Keep the disposable shelf fixtures in place.
    media = server.config.app.state.agent_service.media
    monkeypatch.setattr(media, "scan", lambda *args: {"changed": False})
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={"width": 1280, "height": 900}, locale="en-US")
            page.add_init_script("localStorage.setItem('tl-language','en')")
            page.goto(base)
            page.locator("#login-password").fill("test-password-long")
            page.locator("#login-form button.primary").click()
            shell_navigate(page, "media")
            tracker = media_locator(page, 'section[aria-label="On the tracker"]')
            expect(tracker).to_be_visible()
            expect(tracker.get_by_role("button", name="Available films")).to_have_count(0)
            tracker.get_by_role("button", name="See all").click()
            horror = media_locator(page, 'section[aria-label="Horreur"]')
            expect(horror).to_be_visible()
            horror.get_by_role("button", name="See all").click()
            expect(media_locator(page, ".films-genre")).to_have_value("Horreur")
            expect(media_locator(page, "#media-results .media-card h3")).to_have_text(["Alien"])
            media_locator(page, ".films-bar").get_by_role("button", name="‹ Genres").click()
            media_locator(page, ".films-landing").get_by_role("button", name="‹ Media").click()
            title = "Better versions on the tracker"
            shelf = media_locator(page, f'section[aria-label="{title}"]')
            shelf.get_by_role("button", name="See all").click()
            expect(media_locator(page, "#media-shelf-title")).to_have_text(title)
            expect(media_locator(page, "#media-results .media-card")).to_have_count(1)
            browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=5)


def test_owner_sees_enriched_film_and_series_credits(tmp_path):
    from playwright.sync_api import expect, sync_playwright

    from torrentlinker.store import CatalogueRow

    def seed(media):
        setup = media.setup("default")
        movie = CatalogueRow("a" * 40, "Dune.2021.1080p", 1000, 4, 2030, "", "", 0, root=1)
        series = CatalogueRow(
            "b" * 40, "Severance.2022.S01.1080p", 2000, 5, 5000, "", "", 0, root=1
        )
        metadata = {
            movie.infohash: {
                "media": {
                    "kind": "movie",
                    "title": "Dune",
                    "year": 2021,
                    "directors": ["Film Director"],
                    "cast": ["Film Actor"],
                    "rating": 8.2,
                }
            },
            series.infohash: {
                "media": {
                    "kind": "tv",
                    "title": "Severance",
                    "year": 2022,
                    "cast": ["Series Actor"],
                }
            },
        }
        setup.store.save_catalogue([movie, series], metadata=metadata)
        media.films_sync("default", setup)
        media.series_sync("default", setup)
        media._films_stamp("films-run:default")
        media._series_stamp("series-run:default")

    server, thread, base = serve(tmp_path, "en", seed)
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(locale="en-US")
            page.goto(base)
            page.locator("#login-password").fill("test-password-long")
            page.locator("#login-form button.primary").click()
            page.locator("#workspace").wait_for(state="visible")
            page.goto(base + "#/media/video/tracker")
            frame = page.frame_locator("#media-frame")
            frame.locator(".media-row-card", has_text="Dune").first.click()
            feature = frame.locator("#media-feature")
            for credit in (
                "Director · Film Director",
                "Cast · Film Actor",
                "Audience score · 8.2/10",
            ):
                expect(feature.get_by_text(credit, exact=True)).to_be_visible()
            frame.locator('[data-media-view="series"]').click()
            frame.locator(".media-row-card", has_text="Severance").first.click()
            expect(feature.get_by_text("Cast · Series Actor", exact=True)).to_be_visible()
            expect(feature.get_by_text("Audience score", exact=False)).to_have_count(0)
            browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=5)
