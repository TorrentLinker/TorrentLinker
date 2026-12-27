"""A torrent that leaves its client between the list and its own files is no client that does
not answer: everything is read again, and a client that really fails still stops the moves."""

from pathlib import Path

import pytest

from tests.file_features import FILES_ON
from torrentlinker.config import Settings
from torrentlinker.domain import Torrent
from torrentlinker.file_storage import StorageError
from torrentlinker.web.app import create_app


class Client:
    """Its torrents say their save folder is their content: only their files tell more."""

    def __init__(self, root: Path) -> None:
        self.held = {
            h: Torrent(h, name, root, {name: 7}, content_path=root)
            for h, name in (("a" * 40, "one.mkv"), ("b" * 40, "two.mkv"))
        }
        self.leaving: list[str] = []
        self.broken = False
        self.lists = 0

    def torrents(self, tag=None, with_files=True):
        from dataclasses import replace

        self.lists += 1
        return [replace(t, files={}) for t in self.held.values()]

    def files(self, hash):
        if self.broken:
            raise OSError("no answer")
        if hash in self.leaving:
            self.held.pop(hash, None)
            raise LookupError("404")
        return self.held[hash].files


@pytest.fixture
def world(tmp_path):
    root = tmp_path / "library"
    root.mkdir()
    for name in ("one.mkv", "two.mkv"):
        (root / name).write_bytes(b"fixture")
    config = tmp_path / "config"
    config.mkdir()
    Settings(feature_choices=FILES_ON).save(config / "settings.json")
    (config / "client.ready").touch()
    client = Client(root)
    app = create_app(
        config,
        password="test-password-long",
        roots=(root,),
        monitor_verifications=False,
        connector=lambda *args: client,
    )
    return root, client, app.state.file_tasks.seeds


def held(seeds, path):
    return [info["hash"] for _, info in seeds(path)]


def test_one_that_left_no_longer_stops_everything(world) -> None:
    root, client, seeds = world
    client.leaving = ["b" * 40]
    assert held(seeds, root / "one.mkv") == ["a" * 40]
    assert client.lists >= 2, "read again whole: it may be in another client now"
    assert held(seeds, root / "two.mkv") == []


def test_a_client_that_does_not_answer_still_stops_the_moves(world) -> None:
    root, client, seeds = world
    client.broken = True
    with pytest.raises(StorageError, match="ne répond pas"):
        seeds(root / "one.mkv")
