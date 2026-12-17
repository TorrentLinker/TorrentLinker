"""Request approval against a seeded local catalogue and controlled capacity measurements."""

import os
import re
import socket
import threading

import pytest

from tests.film_support import seed_index
from tests.shell_support import shell_navigate
from tests.test_web_plan_execution import prepared
from torrentlinker.accounts import Caps, Permission
from torrentlinker.member_requests import FilmAsk
from torrentlinker.web.app import create_app

pytestmark = pytest.mark.skipif(os.getenv("TL_WEB_BROWSER") != "1", reason="opt-in browser test")
GB = 1024**3


def test_comparison_updates_three_budgets_and_member_filter(tmp_path):
    import uvicorn
    from playwright.sync_api import expect, sync_playwright

    config, setup, _, _ = prepared(tmp_path)
    movies = setup.download_folder()
    assert movies is not None
    archive = movies / "archive"
    archive.mkdir()
    setup.settings.download_folders.by_category[7000] = str(archive)
    setup.settings.capture_client()
    app = create_app(
        config, password="test-password-long", members_enabled=True, service_override=setup
    )
    seed_index(
        app.state.agent_service.media,
        {"1": ("Dune", "Dune", "2021", ["SF"], "12", 155)},
        [
            ("c411", "a" * 40, "Dune.2021.1080p", 4 * GB, 30, "1"),
            ("c411", "b" * 40, "Dune.2021.2160p", 12 * GB, 5, "1"),
        ],
        poster=False,
    )
    ids = {}
    for name in ("Lea", "Hugo", "Zoe"):
        account = app.state.accounts.create(name, name.lower(), {Permission.REQUEST})
        ids[name] = account
        if name != "Zoe":
            app.state.requests.ask_film(account, FilmAsk("tmdb-1", "Dune", "2021", 8 * GB))
            app.state.accounts.set_caps(account, Caps(requests_per_week=2, bytes_per_week=6 * GB))
    app.state.request_approval.refresh = lambda requests: None
    capacity = 3 * GB
    app.state.request_approval.margin = lambda pending, client_id="": {
        "capacity": capacity,
        "uploaded": 5 * 1024 * GB,
        "upload_credit": 4 * 1024 * GB,
        "downloaded": 400 * GB,
        "downloading": 0,
        "pending": pending,
        "stale": True,
    }

    stale_disk = False
    verified = True
    verify_on_accept = False

    def snapshot(client_id="", category=None, destination_id=""):
        disks = [
            {
                "id": id,
                "folders": [str(movies if id == "movies" else archive)],
                "available_bytes": free,
                "total_bytes": 20 * GB,
                "free_bytes": free,
                "reserved_bytes": 0,
                "margin_bytes": 0,
                "source": "fixture",
                "stale": stale_disk,
            }
            for id, free in (("movies", 10 * GB), ("archive", 20 * GB))
        ]
        return {
            "clients": [{"id": "default", "name": "Local"}],
            "client_id": "default",
            "selected_id": destination_id or "movies",
            "destinations": [
                {
                    "id": d["id"],
                    "disk_id": d["id"],
                    "client_path": d["folders"][0],
                    "local_path": d["folders"][0],
                    "verified": verified,
                    "verify_on_accept": verify_on_accept and not verified,
                }
                for d in disks
            ],
            "disks": disks,
            "available_bytes": 30 * GB,
            "total_bytes": 40 * GB,
            "transfers": [],
        }

    app.state.request_storage.snapshot = snapshot

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        worker = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        worker.start()
        try:
            with sync_playwright() as pw:
                browser = pw.chromium.launch()
                page = browser.new_page(viewport={"width": 1440, "height": 960}, locale="en-US")
                page.add_init_script("localStorage.setItem('tl-language','en')")
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(f"http://127.0.0.1:{listener.getsockname()[1]}/")
                page.get_by_role("button", name="I am the owner").click()
                page.get_by_label("Server password").fill("test-password-long")
                page.locator("#login-form button.primary").click()
                shell_navigate(page, "requests")
                panel = page.locator(".request-inspector")
                send = lambda: panel.get_by_role("button", name=re.compile(r"^Send"))  # noqa: E731

                def choose(release):  # the row's "Change" opens the picker, then the release
                    if not panel.locator(".request-picker").count():  # still open if unchanged
                        panel.get_by_role("button", name="Change").first.click()
                    panel.get_by_role("radio", name=release).click()  # the table is redrawn after

                expect(panel).to_contain_text("Synopsis de Dune")
                expect(panel.locator(".request-hero")).to_contain_text("155 min")
                choose("Dune.2021.1080p")
                warnings = page.locator(".request-impact .request-warning")
                expect(warnings).to_have_count(1)
                expect(warnings).to_contain_text("C411")
                expect(page.locator("#request-capacity")).to_contain_text("stale")
                choose("Dune.2021.2160p")
                # Both releases debit C411. Only the disk warning clears on a larger disk.
                expect(warnings).to_have_count(2)
                expect(warnings.filter(has_text="C411 margin")).to_have_count(1)
                expect(warnings.filter(has_text="Available at destination")).to_have_count(1)
                expect(panel.locator(".request-impact")).to_contain_text("Member charge 4 GiB")
                page.get_by_label("Destination", exact=True).select_option("archive")
                expect(warnings).to_have_count(1)
                expect(warnings).to_contain_text("C411 margin")
                expect(panel.locator(".request-impact")).to_contain_text("8 GiB")
                page.screenshot(path=str(tmp_path / "requests-desktop.png"), full_page=True)
                page.get_by_role("button", name="Zoe", exact=False).click()
                expect(page.get_by_text("No Requests here.")).to_be_visible()
                for name in ("Lea", "Hugo"):
                    page.locator(".request-member").filter(has_text=name).click()
                    expect(panel).to_contain_text("Dune")
                # The disk alone limits the 12 GiB release once C411 has room.
                capacity = 30 * GB
                page.get_by_role("button", name="Refresh", exact=True).click()
                expect(page.locator("#request-capacity .forecast-number").nth(2)).to_have_text(
                    "30 GiB"
                )
                page.get_by_label("Destination", exact=True).select_option("movies")
                choose("Dune.2021.2160p")
                expect(warnings).to_have_count(1)
                expect(warnings).to_contain_text("Available at destination")
                page.get_by_label("Destination", exact=True).select_option("archive")
                expect(warnings).to_have_count(0)
                page.set_viewport_size({"width": 390, "height": 844})
                expect(page.locator(".request-row")).to_be_visible()
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                assert "[object Object]" not in panel.inner_text()
                page.screenshot(path=str(tmp_path / "requests-mobile.png"), full_page=True)
                # Match an unquoted Wish and preview an override affecting only its member.
                app.state.requests.wish(ids["Zoe"], "Dune")
                app.state.accounts.set_caps(ids["Zoe"], Caps(bytes_per_week=GB))
                sent = []
                app.state.request_approval.send = lambda *args: sent.append(args)
                page.get_by_role("button", name="Refresh", exact=True).click()
                page.locator(".request-member").filter(has_text="Zoe").click()
                panel.get_by_role("button", name="Find releases").click()
                choose("Dune.2021.2160p")
                expect(panel).to_contain_text("Synopsis de Dune")
                expect(warnings).to_have_count(1)
                expect(warnings).to_contain_text("Weekly quota exceeded")
                # The default folder remains reachable through the ordinary send path.
                page.get_by_label("Destination", exact=True).select_option("")
                choose("Dune.2021.1080p")
                send().click()
                expect(page.get_by_text("No Requests here.")).to_be_visible()
                assert len(sent) == 1 and sent[0][0] == "a" * 40
                page.get_by_role("button", name="History", exact=True).click()
                expect(panel).to_contain_text("Accepted beyond the Member's weekly quota.")
                # Two pending seasons may be satisfied by one actual torrent send.
                from tests.test_series_requests import TKEY, add

                media = app.state.agent_service.media
                with media.lock, media.db:
                    for n in (1, 2):
                        add(media.db, n, f"Severance.S0{n}", "season", [n], size=2 * GB)
                    add(media.db, 3, "Severance.INTEGRALE", "complete", [1, 2], size=4 * GB)
                    media.db.execute("INSERT INTO series_title VALUES (?, '95396', 0, 0)", (TKEY,))
                    media.db.execute(
                        "INSERT INTO series_meta (tmdb, title, original_title, year,"
                        " overview, genres, status, rating, poster, fetched)"
                        " VALUES ('95396', 'Severance', 'Severance',"
                        " '2022', 'Season fixture', '[]', 'Ended', '12', '', 0)"
                    )
                    for n in (1, 2):
                        media.db.execute(
                            "INSERT INTO series_season VALUES ('95396', ?, ?, 1)", (n, f"S{n}")
                        )
                        media.db.execute(
                            "INSERT INTO series_episode (tmdb,season,episode,title,overview)"
                            " VALUES ('95396', ?, 1, 'T', '')",
                            (n,),
                        )
                media._series_changed()
                media.series_index(fresh=True)  # built now, not aside while the page asks
                app.state.accounts.set_caps(ids["Zoe"], Caps())
                for n in (1, 2):
                    app.state.requests.ask_film(
                        ids["Zoe"],
                        FilmAsk(f"tv-95396:{n}", f"Severance S{n}", "2022", 2 * GB, "zoe-ask"),
                    )
                page.get_by_role("button", name="Refresh", exact=True).click()
                page.get_by_role("button", name="Pending", exact=True).click()
                # One card for the ask, one table row per asked season.
                page.locator(".request-member").filter(has_text="Zoe").click()
                expect(page.locator(".request-row")).to_have_count(1)
                expect(page.locator(".request-row")).to_contain_text("Zoe → seasons 1 and 2")
                expect(panel.locator(".request-ask-table tbody tr")).to_have_count(2)
                # An Intégrale covering both seasons is one merged row.
                choose("Severance.INTEGRALE")
                expect(panel.locator(".request-ask-table tbody tr")).to_have_count(1)
                expect(panel.locator(".request-ask-table tbody tr")).to_contain_text(
                    "Seasons 1 and 2"
                )
                expect(panel.locator(".request-impact")).to_contain_text("Member charge 4 GiB")
                expect(send()).to_have_text("Send 2 seasons · 4 GiB")
                send().click()
                expect(page.get_by_text("No Requests here.")).to_be_visible()
                assert len(sent) == 2 and sent[-1][0] == f"{3:040x}"
                # The same destination can become stale or lose its verified mapping.
                page.get_by_role("button", name="All members").click()
                stale_disk = True
                page.get_by_role("button", name="Refresh", exact=True).click()
                expect(panel).to_contain_text("A current verified destination is required.")
                expect(send()).to_be_disabled()
                stale_disk, verified, capacity = False, False, 0
                page.get_by_role("button", name="Refresh", exact=True).click()
                expect(page.locator("#request-capacity .forecast-number").nth(2)).to_have_text(
                    "0 GiB"
                )
                expect(panel).to_contain_text("Unavailable")

                def verify_folder(client, destination):
                    nonlocal verified
                    assert (client, destination) == (
                        "default",
                        "archive" if verify_on_accept else "movies",
                    )
                    verified = True

                app.state.request_storage.verify_destination = verify_folder
                panel.get_by_role("button", name=f"Verify {movies}", exact=True).click()
                expect(send()).to_be_enabled()
                assert len(sent) == 2  # checking a folder never accepts the request
                # A readable mounted destination can be checked as part of accepting the request.
                verified, verify_on_accept = False, True
                page.get_by_role("button", name="Refresh", exact=True).click()
                expect(panel).to_contain_text("verified when you accept")
                page.get_by_label("Destination", exact=True).select_option("archive")
                choose("Dune.2021.1080p")
                send().click()
                expect(page.get_by_text("No Requests here.")).to_be_visible()
                assert verified and sent[-1] == ("a" * 40, "default", str(archive))
                # A queued release also requested and selected occupies space once.
                legend = page.evaluate("""() => {
                  const root = document.createElement('div');
                  const c = {hash:'sample', size:2**30, tracker:'c411', status:'queued'};
                  const other = {...c,hash:'second',tracker:'other'};
                  renderCapacityForecast(root,{margin:{capacity:4*2**30, uploaded:4*2**30},
                    queue:[c,other],selected:[c],reservations:[c],say:en=>en});
                  return [...root.querySelectorAll('.forecast-card')]
                    .map(n=>n.innerText || n.textContent);
                }""")
                assert "Selection · 1.000 GiB" in legend[0]
                assert "Requests · 0.000 GiB" in legend[0]
                assert "Queued · 1.000 GiB" in legend[0]
                assert "Queued · 0.000 GiB" in legend[2]
                assert not errors
                browser.close()
        finally:
            server.should_exit = True
            worker.join(timeout=5)


def test_one_ask_is_one_card_and_only_the_checked_seasons_are_sent(tmp_path):
    import uvicorn
    from playwright.sync_api import expect, sync_playwright

    from tests.test_request_asks import TKEY, add

    config, setup, _, _ = prepared(tmp_path)
    movies = setup.download_folder()
    assert movies is not None
    setup.settings.capture_client()
    app = create_app(
        config, password="test-password-long", members_enabled=True, service_override=setup
    )
    media = app.state.agent_service.media
    with media.lock, media.db:
        add(media.db, 1, "Severance.S01.MULTi.1080p", "season", [1], size=2 * GB)
        add(media.db, 2, "Severance.S02.MULTi.1080p", "season", [2], size=3 * GB)
        add(media.db, 3, "Severance.S03E01.MULTi.1080p", "episode", [3], 3, 1, size=GB)
        media.db.execute("INSERT INTO series_title VALUES (?, '95396', 0, 0)", (TKEY,))
        media.db.execute(
            "INSERT INTO series_meta (tmdb, title, original_title, year, overview, genres,"
            " status, rating, poster, fetched) VALUES ('95396', 'Severance', 'Severance',"
            " '2022', 'Season fixture', '[]', 'Returning Series', '12', '', 0)"
        )
        for n in (1, 2, 3):
            media.db.execute("INSERT INTO series_season VALUES ('95396', ?, ?, 1)", (n, f"S{n}"))
    media._series_changed()
    media.series_index(fresh=True)
    lea = app.state.accounts.create("Lea", "lea", {Permission.REQUEST})
    for n in (1, 2, 3):  # one ask: season 3 has no pack yet, only its first episode
        app.state.requests.ask_film(
            lea, FilmAsk(f"tv-95396:{n}", f"Severance S{n}", "2022", 0, "lea-ask", "series")
        )
    app.state.request_approval.refresh = lambda requests: None
    app.state.request_approval.margin = lambda pending, client_id="": {
        "capacity": 500 * GB, "uploaded": 5 * 1024 * GB, "upload_credit": 0,
        "downloaded": 0, "downloading": 0, "pending": pending, "stale": False,
    }  # fmt: skip
    sent = []
    app.state.request_approval.send = lambda *args: sent.append(args)

    def snapshot(client_id="", category=None, destination_id=""):
        disk = {
            "id": "movies", "folders": [str(movies)], "available_bytes": 100 * GB,
            "total_bytes": 200 * GB, "free_bytes": 100 * GB, "reserved_bytes": 0,
            "margin_bytes": 0, "source": "fixture", "stale": False,
        }  # fmt: skip
        return {
            "clients": [{"id": "default", "name": "Local"}], "client_id": "default",
            "selected_id": "movies",
            "destinations": [
                {
                    "id": "movies", "disk_id": "movies", "client_path": str(movies),
                    "local_path": str(movies), "verified": True, "verify_on_accept": False,
                }
            ],
            "disks": [disk], "available_bytes": 100 * GB, "total_bytes": 200 * GB, "transfers": [],
        }  # fmt: skip

    app.state.request_storage.snapshot = snapshot
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        worker = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        worker.start()
        try:
            with sync_playwright() as pw:
                browser = pw.chromium.launch()
                page = browser.new_page(viewport={"width": 1440, "height": 960}, locale="en-US")
                page.add_init_script("localStorage.setItem('tl-language','en')")
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(f"http://127.0.0.1:{listener.getsockname()[1]}/")
                page.get_by_role("button", name="I am the owner").click()
                page.get_by_label("Server password").fill("test-password-long")
                page.locator("#login-form button.primary").click()
                shell_navigate(page, "requests")
                panel = page.locator(".request-inspector")
                send = panel.locator(".request-send .primary")
                rows = panel.locator(".request-ask-table tbody tr")
                # One card for the three season rows; the ask is named, not its rows.
                expect(page.locator(".request-row")).to_have_count(1)
                expect(page.locator(".request-row")).to_contain_text("Lea → seasons 1 to 3")
                expect(panel.locator(".request-ask")).to_contain_text("The complete series · 3")
                expect(rows).to_have_count(3)
                expect(rows.nth(0)).to_contain_text("Severance.S01.MULTi.1080p")
                expect(rows.nth(2)).to_contain_text("Airing · 1 episodes out")
                expect(rows.nth(2)).to_contain_text("Not followed · stays pending")
                expect(rows.nth(2).get_by_role("checkbox")).to_be_disabled()
                expect(send).to_have_text("Send 2 seasons · 5 GiB")
                # The series is airing: the follow block is offered, off since Lea did not ask.
                follow = panel.locator(".request-follow-block")
                expect(follow).to_contain_text("Follow the series")
                expect(follow.get_by_label("Do not follow")).to_be_checked()
                # Uncheck season 2: only season 1 goes, and the button says so.
                rows.nth(1).get_by_role("checkbox").uncheck()
                expect(send).to_have_text("Send season 1 · 2 GiB")
                expect(panel.locator(".request-leftover")).to_contain_text("1 season not sent")
                panel.locator(".request-leftover").get_by_label("Refuse").check()
                follow.get_by_label("Complete seasons").check()
                expect(send).to_have_text("Send season 1 · 2 GiB + follow the series")
                expect(rows.nth(2)).to_contain_text("Covered by the series follow")
                assert sent == []  # nothing goes before the button
                send.click()
                expect(page.get_by_text("No Requests here.")).to_be_visible()
                assert [args[0] for args in sent] == [f"{1:040x}"]  # season 2 never went
                states = {r["film"]: r["state"] for r in app.state.requests.review() if r["film"]}
                assert states == {
                    "tv-95396:1": "sent", "tv-95396:2": "refused", "tv-95396:3": "cancelled",
                }  # fmt: skip
                assert app.state.series_follows.following(lea) == ["tv-95396"]
                assert not errors
                browser.close()
        finally:
            server.should_exit = True
            worker.join(timeout=5)
