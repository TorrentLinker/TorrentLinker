"""The log files: one per day in a folder, kept 14 days and 50 MB, oldest deleted first (ADR-0038).

Never log a secret. The web server's slow-request line names the route only, never the query
(a Torznab URL carries the API key); everything added to the logs keeps that discipline.
"""

from __future__ import annotations

import logging
import os
import re
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import IO

DAYS = 14
MAX_BYTES = 50 * 1024 * 1024
FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
NAME = re.compile(r"^torrentlinker-(\d{4})-(\d{2})-(\d{2})\.log$")
LINE = re.compile(
    r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),\d{3} (DEBUG|INFO|WARNING|ERROR|CRITICAL) "
    r"([\w.\-]+): (.*)$"
)
PRUNE_EVERY = 1024 * 1024  # bytes written between two checks of the folder's size


def log_files(directory: Path) -> list[tuple[date, Path]]:
    """The daily files, oldest first."""
    found = []
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return []
    for name in names:
        match = NAME.match(name)
        if match:
            try:
                found.append((date(*map(int, match.groups())), directory / name))
            except ValueError:
                continue
    return found


def folder_size(directory: Path) -> int:
    total = 0
    for _, path in log_files(directory):
        try:
            total += path.stat().st_size
        except OSError:
            pass
    return total


def prune(directory: Path, today: date, *, days: int = DAYS, max_bytes: int = MAX_BYTES) -> None:
    """Delete the files older than `days` days (today counts), then the oldest while the
    folder holds more than `max_bytes`. The file of today is never deleted, but trimmed."""
    oldest = today - timedelta(days=days - 1)
    kept = []
    for day, path in log_files(directory):
        if day < oldest:
            try:
                path.unlink()
            except OSError:
                pass
        else:
            kept.append((day, path))
    sizes = {}
    for _, path in kept:
        try:
            sizes[path] = path.stat().st_size
        except OSError:
            sizes[path] = 0
    for day, path in kept:
        if sum(sizes.values()) <= max_bytes:
            break
        if day == today:
            continue
        try:
            path.unlink()
        except OSError:
            continue
        sizes[path] = 0


class DailyFileHandler(logging.Handler):
    """Writes `torrentlinker-YYYY-MM-DD.log` (local date) in a folder and keeps it bounded."""

    def __init__(
        self,
        directory: Path,
        *,
        days: int = DAYS,
        max_bytes: int = MAX_BYTES,
        clock: Callable[[], float] = time.time,
    ):
        super().__init__()
        self.directory = Path(directory)
        self.days, self.max_bytes, self.clock = days, max_bytes, clock
        self.directory.mkdir(parents=True, exist_ok=True)
        self._day: date | None = None
        self._file: IO[str] | None = None
        self._written = 0
        self.setFormatter(logging.Formatter(FORMAT))

    def _today(self) -> date:
        return datetime.fromtimestamp(self.clock()).date()

    def _open(self, today: date) -> None:
        if self._file is not None:
            self._file.close()
        self._day = today
        path = self.directory / f"torrentlinker-{today.isoformat()}.log"
        self._file = open(path, "a", encoding="utf-8")  # noqa: SIM115 - kept open between records
        self._written = 0
        prune(self.directory, today, days=self.days, max_bytes=self.max_bytes)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            line = self.format(record) + "\n"
            self._write(line)  # `handle` holds the handler's lock
        except Exception:  # noqa: BLE001 - logging never raises into the program
            self.handleError(record)

    def _write(self, line: str) -> None:
        today = self._today()
        if self._file is None or today != self._day or not self.directory.exists():
            self.directory.mkdir(parents=True, exist_ok=True)
            self._open(today)
        assert self._file is not None
        self._file.write(line)
        self._file.flush()
        self._written += len(line)
        if self._written >= PRUNE_EVERY:
            self._written = 0
            self._bound(today)

    def _bound(self, today: date) -> None:
        prune(self.directory, today, days=self.days, max_bytes=self.max_bytes)
        assert self._file is not None
        if self._file.tell() > self.max_bytes:
            self._trim_current()

    def _trim_current(self) -> None:
        """A single day above the limit keeps its newest half."""
        assert self._file is not None
        path = Path(self._file.name)
        self._file.close()
        try:
            with open(path, "rb") as source:
                source.seek(-self.max_bytes // 2, os.SEEK_END)
                tail = source.read()
            tail = tail[tail.find(b"\n") + 1 :]
            path.write_bytes(tail)
        except OSError:
            pass
        self._file = open(path, "a", encoding="utf-8")  # noqa: SIM115

    def close(self) -> None:
        self.acquire()
        try:
            if self._file is not None:
                self._file.close()
                self._file = None
        finally:
            self.release()
        super().close()

    def reset(self) -> None:
        """Forget the open file, so the next record opens (or reopens) today's."""
        self.acquire()
        try:
            if self._file is not None:
                self._file.close()
                self._file = None
            self._day = None
        finally:
            self.release()


def setup_file_logging(directory: Path, *, stderr: bool = True) -> DailyFileHandler:
    """Send the root logger to the daily files and, when there is one, to stderr."""
    root = logging.getLogger()
    for old in [h for h in root.handlers if isinstance(h, DailyFileHandler)]:
        root.removeHandler(old)
        old.close()
    handler = DailyFileHandler(directory)
    root.addHandler(handler)
    if (
        stderr
        and sys.stderr is not None
        and not any(type(h) is logging.StreamHandler for h in root.handlers)
    ):
        stream = logging.StreamHandler()
        stream.setFormatter(logging.Formatter(FORMAT))
        root.addHandler(stream)
    if root.level == logging.NOTSET or root.level > logging.INFO:
        root.setLevel(logging.INFO)
    # httpx logs every request URL at INFO, and a Torznab URL carries the API key.
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    return handler


@dataclass(frozen=True)
class Record:
    at: float
    level: str
    logger: str
    message: str  # the first line, then any continuation lines (a traceback)


def parse(lines: list[str]) -> list[Record]:
    records: list[Record] = []
    for line in lines:
        match = LINE.match(line)
        if match:
            stamp, level, name, message = match.groups()
            try:
                at = datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S").timestamp()
            except ValueError:
                continue
            records.append(Record(at, level, name, message))
        elif records and line:
            last = records[-1]
            records[-1] = Record(last.at, last.level, last.logger, last.message + "\n" + line)
    return records


def read_records(directory: Path, *, max_bytes: int = 4 * 1024 * 1024) -> list[Record]:
    """The newest records, oldest first: the files from the newest back until `max_bytes`."""
    chunks: list[list[str]] = []
    budget = max_bytes
    for _, path in reversed(log_files(directory)):
        if budget <= 0:
            break
        try:
            size = path.stat().st_size
            with open(path, "rb") as source:
                if size > budget:
                    source.seek(size - budget)
                    source.readline()  # a cut line
                data = source.read()
        except OSError:
            continue
        budget -= len(data)
        chunks.append(data.decode("utf-8", "replace").splitlines())
    lines = [line for chunk in reversed(chunks) for line in chunk]
    return parse(lines)


def read_text(directory: Path) -> str:
    """Every kept file, oldest first, as it was written."""
    parts = []
    for _, path in log_files(directory):
        try:
            parts.append(path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            pass
    return "".join(parts)


def erase(directory: Path) -> None:
    for handler in logging.getLogger().handlers:
        if isinstance(handler, DailyFileHandler) and handler.directory == Path(directory):
            handler.reset()
    for _, path in log_files(directory):
        try:
            path.unlink()
        except OSError:
            pass
