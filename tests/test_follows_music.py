"""Owner follows of music (#267), at the web API seam. MusicBrainz is a fake, the c411
Catalogue is seeded by hand, qBittorrent is the fake client and the clock is ours. Nothing
reaches MusicBrainz, a real Indexer or a client."""
# ruff: noqa: F811

from __future__ import annotations

import json
from typing import Any

import pytest

from tests.test_follows import GB, limits, until, world  # noqa: F401
from tests.test_send import release
from torrentlinker.store import CatalogueRow
from torrentlinker.torrent_meta import read_torrent

ARTIST = "aaaa0000-0000-0000-0000-000000000001"
GROUP = "bbbb0000-0000-0000-0000-000000000002"
NEW_GROUP = "bbbb0000-0000-0000-0000-000000000003"
OTHER_ARTIST = "aaaa0000-0000-0000-0000-000000000009"
OTHER_GROUP = "bbbb0000-0000-0000-0000-000000000009"


class FakeMusicBrainz:
    """MusicBrainz's answers for Daft Punk; any other id is an error."""

    def __init__(self):
        self.asked: list[str] = []

    def artist(self, mbid):
        self.asked.append(mbid)
        if mbid not in (ARTIST, OTHER_ARTIST):
            raise KeyError(mbid)
        return {"id": mbid, "name": "Daft Punk" if mbid == ARTIST else "Justice"}

    def release_group(self, mbid):
        self.asked.append(mbid)
        titles = {GROUP: "Discovery", NEW_GROUP: "Random Access Memories", OTHER_GROUP: "Cross"}
        if mbid not in titles:
            raise KeyError(mbid)
        artist = OTHER_ARTIST if mbid == OTHER_GROUP else ARTIST
        return {"id": mbid, "title": titles[mbid], "artist": "Daft Punk", "artist_ids": [artist],
                "year": "2001", "type": "album"}  # fmt: skip


class Music:
    """The c411 Catalogue's music listings of the world, each with a real torrent behind."""

    def __init__(self, world):
        self.world, self.n = world, 0

    def add(self, name, group=GROUP, artist=ARTIST, album="Discovery", seeders=20, **facts):
        self.n += 1
        data = release(self.world.tmp, name)
        infohash = read_torrent(data).infohash
        self.world.indexers.files[infohash] = data
        music = {
            "artist": "Daft Punk", "title": album, "type": "album", "artistKey": f"mb:{artist}",
            "musicbrainzReleaseGroupId": group, **facts,
        }  # fmt: skip
        row = CatalogueRow(infohash, name, 400_000_000, seeders, 3000,
                           f"https://c411.org/file?h={infohash}", "", 1.0)  # fmt: skip
        self.world.setup.store.save_catalogue([row], metadata={infohash: {"music": music}})
        return infohash

    def flac(self, **kw):
        return self.add("Daft.Punk.Discovery.2001.FLAC-GRP", **kw)


def hold(world, artist="Daft Punk", album="Discovery"):
    """The Library holds an album of the artist."""
    media = world.service.media
    path = world.films / f"{artist}-{album}.flac"
    path.write_bytes(b"x" * 100)
    body = {"kind": "music", "artist": artist, "album": album, "title": "One More Time"}
    with media.lock, media.db:
        media.db.execute(
            "INSERT INTO media_items VALUES (?,?,?,?,?,?,?,?)",
            (f"m-{album}", "default", str(path), str(world.films), 100, 0, 0, json.dumps(body)),
        )


@pytest.fixture
def songs(world):
    world.mb = FakeMusicBrainz()
    world.service.feed_control.follows.music.client = lambda: world.mb
    world.music = Music(world)
    return world


def follow_music(world, **body):
    made = world.browser.post("/api/follows/music", json=body)
    assert made.status_code == 200, made.text
    return made.json()


def listed(world, identifier=None) -> dict[str, Any]:
    rows = world.browser.get("/api/follows/music").json()["follows"]
    return next(r for r in rows if identifier is None or r["id"] == identifier)


def test_a_follow_is_identified_by_musicbrainz_ids_and_made_once(songs):
    album = follow_music(songs, group_mbid=GROUP)
    assert album["kind"] == "album" and album["group_mbid"] == GROUP
    assert album["title"] == "Discovery" and album["artist_mbid"] == ARTIST
    artist = follow_music(songs, artist_mbid=ARTIST)
    assert artist["kind"] == "artist" and artist["artist"] == "Daft Punk"
    assert follow_music(songs, group_mbid=GROUP)["id"] == album["id"]
    assert len(songs.browser.get("/api/follows/music").json()["follows"]) == 2
    for bad in (
        {},
        {"artist_mbid": "Daft Punk"},
        {"group_mbid": "x"},
        {"artist_mbid": "cccccccc-0000-0000-0000-000000000000"},
    ):
        assert songs.browser.post("/api/follows/music", json=bad).status_code in (400, 422, 404)


def test_following_an_album_finds_a_release_matched_to_its_release_group(songs):
    follow_music(songs, group_mbid=GROUP)
    songs.music.add("Justice.Cross.2007.FLAC-GRP", group=OTHER_GROUP, artist=OTHER_ARTIST)
    songs.follows.tick()
    assert listed(songs)["targets"] == []  # another album is not this one
    flac = songs.music.flac()
    songs.follows.tick()
    found = listed(songs)["targets"]
    assert [t["release"]["hash"] for t in found] == [flac] and found[0]["state"] == "found"
    assert songs.client.downloads == []  # Valider has not been pressed
    sent = songs.browser.post(f"/api/follows/music/{listed(songs)['id']}/validate",
                              json={"target": GROUP})  # fmt: skip
    assert sent.status_code == 200, sent.text
    until(lambda: songs.client.downloads == [flac])
    row = listed(songs)
    assert row["targets"] == [] and [s["hash"] for s in row["sent"]] == [flac]


def test_a_new_album_of_a_followed_artist_is_found_when_it_appears(songs):
    songs.music.flac()  # already there when the artist is followed
    follow_music(songs, artist_mbid=ARTIST)
    songs.follows.tick()
    assert listed(songs)["targets"] == []
    new = songs.music.add(
        "Daft.Punk.Random.Access.Memories.2013.FLAC-GRP", group=NEW_GROUP, album="RAM"
    )
    songs.music.add("Justice.Cross.2007.FLAC-GRP", group=OTHER_GROUP, artist=OTHER_ARTIST)
    songs.follows.tick()
    found = listed(songs)["targets"]
    assert [t["release"]["hash"] for t in found] == [new] and found[0]["target"] == NEW_GROUP


def test_an_artist_follow_may_take_the_albums_already_out(songs):
    flac = songs.music.flac()
    follow_music(songs, artist_mbid=ARTIST, existing=True)
    songs.follows.tick()
    assert [t["release"]["hash"] for t in listed(songs)["targets"]] == [flac]


def test_a_new_album_is_sent_when_the_follow_downloads_automatically(songs):
    limits(songs, auto=True)
    follow_music(songs, group_mbid=GROUP)
    flac = songs.music.flac()
    songs.follows.tick()
    until(lambda: songs.client.downloads == [flac])
    songs.follows.tick()
    songs.clock.advance(7 * 3600)
    songs.follows.tick()
    assert songs.client.downloads == [flac]  # never twice


def test_an_album_the_library_holds_is_not_taken_again(songs):
    hold(songs)
    follow_music(songs, group_mbid=GROUP)
    songs.music.flac()
    songs.follows.tick()
    assert listed(songs)["targets"] == [] and listed(songs)["state"] == "library"


def test_the_lossless_or_lossy_preference_is_part_of_the_rules(songs):
    mp3 = songs.music.add("Daft.Punk.Discovery.2001.MP3.320-GRP", seeders=90)
    flac = songs.music.add("Daft.Punk.Discovery.2001.FLAC-GRP", seeders=3)
    made = follow_music(songs, group_mbid=GROUP, quality="lossless")
    assert made["quality"] == "lossless" and made["rules"]["preferred"]["format"][0] == "FLAC"
    songs.follows.tick()
    assert [t["release"]["hash"] for t in listed(songs)["targets"]] == [flac]
    changed = songs.browser.patch(f"/api/follows/music/{made['id']}", json={"quality": "lossy"})
    assert changed.json()["quality"] == "lossy"
    assert [t["release"]["hash"] for t in listed(songs)["targets"]] == [mp3]
    strict = songs.browser.patch(
        f"/api/follows/music/{made['id']}",
        json={"rules": {"required": {"format": ["FLAC"]}}, "quality": ""},
    ).json()
    assert strict["quality"] == "" and strict["rules"]["required"] == {"format": ["FLAC"]}
    assert [t["release"]["hash"] for t in listed(songs)["targets"]] == [flac]


def test_ignorer_never_proposes_a_release_again_and_a_name_alone_matches_nothing(songs):
    follow_music(songs, group_mbid=GROUP)
    songs.music.add("Daft.Punk.Discovery.2001.NOID.FLAC-GRP", group="")  # no release group id
    songs.follows.tick()
    assert listed(songs)["targets"] == []
    flac = songs.music.flac()
    songs.follows.tick()
    ignored = songs.browser.post(f"/api/follows/music/{listed(songs)['id']}/ignore",
                                 json={"target": GROUP})  # fmt: skip
    assert ignored.status_code == 200 and ignored.json()["targets"] == []
    songs.follows.tick()
    assert flac not in [t["release"]["hash"] for t in listed(songs)["targets"]]


def test_a_held_follow_waits_for_its_source_to_stop(songs):
    made = follow_music(songs, group_mbid=GROUP, held_by="lidarr:run1")
    songs.music.flac()
    songs.follows.tick()
    assert listed(songs, made["id"])["targets"] == []
    assert songs.service.feed_control.follows.music.release_holds("lidarr") == 1
    songs.follows.tick()
    assert len(listed(songs, made["id"])["targets"]) == 1


def test_a_download_another_app_started_is_adopted_and_not_taken_again(songs):
    made = follow_music(songs, group_mbid=GROUP)
    music = songs.service.feed_control.follows.music
    assert music.adopt(made["id"], "c" * 40, "Daft.Punk.Discovery.FLAC", [GROUP]) is True
    assert music.adopt(made["id"], "c" * 40, "Daft.Punk.Discovery.FLAC", [GROUP]) is False
    songs.music.flac()
    songs.follows.tick()
    assert listed(songs)["targets"] == []
    music.unadopt(made["id"], "c" * 40)
    songs.follows.tick()
    assert len(listed(songs)["targets"]) == 1


def test_a_follow_is_removed_with_its_targets(songs):
    made = follow_music(songs, group_mbid=GROUP)
    songs.music.flac()
    songs.follows.tick()
    assert songs.browser.delete(f"/api/follows/music/{made['id']}").status_code == 200
    assert songs.browser.get("/api/follows/music").json()["follows"] == []


def kinds(songs):
    """One release of each type, all of the artist's, none known when the follow is made."""
    return {
        kind: songs.music.add(
            f"Daft.Punk.{kind}.FLAC-GRP", group=f"bbbb0000-0000-0000-0000-00000000{n:04}",
            album=kind.title(), type=kind,
        )
        for n, kind in enumerate(("album", "ep", "single", "live", "compilation"), 100)
    }  # fmt: skip


def test_an_artist_follow_takes_albums_only_by_default(songs):
    made = follow_music(songs, artist_mbid=ARTIST)
    assert made["types"] == ["album"]
    found = kinds(songs)
    songs.follows.tick()
    assert [t["release"]["hash"] for t in listed(songs)["targets"]] == [found["album"]]


def test_ep_and_single_are_opt_in_and_so_are_live_and_compilation(songs):
    made = follow_music(songs, artist_mbid=ARTIST, types=["album", "ep"])
    found = kinds(songs)
    songs.follows.tick()
    assert sorted(t["release"]["hash"] for t in listed(songs)["targets"]) == sorted(
        [found["album"], found["ep"]]
    )
    wider = songs.browser.patch(
        f"/api/follows/music/{made['id']}", json={"types": ["album", "single", "live"]}
    )
    assert wider.json()["types"] == ["album", "single", "live"]
    assert sorted(t["release"]["hash"] for t in listed(songs)["targets"]) == sorted(
        [found["album"], found["single"], found["live"]]
    )
    for bad in ([], ["podcast"], "album"):
        refused = songs.browser.patch(f"/api/follows/music/{made['id']}", json={"types": bad})
        assert refused.status_code in (400, 422)


def test_a_followed_album_is_taken_whatever_its_type(songs):
    follow_music(songs, group_mbid=GROUP)
    ep = songs.music.add("Daft.Punk.Discovery.EP.FLAC-GRP", type="ep")
    songs.follows.tick()
    assert [t["release"]["hash"] for t in listed(songs)["targets"]] == [ep]


def test_a_listing_without_a_type_takes_musicbrainzs_and_a_live_album_is_live(songs):
    from torrentlinker.owner_music import type_of

    assert type_of({}, {}) == "album"
    assert type_of({}, {"type": "EP"}) == "ep"
    assert type_of({}, {"type": "Album", "secondary_types": ["Live"]}) == "live"
    assert type_of({"type": "soundtrack"}, {}) == "other"


# -- The albums the Library does not have (#46) ------------------------------------------------


def group(n, title, date, kind="Album", *secondary):
    return {
        "id": f"cccc0000-0000-0000-0000-{n:012}", "title": title, "first-release-date": date,
        "primary-type": kind, "secondary-types": list(secondary),
    }  # fmt: skip


HOMEWORK, HUMAN, TRON, ALIVE, SINGLE, NEXT = (
    group(1, "Homework", "1997-01-20"),
    group(2, "Human After All", "2005-03-14"),
    group(3, "TRON: Legacy", "2010", "Album", "Soundtrack"),
    group(4, "Alive 2007", "2007-11-19", "Album", "Live"),
    group(5, "Around the World", "1997-03-17", "Single"),
    group(6, "Next Year", "2100-01-01"),
)


@pytest.fixture
def discography(songs):
    """The lookup is on, and MusicBrainz lists six releases of Daft Punk."""
    from torrentlinker.musicbrainz import Busy

    songs.music_follows = songs.service.feed_control.follows.music
    songs.music_follows.lookup.save_config(on=True)
    songs.mb.rows, songs.mb.down, songs.mb.reads = (
        [HUMAN, HOMEWORK, TRON, ALIVE, SINGLE, NEXT],
        0,
        0,
    )

    def read(artist):
        songs.mb.reads += 1
        if songs.mb.down:
            raise Busy("MusicBrainz is busy.")
        return songs.mb.rows if artist == ARTIST else []

    songs.mb.discography = read
    return songs


def missing(world, identifier):
    answer = world.browser.get(f"/api/follows/music/{identifier}/missing")
    assert answer.status_code == 200, answer.text
    return answer.json()


def test_the_desktop_app_reads_and_asks_for_missing_albums_too(discography):
    from torrentlinker.feed_workspace import FeedWorkspace

    world = discography
    follow = follow_music(world, artist_mbid=ARTIST)
    world.follows.tick()
    desktop, path = FeedWorkspace(world.service.feed_control), f"follows/music/{follow['id']}"
    found = desktop.request(f"{path}/missing")
    assert found == missing(world, follow["id"])
    group = next(a["group"] for a in found["albums"] if not a["wanted"])
    after = desktop.request(f"{path}/want", {"groups": [group], "on": True}, "POST")
    assert next(a for a in after["albums"] if a["group"] == group)["wanted"]


def test_the_albums_a_followed_artist_made_and_the_library_lacks(discography):
    world = discography
    hold(world, album="Homework")
    follow = follow_music(world, artist_mbid=ARTIST)
    assert follow["missing"] == 0  # not read yet, and nothing waited for it
    world.follows.tick()
    row = listed(world)
    # The three studio albums, one held; the one to come is new: the follow takes it anyway.
    assert row["missing"] == 2 and row["targets"] == []
    found = missing(world, row["id"])
    assert found["owned"] == 1
    assert [(a["year"], a["title"], a["wanted"]) for a in found["albums"]] == [
        ("2005", "Human After All", False),
        ("2010", "TRON: Legacy", False),
        ("2100", "Next Year", True),
    ]
    assert all(a["release"] is None for a in found["albums"])
    # Other types join with the follow's own choice.
    changed = world.browser.patch(
        f"/api/follows/music/{row['id']}", json={"types": ["album", "live"]}
    )
    assert changed.json()["missing"] == 3


def test_an_album_asked_for_is_found_by_its_title_when_the_listing_has_no_group(discography):
    world = discography
    follow = follow_music(world, artist_mbid=ARTIST)
    world.follows.tick()
    old = world.music.add(
        "Daft.Punk.Human.After.All.2005.FLAC-GRP", group="", artist=None,
        album="Human After All", artistKey="",
    )  # fmt: skip
    world.follows.tick()
    assert listed(world)["targets"] == []  # an old album is not new: nobody asked for it
    media = world.service.media
    media.browse.refresh_albums()
    album = next(a for a in missing(world, follow["id"])["albums"] if a["year"] == "2005")
    assert album["release"] == {
        "name": "Daft.Punk.Human.After.All.2005.FLAC-GRP", "size": 400_000_000, "seeders": 20,
        "indexer": "c411", "format": "FLAC",
    }  # fmt: skip
    want = f"/api/follows/music/{follow['id']}/want"
    after = world.browser.post(want, json={"groups": [album["group"], "unknown"], "on": True})
    assert [a["title"] for a in after.json()["albums"] if a["wanted"]] == [
        "Human After All", "Next Year",
    ]  # fmt: skip
    row = listed(world)
    assert [t["release"]["hash"] for t in row["targets"]] == [old] and row["missing"] == 2
    # No longer wanted: the proposal goes.
    world.browser.post(want, json={"groups": [album["group"]], "on": False})
    assert listed(world)["targets"] == [] and listed(world)["missing"] == 3
    # Sent, the album is neither missing nor asked for again.
    world.browser.post(want, json={"groups": [album["group"]], "on": True})
    sent = world.browser.post(
        f"/api/follows/music/{follow['id']}/validate", json={"target": album["group"]}
    )
    assert sent.status_code == 200, sent.text
    album = next(a for a in missing(world, follow["id"])["albums"] if a["year"] == "2005")
    assert album["sent"] and listed(world)["missing"] == 2
    world.follows.tick()
    assert listed(world)["targets"] == []


def test_the_discography_is_read_weekly_and_only_with_the_lookup_on(discography):
    world = discography
    lookup = world.music_follows.lookup
    lookup.save_config(on=False)
    follow = follow_music(world, artist_mbid=ARTIST)
    url = f"/api/follows/music/{follow['id']}"
    world.follows.tick()
    assert world.mb.reads == 0 and world.browser.get(f"{url}/missing").status_code >= 400
    lookup.save_config(on=True)
    world.mb.down = 1
    world.follows.tick()
    refused = world.browser.get(f"{url}/missing")
    assert refused.status_code >= 400 and "busy" in refused.text
    world.mb.down, world.mb.reads = 0, 0
    world.follows.tick()
    world.follows.tick()
    assert world.mb.reads == 1
    world.clock.advance(8 * 86400)
    world.mb.rows = [*world.mb.rows, group(7, "Found Later", "1995")]
    world.follows.tick()
    # An old album MusicBrainz learns of afterwards is shown, and is still not a new one.
    late = missing(world, follow["id"])["albums"][0]
    assert world.mb.reads == 2 and (late["title"], late["wanted"]) == ("Found Later", False)
    assert world.browser.post(f"{url}/want", json={"groups": "all"}).status_code == 422
    # Stopping the follow forgets the list.
    world.browser.delete(url)
    assert world.music_follows.discographies.of(ARTIST) is None


def test_a_follow_that_takes_everything_shows_its_albums_as_followed(discography):
    world = discography
    follow = follow_music(world, artist_mbid=ARTIST, existing=True)
    world.follows.tick()
    assert listed(world)["missing"] == 0
    assert all(a["wanted"] for a in missing(world, follow["id"])["albums"])
