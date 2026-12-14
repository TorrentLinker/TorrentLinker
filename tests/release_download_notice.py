"""L14 real transfer that drives the production Auto completion webhook."""

from __future__ import annotations

import base64
import json
from contextlib import ExitStack
from pathlib import Path

from tests.test_release_completion_live import BOARD, remove, sql
from tests.test_release_live import ENV, Owner, digest, sandbox, torrents, until
from tests.test_release_sandbox import load


def completed_film_notice(case: Path, owner: Owner) -> dict[str, str]:
    cases = Path(ENV["TL_REL_DATA"]).resolve() / "scenarios"
    assert case == case.resolve() and case.parent == cases
    network = json.loads(sandbox.run("docker", "network", "inspect", sandbox.NETWORK))[0]
    assert network["Internal"] and network["Labels"]["tl.throwaway"] == "release-beta52"
    checks = load("release_completion_client")
    app = checks.checked(
        sandbox.name("l14-tl"), "l14-tl", {"/data": case / "data", "/config": case / "tl/config"}
    )
    app_ip = app["NetworkSettings"]["Networks"][sandbox.NETWORK]["IPAddress"]
    assert str(owner.http.base_url).rstrip("/") == f"http://{app_ip}:8787"
    roles = {kind: "l14-" + kind for kind in ("tracker", "seeder", "transmission")}
    with ExitStack() as stack:
        for kind, role in roles.items():
            mounts = sandbox.runtime_mounts(case, kind)
            if kind in ("transmission", "seeder"):
                folders = sandbox.folders(case)
                config, data = (
                    ("transmission", "data")
                    if kind == "transmission"
                    else ("seeder-config", "seeder")
                )
                mounts.update({"/config": folders[config], "/downloads": folders[data]})
            assert all(
                p.is_dir() and p == p.resolve() and p.is_relative_to(case) for p in mounts.values()
            )
            command = sandbox.command(kind, case, instance=role)
            command[2:2] = ["--pull=never", "--label", f"tl.scenario={case.name}"]
            cid = sandbox.run(*command)
            stack.callback(remove, cid, role, mounts, checks)
            spec = checks.checked(cid, role, mounts)
            assert spec["Config"]["Labels"]["tl.scenario"] == case.name
        sandbox.wait(list(roles), instances=roles)
        return _transfer(case, owner, roles)


def _transfer(case: Path, owner: Owner, roles: dict[str, str]) -> dict[str, str]:
    download = case / "data/complete"
    download.mkdir(exist_ok=True)
    library = case / "data/Movies"
    library.mkdir(exist_ok=True)
    assert not list(library.iterdir()) and not list(download.iterdir())
    native = sandbox.ip(roles["transmission"])
    seed = sandbox.ip(roles["seeder"])
    assert not torrents(native) and not torrents(seed)
    with load("release_failure_client").folder_sample(
        case, downloader=roles["transmission"]
    ) as sample:
        owner.post(
            "/api/setup/client",
            {"client": "transmission", "host": "http://tlrel-l14-transmission:9091"},
        )
        checked = owner.post(
            "/api/setup/folder",
            {
                "purpose": "download",
                "local": "/data/complete",
                "client_path": "/downloads/complete",
            },
        )
        assert checked["verification"] == "existing-file" and checked["sample"]["local"] == sample
    owner.post(
        "/api/setup/folder",
        {
            "purpose": "library",
            "kind": "movie",
            "local": "/data/Movies",
            "client_path": "",
            "depth": 2,
        },
    )
    for feature in ("files", "organisation", "ranger"):
        owner.post(f"/api/settings/features/{feature}", {"enabled": True})
    for route, payload in (
        ("role", {"path": "/data/Movies", "role": "lib", "kind": "films"}),
        ("role", {"path": "/data/complete", "role": "prov"}),
        ("link", {"path": "/data/complete", "to": "/data/Movies"}),
        ("link-into-library", {"on": True}),
        ("auto", {"path": "/data/complete", "on": True}),
    ):
        owner.post(f"{BOARD}/{route}", payload)

    name = "Nosferatu.1922.1080p.WEB-DL.H264-L14"
    root = case / "seeder/complete" / name
    original = sandbox.release_media.video(root / (name + ".mkv"), size="640x360", hue=14)
    announce = f"http://{sandbox.name(roles['tracker'])}:6969/announce"
    blob, infohash = sandbox.release_media.make_torrent(
        root, announce, private=True, source=case.name
    )
    add = {
        "metainfo": base64.b64encode(blob).decode(),
        "download-dir": "/downloads/complete",
        "paused": False,
    }
    assert (
        sandbox.rpc(native, "torrent-add", **add)["arguments"]["torrent-added"]["hashString"]
        == infohash
    )
    # The source peer is absent until the actual Auto worker has observed this download.
    until(
        lambda: sql(case, "auto-tidy.sqlite", "SELECT 1 FROM seen WHERE hash=?", (infohash,)),
        "Auto never observed the incomplete L14 download",
    )
    (pending,) = torrents(native, "percentDone", "downloadedEver")
    assert (
        pending["hashString"] == infohash
        and pending["percentDone"] == pending["downloadedEver"] == 0
    )
    assert (
        sandbox.rpc(seed, "torrent-add", **add)["arguments"]["torrent-added"]["hashString"]
        == infohash
    )

    def completed():
        (row,) = torrents(native, "status", "percentDone", "downloadedEver", "files")
        return (
            row
            if row["hashString"] == infohash and row["status"] == 6 and row["percentDone"] == 1
            else None
        )

    row = until(completed, "Transmission did not download and seed the L14 film", 240)
    (file,) = row["files"]
    assert file["name"] == f"{name}/{original.name}"
    assert (
        row["downloadedEver"]
        >= file["bytesCompleted"]
        == file["length"]
        == original.stat().st_size
        > 0
    )
    received = download / file["name"]
    assert not received.samefile(original) and digest(received) == digest(original)

    def auto_result():
        rows = owner.get(BOARD + "/auto-results")["results"]
        return next((r for r in rows if r["hash"] == infohash), None)

    auto = until(auto_result, "Auto did not record this completion")
    assert auto["state"] == "queued" and auto["detail"] == "/data/complete" and auto["name"] == name

    def hardlinks():
        return [p for p in library.rglob("*.mkv") if not p.is_symlink() and received.samefile(p)]

    (target,) = until(
        hardlinks, "Ranger never hardlinked the new film in its assigned library", 180
    )
    assert target == library / "Nosferatu (1922)" / "Nosferatu (1922).mkv"
    assert target.resolve().is_relative_to(library) and target.stat().st_nlink >= 2
    assert digest(target) == digest(original)
    assert owner.job(owner.post("/api/jobs", {"kind": "scan"})["id"])["status"] == "completed"
    app_path = "/data/" + target.relative_to(case / "data").as_posix()
    rows = owner.get("/api/library", params={"q": "Nosferatu"})["rows"]
    # The Library scanner limits its seeding coverage to the selected Indexer. This
    # private native download has no Indexer provenance, so confirm seeding in
    # Transmission and hardlink identity on disk, and use the scan for registration.
    (registered,) = [r for r in rows if r["path"] == app_path]
    assert registered["size"] == file["length"]
    (case / "evidence/download.json").write_text(
        json.dumps(
            {
                "name": name,
                "hash": infohash,
                "incomplete": pending["percentDone"],
                "downloaded": row["downloadedEver"],
                "bytes": file["length"],
                "auto": auto["state"],
                "download_path": "/data/complete/" + file["name"],
                "library_path": app_path,
                "library_state": registered["state"],
                "inode": target.stat().st_ino,
                "sha256": digest(target),
            },
            indent=2,
        )
    )
    return {
        "category": "downloads",
        "title": f"Téléchargement terminé : {name}",
        "message": "/data/complete",
    }
