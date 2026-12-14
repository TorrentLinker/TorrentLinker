"""L7 offline MusicBrainz and Cover Art Archive responses for the generated FLAC and Lidarr.

Music follows read id/name, artist-credit, first-release-date and primary-type. Edition
metadata uses the release's media tracks, release-group and cover-art-archive.front. The
cover URL advertised by that release serves an original generated PNG inside the case.
"""

from __future__ import annotations

import json
import re
import threading
import time
from urllib.parse import parse_qs, urlsplit
from uuid import NAMESPACE_URL, uuid5

from arr_sandbox import ALBUMS, MUSIC
from release_tmdb import Reply, png

HOSTS = ("musicbrainz.org", "coverartarchive.org")
ARTIST = "The Sandbox Quartet"
ALBUM = "First Light"
ARTIST_ID = str(uuid5(NAMESPACE_URL, "urn:torrentlinker:release:l7:quartet"))
GROUP_ID = str(uuid5(NAMESPACE_URL, "urn:torrentlinker:release:l7:first-light"))
# This is the MUSICBRAINZ_ALBUMID embedded in all three sandbox FLAC files.
RELEASE_ID = "11111111-2222-4333-8444-555555555555"
UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
ARTISTS = {mbid: name for *_, name, mbid in MUSIC}
ARTISTS.update({ARTIST_ID: ARTIST, "f59c5520-5f46-4d2c-b2c4-822eabf53419": "Linkin Park"})
GROUPS = {GROUP_ID: (ALBUM, ARTIST_ID, "2020")}
for artist_id, name in ARTISTS.items():
    if name in ALBUMS:
        album, group_id = ALBUMS[name]
        GROUPS[group_id] = (album, artist_id, "2001-03-12")  # date used in the Lidarr fixture
RELEASES = {RELEASE_ID: GROUP_ID}


def artist(identifier: str) -> dict:
    return {"id": identifier, "name": ARTISTS[identifier], "disambiguation": ""}


def release_group(identifier: str) -> dict:
    title, credited, date = GROUPS[identifier]
    return {
        "id": identifier,
        "title": title,
        "first-release-date": date,
        "primary-type": "Album",
        "secondary-types": [],
        "artist-credit": [{"artist": artist(credited), "name": ARTISTS[credited]}],
    }


def release(identifier: str) -> dict:
    group = release_group(RELEASES[identifier])
    return {
        "id": identifier,
        "title": group["title"],
        "date": group["first-release-date"],
        "artist-credit": group["artist-credit"],
        "release-group": group,
        "status": "Official",
        "cover-art-archive": {"front": True},
        "media": [
            {
                "position": 1,
                "format": "Digital Media",
                "track-count": 3,
                "tracks": [
                    {
                        "number": str(i),
                        "position": i,
                        "title": f"Track {i}",
                        "recording": {
                            "id": f"aaaaaaaa-bbbb-4ccc-8ddd-{i:012d}",
                            "title": f"Track {i}",
                        },
                    }
                    for i in range(1, 4)
                ],
            }
        ],
    }


def body(status: int, data: dict, route: str | None, **headers: str) -> Reply:
    return Reply(status, json.dumps(data).encode(), route, headers)


class Catalogue:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.mode: dict = {}

    def set_mode(self, mode: dict) -> None:
        if mode.get("mode") not in {"rate_limit", "unauthorized", "not_found", "slow"}:
            raise ValueError("Unknown music catalogue mode")
        with self.lock:
            self.mode = dict(mode)

    def clear_mode(self) -> None:
        with self.lock:
            self.mode = {}

    def answer(self, method: str, target: str, headers: dict[str, str]) -> Reply:
        path = urlsplit(target)
        host = headers.get("host", "").partition(":")[0].lower()
        match = re.fullmatch(rf"/ws/2/(artist|release-group|release)(?:/({UUID}))?/?", path.path)
        cover = re.fullmatch(rf"/release/({UUID})/front-250", path.path)
        if host == HOSTS[0] and match:
            kind, identifier = match.groups()
            if kind == "release" and not identifier:
                return body(404, {"error": "Unsupported search"}, None)
            route = f"musicbrainz.{kind}." + ("lookup" if identifier else "search")
        elif host == HOSTS[1] and cover:
            kind, identifier, route = "cover", cover[1], "coverartarchive.front-250"
        else:
            return body(404, {"error": "Unknown catalogue route"}, None)
        if method not in {"GET", "HEAD"}:
            return body(405, {"error": "Read-only catalogue"}, None)
        with self.lock:
            mode = dict(self.mode)
            if "count" in mode:
                remaining = int(mode["count"]) - 1
                self.mode = {**mode, "count": remaining} if remaining > 0 else {}
        fault = mode.get("mode")
        if fault == "rate_limit":
            reply = body(429, {"error": "Rate limit exceeded"}, route, **{"Retry-After": "1"})
        elif fault == "unauthorized":
            reply = body(401, {"error": "Unauthorized"}, route)
        elif fault == "not_found":
            reply = body(404, {"error": "Not found"}, route)
        else:
            if fault == "slow":
                time.sleep(min(5.0, max(0.0, float(mode.get("delay", 1.0)))))
            reply = self._serve(kind, identifier, route, path.query)
        reply.mode = fault
        return reply

    @staticmethod
    def _serve(kind: str, identifier: str, route: str, query_string: str) -> Reply:
        missing = body(404, {"error": "Not found"}, route)
        if kind == "cover":
            return (
                Reply(200, png(identifier, 250, 250), route, kind="image/png")
                if identifier in RELEASES
                else missing
            )
        if kind == "artist":
            entries, render = list(ARTISTS), artist
        elif kind == "release-group":
            entries, render = list(GROUPS), release_group
        else:
            entries, render = list(RELEASES), release
        if identifier:
            return body(200, render(identifier), route) if identifier in entries else missing
        params = parse_qs(query_string)
        query = params.get("query", [""])[0].strip('"').casefold()
        if not query:
            return body(400, {"error": "Missing query"}, route)
        rows = [render(key) for key in entries]
        matches = [r for r in rows if query in (r.get("name") or r["title"]).casefold()]
        return body(200, {kind + "s": matches, "count": len(matches), "offset": 0}, route)
