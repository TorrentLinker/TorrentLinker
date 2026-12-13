"""Restart mixed-client Ranger in the gap between a physical RPC and its acknowledgment."""

import multiprocessing
import os

import pytest

from tests.test_ranger_mixed import MixedRelease

pytestmark = pytest.mark.skipif(
    "fork" not in multiprocessing.get_all_start_methods(), reason="POSIX crash fixture"
)


def lose_acknowledgment(case, method, *, reverse=False):
    def child():
        original = getattr(case.native, method)

        def interrupted(key, *args):
            original(key, *args)
            if not reverse or args[-1] in case.raw.expected:
                os._exit(73)

        setattr(case.native, method, interrupted)
        if reverse:
            case.raw.fault = "reject_destination"
        case.enqueue()

    process = multiprocessing.get_context("fork").Process(target=child)
    process.start()
    process.join(15)
    if process.is_alive():
        process.kill()
        process.join()
    assert process.exitcode == 73
    storage = case.world.storage
    [(key,)] = storage._db.execute("SELECT id FROM ranger_links").fetchall()
    return storage.ranger_checkpoint(key)["native"]


@pytest.mark.parametrize(("method", "cursor"), [("set_location", 0), ("rename_file", 1)])
def test_restart_after_native_rpc_before_cursor_commit(tmp_path, method, cursor):
    case = MixedRelease(tmp_path)
    checkpoint = lose_acknowledgment(case, method)
    assert checkpoint["cursor"] == cursor
    assert checkpoint["pending"] == [cursor, cursor + 1]
    assert case.native.state["save"] == "/client/Films"
    assert sum(call[0] == "rename" for call in case.native.state["calls"]) == cursor

    case.worker()
    assert case.world.queue.resume() == 1
    case.completed()
    writes = [tuple(call) for call in case.native.state["calls"] if call[0] == "rename"]
    assert len(writes) == len(set(writes)) == len(case.raw.expected)


def test_restart_after_reverse_rename_before_cursor_commit(tmp_path):
    case = MixedRelease(tmp_path)
    checkpoint = lose_acknowledgment(case, "rename_file", reverse=True)
    cursor = checkpoint["cursor"]
    assert checkpoint["pending"] == [cursor, cursor - 1]
    assert sum(old == new for old, new in case.native.state["names"].items()) == 1

    case.worker()
    assert case.world.queue.resume() == 1
    [task] = case.world.tasks.snapshot()
    assert task["state"] == "failed"
    native, secondary = case.native.state, case.raw.state
    assert native["running"] and native["checked"] and secondary["running"]
    assert native["save"] == secondary["path"] == secondary["checked"] == case.raw.original
    assert all(old == new for old, new in native["names"].items())
    assert case.native.contents(native) == case.raw.files_at(secondary["path"]) == case.raw.expected
    writes = [tuple(call) for call in native["calls"] if call[0] in {"move", "rename"}]
    assert len(writes) == len(set(writes)) == 2 * (1 + len(case.raw.expected))
