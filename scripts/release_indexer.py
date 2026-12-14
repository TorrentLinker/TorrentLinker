"""A local Torznab Indexer for the release sandbox (#300): it lists the generated releases and
serves their real `.torrent` files. Standard library only: it runs in a plain Python container.

    python release_indexer.py --catalogue releases.json --torrents torrents/ --log http.jsonl

The catalogue is read again whenever its file changes, so a run can add a release, a better
quality or a twin while TorrentLinker is searching. Every request is appended to the log as one
JSON line (the HTTP evidence of a scenario).
"""

from __future__ import annotations

import argparse
import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit
from xml.sax.saxutils import escape, quoteattr

API_KEY = "sandbox-key"
SOURCES = {"harbour": "Harbour Torznab", "tr4ker": "tr4ker", "usenet": "Harbour Newznab"}
SAFE_PARAMETERS = {
    "t",
    "q",
    "id",
    "cat",
    "offset",
    "limit",
    "season",
    "ep",
    "tmdbid",
    "imdbid",
    "tvdbid",
}

CAPS = """<?xml version="1.0" encoding="UTF-8"?>
<caps>
 <server title="Release sandbox indexer"/>
 <limits max="100" default="50"/>
 <searching>
  <search available="yes" supportedParams="q"/>
  <tv-search available="yes" supportedParams="q,season,ep,tvdbid,imdbid,tmdbid"/>
  <movie-search available="yes" supportedParams="q,imdbid,tmdbid"/>
  <music-search available="yes" supportedParams="q,artist,album"/>
  <book-search available="yes" supportedParams="q,author,title"/>
 </searching>
 <categories>
  <category id="2000" name="Movies"><subcat id="2040" name="Movies/HD"/></category>
  <category id="3000" name="Audio"><subcat id="3030" name="Audio/Audiobook"/>
   <subcat id="3040" name="Audio/Lossless"/></category>
  <category id="5000" name="TV"><subcat id="5040" name="TV/HD"/></category>
  <category id="7000" name="Books"><subcat id="7020" name="Books/EBook"/>
   <subcat id="7030" name="Books/Comics"/></category>
 </categories>
</caps>
"""


def words(text: str) -> list[str]:
    return [w for w in re.split(r"[^a-z0-9]+", text.lower()) if w]


def matching(rows: list[dict], query: dict[str, str]) -> list[dict]:
    """The catalogue rows a Torznab query asks for (all filters must hold)."""
    found = list(rows)
    if tmdb := query.get("tmdbid"):
        found = [r for r in found if r.get("tmdb") == tmdb]
    if tvdb := query.get("tvdbid"):
        found = [r for r in found if r.get("tvdb") == tvdb]
    if imdb := query.get("imdbid"):
        wanted = "tt" + imdb.removeprefix("tt")
        found = [r for r in found if r.get("imdb") == wanted]
    if cats := [c for c in query.get("cat", "").split(",") if c.isdigit()]:
        found = [
            r
            for r in found
            if any(
                int(r["category"]) == int(c) or int(r["category"]) // 1000 * 1000 == int(c)
                for c in cats
            )
        ]
    if q := query.get("q"):
        found = [r for r in found if set(words(q)) <= set(words(r["name"]))]
    if season := query.get("season"):
        found = [r for r in found if re.search(rf"\bS{int(season):02d}(E\d+)?\b", r["name"], re.I)]
    if episode := query.get("ep"):
        found = [r for r in found if re.search(rf"E{int(episode):02d}\b", r["name"], re.I)]
    found.sort(key=lambda r: r.get("pubdate", ""), reverse=True)
    offset, limit = int(query.get("offset") or 0), int(query.get("limit") or 50)
    return found[offset : offset + max(1, min(limit, 100))]


def feed(rows: list[dict], base: str, *, source: str = "") -> str:
    usenet = source == "usenet"
    prefix, namespace, extension, mime = (
        ("newznab", "http://www.newznab.com/DTD/2010/feeds/attributes/", "nzb", "application/x-nzb")
        if usenet
        else (
            "torznab",
            "http://torznab.com/schemas/2015/feed",
            "torrent",
            "application/x-bittorrent",
        )
    )
    items = []
    for r in rows:
        key = r["guid" if usenet else "infohash"]
        url = f"{base}/dl/{key}.{extension}"
        attrs = {"category": r["category"], "size": r["size"]}
        if not usenet:
            attrs.update(seeders=r.get("seeders", 1), peers=r.get("seeders", 1), infohash=key)
        if r.get("tmdb"):
            attrs["tmdb" if usenet else "tmdbid"] = r["tmdb"]
        if r.get("tvdb"):
            attrs["tvdbid"] = r["tvdb"]
        if r.get("imdb"):
            attrs["imdb" if usenet else "imdbid"] = r["imdb"].removeprefix("tt")
        for name in (
            "musicbrainzArtistId",
            "musicbrainzReleaseGroupId",
            "artist",
            "album",
            "isbn13",
            "comicvine_volume",
            "stashdb",
            "tpdb",
        ):
            if name in r:
                attrs[name] = r[name]
        items.append(
            f"<item><title>{escape(r['name'])}</title>"
            f'<guid isPermaLink="false">{escape(key)}</guid>'
            f"<link>{escape(url)}</link><pubDate>{r.get('pubdate', '')}</pubDate>"
            f"<size>{r['size']}</size>"
            f'<enclosure url={quoteattr(url)} length="{r["size"]}" type="{mime}"/>'
            + "".join(
                f'<{prefix}:attr name="{k}" value={quoteattr(str(v))}/>' for k, v in attrs.items()
            )
            + "</item>"
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<rss version="2.0" xmlns:{prefix}="{namespace}"><channel>'
        + f"<title>{SOURCES.get(source, 'Release sandbox indexer')}</title>"
        + "".join(items)
        + "</channel></rss>"
    )


class Catalogue:
    """The releases, read again when the file changes."""

    def __init__(self, path: Path) -> None:
        self.path, self._stamp = path, -1
        self._rows: list[dict] = []
        self._lock = threading.Lock()

    def rows(self) -> list[dict]:
        with self._lock:
            try:
                stamp = self.path.stat().st_mtime_ns
                if stamp != self._stamp:
                    self._rows, self._stamp = json.loads(self.path.read_text("utf-8")), stamp
            except (OSError, ValueError):
                pass
            return self._rows


def make_server(
    catalogue: Path, torrents: Path, log: Path | None, host: str = "0.0.0.0", port: int = 9117
) -> ThreadingHTTPServer:
    catalogues = {"": Catalogue(catalogue)}
    catalogues.update({s: Catalogue(catalogue.parent / s / "releases.json") for s in SOURCES})
    write = threading.Lock()
    counts: dict[str, int] = {}
    retry_once = set()
    started = time.monotonic_ns()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: object) -> None:
            pass  # The JSON log replaces stderr, which would expose raw query strings.

        def reply(self, status: int, body: bytes, kind: str, headers: dict | None = None) -> None:
            if log is not None:
                with write, log.open("a", encoding="utf-8") as out:
                    out.write(json.dumps({**self.event, "status": status}) + "\n")
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            for key, value in (headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            parts = urlsplit(self.path)
            query = {k: v[0] for k, v in parse_qs(parts.query).items()}
            first = parts.path.split("/")[1]
            source = first if first in SOURCES else ""
            route = parts.path[len(source) + 1 :] if source else parts.path
            title = SOURCES.get(source, "Release sandbox indexer")
            base = f"http://{self.headers.get('Host') or f'{host}:{port}'}" + (
                "/" + source if source else ""
            )
            extension, mime = (
                ("nzb", "application/x-nzb")
                if source == "usenet"
                else ("torrent", "application/x-bittorrent")
            )
            descriptors = catalogue.parent / source / (extension + "s") if source else torrents
            pattern = r"[a-f0-9]{32}" if source == "usenet" else r"[a-f0-9]{40}"
            download = re.fullmatch(rf"/dl/({pattern})\.{extension}", route)
            operation = (
                "download" if download else query.get("t", "") if route == "/api" else "unknown"
            )
            safe_route = parts.path if route == "/api" or download else "/unknown"
            safe_query = urlencode(
                [(k, v if k in SAFE_PARAMETERS else "-") for k, v in parse_qsl(parts.query)]
            )
            with write:
                label = source or "default"
                counts[label] = counts.get(label, 0) + 1
                self.event = {
                    "source": label,
                    "count": counts[label],
                    "time": time.time(),
                    "elapsed_ns": time.monotonic_ns() - started,
                    "method": self.command,
                    "operation": operation,
                    "path": safe_route + ("?" + safe_query if safe_query else ""),
                    "client": self.client_address[0],
                }
            if source and not catalogues[source].path.is_file():
                return self.reply(404, b"unknown source", "text/plain")
            if download:
                file = descriptors / f"{download[1]}.{extension}"
                if file.is_file():
                    return self.reply(200, file.read_bytes(), mime)
                return self.reply(404, b"unknown descriptor", "text/plain")
            if route != "/api":
                return self.reply(404, b"not found", "text/plain")
            if operation == "caps":
                return self.reply(
                    200, CAPS.replace("Release sandbox indexer", title).encode(), "application/xml"
                )
            if query.get("apikey") != API_KEY:
                return self.reply(
                    401, b"<error code='100' description='Bad key'/>", "application/xml"
                )
            if operation == "get":
                key = query.get("id", "")
                if (
                    re.fullmatch(pattern, key)
                    and (file := descriptors / f"{key}.{extension}").is_file()
                ):
                    return self.reply(200, file.read_bytes(), mime)
                return self.reply(
                    404, b"<error code='300' description='No such item'/>", "application/xml"
                )
            if operation not in ("search", "movie", "tvsearch", "music", "book"):
                return self.reply(
                    400, b"<error code='202' description='No such function'/>", "application/xml"
                )
            headers = {}
            if source:
                terms = words(query.get("q", ""))
                if source == "harbour" and "l5retryonce" in terms:
                    with write:
                        first_retry = source not in retry_once
                        retry_once.add(source)
                    if first_retry:
                        return self.reply(
                            429,
                            b"<error code='500' description='Retry later'/>",
                            "application/xml",
                            {"Retry-After": "8"},
                        )
                if source in ("harbour", "tr4ker") and "l5paceheaders" in terms:
                    headers = {
                        "X-RateLimit-Remaining": "0",
                        "X-RateLimit-Reset": "8" if source == "harbour" else "2",
                    }
                if "l5slow" in terms:
                    time.sleep(1)
                markers = {"l5retryonce", "l5slow", "l5paceheaders", "l5pacecheck"}
                if markers.intersection(terms):
                    query["q"] = " ".join(term for term in terms if term not in markers)
            result = matching(catalogues[source].rows(), query)
            return self.reply(
                200, feed(result, base, source=source).encode(), "application/xml", headers
            )

    return ThreadingHTTPServer((host, port), Handler)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--catalogue", type=Path, required=True)
    parser.add_argument("--torrents", type=Path, required=True)
    parser.add_argument("--log", type=Path)
    parser.add_argument("--port", type=int, default=9117)
    args = parser.parse_args()
    make_server(args.catalogue, args.torrents, args.log, port=args.port).serve_forever()


if __name__ == "__main__":
    main()
