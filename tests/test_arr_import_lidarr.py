"""Import Lidarr in one click (#268, ADR-0036), at the web API seam.

A fake Lidarr answers at the network edge, under /api/v1, as the fakes of Radarr and Sonarr do,
and fails the test on any write it was not told to accept. MusicBrainz, qBittorrent and the
Indexers are the fakes of the follows tests: nothing here reaches a real client, Lidarr,
MusicBrainz or tracker."""

# ruff: noqa: F811
from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from tests.file_features import FILES_ON
from tests.test_arr_import import SIZE
from tests.test_follows import until, world  # noqa: F401
from tests.test_follows_music import (
    ARTIST,
    GROUP,
    NEW_GROUP,
    FakeMusicBrainz,
    Music,
)
from torrentlinker import net
from torrentlinker.arr_import import PROBE_EVERY, STOPPED_AFTER
from torrentlinker.domain import Torrent

URL = "http://lidarr.test"
KEY = "disposable-lidarr-key"
JUSTICE = "aaaa0000-0000-0000-0000-000000000009"
CROSS = "bbbb0000-0000-0000-0000-000000000009"
PENDING = "5" * 40
HASH = "6" * 40
MUSIC = "music"
FILE = "/data/music/Daft Punk/Discovery (2001)/01 - One More Time.flac"
NAMING = "{Artist Name}/{Album Title} ({Release Year})/{track:00} - {Track Title}"


class Lidarr:
    """The instance: GETs answer under /api/v1, one PUT is accepted when the Owner allowed it."""

    def __init__(self):
        self.up, self.allow_write = True, False
        self.unexpected: list[str] = []
        self.writes: list[tuple[str, dict]] = []
        self.requests: list[tuple[str, str]] = []
        self.clients = [
            {"id": 1, "name": "qBittorrent", "enable": True, "protocol": "torrent",
             "implementation": "QBittorrent",
             "fields": [{"name": "musicCategory", "value": "lidarr"}]},
        ]  # fmt: skip
        artist = {"monitored": True, "qualityProfileId": 1, "monitorNewItems": "all",
                  "metadataProfileId": 1}  # fmt: skip
        self.resources: dict = {
            "system/status": {
                "appName": "Lidarr", "version": "2.5.3.4341", "instanceName": "Lidarr",
                "isDocker": True, "appData": "/config", "osName": "debian",
            },
            "rootfolder": [{"id": 1, "path": "/data/music"}],
            "artist": [
                {**artist, "id": 1, "artistName": "Daft Punk", "foreignArtistId": ARTIST,
                 "path": "/data/music/Daft Punk"},
                {**artist, "id": 2, "artistName": "Justice", "foreignArtistId": JUSTICE,
                 "path": "/data/music/Justice", "monitored": False},
                {**artist, "id": 3, "artistName": "No identity", "foreignArtistId": "",
                 "path": "/data/music/No identity"},
            ],
            "album": [
                {"id": 11, "artistId": 1, "title": "Discovery", "foreignAlbumId": GROUP,
                 "monitored": True, "releaseDate": "2001-03-12", "albumType": "Album"},
                {"id": 12, "artistId": 1, "title": "Random Access Memories",
                 "foreignAlbumId": NEW_GROUP, "monitored": True, "releaseDate": "2013-05-17",
                 "albumType": "Album"},
                {"id": 21, "artistId": 2, "title": "Cross", "foreignAlbumId": CROSS,
                 "monitored": False, "releaseDate": "2007-06-11", "albumType": "Album"},
            ],
            "trackfile": [{"id": 51, "artistId": 1, "albumId": 11, "path": FILE, "size": SIZE}],
            "history": [
                {"id": 1, "artistId": 1, "albumId": 11, "eventType": "downloadImported",
                 "downloadId": HASH.upper(), "data": {"importedPath": FILE}},
            ],
            "queue": [],
            "downloadclient": self.clients,
            "qualityprofile": [
                {"id": 1, "name": "Lossless", "upgradeAllowed": True, "cutoff": 1001,
                 "items": [
                     {"id": 1001, "name": "Lossless", "allowed": True, "items": [
                         {"quality": {"id": 6, "name": "FLAC"}, "items": [], "allowed": True}]},
                 ]},
            ],
            "importlistexclusion": [{"id": 1, "foreignId": JUSTICE, "artistName": "Justice"}],
            "metadataprofile": [
                {"id": 1, "name": "Standard",
                 "primaryAlbumTypes": [
                     {"albumType": {"id": 2, "name": "Album"}, "allowed": True},
                     {"albumType": {"id": 1, "name": "EP"}, "allowed": True},
                     {"albumType": {"id": 0, "name": "Single"}, "allowed": False}],
                 "secondaryAlbumTypes": [
                     {"albumType": {"id": 0, "name": "Studio"}, "allowed": True},
                     {"albumType": {"id": 6, "name": "Live"}, "allowed": False},
                     {"albumType": {"id": 1, "name": "Compilation"}, "allowed": False}]},
            ],
            "config/mediamanagement": {"copyUsingHardlinks": True},
            "config/naming": {
                "renameTracks": True, "artistFolderFormat": "{Artist Name}",
                "standardTrackFormat": NAMING.removeprefix("{Artist Name}/"),
            },
        }  # fmt: skip

    def handler(self, request: httpx.Request) -> httpx.Response:
        if not self.up:
            raise httpx.ConnectError("refused")
        assert request.url.path.startswith("/api/v1/"), request.url.path
        resource = request.url.path.removeprefix("/api/v1/")
        self.requests.append((request.method, resource))
        if request.method == "PUT" and resource == "downloadclient/1" and self.allow_write:
            body = json.loads(request.content)
            assert body == {**self.clients[0], "enable": False}
            self.clients[0]["enable"] = False
            self.writes.append((resource, body))
            return httpx.Response(202, json=body)
        if request.method != "GET" or resource not in self.resources:
            self.unexpected.append(f"{request.method} {resource}")
            return httpx.Response(500)
        data = self.resources[resource]
        if resource in {"history", "queue"}:
            return httpx.Response(200, json={"totalRecords": len(data), "records": data})
        if resource in {"album", "trackfile"}:
            data = [r for r in data if str(r["artistId"]) == request.url.params.get("artistId")]
        return httpx.Response(200, json=data)


@pytest.fixture
def lidarr(request, monkeypatch):
    w = request.getfixturevalue("world")
    w.setup.settings.feature_choices.update(FILES_ON)  # adoption ranges what it adopts
    fake = Lidarr()
    inner = net.client

    def route(request):
        if request.url.host == "lidarr.test":
            return fake.handler(request)
        return inner(torrent_client=True)._transport.handle_request(request)

    monkeypatch.setattr(
        net, "client", lambda **kw: httpx.Client(transport=httpx.MockTransport(route))
    )
    local = w.films / MUSIC / "Daft Punk" / "Discovery (2001)" / Path(FILE).name
    local.parent.mkdir(parents=True)
    local.write_bytes(b"f" * SIZE)
    w.client.by_hash[HASH] = Torrent(
        HASH, "Discovery", Path("/downloads"), files={f"{MUSIC}/Daft Punk/Discovery (2001)/"
                                                      f"{Path(FILE).name}": SIZE},
    )  # fmt: skip
    w.follows.libraries = lambda: [{"path": str(w.films / MUSIC), "kind": "other"}]
    w.mb = FakeMusicBrainz()
    w.follows.music.client = lambda: w.mb  # the import must not need it: it brings the names
    w.music = Music(w)
    entry = {"url": URL, "api_key": KEY}
    assert w.browser.post("/api/arr/lidarr/connect", json=entry).status_code == 200
    w.lidarr = fake
    w.importer = w.app.state.arr_import
    w.clock_now = [1_000.0]
    w.importer.clock = lambda: w.clock_now[0]
    w.storage = w.importer.storage
    yield w
    assert fake.unexpected == [], "Lidarr received a write nothing allowed"


def run(w, **body):
    answer = w.browser.post("/api/arr/lidarr/import", json=body)
    assert answer.status_code == 200, answer.text
    return answer.json()


def records(w, kind):
    with w.follows.lock:
        return {
            r["source_id"]: dict(r)
            for r in w.follows.db.execute(
                "SELECT * FROM arr_record WHERE source='lidarr' AND kind=?", (kind,)
            )
        }


def music_follows(w):
    answer = w.browser.get("/api/follows/music")
    assert answer.status_code == 200, answer.text
    return {(f["kind"], f["group_mbid"] or f["artist_mbid"]): f for f in answer.json()["follows"]}


def library(w):
    return str(w.films / MUSIC)


def stop(w):
    w.lidarr.up = False
    for _ in range(STOPPED_AFTER):
        w.clock_now[0] += PROBE_EVERY
        w.importer.watch()


def test_artists_albums_and_track_files_become_records_with_their_library(lidarr):
    result = run(lidarr)
    assert result["status"] == "waiting" and result["source"] == "lidarr"
    assert lidarr.lidarr.writes == []
    artists, albums = records(lidarr, "artist"), records(lidarr, "album")
    assert set(artists) == {"1"} and set(albums) == {"11", "12"}
    assert artists["1"]["library"] == library(lidarr) and artists["1"]["tmdb"] == ARTIST
    held = json.loads(artists["1"]["evidence"])
    local = lidarr.films / MUSIC / "Daft Punk" / "Discovery (2001)" / "01 - One More Time.flac"
    assert held["files"] == [str(local)]
    assert held["proof"]["relationship"] == "docker_path_alias"  # one real file proves the root
    assert held["proof"]["download_id"] == HASH
    assert result["reasons"]["conflicted"] == {"missing_musicbrainz_id": 1}
    assert result["reasons"]["skipped"]["excluded"] == 2  # Justice and its album
    assert lidarr.importer.never_proposed(JUSTICE, music=True)
    assert result["records"]["created"] == 3


def test_monitored_artists_and_albums_become_follows_with_their_musicbrainz_ids(lidarr):
    run(lidarr)
    follows = music_follows(lidarr)
    assert set(follows) == {("artist", ARTIST), ("album", NEW_GROUP)}  # the held album has none
    artist, album = follows[("artist", ARTIST)], follows[("album", NEW_GROUP)]
    assert artist["artist"] == "Daft Punk" and artist["library"] == library(lidarr)
    assert artist["baseline"] == 2  # the albums Lidarr already lists are not new
    assert album["title"] == "Random Access Memories" and album["artist_mbid"] == ARTIST
    assert artist["quality"] == "lossless" and album["quality"] == "lossless"
    # Lidarr's metadata profile allows albums and EPs, not singles, live or compilations.
    assert artist["types"] == ["album", "ep"]
    assert artist["rules"]["required"] == {"format": artist["rules"]["preferred"]["format"]}
    assert all(f["held_until_takeover"] and f["held_source"] == "lidarr" for f in follows.values())
    assert lidarr.mb.asked == []  # Lidarr brought the names: MusicBrainz was not asked


def test_the_switches_and_the_music_template_follow_lidarrs_settings(lidarr):
    run(lidarr)
    settings = lidarr.follows.settings()
    assert settings["auto"] and settings["retry"] and settings["keep_library"]
    assert settings["daily_gb"] >= 1_000_000 and settings["episodes"] is False
    assert lidarr.storage.templates()[library(lidarr)]["music"] == NAMING
    assert lidarr.storage.link_into_library() is True


def test_nothing_acts_on_lidarrs_files_until_lidarr_stops_answering(lidarr):
    run(lidarr)
    assert "Lidarr" in (lidarr.storage.owner_of(lidarr.films / MUSIC / "Daft Punk") or "")
    lidarr.music.add("Daft.Punk.RAM.2013.FLAC-GRP", group=NEW_GROUP, album="Random Access Memories")
    assert lidarr.follows.music.tick() == 0  # held: no target, no search, no download
    follow = music_follows(lidarr)[("album", NEW_GROUP)]
    assert lidarr.follows.music.search_now(follow["id"])["targets"] == []
    with pytest.raises(ValueError, match="Lidarr"):
        lidarr.follows.music.validate(follow["id"], NEW_GROUP)
    assert lidarr.client.downloads == []
    stop(lidarr)
    assert lidarr.storage.owner_of(lidarr.films / MUSIC / "Daft Punk") is None
    status = lidarr.browser.get("/api/arr/lidarr/import").json()
    assert status["status"] == "taken_over" and status["takeover"]["how"] == "stopped"
    assert lidarr.follows.music.tick() == 2
    sent = [s["hash"] for s in music_follows(lidarr)[("album", NEW_GROUP)]["sent"]]
    assert len(sent) == 1  # "Télécharger automatiquement" was ticked from Lidarr's behaviour
    until(lambda: lidarr.client.downloads == sent)


def test_a_new_album_of_a_taken_over_artist_is_found_and_the_known_ones_are_not(lidarr):
    run(lidarr)
    stop(lidarr)
    lidarr.music.flac()  # Discovery: Lidarr knew it
    tron = "bbbb0000-0000-0000-0000-0000000000aa"
    new = lidarr.music.add("Daft.Punk.Tron.2010.FLAC-GRP", group=tron, album="Tron")
    lidarr.follows.music.tick()
    follows = music_follows(lidarr)
    assert [s["hash"] for s in follows[("artist", ARTIST)]["sent"]] == [new]
    until(lambda: lidarr.client.downloads == [new])  # Discovery, known to Lidarr, was not taken


def test_rerunning_updates_in_place_and_never_duplicates(lidarr):
    first = run(lidarr)
    follows = music_follows(lidarr)
    again = run(lidarr)
    assert again["run_id"] != first["run_id"]
    assert again["records"] == {"created": 0, "updated": 0, "unchanged": 3}
    assert music_follows(lidarr) == follows


def test_the_confirmed_takeover_is_the_only_write_and_releases_the_holds(lidarr):
    run(lidarr)
    lidarr.lidarr.allow_write = True
    done = run(lidarr, confirm_disable_clients=True)
    assert done["status"] == "taken_over" and done["takeover"]["how"] == "confirmed"
    assert [w[0] for w in lidarr.lidarr.writes] == ["downloadclient/1"]
    assert not any(f["held_until_takeover"] for f in music_follows(lidarr).values())


def queue_album(w):
    name = "Daft.Punk.RAM.2013.FLAC-GRP"
    w.client.by_hash[PENDING] = Torrent(
        PENDING, name, Path("/downloads/lidarr"), files={f"{name}/01.flac": SIZE},
        progress=0.5, state="downloading", category="lidarr",
    )  # fmt: skip
    w.lidarr.resources["queue"].append(
        {"id": 7, "artistId": 1, "albumId": 12, "title": name, "protocol": "torrent",
         "downloadId": PENDING.upper()}
    )  # fmt: skip
    return name


def test_a_pending_album_is_adopted_and_not_taken_again(lidarr):
    name = queue_album(lidarr)
    [adopted] = run(lidarr)["adopted"]
    assert adopted["release"] == name and adopted["follow"] is True
    assert adopted["range"] is True
    follow = music_follows(lidarr)[("album", NEW_GROUP)]
    assert [(s["hash"], s["adopted"]) for s in follow["sent"]] == [(PENDING, True)]
    stop(lidarr)
    lidarr.music.add(name, group=NEW_GROUP, album="Random Access Memories")
    lidarr.follows.music.tick()
    assert music_follows(lidarr)[("album", NEW_GROUP)]["targets"] == []  # it is on its way


def test_an_adopted_album_is_ranged_once_after_takeover_into_the_albums_library(lidarr):
    name = queue_album(lidarr)
    run(lidarr)
    ranged: list[list[dict]] = []
    lidarr.app.state.auto_tidy.enqueue = lambda label, actor, rows: ranged.append(rows)
    done = Torrent(
        PENDING, name, Path("/downloads/lidarr"), files={f"{name}/01.flac": SIZE},
        progress=1.0, state="uploading", category="lidarr",
    )  # fmt: skip
    lidarr.client.by_hash[PENDING] = done  # it completes before the takeover
    lidarr.clock_now[0] += 120
    lidarr.importer.watch()
    assert ranged == []  # Lidarr still owns it
    stop(lidarr)
    lidarr.clock_now[0] += 120
    lidarr.importer.watch()
    [[row]] = ranged
    assert row["kind"] == "music" and row["top"] == str(lidarr.films / "lidarr" / name)
    assert row["keep"] == library(lidarr)  # the album's library, as Lidarr would have chosen
    lidarr.clock_now[0] += 120
    lidarr.importer.watch()
    assert len(ranged) == 1  # once per torrent


def rollback(w, run_id):
    answer = w.browser.post(f"/api/arr/lidarr/import/{run_id}/rollback")
    assert answer.status_code == 200, answer.text
    return answer.json()


def test_a_rollback_before_takeover_removes_the_follows_records_and_switches(lidarr):
    before = lidarr.follows.settings()
    done = run(lidarr)
    result = rollback(lidarr, done["run_id"])
    assert not result["taken_over"] and result["kept"] == []
    assert {r["kind"] for r in result["removed"]} >= {"artist", "album"}
    assert music_follows(lidarr) == {} and records(lidarr, "artist") == {}
    assert lidarr.follows.settings() == before
    assert all("music" not in t for t in lidarr.storage.templates().values())
    assert lidarr.browser.get("/api/arr/lidarr/import").json()["status"] == "rolled_back"


def test_a_rollback_after_takeover_keeps_a_follow_the_owner_changed(lidarr):
    done = run(lidarr)
    stop(lidarr)
    follows = music_follows(lidarr)
    changed = lidarr.browser.patch(
        f"/api/follows/music/{follows[('artist', ARTIST)]['id']}", json={"delay": 360}
    )
    assert changed.status_code == 200, changed.text
    result = rollback(lidarr, done["run_id"])
    assert result["taken_over"] is True
    [kept] = [k for k in result["kept"] if k["kind"] == "artist"]
    assert kept["reason"] == "changed_since" and kept["fields"] == ["delay"]
    assert set(music_follows(lidarr)) == {("artist", ARTIST)}


def test_lidarr_has_a_preview_and_a_connection_like_the_others(lidarr):
    answer = lidarr.browser.post("/api/arr/lidarr/preview")
    assert answer.status_code == 200, answer.text
    preview = answer.json()
    assert preview["source"]["app"] == "lidarr" and preview["counts"]["imported"] >= 1
    assert preview["profiles"][0]["release_score"]["name"] == "Lidarr · Lossless"
    run(lidarr)
    saved = lidarr.browser.get("/api/arr/lidarr/import").json()
    assert saved["metadata_profiles"] == [{"id": 1, "name": "Standard", "types": ["album", "ep"]}]
    assert lidarr.lidarr.writes == []
