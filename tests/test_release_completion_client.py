"""L11 records local piece verification independently of payload downloaded on the wire."""

import json

import pytest

from tests.test_release_sandbox import load


def test_native_transmission_piece_count_ignores_padding_and_preserves_wire_counters():
    fixture = load("release_completion_client")
    h = "a" * 40

    def rpc(method, **arguments):
        if method == "session-stats":
            return {"current-stats": {"downloadedBytes": 101}}
        assert method == "torrent-get"
        return {
            "torrents": [
                {
                    "hashString": h,
                    "name": "A",
                    "files": [{"name": "A/video", "length": 99}],
                    "downloadDir": "/downloads/complete",
                    "pieces": "vA==",
                    "pieceCount": 3,
                    "downloadedEver": 17,
                    "status": 6,
                    "uploadRatio": 1.25,
                    "addedDate": 1760000000,
                    "doneDate": 1760000008,
                }
            ]
        }

    state = fixture.transmission_snapshot(rpc)
    assert state["session_downloaded"] == 101
    assert state["torrents"][h] == {
        "name": "A",
        "files": {"A/video": 99},
        "save_path": "/downloads/complete",
        "pieces_have": 2,
        "pieces_total": 3,
        "downloaded": 17,
        "seeding": True,
        "paused": False,
        "ratio": 1.25,
        "added_at": 1760000000,
        "completed_at": 1760000008,
    }


@pytest.mark.parametrize("kind", ["transmission", "qbittorrent", "deluge"])
def test_real_client_and_app_confirm_the_existing_files_without_receiving_payload(tmp_path, kind):
    import os
    import shutil
    from pathlib import Path

    from tests.test_release_live import LIVE, Owner, until
    from torrentlinker.deluge import DelugeApi
    from torrentlinker.qbit import QbitApi
    from torrentlinker.transmission import TransmissionApi

    if not LIVE:
        pytest.skip("requires the isolated release sandbox")
    fixture = load("release_completion_client")
    sandbox = load("release_sandbox")
    base = Path(os.environ["TL_REL_DATA"])
    case = base / "scenarios" / (tmp_path.parent.name + "-" + kind)
    case.mkdir()
    sandbox.prepare(case)
    shutil.copyfile(base / "pki/bundle.pem", case / "pki/bundle.pem")
    app_role = "l11-check-tl"
    cmd = sandbox.command("tl", case, instance=app_role)
    cmd.insert(2, "--pull=never")
    app = sandbox.run(*cmd)
    try:
        sandbox.wait(["tl"], instances={"tl": app_role})
        with fixture.client(case, kind, role="l11-check-" + kind) as native:
            owner = Owner(f"http://{sandbox.ip(app_role)}:8787")
            try:
                assert (
                    native.configure(owner, app_role=app_role)["verification"] == "temporary-file"
                )
                assert owner.get("/api/setup")["download_folder"] == "/data/complete"
            finally:
                owner.http.close()
            before = native.snapshot()
            assert before["torrents"] == {}
            source = case / "data/complete/NativeSample"
            source.mkdir()
            (source / "part.bin").write_bytes(os.urandom(96 * 1024))
            torrent, infohash = sandbox.release_media.make_torrent(source)
            url = str(native.http.base_url).rstrip("/")
            adapter = {
                "transmission": lambda: TransmissionApi(url),
                "qbittorrent": lambda: QbitApi(url, "", ""),
                "deluge": lambda: DelugeApi(url, "deluge"),
            }[kind]()
            assert adapter.download(torrent, "/downloads/complete", []) == infohash

            def ready():
                snap = native.snapshot()
                row = snap["torrents"].get(infohash)
                return (
                    snap
                    if row and row["seeding"] and row["pieces_have"] == row["pieces_total"] > 0
                    else None
                )

            after = until(ready, "the native downloader did not verify every local piece", 60)
            row = after["torrents"][infohash]
            assert row["added_at"] > 0 and row["completed_at"] >= 0
            assert row["files"] == {"NativeSample/part.bin": 96 * 1024}
            assert row["save_path"] == "/downloads/complete" and row["downloaded"] == 0
            assert after["session_downloaded"] == before["session_downloaded"]
    finally:
        if (
            fixture.checked(app, app_role, {"/data": case / "data", "/config": case / "tl/config"})[
                "Id"
            ]
            == app
        ):
            sandbox.run("docker", "rm", "-f", app)


def test_deluge_without_metainfo_has_no_verified_piece_count():
    fixture = load("release_completion_client")

    def rpc(method, *args):
        if method == "core.get_session_status":
            return {"net.recv_payload_bytes": 104}
        return {
            "a" * 40: {
                "name": "pending",
                "files": [],
                "save_path": "/downloads/complete",
                "pieces": None,
                "num_pieces": 0,
                "all_time_download": 0,
                "ratio": 0.0,
                "paused": False,
                "state": "Downloading",
                "progress": 0,
                "time_added": 1000,
                "completed_time": 0,
            }
        }

    row = fixture.deluge_snapshot(rpc)["torrents"]["a" * 40]
    assert row["pieces_have"] is None and not row["seeding"] and row["downloaded"] == 0


def test_stopped_import_refuses_a_preexisting_destination_without_touching_the_client(tmp_path):
    import hashlib

    release_media = load("release_media")

    fixture = load("release_completion_client")
    folder = tmp_path / "seeder/complete/NativeArchive"
    folder.mkdir(parents=True)
    name = "Synthetic.zip"
    payload = folder / name
    payload.write_bytes(b"synthetic local archive")
    descriptor, h = release_media.make_torrent(folder, private=True)
    root = tmp_path / "indexer/harbour/torrents"
    root.mkdir(parents=True)
    (root / (h + ".torrent")).write_bytes(descriptor)
    target = tmp_path / "data/complete/NativeArchive" / name
    target.parent.mkdir(parents=True)
    target.write_bytes(b"already here")
    row = {
        "source": "harbour",
        "name": folder.name,
        "files": [name],
        "size": payload.stat().st_size,
        "infohash": h,
        "payload_sha256": {name: hashlib.sha256(payload.read_bytes()).hexdigest()},
    }
    native = fixture.Native(tmp_path, "qbittorrent", "l11-check-qbittorrent", "", None)
    with pytest.raises(FileExistsError):
        native.stage_stopped_archive(row)
    assert target.read_bytes() == b"already here"


def test_real_qbittorrent_rechecks_a_stopped_untagged_local_archive(tmp_path):
    import os
    from pathlib import Path

    from tests.test_release_live import LIVE

    if not LIVE:
        pytest.skip("requires the isolated release sandbox")
    fixture = load("release_completion_client")
    sandbox = load("release_sandbox")
    case = Path(os.environ["TL_REL_DATA"]) / "scenarios" / (tmp_path.parent.name + "-stopped-qbit")
    case.mkdir()
    sandbox.prepare(case)
    archive = sandbox.release_media.write_completion_sources(case)["fast_zip"]
    with fixture.client(case, "qbittorrent", role="l11-local-qbittorrent") as native:
        initial = native.snapshot()
        stopped = native.stage_stopped_archive(archive)
        assert stopped["state"] in {"stoppedDL", "pausedDL"} and stopped["tags"] == []
        assert (
            stopped["progress"] == 0 and stopped["pieces_have"] == 0 and stopped["pieces_total"] > 0
        )
        verified = native.verify_staged_archive(archive)
        assert verified["seeding"] and verified["pieces_have"] == verified["pieces_total"] > 0
        assert verified["downloaded"] == 0 and verified["tags"] == []
        assert native.snapshot()["session_downloaded"] == initial["session_downloaded"]


def test_non_l20_client_and_unrelated_hash_cannot_be_controlled(tmp_path):
    fixture = load("release_completion_client")
    ordinary = fixture.Native(tmp_path, "transmission", "l11-transmission", "", None)
    with pytest.raises(ValueError, match="L20"):
        ordinary.pause_hash("a" * 40)
    directory = tmp_path / "c411"
    directory.mkdir()
    (directory / "notifications.json").write_text(
        json.dumps(
            {
                "43003": {
                    "data": {
                        "supersededTorrent": {"infoHash": "a" * 40},
                        "alternativeTorrent": {"infoHash": "b" * 40},
                    }
                }
            }
        )
    )
    case = fixture.Native(tmp_path, "transmission", "l20-transmission", "", None)
    with pytest.raises(ValueError, match="notification"):
        case.resume_hash("c" * 40)
