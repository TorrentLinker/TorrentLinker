"""Figures for the Activité page: what is happening, how the week went, what needs a look.

Plain data only, like `profile_overview`: the page formats and draws it. A figure the
server cannot read is None, shown as "—", never a wrong zero. Daily records start the day
this ships; a figure that needs them says since when it has been collected.
"""

from __future__ import annotations

import sqlite3
import statistics
import threading
import time
from collections.abc import Iterable, Sequence
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from torrentlinker.sqlite_support import concurrent

PERIODS = (7, 30)


def window(today: date, span: int) -> tuple[list[str], list[str]]:
    """The `span` days ending today, and the `span` days before them, oldest first."""
    days = [(today - timedelta(days=n)).isoformat() for n in range(2 * span - 1, -1, -1)]
    return days[span:], days[:span]


def day_start(day: str) -> float:
    return time.mktime(date.fromisoformat(day).timetuple())


def day_of(stamp: float) -> str:
    return date.fromtimestamp(stamp).isoformat()


class DailyRecords:
    """One number per day per named metric, for what has no history of its own."""

    def __init__(self, path: Path) -> None:
        self.lock = threading.Lock()
        self.db = concurrent(sqlite3.connect(path, check_same_thread=False))
        with self.db:
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS daily "
                "(day TEXT NOT NULL, metric TEXT NOT NULL, value REAL NOT NULL, "
                "PRIMARY KEY(day, metric))"
            )

    def record(self, day: str, metric: str, value: float) -> None:
        with self.lock, self.db:
            self.db.execute(
                "INSERT INTO daily VALUES (?,?,?) ON CONFLICT(day, metric) "
                "DO UPDATE SET value=excluded.value",
                (day, metric, value),
            )

    def series(self, metric: str, days: Sequence[str]) -> list[float | None]:
        with self.lock:
            found = dict(
                self.db.execute(
                    "SELECT day, value FROM daily WHERE metric=? AND day BETWEEN ? AND ?",
                    (metric, days[0], days[-1]),
                ).fetchall()
            )
        return [found.get(d) for d in days]

    def first_day(self, metric: str) -> str | None:
        with self.lock:
            return self.db.execute(
                "SELECT min(day) FROM daily WHERE metric=?", (metric,)
            ).fetchone()[0]


def forward_fill(values: Iterable[float | None], seed: float | None = None) -> list[float | None]:
    """Each day carries the last value known before it (a counter read once a day)."""
    last, filled = seed, []
    for value in values:
        last = value if value is not None else last
        filled.append(last)
    return filled


def increments(levels: Sequence[float | None]) -> list[float]:
    """Per-day gain of a cumulative counter, never negative; an unknown day gains zero."""
    result, last = [], None
    for level in levels:
        result.append(max(0.0, level - last) if level is not None and last is not None else 0.0)
        last = level if level is not None else last
    return result


def known_levels(values: Sequence[float | None]) -> int:
    return sum(1 for v in values if v is not None)


def indicator(
    key: str,
    value: float | None,
    kind: str = "number",
    *,
    delta: float | None = None,
    delta_kind: str | None = None,
    compare: str = "previous",
    good: int = 1,
    facts: dict[str, Any] | None = None,
    spark: Sequence[float] | None = None,
    since: str | None = None,
    items: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """One card, without words: the page names `key` and phrases `facts` in the reader's
    language. `kind` says how to format `value` (bytes, number, ratio, percent, text);
    `compare` whether `delta` is against the previous period or the change over this one;
    `good` is +1 when a rise is good news, -1 when it is bad. A card whose trend needs
    history gives `since` (when collecting began) instead of `spark` until two days exist."""
    return {
        "key": key,
        "value": value,
        "kind": kind,
        "delta": delta,
        "delta_kind": delta_kind or kind,
        "compare": compare,
        "good": good,
        "facts": facts or {},
        "spark": list(spark) if spark is not None else None,
        "since": since,
        "items": items,
    }


def change(current: float | None, previous: float | None) -> float | None:
    return current - previous if current is not None and previous is not None else None


def percent_change(current: float, previous: float) -> float | None:
    return (current - previous) / previous * 100 if previous else None


def median(values: Sequence[float]) -> float | None:
    return statistics.median(values) if values else None


def days_until_full(
    free: Sequence[float | None], stamps: Sequence[str], current: float | None
) -> float | None:
    """Days before the disk fills at the pace it has lost space over the recorded days;
    None when it is not shrinking or fewer than two days were recorded."""
    points = [(d, v) for d, v in zip(stamps, free, strict=True) if v is not None]
    if len(points) < 2 or current is None:
        return None
    elapsed = (date.fromisoformat(points[-1][0]) - date.fromisoformat(points[0][0])).days
    lost = points[0][1] - points[-1][1]
    if elapsed <= 0 or lost <= 0:
        return None
    return current / (lost / elapsed)
