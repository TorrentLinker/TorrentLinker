"""L12: Radarr's real root guards the file explorer and individual Library replacements."""

from __future__ import annotations

import base64
from pathlib import Path

import pytest

from tests.release_evidence import release_screen
from tests.release_files_case import files_case  # noqa: F401
from tests.test_release_indexers_live import record
from tests.test_release_live import ENV, LIVE, digest, sandbox, torrents, until

pytestmark = pytest.mark.skipif(not LIVE, reason="requires the isolated release sandbox")

TASKS = "/api/files/tasks"
REPLACE = "/api/media/replacements"


def stamp(file):
    stat = file.stat()
    return {
        "device": stat.st_dev,
        "inode": stat.st_ino,
        "bytes": stat.st_size,
        "sha256": digest(file),
    }


def internal(data, path):
    return str(Path("/data") / path.relative_to(data))


def denied(owner, route, body):
    response = owner.call("POST", route, json=body)
    assert response.status_code == 409, (response.status_code, response.text)
    reason = response.json()["detail"]
    assert reason.startswith("Radarr") and "manages this folder" in reason, reason
    return reason


def finish_task(owner, body):
    submitted = owner.post(TASKS, body)

    def done():
        [row] = [r for r in owner.get(TASKS)["tasks"] if r["id"] == submitted["id"]]
        assert row["state"] not in {"failed", "cancelled"}, row
        return row if row["state"] == "done" else None

    task = until(done, "Explorer operation did not finish")
    [item] = task["items"]
    assert item["state"] == "done", item
    return task


def retained(owner, data, original):
    [item] = [
        item
        for disk in owner.get("/api/files/trash")["disks"]
        for item in disk["items"]
        if item["from"] == internal(data, original)
    ]
    assert not item["in_place"]
    [stored] = data.glob(f"**/.corbeille/{item['id']}/{original.name}")
    return stamp(stored)


def test_radarr_guard_in_the_file_explorer(files_case):  # noqa: F811
    case, owner = files_case, files_case.owner
    data = case.case / "data"
    movies = data / "Movies" / "L12 Explorer"
    archive = data / "Archive" / "L12 Explorer"
    movies.mkdir()
    archive.mkdir()
    proof = []

    for kind in ("rename", "move", "copy", "trash", "mkdir"):
        for label in ("one", "two"):
            name = f"L12-{kind}-{label}"
            source = (archive if kind in {"move", "copy"} else movies) / name
            target = movies / (name + "-renamed") if kind == "rename" else movies / name
            before = None
            if kind != "mkdir":
                source.write_text(f"release explorer: {kind} {label}")
                before = stamp(source)
            item = {"from": internal(data, source)}
            if kind in {"move", "copy", "rename"}:
                item["to"] = internal(data, target if kind == "rename" else movies)
            body = {"kind": kind, "items": [item]}
            tasks = [r["id"] for r in owner.get(TASKS)["tasks"]]
            refusal = denied(owner, TASKS, body)
            assert [r["id"] for r in owner.get(TASKS)["tasks"]] == tasks
            if before is not None:
                assert stamp(source) == before
            if kind != "trash":
                assert not target.exists()
            observed = {"kind": kind, "file": name, "refusal": refusal, "before": before}
            proof.append(observed)
            if label == "two":
                continue  # The first override never authorizes this fresh request.
            task = finish_task(owner, {**body, "override": True})
            observed["task"] = task["id"]
            if kind == "mkdir":
                assert source.is_dir()
                observed["created_directory_inode"] = source.stat().st_ino
            elif kind == "trash":
                assert not source.exists()
                assert retained(owner, data, source) == before
            elif kind == "copy":
                assert stamp(source) == before
                assert not target.samefile(source) and target.read_bytes() == source.read_bytes()
                observed["copy"] = stamp(target)
            else:
                assert not source.exists() and stamp(target) == before
                observed["after"] = stamp(target)

    # Reading an owned file to copy it out does not mutate Radarr's library.
    original = movies / "L12-trash-two"
    before = stamp(original)
    finish_task(
        owner,
        {
            "kind": "copy",
            "items": [{"from": internal(data, original), "to": internal(data, archive)}],
        },
    )
    copied = archive / original.name
    assert stamp(original) == before
    assert not original.samefile(copied) and copied.read_bytes() == original.read_bytes()
    record(case.proof, "explorer-ownership", {"operations": proof, "copy_out": stamp(copied)})

    def ready(page):
        panel = page.frame_locator("#files-frame")
        panel.locator('[data-tab="tasks"]').first.click()
        panel.get_by_text("L12-trash-two", exact=False).first.wait_for()

    release_screen(
        case.url, ENV["TL_REL_PASSWORD"], case.proof / "fichiers-radarr.png", "files", ready
    )


def seed_movie(case, name, hue):
    data = case.case / "data/complete"
    file = sandbox.release_media.video(data / name / (name + ".mkv"), seconds=1, hue=hue)
    blob, infohash = sandbox.release_media.make_torrent(file.parent, case.announce, private=True)
    reply = sandbox.rpc(
        case.native,
        "torrent-add",
        metainfo=base64.b64encode(blob).decode(),
        **{"download-dir": "/downloads/complete", "paused": False},
    )
    assert reply["result"] == "success"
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


def test_radarr_guard_in_library_replace(files_case):  # noqa: F811
    case, owner = files_case, files_case.owner
    data = case.case / "data"
    old_hash, old = seed_movie(case, "Nosferatu.1922.720p.L12", 8)
    new_hash, new = seed_movie(case, "Nosferatu.1922.1080p.L12", 16)
    old_link = data / "Movies/Nosferatu (1922)" / old.name
    old_link.parent.mkdir(exist_ok=True)
    old_link.hardlink_to(old)
    original, replacement = stamp(old), stamp(new)
    archive = data / "Archive" / "unrelated.mkv"
    archive.write_bytes(b"Independent library guard sentinel")
    untouched = stamp(archive)
    body = {
        "film": "Nosferatu (1922)",
        "old_hash": old_hash,
        "new_hash": new_hash,
        "old_paths": [internal(data, old_link)],
        "new_size": new.stat().st_size,
        "client_id": case.client,
        "replace": True,
        "wait": True,
        "rule": {"use_time": True, "hours": 0.01, "use_ratio": False},
    }
    assert not owner.get(REPLACE)["replacements"]
    refusal = denied(owner, REPLACE, body)
    assert not owner.get(REPLACE)["replacements"]
    assert stamp(old_link) == stamp(old) == original and stamp(new) == replacement
    run = owner.post(REPLACE, {**body, "override": True})

    def tick():
        owner.post(REPLACE + "/tick?client_id=" + case.client)
        [current] = [r for r in owner.get(REPLACE)["replacements"] if r["id"] == run["id"]]
        assert not current["error"], current
        assert current["state"] in {"downloading", "seeding-out", "done"}, current
        return current

    published = tick()
    assert published["state"] == "seeding-out" and published["override"], published
    new_link = data / Path(published["new_library_file"]).relative_to("/data")
    assert new_link.parent == old_link.parent and new_link.samefile(new)
    assert old_link.samefile(old) and stamp(old_link) == original and stamp(new_link) == replacement
    hashes = {r["hashString"] for r in torrents(case.native)}
    assert {old_hash, new_hash} <= hashes

    def retired():
        current = tick()
        return current if current["state"] == "done" else None

    until(retired, "Radarr-authorized replacement did not retire the old film", 110)
    assert not old.exists() and not old_link.exists()
    assert retained(owner, data, old) == retained(owner, data, old_link) == original
    assert stamp(new_link) == stamp(new) == replacement
    hashes = {r["hashString"] for r in torrents(case.native)}
    assert old_hash not in hashes and new_hash in hashes
    assert stamp(archive) == untouched
    # The formerly new edition is now the incumbent. A third, native edition needs fresh consent.
    third_hash, third = seed_movie(case, "Nosferatu.1922.2160p.L12", 32)
    third_before = stamp(third)
    denied_again = denied(
        owner,
        REPLACE,
        {
            **body,
            "old_hash": new_hash,
            "new_hash": third_hash,
            "old_paths": [internal(data, new_link)],
            "new_size": third.stat().st_size,
        },
    )
    assert [r["id"] for r in owner.get(REPLACE)["replacements"]] == [run["id"]]
    assert stamp(new_link) == stamp(new) == replacement and stamp(third) == third_before
    assert stamp(archive) == untouched
    record(
        case.proof,
        "replace-ownership",
        {
            "first_refusal": refusal,
            "old": original,
            "published_before_retirement": stamp(new_link),
            "old_present_while_seeding_out": True,
            "retired_old_in_trash": retained(owner, data, old),
            "new_library_file": internal(data, new_link),
            "second_refusal": denied_again,
            "protected_third_edition": third_before,
            "archive": untouched,
            "old_hash": old_hash,
            "new_hash": new_hash,
            "third_hash": third_hash,
        },
    )
