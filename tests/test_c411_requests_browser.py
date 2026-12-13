"""The c411 requests tab in the real Web UI, with the companion and c411 stubbed (#187)."""

import os
import socket
import threading

import pytest

from tests.shell_support import shell_navigate, wait_for_server

pytestmark = pytest.mark.skipif(os.getenv("TL_WEB_BROWSER") != "1", reason="opt-in browser test")


def test_the_tab_lists_a_match_and_prepare_makes_the_tagged_local_draft(tmp_path):
    import uvicorn
    from playwright.sync_api import expect, sync_playwright

    from tests.test_c411_requests import Indexer, Session, library, row, work
    from torrentlinker.domain import ContentKind, LibraryFolder
    from torrentlinker.web.app import create_app

    root, entries = library(
        tmp_path, ["Dune.Part.Two.2024.2160p.MULTI.WEB-DL.x265-LIB {tmdb-693134}.mkv"]
    )
    app = create_app(tmp_path / "config", password="test-password-long", roots=(root,))
    session = Session(
        {
            "open": [
                [
                    row(
                        4821,
                        "Dune : Deuxième partie",
                        **work(693134, 2024),
                        totalStaked=150,
                        criteria={"resolution": ["2160p"], "language": ["VFF"]},
                    ),
                    row(4755, "Oppenheimer", **work(872585, 2023)),
                ]
            ]
        }
    )
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    wait_for_server(server, thread)
    try:
        uploads = app.state.agent_service.for_client("").uploads
        uploads.library.entries.extend(entries)
        uploads.setup.settings.library_folders.append(LibraryFolder(root, 1, ContentKind.MOVIE))
        uploads.session = session
        uploads.setup.indexer = lambda: Indexer()  # type: ignore[method-assign]
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={"width": 1400, "height": 1000})
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(f"http://127.0.0.1:{port}")
            page.locator("#login-password").fill("test-password-long")
            page.locator("#login-form button").click()
            page.frame_locator("#shell-navigation-frame").locator("#language").select_option("en")
            shell_navigate(page, "upload")
            frame = page.frame_locator("#upload-frame")
            frame.locator('[data-tab="c411"]').click()
            # The first opening reads the requests through the (stub) companion.
            card = frame.locator("article.rq", has_text="Dune")
            expect(card).to_be_visible(timeout=15000)
            expect(card.locator(".zenbadge")).to_have_text("150 Zen")
            expect(card.locator(".rchip.ok")).to_have_text("✓ 2160p")
            expect(card.locator(".rchip.ko")).to_have_text("✗ VFF")
            expect(card.locator(".rqcand .badge")).to_have_text("Partial")
            expect(frame.locator("article.rq", has_text="Oppenheimer")).to_have_count(0)  # no match
            expect(frame.locator("#c411-count")).to_have_text("1")
            frame.locator('[data-c411="fit"]').click()  # every open request, not only fillable ones
            expect(frame.locator("article.rq", has_text="Oppenheimer")).to_be_visible()
            frame.locator('[data-c411="fit"]').click()
            card.get_by_role("button", name="Prepare the upload").click()
            tagged = frame.locator(".reqtag").first
            expect(tagged).to_have_text("For c411 request #4821 · 150 Zen")
            assert errors == []
            browser.close()
        draft = uploads.setup.store.local_drafts()[0]
        assert draft["form"]["c411_request"]["id"] == 4821
        assert draft["status"] == "queued"
        assert session.fills == []  # nothing was proposed
    finally:
        server.should_exit = True
        thread.join(5)
