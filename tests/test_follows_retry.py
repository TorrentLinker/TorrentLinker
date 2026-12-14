"""Try another release after a failed download (#251)."""
# ruff: noqa: F811

from __future__ import annotations

import dataclasses

import pytest

from tests.test_follows import (
    DUNE,
    FIT,
    HOUR,
    NAME,
    a_fresher,
    follow,
    item,
    limits,
    listed,
    settle,
    until,
    world,  # noqa: F401
)
from torrentlinker.send import UncertainSend

OTHER = "b" * 40


def two_releases(world):
    a_fresher(
        world,
        item(FIT, world.hash, world.indexers.url(), tmdb=DUNE, size=5 * 1024**3),
        item(NAME, OTHER, world.indexers.url(), tmdb=DUNE),
    )


def sent_by_hand(world, **body):
    made = follow(world, **body)
    two_releases(world)
    world.follows.tick()
    assert listed(world)["found"]["hash"] == world.hash
    sent = world.browser.post(f"/api/follows/{made['id']}/validate")
    settle(world, sent.json()["job"])
    return made["id"]


def fail(world):
    """The sent release stalls past the limit: a clean failure."""
    world.follows.tick()  # the first look starts the watch
    world.clock.advance(80 * HOUR)


def test_the_switch_is_off_by_default_with_a_header_default_and_a_follow_override(world):
    assert limits(world)["retry"] is False
    assert follow(world)["retry"] is False
    limits(world, retry=True)
    row = listed(world)
    on = world.browser.patch(f"/api/follows/{row['id']}", json={"retry": True}).json()
    assert on["retry"] is True
    off = world.browser.patch(f"/api/follows/{row['id']}", json={"retry": False}).json()
    assert off["retry"] is False
    assert world.browser.get("/api/follows/settings").json()["retry"] is True


def test_with_the_switch_off_a_failure_waits_for_review(world):
    sent_by_hand(world)
    fail(world)
    world.follows.tick()
    row = listed(world)
    assert row["state"] == "sent" and row["sent"]["hash"] == world.hash
    assert row["note"] == "failed" and world.client.removed == []


def test_a_failed_verification_blocks_the_release_and_the_next_one_is_proposed(world):
    sent_by_hand(world, retry=True)
    fail(world)
    world.follows.tick()
    row = listed(world)
    assert row["state"] == "found" and row["sent"] is None
    assert row["found"]["hash"] == OTHER
    assert world.client.removed == [(world.hash, False)]  # TorrentLinker added it; files stay


def test_a_blocked_release_is_never_proposed_again(world):
    sent_by_hand(world, retry=True)
    fail(world)
    world.follows.tick()
    for _ in range(3):
        world.clock.advance(7 * HOUR)
        world.follows.tick()
        assert listed(world)["found"]["hash"] == OTHER
    two_releases(world)
    world.follows.refresh(listed(world)["id"], live=True, force=True)
    assert listed(world)["found"]["hash"] == OTHER


def test_a_torrent_not_added_by_torrentlinker_stays_in_the_client(world):
    sent_by_hand(world, retry=True)
    mine = world.client.by_hash[world.hash]
    world.client.by_hash[world.hash] = dataclasses.replace(mine, tags=frozenset())
    fail(world)
    world.follows.tick()
    assert listed(world)["found"]["hash"] == OTHER
    assert world.client.removed == []


def test_a_download_stalled_past_the_limit_fails(world):
    sent_by_hand(world, retry=True)
    world.follows.tick()  # the first look starts the watch
    assert listed(world)["state"] == "sent"
    world.clock.advance(10 * HOUR)
    world.follows.tick()
    assert listed(world)["state"] == "sent"
    world.clock.advance(80 * HOUR)
    world.follows.tick()
    assert listed(world)["found"]["hash"] == OTHER


@pytest.mark.parametrize("retry", [True, False])
def test_an_uncertain_send_is_never_retried_with_the_switch_on_or_off(world, retry):
    def lost(data, save_path, tags, **kwargs):
        raise UncertainSend("The client may have taken it.")

    world.client.download = lost
    follow(world, auto=True, retry=retry)
    a_fresher(world, item(FIT, world.hash, world.indexers.url(), tmdb=DUNE, size=5 * 1024**3))
    world.follows.tick()
    until(lambda: (listed(world)["sent"] or {}).get("queue_status") == "uncertain")
    for _ in range(3):
        world.clock.advance(100 * HOUR)
        world.follows.tick()
    found = listed(world)
    assert found["state"] == "sent" and found["sent"]["hash"] == world.hash


@pytest.mark.parametrize("state", ["error", "missingFiles"])
def test_a_disk_error_in_the_client_never_rejects_the_release(world, state):
    sent_by_hand(world, retry=True)
    mine = world.client.by_hash[world.hash]
    world.client.by_hash[world.hash] = dataclasses.replace(mine, state=state)
    for _ in range(3):
        world.clock.advance(100 * HOUR)
        world.follows.tick()
    row = listed(world)
    assert row["state"] == "sent" and row["note"] != "failed" and world.client.removed == []


def test_a_completed_download_is_never_judged_again(world):
    sent_by_hand(world, retry=True)
    mine = world.client.by_hash[world.hash]
    world.client.by_hash[world.hash] = dataclasses.replace(mine, progress=1.0)
    world.follows.tick()
    world.client.by_hash[world.hash] = dataclasses.replace(mine, progress=0.5)
    world.follows.tick()
    world.clock.advance(100 * HOUR)
    world.follows.tick()
    assert listed(world)["state"] == "sent" and world.client.removed == []


# -- Stalled downloads and dangerous files (#262) --------------------------------------------


def add_file(world, name="Dune/Dune.2021.exe"):
    mine = world.client.by_hash[world.hash]
    world.client.by_hash[world.hash] = dataclasses.replace(mine, files={**mine.files, name: 1_000})


def test_the_stall_limit_is_a_setting_and_a_shorter_one_fails_the_download_sooner(world):
    assert limits(world)["stall_hours"] == 72
    limits(world, stall_hours=5)
    assert world.browser.get("/api/follows/settings").json()["stall_hours"] == 5
    sent_by_hand(world, retry=True)
    world.follows.tick()
    world.clock.advance(4 * HOUR)
    world.follows.tick()
    assert listed(world)["state"] == "sent"
    world.clock.advance(2 * HOUR)
    world.follows.tick()
    assert listed(world)["found"]["hash"] == OTHER


def test_a_stall_limit_out_of_range_is_refused(world):
    for bad in (0, 721, "x", True):
        reply = world.browser.put("/api/follows/settings", json={"stall_hours": bad})
        assert reply.status_code == 400, bad


def test_a_release_with_an_exe_beside_its_video_is_removed_blocked_and_the_next_is_queued(world):
    sent_by_hand(world, retry=True)
    add_file(world)

    world.follows.tick()

    row = listed(world)
    assert row["state"] == "found" and row["sent"] is None and row["found"]["hash"] == OTHER
    assert world.client.removed == [(world.hash, False)]  # without its data
    assert world.follows.dangerous() == {world.hash}
    for _ in range(3):
        world.clock.advance(7 * HOUR)
        world.follows.tick()
        assert listed(world)["found"]["hash"] == OTHER
    two_releases(world)
    world.follows.refresh(listed(world)["id"], live=True, force=True)
    assert listed(world)["found"]["hash"] == OTHER


def test_every_dangerous_suffix_counts_and_a_plain_release_does_not():
    from torrentlinker.follows import dangerous_file

    for suffix in "exe lnk scr bat cmd com pif msi vbs js".split():
        assert (
            dangerous_file(["A/A.mkv", f"A/readme.{suffix.upper()}"])
            == f"A/readme.{suffix.upper()}"
        )
    assert dangerous_file(["A/A.mkv", "A/A.srt", "A/A.nfo", "A/jsx.txt"]) == ""


def test_with_the_switch_off_a_dangerous_release_waits_for_the_owner(world):
    sent_by_hand(world)
    add_file(world)
    world.follows.tick()
    row = listed(world)
    assert row["state"] == "sent" and row["note"] == "failed"
    assert "Dangerous file" in row["detail"] and world.client.removed == []
    assert world.follows.dangerous() == set()  # nothing is blocked without the switch


@pytest.mark.parametrize(("suffix", "retry"), [("EXE", True), ("lnk", True), ("lnk", False)])
def test_follow_refuses_the_descriptor_before_client_add_and_finds_another_release(
    world, suffix, retry
):
    from tests.test_web_jobs import finished
    from tests.torrents import make_torrent
    from torrentlinker.torrent_meta import read_torrent

    folder = world.tmp / "descriptor"
    folder.mkdir()
    (folder / "film.mkv").write_text("video fixture")
    (folder / f"notes.{suffix}").write_text("inert fixture")
    data = make_torrent(folder)
    bad = read_torrent(data).infohash
    world.indexers.files[bad] = data
    made = follow(world, retry=retry)
    a_fresher(
        world,
        item(FIT, bad, f"https://nebula.example/file?h={bad}", tmdb=DUNE, size=5 * 1024**3),
        item(NAME, world.hash, world.indexers.url(), tmdb=DUNE),
    )
    world.follows.tick()
    assert listed(world)["found"]["hash"] == bad
    response = world.browser.post(f"/api/follows/{made['id']}/validate")
    response.raise_for_status()

    job = finished(world.browser, response.json()["job"])
    assert job["result"]["rows"][0]["outcome"] == "refused"
    assert bad not in world.client.downloads and bad in world.follows.dangerous()
    world.follows.tick()
    row = listed(world)
    if retry:
        assert row["found"]["hash"] == world.hash
    else:
        assert row["sent"]["hash"] == bad and row["note"] == "failed"
        assert f"notes.{suffix}" in row["detail"]
        assert row["found"] is None and world.client.downloads == []
        assert (world.films / "existing.epub").read_bytes() == b"book"
    assert bad in world.follows.dangerous()


@pytest.mark.parametrize("with_shortcut", [False, True])
def test_a_legacy_send_under_the_follow_grant_screens_the_bytes_before_client_add(
    world, with_shortcut
):
    from tests.torrents import make_torrent
    from torrentlinker.download_queue import enqueue, entries
    from torrentlinker.indexer import Candidate
    from torrentlinker.torrent_meta import read_torrent

    owner = follow(world)
    folder = world.tmp / "legacy"
    folder.mkdir()
    (folder / "film.mkv").write_text("film fixture")
    if with_shortcut:
        (folder / "notes.lnk").write_text("inert fixture")
    data = make_torrent(folder)
    meta = read_torrent(data)
    world.indexers.files[meta.infohash] = data
    source = world.setup.indexer_for("nebula")
    candidate = Candidate(
        NAME,
        sum(meta.files.values()),
        f"https://nebula.example/file?h={meta.infohash}",
        1,
        meta.infohash,
        tracker="nebula",
    )
    enqueue(world.setup.store, source, candidate, world.films)
    [queued] = entries(world.setup.store)
    assert (
        not queued.origin and not candidate.categories
    )  # only the persisted grant identifies this send
    world.follows._send(owner["id"], "default", meta.infohash, queued.key)
    until(
        lambda: (
            world.client.downloads or any(e.status == "refused" for e in entries(world.setup.store))
        )
    )
    if with_shortcut:
        assert not world.client.downloads
        [entry] = entries(world.setup.store)
        assert not entry.origin and "notes.lnk" in entry.reason
        assert meta.infohash in world.follows.dangerous()
    else:
        assert world.client.downloads == [meta.infohash]
