"""A whole seeded release keeps its original client layout while Ranger organises the media."""

import errno
import json
import multiprocessing
import os
from pathlib import Path

import pytest

from tests.test_ranger import DUNE, World
from tests.torrents import make_torrent
from torrentlinker.domain import PathMapping, Torrent
from torrentlinker.file_annotations import seeds_of, seeds_under
from torrentlinker.file_tasks import Tasks
from torrentlinker.paths import MappedStorageClient, PathMapper
from torrentlinker.ranger import RangerQueue
from torrentlinker.torrent_meta import read_torrent

PRETTY = "Dune (2021) [tmdbid-438631]"


class Registration:
    """A stopped-repoint client with distinct app/client paths and persistent registration."""

    requires_disk_renames = True

    def __init__(self, world, classic):
        self.client_name = "µTorrent Classic" if classic else "rTorrent"
        self.needs_repoint_metadata = classic
        self.can_rename_torrent_folder = not classic
        self.root = world.root
        self.original = "/client/Old"
        self.data = make_torrent(world.old / DUNE)
        self.meta = read_torrent(self.data)
        self.expected = {name: (world.old / name).read_bytes() for name in self.meta.files}
        self.statefile = world.data / "disposable-client.json"
        self.change(path=self.original, running=True, checked=self.original, progress=1)
        self.rechecks = []
        self.checking = False
        self.fault = ""

    @property
    def state(self):
        return json.loads(self.statefile.read_text())

    def change(self, **fields):
        state = self.state if self.statefile.exists() else {}
        self.statefile.write_text(json.dumps({**state, **fields}))

    def local(self, client_path):
        return self.root / Path(client_path).relative_to("/client")

    def files_at(self, remote):
        result = {}
        for name in self.expected:
            path = self.local(remote) / name
            if path.is_symlink():
                path = self.local(os.readlink(path))
            result[name] = path.read_bytes()
        return result

    def torrent(self, key, with_files=True):
        assert key == self.meta.infohash
        state = self.state
        checking, self.checking = self.checking, False
        return Torrent(
            key,
            DUNE,
            Path(state["path"]),
            self.meta.files if with_files else {},
            state="checkingUP" if checking else ("uploading" if state["running"] else "stoppedUP"),
            progress=state["progress"],
        )

    def pause(self, key):
        self.change(running=False)

    def repoint(self, key, save, data=None, folder=None):
        assert not self.state["running"]
        assert not self.needs_repoint_metadata or data == self.data
        if self.fault == "before":
            os._exit(72)  # The disposable worker dies without Python unwinding the transaction.
        self.change(path=save, checked=None)
        if self.fault == "after":
            os._exit(72)

    def recheck(self, key):
        save = self.state["path"]
        self.rechecks.append(save)
        complete = self.files_at(save) == self.expected
        if self.fault == "reject_destination" and save != self.original:
            complete = False
        self.change(progress=int(complete), checked=save if complete else None)
        self.checking = True

    def start(self, key):
        assert self.state["checked"] == self.state["path"]
        assert self.files_at(self.state["path"]) == self.expected
        self.change(running=True)


class LinkedRelease:
    def __init__(self, tmp_path, classic):
        self.world = World(tmp_path)
        self.raw = Registration(self.world, classic)
        self.mapper = PathMapper([PathMapping(str(self.world.root), "/client")])
        self.client = MappedStorageClient(self.raw, self.mapper, lambda _: self.raw.data)
        self.links = self.world.root / "links"
        self.links.mkdir()
        self.world.board.seeds = self.seeds
        self.world.board.client_of = lambda _: self.client
        self.world.board.link_root_of = lambda _: str(self.links)
        self.worker()
        self.world.organise()

    def seeds(self):
        return seeds_of([("c", self.raw.client_name, self.client.torrent(self.raw.meta.infohash))])

    def worker(self):
        world = self.world
        world.tasks = Tasks(
            world.storage,
            seeds=lambda path: seeds_under(path, self.seeds()),
            client_of=lambda _: self.client,
            link_root_of=lambda _: str(self.links),
            threaded=False,
        )
        world.queue = RangerQueue(world.data, world.board, lambda: world.tasks)
        world.tasks.planner = world.queue.planner

    def enqueue(self):
        world = self.world
        world.queue.enqueue(
            "Ranger",
            "owner",
            [{"top": str(world.old / DUNE), "prov": str(world.old), "kind": "film"}],
        )

    def completed(self):
        world, raw = self.world, self.raw
        [latest, *_] = world.tasks.snapshot()
        assert latest["state"] == "done", latest["items"][0].get("reason")
        state = raw.state
        assert state["running"] and state["checked"] == state["path"] != raw.original
        directory = raw.local(state["path"])
        assert directory.is_relative_to(self.links)
        targets = {
            f"{DUNE}/{DUNE}.mkv": f"{PRETTY}.mkv",
            f"{DUNE}/{DUNE}.fr.srt": f"{PRETTY}.fr.srt",
            f"{DUNE}/info.nfo": "info.nfo",
        }
        for name, renamed in targets.items():
            link = directory / name
            assert link.is_symlink()
            target = world.films / PRETTY / renamed
            assert raw.local(os.readlink(link)) == target
            assert target.read_bytes() == raw.expected[name]
        assert not (world.old / DUNE).exists()
        assert raw.files_at(state["path"]) == raw.expected


def storage_device(monkeypatch, case, same_disk):
    link = os.link
    sources = {case.world.old / name for name in case.raw.meta.files}

    def link_in_fixture(source, target, *args, **kwargs):
        if not same_disk and Path(source) in sources:
            raise OSError(errno.EXDEV, "Cross-device link")
        return link(source, target, *args, **kwargs)

    monkeypatch.setattr("torrentlinker.ranger_links.os.link", link_in_fixture)


@pytest.mark.parametrize("classic", [False, True], ids=["rtorrent", "utorrent"])
@pytest.mark.parametrize("same_disk", [True, False], ids=["same-disk", "cross-disk"])
def test_ranger_preserves_a_mapped_multifile_seed(tmp_path, monkeypatch, classic, same_disk):
    case = LinkedRelease(tmp_path, classic)
    storage_device(monkeypatch, case, same_disk)
    original_inodes = {name: (case.world.old / name).stat().st_ino for name in case.raw.meta.files}
    case.enqueue()
    case.completed()
    folder = case.raw.local(case.raw.state["path"])
    for name, inode in original_inodes.items():
        target = case.raw.local(os.readlink(folder / name))
        assert (target.stat().st_ino == inode) == same_disk


@pytest.mark.parametrize("same_disk", [True, False])
def test_rejected_link_layout_restores_verified_seeding(tmp_path, monkeypatch, same_disk):
    case = LinkedRelease(tmp_path, classic=False)
    storage_device(monkeypatch, case, same_disk)
    case.raw.fault = "reject_destination"
    case.enqueue()
    [task] = case.world.tasks.snapshot()
    assert task["state"] == "failed"
    state = case.raw.state
    assert case.raw.rechecks[-1:] == [case.raw.original]
    assert any(path != case.raw.original for path in case.raw.rechecks)
    assert state["running"] and state["path"] == state["checked"] == case.raw.original
    assert case.raw.files_at(state["path"]) == case.raw.expected
    assert not (case.world.films / PRETTY).exists()


@pytest.mark.skipif(
    "fork" not in multiprocessing.get_all_start_methods(), reason="POSIX crash fixture"
)
@pytest.mark.parametrize("phase", ["before", "after"])
def test_restart_finishes_a_multifile_seed_around_repoint(tmp_path, phase):
    case = LinkedRelease(tmp_path, classic=False)
    case.raw.fault = phase
    process = multiprocessing.get_context("fork").Process(target=case.enqueue)
    process.start()
    process.join(15)
    if process.is_alive():
        process.kill()
        process.join()
    assert process.exitcode == 72, "the worker must reach the requested interruption point"
    assert (case.raw.state["path"] == case.raw.original) == (phase == "before")
    case.raw.fault = ""
    case.worker()
    assert case.world.queue.resume() == 1
    case.completed()


@pytest.mark.skipif(
    "fork" not in multiprocessing.get_all_start_methods(), reason="POSIX crash fixture"
)
@pytest.mark.parametrize(
    "after_trash", [False, True], ids=["after-verification", "after-first-trash"]
)
@pytest.mark.parametrize("changed_client", [False, True], ids=["unchanged", "externally-repointed"])
def test_restart_checks_the_verified_registration_before_trashing_more_originals(
    tmp_path, after_trash, changed_client
):
    case = LinkedRelease(tmp_path, classic=False)
    trash = case.world.storage.trash

    def interrupt_cleanup():
        def stop_at_trash(path, actor, reason=""):
            assert reason.startswith("Ranger ")
            if after_trash:
                trash(path, actor, reason)
            os._exit(73)

        case.world.storage.trash = stop_at_trash
        case.enqueue()

    process = multiprocessing.get_context("fork").Process(target=interrupt_cleanup)
    process.start()
    process.join(15)
    if process.is_alive():
        process.kill()
        process.join()
    assert process.exitcode == 73
    state = case.raw.state
    assert state["checked"] == state["path"] != case.raw.original
    remaining = {n for n in case.raw.expected if (case.world.old / n).exists()}
    assert len(remaining) == len(case.raw.expected) - int(after_trash)
    if changed_client:
        case.raw.change(path=case.raw.original, running=False, checked=None)
    case.worker()
    assert case.world.queue.resume() == 1
    if changed_client:
        assert case.world.tasks.snapshot()[0]["state"] == "failed"
        assert all((case.world.old / n).read_bytes() == case.raw.expected[n] for n in remaining)
        assert case.raw.files_at(state["path"]) == case.raw.expected
    else:
        case.completed()
