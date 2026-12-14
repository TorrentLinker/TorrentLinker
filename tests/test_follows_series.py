"""Owner follows of series (#253, #254, #255; ADR-0034), at the web API seam. The Tracker Series
index is seeded by hand, TMDb is a fake, qBittorrent is the fake client and the clock is ours.
Nothing reaches a real Indexer, client or TMDb."""
# ruff: noqa: F811

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from tests.test_follows import DUNE, GB, FakeTmdb, limits, until, world  # noqa: F401
from tests.test_send import release
from torrentlinker.tmdb import TmdbInfo
from torrentlinker.torrent_meta import read_torrent

SHOW = "95396"
TKEY = '["severance", "2022"]'
TVDB = "371980"


class SeriesTmdb(FakeTmdb):
    """TMDb knows Severance, with its season list and its TVDB number."""

    def details(self, tmdb_id, media_type):
        if media_type != "tv":
            return super().details(tmdb_id, media_type)
        if str(tmdb_id) != SHOW:
            raise KeyError(tmdb_id)
        raw = {
            "status": "Returning Series", "poster_path": "/severance1abcd.jpg",
            "seasons": [{"season_number": n} for n in (0, 1, 2)], "episode_run_time": [50],
            "external_ids": {"tvdb_id": int(TVDB)},
        }  # fmt: skip
        return TmdbInfo(SHOW, "tv", "Severance", "Severance", "2022", "Une série.", raw)

    def series_from_tvdb(self, tvdb_id):
        return int(SHOW) if str(tvdb_id) == TVDB else None


class Catalogue:
    """The Tracker Series index of the world, with a real torrent behind each release."""

    def __init__(self, world):
        self.world, self.names = world, {}
        media = world.service.media
        with media.lock, media.db:
            media.db.execute(
                "INSERT OR REPLACE INTO series_title VALUES (?, ?, 0, ?)", (TKEY, SHOW, time.time())
            )
            media.db.execute(
                "INSERT OR REPLACE INTO series_meta (tmdb, title, original_title, year, overview,"
                " genres, status, rating, poster, fetched) VALUES (?, 'Severance', 'Severance',"
                " '2022', 'x', '[\"Drame\"]', 'Returning Series', '12', '', 0)",
                (SHOW,),
            )
            for n in (1, 2):
                media.db.execute(
                    "INSERT OR REPLACE INTO series_season VALUES (?, ?, ?, 4)", (SHOW, n, f"S{n}")
                )
        media._series_stamp("series-sync:default")

    def add(
        self, name, pack, seasons, season=0, episode=0, size=6 * GB, seeders=20, descriptor=None
    ):
        """Make a release: a real torrent the Indexer serves, and its row in the index."""
        data = descriptor if descriptor is not None else release(self.world.tmp, name)
        infohash = read_torrent(data).infohash
        self.world.indexers.files[infohash] = data
        media = self.world.service.media
        with media.lock, media.db:
            media.db.execute(
                "INSERT OR REPLACE INTO series_release (tracker, infohash, name, size, seeders,"
                " category, kind, position, tkey, title, year, pack, seasons, season, episode,"
                " download_url) VALUES ('c411', ?, ?, ?, ?, 5000, 'series', 0, ?, 'Severance',"
                " '2022', ?, ?, ?, ?, ?)",
                (infohash, name, size, seeders, TKEY, pack, json.dumps(seasons), season, episode,
                 f"https://c411.org/file?h={infohash}"),
            )  # fmt: skip
            for n in seasons:  # TMDb lists the seasons the releases name, four episodes each
                media.db.execute(
                    "INSERT OR IGNORE INTO series_season VALUES (?, ?, ?, 4)", (SHOW, n, f"S{n}")
                )
        media._series_changed()
        self.names[name] = infohash
        return infohash

    def season(self, n, quality="1080p", **kw):
        return self.add(f"Severance.S{n:02}.MULTi.{quality}.WEB-DL.H265-GRP", "season", [n], **kw)

    def episode(self, n, e, quality="1080p", **kw):
        name = f"Severance.S{n:02}E{e:02}.MULTi.{quality}.WEB-DL.H265-GRP"
        return self.add(name, "episode", [n], n, e, **{"size": int(1.5 * GB), **kw})


def hold(
    world, season, episodes, name="Severance.S{s:02}E{e:02}.720p.WEB.H264-GRP.mkv",
    folder="Severance",
):  # fmt: skip
    """The Library holds these episodes of a season."""
    media = world.service.media
    folder = world.films / folder
    folder.mkdir(exist_ok=True)
    ids = []
    for e in episodes:
        path = folder / name.format(s=season, e=e)
        path.write_bytes(b"x" * 100)
        item = f"lib-{season}-{e}"
        body = {"kind": "video", "series": "Severance", "season": season, "episode": e,
                "episode_numbers": [e], "year": "2022", "tmdb_id": SHOW}  # fmt: skip
        with media.lock, media.db:
            media.db.execute(
                "INSERT INTO media_items VALUES (?,?,?,?,?,?,?,?)",
                (item, "default", str(path), str(folder), 1 * GB, 0, 0, json.dumps(body)),
            )
        ids.append(item)
    return ids


@pytest.fixture
def shows(world):  # noqa: F811
    world.service.media.tmdb_client = lambda key: SeriesTmdb()
    world.catalogue = Catalogue(world)
    world.follows.libraries = lambda: [{"path": str(world.films), "kind": "series"}]
    return world


def follow_series(world, tmdb=SHOW, **body):
    made = world.browser.post("/api/follows/series", json={"tmdb": tmdb, **body})
    assert made.status_code == 200, made.text
    return made.json()


def listed(world, tmdb=SHOW):
    rows = world.browser.get("/api/follows/series").json()["follows"]
    return next(r for r in rows if r["tmdb"] == tmdb)


def targets(world):
    return {t["target"]: t for t in listed(world)["targets"]}


def test_a_series_follow_holds_its_seasons_and_the_two_flags(shows):
    made = follow_series(shows)
    assert made["title"] == "Severance" and made["tvdb"] == TVDB and made["status"]
    assert made["seasons"] == [1, 2] and made["baseline"] == 2
    assert made["new_seasons"] is True and made["specials"] is False
    assert follow_series(shows)["id"] == made["id"]  # a series is followed once
    assert len(shows.browser.get("/api/follows/series").json()["follows"]) == 1
    only = shows.browser.patch(
        f"/api/follows/series/{made['id']}",
        json={"seasons": [2], "new_seasons": False, "specials": True},
    ).json()
    assert only["seasons"] == [2] and only["new_seasons"] is False and only["specials"] is True
    bad = shows.browser.patch(f"/api/follows/series/{made['id']}", json={"seasons": [0]})
    assert bad.status_code in (400, 422)  # the specials have their own flag


def test_listing_survives_removal_after_reading_the_follow(shows, monkeypatch):
    identifier = follow_series(shows)["id"]
    series = shows.follows.series
    read_rows = series._rows

    def remove_after_snapshot():
        rows = read_rows()
        if rows:
            series.remove(identifier)
        return rows

    monkeypatch.setattr(series, "_rows", remove_after_snapshot)
    snapshot = series.listing()["follows"]
    assert [row["id"] for row in snapshot] == [identifier]
    assert series.listing()["follows"] == []


def test_a_series_known_by_tvdb_only_is_translated_and_an_unknown_one_refused(shows):
    made = follow_series(shows, tmdb="", tvdb=TVDB)
    assert made["tmdb"] == SHOW and made["tvdb"] == TVDB
    refused = shows.browser.post("/api/follows/series", json={"tvdb": "1"})
    assert refused.status_code in (400, 422)


def test_a_film_and_a_series_may_share_a_tmdb_number(shows):
    follow_series(shows)
    assert shows.browser.post("/api/follows", json={"tmdb": DUNE}).status_code == 200
    assert len(shows.browser.get("/api/follows/series").json()["follows"]) == 1


def test_a_followed_airing_series_finds_the_pack_of_a_new_season(shows):
    shows.catalogue.season(1)
    shows.catalogue.season(2)
    hold(shows, 1, [1, 2, 3, 4])
    hold(shows, 2, [1, 2, 3, 4])
    follow_series(shows)
    shows.follows.tick()
    assert targets(shows) == {}  # nothing new: both seasons are in the Library
    pack = shows.catalogue.season(3)
    shows.follows.tick()
    found = targets(shows)["s3"]
    assert found["state"] == "found" and found["kind"] == "season"
    assert found["release"]["hash"] == pack and found["release"]["verified"] is True
    assert shows.client.downloads == []  # Valider has not been pressed


def test_a_new_season_is_sent_when_the_follow_downloads_automatically(shows):
    limits(shows, auto=True)
    follow_series(shows)
    pack = shows.catalogue.season(3)
    shows.follows.tick()
    until(lambda: shows.client.downloads == [pack])
    row = listed(shows)
    assert row["targets"] == [] and [s["hash"] for s in row["sent"]] == [pack]
    assert next(s for s in row["season_states"] if s["season"] == 3)["state"] == "sent"
    shows.follows.tick()
    shows.clock.advance(7 * 3600)
    shows.follows.tick()
    assert shows.client.downloads == [pack]  # never twice


def test_valider_sends_the_pack_of_a_target(shows):
    follow_series(shows)
    pack = shows.catalogue.season(3)
    shows.follows.tick()
    sent = shows.browser.post(
        f"/api/follows/series/{listed(shows)['id']}/validate", json={"target": "s3"}
    )
    assert sent.status_code == 200, sent.text
    until(lambda: shows.client.downloads == [pack])
    assert listed(shows)["targets"] == []


def test_an_unfollowed_season_and_unchosen_specials_are_ignored(shows):
    follow_series(shows, seasons=[2], new_seasons=False)
    shows.catalogue.season(1)
    two = shows.catalogue.season(2)
    shows.catalogue.season(3)
    shows.catalogue.add("Severance.S00.Specials.MULTi.1080p.WEB-GRP", "season", [0])
    shows.follows.tick()
    assert list(targets(shows)) == ["s2"] and targets(shows)["s2"]["release"]["hash"] == two
    shows.browser.patch(
        f"/api/follows/series/{listed(shows)['id']}", json={"specials": True, "new_seasons": True}
    )
    shows.follows.tick()
    assert sorted(targets(shows)) == ["s0", "s2", "s3"]  # specials chosen, season 3 is new


def test_a_season_already_in_the_library_is_not_taken_again(shows):
    follow_series(shows)
    shows.catalogue.season(1)
    two = shows.catalogue.season(2)
    hold(shows, 1, [1])
    shows.follows.tick()
    assert list(targets(shows)) == ["s2"] and targets(shows)["s2"]["release"]["hash"] == two
    states = {s["season"]: s for s in listed(shows)["season_states"]}
    assert states[1]["state"] == "library" and states[1]["held_episodes"] == [1]


def test_an_integrale_covers_the_seasons_the_follow_wants(shows):
    follow_series(shows, seasons=[1, 2], new_seasons=False)
    integrale = shows.catalogue.add(
        "Severance.INTEGRALE.S01-S02.MULTi.1080p.WEB-GRP", "complete", [1, 2]
    )
    shows.follows.tick()
    [found] = listed(shows)["targets"]
    assert found["kind"] == "integrale" and found["release"]["hash"] == integrale
    assert found["release"]["covers"] == [[1, 0], [2, 0]]


def test_the_delay_holds_a_target_until_it_has_passed(shows):
    follow_series(shows, delay=360)
    shows.catalogue.season(3)
    shows.follows.tick()
    assert targets(shows)["s3"]["state"] == "waiting"
    shows.clock.advance(7 * 3600)
    shows.follows.tick()
    assert targets(shows)["s3"]["state"] == "found"


def test_ignorer_never_proposes_a_pack_again(shows):
    made = follow_series(shows)
    shows.catalogue.season(3)
    shows.follows.tick()
    shows.browser.post(f"/api/follows/series/{made['id']}/ignore", json={"target": "s3"})
    shows.follows.tick()
    assert listed(shows)["targets"] == []


def test_a_series_with_no_tmdb_identity_is_never_followed_by_title(shows):
    follow_series(shows)
    media = shows.service.media
    with media.lock, media.db:
        media.db.execute(
            "INSERT INTO series_release (tracker, infohash, name, size, seeders, category, kind,"
            " position, tkey, title, year, pack, seasons, season, episode) VALUES ('c411', ?,"
            " 'Severance.S03.MULTi.1080p', 1, 9, 5000, 'series', 0, '[\"severance\", \"2022\"]',"
            " 'Severance', '2022', 'season', '[3]', 0, 0)",
            ("e" * 40,),
        )
        media.db.execute("DELETE FROM series_title")  # nothing identifies the series now
    media._series_changed()
    shows.follows.tick()
    assert listed(shows)["targets"] == []


def test_the_series_follows_belong_to_the_owner_alone(shows):
    shows.browser.cookies.clear()
    assert shows.browser.get("/api/follows/series").status_code in (401, 403)


# -- Episodes as they air (#254) --------------------------------------------------------------


def test_the_episodes_switch_is_off_by_default_and_each_follow_keeps_its_own(shows):
    assert limits(shows)["episodes"] is False
    assert follow_series(shows)["episodes"] is False
    assert limits(shows, episodes=True)["episodes"] is True
    shows.browser.delete(f"/api/follows/series/{listed(shows)['id']}")
    made = follow_series(shows)
    assert made["episodes"] is True  # a follow made after the default is set starts with it
    off = shows.browser.patch(f"/api/follows/series/{made['id']}", json={"episodes": False}).json()
    assert off["episodes"] is False
    assert shows.browser.get("/api/follows/settings").json()["episodes"] is True


def test_with_the_switch_off_a_single_episode_is_never_taken(shows):
    follow_series(shows)
    shows.catalogue.episode(3, 5)
    shows.follows.tick()
    assert listed(shows)["targets"] == [] and shows.client.downloads == []


def test_with_the_switch_on_an_episode_of_a_followed_series_is_taken_when_it_appears(shows):
    limits(shows, auto=True)
    follow_series(shows, episodes=True)
    shows.follows.tick()
    assert shows.client.downloads == []
    one = shows.catalogue.episode(3, 5)
    shows.follows.tick()
    until(lambda: shows.client.downloads == [one])
    [sent] = listed(shows)["sent"]
    assert sent["kind"] == "episode" and sent["covers"] == [[3, 5]]
    state = next(s for s in listed(shows)["season_states"] if s["season"] == 3)
    assert state["sent_episodes"] == [5]


def test_an_episode_waits_for_review_when_the_follow_does_not_download_automatically(shows):
    follow_series(shows, episodes=True)
    one = shows.catalogue.episode(3, 5)
    shows.follows.tick()
    found = targets(shows)["s3e5"]
    assert found["kind"] == "episode" and found["release"]["hash"] == one
    assert shows.client.downloads == []
    shows.browser.post(
        f"/api/follows/series/{listed(shows)['id']}/validate", json={"target": "s3e5"}
    )
    until(lambda: shows.client.downloads == [one])


def test_an_episode_is_taken_once_and_the_librarys_episodes_are_not_taken_again(shows):
    limits(shows, auto=True)
    follow_series(shows, episodes=True)
    hold(shows, 3, [1, 2])
    shows.catalogue.episode(3, 1)  # the Library holds it
    shows.catalogue.episode(3, 2)
    three = shows.catalogue.episode(3, 3)
    shows.follows.tick()
    until(lambda: shows.client.downloads == [three])
    shows.follows.tick()
    shows.clock.advance(7 * 3600)
    shows.follows.tick()
    assert shows.client.downloads == [three]  # never twice
    four = shows.catalogue.episode(3, 4)
    shows.follows.tick()
    until(lambda: shows.client.downloads == [three, four])
    states = {s["season"]: s for s in listed(shows)["season_states"]}
    assert states[3]["held_episodes"] == [1, 2] and states[3]["sent_episodes"] == [3, 4]


def test_the_best_release_of_an_episode_is_taken(shows):
    follow_series(shows, episodes=True)
    shows.catalogue.episode(3, 5, quality="720p")
    good = shows.catalogue.episode(3, 5, quality="1080p")
    shows.follows.tick()
    assert targets(shows)["s3e5"]["release"]["hash"] == good


def test_episodes_of_an_unfollowed_season_are_ignored(shows):
    follow_series(shows, episodes=True, seasons=[1], new_seasons=False)
    shows.catalogue.episode(2, 1)
    shows.catalogue.episode(0, 1)
    shows.follows.tick()
    assert listed(shows)["targets"] == []


def test_a_pack_is_preferred_to_episodes_while_the_season_is_untouched(shows):
    follow_series(shows, episodes=True)
    shows.catalogue.episode(3, 1)
    pack = shows.catalogue.season(3)
    shows.follows.tick()
    assert list(targets(shows)) == ["s3"] and targets(shows)["s3"]["release"]["hash"] == pack


def test_a_later_pack_of_a_season_taken_as_episodes_waits_for_upgrades(shows):
    limits(shows, auto=True)
    made = follow_series(shows, episodes=True)
    one = shows.catalogue.episode(3, 1)
    shows.follows.tick()
    until(lambda: shows.client.downloads == [one])
    shows.catalogue.season(3)
    shows.follows.tick()
    assert listed(shows)["targets"] == [] and shows.client.downloads == [one]
    held = hold(shows, 3, [1, 2])  # the episodes reached the Library, still at 720p
    assert held
    shows.follows.tick()
    assert listed(shows)["targets"] == [] and shows.client.downloads == [one]  # upgrades are off
    assert made["upgrade"] is False


# -- Upgrade series automatically (#255) ------------------------------------------------------

NEW = "Severance.S01.MULTi.1080p.WEB-DL.H265-GRP"
LOW = "Severance.S{s:02}E{e:02}.720p.WEB.H264-GRP.mkv"
GOOD = "Severance.S01E{e:02}.1080p.WEB-DL.H265-GRP.mkv"
GOOD_T = "Severance.S{s:02}E{e:02}.1080p.WEB-DL.H265-GRP.mkv"


def runs(world):
    return world.app.state.replacements.runs()


def old_torrent(world, folder, episodes, name, **state):
    """A torrent the client holds, whose files are the Library's episodes."""
    from torrentlinker.domain import Torrent

    files = {f"{folder}/{name.format(s=1, e=e)}": 1 * GB for e in episodes}
    infohash = (folder.encode().hex() * 40)[:40]
    torrent = Torrent(infohash, folder, Path("/downloads"), files=files, **state)
    world.client.by_hash[infohash] = torrent
    held = world.service.for_client("default")
    held.observed = [*held.observed, torrent]
    return infohash


def test_the_switch_off_leaves_a_season_below_the_cutoff_alone(shows):
    follow_series(shows)
    hold(shows, 1, [1, 2, 3, 4])
    shows.catalogue.season(1)
    shows.follows.tick()
    assert runs(shows) == [] and shows.client.downloads == []


def test_a_better_pack_replaces_the_episodes_below_the_cutoff(shows):
    follow_series(shows, upgrade=True)
    hold(shows, 1, [1, 2, 3, 4])
    pack = shows.catalogue.season(1)
    shows.follows.tick()
    until(lambda: shows.client.downloads == [pack])
    [run] = runs(shows)
    assert run["film"] == f"series:{SHOW}:1" and run["new_hash"] == pack
    assert run["replace"] is True and run["wait"] is True and run["actor"] == "follow"
    assert len(run["old_paths"]) == 4  # the four 720p files, found by their paths
    row = listed(shows)
    assert row["note"] == "upgraded" and "saison 1" in row["detail"]
    assert row["sent"][0]["upgrade"] is True and row["targets"] == []
    shows.clock.advance(7 * 3600)
    shows.follows.tick()
    assert shows.client.downloads == [pack] and len(runs(shows)) == 1  # once


def test_episodes_at_the_cutoff_are_kept(shows):
    follow_series(shows, upgrade=True, cutoff=20)  # a 720p episode already reaches 20
    hold(shows, 1, [1, 2, 3, 4])
    shows.catalogue.season(1)
    shows.follows.tick()
    assert runs(shows) == [] and shows.client.downloads == []


def test_only_the_torrents_below_the_cutoff_are_replaced(shows):
    follow_series(shows, upgrade=True, cutoff=60)
    hold(shows, 1, [1, 2], folder="Old.Release")
    hold(shows, 1, [3, 4], name=GOOD, folder="Good.Release")
    low = old_torrent(shows, "Old.Release", [1, 2], LOW)
    old_torrent(shows, "Good.Release", [3, 4], GOOD_T)
    shows.catalogue.season(1)
    shows.follows.tick()
    [run] = runs(shows)
    assert run["old_hash"] == low
    assert set(run["old_paths"]) == {
        str(shows.films / "Old.Release" / LOW.format(s=1, e=e)) for e in (1, 2)
    }


def materialized_pack(shows, episodes):
    from tests.torrents import make_torrent

    folder = shows.tmp / "pack-fixture" / NEW
    folder.mkdir(parents=True)
    for episode in episodes:
        (folder / GOOD_T.format(s=1, e=episode)).write_bytes(f"new episode {episode}".encode())
    return shows.catalogue.season(1, descriptor=make_torrent(folder))


def test_the_replaced_release_follows_fin_du_partage(shows):
    import dataclasses

    follow_series(shows, upgrade=True)
    hold(shows, 1, [1, 2, 3, 4], folder="Old.Release")
    old = old_torrent(
        shows, "Old.Release", [1, 2, 3, 4], LOW,
        state="uploading", progress=1.0,
    )  # fmt: skip
    pack = materialized_pack(shows, [1, 2, 3, 4])
    shows.follows.tick()
    until(lambda: shows.client.downloads == [pack])
    (shows.tmp / "pack-fixture" / NEW).rename(shows.films / NEW)
    replacements = shows.app.state.replacements
    shows.client.by_hash[pack] = dataclasses.replace(
        shows.client.by_hash[pack], progress=1.0, state="uploading"
    )
    replacements.tick(shows.client, "default")
    [run] = runs(shows)
    assert run["state"] == "seeding-out" and run["old_hash"] == old
    assert old in replacements.ending("default")  # it keeps seeding until its rule is met
    assert shows.client.torrent(old, with_files=False) is not None


def test_linked_episode_uses_its_live_torrent_and_waits_for_its_share(shows):
    follow_series(shows, upgrade=True)
    hold(shows, 1, [1])
    episode = shows.films / "Severance" / LOW.format(s=1, e=1)
    source = shows.films / "episode-download" / episode.name
    source.parent.mkdir()
    source.hardlink_to(episode)
    sibling = source.parent / "another-episode.mkv"
    sibling.write_bytes(b"keep")
    storage = shows.app.state.file_storage
    storage.pair_names(source, episode)
    old = old_torrent(shows, source.parent.name, [1], LOW, state="uploading")
    shows.service.for_client("default").observed = []  # the previous scan predates the download
    pack = materialized_pack(shows, [1])
    shows.follows.tick()
    until(lambda: shows.client.downloads == [pack])
    (shows.tmp / "pack-fixture" / NEW).rename(shows.films / NEW)
    [run] = runs(shows)
    assert run["old_hash"] == old
    assert set(run["old_paths"]) == {str(source), str(episode)}
    shows.client._set(pack, progress=1.0, state="uploading")
    shows.app.state.replacements.tick(shows.client, "default")
    assert runs(shows)[0]["state"] == "seeding-out"
    assert episode.samefile(source) and old in shows.client.by_hash
    assert sibling.read_bytes() == b"keep"
    # A new claim on the old download during its share also prevents retirement.
    import dataclasses

    cross = dataclasses.replace(shows.client.by_hash[old], hash="e" * 40)
    shows.client.by_hash[cross.hash] = cross
    shows.client._set(old, ratio=2.0)
    shows.app.state.replacements.tick(shows.client, "default")
    assert "Another torrent" in runs(shows)[0]["error"]
    assert old in shows.client.by_hash and episode.samefile(source)
    shows.clock.advance(7 * 3600)
    shows.follows.tick()
    assert shows.client.downloads == [pack] and sibling.read_bytes() == b"keep"


@pytest.mark.parametrize(
    "conflict", ["changed link", "second torrent", "unregistered link", "managed"]
)
def test_a_season_upgrade_blocks_before_sending_when_the_old_episode_is_protected(shows, conflict):
    from dataclasses import replace

    follow_series(shows, upgrade=True)
    hold(shows, 1, [1])
    episode = shows.films / "Severance" / LOW.format(s=1, e=1)
    source = shows.films / "download" / episode.name
    source.parent.mkdir()
    source.hardlink_to(episode)
    storage = shows.app.state.file_storage
    old = old_torrent(shows, source.parent.name, [1], LOW, state="uploading")
    if conflict != "unregistered link":
        storage.pair_names(source, episode)
    if conflict == "changed link":
        source.unlink()
        source.write_bytes(b"someone else's file")
    elif conflict == "second torrent":
        second = replace(shows.client.by_hash[old], hash="f" * 40)
        shows.client.by_hash[second.hash] = second
    elif conflict == "managed":
        storage.owner_of = lambda path: "Managed by Sonarr" if path == episode else ""
    shows.catalogue.season(1)
    shows.follows.tick()
    assert listed(shows)["note"] == "blocked"
    assert not runs(shows) and shows.client.downloads == []
    assert old in shows.client.by_hash and episode.read_bytes() == b"x" * 100


def test_a_season_upgrade_keeps_editions_in_other_tv_libraries(shows):
    selected, other = (shows.films / name for name in ("Kids TV", "Adult TV"))
    selected.mkdir()
    shows.follows.libraries = lambda: [{"path": str(root)} for root in (selected, other)]
    follow_series(shows, upgrade=True, library=str(selected))
    hold(shows, 1, [1], folder=other.name)
    shows.catalogue.season(1)
    shows.follows.tick()
    assert not runs(shows) and shows.client.downloads == []
    assert (other / LOW.format(s=1, e=1)).read_bytes() == b"x" * 100


def test_completed_pack_keeps_old_episode_until_its_file_is_in_the_assigned_tv_library(shows):
    import shutil

    from scripts.release_media import video
    from tests.torrents import make_torrent

    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg is required to generate the two-episode season pack")
    tv, kids = (shows.films / name for name in ("Main TV", "Kids TV"))
    kids.mkdir()
    shows.follows.libraries = lambda: [{"path": str(root)} for root in (tv, kids)]
    follow_series(shows, upgrade=True, library=str(tv))
    hold(shows, 1, [2], folder=tv.name)
    old_library = tv / LOW.format(s=1, e=2)
    old_source = shows.films / "complete-old" / old_library.name
    old_source.parent.mkdir()
    old_source.hardlink_to(old_library)
    storage = shows.app.state.file_storage
    storage.pair_names(old_source, old_library)
    old = old_torrent(shows, old_source.parent.name, [2], LOW, state="uploading")

    origin = shows.tmp / "pack-fixture" / NEW
    for ep in (1, 2):
        video(origin / GOOD_T.format(s=1, e=ep), hue=ep, seconds=1, size="64x64")
    data = make_torrent(origin)
    pack = shows.catalogue.season(1, descriptor=data)
    shows.follows.tick()
    until(lambda: shows.client.downloads == [pack])
    torrent = shows.client.by_hash[pack]
    assert torrent.files == read_torrent(data).files and len(torrent.files) == 2
    for name, size in torrent.files.items():
        remote = origin.parent / name
        local = shows.films / name
        local.parent.mkdir(exist_ok=True)
        shutil.copyfile(remote, local)
        assert local.stat().st_size == size and local.read_bytes() == remote.read_bytes()

    first, second = sorted(shows.films / name for name in torrent.files)
    available = tv / first.name
    available.hardlink_to(first)
    storage.pair_names(first, available)
    # Episode 2 has a library name with matching numbering and identical bytes,
    # but it belongs to a different series in the other TV root.
    decoy = kids / "Another.Series.S01E02.1080p.mkv"
    decoy.hardlink_to(second)
    storage.pair_names(second, decoy)
    assert available.samefile(first) and decoy.samefile(second)
    assert not any(second.samefile(p) for p in tv.iterdir())
    shows.client._set(pack, progress=1.0, state="uploading")
    replacements = shows.app.state.replacements
    replacements.tick(shows.client, "default")
    assert old_library.samefile(old_source) and old in shows.client.by_hash
    shows.client._set(old, ratio=2.0)
    replacements.tick(shows.client, "default")
    assert old in shows.client.by_hash and old_library.exists() and old_source.exists()
    assert old_library.samefile(old_source) and runs(shows)[0]["state"] != "done"


def test_an_upgrade_obeys_the_follows_daily_limits(shows):
    limits(shows, daily_torrents=0)
    follow_series(shows, upgrade=True)
    hold(shows, 1, [1, 2, 3, 4])
    pack = shows.catalogue.season(1)
    shows.follows.tick()
    assert shows.client.downloads == [] and runs(shows) == []
    assert listed(shows)["note"] == "blocked" and "daily download budget" in listed(shows)["detail"]
    limits(shows, daily_torrents=5)
    shows.follows.tick()
    until(lambda: shows.client.downloads == [pack])
    assert len(runs(shows)) == 1


def test_a_season_with_no_pack_good_enough_is_left_alone(shows):
    follow_series(shows, upgrade=True)
    hold(shows, 1, [1, 2, 3, 4])
    shows.catalogue.season(1, quality="720p")  # no better than what the Library holds
    shows.follows.tick()
    assert runs(shows) == [] and shows.client.downloads == []


def test_a_pack_after_episodes_is_taken_when_upgrades_allow_it(shows):
    limits(shows, auto=True)
    follow_series(shows, episodes=True, upgrade=True, seasons=[1])
    one = shows.catalogue.episode(1, 1)
    shows.follows.tick()
    until(lambda: shows.client.downloads == [one])
    hold(shows, 1, [1, 2])  # the episodes reached the Library at 720p
    pack = shows.catalogue.season(1)
    shows.clock.advance(7 * 3600)
    shows.follows.tick()
    until(lambda: shows.client.downloads == [one, pack])
    [run] = runs(shows)
    assert run["film"] == f"series:{SHOW}:1" and run["new_hash"] == pack


# -- Try another release after a failed download (#251) -------------------------------------


def stalled_pack(world, **body):
    """A new season's pack is sent by hand; its download then stalls past the limit."""
    follow_series(world, **body)
    first = world.catalogue.season(3, seeders=30)
    other = world.catalogue.season(3, quality="720p", seeders=10)
    world.follows.tick()
    proposed = targets(world)["s3"]["release"]["hash"]
    sent = world.browser.post(
        f"/api/follows/series/{listed(world)['id']}/validate", json={"target": "s3"}
    )
    assert sent.status_code == 200, sent.text
    until(lambda: world.client.downloads == [proposed])
    world.follows.tick()  # the first look starts the watch
    world.clock.advance(80 * 3600)
    return proposed, ({first, other} - {proposed}).pop()


def test_with_retry_on_a_failed_pack_is_blocked_and_the_next_pack_is_sent(shows):
    limits(shows, auto=False)
    proposed, other = stalled_pack(shows, retry=True)
    shows.follows.tick()
    row = listed(shows)
    assert [s["hash"] for s in row["sent"]] == []
    assert targets(shows)["s3"]["release"]["hash"] == other
    assert (proposed, False) in shows.client.removed
    shows.follows.tick()
    assert targets(shows)["s3"]["release"]["hash"] == other  # the blocked one never returns


def test_with_retry_on_and_auto_on_the_next_pack_is_sent_at_once(shows):
    limits(shows, auto=True)
    follow_series(shows, retry=True)
    shows.catalogue.season(3, seeders=30)
    shows.catalogue.add("Severance.S03.MULTi.1080p.WEB-DL.H265-OTHER", "season", [3], seeders=10)
    shows.follows.tick()
    until(lambda: len(shows.client.downloads) == 1)
    first = shows.client.downloads[0]
    shows.follows.tick()
    shows.clock.advance(80 * 3600)
    shows.follows.tick()
    until(lambda: len(shows.client.downloads) == 2)
    assert shows.client.downloads[1] != first
    assert [s["hash"] for s in listed(shows)["sent"]] == [shows.client.downloads[1]]


def test_with_retry_off_a_failed_pack_waits_for_review_and_nothing_more_is_sent(shows):
    limits(shows, auto=True)
    follow_series(shows, retry=False)
    shows.catalogue.season(3, seeders=30)
    shows.catalogue.add("Severance.S03.MULTi.1080p.WEB-DL.H265-OTHER", "season", [3], seeders=10)
    shows.follows.tick()
    until(lambda: len(shows.client.downloads) == 1)
    first = shows.client.downloads[0]
    shows.follows.tick()
    shows.clock.advance(80 * 3600)
    shows.follows.tick()
    row = listed(shows)
    assert row["note"] == "failed"
    assert [s["hash"] for s in row["sent"]] == [first]
    assert shows.client.downloads == [first] and shows.client.removed == []


def test_an_uncertain_send_of_a_series_release_still_waits_for_review(shows):
    from torrentlinker.send import UncertainSend

    def lost(data, save_path, tags, **kwargs):
        raise UncertainSend("The client may have taken it.")

    shows.client.download = lost
    limits(shows, auto=True)
    follow_series(shows, retry=True)
    pack = shows.catalogue.season(3)
    shows.catalogue.season(3, quality="720p", seeders=5)
    shows.follows.tick()
    until(lambda: [s["hash"] for s in listed(shows)["sent"]] == [pack])
    for _ in range(3):
        shows.clock.advance(100 * 3600)
        shows.follows.tick()
    row = listed(shows)
    assert [s["hash"] for s in row["sent"]] == [pack] and row["note"] != "failed"


def test_a_season_pack_holding_an_exe_is_removed_blocked_and_the_next_pack_is_proposed(shows):
    import dataclasses

    limits(shows, auto=False)
    follow_series(shows, retry=True)
    shows.catalogue.season(3, seeders=30)
    shows.catalogue.season(3, quality="720p", seeders=10)
    shows.follows.tick()
    proposed = targets(shows)["s3"]["release"]["hash"]
    sent = shows.browser.post(
        f"/api/follows/series/{listed(shows)['id']}/validate", json={"target": "s3"}
    )
    assert sent.status_code == 200, sent.text
    until(lambda: shows.client.downloads == [proposed])
    mine = shows.client.by_hash[proposed]
    shows.client.by_hash[proposed] = dataclasses.replace(
        mine, files={**mine.files, "Severance.S03/crack.exe": 10}
    )

    shows.follows.tick()

    assert (proposed, False) in shows.client.removed
    assert targets(shows)["s3"]["release"]["hash"] != proposed
    assert shows.follows.dangerous() == {proposed}
    shows.follows.tick()
    assert targets(shows)["s3"]["release"]["hash"] != proposed


@pytest.mark.parametrize(
    "filename,covered",
    [
        ("Severance.S01/S01E01E02.mkv", True),
        ("Severance/Season 01/01 - Pilot.mkv", True),
        ("Another.Show.S01/Severance.S01E01.mkv", False),
        ("Severance.S01/Another.Show.S01E01.mkv", False),
        ("Severance.S01/Severance.S00E01.mkv", False),
    ],
)
def test_pack_file_must_belong_to_the_followed_series_and_season(filename, covered):
    from torrentlinker.series_replace_links import episode_numbers

    assert bool(episode_numbers(Path(filename), {"severance"}, 1)) is covered


def test_ranger_french_episode_path_keeps_the_series_identity():
    from torrentlinker.series_replace_links import episode_numbers

    assert episode_numbers(
        Path("The Lighthouse Keepers/Saison 01/The Lighthouse Keepers S01E01.mkv"),
        {"the lighthouse keepers"},
        1,
    ) == [1]


def test_multi_episode_file_cannot_retire_from_a_pack_missing_its_second_episode(shows):
    follow_series(shows, upgrade=True)
    name = "Severance.S01E01E02.720p.WEB.H264.mkv"
    hold(shows, 1, [1], name=name)
    # The old inventory only recognized the first episode of the double.
    old = old_torrent(shows, "Severance", [1], name, state="uploading", ratio=2)
    pack = materialized_pack(shows, [1])
    shows.follows.tick()
    if listed(shows)["note"] != "blocked":
        until(lambda: shows.client.downloads == [pack])
        (shows.tmp / "pack-fixture" / NEW).rename(shows.films / NEW)
        shows.client._set(pack, progress=1.0, state="uploading")
        for _ in range(2):
            shows.app.state.replacements.tick(shows.client, "default")
    assert old in shows.client.by_hash and (shows.films / "Severance" / name).is_file()
    assert listed(shows)["note"] == "blocked" or any(r["error"] for r in runs(shows))


def test_season_pack_rechecks_the_persisted_library_and_playback_before_retiring(
    shows, monkeypatch
):
    from torrentlinker.media import identity

    tv = shows.films / "Severance"
    tv.mkdir()
    shows.follows.libraries = lambda: [{"path": str(tv)}]
    follow_series(shows, upgrade=True, library=str(tv))
    items = hold(shows, 1, [1, 2], folder=tv.name)
    old = old_torrent(shows, tv.name, [1, 2], LOW, state="pausedUP", ratio=0)
    pack = materialized_pack(shows, [1, 2])
    shows.follows.tick()
    until(lambda: shows.client.downloads == [pack])
    (shows.tmp / "pack-fixture" / NEW).rename(shows.films / NEW)
    media = shows.service.media
    for i, item in enumerate(items, start=1):
        with media.lock, media.db:
            media.db.execute(
                "INSERT INTO media_progress"
                "(client,item,position,duration,watched,account,viewer,updated)"
                " VALUES('default',?,?,100,0,'owner','',1)",
                (item, i * 10),
            )
    shows.client._set(pack, progress=1.0, state="uploading")
    replacements = shows.app.state.replacements

    def tick():
        return replacements.tick(shows.client, "default")

    tick()
    tick()
    assert old in shows.client.by_hash and runs(shows)[0]["state"] == "seeding-out"
    targets = [tv / GOOD_T.format(s=1, e=n) for n in (1, 2)]
    sources = [shows.films / NEW / p.name for p in targets]
    assert all(src.samefile(link) for src, link in zip(sources, targets, strict=True))
    assert all((tv / LOW.format(s=1, e=i)).is_file() for i in (1, 2))

    # A legitimate on-disk journal from the older worker has original identities only.
    with replacements._db:
        replacements._db.execute("UPDATE replacement SET series_plan='{}', series_links='{}'")
    shows.client._set(old, ratio=2)
    shows.follows.libraries = lambda: []
    tick()
    assert old in shows.client.by_hash and "library" in runs(shows)[0]["error"].lower()
    shows.follows.libraries = lambda: [{"path": str(tv)}]
    targets[1].unlink()
    targets[1].write_bytes(b"other edition")
    tick()
    assert old in shows.client.by_hash and targets[1].read_bytes() == b"other edition"
    targets[1].unlink()
    targets[1].hardlink_to(sources[1])
    from torrentlinker.file_storage import StorageError

    # Simulate an interrupted trash operation after the torrent left the client.
    storage = shows.app.state.file_storage
    original_trash = storage.trash
    with monkeypatch.context() as patch:

        def fail_second(path, *args, **kwargs):
            if path.name == LOW.format(s=1, e=2):
                raise StorageError("temporarily busy")
            return original_trash(path, *args, **kwargs)

        patch.setattr(storage, "trash", fail_second)
        tick()
        assert old not in shows.client.by_hash and runs(shows)[0]["state"] != "done"
        assert not (tv / LOW.format(s=1, e=1)).exists()
    tick()
    assert old not in shows.client.by_hash and runs(shows)[0]["state"] == "done"
    assert all(src.samefile(link) for src, link in zip(sources, targets, strict=True))
    with media.lock:
        progress = dict(
            media.db.execute("SELECT item, position FROM media_progress WHERE client='default'")
        )
    assert progress == {identity(str(target)): i * 10 for i, target in enumerate(targets, 1)}


def test_each_old_episode_torrent_retires_only_after_its_own_file_and_share(shows):
    tv = shows.films / "TV"
    tv.mkdir()
    shows.follows.libraries = lambda: [{"path": str(tv)}]
    follow_series(shows, upgrade=True, library=str(tv))
    hold(shows, 1, [1, 2], folder=tv.name)
    old = []
    for n in (1, 2):
        library = tv / LOW.format(s=1, e=n)
        folder = shows.films / f"download-{n}"
        folder.mkdir()
        source = folder / library.name
        source.hardlink_to(library)
        shows.app.state.file_storage.pair_names(source, library)
        old.append(
            old_torrent(shows, folder.name, [n], LOW, state="uploading", ratio=2 if n == 1 else 0)
        )
    pack = materialized_pack(shows, [1, 2])
    shows.follows.tick()
    until(lambda: shows.client.downloads == [pack])
    original = shows.tmp / "pack-fixture" / NEW
    complete = shows.films / NEW
    complete.mkdir()
    files = [GOOD_T.format(s=1, e=n) for n in (1, 2)]
    (original / files[0]).rename(complete / files[0])
    shows.client._set(pack, progress=1.0, state="uploading")
    replacements = shows.app.state.replacements
    for _ in range(2):
        replacements.tick(shows.client, "default")
    assert old[0] not in shows.client.by_hash and old[1] in shows.client.by_hash
    assert (tv / files[0]).samefile(complete / files[0]) and not (tv / files[1]).exists()
    (original / files[1]).rename(complete / files[1])
    replacements.tick(shows.client, "default")
    replacements.tick(shows.client, "default")
    assert old[1] in shows.client.by_hash and (tv / files[1]).samefile(complete / files[1])
    shows.client._set(old[1], ratio=2)
    replacements.tick(shows.client, "default")
    assert old[1] not in shows.client.by_hash
    assert all(r["state"] == "done" for r in runs(shows))


def test_saved_progress_keeps_a_double_episode_when_the_pack_splits_it(shows):
    follow_series(shows, upgrade=True)
    name = "Severance.S01E01E02.720p.WEB.H264.mkv"
    [item] = hold(shows, 1, [1], name=name)
    media = shows.service.media
    with media.lock, media.db:
        media.db.execute(
            "UPDATE media_items SET body="
            "json_set(body,'$.episode_numbers',json('[1,2]')) WHERE id=?",
            (item,),
        )
        media.db.execute(
            "INSERT INTO media_progress(client,item,position,duration,watched,account,viewer)"
            " VALUES('default',?,17,100,0,'owner','')",
            (item,),
        )
    old = old_torrent(shows, "Severance", [1], name, state="uploading", ratio=2)
    pack = materialized_pack(shows, [1, 2])
    shows.follows.tick()
    until(lambda: shows.client.downloads == [pack])
    (shows.tmp / "pack-fixture" / NEW).rename(shows.films / NEW)
    shows.client._set(pack, progress=1.0, state="uploading")
    for _ in range(2):
        shows.app.state.replacements.tick(shows.client, "default")
    assert old in shows.client.by_hash and (shows.films / "Severance" / name).is_file()
    assert "viewing state" in runs(shows)[0]["error"]
    with media.lock:
        assert (
            media.db.execute(
                "SELECT position FROM media_progress WHERE item=?", (item,)
            ).fetchone()[0]
            == 17
        )


def test_season_one_pack_never_retires_a_torrent_also_seeding_a_special(shows):
    from dataclasses import replace

    follow_series(shows, upgrade=True, specials=False)
    hold(shows, 1, [1])
    special = shows.films / "Severance" / LOW.format(s=0, e=1)
    special.write_bytes(b"keep the special")
    old = old_torrent(shows, "Severance", [1], LOW, state="uploading", ratio=2)
    original = shows.client.by_hash[old]
    shows.client.by_hash[old] = replace(
        original, files={**original.files, "Severance/" + special.name: special.stat().st_size}
    )
    materialized_pack(shows, [1])
    shows.follows.tick()
    assert not runs(shows) and shows.client.downloads == []
    assert old in shows.client.by_hash and special.read_bytes() == b"keep the special"


@pytest.mark.parametrize("retry", [True, False])
def test_unsafe_season_upgrade_keeps_the_old_seed_and_respects_the_retry_switch(shows, retry):
    from tests.torrents import make_torrent

    made = follow_series(shows, upgrade=True, retry=retry)
    hold(shows, 1, [1, 2, 3, 4], folder="Old.Release")
    old = old_torrent(shows, "Old.Release", [1, 2, 3, 4], LOW, state="uploading", progress=1.0)
    folder = shows.tmp / "pack-fixture" / NEW
    folder.mkdir(parents=True)
    (folder / GOOD_T.format(s=1, e=1)).write_text("episode fixture")
    (folder / "details.lnk").write_text("inert fixture")
    bad = shows.catalogue.season(1, descriptor=make_torrent(folder), seeders=40)
    good = shows.catalogue.add(NEW + "2", "season", [1], seeders=5)
    shows.follows.tick()
    until(lambda: bad in shows.follows.dangerous())
    assert bad not in shows.client.downloads
    shows.app.state.replacements.tick(shows.client, "default")
    assert [r["state"] for r in runs(shows) if r["new_hash"] == bad] == ["cancelled"]
    assert old in shows.client.by_hash and not shows.client.removed
    shows.clock.advance(7 * 3600)
    shows.follows.tick()
    if not retry:
        row = listed(shows)
        assert row["note"] == "failed" and NEW in row["detail"] and "details.lnk" in row["detail"]
        assert not shows.client.downloads and len(runs(shows)) == 1
        assert (shows.films / "Old.Release" / LOW.format(s=1, e=1)).read_bytes() == b"x" * 100
        assert old in shows.client.by_hash and not shows.client.removed
        shows.browser.patch(
            f"/api/follows/series/{made['id']}", json={"retry": True}
        ).raise_for_status()
        shows.clock.advance(7 * 3600)
        shows.follows.tick()
    until(lambda: good in shows.client.downloads)
    assert bad not in shows.client.downloads
