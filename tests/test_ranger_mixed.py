"""One native client moves the release; its other registration retains the torrent names."""

import json
import multiprocessing
from pathlib import Path

import pytest

from tests.test_ranger import DUNE, World
from tests.test_ranger_link_transaction import PRETTY, LinkedRelease, Registration
from torrentlinker.domain import PathMapping, Torrent
from torrentlinker.file_annotations import seeds_of, seeds_under
from torrentlinker.file_tasks import Tasks
from torrentlinker.paths import MappedStorageClient, PathMapper
from torrentlinker.ranger import RangerQueue


class Native:
    client_name = "qBittorrent"

    def __init__(self, world, seed):
        self.seed = seed
        self.statefile = world.data / "native-client.json"
        names = {name: name for name in seed.expected}
        self.set_state(dict(save=seed.original, names=names, running=True, checked=True, calls=[]))
        self.checking = False

    @property
    def state(self):
        return json.loads(self.statefile.read_text())

    def set_state(self, state):
        self.statefile.write_text(json.dumps(state))

    def contents(self, state):
        return {
            old: (self.seed.local(state["save"]) / name).read_bytes()
            for old, name in state["names"].items()
        }

    def torrent(self, key, with_files=True):
        assert key == self.seed.meta.infohash
        state = self.state
        checking, self.checking = self.checking, False
        return Torrent(
            key,
            DUNE,
            Path(state["save"]),
            {name: len(self.seed.expected[old]) for old, name in state["names"].items()}
            if with_files
            else {},
            state="checkingUP" if checking else ("uploading" if state["running"] else "stoppedUP"),
            progress=1,
        )

    @staticmethod
    def move(source, target, save):
        assert source.exists() and not target.exists()
        target.parent.mkdir(parents=True, exist_ok=True)
        source.rename(target)
        parent = source.parent
        while parent != save and not any(parent.iterdir()):
            parent.rmdir()
            parent = parent.parent

    def set_location(self, key, path):
        state = self.state
        save = self.seed.local(state["save"])
        for name in state["names"].values():
            self.move(save / name, self.seed.local(path) / name, save)
        state["calls"].append(["move", state["save"], path])
        state.update(save=path, checked=False)
        self.set_state(state)

    def rename_file(self, key, old, new):
        state = self.state
        save = self.seed.local(state["save"])
        self.move(save / old, save / new, save)
        for original, name in state["names"].items():
            if Path(name).is_relative_to(old):
                state["names"][original] = str(Path(new) / Path(name).relative_to(old))
        state["calls"].append(["rename", old, new])
        state["checked"] = False
        self.set_state(state)

    def pause(self, key):
        self.set_state({**self.state, "running": False})

    def recheck(self, key):
        state = self.state
        assert self.contents(state) == self.seed.expected
        state["calls"].append(["verified", state["save"]])
        self.set_state({**state, "checked": True})
        self.checking = True

    def start(self, key):
        state = self.state
        assert self.contents(state) == self.seed.expected
        self.set_state({**state, "running": True})


class MixedRelease(LinkedRelease):
    def __init__(self, tmp_path):
        self.world = World(tmp_path)
        self.raw = Registration(self.world, classic=False)
        self.native = Native(self.world, self.raw)
        self.links = self.world.root / "links"
        self.links.mkdir()
        mapper = PathMapper([PathMapping(str(self.world.root), "/client")])
        self.clients = {
            "native": MappedStorageClient(self.native, mapper),
            "secondary": MappedStorageClient(self.raw, mapper),
        }
        self.world.board.seeds = self.seeds
        self.world.board.client_of = self.clients.__getitem__
        self.world.board.link_root_of = self.link_root
        self.worker()
        self.world.organise()

    def link_root(self, identifier):
        return str(self.links) if identifier == "secondary" else ""

    def seeds(self):
        return seeds_of(
            [
                (cid, client.client_name, client.torrent(self.raw.meta.infohash))
                for cid, client in self.clients.items()
            ]
        )

    def worker(self):
        self.world.tasks = Tasks(
            self.world.storage,
            seeds=lambda path: seeds_under(path, self.seeds()),
            client_of=self.clients.__getitem__,
            link_root_of=self.link_root,
            threaded=False,
        )
        self.world.queue = RangerQueue(self.world.data, self.world.board, lambda: self.world.tasks)
        self.world.tasks.planner = self.world.queue.planner

    def completed(self):
        super().completed()
        state = self.native.state
        assert state["running"] and state["checked"] and state["save"] == "/client/Films"
        assert self.native.contents(state) == self.raw.expected
        assert set(state["names"].values()) == {
            f"{PRETTY}/{PRETTY}.mkv",
            f"{PRETTY}/{PRETTY}.fr.srt",
            f"{PRETTY}/info.nfo",
        }
        writes = [call for call in state["calls"] if call[0] in {"move", "rename"}]
        assert writes[0] == ["move", self.raw.original, "/client/Films"]
        assert sum(call[0] == "move" for call in writes) == 1


def test_mixed_clients_range_a_shared_release_once(tmp_path):
    case = MixedRelease(tmp_path)
    case.enqueue()
    case.completed()


def test_mixed_clients_restore_both_original_registrations_when_secondary_rejects(tmp_path):
    case = MixedRelease(tmp_path)
    case.raw.fault = "reject_destination"
    case.enqueue()
    [task] = case.world.tasks.snapshot()
    assert task["state"] == "failed"
    assert any(where != case.raw.original for where in case.raw.rechecks)
    assert case.raw.rechecks[-1] == case.raw.original
    secondary, native = case.raw.state, case.native.state
    assert secondary["checked"] == secondary["path"] == native["save"] == case.raw.original
    assert secondary["running"] and native["running"] and native["checked"]
    assert all(original == current for original, current in native["names"].items())
    assert case.native.contents(native) == case.raw.files_at(secondary["path"]) == case.raw.expected
    assert not (case.world.films / PRETTY).exists()


@pytest.mark.skipif(
    "fork" not in multiprocessing.get_all_start_methods(), reason="POSIX crash fixture"
)
def test_mixed_clients_resume_after_secondary_repoint_without_moving_native_bytes_twice(tmp_path):
    case = MixedRelease(tmp_path)
    case.raw.fault = "after"
    process = multiprocessing.get_context("fork").Process(target=case.enqueue)
    process.start()
    process.join(15)
    if process.is_alive():
        process.kill()
        process.join()
    assert process.exitcode == 72
    assert (
        case.native.state["save"] == "/client/Films" and case.raw.state["path"] != case.raw.original
    )
    case.raw.fault = ""
    case.worker()
    assert case.world.queue.resume() == 1
    case.completed()


def _inverse(case):
    from torrentlinker.ranger_mixed_undo import undo_mixed

    [task] = case.world.tasks.snapshot()
    item = case.world.storage.undo_item(task["items"][0]["operation"])
    return undo_mixed(case.world.tasks, item, "owner")


def test_mixed_inverse_restores_both_original_layouts(tmp_path):
    case = MixedRelease(tmp_path)
    case.enqueue()
    case.completed()
    assert _inverse(case) == str(case.world.old / DUNE)
    state = case.native.state
    assert state["save"] == case.raw.state["path"] == case.raw.original
    assert all(old == new for old, new in state["names"].items())
    assert case.native.contents(state) == case.raw.files_at(case.raw.original) == case.raw.expected
    assert state["checked"] and case.raw.state["checked"] == case.raw.original
    assert not list(case.links.iterdir())


def test_failed_mixed_inverse_restores_verified_library_seeding(tmp_path, monkeypatch):
    from torrentlinker.file_storage import StorageError

    case = MixedRelease(tmp_path)
    case.enqueue()
    case.completed()
    original_recheck = case.raw.recheck

    def reject_original(key):
        original_recheck(key)
        if case.raw.state["path"] == case.raw.original:
            case.raw.change(progress=0, checked=None)

    monkeypatch.setattr(case.raw, "recheck", reject_original)
    with pytest.raises(StorageError, match="library registration was restored"):
        _inverse(case)
    assert case.native.state["save"] == "/client/Films" and case.native.state["checked"]
    assert case.native.contents(case.native.state) == case.raw.expected
    state = case.raw.state
    assert state["running"] and state["checked"] == state["path"] != case.raw.original
    assert case.raw.files_at(state["path"]) == case.raw.expected


def test_new_layout_owner_blocks_mixed_inverse_before_client_mutation(tmp_path):
    from torrentlinker.file_storage import StorageError

    case = MixedRelease(tmp_path)
    case.enqueue()
    case.completed()
    state = case.native.state
    secondary = case.raw.state
    layout = case.raw.local(secondary["path"])
    seeds = case.world.tasks.seeds

    def include_new_owner(path):
        found = seeds(path)
        if path == layout:
            found.append((layout, {"client_id": "third", "hash": "b" * 40}))
        return found

    case.world.tasks.seeds = include_new_owner
    with pytest.raises(StorageError, match="Another torrent"):
        _inverse(case)
    assert case.native.state == state
    assert case.raw.state == secondary
    assert case.raw.files_at(secondary["path"]) == case.raw.expected
