from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from tests.test_members_signin import member, sign_in
from torrentlinker.accounts import Permission
from torrentlinker.config import Settings
from torrentlinker.disk_report import Usage
from torrentlinker.domain import LibraryFolder
from torrentlinker.paths import PathMapper, PathMapping
from torrentlinker.web.app import create_app
from torrentlinker.web.setup import Setup


@pytest.fixture
def screen(tmp_path, monkeypatch):
    disk = tmp_path / "disk"
    a, b = disk / "Films", disk / "Series"
    a.mkdir(parents=True)
    b.mkdir()
    config = tmp_path / "config"
    config.mkdir()
    settings = Settings()
    settings.ensure_profiles()
    settings.download_folders.default = str(a)
    settings.download_folders.by_category[5] = str(b)
    settings.library_folders = [LibraryFolder(a)]
    settings.path_mappings = [PathMapping(str(disk), "/remote")]
    settings.capture_client()
    settings.add_client("Seedbox")
    settings.save(config / "settings.json")
    app = create_app(
        config,
        roots=(disk,),
        members_enabled=True,
        password="test-password-long",
        monitor_verifications=False,
    )
    verify = {str(a), str(b)}

    def folder(setup, body, *, probe):
        assert probe is False
        assert body.client_path == PathMapper(setup.settings.path_mappings).to_qbit(body.local)
        return {
            "verification": "existing-file" if body.local in verify else "",
            "local": body.local,
        }

    monkeypatch.setattr(Setup, "folder", folder)
    monkeypatch.setattr("torrentlinker.web.request_storage.usage", lambda _: Usage(1000, 300, 700))
    with TestClient(app) as browser:
        browser.headers["X-TorrentLinker"] = "1"
        yield app, browser, a, b, verify


def test_storage_endpoint_checks_approver_and_groups_physical_devices(screen):
    app, browser, a, b, _ = screen
    member(app, "guest", Permission.REQUEST)
    sign_in(browser, "guest")
    url = "/api/requests/storage-options"
    assert browser.get(url).status_code == 403
    member(app, "approver", Permission.APPROVE)
    sign_in(browser, "approver")
    board = browser.get(url, params={"category": 5}).json()
    (disk,) = board["disks"]
    assert board["total_bytes"] == 1000 and disk["available_bytes"] == 600
    assert set(disk["folders"]) == {str(a), str(b)}
    assert disk["folder_roles"][str(a)] == {"download": True, "library": True}
    chosen = next(d for d in board["destinations"] if d["id"] == board["selected_id"])
    assert chosen["client_path"] == "/remote/Series" and chosen["verified"]
    other = next(c["id"] for c in board["clients"] if c["id"] != board["client_id"])
    assert (
        browser.get(url, params={"client_id": other, "destination_id": chosen["id"]}).status_code
        == 422
    )
    assert browser.get(url, params={"client_id": "invalid"}).status_code == 422


def test_only_approver_can_verify_a_configured_empty_destination(screen, monkeypatch):
    app, browser, a, b, verified = screen
    storage = app.state.request_storage
    board = storage.snapshot("default")
    selected = next(d for d in board["destinations"] if d["local_path"] == str(a))
    verified.clear()
    probes = []
    original = Setup.folder

    def folder(setup, body, *, probe):
        if probe:
            probes.append((body.local, body.client_path))
            verified.add(body.local)
        return original(setup, body, probe=False)

    monkeypatch.setattr(Setup, "folder", folder)
    url = "/api/requests/storage-options/verify"
    body = {"client_id": "default", "destination_id": selected["id"]}
    member(app, "guest", Permission.REQUEST)
    sign_in(browser, "guest")
    assert browser.post(url, json=body).status_code == 403
    member(app, "approver", Permission.APPROVE)
    sign_in(browser, "approver")
    assert browser.post(url, json={**body, "destination_id": "/unconfigured"}).status_code == 422
    assert not probes
    assert browser.post(url, json=body).json() == {"verified": True}
    assert browser.post(url, json=body).is_success
    assert probes == [(str(a), "/remote/Films")]
    assert not any(
        d["verified"] for d in storage.snapshot()["destinations"] if d["local_path"] == str(b)
    )


def test_planned_copy_reserves_remaining_bytes_until_destination_is_verified(screen, monkeypatch):
    app, _, a, _, _ = screen
    storage = app.state.request_storage
    row = dict(
        client_id="source",
        hash="aa",
        folder=str(a),
        source="/source",
        method="copy",
        total=500,
        status="ready",
        bytes=0,
        cleanup_done=False,
    )
    plan = dict(destination="default", rows=[row], can_start=True, remove_files=True)
    monkeypatch.setattr(storage.workspace.transfers, "list", lambda: [plan, plan])

    def snapshot():
        board = storage.snapshot("default")
        return board["disks"][0], board["transfers"][0]

    disk, transfer = snapshot()
    assert disk["reserved_bytes"] == 500 and disk["available_bytes"] == 100
    assert not transfer["source_released"]
    row.update(status="copying", bytes=200)
    assert snapshot()[0]["reserved_bytes"] == 300
    row.update(status="confirmed", bytes=500)
    disk, transfer = snapshot()
    assert transfer["verified"] and not transfer["source_released"]
    assert disk["reserved_bytes"] == 0
    row["cleanup_done"] = True
    assert snapshot()[1]["source_released"]
    assert snapshot()[0]["free_bytes"] == 700  # measured, never credited a second time
    row.update(status="ready", bytes=0, method="shared")
    assert snapshot()[0]["reserved_bytes"] == 0


def test_missing_stale_zero_and_remote_measurements(screen, monkeypatch):
    app, _, a, b, verify = screen
    storage = app.state.request_storage
    verify.clear()
    board = storage.snapshot("default")
    assert board["available_bytes"] is None and not any(
        d["verified"] for d in board["destinations"]
    )
    verify.update([str(a), str(b)])
    monkeypatch.setattr("torrentlinker.web.request_storage.usage", lambda _: Usage(1000, 1000, 0))
    assert storage.snapshot("default")["available_bytes"] == 0
    verify.clear()
    # A lost mapping makes approval unknown even though a previous reading exists.
    board = storage.snapshot("default")
    assert board["available_bytes"] is None and all(
        not d["verified"] for d in board["destinations"]
    )
    remote = storage.workspace.remote
    remote.checked.add("default")
    monkeypatch.setattr(
        remote,
        "path_for",
        lambda cid, path: SimpleNamespace(disk_usage=lambda: ("sftp-test", Usage(500, 200, 300))),
    )
    board = storage.snapshot("default")
    (disk,) = board["disks"]
    assert disk["source"] == "sftp-statvfs" and not disk["stale"]
    assert board["available_bytes"] == 250


def test_sftp_capacity_reads_the_destination_filesystem_without_writes():
    import asyncio
    from unittest.mock import AsyncMock

    from torrentlinker.transfer_storage import RemotePath

    sftp = SimpleNamespace(
        isdir=AsyncMock(return_value=True),
        statvfs=AsyncMock(
            return_value=SimpleNamespace(blocks=100, bfree=30, bavail=20, frsize=4, fsid=42)
        ),
    )
    access = SimpleNamespace(
        profiles={"box": {"host_key": "test-public-key"}},
        check_path=AsyncMock(return_value=(sftp, "/storage/films")),
        mapped=lambda *args: "/storage/films",
        call=asyncio.run,
    )
    folder = RemotePath(access, "box", "/downloads/films")
    disk_id, space = folder.disk_usage()
    assert disk_id.startswith("sftp-") and space == Usage(400, 280, 80)
    sftp.statvfs.assert_awaited_once_with("/storage/films")
