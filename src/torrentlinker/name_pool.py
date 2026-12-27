"""Reading many release names without holding up the app.

A name costs 5 to 9 ms of regular expressions that hold the interpreter: in this process, a
Catalogue of 90,000 films made every page wait for minutes. Many names are read in processes
of their own, a few at once; a few names are read here."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import TypeVar

Parsed = TypeVar("Parsed")
POOL_FROM = 200  # names: fewer cost less than starting a process
WORKERS = 4


def _each(parse: Callable[[str], Parsed], names: list[str]) -> list[Parsed]:
    return [parse(name) for name in names]


def leave_with_the_app() -> None:
    """A worker waits on a queue it holds itself, so it would outlive an app that was killed."""
    import multiprocessing
    import threading

    app = multiprocessing.parent_process()

    def watch() -> None:
        if app is not None:
            app.join()
            os._exit(0)

    threading.Thread(target=watch, daemon=True).start()


@contextmanager
def name_pool(
    count: int, parse: Callable[[str], Parsed]
) -> Iterator[Callable[[list[str]], list[Parsed]]]:
    """`parse`, a function of a module, for lists of names; `count` is how many are coming."""
    if count < POOL_FROM:
        yield lambda names: _each(parse, names)
        return
    import multiprocessing
    from concurrent.futures import ProcessPoolExecutor

    workers = max(1, min(WORKERS, (os.cpu_count() or 1) // 2))

    def read(names: list[str]) -> list[Parsed]:
        size = -(-len(names) // workers) or 1
        parts = [names[start : start + size] for start in range(0, len(names), size)]
        return [found for part in pool.map(_each, [parse] * len(parts), parts) for found in part]

    with ProcessPoolExecutor(
        workers, mp_context=multiprocessing.get_context("spawn"), initializer=leave_with_the_app
    ) as pool:
        yield read
