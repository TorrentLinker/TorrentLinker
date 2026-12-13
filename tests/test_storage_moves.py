"""Moving and renaming a seeded torrent through every Torrent Client (ADR-0029)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.test_deluge_unit import FakeWebUi
from tests.test_deluge_unit import api_for as deluge_for
from tests.test_rtorrent_unit import FakeRtorrent
from tests.test_rtorrent_unit import api_for as rtorrent_for
from tests.test_transmission_unit import FakeRpc
from tests.test_transmission_unit import api_for as transmission_for
from tests.test_utorrent_unit import WebUI
from tests.test_utorrent_unit import api_for as utorrent_for
from tests.torrents import make_torrent
from torrentlinker.domain import Torrent
from torrentlinker.storage_moves import StorageMoveError, move_torrent, rename_in_torrent
from torrentlinker.utorrent import UtorrentError


class DelugeMoves(FakeWebUi):
    def core_move_storage(self, hashes: list[str], path: str) -> None:
        for h in hashes:
            self.torrents[h]["download_location"] = path


class TransmissionMoves(FakeRpc):
    def torrent_set_location(self, ids: list[str], location: str, move: bool) -> None:
        assert move is True
        self.torrents[ids[0]]["downloadDir"] = location


class RtorrentMoves(FakeRtorrent):
    missing_at = None
    checking = False

    def call(self, method: str, *params: Any) -> Any:
        if method == "d.hashing" and self.checking:
            self.checking = False
            return 1
        if method == "d.directory.set":
            self.calls.append((method, params))
            self.torrents[params[0]]["d.directory"] = params[1]
            return 0
        if method == "d.check_hash":
            self.calls.append((method, params))
            self.checking = True
            t = self.torrents[params[0]]
            found = self.missing_at != t["d.directory"]
            t["d.completed_bytes"] = t["d.size_bytes"] if found else 0
            t["d.complete"] = int(found)
            t["d.left_bytes"] = 0 if found else t["d.size_bytes"]
            return 0
        return super().call(method, *params)


def test_deluge_moves_the_data_through_move_storage(tmp_path: Path) -> None:
    web = DelugeMoves()
    api = deluge_for(web)
    (tmp_path / "book.epub").write_bytes(b"x" * 1000)
    h = api.add(make_torrent(tmp_path / "book.epub"), "/lib", [])
    web.torrents[h].update(progress=100.0, state="Seeding")
    api.set_location(h, "/library/Films")
    assert api.torrent(h, with_files=False).save_path == Path("/library/Films")  # type: ignore[union-attr]
    assert ("core.move_storage", [[h], "/library/Films"]) in web.calls


def test_transmission_moves_the_data_with_set_location(tmp_path: Path) -> None:
    rpc = TransmissionMoves()
    api = transmission_for(rpc)
    (tmp_path / "book.epub").write_bytes(b"x" * 1000)
    h = api.add(make_torrent(tmp_path / "book.epub"), "/lib", [])
    api.set_location(h, "/library/Films")
    assert api.torrent(h, with_files=False).save_path == Path("/library/Films")  # type: ignore[union-attr]


def test_deluge_and_transmission_rename_inside_the_client(tmp_path: Path) -> None:
    web = DelugeMoves()
    api = deluge_for(web)
    (tmp_path / "book.epub").write_bytes(b"x" * 1000)
    h = api.add(make_torrent(tmp_path / "book.epub"), "/lib", [])
    web.torrents[h].update(progress=100.0, state="Seeding")
    rename_in_torrent(api, h, "book.epub", "Book (2020).epub")
    assert list(api.files(h)) == ["Book (2020).epub"]


def test_rtorrent_stops_moves_on_disk_repoints_rechecks_and_starts(tmp_path: Path) -> None:
    fake = RtorrentMoves()
    api = rtorrent_for(fake)
    source = tmp_path / "old"
    (source / "Show").mkdir(parents=True)
    (source / "Show" / "e1.mkv").write_bytes(b"a" * 3000)
    (source / "Show" / "e2.mkv").write_bytes(b"b" * 2000)
    h = api.add(make_torrent(source / "Show"), str(source), [])
    fake.torrents[h.upper()]["d.complete"] = 1
    fake.torrents[h.upper()]["d.left_bytes"] = 0
    fake.torrents[h.upper()]["d.completed_bytes"] = 5000
    destination = tmp_path / "new"
    move_torrent(api, h, destination)
    assert (destination / "Show" / "e1.mkv").exists() and not (source / "Show").exists()
    assert fake.torrents[h.upper()]["d.directory"] == f"{destination}/Show"
    order = [
        m for m, _ in fake.calls if m in {"d.stop", "d.directory.set", "d.check_hash", "d.start"}
    ]
    assert order == ["d.stop", "d.directory.set", "d.check_hash", "d.start"]


def test_a_failed_rtorrent_move_puts_the_files_back_and_starts_it_again(tmp_path: Path) -> None:
    fake = RtorrentMoves()
    api = rtorrent_for(fake)
    source = tmp_path / "old"
    (source / "Show").mkdir(parents=True)
    (source / "Show" / "e1.mkv").write_bytes(b"a" * 3000)
    (source / "Show" / "e2.mkv").write_bytes(b"b" * 2000)
    h = api.add(make_torrent(source / "Show"), str(source), [])
    fake.missing_at = str(tmp_path / "new" / "Show")  # the recheck finds nothing at the new place
    fake.torrents[h.upper()].update({"d.complete": 0, "d.left_bytes": 5000})
    destination = tmp_path / "new"
    with pytest.raises(StorageMoveError, match="Torrent Client does not find"):
        move_torrent(api, h, destination)
    assert (source / "Show" / "e1.mkv").exists()
    assert fake.calls[-1][0] == "d.start"
    assert fake.torrents[h.upper()]["d.directory"] == f"{source}/Show"


def test_utorrent_repoints_by_adding_the_same_torrent_stopped_at_the_new_place(
    tmp_path: Path,
) -> None:
    (tmp_path / "new.txt").write_bytes(b"disposable" * 100)
    data = make_torrent(tmp_path / "new.txt")
    web = WebUI()
    api = utorrent_for(web)
    h = api.add(data, "C:\\Downloads\\Old", [])
    api.repoint(h, "C:\\Downloads\\New", data)
    assert web.jobs[h][26] == "C:\\Downloads\\New"
    with pytest.raises(UtorrentError, match="torrent's own file"):
        api.repoint(h, "C:\\Downloads\\Other")


def test_utorrent_restores_its_registration_when_the_new_place_is_refused(tmp_path: Path) -> None:
    (tmp_path / "new.txt").write_bytes(b"disposable" * 100)
    data = make_torrent(tmp_path / "new.txt")
    web = WebUI()
    api = utorrent_for(web)
    h = api.add(data, "C:\\Downloads\\Old", [])
    with pytest.raises(UtorrentError):
        api.repoint(h, "D:\\Elsewhere", data)
    assert web.jobs[h][26] == "C:\\Downloads\\Old"


class FakeClient:
    """A client with one torrent, for the rules that do not depend on the client."""

    def __init__(self, torrent: Torrent) -> None:
        self.t = torrent
        self.log: list[str] = []

    def torrent(self, hash: str, with_files: bool = True) -> Torrent | None:
        return self.t

    def start(self, hash: str) -> None:
        self.log.append("start")

    def pause(self, hash: str) -> None:
        self.log.append("pause")


@pytest.mark.parametrize("tag", ["torrentlinker:verifying", "torrentlinker:link-a"])
def test_a_torrent_under_reseed_verification_is_refused(tag: str, tmp_path: Path) -> None:
    client = FakeClient(Torrent("a" * 40, "x", tmp_path, {"x": 1}, tags=frozenset({tag})))
    with pytest.raises(StorageMoveError, match="Reseed Verification"):
        move_torrent(client, "a" * 40, tmp_path / "other")  # type: ignore[arg-type]
    with pytest.raises(StorageMoveError, match="Reseed Verification"):
        rename_in_torrent(client, "a" * 40, "x", "y")  # type: ignore[arg-type]
    assert client.log == []


def test_rtorrent_renames_only_its_own_folder(tmp_path: Path) -> None:
    fake = RtorrentMoves()
    api = rtorrent_for(fake)
    (tmp_path / "Show").mkdir()
    (tmp_path / "Show" / "e1.mkv").write_bytes(b"a" * 3000)
    (tmp_path / "Show" / "e2.mkv").write_bytes(b"b" * 2000)
    h = api.add(make_torrent(tmp_path / "Show"), str(tmp_path), [])
    fake.torrents[h.upper()].update({"d.complete": 1, "d.left_bytes": 0, "d.completed_bytes": 5000})
    with pytest.raises(StorageMoveError, match="only its folder"):
        rename_in_torrent(api, h, "Show/e1.mkv", "Show/Episode 1.mkv")
    rename_in_torrent(api, h, "Show", "Show (2020)")
    assert (tmp_path / "Show (2020)" / "e1.mkv").exists()
    assert fake.torrents[h.upper()]["d.directory"] == f"{tmp_path}/Show (2020)"


class SlowMover(FakeClient):
    """qBittorrent copying a large pack across disks, then checking it there."""

    def __init__(self, torrent: Torrent, looks: int) -> None:
        super().__init__(torrent)
        self.looks, self.to = looks, torrent.save_path

    def set_location(self, hash: str, path: str) -> None:
        self.to = Path(path)

    def torrent(self, hash: str, with_files: bool = True) -> Torrent | None:
        from dataclasses import replace

        self.looks -= 1
        if self.looks > 3:
            return replace(self.t, state="moving")
        if self.looks > 0:
            return replace(self.t, save_path=self.to, state="checkingUP")
        return replace(self.t, save_path=self.to, state="stalledUP")


def test_a_long_move_and_its_check_are_waited_for(tmp_path: Path) -> None:
    """Longer than the timeout, as long as the client says it is moving or checking."""
    client = SlowMover(Torrent("a" * 40, "x", tmp_path, {"x": 1}), looks=12)
    move_torrent(client, "a" * 40, tmp_path / "other", timeout=0.15)  # type: ignore[arg-type]
    assert client.looks == 0


class LateCheck(FakeClient):
    """qBittorrent starting its own check a moment after a move."""

    def __init__(self, torrent: Torrent, looks: int) -> None:
        super().__init__(torrent)
        self.looks = looks

    def torrent(self, hash: str, with_files: bool = True) -> Torrent | None:
        from dataclasses import replace

        self.looks -= 1
        return replace(self.t, state="checkingUP" if self.looks > 0 else "stalledUP")

    def rename_file(self, hash: str, old: str, new: str) -> None:
        from dataclasses import replace

        self.log.append("rename")
        self.t = replace(self.t, files={new if n == old else n: v for n, v in self.t.files.items()})


def test_a_step_waits_for_the_check_the_client_started_on_its_own(tmp_path: Path) -> None:
    client = LateCheck(Torrent("a" * 40, "x", tmp_path, {"x": 1}), looks=4)
    rename_in_torrent(client, "a" * 40, "x", "y")  # type: ignore[arg-type]
    assert client.log == ["rename"]


class LateStart(FakeClient):
    """qBittorrent starting a requested check two looks later."""

    def __init__(self, torrent: Torrent) -> None:
        super().__init__(torrent)
        self.looks = -1

    def recheck(self, hash: str) -> None:
        self.looks = 6

    def torrent(self, hash: str, with_files: bool = True) -> Torrent | None:
        from dataclasses import replace

        self.looks -= 1
        if self.looks >= 4 or self.looks < 0:
            return replace(self.t, state="stalledUP")
        return replace(self.t, state="checkingUP", progress=0.5)


def test_a_check_is_seen_starting_before_its_end_is_trusted(tmp_path: Path) -> None:
    from torrentlinker.storage_moves import check

    client = LateStart(Torrent("a" * 40, "x", tmp_path, {"x": 1}, progress=1.0))
    assert check(client, "a" * 40, timeout=5)  # type: ignore[arg-type]
    assert client.looks < 0  # it waited through the whole check


def test_mapped_consecutive_moves_use_the_client_for_both_locations(tmp_path):
    from dataclasses import replace

    from tests.file_features import FILES_ON
    from torrentlinker.config import Settings
    from torrentlinker.domain import PathMapping
    from torrentlinker.web.app import create_app

    remote = Path("/client/storage")
    root = tmp_path / "library"
    for folder in ("one", "two", "three"):
        (root / folder).mkdir(parents=True)
    original = root / "one" / "film.mkv"
    original.write_bytes(b"fixture")
    torrent = Torrent("a" * 40, original.name, remote / "one", {original.name: 7})

    class Client(FakeClient):
        def torrents(self, tag=None, with_files=True):
            return [self.t]

        def set_location(self, hash, path):
            src = root / self.t.save_path.relative_to(remote) / original.name
            src.rename(root / Path(path).relative_to(remote) / original.name)
            self.log.append(path)
            self.t = replace(self.t, save_path=Path(path))

    client = Client(torrent)
    config = tmp_path / "config"
    config.mkdir()
    Settings(path_mappings=[PathMapping(str(root), str(remote))], feature_choices=FILES_ON).save(
        config / "settings.json"
    )
    (config / "client.ready").touch()
    app = create_app(
        config,
        password="test-password-long",
        roots=(root,),
        monitor_verifications=False,
        connector=lambda *args: client,
    )
    tasks = app.state.file_tasks
    tasks.threaded = False
    for old, new in (("one", "two"), ("two", "three")):
        source, destination = root / old / original.name, root / new
        row = tasks.submit("move", [{"from": str(source), "to": str(destination)}], "owner")
        assert row["state"] == "done", row
    assert client.log == [str(remote / "two"), str(remote / "three")]
    assert (root / "three" / original.name).read_bytes() == b"fixture"


def test_failed_rename_restores_rtorrent_registration_before_restart(tmp_path):
    fake = RtorrentMoves()
    api = rtorrent_for(fake)
    old = tmp_path / "Show"
    old.mkdir()
    (old / "film").write_bytes(b"fixture")
    h = api.add(make_torrent(old), str(tmp_path), [])
    fake.missing_at = str(tmp_path / "New")
    with pytest.raises(StorageMoveError, match="does not find all the pieces"):
        rename_in_torrent(api, h, "Show", "New")
    assert (old / "film").read_bytes() == b"fixture"
    assert fake.torrents[h.upper()]["d.directory"] == str(old)
    assert fake.calls[-1][0] == "d.start"


def test_failed_rechecks_keep_both_copies_and_leave_client_stopped(tmp_path, monkeypatch):
    from tests.test_file_tasks import SeedClient
    from torrentlinker.file_storage import FileStorage, StorageError
    from torrentlinker.file_tasks import Tasks

    root = tmp_path / "library"
    old, new = root / "old", root / "new"
    old.mkdir(parents=True)
    new.mkdir()
    (old / "film").write_bytes(b"fixture")
    torrent = Torrent("a" * 40, "film", old, {"film": 7}, progress=1)
    client = SeedClient(torrent, native=False)
    client.recheck = lambda hash: None  # idle, stale 100% throughout both requests
    monkeypatch.setattr("torrentlinker.storage_moves.CHECK_STARTS_WITHIN", 0)
    data = tmp_path / "app"
    data.mkdir()
    tasks = Tasks(FileStorage(data, (root,)), threaded=False)
    info = {"hash": torrent.hash, "client": "fixture", "client_id": "test-client"}
    with pytest.raises(StorageError, match="Both copies were kept"):
        tasks._copy_then_repoint(old / "film", new / "film", info, client, {}, lambda: False)
    assert (old / "film").read_bytes() == (new / "film").read_bytes() == b"fixture"
    assert ("start", torrent.hash) not in client.calls


def test_mapped_rtorrent_renames_then_moves_the_renamed_folder(tmp_path):
    from torrentlinker.domain import PathMapping
    from torrentlinker.paths import MappedStorageClient, PathMapper

    remote = "/seed"
    old = tmp_path / "Show"
    old.mkdir()
    (old / "film").write_bytes(b"fixture")
    rpc = RtorrentMoves()
    raw = rtorrent_for(rpc)
    h = raw.add(make_torrent(old), remote, [])
    client = MappedStorageClient(raw, PathMapper([PathMapping(str(tmp_path), remote)]))
    assert client.set_location is None and callable(client.repoint)
    rename_in_torrent(client, h, "Show", "New")
    assert client.torrent(h).files == {"New/film": 7}
    assert client.files(h) == {"New/film": 7}
    destination = tmp_path / "done"
    move_torrent(client, h, destination)
    assert client.torrent(h).content_path == destination / "New"
    assert rpc.torrents[h.upper()]["d.directory"] == "/seed/done/New"
    assert (destination / "New" / "film").read_bytes() == b"fixture"


def test_utorrent_relocation_requires_matching_cached_metadata_before_it_stops(tmp_path):
    from torrentlinker.paths import MappedStorageClient, PathMapper
    from torrentlinker.storage_moves import metadata

    first, second = tmp_path / "first", tmp_path / "second"
    first.write_bytes(b"first")
    second.write_bytes(b"second")
    original, unrelated = make_torrent(first), make_torrent(second)
    raw = utorrent_for(WebUI())
    key = raw.add(original, "C:\\Downloads\\Old", [])
    for data in (None, unrelated):
        client = MappedStorageClient(raw, PathMapper([]), lambda _, data=data: data)
        with pytest.raises(StorageMoveError, match="original .torrent"):
            metadata(client, key)
    client = MappedStorageClient(raw, PathMapper([]), lambda _: original)
    assert metadata(client, key) == original
    with pytest.raises(UtorrentError, match="does not match"):
        raw.repoint(key, "C:\\Downloads\\New", unrelated)
    assert raw.torrent(key).save_path == Path("C:\\Downloads\\Old")


def test_native_move_without_disk_change_is_reported_as_failed(tmp_path):
    from dataclasses import replace

    from tests.test_file_tasks import SeedClient
    from torrentlinker.file_storage import FileStorage, StorageError
    from torrentlinker.file_tasks import Tasks

    root = tmp_path / "library"
    old, new = root / "old", root / "new"
    old.mkdir(parents=True)
    new.mkdir()
    source = old / "film"
    source.write_bytes(b"fixture")
    t = Torrent("a" * 40, "film", old, {"film": 7})
    client = SeedClient(t, native=True)

    def registration_only(hash, path):
        client.torrents[hash] = replace(t, save_path=Path(path))

    client.set_location = registration_only
    data = tmp_path / "app"
    data.mkdir()
    tasks = Tasks(FileStorage(data, (root,)), threaded=False)
    info = {"hash": t.hash, "client_id": "default", "client": "fixture", "save_path": str(old)}
    with pytest.raises(StorageError, match="did not move"):
        tasks._move_in_client(source, new / "film", source, info, client, {}, lambda: False)
    assert source.read_bytes() == b"fixture" and not (new / "film").exists()


@pytest.mark.parametrize("kind", ["move", "trash"])
@pytest.mark.parametrize("with_follower", [False, True])
def test_one_sibling_of_a_multitop_torrent_cannot_move_or_unregister_it(
    tmp_path, kind, with_follower
):
    from tests.test_file_tasks import SeedClient, one
    from torrentlinker.file_annotations import seeds_of, seeds_under
    from torrentlinker.file_storage import FileStorage
    from torrentlinker.file_tasks import Tasks

    root = tmp_path / "library"
    save, destination = root / "in", root / "out"
    save.mkdir(parents=True)
    destination.mkdir()
    for name in ("film", "extra"):
        (save / name).write_text(name)
    torrents = [Torrent("a" * 40, "pair", save, {"film": 4, "extra": 5})]
    if with_follower:
        torrents.insert(0, Torrent("b" * 40, "single", save, {"film": 4}))
    clients = {t.hash: SeedClient(t, native=True) for t in torrents}
    known = seeds_of([(t.hash, t.hash, t) for t in torrents])
    data = tmp_path / "app"
    data.mkdir()
    tasks = Tasks(
        FileStorage(data, (root,)),
        seeds=lambda path: seeds_under(path, known),
        client_of=clients.get,
        threaded=False,
    )
    _, item = one(tasks, kind, save / "film", destination if kind == "move" else "")
    assert item["state"] == "failed", item
    assert all(not client.calls for client in clients.values())
    assert {p.name: p.read_text() for p in save.iterdir()} == {"film": "film", "extra": "extra"}
    assert not list(destination.iterdir())


def test_nested_torrent_top_refuses_a_different_destination_layout(tmp_path):
    from tests.test_file_tasks import SeedClient
    from torrentlinker.file_storage import FileStorage, StorageError
    from torrentlinker.file_tasks import Tasks

    root = tmp_path / "library"
    top = root / "Series" / "Season"
    top.mkdir(parents=True)
    (top / "episode").write_bytes(b"test")
    torrent = Torrent("a" * 40, "Season", root, {"Series/Season/episode": 4})
    client = SeedClient(torrent, native=True)
    data = tmp_path / "app"
    data.mkdir()
    tasks = Tasks(FileStorage(data, (root,)), threaded=False)
    with pytest.raises(StorageError, match="layout"):
        tasks._move_in_client(
            top,
            root / "destination" / "Season",
            top,
            {"save_path": str(root), "hash": torrent.hash},
            client,
            {},
            lambda: False,
        )
    assert (top / "episode").read_bytes() == b"test"
    assert not client.calls
