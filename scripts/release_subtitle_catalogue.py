"""Subtitle search, login and file servers for a synthetic L15 movie."""

import io
import json
import time
import zipfile
from urllib.parse import parse_qs, urlsplit

from release_tmdb import Catalogue as Modes
from release_tmdb import Reply

HOSTS = ("api.opensubtitles.com", "files.opensubtitles.example", "api.subdl.com", "dl.subdl.com")
OPEN_KEY = "subtitle-open-fixture"
SUBDL_KEY = "subtitle-subdl-fixture"
USER = "release-viewer"
PASS = "release-subtitle-login"
TOKEN = "fixture-session-subtitles"
SRT = b"1\n00:00:00,000 --> 00:00:02,000\nThe harbour light is on.\n"


ROUTES = {
    (HOSTS[0], "GET", "/api/v1/subtitles"): "opensubtitles.search",
    (HOSTS[0], "POST", "/api/v1/login"): "opensubtitles.login",
    (HOSTS[0], "POST", "/api/v1/download"): "opensubtitles.download",
    (HOSTS[1], "GET", "/harbour.srt"): "opensubtitles.file",
    (HOSTS[2], "GET", "/api/v1/subtitles"): "subdl.search",
    (HOSTS[3], "GET", "/subtitle/harbour.zip"): "subdl.file",
}


def response(status, data, route, **headers):
    return Reply(status, json.dumps(data).encode(), route, headers)


class Catalogue(Modes):
    route_names = frozenset(ROUTES.values())

    def answer(self, method, target, headers, body=b""):
        host = headers.get("host", "").partition(":")[0]
        path = urlsplit(target)
        q = parse_qs(path.query)
        route = ROUTES.get((host, method, path.path))
        if not route:
            return response(404, {"error": "Unknown local subtitle route"}, None)
        fault = self._take_mode()
        mode = fault.get("mode")
        if mode == "slow":
            delay = fault.get("delay", 1)
            if isinstance(delay, (int, float)):
                time.sleep(min(5, max(0, delay)))
        if mode in {"rate_limit", "unauthorized", "not_found"}:
            status = {"rate_limit": 429, "unauthorized": 401, "not_found": 404}[mode]
            return response(
                status, {"error": mode}, route, **({"Retry-After": "1"} if status == 429 else {})
            )
        if host == HOSTS[0] and headers.get("api-key") != OPEN_KEY:
            return response(401, {"message": "Invalid API key"}, route)
        if route == "opensubtitles.search":
            lang = q.get("languages", [""])[0]
            rows = []
            if lang == "es" and ("moviehash" in q or "query" in q):
                rows = [
                    {
                        "attributes": {
                            "language": lang,
                            "moviehash_match": "moviehash" in q,
                            "files": [{"file_id": 17}],
                            "download_count": 1,
                        }
                    }
                ]
            return response(200, {"data": rows}, route)
        if route in {"opensubtitles.login", "opensubtitles.download"}:
            try:
                payload = json.loads(body)
            except ValueError:
                return response(400, {}, route)
            if route == "opensubtitles.login":
                if payload != {"username": USER, "password": PASS}:
                    return response(401, {}, route)
                return response(200, {"token": TOKEN}, route)
            if headers.get("authorization") != "Bearer " + TOKEN:
                return response(403, {}, route)
            if payload != {"file_id": 17, "sub_format": "srt"}:
                return response(404, {}, route)
            return response(
                200,
                {"link": "https://" + HOSTS[1] + "/harbour.srt", "remaining": 4, "allowed": 5},
                route,
            )
        if route == "opensubtitles.file":
            return Reply(200, SRT, route, kind="application/x-subrip")
        if route == "subdl.search":
            if q.get("api_key") != [SUBDL_KEY]:
                return response(401, {}, route)
            rows = (
                [{"language": "it", "url": "/subtitle/harbour.zip"}]
                if q.get("languages") == ["IT"] and q.get("type") == ["movie"]
                else []
            )
            return response(200, {"status": True, "subtitles": rows}, route)
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as archive:
            archive.writestr("Harbour.it.srt", SRT)
        return Reply(200, out.getvalue(), route, kind="application/zip")
