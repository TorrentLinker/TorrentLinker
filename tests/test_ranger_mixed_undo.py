"""Journal undo for a release shared by native-moving and repoint-only clients."""

import multiprocessing

import pytest

from tests.test_ranger_mixed import MixedRelease
from torrentlinker.file_storage import StorageError


def forward(tmp_path):
    case = MixedRelease(tmp_path)
    case.enqueue()
    case.completed()
    [task] = case.world.tasks.snapshot()
    operation = task["items"][0]["operation"]
    assert case.world.storage.undo_item(operation)["undo"]["ranger_mixed"]
    case.worker()
    return case, operation


def assert_original(case):
    follower, primary = case.raw.state, case.native.state
    assert follower["running"] and primary["running"]
    assert primary["checked"] and follower["checked"] == follower["path"]
    assert primary["save"] == follower["path"] == case.raw.original
    assert all(name == original for original, name in primary["names"].items())
    assert (
        case.native.contents(primary) == case.raw.files_at(case.raw.original) == case.raw.expected
    )


def test_mixed_journal_undo_checks_every_path_before_moving(tmp_path):
    case, operation = forward(tmp_path)
    layout = case.raw.local(case.raw.state["path"])
    before = case.native.state["calls"]
    undo = case.world.tasks.undo_operation
    with pytest.raises(StorageError):
        undo(operation, "member", lambda path: path.suffix != ".srt")
    assert case.native.state["calls"] == before
    original = case.world.old / next(iter(case.raw.expected))
    original.parent.mkdir(parents=True, exist_ok=True)
    original.write_bytes(b"independent file")
    with pytest.raises(StorageError):
        undo(operation, "owner")
    assert original.read_bytes() == b"independent file" and case.native.state["calls"] == before
    original.unlink()
    original.parent.rmdir()
    undo(operation, "owner")
    assert_original(case)
    assert not layout.exists()
    assert (
        next(row for row in case.world.storage.journal() if row["id"] == operation)["state"]
        == "undone"
    )


def test_mixed_journal_undo_compensates_follower_failure_and_retries(tmp_path, monkeypatch):
    case, operation = forward(tmp_path)
    layout = case.raw.local(case.raw.state["path"])
    recheck = case.raw.recheck

    def reject_original(key):
        if case.raw.state["path"] == case.raw.original:
            raise StorageError("fixture rejected original registration")
        recheck(key)

    with monkeypatch.context() as patch:
        patch.setattr(case.raw, "recheck", reject_original)
        with pytest.raises(StorageError, match="fixture rejected original registration"):
            case.world.tasks.undo_operation(operation, "owner")
    assert case.raw.state["running"] and case.native.state["running"]
    assert case.raw.local(case.raw.state["path"]) == layout
    assert (
        case.native.contents(case.native.state)
        == case.raw.files_at(case.raw.state["path"])
        == case.raw.expected
    )
    assert case.world.storage.undo_item(operation)
    case.worker()
    case.world.tasks.undo_operation(operation, "owner")
    assert_original(case)
    assert not layout.exists()


def test_mixed_undo_preserves_layout_acquired_by_another_torrent(tmp_path):
    case, operation = forward(tmp_path)
    tasks = case.world.tasks
    layout = case.raw.local(case.raw.state["path"])
    seeds = tasks.seeds

    def with_new_owner(path):
        found = list(seeds(path))
        if path == layout:
            found.append((layout, {"client_id": "third", "hash": "c" * 40}))
        return found

    tasks.seeds = with_new_owner
    before = case.native.state["calls"]
    with pytest.raises(StorageError):
        tasks.undo_operation(operation, "owner")
    assert case.native.state["calls"] == before
    assert case.raw.files_at(case.raw.state["path"]) == case.raw.expected
    assert case.world.storage.undo_item(operation)


@pytest.mark.skipif(
    "fork" not in multiprocessing.get_all_start_methods(), reason="POSIX crash fixture"
)
def test_mixed_inverse_resumes_after_follower_changed_path(tmp_path):
    case, operation = forward(tmp_path)
    layout = case.raw.local(case.raw.state["path"])
    case.raw.fault = "after"
    process = multiprocessing.get_context("fork").Process(
        target=case.world.tasks.undo_operation, args=(operation, "owner")
    )
    process.start()
    process.join(15)
    if process.is_alive():
        process.kill()
        process.join()
    assert process.exitcode == 72
    assert case.raw.state["path"] == case.native.state["save"] == case.raw.original
    before = [call for call in case.native.state["calls"] if call[0] in {"move", "rename"}]
    case.raw.fault = ""
    case.worker()
    case.world.tasks.undo_operation(operation, "owner")
    assert_original(case)
    assert [c for c in case.native.state["calls"] if c[0] in {"move", "rename"}] == before
    assert not layout.exists()


def test_mixed_undo_retains_layout_if_another_torrent_registers_during_recheck(tmp_path):
    case, operation = forward(tmp_path)
    tasks = case.world.tasks
    layout = case.raw.local(case.raw.state["path"])
    seeds = tasks.seeds

    def acquired_during_undo(path):
        found = list(seeds(path))
        if path == layout and case.raw.state["path"] == case.raw.original:
            found.append((layout, {"client_id": "late", "hash": "d" * 40}))
        return found

    tasks.seeds = acquired_during_undo
    with pytest.raises(StorageError):
        tasks.undo_operation(operation, "owner")
    assert_original(case)
    assert all((layout / name).is_symlink() for name in case.raw.expected)
    assert case.world.storage.undo_item(operation)
    case.worker()
    case.world.tasks.undo_operation(operation, "owner")
    assert not layout.exists()


@pytest.mark.parametrize("interrupt", [False, True])
def test_two_native_registrations_only_move_the_payload_once(tmp_path, interrupt):
    from pathlib import Path

    from tests.test_ranger_link_transaction import Registration
    from torrentlinker.domain import PathMapping
    from torrentlinker.paths import MappedStorageClient, PathMapper

    case = MixedRelease(tmp_path)
    follower = case.raw
    follower.can_move_from_empty_layout = True
    follower.repoint = None
    calls = []

    def relocate(key, target):
        old = follower.local(follower.state["path"])
        assert not any(
            (old / name).exists() or (old / name).is_symlink() for name in follower.expected
        )
        assert follower.files_at(target) == follower.expected
        if calls:
            # Deluge removes its old torrent directory as it adopts the original root.
            for subdir in sorted((p for p in old.rglob("*") if p.is_dir()), reverse=True):
                subdir.rmdir()
        calls.append(target)
        Registration.repoint(follower, key, target)

    follower.set_location = relocate
    case.clients["secondary"] = MappedStorageClient(
        follower, PathMapper([PathMapping(str(case.world.root), "/client")])
    )
    if interrupt:
        follower.fault = "reject_destination"
    case.enqueue()
    if interrupt:
        assert case.world.tasks.snapshot()[0]["state"] == "failed"
    else:
        case.completed()
        op = case.world.tasks.snapshot()[0]["items"][0]["operation"]
        case.worker()
        case.world.tasks.undo_operation(op, "owner")
    assert Path(calls[0]).parent.name == "links"
    assert calls[-1] == follower.original
    assert not list(case.links.iterdir())
    assert_original(case)
