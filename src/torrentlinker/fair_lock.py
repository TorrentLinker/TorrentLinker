"""A re-entrant lock that hands itself to its waiters in the order they arrived.

`threading.RLock` is not fair: a thread that releases it and asks again straight away
usually wins it back before a woken waiter is even scheduled. Several threads that each take
the lock a few hundred times in a row (a listing building a row per item) can therefore keep
one short request waiting for seconds, although each hold lasts microseconds. Here the lock
passes to the longest waiter on release, so a short request waits for the holds queued ahead
of it and no longer.
"""

from __future__ import annotations

import threading
from collections import deque


class FairRLock:
    def __init__(self) -> None:
        self._mutex = threading.Lock()
        self._owner: int | None = None
        self._count = 0
        self._waiting: deque[tuple[int, threading.Lock]] = deque()

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        me = threading.get_ident()
        with self._mutex:
            if self._owner == me:
                self._count += 1
                return True
            if self._owner is None and not self._waiting:
                self._owner, self._count = me, 1
                return True
            if not blocking:
                return False
            turn = threading.Lock()
            turn.acquire()
            entry = (me, turn)
            self._waiting.append(entry)
        if turn.acquire(timeout=timeout if blocking and timeout >= 0 else -1):
            return True  # release() made this thread the owner before waking it
        with self._mutex:
            try:
                self._waiting.remove(entry)
            except ValueError:
                return True  # the lock was handed over as the wait timed out
        return False

    def release(self) -> None:
        with self._mutex:
            if self._owner != threading.get_ident():
                raise RuntimeError("cannot release an un-acquired lock")
            self._count -= 1
            if self._count:
                return
            if self._waiting:
                self._owner, turn = self._waiting.popleft()
                self._count = 1
                turn.release()
            else:
                self._owner = None

    def owned(self) -> bool:
        return self._owner == threading.get_ident()

    def __enter__(self) -> bool:
        return self.acquire()

    def __exit__(self, *exc: object) -> None:
        self.release()
