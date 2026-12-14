"""L11 records local piece verification independently of payload downloaded on the wire."""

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
                "state": "Downloading",
                "progress": 0,
                "time_added": 1000,
                "completed_time": 0,
            }
        }

    row = fixture.deluge_snapshot(rpc)["torrents"]["a" * 40]
    assert row["pieces_have"] is None and not row["seeding"] and row["downloaded"] == 0
