"""L7 authenticates to each old application and downloads each type of follow over BitTorrent."""

import json
from pathlib import Path

import httpx
import pytest

from tests.release_other_case import other_case_factory  # noqa: F401
from tests.test_release_live import LIVE, digest, sandbox, torrents, until
from tests.test_release_sandbox import load
from tests.test_release_sonarr_live import add_release, complete_hashes, publish

pytestmark = pytest.mark.skipif(not LIVE, reason="requires the isolated release sandbox")
FAMILY = {
    "lidarr": "music",
    "readarr": "books",
    "mylar": "comics",
    "kapowarr": "comics",
    "whisparr": "adult",
}


def seed_release(c, app):
    music, meta = load("release_music_catalogue"), load("release_other_catalogues")
    base = c.case / "seeder/complete"
    if app == "lidarr":
        name = "The.Sandbox.Quartet.First.Light.2020.FLAC-L7"
        path = sandbox.release_media.flac(
            base / name / "01 - First Light.flac", 1, music.ALBUM, music.ARTIST
        )
        category, attrs = (
            3040,
            {
                "artist": music.ARTIST,
                "album": music.ALBUM,
                "musicbrainzArtistId": music.ARTIST_ID,
                "musicbrainzReleaseGroupId": music.GROUP_ID,
            },
        )
    elif app == "readarr":
        name = "Frank.Herbert.Dune.1965.EPUB-L7"
        path = sandbox.release_media.epub(base / name / "Dune.epub")
        category, attrs = 7020, {"isbn13": "9780441013593"}
    elif app == "whisparr":
        name = "Harbour.Studio.Studio.Lighting.Study.2024.1080p.WEB-L7"
        path = sandbox.release_media.video(base / name / (name + ".mkv"), seconds=4)
        category, attrs = 6010, {"stashdb": meta.STASH_ID, "tpdb": meta.TPDB_ID}
    else:
        name = "Little Nemo in Slumberland 002 (1905) (digital) L7"
        path = sandbox.release_media.cbz(base / name / (name + ".cbz"))
        category, attrs = 7030, {"comicvine_volume": meta.COMIC_ID}
    blob, infohash = sandbox.release_media.make_torrent(path.parent, c.announce, private=True)
    (c.case / "indexer/torrents" / (infohash + ".torrent")).write_bytes(blob)
    row = {
        "name": name,
        "infohash": infohash,
        "size": path.stat().st_size,
        "files": [path.name],
        "seeders": 1,
        "category": category,
        **attrs,
    }
    add_release(c.case, c.seeder, row)
    until(lambda: infohash in complete_hashes(c.seeder), "Seeder did not verify fixture pieces")
    publish(c.case, [row])
    return row, path


def native_client_enabled(c):
    prefix = load("arr_sandbox").APPS[c.native.app][2]
    with httpx.Client(
        base_url=c.native.native_url,
        headers={"X-Api-Key": c.native.key},
        trust_env=False,
        timeout=10,
    ) as api:
        rows = api.get(prefix + "/downloadclient").raise_for_status().json()
        return [r["enable"] for r in rows]


def imported_follow(c, app):
    owner = c.owner
    meta = load("release_other_catalogues")
    settings = owner.get("/api/settings")
    owner.post(
        "/api/settings/release_score", {"value": {**settings["release_score"], "threshold": 0}}
    )
    conn = settings["connections"]["client"]
    indexer = {"url": "http://tlrel-l7-indexer:9117/api", "api_key": sandbox.INDEXER_KEY}
    owner.post(
        "/api/settings/connections",
        {
            "value": {
                "client": {k: conn[k] for k in ("client", "name", "host", "username")},
                "indexer": indexer,
                "proxy": {"address": "", "username": "", "torrent_client": False},
                "comicvine_api_key": meta.COMIC_KEY,
                "tpdb_api_key": meta.TPDB_KEY,
                "stashdb_api_key": meta.STASH_KEY,
            }
        },
    )
    if app == "lidarr":
        music = load("release_music_catalogue")
        result = owner.get(
            "/api/follows/music-search", params={"q": music.ARTIST, "type": "artist"}
        )
        assert any(row["mbid"] == music.ARTIST_ID for row in result["results"])
        # Fetch the cover advertised by this edition using the sandbox app's normal trust store.
        cover_url = f"https://coverartarchive.org/release/{music.RELEASE_ID}/front-250"
        output = sandbox.run(
            "docker",
            "exec",
            sandbox.name("l7-tl"),
            "python",
            "-c",
            "import sys, urllib.request; "
            "data = urllib.request.urlopen(sys.argv[1], timeout=8).read(); "
            "print(data[:8].hex(), len(data))",
            cover_url,
        )
        magic, size = output.split()
        assert magic == "89504e470d0a1a0a" and int(size) > 40
    if app == "whisparr":
        owner.post("/api/setup/adult-content", {"enabled": True})
    prefix = "/api/arr/" + app
    owner.post(prefix + "/connect", {"url": c.native.url, "api_key": c.native.key})
    kind = FAMILY[app]
    body = {"roots": [c.native.root]} if app in ("mylar", "kapowarr", "readarr") else {}
    first = owner.post(prefix + "/import", body)
    facts = {"source": app, "initial_status": first["status"]}
    if app in ("lidarr", "whisparr"):
        assert first["status"] == "waiting" and native_client_enabled(c) == [True]
        done = owner.post(prefix + "/import", {"confirm_disable_clients": True})
        assert done["status"] == "taken_over" and done["takeover"]["how"] == "confirmed"
        assert native_client_enabled(c) == [False]
        facts["native_client_disabled"] = True
        if app == "whisparr":
            # Whisparr's API names the scene only by its own id; its metadata server gives
            # TPDB's (#47). The number Whisparr also keeps must not become the follow's id.
            [imported] = owner.get("/api/follows/adult")["follows"]
            assert imported["tpdb"] == meta.TPDB_ID and not imported.get("stash")
            assert imported["title"] == meta.SCENE_TITLE
            facts["scene_id"] = "tpdb from Whisparr's metadata server"
            stash = owner.post("/api/follows/adult", {"stash": meta.STASH_ID, "auto": False})
            assert stash["title"] == meta.SCENE_TITLE  # StashDB is still read for a new follow
            owner.call("DELETE", "/api/follows/adult/" + stash["id"]).raise_for_status()
    elif app in ("mylar", "kapowarr"):
        assert first["running"] and first["follows"]["made"]["series"]

        mounts = {"/data": c.case / "data"}
        # Stop just this case's source and let the normal import path observe its absence.
        load("release_completion_client").checked(sandbox.name("l7-" + app), "l7-" + app, mounts)
        sandbox.run("docker", "stop", sandbox.name("l7-" + app))
        assert owner.post(prefix + "/import", body)["taken_over"]
        (c.case / "catalogue/issue-2-published").touch()
        facts["source_stopped"] = True
    else:
        assert first["running"] and first["follows"]["made"]["books"]
    rows = owner.get("/api/follows/" + kind)["follows"]
    if app == "readarr":
        rows = [r for r in rows if r.get("isbn") == "9780441013593"]
    if app == "lidarr":
        rows = [
            r for r in rows if r.get("artist_mbid") == load("release_music_catalogue").ARTIST_ID
        ]
    [row] = rows
    assert not row.get("held_until_takeover")
    route = f"/api/follows/{kind}/{row['id']}"
    owner.call("PATCH", route, json={"auto": False}).raise_for_status()
    return route, facts


def organise_music(c, received: Path, infohash: str) -> dict:
    """#14 story 41: Ranger files the downloaded album into a music library by its tags, with
    the music Organisation template, and the torrent keeps seeding."""
    music = load("release_music_catalogue")
    board = "/api/files/organisation"
    (c.case / "data/Music").mkdir(exist_ok=True)  # Lidarr's root folder
    c.owner.post(
        "/api/setup/folder",
        {"local": "/data/Music", "client_path": "", "purpose": "library", "kind": "music"},
    )
    c.owner.post(board + "/role", {"path": "/data/Music", "role": "lib", "kind": "music"})
    c.owner.post(board + "/link", {"path": "/data/complete", "to": "/data/Music"})
    c.owner.post(board + "/scan")
    until(lambda: not c.owner.get(board)["scanning"], "Ranger did not finish its folder scan")
    sha = digest(received)
    c.owner.post(board + "/ranger", {"paths": ["/data/complete"]})  # the album's provenance

    def filed():
        found = [
            p for p in (c.case / "data/Music").rglob("*.flac") if p.is_file() and digest(p) == sha
        ]
        return found or None

    [placed] = until(filed, "Ranger did not file the album into the music library", 60)
    parts = placed.relative_to(c.case / "data/Music").parts
    assert parts[0] == music.ARTIST and parts[1].startswith(music.ALBUM), parts
    assert "Track 1" in parts[-1] and digest(placed) == sha, parts
    until(lambda: infohash in complete_hashes(c.transmission), "The album stopped seeding", 60)
    return {
        "library_path": "/".join(parts),
        "hardlinked": received.exists() and placed.samefile(received),
    }


@pytest.mark.parametrize("app", list(FAMILY))
def test_native_import_takeover_and_follow_download(other_case_factory, app):  # noqa: F811
    with other_case_factory(app) as c:
        route, facts = imported_follow(c, app)
        row, seed = seed_release(c, app)
        feed = {
            "name": "L7 native releases",
            "query": "L7",
            "categories": [row["category"]],
            "mode": "review_only",
            "include_current": True,
        }
        preview = c.owner.post("/api/feeds/preview", feed)
        assert [r["infohash"] for r in preview["rows"]] == [row["infohash"]]
        feed_id = c.owner.post("/api/feeds", {"subscription": feed})["id"]
        result = c.owner.post(f"/api/feeds/{feed_id}/refresh")
        assert [r["infohash"] for r in result["rows"]] == [row["infohash"]]

        def search_for_release():
            found = c.owner.post(route + "/search")
            return next(
                (t for t in found["targets"] if t["release"]["hash"] == row["infohash"]), None
            )

        # The follow service shares an RSS snapshot for 20 seconds between ticks.
        target = until(search_for_release, "Imported follow did not find the indexed release", 35)
        if app in ("mylar", "kapowarr"):
            # Issue 2 was published after the import. The existing ComicVine snapshot
            # contains only issue 1, so a human must approve this release by title.
            assert not target["release"]["verified"] and target["target"] == "review"
            facts["review"] = "Owner approved the newly published issue by title"
        else:
            assert target["release"]["verified"]
        assert not torrents(c.transmission)
        sent = c.owner.post(route + "/validate", {"target": target["target"]})
        assert any(r["hash"] == row["infohash"] for r in sent["sent"])
        until(
            lambda: row["infohash"] in complete_hashes(c.transmission),
            "Native download did not finish",
            100,
        )
        [real] = [
            t
            for t in torrents(c.transmission, "downloadDir", "totalSize", "downloadedEver")
            if t["hashString"] == row["infohash"]
        ]
        assert real["downloadedEver"] >= row["size"] and real["totalSize"] == row["size"]
        received = (
            c.case
            / "data"
            / Path(real["downloadDir"]).relative_to("/downloads")
            / row["name"]
            / seed.name
        )
        assert (
            received.is_file() and digest(received) == digest(seed) and not received.samefile(seed)
        )
        facts.update(
            follow=FAMILY[app], hash=row["infohash"], bytes=real["totalSize"], sha256=digest(seed)
        )
        log = c.case / "catalogue/tmdb-http.jsonl"
        events = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
        assert all(event["route"] is not None for event in events), events
        routes = {event["route"] for event in events if event["status"] == 200}
        required = {
            "lidarr": {"musicbrainz.artist.search", "coverartarchive.front-250"},
            "readarr": set(),
            "mylar": {"comicvine.volume"},
            "kapowarr": {"comicvine.volume"},
            # The imported follow takes its title from Whisparr: TPDB itself is not asked.
            "whisparr": {"stashdb.findScene", "whisparr.site"},
        }
        assert required[app] <= routes, routes
        facts["catalogue_routes"] = sorted(routes)
        if app == "lidarr":
            facts["organised"] = organise_music(c, received, row["infohash"])
        (c.proof / "transfer.json").write_text(json.dumps(facts, indent=2))
