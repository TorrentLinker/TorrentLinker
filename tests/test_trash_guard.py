"""A torrent still using a path stops its trash with partners (#49)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from torrentlinker.domain import Torrent
from torrentlinker.file_annotations import torrents_using
from torrentlinker.file_storage import FileStorage, StorageError


@pytest.fixture
def storage(tmp_path: Path):
    root = tmp_path / "library"
    root.mkdir()
    data = tmp_path / "data"
    data.mkdir()
    return FileStorage(data, (root,)), root


def seed(client: str, hash: str, save: Path, *files: str) -> list:
    """The rows of one client holding one torrent."""
    return [(client, client, Torrent(hash, hash[:1], save, files={name: 1 for name in files}))]


def test_a_trash_with_partners_is_refused_while_a_torrent_uses_the_path(storage):
    files, root = storage
    film = root / "Film.mkv"
    film.write_bytes(b"x")
    files.torrents_using = lambda path: torrents_using(path, seed("a", "1" * 40, root, "Film.mkv"))
    with pytest.raises(StorageError, match="still uses Film.mkv"):
        files.trash(film, "cleanup", with_partners=True)
    assert film.exists()


def test_the_torrent_a_caller_retires_does_not_block_its_own_trash(storage):
    files, root = storage
    film = root / "Film.mkv"
    film.write_bytes(b"x")
    seeds = seed("a", "1" * 40, root, "Film.mkv")
    files.torrents_using = lambda path: torrents_using(path, seeds)
    files.refuse_used(film, ignoring=[("a", "1" * 40)])
    with pytest.raises(StorageError):
        files.refuse_used(film)


def test_a_hard_link_of_a_torrent_file_counts(storage, tmp_path):
    files, root = storage
    downloads = root / "Downloads"
    downloads.mkdir()
    (downloads / "Release.mkv").write_bytes(b"x")
    name = root / "Library.mkv"
    os.link(downloads / "Release.mkv", name)
    seeds = seed("a", "1" * 40, downloads, "Release.mkv")
    assert [i["name"] for i in torrents_using(name, seeds)] == ["1"]


def test_a_symlink_of_a_link_folder_counts_through_the_original_it_points_at(storage):
    _, root = storage
    film = root / "Film.mkv"
    film.write_bytes(b"x")
    original = {"client_id": "a", "client": "a", "hash": "2" * 40, "name": "Linked"}
    assert torrents_using(film, [], [(film, original)]) == [original]
    assert torrents_using(root / "Other.mkv", [], [(film, original)]) == []


def test_a_torrent_beside_the_path_does_not_use_it(storage):
    _, root = storage
    film = root / "Film.mkv"
    film.write_bytes(b"x")
    assert torrents_using(film, seed("a", "1" * 40, root, "Other.mkv")) == []


def test_a_client_that_does_not_answer_refuses_the_trash(storage):
    files, root = storage
    film = root / "Film.mkv"
    film.write_bytes(b"x")

    def silent(path: Path):
        raise StorageError("Client ne répond pas.")

    files.torrents_using = silent
    with pytest.raises(StorageError, match="ne répond pas"):
        files.trash(film, "cleanup", with_partners=True)
    assert film.exists()


def test_a_plain_trash_is_not_asked(storage):
    files, root = storage
    film = root / "Film.mkv"
    film.write_bytes(b"x")

    def never(path: Path):
        raise AssertionError("asked")

    files.torrents_using = never
    files.trash(film, "owner")
    assert not film.exists()


def test_a_torrent_just_removed_that_its_client_still_lists_does_not_block_the_trash(storage):
    files, root = storage
    film = root / "Film.mkv"
    film.write_bytes(b"x")
    rows = seed("a", "1" * 40, root, "Film.mkv")  # removed, yet listed for a moment
    files.torrents_using = lambda path: torrents_using(path, rows)
    files.trash(film, "cleanup", with_partners=True, retired=[("a", "1" * 40)])
    assert not film.exists()


def test_only_the_retired_torrent_is_ignored_not_the_same_hash_in_another_client(storage):
    files, root = storage
    film = root / "Film.mkv"
    film.write_bytes(b"x")
    rows = seed("a", "1" * 40, root, "Film.mkv") + seed("b", "1" * 40, root, "Film.mkv")
    files.torrents_using = lambda path: torrents_using(path, rows)
    with pytest.raises(StorageError, match="still uses Film.mkv"):
        files.trash(film, "cleanup", with_partners=True, retired=[("a", "1" * 40)])
    assert film.exists()


def test_one_action_reads_the_clients_once_for_every_path_and_partner(storage):
    """Each read asks every client for every torrent's files: one per action, not per path."""
    files, root = storage
    film = root / "Film.mkv"
    film.write_bytes(b"x")
    os.link(film, root / "Partner.mkv")
    reads = []

    def reader():
        reads.append(1)
        return lambda path: torrents_using(path, [])

    files.client_reader = reader
    with files.one_client_read():
        files.refuse_used(film, root / "Partner.mkv")
        files.trash(film, "replace", with_partners=True)
    assert len(reads) == 1
    files.refuse_used(root / "Other.mkv")
    assert len(reads) == 2


def test_a_shared_read_still_refuses_a_path_a_torrent_uses(storage):
    files, root = storage
    film = root / "Film.mkv"
    film.write_bytes(b"x")
    files.client_reader = lambda: (
        lambda path: torrents_using(path, seed("a", "1" * 40, root, "Film.mkv"))
    )
    with files.one_client_read(), pytest.raises(StorageError, match="still uses Film.mkv"):
        files.trash(film, "replace", with_partners=True)
    assert film.exists()
