"""Fichiers moves a complete nested season through its client's unchanged relative layout."""

from dataclasses import replace
from pathlib import Path

import pytest

from tests.test_file_tasks import SeedClient, one
from torrentlinker.domain import Torrent
from torrentlinker.file_annotations import seeds_of, seeds_under
from torrentlinker.file_storage import FileStorage
from torrentlinker.file_tasks import Tasks


class NestedClient(SeedClient):
    def set_location(self, hash, path):
        """Move just this registration's files, even where other seasons use the same parent."""
        before = self.torrents[hash]
        self.calls.append(("set_location", hash, path))
        for name in before.files:
            old, new = before.save_path / name, Path(path) / name
            new.parent.mkdir(parents=True, exist_ok=True)
            assert not new.exists()
            old.rename(new)
            folder = old.parent
            while folder != before.save_path and not any(folder.iterdir()):
                folder.rmdir()
                folder = folder.parent
        self.torrents[hash] = replace(before, save_path=Path(path))


@pytest.fixture
def seasons(tmp_path):
    root = tmp_path / "library"
    first, second = root / "disk-a", root / "disk-b"
    payloads = {"Series/S22/E01.mkv": b"first episode", "Series/S22/E02.mkv": b"second episode"}
    foreign = {
        first / "Series/S21/E01.mkv": b"prior season",
        second / "Series/S23/E01.mkv": b"next season",
    }
    for path, data in {
        **{first / key: value for key, value in payloads.items()},
        **foreign,
    }.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    selected = Torrent("a" * 40, "S22", first, {n: len(data) for n, data in payloads.items()})
    client = NestedClient(selected, native=True)
    for key, path in zip(("b" * 40, "c" * 40), foreign, strict=True):
        save = path.parents[2]
        client.torrents[key] = Torrent(
            key, path.parent.name, save, {path.relative_to(save).as_posix(): path.stat().st_size}
        )

    def seeds(path):
        return seeds_under(
            path,
            seeds_of(
                [
                    (
                        "native",
                        "fixture",
                        replace(t, files={}, content_path=t.save_path / "Series")
                        if t.hash == selected.hash
                        else t,
                    )
                    for t in client.torrents.values()
                ]
            ),
        )

    state = tmp_path / "app"
    state.mkdir()
    tasks = Tasks(
        FileStorage(state, (root,)), seeds=seeds, client_of=lambda _: client, threaded=False
    )
    return tasks, client, selected.hash, first, second, payloads, foreign


@pytest.mark.parametrize("same_device", [True, False], ids=["same-disk", "cross-disk"])
def test_selected_season_moves_and_undoes_through_its_client(seasons, monkeypatch, same_device):
    tasks, client, key, first, second, payloads, foreign = seasons
    monkeypatch.setattr("torrentlinker.file_tasks.same_device", lambda *_: same_device)
    source, destination = first / "Series/S22", second / "Series"
    task, item = one(tasks, "move", source, destination)
    assert item["state"] == "done" and item["verified"], item
    assert client.torrents[key].save_path == second
    assert not source.exists()
    assert {n: (second / n).read_bytes() for n in payloads} == payloads
    assert all(path.read_bytes() == data for path, data in foreign.items())
    assert ("recheck", key) in client.calls
    tasks.undo(task["id"], 0, "owner")
    assert item["state"] == "undone"
    assert client.calls.count(("recheck", key)) == 2
    assert client.torrents[key].save_path == first
    assert not (destination / "S22").exists()
    assert {n: (first / n).read_bytes() for n in payloads} == payloads
    assert all(path.read_bytes() == data for path, data in foreign.items())
    assert [call for call in client.calls if call[0] == "set_location"] == [
        ("set_location", key, str(second)),
        ("set_location", key, str(first)),
    ]


def test_mismatched_series_folder_rejects_the_move_before_contacting_the_client(seasons):
    tasks, client, key, first, second, payloads, foreign = seasons
    wrong = second / "Different Series"
    wrong.mkdir()
    _, item = one(tasks, "move", first / "Series/S22", wrong)
    assert item["state"] == "failed", item
    assert not client.calls and client.torrents[key].save_path == first
    assert not list(wrong.iterdir())
    assert {n: (first / n).read_bytes() for n in payloads} == payloads
    assert all(path.read_bytes() == data for path, data in foreign.items())
