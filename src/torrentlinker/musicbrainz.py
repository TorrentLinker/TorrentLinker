"""A read-only MusicBrainz client: an artist or a release group for the music follows (#267), and
the editions of an album with their tracklists for the music lookup (#46).

MusicBrainz is asked for a name and a year when a follow is made, never to find releases (the
Trackers' own listings carry the ids). One request a second for the whole app, as its terms ask,
and a User-Agent that names TorrentLinker only. Tests replace the client with a fake: nothing
here runs there.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from typing import Any

from torrentlinker import net
from torrentlinker.project_links import REPOSITORY

BASE = "https://musicbrainz.org/ws/2"
USER_AGENT = f"TorrentLinker (+{REPOSITORY})"
_PACE = 1.1  # seconds between two requests
_pace = threading.Lock()
_last = 0.0


class Busy(Exception):
    """The service is overloaded or unreachable: ask again later, conclude nothing."""


def _credit(group: dict[str, Any]) -> tuple[str, list[str]]:
    credits = group.get("artist-credit") or []
    name = "".join(c.get("name", "") + c.get("joinphrase", "") for c in credits)
    return name, [c["artist"]["id"] for c in credits if c.get("artist", {}).get("id")]


def edition(found: dict[str, Any], group: dict[str, Any] | None = None) -> dict[str, Any]:
    """A release as the music lookup compares it."""
    group = found.get("release-group") or group or {}
    artist, ids = _credit(found)
    if not artist:
        artist, ids = _credit(group)
    tracks, media = [], found.get("media") or []
    for medium in media:
        for track in medium.get("tracks") or []:
            length = track.get("length") or (track.get("recording") or {}).get("length") or 0
            tracks.append({
                "disc": int(medium.get("position") or 1),
                "number": str(track.get("number") or track.get("position") or ""),
                "title": str(track.get("title") or ""), "seconds": round(length / 1000),
            })  # fmt: skip
    label: dict[str, Any] = next(iter(found.get("label-info") or []), {})
    formats = [str(m.get("format") or "") for m in media]
    return {
        "source": "MusicBrainz", "id": found["id"], "group": group.get("id") or "",
        "title": str(found.get("title") or ""), "artist": artist, "artist_ids": ids,
        "country": str(found.get("country") or ""),
        "label": str((label.get("label") or {}).get("name") or ""),
        "catno": str(label.get("catalog-number") or ""),
        "year": str(found.get("date") or group.get("first-release-date") or "")[:4],
        "format": "Vinyl" if any("vinyl" in f.casefold() for f in formats) else next(
            (f for f in formats if f), ""),
        "tracks": tracks, "pictures": [],
    }  # fmt: skip


def _quoted(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


class MusicBrainz:
    def __init__(self) -> None:
        self._kept: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()

    def _ask(self, path: str, **params: str) -> dict[str, Any]:
        """`_get` for the lookup: an overload is Busy, an id that is gone is {}.

        Answers are reused for an hour. An album takes a few requests, and on a bad day most
        are refused: a new try then asks only for what the last one did not get."""
        import httpx

        key = f"{path} {sorted(params.items())}"
        kept = self._kept.get(key)
        if kept and time.monotonic() - kept[0] < 3600:
            return kept[1]
        try:
            answer = self._get(path, **params)
            self._kept[key] = (time.monotonic(), answer)
            while len(self._kept) > 40:
                self._kept.popitem(last=False)
            return answer
        except httpx.HTTPStatusError as error:
            if error.response.status_code == 429 or error.response.status_code >= 500:
                raise Busy("MusicBrainz is busy.") from error
            return {}
        except httpx.HTTPError as error:
            raise Busy("MusicBrainz does not answer.") from error

    def release(self, mbid: str) -> dict[str, Any] | None:
        """One edition with its tracklist, None when MusicBrainz does not have it."""
        wanted = "recordings+labels+artist-credits+release-groups+media"
        found = self._ask(f"release/{mbid}", inc=wanted)
        return edition(found) if found.get("id") else None

    def groups(self, album: str, artist: str = "", limit: int = 5) -> list[dict[str, Any]]:
        """The release groups whose title, and artist when given, are these words."""
        query = f"releasegroup:{_quoted(album)}"
        if artist:
            query += f" AND artist:{_quoted(artist)}"
        return list(
            self._ask("release-group", query=query, limit=str(limit)).get("release-groups") or []
        )

    def words(self, text: str, limit: int = 3) -> list[dict[str, Any]]:
        """The release groups for a free search: any of the words, in the title or the artist."""
        safe = "".join(c if c.isalnum() else " " for c in text).split()
        if not safe:
            return []
        query = " AND ".join(f"(releasegroup:{w} OR artist:{w})" for w in safe[:12])
        return list(
            self._ask("release-group", query=query, limit=str(limit)).get("release-groups") or []
        )

    def discography(self, artist: str) -> list[dict[str, Any]]:
        """Every release group of an artist, bootlegs and promos apart, a hundred a request."""
        found: list[dict[str, Any]] = []
        while len(found) < 1000:
            page = self._ask(
                "release-group", artist=artist, limit="100", offset=str(len(found)),
                **{"release-group-status": "website-default"},
            )  # fmt: skip
            rows = page.get("release-groups") or []
            found += rows
            if not rows or len(found) >= int(page.get("release-group-count") or 0):
                break
        return found

    def editions(self, group: dict[str, Any]) -> list[dict[str, Any]]:
        """The editions of a release group, each with its tracklist: one request."""
        found = self._ask(
            "release", **{"release-group": str(group["id"]), "limit": "100"},
            inc="recordings+labels+media",
        )  # fmt: skip
        return [edition(r, group) for r in found.get("releases") or []]

    def _get(self, path: str, **params: str) -> dict[str, Any]:
        global _last
        with _pace:
            wait = _last + _PACE - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            try:
                with net.client(timeout=15, headers={"User-Agent": USER_AGENT}) as http:
                    answer = http.get(f"{BASE}/{path}", params={**params, "fmt": "json"})
            finally:
                _last = time.monotonic()
        answer.raise_for_status()
        return dict(answer.json())

    def search(self, query: str, kind: str) -> list[dict[str, str]]:
        endpoint = "artist" if kind == "artist" else "release-group"
        # Quote the search text so names with Lucene operators remain literal.
        escaped = query.replace("\\", "\\\\").replace('"', '\\"')
        answer = self._get(endpoint, query=f'"{escaped}"', limit="12")
        rows = []
        for match in answer.get(endpoint + "s", []):
            if kind == "artist":
                name = match.get("name")
                artist = ""
                detail = match.get("disambiguation", "")
            else:
                name = match.get("title")
                artist = "".join(
                    (credit.get("name") or credit.get("artist", {}).get("name", ""))
                    + credit.get("joinphrase", "")
                    for credit in match.get("artist-credit", [])
                )
                detail = str(match.get("first-release-date") or "")[:4]
            if name and match.get("id"):
                rows.append({"mbid": match["id"], "name": name, "artist": artist, "detail": detail})
        return rows

    def artist(self, mbid: str) -> dict[str, Any]:
        found = self._get(f"artist/{mbid}")
        return {"id": found["id"], "name": found.get("name", "")}

    def release_group(self, mbid: str) -> dict[str, Any]:
        found = self._get(f"release-group/{mbid}", inc="artist-credits")
        artist, ids = _credit(found)
        return {
            "id": found["id"], "title": found.get("title", ""), "artist": artist,
            "artist_ids": ids, "year": str(found.get("first-release-date") or "")[:4],
            "type": str(found.get("primary-type") or "").lower(),
        }  # fmt: skip
