"""Link into the library (ADR-0035, #248): fake Torrent Clients only, never a real one."""

from __future__ import annotations

import os
from pathlib import Path

from tests.test_ranger import DUNE, World
from torrentlinker import file_tasks
from torrentlinker.domain import Torrent
from torrentlinker.file_storage import TRASH_NAME, FileStorage
from torrentlinker.library_replace import FinRule, Replacements

NAMED = "Dune (2021) [tmdbid-438631]"


def seeded_world(tmp_path: Path, link: bool) -> World:
    torrent = Torrent(
        "a" * 40, DUNE, tmp_path / "disk" / "Old", state="uploading", progress=1.0,
        files={f"{DUNE}/{DUNE}.mkv": 100, f"{DUNE}/{DUNE}.fr.srt": 1, f"{DUNE}/info.nfo": 1},
    )  # fmt: skip
    world = World(tmp_path, torrent)
    world.storage.set_link_into_library(link)
    world.organise()
    return world


def range_dune(world: World) -> dict:
    item = next(i for i in world.board.items(str(world.old)) if i.name == DUNE)
    world.queue.enqueue(
        "Ranger", "owner", [{"top": item.path, "prov": str(world.old), "kind": "film"}]
    )
    [task] = world.tasks.snapshot()
    return task["items"][0]


def test_the_switch_is_off_by_default_and_remembered(tmp_path: Path):
    world = World(tmp_path)
    assert world.storage.link_into_library() is False
    world.storage.set_link_into_library(True)
    assert world.storage.link_into_library() is True


def test_switch_off_the_torrent_moves_through_its_client(tmp_path: Path):
    world = seeded_world(tmp_path, link=False)
    assert range_dune(world)["state"] == "done"
    assert world.client.torrents["a" * 40].save_path == world.films
    assert [c[0] for c in world.client.calls].count("set_location") == 1
    assert not (world.old / DUNE).exists()


def test_switch_on_same_disk_a_hardlink_appears_and_the_torrent_is_untouched(tmp_path: Path):
    world = seeded_world(tmp_path, link=True)
    before = {p.name: p.stat().st_ino for p in (world.old / DUNE).iterdir()}
    assert range_dune(world)["state"] == "done"
    assert world.client.calls == []  # the client is never asked to move or rename
    assert world.client.torrents["a" * 40].save_path == world.old
    for name in before:  # the torrent's files are still there, same inode
        assert (world.old / DUNE / name).stat().st_ino == before[name]
    library = world.films / NAMED / f"{NAMED}.mkv"
    source = world.old / DUNE / f"{DUNE}.mkv"
    assert library.stat().st_ino == source.stat().st_ino
    assert library.stat().st_dev == source.stat().st_dev and library.stat().st_size == 100
    assert (world.films / NAMED / f"{NAMED}.fr.srt").exists()
    assert (world.films / NAMED / "info.nfo").exists()
    assert world.storage.partners(world.old / DUNE) == [world.films / NAMED]


def test_switch_on_other_disk_it_moves_through_the_client_and_never_copies(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setattr(file_tasks, "same_device", lambda a, b: False)
    world = seeded_world(tmp_path, link=True)
    from tests.test_file_tasks import SeedClient

    world.client = SeedClient(world.client.torrents["a" * 40], native=True)
    linked = []
    real = os.link
    monkeypatch.setattr(os, "link", lambda *a, **k: linked.append(a) or real(*a, **k))
    done = range_dune(world)
    assert done["state"] == "done", done["reason"]
    assert world.client.torrents["a" * 40].save_path == world.films
    assert [c[0] for c in world.client.calls].count("set_location") == 1
    assert not (world.old / DUNE).exists()
    assert linked == [] and world.storage.partners(world.old / DUNE) == []


def test_a_failed_link_removes_only_the_links_it_created(tmp_path: Path, monkeypatch):
    world = seeded_world(tmp_path, link=True)
    real, count = os.link, []

    def flaky(source, target, **kw):
        count.append(target)
        if len(count) == 2:
            raise OSError("no space")
        return real(source, target, **kw)

    monkeypatch.setattr(os, "link", flaky)
    assert range_dune(world)["state"] == "failed"
    assert not (world.films / NAMED).exists()
    assert (world.old / DUNE / f"{DUNE}.mkv").exists()


def test_the_corbeille_takes_and_gives_back_both_names(tmp_path: Path):
    root = tmp_path / "disk"
    (root / "Old" / "Dune").mkdir(parents=True)
    (root / "Films" / "Dune (2021)").mkdir(parents=True)
    source, library = root / "Old" / "Dune", root / "Films" / "Dune (2021)"
    os.link(_f(source, b"x"), library / "Dune (2021).mkv")
    storage = FileStorage(tmp_path / "data", (root,)) if (tmp_path / "data").mkdir() is None else 0
    storage.pair_names(source, library)
    alone = storage.trash(library, "owner")  # the torrent may still seed its own name
    assert not library.exists() and (source / "Dune.mkv").exists()
    storage.restore(alone["id"], "owner")
    trashed = storage.trash(library, "owner", with_partners=True)  # as Replace does
    assert not library.exists() and not source.exists()
    assert len(storage.listing()["disks"][0]["items"]) == 2
    storage.restore(trashed["id"], "owner")
    assert (library / "Dune (2021).mkv").exists() and (source / "Dune.mkv").exists()
    assert (root / TRASH_NAME).exists()
    assert storage.listing()["disks"][0]["items"] == []


def _f(folder: Path, data: bytes) -> Path:
    path = folder / "Dune.mkv"
    path.write_bytes(data)
    return path


def test_replacing_a_linked_film_removes_both_names(tmp_path: Path):
    root = tmp_path / "disk"
    source, library = root / "Old" / "Dune", root / "Films" / "Dune (2021)"
    source.mkdir(parents=True)
    library.mkdir(parents=True)
    os.link(_f(source, b"x"), library / "Dune (2021).mkv")
    (tmp_path / "data").mkdir()
    storage = FileStorage(tmp_path / "data", (root,))
    storage.pair_names(source / "Dune.mkv", library / "Dune (2021).mkv")
    replacements = Replacements(tmp_path / "data", storage)

    from tests.fake_qbit import FakeQbit

    old, new = "a" * 40, "b" * 40
    better = root / "New.mkv"
    client = FakeQbit(
        by_hash={
            old: Torrent(old, "Dune", source, files={"Dune.mkv": 1}, state="uploading"),
            new: Torrent(new, "New", root, files={better.name: 6}, state="uploading"),
        }
    )
    replacements.start(
        "default", "film-1", new_hash=new, old_hash=old,
        old_paths=[library / "Dune (2021).mkv"], replace=True, wait=False, rule=FinRule(),
        actor="owner",
    )  # fmt: skip
    replacements.tick(client, "default")
    assert replacements.runs()[0]["state"] == "downloading"
    assert (library / "Dune (2021).mkv").samefile(source / "Dune.mkv")
    assert not client.removed
    better.write_bytes(b"better")
    replacements.tick(client, "default")
    [done] = replacements.runs()
    assert done["state"] == "done", done["error"]
    published = Path(done["new_library_file"])
    assert published.parent == library and published.samefile(better)
    assert client.removed == [(old, False)]
    assert not (library / "Dune (2021).mkv").exists() and not (source / "Dune.mkv").exists()


def _linked(tmp_path: Path):
    world = seeded_world(tmp_path, link=True)
    done = range_dune(world)
    assert done["state"] == "done" and done["undo"], done
    return world, done


def test_undoing_a_link_removes_the_library_names_and_leaves_the_torrent_untouched(tmp_path: Path):
    world, done = _linked(tmp_path)
    before = {p.name: p.stat().st_ino for p in (world.old / DUNE).iterdir()}
    world.tasks.undo_operation(done["operation"], "owner")
    assert not (world.films / NAMED).exists()
    assert {p.name: p.stat().st_ino for p in (world.old / DUNE).iterdir()} == before
    assert world.client.calls == [] and world.storage.partners(world.old / DUNE) == []


def test_undo_refuses_when_a_library_name_became_another_file(tmp_path: Path):
    import pytest

    from torrentlinker.file_storage import StorageError

    world, done = _linked(tmp_path)
    name = world.films / NAMED / f"{NAMED}.mkv"
    name.unlink()
    name.write_bytes(b"a different file")
    with pytest.raises(StorageError, match="a changé depuis le rangement"):
        world.tasks.undo_operation(done["operation"], "owner")
    assert name.read_bytes() == b"a different file"
    assert (world.films / NAMED / "info.nfo").exists()  # nothing was removed
