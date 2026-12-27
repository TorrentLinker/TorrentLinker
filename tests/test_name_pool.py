"""Thousands of release names are read outside the app's own process, and kept as they come."""

import multiprocessing
import os
import time
from pathlib import Path

import pytest

from torrentlinker import name_pool


def where(name: str) -> tuple[str, int]:
    return name, os.getpid()


def test_many_names_are_read_in_other_processes_and_stay_in_order():
    names = [f"Film {n}" for n in range(name_pool.POOL_FROM + 1)]
    with name_pool.name_pool(len(names), where) as read:
        found = read(names)
        assert read([]) == []
    assert [name for name, _ in found] == names
    assert os.getpid() not in {pid for _, pid in found}


def test_a_few_names_start_no_process():
    with name_pool.name_pool(3, where) as read:
        assert read(["a", "b"]) == [("a", os.getpid()), ("b", os.getpid())]


def _app(pipe) -> None:
    with name_pool.name_pool(name_pool.POOL_FROM, where) as read:
        pipe.send(sorted({pid for _, pid in read(["a"] * 40)}))
        pipe.recv()  # never comes: this process is killed


@pytest.mark.skipif(not Path("/proc").is_dir(), reason="reads /proc")
def test_a_killed_app_leaves_no_worker_behind():
    context = multiprocessing.get_context("spawn")
    ours, theirs = context.Pipe()
    app = context.Process(target=_app, args=(theirs,))
    app.start()
    workers = ours.recv()
    app.kill()
    app.join()
    end = time.monotonic() + 10
    while left := [pid for pid in workers if Path(f"/proc/{pid}").exists()]:
        assert time.monotonic() < end, left
        time.sleep(0.05)
