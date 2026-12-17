"""What each thread was doing while a page was slow (ADR-0038).

A watchdog follows the requests in flight. One that runs for SLOW seconds gets one snapshot
in the log, taken while it still runs so it shows the culprit and not the end: each thread's
name and the app's own function names, outermost first. Never a local value, an argument or a
line of data. At most one snapshot per `gap` seconds, and a bounded number of threads.
"""

from __future__ import annotations

import json
import logging
import sys
import threading
import time
import uuid
from collections.abc import Callable
from types import FrameType

logger = logging.getLogger("torrentlinker.slow")
PACKAGE = "torrentlinker"
MAX_THREADS = 12
MAX_FRAMES = 8
LOCKS = ("torrentlinker.fair_lock",)
PREFIX = "Slow page snapshot "


def own_frames(frame: FrameType | None) -> list[tuple[str, str, str]]:
    """The app's own frames of a stack, outermost first: (module, qualified name, file)."""
    found: list[tuple[str, str, str]] = []
    while frame is not None:
        module = frame.f_globals.get("__name__", "")
        if module == PACKAGE or module.startswith(PACKAGE + "."):
            code = frame.f_code
            found.append((module, getattr(code, "co_qualname", code.co_name), code.co_filename))
        frame = frame.f_back
    found.reverse()
    return found


def snapshot_threads(skip: int | None = None) -> list[dict]:
    """Every thread that is inside the app's code: name, function names, innermost file."""
    names = {t.ident: t.name for t in threading.enumerate()}
    threads = []
    for ident, frame in sys._current_frames().items():
        if ident == skip:
            continue
        frames = own_frames(frame)
        if not frames:
            continue
        waiting = any(module in LOCKS for module, _, _ in frames[-2:])
        threads.append(
            {
                "thread": names.get(ident, "thread"),
                "frames": [f"{name}" for _, name, _ in frames[-MAX_FRAMES:]],
                "file": frames[-1][2].replace("\\", "/").rsplit("/", 1)[-1],
                "waiting": waiting,
            }
        )
    threads.sort(key=lambda t: (not t["waiting"], t["thread"]))
    return threads[:MAX_THREADS]


class SlowWatch:
    """Follow requests; log one snapshot for those that pass `slow` seconds, still running."""

    def __init__(
        self,
        slow: float,
        *,
        gap: float = 10.0,
        interval: float = 0.25,
        clock: Callable[[], float] = time.monotonic,
        take: Callable[[int | None], list[dict]] = snapshot_threads,
    ):
        self.slow, self.gap, self.interval, self.clock, self.take = slow, gap, interval, clock, take
        self.running: dict[str, list] = {}  # id -> [started, method, route, snapshotted]
        self.last = -gap
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.worker: threading.Thread | None = None

    def begin(self, method: str, route: str) -> str:
        identifier = uuid.uuid4().hex[:8]
        with self.lock:
            self.running[identifier] = [self.clock(), method, route, False]
            if self.worker is None:
                self.worker = threading.Thread(
                    target=self._loop, name="torrentlinker-slow-watch", daemon=True
                )
                self.worker.start()
        return identifier

    def end(self, identifier: str) -> bool:
        """Forget a request; whether its snapshot was taken."""
        with self.lock:
            entry = self.running.pop(identifier, None)
        return bool(entry and entry[3])

    def check(self) -> None:
        now = self.clock()
        with self.lock:
            late = [
                (identifier, entry)
                for identifier, entry in self.running.items()
                if not entry[3] and now - entry[0] >= self.slow
            ]
            if not late or now - self.last < self.gap:
                return
            self.last = now
            for _, entry in late:
                entry[3] = True
        body = {
            "requests": [
                {"id": i, "method": e[1], "route": e[2], "after": round(now - e[0], 1)}
                for i, e in late
            ],
            "threads": self.take(threading.get_ident()),
        }
        logger.warning("%s%s", PREFIX, json.dumps(body, ensure_ascii=False, separators=(",", ":")))

    def _loop(self) -> None:
        while not self.stop.wait(self.interval):
            try:
                self.check()
            except Exception:  # noqa: BLE001 - the watchdog never takes the app down
                logger.debug("slow watch failed", exc_info=True)

    def close(self) -> None:
        self.stop.set()
