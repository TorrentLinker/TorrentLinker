"""Upgrade films automatically (#250): a held film below its follow's cutoff is replaced, by
the Replace path, with the better release Better versions suggests."""
# ruff: noqa: F811

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.file_features import FILES_ON
from tests.test_follows import follow, limits, listed, world  # noqa: F401
from torrentlinker.domain import Torrent
from torrentlinker.follows import SEARCH_EVERY
from torrentlinker.media import identity

OLD_NAME = "Dune.Part.Two.2024.720p.WEB.H264-GRP.mkv"
NEW_HASH = "c" * 40
NEW_NAME = "Dune.Part.Two.2024.FRENCH.1080p.WEB.H265-GRP"
FACTS = {"title": "Dune: Part Two", "year": "2024", "runtime": 166, "kind": "movie"}


def hold(world, old_name=OLD_NAME, releases=None):
    """The library holds a 720p file; Better versions suggests a 1080p H.265 web release."""
    world.setup.settings.feature_choices.update(FILES_ON)  # a replacement trashes the old file
    folder = world.films / "Dune"
    folder.mkdir(parents=True)
    path = folder / old_name
    path.write_bytes(b"x" * 100)
    media = world.service.media
    item = identity(str(path))
    body = {"kind": "video", "title": "Dune: Part Two", "year": "2024", "duration": 166 * 60}
    with media.lock, media.db:
        media.db.execute(
            "INSERT INTO media_items VALUES (?,?,?,?,?,?,?,?)",
            (item, "default", str(path), str(folder), 4 * 1024**3, 0, 0, json.dumps(body)),
        )
        media.db.execute(
            "INSERT INTO media_progress"
            " (client, item, position, duration, watched, account, viewer)"
            " VALUES ('default', ?, 600, 9960, 1, 'owner', '')",
            (item,),
        )
    from torrentlinker.media_tracker import film_key

    media._tracker_save(
        "default", "tracker-upgrade", film_key("Dune: Part Two", "2024"),
        {
            "at": 1, "title": "Dune: Part Two", "year": "2024", "facts": FACTS,
            "releases": releases
            or [{"hash": NEW_HASH, "name": NEW_NAME, "size": 5 * 1024**3,
                 "seeders": 9, "category": 2000}],
            "files": [{"name": old_name, "size": 4 * 1024**3}], "library_id": item,
        },
    )  # fmt: skip
    world.follows._library.clear()
    return item


def scores(world):
    media, setup = world.service.media, world.setup
    prefs = setup.settings.release_score
    old = media._score(prefs, OLD_NAME, 4 * 1024**3, FACTS)["score"]
    new = media._score(prefs, NEW_NAME, 5 * 1024**3, FACTS)["score"]
    assert new >= old + 5, (old, new)
    return old, new


def runs(world):
    return world.app.state.replacements.runs()


def test_the_switch_and_the_cutoff_have_a_header_default_and_a_follow_override(world):
    assert limits(world)["upgrade"] is False and limits(world)["upgrade_cutoff"] == 90
    assert follow(world)["upgrade"] is False and listed(world)["cutoff"] == 90
    limits(world, upgrade=True, upgrade_cutoff=80)
    row = listed(world)
    changed = world.browser.patch(
        f"/api/follows/{row['id']}", json={"upgrade": False, "cutoff": 70}
    )
    assert changed.json()["upgrade"] is False and changed.json()["cutoff"] == 70
    bad = world.browser.patch(f"/api/follows/{row['id']}", json={"cutoff": 101})
    assert bad.status_code == 422 or bad.status_code == 400


def test_a_follow_made_after_the_default_is_set_starts_with_it(world):
    limits(world, upgrade=True, upgrade_cutoff=75)
    made = follow(world)
    assert made["upgrade"] is True and made["cutoff"] == 75


def test_with_the_switch_off_better_versions_waits_for_the_owner(world):
    hold(world)
    follow(world)
    world.follows.tick()
    assert runs(world) == [] and listed(world)["note"] != "upgraded"


def test_with_the_switch_on_a_release_above_the_cutoff_replaces_the_film(world):
    hold(world)
    old, new = scores(world)
    follow(world, upgrade=True, cutoff=int(old) + 1)
    world.follows.tick()
    [run] = runs(world)
    assert run["new_hash"] == NEW_HASH and run["replace"] is True and run["wait"] is False
    assert run["actor"] == "follow" and run["state"] == "downloading"
    row = listed(world)
    assert row["note"] == "upgraded" and NEW_NAME in row["detail"]


def linked_film(world):
    item = hold(world)
    library_file = world.films / "Dune" / OLD_NAME
    source = world.films / "complete" / "release" / "original.mkv"
    source.parent.mkdir(parents=True)
    source.hardlink_to(library_file)
    storage = world.app.state.file_storage
    storage.pair_names(source, library_file)
    storage.pair_names(source.parent, library_file.parent)
    old = Torrent(
        "b" * 40,
        "release",
        Path("/downloads/complete"),
        files={"release/original.mkv": 100},
        state="uploading",
    )
    world.client.by_hash[old.hash] = old
    return item, source, library_file, old


@pytest.mark.parametrize("with_alternative", [False, True])
def test_upgrading_skips_the_current_torrent_even_after_a_library_rename(world, with_alternative):
    from torrentlinker.download_queue import entries
    from torrentlinker.media_tracker import film_key

    _, source, library_file, old = linked_film(world)
    media = world.service.media
    key = film_key("Dune: Part Two", "2024")
    entry = media._tracker_cache("default", "tracker-upgrade")[key]
    [alternate] = entry["releases"]
    # A renamed library file scores below its own tracker release. That release
    # wins the tie on seeders, even if the client's observed snapshot is stale.
    world.service.for_client("default").observed = []
    incumbent = {**alternate, "hash": old.hash.upper(), "seeders": 50}
    entry["releases"] = [incumbent, alternate] if with_alternative else [incumbent]
    media._tracker_save("default", "tracker-upgrade", key, entry)
    follow(world, upgrade=True, cutoff=100)
    world.follows.tick()
    assert [r["new_hash"] for r in runs(world)] == ([NEW_HASH] if with_alternative else [])
    assert all(r.candidate.infohash.lower() != old.hash for r in entries(world.setup.store))
    assert source.samefile(library_file) and old.hash in world.client.by_hash


def test_upgrading_a_linked_film_waits_for_its_seed_and_trashes_only_the_old_files(world):
    item, source, library_file, old = linked_film(world)
    sibling = library_file.parent / "another-edition.mkv"
    sibling.write_bytes(b"keep")
    preview = world.browser.get(f"/api/media/tracker/{NEW_HASH}/replace")
    assert preview.status_code == 200 and preview.json()["old"]["hash"] == old.hash
    assert preview.json()["old"]["seeding"] and preview.json()["available"]
    follow(world, upgrade=True, cutoff=100)
    world.follows.tick()
    [run] = runs(world)
    assert run["wait"] and run["old_hash"] == old.hash
    assert run["old_items"] == [item]
    replacements = world.app.state.replacements
    world.client.by_hash[NEW_HASH] = Torrent(
        NEW_HASH, NEW_NAME, Path("/downloads"), state="uploading"
    )
    replacements.tick(world.client, "default")
    assert runs(world)[0]["state"] == "seeding-out"
    assert source.samefile(library_file)
    assert old.hash in world.client.by_hash
    world.client._set(old.hash, ratio=2.0)
    replacements.tick(world.client, "default")
    assert runs(world)[0]["state"] == "done"
    assert not library_file.exists() and not source.exists()
    assert sibling.read_bytes() == b"keep"
    assert world.client.removed == [(old.hash, False)]


@pytest.mark.parametrize("reason", ["two torrents", "no torrent", "changed source", "managed file"])
def test_a_linked_upgrade_only_sends_after_confirming_ownership(world, reason):
    _, source, library_file, old = linked_film(world)
    if reason == "two torrents":
        from dataclasses import replace

        other = replace(old, hash="e" * 40)
        world.client.by_hash[other.hash] = other
    elif reason == "no torrent":
        del world.client.by_hash[old.hash]
    elif reason == "changed source":
        source.unlink()
        source.write_bytes(b"new")
    else:
        world.app.state.file_storage.owner_of = lambda path: (
            "Managed by Radarr" if path == library_file else ""
        )
    follow(world, upgrade=True, cutoff=100)
    world.follows.tick()
    assert listed(world)["note"] == "blocked"
    assert not runs(world) and NEW_HASH not in world.client.by_hash
    assert library_file.exists() and source.exists()


def test_a_second_torrent_sharing_only_a_sidecar_blocks_linked_release_cleanup(world):
    _, source, _, old = linked_film(world)
    sidecar = source.parent / "notes.nfo"
    sidecar.write_bytes(b"notes")
    client_sidecar = old.save_path / "release" / sidecar.name
    world.client._set(old.hash, files={**old.files, "release/notes.nfo": 5})
    other = Torrent(
        "e" * 40,
        sidecar.name,
        client_sidecar.parent,
        files={sidecar.name: 5},
        content_path=client_sidecar,
        state="uploading",
    )
    world.client.by_hash[other.hash] = other
    follow(world, upgrade=True, cutoff=100)
    world.follows.tick()
    assert listed(world)["note"] == "blocked"
    assert not runs(world) and sidecar.is_file()


def test_a_film_already_at_its_cutoff_is_not_replaced(world):
    hold(world)
    old, _ = scores(world)
    follow(world, upgrade=True, cutoff=int(old))
    world.follows.tick()
    assert runs(world) == []


def test_the_film_is_looked_at_once_per_search_interval_and_never_twice_at_once(world):
    hold(world)
    old, _ = scores(world)
    follow(world, upgrade=True, cutoff=int(old) + 1)
    world.follows.tick()
    world.clock.advance(1)
    world.follows.tick()
    world.clock.advance(SEARCH_EVERY)
    world.follows.tick()  # the first replacement is still downloading
    assert len(runs(world)) == 1


def test_watch_state_progress_and_playlists_follow_the_new_file(world):
    item = hold(world)
    media = world.service.media
    with media.lock, media.db:
        media.db.execute(
            "INSERT INTO media_playlists (id, client, name, items) VALUES ('p','default','Soir',?)",
            (json.dumps(["x", item]),),
        )
    old, _ = scores(world)
    follow(world, upgrade=True, cutoff=int(old) + 1)
    world.follows.tick()
    [run] = runs(world)
    assert run["old_items"] == [item]  # Replace's path records the film's items
    from torrentlinker.media_replace import follow_replacement

    new_file = world.films / "Dune" / (NEW_NAME + ".mkv")
    follow_replacement(media, "default", run["old_items"], [new_file])
    new = identity(str(new_file.absolute()))
    rows = media.db.execute("SELECT item, position, watched FROM media_progress").fetchall()
    assert [tuple(r) for r in rows] == [(new, 600, 1)]
    items = media.db.execute("SELECT items FROM media_playlists").fetchone()[0]
    assert json.loads(items) == ["x", new]


def test_the_daily_limits_hold_an_upgrade_until_they_are_raised(world):
    hold(world)
    old, _ = scores(world)
    follow(world, upgrade=True, cutoff=int(old) + 1)
    limits(world, daily_torrents=0)
    world.follows.tick()
    row = listed(world)
    assert row["note"] == "blocked" and "daily download budget" in row["detail"]
    assert runs(world) == []
    limits(world, daily_torrents=5)
    world.follows.tick()  # tried again at once, not after SEARCH_EVERY
    assert [r["new_hash"] for r in runs(world)] == [NEW_HASH]
    assert listed(world)["note"] == "upgraded"


def test_the_disk_reserve_blocks_an_upgrade(world):
    hold(world)
    old, _ = scores(world)
    follow(world, upgrade=True, cutoff=int(old) + 1)
    limits(world, reserve_gb=10**9)
    world.follows.tick()
    row = listed(world)
    assert row["note"] == "blocked" and runs(world) == []
    limits(world, reserve_gb=0)
    world.follows.tick()
    assert len(runs(world)) == 1


UHD_HASH = "d" * 40
UHD_NAME = "Dune.Part.Two.2024.FRENCH.2160p.WEB.H265-GRP"
FHD_OLD = "Dune.Part.Two.2024.1080p.WEB.H264-GRP.mkv"
GB = 1024**3


def release(hash_, name, size=5 * GB):
    return {"hash": hash_, "name": name, "size": size, "seeders": 9, "category": 2000}


def test_a_720p_film_with_target_1080p_goes_to_the_1080p_release_not_the_2160p(world):
    world.setup.settings.release_score = {**world.setup.settings.release_score, "trust_names": True}
    hold(world, releases=[release(UHD_HASH, UHD_NAME, 12 * GB), release(NEW_HASH, NEW_NAME)])
    follow(world, upgrade=True, cutoff=0, upgrade_to="1080p", rules={"excluded": {"audio": ["xx"]}})
    world.follows.tick()
    [run] = runs(world)
    assert run["new_hash"] == NEW_HASH


def test_a_release_failing_the_rules_never_replaces_the_film(world):
    world.setup.settings.release_score = {**world.setup.settings.release_score, "trust_names": True}
    hold(world)
    follow(
        world, upgrade=True, cutoff=99, upgrade_to="1080p", rules={"required": {"codec": ["H264"]}}
    )
    world.follows.tick()
    assert runs(world) == []  # the only release is H.265


def test_a_1080p_film_with_target_1080p_is_never_upgraded_whatever_its_score(world):
    hold(world, old_name=FHD_OLD, releases=[release(NEW_HASH, NEW_NAME, 9 * GB)])
    follow(world, upgrade=True, cutoff=100, upgrade_to="1080p")
    world.follows.tick()
    assert runs(world) == []


def test_a_follow_without_a_target_keeps_the_numeric_cutoff(world):
    hold(world, releases=[release(NEW_HASH, NEW_NAME), release(UHD_HASH, UHD_NAME, 12 * GB)])
    old, _ = scores(world)
    follow(world, upgrade=True, cutoff=int(old) + 1)
    world.follows.tick()
    assert len(runs(world)) == 1  # no target: the best score decides, a 2160p is allowed
