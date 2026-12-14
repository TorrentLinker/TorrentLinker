"""L12: a seeded film moved to another disk moves through the client, never copied by the app.

Needs the release sandbox and a second mounted filesystem, named by TL_REL_DISK2, for example a
loop-mounted ext4 image. That disk is bind-mounted into this case's Transmission (/downloads/Disk2)
and TorrentLinker (/data/Disk2) only. Without TL_REL_DISK2 the test is skipped.
"""

from __future__ import annotations

import base64
import json
import os
import shutil
from pathlib import Path

import pytest

from tests.release_files_case import BOARD, files_case  # noqa: F401
from tests.test_release_file_guards_live import TASKS, internal, stamp
from tests.test_release_indexers_live import record
from tests.test_release_live import ENV, LIVE, sandbox, torrents, until

DISK2 = os.environ.get("TL_REL_DISK2", "")
pytestmark = pytest.mark.skipif(
    not (LIVE and DISK2), reason="needs the release sandbox and a second disk (TL_REL_DISK2)"
)


def finish_task(owner, body):
    """Run one file task to its end; a failed one is reported whole."""
    submitted = owner.post(TASKS, body)

    def done():
        [row] = [r for r in owner.get(TASKS)["tasks"] if r["id"] == submitted["id"]]
        if row["state"] in {"failed", "cancelled"}:
            raise AssertionError(json.dumps(row, indent=1))
        return row if row["state"] == "done" else None

    return until(done, "Explorer operation did not finish")


def seed_large(case, name, megabytes):
    """A seeding release big enough that the client's recheck lasts long enough to be seen.

    A check of a few hundred kilobytes starts and ends between two polls, and TorrentLinker
    then cannot confirm it on Transmission (no .torrent export for a local check): that
    separate limit is not what this scenario measures."""
    file = case.case / "data/complete" / name / (name + ".mkv")
    file.parent.mkdir(parents=True)
    with file.open("wb") as out:
        for _ in range(megabytes):
            out.write(os.urandom(1 << 20))
    blob, infohash = sandbox.release_media.make_torrent(file.parent, case.announce, private=True)
    reply = sandbox.rpc(
        case.native,
        "torrent-add",
        metainfo=base64.b64encode(blob).decode(),
        **{"download-dir": "/downloads/complete", "paused": False},
    )
    assert reply["arguments"]["torrent-added"]["hashString"] == infohash

    def seeding():
        [row] = [
            r
            for r in torrents(case.native, "status", "percentDone", "totalSize")
            if r["hashString"] == infohash
        ]
        return (
            row["status"] == 6
            and row["percentDone"] == 1
            and row["totalSize"] == file.stat().st_size
        )

    until(seeding, f"Transmission did not verify {name}")
    return infohash, file


@pytest.fixture
def two_disks(monkeypatch, request):
    disk = Path(DISK2).resolve()
    assert os.path.ismount(disk), f"{disk} is not a mounted filesystem"
    assert disk.stat().st_dev != Path(ENV["TL_REL_DATA"]).resolve().stat().st_dev
    original = sandbox.command

    def command(kind, base, **options):
        built = original(kind, base, **options)
        target = {"transmission": "/downloads/Disk2", "tl": "/data/Disk2"}.get(kind)
        if target:
            built[-1:-1] = ["-v", f"{disk}:{target}"]  # before the image name
        return built

    monkeypatch.setattr(sandbox, "command", command)
    return request.getfixturevalue("files_case"), disk


def test_a_seed_moved_to_another_disk_moves_through_the_client(two_disks):
    case, disk = two_disks
    owner, data = case.owner, case.case / "data"
    name = "L12.Cross.Disk.2024"
    infohash, file = seed_large(case, name, 300)
    before = stamp(file)
    folder = disk / case.case.name / "Movies"
    folder.mkdir(parents=True)
    local = f"/data/Disk2/{case.case.name}/Movies"
    remote = f"/downloads/Disk2/{case.case.name}/Movies"
    owner.post(
        "/api/setup/folder",
        {"purpose": "library", "local": local, "client_path": remote, "kind": "movie", "depth": 2},
    )
    owner.post(BOARD + "/role", {"path": local, "role": "lib", "kind": "films"})

    task = finish_task(
        owner, {"kind": "move", "items": [{"from": internal(data, file.parent), "to": local}]}
    )
    [item] = task["items"]
    moved = folder / name / file.name
    after = stamp(moved)
    # The client moved the seed: same bytes on the other disk, nothing left behind.
    assert after["sha256"] == before["sha256"] and after["bytes"] == before["bytes"]
    assert after["device"] != before["device"] and not file.parent.exists()
    # Moved by Transmission and verified there, not copied by TorrentLinker and re-pointed.
    assert item["verified"] and "revérifié" in item["note"], item
    trashed = [
        entry
        for disk_row in owner.get("/api/files/trash")["disks"]
        for entry in disk_row["items"]
        if entry["from"] == internal(data, file.parent)
    ]
    assert trashed == []
    [row] = [
        r
        for r in torrents(case.native, "downloadDir", "status", "percentDone", "leftUntilDone")
        if r["hashString"] == infohash
    ]
    assert row["downloadDir"] == remote and row["percentDone"] == 1 and row["leftUntilDone"] == 0
    assert row["status"] in (5, 6)  # queued to seed, or seeding
    record(
        case.proof,
        "cross-disk-move",
        {"before": before, "after": after, "client": row, "note": item["note"]},
    )
    shutil.rmtree(folder / name)  # the second disk is small; the proof above keeps the stamps
