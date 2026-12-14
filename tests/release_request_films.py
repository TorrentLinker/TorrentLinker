"""L6 release descriptors and a previously saved c411 Catalogue for the Approver."""

import json
import time
from pathlib import Path

from tests.test_release_live import sandbox, until
from tests.test_release_player_controls_live import context_for
from tests.test_release_sonarr_live import add_release
from torrentlinker.store import CatalogueRow, Store

FILM_ID = "653"
SERIES_ID = "90001"


def prepare_request_films(case: Path, announce: str) -> None:
    rows = {}
    names = {
        "catalogue": "Nosferatu.1922.MULTi.720p.BluRay.x264-L6",
        "live": "Nosferatu.1922.MULTi.1080p.BluRay.x264-L6",
        "pack": "The.Lighthouse.Keepers.S01.MULTi.1080p.WEB.H264-L6",
    }
    for hue, (source, name) in enumerate(names.items(), start=1):
        folder = case / "seeder/complete" / name
        folder.mkdir(parents=True)
        pack = source == "pack"
        videos = (
            [f"The.Lighthouse.Keepers.S01E{number:02d}.mkv" for number in (1, 2)]
            if pack
            else [name + ".mkv"]
        )
        for filename in videos:
            sandbox.release_media.video(folder / filename, hue=hue, seconds=4)
        # announce is case-specific, but only the info dictionary differentiates infohashes.
        (folder / "fixture.nfo").write_text(case.name + "\n" + str(case.parent.name))
        metainfo, infohash = sandbox.release_media.make_torrent(folder, announce, private=True)
        (case / "indexer/torrents" / (infohash + ".torrent")).write_bytes(metainfo)
        rows[source] = {
            "name": name,
            "category": {"catalogue": 2030, "live": 2040, "pack": 5040}[source],
            "seeders": 1,
            "size": sum(p.stat().st_size for p in folder.iterdir()),
            "infohash": infohash,
            "files": [*videos, "fixture.nfo"],
            "tmdb": SERIES_ID if pack else FILM_ID,
            "tvdb": "7000001" if pack else "",
            "imdb": "" if pack else "tt0013442",
        }
    stored = rows["catalogue"]
    store = Store(case / "tl/config/catalogue.sqlite")
    try:
        store.save_catalogue(
            [
                CatalogueRow(
                    stored["infohash"],
                    stored["name"],
                    stored["size"],
                    1,
                    stored["category"],
                    "",
                    "",
                    time.time(),
                    source="indexer",
                    root=1,
                ),
            ],
            metadata={stored["infohash"]: {"tmdb": FILM_ID}},
        )
        store.cache_torrent(
            stored["infohash"],
            (case / "indexer/torrents" / (stored["infohash"] + ".torrent")).read_bytes(),
        )
    finally:
        store._db.close()
    (case / "request-releases.json").write_text(json.dumps(rows, indent=2) + "\n")


def stage_request_films(house):
    """Publish only the live movie and the season pack through the case Torznab."""
    rows = json.loads((house.case / "request-releases.json").read_text())
    for release in rows.values():
        add_release(house.case, house.seeder, release)
    house.stage([rows["live"], rows["pack"]])
    return rows


MEMBER_PASSWORD = "local-L6-member-test"


def account_page(browser, house, login, permissions):
    house.owner.post(
        "/api/members",
        {
            "name": login.title(),
            "login": login,
            "password": MEMBER_PASSWORD,
            "permissions": permissions,
        },
    )
    context = context_for(browser, house.url)
    context.add_init_script("localStorage.setItem('tl-language', 'fr')")
    response = context.request.post(
        "/api/login",
        data={"login": login, "password": MEMBER_PASSWORD},
        headers={"X-TorrentLinker": "1"},
    )
    assert response.status == 200
    page = context.new_page()
    page.goto("/")
    return page


def catalogue_index(house, release):
    # Opening the real Tracker Films grid starts the released film indexing and TMDb matching job.
    house.owner.get(
        "/api/media/tracker-films", params={"q": "Nosferatu", "client_id": house.client}
    )

    def identified():
        response = house.owner.http.get(
            "/api/media/tracker-films/tmdb-" + FILM_ID, params={"client_id": house.client}
        )
        if response.status_code == 404:
            return False
        response.raise_for_status()
        return any(r["hash"] == release["infohash"] for r in response.json()["releases"])

    until(identified, "Catalogue film did not acquire its TMDb match", seconds=90)
