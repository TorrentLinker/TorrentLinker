"""What MusicBrainz lists for the artists the Owner follows (#46), kept and read again weekly."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from typing import Any

AGE = 7 * 86400


class Discographies:
    """The release groups of each followed artist: group, title, date and type."""

    def __init__(self, db: Any, lock: Any, clock: Callable[[], float]) -> None:
        self.db, self.lock, self.clock = db, lock, clock
        with lock, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS music_discography"
                " (artist TEXT PRIMARY KEY, at REAL, body TEXT)"
            )

    def of(self, artist: str) -> list[dict[str, str]] | None:
        """The artist's albums, oldest first; None while they were never read."""
        with self.lock:
            row = self.db.execute(
                "SELECT body FROM music_discography WHERE artist=?", (artist,)
            ).fetchone()
        return json.loads(row["body"]) if row else None

    def stale(self, artists: Iterable[str]) -> list[str]:
        """The artists to read again, those never read first."""
        with self.lock:
            read = {
                r["artist"]: r["at"]
                for r in self.db.execute("SELECT artist, at FROM music_discography")
            }
        old = {a for a in artists if a and self.clock() - read.get(a, 0) > AGE}
        return sorted(old, key=lambda a: (read.get(a, 0), a))

    def read(
        self, artist: str, client: Any, type_of: Callable[[dict[str, Any]], str]
    ) -> list[dict[str, str]]:
        """Ask MusicBrainz. An error leaves what is known as it is."""
        found = [
            {
                "group": str(g["id"]).lower(), "title": str(g.get("title") or ""),
                "date": str(g.get("first-release-date") or ""),
                "type": type_of({
                    "type": g.get("primary-type"), "secondary_types": g.get("secondary-types"),
                }),
            }
            for g in client.discography(artist)
        ]  # fmt: skip
        found.sort(key=lambda g: (g["date"] or "9999", g["title"].casefold()))
        with self.lock, self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO music_discography VALUES (?,?,?)",
                (artist, self.clock(), json.dumps(found)),
            )
        return found

    def forget(self, artist: str) -> None:
        with self.lock, self.db:
            self.db.execute("DELETE FROM music_discography WHERE artist=?", (artist,))
