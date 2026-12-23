"""A read-only Discogs client for the albums MusicBrainz does not know (#46), vinyl mostly.

Discogs answers a search only with the user's own token, 60 requests a minute. Its API terms
(https://support.discogs.com/hc/articles/360009334593) shape what the app does with an answer:
nothing older than six hours is shown, nothing is kept longer than needed, and "Data provided
by Discogs." links to the record next to its data. So answers stay in memory only, and the
library remembers a record's number. Tests replace the client: nothing here runs there.
"""

from __future__ import annotations

import re
import threading
import time
from collections import Counter, OrderedDict
from typing import Any

from torrentlinker import net
from torrentlinker.musicbrainz import USER_AGENT, Busy

BASE = "https://api.discogs.com"
KEPT = 5 * 3600.0  # seconds an answer is reused, under the six hours of the terms
_PACE = 1.05
_pace = threading.Lock()
_last = 0.0


class BadToken(ValueError):
    """Discogs refused the token."""


def _seconds(value: str) -> int:
    parts = str(value or "").split(":")
    if not parts[0] or not all(p.isdigit() for p in parts):
        return 0
    return sum(int(p) * 60**i for i, p in enumerate(reversed(parts)))


def _name(value: str) -> str:
    """An artist without Discogs' own marks: "Spacy'men (2)", "Kan10*"."""
    return re.sub(r"\s*\(\d+\)|\*", "", value or "").strip()


def edition(found: dict[str, Any]) -> dict[str, Any]:
    tracks = []
    for track in found.get("tracklist") or []:
        if track.get("type_") not in (None, "", "track", "index"):
            continue  # a heading
        place = str(track.get("position") or "")
        disc = re.match(r"(?:CD)?(\d{1,2})[-.](\d+)$", place, re.IGNORECASE)
        tracks.append({
            "disc": int(disc[1]) if disc else 1, "number": disc[2] if disc else place,
            "title": str(track.get("title") or "").strip(),
            "seconds": _seconds(track.get("duration") or ""),
        })  # fmt: skip
    for position, track in enumerate(tracks, 1):
        track["number"] = track["number"] or str(position)
    label = (found.get("labels") or [{}])[0]
    formats = found.get("formats") or [{}]
    catno = str(label.get("catno") or "")
    images = [i["uri"] for i in found.get("images") or [] if i.get("uri")]
    credits = found.get("artists") or []
    return {
        "source": "Discogs", "id": str(found["id"]), "group": "", "artist_ids": [],
        "title": str(found.get("title") or ""),
        "artist": " ".join(
            f"{_name(a.get('anv') or a.get('name', ''))} {a.get('join') or ''}".strip()
            for a in credits
        ).strip(" ,"),
        "country": str(found.get("country") or ""), "label": _name(label.get("name", "")),
        "catno": "" if catno.casefold() == "none" else catno,
        "year": str(found.get("year") or ""), "format": str(formats[0].get("name") or ""),
        "tracks": tracks, "pictures": images[:2],
    }  # fmt: skip


class Discogs:
    def __init__(self, token: str) -> None:
        self.token = token
        self._kept: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()

    def _get(self, path: str, **params: str) -> dict[str, Any]:
        import httpx

        global _last
        with _pace:
            wait = _last + _PACE - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            try:
                with net.client(timeout=20, headers={
                    "User-Agent": USER_AGENT, "Authorization": f"Discogs token={self.token}",
                }) as http:  # fmt: skip
                    answer = http.get(f"{BASE}/{path}", params=params)
            except httpx.HTTPError as error:
                raise Busy("Discogs does not answer.") from error
            finally:
                _last = time.monotonic()
        if answer.status_code in (401, 403):
            raise BadToken("Discogs refused this token.")
        if answer.status_code == 429 or answer.status_code >= 500:
            raise Busy("Discogs is busy.")
        if answer.status_code == 404:
            return {}
        answer.raise_for_status()
        return dict(answer.json())

    def check(self) -> None:
        """BadToken when Discogs does not accept the token."""
        self._get("oauth/identity")

    def release(self, number: str) -> dict[str, Any] | None:
        kept = self._kept.get(number)
        if kept and time.monotonic() - kept[0] < KEPT:
            return kept[1]
        found = self._get(f"releases/{int(number)}")
        if not found.get("id"):
            return None
        answer = edition(found)
        self._kept[number] = (time.monotonic(), answer)
        while len(self._kept) > 200:
            self._kept.popitem(last=False)
        return answer

    def search(self, limit: int = 4, **fields: str) -> list[str]:
        """Release numbers for a catalogue number (`catno`), an artist and title, or any words
        (`q`). Two of each master at most: the others are more pressings of the same album."""
        answer = self._get("database/search", type="release", per_page="15", **fields)
        numbers: list[str] = []
        masters: Counter[str] = Counter()
        for row in answer.get("results") or []:
            master = str(row.get("master_id") or f"r{row.get('id')}")
            if row.get("id") and masters[master] < 2:
                masters[master] += 1
                numbers.append(str(row["id"]))
        return numbers[:limit]
