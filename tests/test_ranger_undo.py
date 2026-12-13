"""Organisation undo reopens the durable journal and validates the complete plan."""

from pathlib import Path

import pytest

from tests.test_ranger import DUNE, World
from torrentlinker.domain import Torrent
from torrentlinker.file_storage import FileStorage, StorageError
from torrentlinker.file_tasks import Tasks


def organise(world):
    world.organise()
    world.queue.enqueue(
        "Ranger", "owner", [{"top": str(world.old / DUNE), "prov": str(world.old), "kind": "film"}]
    )
    [task] = world.tasks.snapshot()
    [item] = task["items"]
    assert item["state"] == "done", item
    return item["operation"]


def files(root):
    return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize("seeded", [False, True])
def test_composite_undo_after_restart(tmp_path, seeded):
    original_names = {f"{DUNE}/{DUNE}.mkv": 100, f"{DUNE}/{DUNE}.fr.srt": 1, f"{DUNE}/info.nfo": 1}
    key = "a" * 40
    torrent = Torrent(
        key, DUNE, tmp_path / "disk" / "Old", state="uploading", progress=1, files=original_names
    )
    world = World(tmp_path, torrent if seeded else None)
    before = files(world.old)
    operation = organise(world)
    fresh = Tasks(
        FileStorage(world.data, (world.root,)),
        seeds=world.tasks.seeds,
        client_of=world.tasks.client_of,
        threaded=False,
    )
    assert next(r for r in fresh.storage.journal() if r["id"] == operation)["undoable"]
    fresh.undo_operation(operation, "owner")
    assert files(world.old) == before
    assert list(world.films.iterdir()) == []
    if seeded:
        assert world.client.torrents[key].files == original_names
        assert Path(world.client.torrents[key].save_path) == world.old


@pytest.mark.parametrize("change", ["occupied", "modified", "permission"])
def test_refuses_before_reversing_any_file(tmp_path, change):
    world = World(tmp_path)
    operation = organise(world)
    if change == "occupied":
        (world.old / DUNE).mkdir()
        (world.old / DUNE / f"{DUNE}.mkv").write_bytes(b"occupied")
    if change == "modified":
        next(world.films.rglob("*.srt")).write_bytes(b"x")
    before = files(world.root)
    with pytest.raises(StorageError):
        world.tasks.undo_operation(
            operation, "owner", allowed=lambda p: change != "permission" or p.suffix != ".srt"
        )
    assert files(world.root) == before


def test_two_disks_restore_source_and_keep_library_neighbour(tmp_path, monkeypatch):
    import tempfile

    from torrentlinker.domain import ContentKind, LibraryFolder

    other = Path("/dev/shm")
    if not other.is_dir() or other.stat().st_dev == tmp_path.stat().st_dev:
        pytest.skip("needs two disposable filesystems")
    # Exercise actual cross-device copy and undo even if this machine has less
    # than 10% free. Only this fixture changes the placement reserve.
    monkeypatch.setattr("torrentlinker.disk_report.MARGIN", 0.0)
    world = World(tmp_path)
    with tempfile.TemporaryDirectory(dir=other) as second:
        world.films = Path(second)
        world.libraries[1] = LibraryFolder(world.films, kind=ContentKind.MOVIE)
        world.storage.roots = (*world.storage.roots, world.films)
        neighbour = world.films / "neighbour.txt"
        neighbour.write_text("keep")
        before = files(world.old)
        operation = organise(world)
        fresh = Tasks(FileStorage(world.data, world.storage.roots), threaded=False)
        fresh.undo_operation(operation, "owner")
        assert files(world.old) == before
        assert {p.name for p in world.films.iterdir()} - {".corbeille"} == {neighbour.name}
        assert neighbour.read_text() == "keep"


def test_checkpointed_ranger_reopens_after_last_step_before_queue_completion(tmp_path):
    import json

    world = World(tmp_path)
    before = files(world.old)
    operation = organise(world)
    [task] = world.tasks.snapshot()
    meta = task["items"][0]["meta"]
    plan = meta["plan"]
    with world.queue._db as db:
        db.execute("UPDATE jobs SET state='running' WHERE id=?", (meta["job"],))
        db.execute(
            "UPDATE items SET state='running', plan=? WHERE job=? AND seq=?",
            (json.dumps(plan), meta["job"], meta["seq"]),
        )
    assert world.queue.resume() == 1
    [resumed] = [t for t in world.tasks.snapshot() if t["items"][0]["operation"] != operation]
    item = resumed["items"][0]
    assert item["state"] == "done", item
    fresh = Tasks(FileStorage(world.data, (world.root,)), threaded=False)
    fresh.undo_operation(item["operation"], "owner")
    assert files(world.old) == before


def test_interrupted_inverse_retries_remaining_steps_after_restart(tmp_path, monkeypatch):
    world = World(tmp_path)
    before = files(world.old)
    operation = organise(world)
    original = world.tasks._reverse_item
    steps = 0

    def fail_before_second_step(item, actor, allowed):
        nonlocal steps
        if "ranger_steps" not in item["undo"]:
            steps += 1
            if steps == 2:
                raise StorageError("client unavailable")
        return original(item, actor, allowed)

    monkeypatch.setattr(world.tasks, "_reverse_item", fail_before_second_step)
    with pytest.raises(StorageError, match="client unavailable"):
        world.tasks.undo_operation(operation, "owner")
    fresh = Tasks(FileStorage(world.data, (world.root,)), threaded=False)
    fresh.undo_operation(operation, "owner")
    assert files(world.old) == before
