"""Orphaned files (#263): what no torrent uses in the Download Folders, and the Corbeille."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from torrentlinker.accounts import OWNER_ACTOR, Actor, Permission
from torrentlinker.file_storage import FileStorage
from torrentlinker.orphans import orphans
from torrentlinker.web.files import file_routes


@pytest.fixture
def world(tmp_path: Path):
    root = tmp_path / "disk"
    downloads, films = root / "Downloads", root / "Films"
    downloads.mkdir(parents=True)
    films.mkdir()
    (downloads / "Used.mkv").write_bytes(b"u" * 10)
    (downloads / "Stray.nfo").write_bytes(b"s" * 5)
    (downloads / "Pack").mkdir()
    (downloads / "Pack" / "a.mkv").write_bytes(b"a" * 7)
    (downloads / "Pack" / "extra.txt").write_bytes(b"e" * 3)
    (downloads / "Big.iso").write_bytes(b"b" * 50)
    return root, downloads, films


def test_a_file_no_torrent_uses_is_listed_with_its_size_largest_first(world):
    _, downloads, _ = world
    rows = orphans([downloads], [downloads / "Used.mkv", downloads / "Pack"])
    assert [(r["name"], r["size"]) for r in rows] == [("Big.iso", 50), ("Stray.nfo", 5)]


def test_a_file_a_torrent_uses_through_a_hard_link_is_not_listed(world):
    _, downloads, films = world
    os.link(downloads / "Big.iso", films / "Big.iso")  # the torrent seeds the Library name
    used = [films / "Big.iso", downloads / "Used.mkv", downloads / "Pack"]
    assert [r["name"] for r in orphans([downloads], used)] == ["Stray.nfo"]


def test_an_unfinished_file_and_the_corbeille_are_not_orphans(world):
    _, downloads, _ = world
    (downloads / "Part.mkv.!qB").write_bytes(b"p")
    (downloads / ".corbeille").mkdir()
    (downloads / ".corbeille" / "old").write_bytes(b"o")
    rows = orphans([downloads], [downloads / "Part.mkv", downloads / "Used.mkv"])
    assert "Part.mkv.!qB" not in [r["name"] for r in rows] and "old" not in [
        r["name"] for r in rows
    ]


def _client(world, used, actor=OWNER_ACTOR):
    root, downloads, films = world
    data = root.parent / "data"
    data.mkdir(exist_ok=True)
    storage = FileStorage(data, (root,))
    app = FastAPI()

    @app.middleware("http")
    async def as_actor(request: Request, call_next):
        request.state.actor = actor
        return await call_next(request)

    file_routes(app, storage, folders=lambda: ([films], [downloads]), used_files=lambda: used)
    return TestClient(app), app, storage


def test_the_api_lists_orphans_and_trashing_them_is_a_task_that_can_be_restored(world):
    root, downloads, _ = world
    client, app, storage = _client(world, [downloads / "Used.mkv", downloads / "Pack"])
    app.state.file_tasks.threaded = False
    listed = client.get("/api/files/orphans").json()
    assert listed["count"] == 2 and listed["size"] == 55

    sent = client.post("/api/files/orphans/trash", json={"paths": [str(downloads / "Big.iso")]})
    assert sent.status_code == 202 and sent.json()["kind"] == "trash"
    assert sent.json()["state"] == "done" and not (downloads / "Big.iso").exists()

    (item,) = storage.listing()["disks"][0]["items"]
    client.post(f"/api/files/trash/{item['id']}/restore")
    assert (downloads / "Big.iso").read_bytes() == b"b" * 50


def test_a_file_a_torrent_uses_cannot_be_sent_and_only_the_owner_may(world):
    _, downloads, _ = world
    client, _, _ = _client(world, [downloads / "Used.mkv", downloads / "Pack"])
    refused = client.post("/api/files/orphans/trash", json={"paths": [str(downloads / "Used.mkv")]})
    assert refused.status_code == 409 and (downloads / "Used.mkv").exists()
    member = Actor("anna", frozenset({Permission.MANAGE_FILES}))
    other, _, _ = _client(world, [], member)
    assert other.get("/api/files/orphans").status_code == 403
