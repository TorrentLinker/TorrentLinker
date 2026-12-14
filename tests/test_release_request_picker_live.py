"""L6: members request titles; an Approver selects between Catalogue and Torznab releases."""

import json
import os
import shutil
import sqlite3
from contextlib import closing
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest

from tests.release_request_films import (
    FILM_ID,
    SERIES_ID,
    account_page,
    catalogue_index,
    prepare_request_films,
    stage_request_films,
)
from tests.shell_support import shell_navigate
from tests.test_release_live import LIVE, sandbox
from tests.test_release_sandbox import load
from torrentlinker.web.app import create_app

pytest_plugins = ["tests.release_members"]
pytestmark = pytest.mark.skipif(
    not LIVE or os.getenv("TL_WEB_BROWSER") != "1",
    reason="requires the local Chromium release sandbox",
)


def prepare_request_picker(case, announce):
    prepare_request_films(case, announce)
    # The public-image downloader rejects private DNS addresses, including our TMDb container.
    # Prime two poster cache entries in a separate app before the candidate starts. The actual
    # member requests will authenticate, read the cached assets and decode them in Chromium.
    tmdb = load("release_tmdb")
    source = case / "poster-source"
    app = create_app(source, password=sandbox.PASSWORD, monitor_verifications=False)
    follows = app.state.agent_service.feed_control.follows
    config = case / "tl/config"
    for title in ("Nosferatu", "The Lighthouse Keepers"):
        path = tmdb.poster_name(title)
        poster = tmdb.Catalogue.image({"file": path[1:]})
        with patch(
            "torrentlinker.assistant.images.fetch_image", return_value=(poster.body, poster.kind)
        ) as fetch:
            assert follows.poster(path).is_file()
        fetch.assert_called_once_with("https://image.tmdb.org/t/p/w342" + path)
    with closing(sqlite3.connect(config / "feeds.sqlite")) as cached:
        follows.db.backup(cached)
    shutil.copytree(source / "media-artwork", config / "media-artwork")


def request_titles(browser, house):
    from playwright.sync_api import expect

    page = account_page(browser, house, "camille", ["films", "series", "request"])
    panel = page.frame_locator("#media-frame")
    panel.locator("#media-requests-bell").click()
    drawer = panel.locator("#media-requests")
    search = drawer.get_by_role("searchbox")
    releases = []
    for media_type, title in (("movie", "Nosferatu"), ("tv", house.series["title"])):
        if media_type == "tv":
            drawer.get_by_role("button", name="Séries", exact=True).click()
        search.fill(title)
        result = drawer.locator(".media-title").filter(has_text=title)
        expect(result).to_be_visible(timeout=20000)
        image = result.locator("img")
        expect(image).to_be_visible()
        assert image.evaluate("async img => { await img.decode(); return img.naturalWidth; }") > 0
        if media_type == "tv":
            season = result.get_by_role("button", name="Saison 1", exact=True)
            season.click()
            expect(season).to_have_attribute("aria-pressed", "true")
        page.screenshot(path=house.proof / f"demande-{media_type}.png")
        with page.expect_response(
            lambda r: r.request.method == "POST" and urlsplit(r.url).path == "/api/requests/title"
        ) as pending:
            result.get_by_role("button", name="Demander", exact=True).click()
        response = pending.value
        assert response.status == 200
        (row,) = response.json()["requests"]
        releases.append(row["id"])
    mine = page.request.get("/api/requests").json()["requests"]
    assert {row["film"] for row in mine} == {"tmdb-" + FILM_ID, f"tv-{SERIES_ID}:1"}
    assert all(r["state"] == "pending" for r in mine)
    assert all(not {"infohash", "release", "chosen_size", "quoted"} & r.keys() for r in mine)
    assert page.request.get("/api/requests/review").status == 403
    page.context.close()
    return releases


@pytest.mark.parametrize("member_case", [prepare_request_picker], indirect=True)
def test_approver_chooses_between_catalogue_and_live(member_case):
    from playwright.sync_api import expect, sync_playwright

    house = member_case
    rows = stage_request_films(house)
    catalogue_index(house, rows["catalogue"])
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            requested = request_titles(browser, house)
            page = account_page(browser, house, "louise", ["films", "series", "approve"])
            shell_navigate(page, "requests")
            review = page.request.get("/api/requests/review?client_id=default")
            assert review.status == 200
            entries = {r["film"]: r for r in review.json()["requests"]}
            film, series = entries["tmdb-" + FILM_ID], entries[f"tv-{SERIES_ID}:1"]
            assert {film["id"], series["id"]} == set(requested)
            releases = {r["hash"]: r for r in film["releases"]}
            saved, live = rows["catalogue"]["infohash"], rows["live"]["infohash"]
            assert set(releases) == {saved, live}, releases
            assert releases[saved]["tracker"] == "c411"
            assert releases[live]["tracker"] != "c411"
            assert releases[live]["size"] == rows["live"]["size"]
            (pack,) = [r for r in series["releases"] if r["hash"] == rows["pack"]["infohash"]]
            assert pack["covers"] == [1] and pack["tracker"] == releases[live]["tracker"]
            assert film["preselected"] in releases
            page.locator(".request-list button").filter(has_text="Nosferatu").click()
            assert film["catalogue"]["duration"] == 94 * 60
            expect(page.locator(".request-inspector .request-hero")).to_contain_text("94 min")
            picker = page.locator(".request-inspector .request-comparison")
            historical = picker.get_by_role("row").filter(has_text=rows["catalogue"]["name"])
            current = picker.get_by_role("row").filter(has_text=rows["live"]["name"])
            expect(historical).to_contain_text("c411")
            current.get_by_role("radio").check()
            expect(current.get_by_role("radio")).to_be_checked()
            expect(historical.get_by_role("radio")).not_to_be_checked()
            page.screenshot(path=house.proof / "validateur-releases.png")
            page.context.close()
        finally:
            browser.close()
    searches = []
    for line in (house.case / "indexer/http.jsonl").read_text().splitlines():
        lookup = json.loads(line)
        params = parse_qs(urlsplit(lookup["path"]).query)
        if params.get("tmdbid") == [FILM_ID] or "nosferatu" in params.get("q", [""])[0].lower():
            searches.append({k: params[k][0] for k in ("t", "q", "tmdbid") if k in params})
    assert searches, "The case Torznab did not receive any live search for the requested film"
    (house.proof / "choix-des-releases.json").write_text(
        json.dumps(
            {
                "film": FILM_ID,
                "torznab_searches": searches,
                "series": SERIES_ID,
                "requests": requested,
                "catalogue": {"hash": saved, "tracker": releases[saved]["tracker"]},
                "live": {"hash": live, "tracker": releases[live]["tracker"]},
                "season_pack": {"hash": pack["hash"], "covers": pack["covers"]},
            },
            indent=2,
        )
        + "\n"
    )
