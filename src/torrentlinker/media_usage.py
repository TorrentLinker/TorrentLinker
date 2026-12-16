"""What the Media players stream, per Member and per day, for Activité.

A player reports its state every second. Each report that finds the title playing adds the
time since the previous one, and the bytes that time stood for (the title's average bitrate,
or what the conversion really sent when the picture is transcoded), to the day's row of that
account and title. The Owner's page sums them; nothing here is estimated afterwards.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from datetime import date, datetime, timedelta
from datetime import time as clock_time
from typing import Any

# A report later than this after the previous one is a gap (a closed tab, a sleeping phone),
# not watching time.
MAX_GAP = 10.0
# A player counts as live while it reported this recently; kept equal to the live players list.
PEAK_EVERY = 5.0

SCHEMA = """
CREATE TABLE IF NOT EXISTS media_usage
    (day TEXT NOT NULL, account TEXT NOT NULL, viewer TEXT NOT NULL DEFAULT '',
    client TEXT NOT NULL, item TEXT NOT NULL, title TEXT NOT NULL DEFAULT '',
    seconds REAL NOT NULL DEFAULT 0, bytes REAL NOT NULL DEFAULT 0,
    converted REAL NOT NULL DEFAULT 0, PRIMARY KEY(day, account, viewer, client, item));
CREATE TABLE IF NOT EXISTS media_peaks (day TEXT PRIMARY KEY, streams INTEGER NOT NULL);
"""


def local_day(timestamp: float) -> str:
    return date.fromtimestamp(timestamp).isoformat()


def days_back(today: date, count: int, offset: int = 0) -> list[str]:
    """`count` days ending `offset` days before today, oldest first."""
    return [(today - timedelta(days=offset + n)).isoformat() for n in range(count - 1, -1, -1)]


class MediaUsage:
    """Mixed into MediaLibrary: needs `db`, `lock` and `session_write`."""

    # Set by the web app: the live conversion of (account, viewer, item), with its bitrate in
    # bits per second, or None when the player gets the file as it is.
    transcoding: Callable[[str, str, str], float | None] = staticmethod(lambda *_: None)

    def create_usage(self) -> None:
        with self.lock, self.db:  # type: ignore[attr-defined]
            self.db.executescript(SCHEMA)  # type: ignore[attr-defined]

    def record_usage(self, row, state: dict[str, Any], now: float | None = None) -> None:
        """Add the time and bytes since this player's last report to today's row.

        Called inside the report's write transaction, after `state` took the report."""
        now = time.time() if now is None else now
        current = state.get("current_id") or ""
        playing = bool(current) and not state.get("paused") and not state.get("ended")
        previous = state.get("sampled")
        if not playing:
            state.pop("sampled", None)
            state.pop("bitrate", None)
            state.pop("transcoding", None)
            return
        state["sampled"] = {"at": now, "item": current}
        found = self.db.execute(  # type: ignore[attr-defined]
            "SELECT size, body FROM media_items WHERE client=? AND id=?", (row["client"], current)
        ).fetchone()
        if found is None:
            return  # a preview or an item gone from the library: nothing to attribute
        converted = self.transcoding(row["account"], row["viewer"], current)
        duration = state.get("duration") or 0
        bitrate = converted if converted else (found["size"] or 0) * 8 / duration if duration else 0
        state["bitrate"] = round(bitrate)
        state["transcoding"] = converted is not None
        if not previous or previous.get("item") != current:
            return
        elapsed = min(max(now - previous["at"], 0.0), MAX_GAP)
        if elapsed <= 0:
            return
        title = json.loads(found["body"]).get("title", "")
        self.db.execute(  # type: ignore[attr-defined]
            "INSERT INTO media_usage (day, account, viewer, client, item, title, seconds, bytes, "
            "converted) VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(day, account, viewer, client, "
            "item) DO UPDATE SET seconds=seconds+excluded.seconds, bytes=bytes+excluded.bytes, "
            "converted=converted+excluded.converted, title=excluded.title",
            (
                local_day(now),
                row["account"],
                row["viewer"],
                row["client"],
                current,
                title,
                elapsed,
                bitrate / 8 * elapsed,
                elapsed if converted is not None else 0,
            ),
        )
        self.note_peak(now)

    def note_peak(self, now: float, live: int = 15) -> None:
        """Keep the day's highest number of players watching at once."""
        if now - getattr(self, "_peak_at", 0.0) < PEAK_EVERY:
            return
        self._peak_at = now
        playing = self.db.execute(  # type: ignore[attr-defined]
            "SELECT count(*) FROM media_sessions WHERE reported>=? "
            "AND json_extract(body, '$.paused')=0 AND json_extract(body, '$.current_id')<>''",
            (now - live,),
        ).fetchone()[0]
        self.db.execute(  # type: ignore[attr-defined]
            "INSERT INTO media_peaks VALUES (?,?) ON CONFLICT(day) DO UPDATE SET "
            "streams=max(streams, excluded.streams)",
            (local_day(now), playing),
        )

    def usage_by_account(self, days: list[str]) -> dict[str, dict[str, float]]:
        """Seconds and bytes streamed per account over these days, Viewers' included."""
        if not days:
            return {}
        with self.reading() as db:  # type: ignore[attr-defined]
            rows = db.execute(
                "SELECT account, sum(seconds) AS seconds, sum(bytes) AS bytes, "
                "sum(converted) AS converted FROM media_usage WHERE day BETWEEN ? AND ? "
                "GROUP BY account",
                (days[0], days[-1]),
            ).fetchall()
        return {
            r["account"]: {
                "seconds": r["seconds"],
                "bytes": r["bytes"],
                "converted": r["converted"],
            }
            for r in rows
        }

    def usage_series(self, days: list[str], column: str = "bytes") -> list[float]:
        """One total per day (zero on a day nobody streamed); `column` is bytes or seconds."""
        if column not in {"bytes", "seconds", "converted"}:
            raise ValueError("Unknown usage column.")
        with self.reading() as db:  # type: ignore[attr-defined]
            found = dict(
                db.execute(
                    f"SELECT day, sum({column}) FROM media_usage WHERE day BETWEEN ? AND ? "
                    "GROUP BY day",
                    (days[0], days[-1]),
                ).fetchall()
            )
        return [float(found.get(d, 0.0)) for d in days]

    def peak_series(self, days: list[str]) -> list[int]:
        with self.reading() as db:  # type: ignore[attr-defined]
            found = dict(
                db.execute(
                    "SELECT day, streams FROM media_peaks WHERE day BETWEEN ? AND ?",
                    (days[0], days[-1]),
                ).fetchall()
            )
        return [int(found.get(d, 0)) for d in days]

    def top_titles(self, days: list[str], limit: int = 3) -> list[dict[str, Any]]:
        with self.reading() as db:  # type: ignore[attr-defined]
            rows = db.execute(
                "SELECT title, sum(seconds) AS seconds, count(DISTINCT account) AS watchers "
                "FROM media_usage WHERE day BETWEEN ? AND ? AND title<>'' GROUP BY client, item "
                "ORDER BY seconds DESC LIMIT ?",
                (days[0], days[-1], limit),
            ).fetchall()
        return [
            {"title": r["title"], "seconds": r["seconds"], "watchers": r["watchers"]} for r in rows
        ]

    def first_usage_day(self) -> str | None:
        with self.reading() as db:  # type: ignore[attr-defined]
            return db.execute("SELECT min(day) FROM media_usage").fetchone()[0]

    def added_series(self, days: list[str]) -> dict[str, list[int]]:
        """Videos the library gained per day, films and episodes apart, from when each was
        first seen."""
        start = datetime.combine(date.fromisoformat(days[0]), clock_time.min).timestamp()
        end = datetime.combine(
            date.fromisoformat(days[-1]) + timedelta(days=1), clock_time.min
        ).timestamp()
        films = {d: 0 for d in days}
        episodes = {d: 0 for d in days}
        with self.reading() as db:  # type: ignore[attr-defined]
            rows = db.execute(
                "SELECT added, c_series FROM media_items WHERE c_kind='video' "
                "AND added>=? AND added<?",
                (start, end),
            ).fetchall()
        for r in rows:
            (episodes if r["c_series"] else films)[local_day(r["added"])] += 1
        return {"films": [films[d] for d in days], "episodes": [episodes[d] for d in days]}
