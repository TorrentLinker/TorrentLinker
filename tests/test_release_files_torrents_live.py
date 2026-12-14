"""L12: real Transmission announces and seeding files in the Torrents and Fichiers views."""

from __future__ import annotations

import hashlib
import json
import os
from contextlib import contextmanager
from pathlib import Path

import pytest

from tests.release_evidence import release_screen
from tests.release_files_case import files_case  # noqa: F401
from tests.test_release_completion_live import remove
from tests.test_release_indexers_live import record
from tests.test_release_live import ENV, LIVE, sandbox, torrents, until
from tests.test_release_sandbox import load
from tests.test_release_sonarr_live import add_release, complete_hashes

pytestmark = pytest.mark.skipif(not LIVE, reason="requires the isolated release sandbox")


@contextmanager
def refusing_tracker(case):
    role = "l12-refusal"
    mounts = sandbox.runtime_mounts(case, role)
    for path in mounts.values():
        path.mkdir(parents=True)
        path.chmod(0o1777)
    script = Path(__file__).resolve().parents[1] / "scripts/release_refusing_tracker.py"
    mounts["/tracker.py"] = script
    binds = []
    for dest, path in mounts.items():
        mode = ":ro" if dest == "/tracker.py" else ""
        binds.extend(["-v", f"{path}:{dest}{mode}"])
    checks = load("release_completion_client")
    image = sandbox.run("docker", "image", "inspect", "-f", "{{.Id}}", sandbox.PYTHON)
    cid = sandbox.run(
        "docker",
        "run",
        "-d",
        "--pull=never",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--name",
        sandbox.name(role),
        "--label",
        sandbox.LABEL,
        "--network",
        sandbox.NETWORK,
        "--user",
        f"{os.getuid()}:{os.getgid()}",
        *binds,
        image,
        "python",
        "-B",
        "/tracker.py",
    )
    try:
        assert checks.checked(cid, role, mounts)["Image"] == image
        sandbox.wait(["tracker"], seconds=30, instances={"tracker": role})
        yield f"http://{sandbox.name(role)}:6969/announce", cid
    finally:
        remove(cid, role, mounts, checks)


def seed_file(world, filename, announce):
    root = world.case / "data/complete"
    original = sandbox.release_media.video(root / filename, bitexact=True)
    descriptor, infohash = sandbox.release_media.make_torrent(
        original, announce, private=True, source=world.case.name
    )
    descriptors = world.case / "indexer/torrents"
    descriptors.mkdir(exist_ok=True)
    (descriptors / (infohash + ".torrent")).write_bytes(descriptor)
    add_release(world.case, world.native, {"infohash": infohash})
    until(lambda: infohash in complete_hashes(world.native), "Transmission did not verify the file")
    return original, infohash


def test_orphan_view_excludes_a_second_name_of_a_native_seed(files_case):  # noqa: F811
    from playwright.sync_api import expect

    world = files_case
    original, infohash = seed_file(world, "L12.Seeded.Film.mkv", world.announce)
    twin = original.with_name("L12.Second.Name.mkv")
    twin.hardlink_to(original)
    stray = original.with_name("L12.Unused.Copy.mkv")
    stray.write_bytes(original.read_bytes())
    seed, alias, unused = (p.stat() for p in (original, twin, stray))
    assert seed.st_dev == alias.st_dev == unused.st_dev
    assert seed.st_ino == alias.st_ino != unused.st_ino and seed.st_nlink == alias.st_nlink == 2

    def native_seed():
        [torrent] = [
            t
            for t in torrents(world.native, "downloadDir", "files", "percentDone", "status")
            if t["hashString"] == infohash
        ]
        [file] = torrent["files"]
        assert torrent["status"] == 6 and torrent["percentDone"] == 1
        assert torrent["downloadDir"] == "/downloads/complete"
        assert (file["name"], file["length"], file["bytesCompleted"]) == (
            original.name,
            seed.st_size,
            seed.st_size,
        )
        return torrent

    native_seed()
    listing = world.owner.get("/api/files/orphans")
    paths = {r["path"] for r in listing["orphans"]}
    targets = {f"/data/complete/{path.name}" for path in (original, twin, stray)}
    assert paths & targets == {f"/data/complete/{stray.name}"}
    [row] = [r for r in listing["orphans"] if r["name"] == stray.name]
    assert row["size"] == unused.st_size and not row["linked"]
    refusal = world.owner.call(
        "POST", "/api/files/orphans/trash", json={"paths": [f"/data/complete/{twin.name}"]}
    )
    assert refusal.status_code == 409 and twin.name in refusal.text

    def ready(page):
        panel = page.frame_locator("#files-frame")
        panel.locator('[data-tab="orphans"]').click()
        expect(panel.get_by_role("heading", name="Fichiers orphelins")).to_be_visible()
        rows = panel.locator(".x-list tbody")
        expect(rows).to_contain_text(stray.name)
        for name in (original.name, twin.name):
            expect(rows).not_to_contain_text(name)

    release_screen(world.url, ENV["TL_REL_PASSWORD"], world.proof / "orphelins.png", "files", ready)
    assert original.samefile(twin) and twin.stat().st_nlink == 2 and stray.exists()
    record(
        world.proof,
        "orphelins",
        {
            "seed": native_seed(),
            "file_names": [p.name for p in (original, twin, stray)],
            "device": seed.st_dev,
            "inodes": [seed.st_ino, alias.st_ino, unused.st_ino],
            "sha256": hashlib.sha256(original.read_bytes()).hexdigest(),
            "listed": listing,
            "trash_refusal": refusal.status_code,
        },
    )


def test_unregistered_filter_shows_only_the_native_trackers_refusal(files_case):  # noqa: F811
    from playwright.sync_api import expect

    world = files_case
    good, good_hash = seed_file(world, "L12.Registered.Film.mkv", world.announce)
    with refusing_tracker(world.case) as (announce, cid):
        gone, gone_hash = seed_file(world, "L12.Removed.Film.mkv", announce)

        def observed():
            by_hash = {t["hashString"]: t for t in torrents(world.native, "trackerStats")}
            [refused] = by_hash[gone_hash]["trackerStats"]
            [accepted] = by_hash[good_hash]["trackerStats"]
            if "Unregistered torrent" not in refused["lastAnnounceResult"]:
                return None
            if not accepted["lastAnnounceSucceeded"]:
                return None
            assert not refused["lastAnnounceSucceeded"]
            assert refused["announce"] == announce and accepted["announce"] == world.announce
            fields = ("announce", "lastAnnounceResult", "lastAnnounceSucceeded")
            return [{k: stats[k] for k in fields} for stats in (refused, accepted)]

        reports = until(observed, "Transmission did not observe both real tracker responses")
        log = [json.loads(line) for line in sandbox.run("docker", "logs", cid).splitlines()]
        assert any(
            row["infohash"] == gone_hash
            and row["client"] == world.native
            and row["failure"] == "Unregistered torrent"
            for row in log
        )
        assert all(row["infohash"] != good_hash for row in log)
        listed = world.owner.get(
            "/api/torrents/unregistered", params={"client_id": world.client, "refresh": "true"}
        )
        assert listed["count"] == 1 and not listed["errors"] and not listed["unsupported"]
        [item] = listed["torrents"]
        assert (item["client_id"], item["hash"], item["name"]) == (
            world.client,
            gone_hash,
            gone.name,
        )
        assert (
            item["client"] == "Transmission" and item["message"] == reports[0]["lastAnnounceResult"]
        )

        def ready(page):
            panel = page.frame_locator("#torrents-frame")
            chip = panel.locator("#unreg-chip")
            expect(chip).to_contain_text("Non enregistrés")
            chip.click()
            box = panel.locator(".unreg-panel")
            expect(box.locator("tbody tr")).to_have_count(1)
            expect(box.get_by_role("cell", name="Transmission", exact=True)).to_be_visible()
            expect(box).to_contain_text(gone.name)
            expect(box).to_contain_text(item["message"])
            expect(box).not_to_contain_text(good.name)

        release_screen(
            world.url,
            ENV["TL_REL_PASSWORD"],
            world.proof / "non-enregistres.png",
            "torrents",
            ready,
        )
        assert {good_hash, gone_hash} <= complete_hashes(world.native)
        record(
            world.proof,
            "non-enregistres",
            {
                "refused": gone_hash,
                "registered": good_hash,
                "announces": log,
                "native_responses": reports,
                "filter": listed,
            },
        )
