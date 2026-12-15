"""L7 offline ComicVine volume and neutral TPDB/StashDB scene metadata.

The IDs are local fixtures. Generated comic pages accompany the 1905 Little Nemo volume.
Whisparr's metadata server answers for the studio the way the real one does: a scene's TPDB id
is its `ForeignGuid`, next to a numeric `ExternalId` that is not (#47).
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from release_tmdb import Catalogue as SandboxModes
from release_tmdb import Reply

COMIC_HOST = "comicvine.gamespot.com"
TPDB_HOST = "api.theporndb.net"
STASH_HOST = "stashdb.org"
WHISPARR_HOST = "api.whisparr.com"
HOSTS = (COMIC_HOST, TPDB_HOST, STASH_HOST, WHISPARR_HOST)
COMIC_KEY, TPDB_KEY, STASH_KEY = ("l7-comic-fixture", "l7-tpdb-fixture", "l7-stash-fixture")
COMIC_ID = "1905"
COMIC_ISSUE_ID = "190501"
COMIC_TITLE = "Little Nemo in Slumberland"
TPDB_ID = "401cf708-a4f8-451b-9ede-a49c08b1e912"
STASH_ID = "a6095832-f1b2-48f0-b749-1db2e064e5de"
SCENE_TITLE = "Studio Lighting Study"
STUDIO = "Harbour Studio"
SCENE_DATE = "2024-02-02"
STUDIO_TVDB = 880001  # the L7 Whisparr's studio: series 880000 + 1
SCENE_TVDB = 7700101  # Whisparr's own id for the scene
SCENE_EXTERNAL = "4401"  # the number Whisparr also keeps: never TPDB's id
BODY_LIMIT = 8192
VOLUME_FIELDS = {"id", "name", "publisher", "start_year", "issues"}
GRAPHQL_TOKEN = re.compile(r"\w+|[^\w\s]")
SCENE_QUERY = "query ($id: ID!) { findScene(id: $id) { id title release_date studio { name } } }"


def response(status: int, data: dict, route: str | None, **headers: str) -> Reply:
    return Reply(status, json.dumps(data).encode(), route, headers)


def error(status: int, message: str, route: str | None, **headers: str) -> Reply:
    return response(status, {"error": message}, route, **headers)


def comic(target, params, second_issue=False) -> Reply:
    if params.get("api_key") != [COMIC_KEY]:
        return error(401, "Unauthorized", "comicvine.volume")
    fields = params.get("field_list", [""])[0].split(",")
    if params.get("format") != ["json"] or set(fields) != VOLUME_FIELDS:
        return error(400, "Unsupported volume fields or format", None)
    if target != COMIC_ID:
        return response(200, {"status_code": 101, "results": None}, "comicvine.volume")
    issues = [{"id": int(COMIC_ISSUE_ID), "issue_number": "1"}]
    if second_issue:
        issues.append({"id": 190502, "issue_number": "2"})
    volume = {
        "id": int(COMIC_ID),
        "name": COMIC_TITLE,
        "start_year": "1905",
        "publisher": {"name": "New York Herald"},
        "issues": issues,
    }
    return response(200, {"status_code": 1, "results": volume}, "comicvine.volume")


def tpdb(target, headers) -> Reply:
    route = "tpdb.scene"
    if headers.get("authorization") != f"Bearer {TPDB_KEY}":
        return error(401, "Unauthorized", route)
    if target != TPDB_ID:
        return error(404, "Scene not found", route)
    scene = {"id": target, "title": SCENE_TITLE, "date": SCENE_DATE, "site": {"name": STUDIO}}
    return response(200, {"data": scene}, route)


def whisparr_site(target: str) -> Reply:
    route = "whisparr.site"
    if target != str(STUDIO_TVDB):
        return error(404, "Site not found", route)
    scene = {
        "ForeignId": SCENE_TVDB,
        "ForeignGuid": TPDB_ID,
        "ExternalId": SCENE_EXTERNAL,
        "Type": "Scene",
        "Title": SCENE_TITLE,
        "ReleaseDate": SCENE_DATE,
    }
    return response(200, {"ForeignId": STUDIO_TVDB, "Title": STUDIO, "Episodes": [scene]}, route)


def stash(body: bytes, headers) -> Reply:
    route = "stashdb.findScene"
    if headers.get("apikey") != STASH_KEY:
        return error(401, "Unauthorized", route)
    if len(body) > BODY_LIMIT:
        return error(413, "Request too large", None)
    try:
        request = json.loads(body)
    except (ValueError, UnicodeDecodeError, RecursionError):
        return error(400, "Expected JSON", None)
    if not isinstance(request, dict):
        return error(400, "Expected a query object", None)
    query, variables = request.get("query"), request.get("variables")
    if not isinstance(query, str) or GRAPHQL_TOKEN.findall(query) != GRAPHQL_TOKEN.findall(
        SCENE_QUERY
    ):
        return error(400, "Unknown GraphQL operation", None)
    if not isinstance(variables, dict) or not isinstance(variables.get("id"), str):
        return error(400, "Missing scene ID", None)
    scene = None
    if variables["id"] == STASH_ID:
        scene = {
            "id": STASH_ID,
            "title": SCENE_TITLE,
            "release_date": SCENE_DATE,
            "studio": {"name": STUDIO},
        }
    return response(200, {"data": {"findScene": scene}}, route)


class Catalogue(SandboxModes):
    """Reuse the local TLS catalogue's finite, thread-safe error-mode controls."""

    def __init__(self, data: Path | None = None):
        super().__init__()
        self.data = data

    def answer(self, method: str, target: str, headers: dict[str, str], body: bytes = b"") -> Reply:
        path = urlsplit(target)
        host = headers.get("host", "").partition(":")[0].lower()
        comic_path = re.fullmatch(r"/api/volume/4050-(\d{1,9})/", path.path)
        scene_path = re.fullmatch(r"/scenes/([0-9a-fA-F-]{36}|\d{1,12})", path.path)
        site_path = re.fullmatch(r"/v3/site/(\d{1,12})", path.path)
        if host == COMIC_HOST and comic_path and method == "GET":
            reply = comic(
                comic_path[1],
                parse_qs(path.query),
                self.data is not None and (self.data / "issue-2-published").is_file(),
            )
        elif host == TPDB_HOST and scene_path and method == "GET":
            reply = tpdb(scene_path[1], headers)
        elif host == STASH_HOST and path.path == "/graphql" and method == "POST":
            reply = stash(body, headers)
        elif host == WHISPARR_HOST and site_path and method == "GET":
            reply = whisparr_site(site_path[1])
        else:
            return error(404, "Unknown catalogue route or method", None)
        if reply.route is None:
            return reply
        mode = self._take_mode()
        kind = mode.get("mode")
        if kind == "slow":
            delay = mode.get("delay", 1)
            if isinstance(delay, (int, float)):
                time.sleep(min(5, max(0, delay)))
        elif kind == "rate_limit":
            reply = error(429, "Rate limited", reply.route, **{"Retry-After": "1"})
        elif kind == "unauthorized":
            reply = error(401, "Unauthorized", reply.route)
        elif kind == "not_found":
            reply = error(404, "Resource not found", reply.route)
        reply.mode = kind
        return reply
