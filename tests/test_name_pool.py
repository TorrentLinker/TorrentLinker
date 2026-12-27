"""Thousands of release names are read outside the app's own process, and kept as they come."""

import os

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
