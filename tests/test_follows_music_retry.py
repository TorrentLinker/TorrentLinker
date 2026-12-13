"""Try another release after a failed download, for music follows (#267): failed, stalled and
dangerous releases are judged by `Follows.judge`, as for films and series."""
# ruff: noqa: F811

from __future__ import annotations

import dataclasses

from tests.test_follows import HOUR, limits, until, world  # noqa: F401
from tests.test_follows_music import GROUP, follow_music, listed, songs  # noqa: F401


def two_releases(songs):
    first = songs.music.add("Daft.Punk.Discovery.2001.FLAC-AAA", seeders=90)
    second = songs.music.add("Daft.Punk.Discovery.2001.FLAC-BBB", seeders=10)
    return first, second


def sent_by_hand(songs, **body):
    made = follow_music(songs, group_mbid=GROUP, **body)
    first, second = two_releases(songs)
    songs.follows.tick()
    assert [t["release"]["hash"] for t in listed(songs)["targets"]] == [first]
    sent = songs.browser.post(f"/api/follows/music/{made['id']}/validate", json={"target": GROUP})
    assert sent.status_code == 200, sent.text
    until(lambda: songs.client.downloads == [first])
    return first, second


def targets(songs):
    return [t["release"]["hash"] for t in listed(songs)["targets"]]


def fail(songs):
    songs.follows.tick()  # the first look starts the watch
    songs.clock.advance(80 * HOUR)
    songs.follows.tick()


def test_with_the_switch_off_a_failure_waits_for_review(songs):
    first, _ = sent_by_hand(songs)
    fail(songs)
    row = listed(songs)
    assert row["note"] == "failed" and [s["hash"] for s in row["sent"]] == [first]
    assert songs.client.removed == []


def test_a_stalled_release_is_blocked_and_the_next_one_is_proposed(songs):
    first, second = sent_by_hand(songs, retry=True)
    fail(songs)
    row = listed(songs)
    assert row["sent"] == [] and targets(songs) == [second]
    assert songs.client.removed == [(first, False)]  # TorrentLinker added it; the files stay
    for _ in range(3):
        songs.clock.advance(7 * HOUR)
        songs.follows.tick()
        assert targets(songs) == [second]  # the blocked one is never proposed again


def test_a_dangerous_file_beside_the_tracks_blocks_the_release_for_every_follow(songs):
    first, second = sent_by_hand(songs, retry=True)
    mine = songs.client.by_hash[first]
    songs.client.by_hash[first] = dataclasses.replace(
        mine, files={**mine.files, "Discovery/setup.exe": 1_000}
    )
    songs.follows.tick()
    assert targets(songs) == [second] and songs.client.removed == [(first, False)]
    assert songs.follows.dangerous() == {first}


def test_a_complete_download_is_never_judged_again(songs):
    first, _ = sent_by_hand(songs, retry=True)
    mine = songs.client.by_hash[first]
    songs.client.by_hash[first] = dataclasses.replace(mine, progress=1.0, state="uploading")
    songs.follows.tick()
    songs.clock.advance(200 * HOUR)
    songs.follows.tick()
    assert listed(songs)["note"] == "" and songs.client.removed == []
