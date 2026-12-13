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
