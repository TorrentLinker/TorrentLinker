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
from urllib.parse import parse_qs, urlsplit
from xml.sax.saxutils import escape, quoteattr

API_KEY = "sandbox-key"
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


def feed(rows: list[dict], base: str) -> str:
    items = []
    for r in rows:
        url = f"{base}/dl/{r['infohash']}.torrent"
        attrs = {
            "category": r["category"],
            "seeders": r.get("seeders", 1),
            "peers": r.get("seeders", 1),
            "infohash": r["infohash"],
            "size": r["size"],
        }
        if r.get("tmdb"):
            attrs["tmdbid"] = r["tmdb"]
        if r.get("tvdb"):
            attrs["tvdbid"] = r["tvdb"]
        if r.get("imdb"):
            attrs["imdbid"] = r["imdb"].removeprefix("tt")
        items.append(
            f"<item><title>{escape(r['name'])}</title><guid>{r['infohash']}</guid>"
            f"<link>{escape(url)}</link><pubDate>{r.get('pubdate', '')}</pubDate>"
            f"<size>{r['size']}</size>"
            f'<enclosure url={quoteattr(url)} length="{r["size"]}" '
            'type="application/x-bittorrent"/>'
            + "".join(
                f'<torznab:attr name="{k}" value={quoteattr(str(v))}/>' for k, v in attrs.items()
            )
            + "</item>"
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<rss version="2.0" xmlns:torznab="http://torznab.com/schemas/2015/feed"><channel>'
        "<title>Release sandbox indexer</title>" + "".join(items) + "</channel></rss>"
    )


class Catalogue:
    """The releases, read again when the file changes."""

    def __init__(self, path: Path) -> None:
        self.path, self._stamp = path, 0.0
        self._rows: list[dict] = []
        self._lock = threading.Lock()

    def rows(self) -> list[dict]:
        with self._lock:
            try:
                stamp = self.path.stat().st_mtime
                if stamp != self._stamp:
                    self._rows, self._stamp = json.loads(self.path.read_text("utf-8")), stamp
            except (OSError, ValueError):
                pass
            return self._rows


def make_server(
    catalogue: Path, torrents: Path, log: Path | None, host: str = "0.0.0.0", port: int = 9117
) -> ThreadingHTTPServer:
    rows = Catalogue(catalogue)
    write = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: object) -> None:  # the JSON log below replaces stderr
            pass

        def reply(self, status: int, body: bytes, kind: str) -> None:
            if log is not None:  # before the answer: a client that has it may read the log at once
                entry = {"time": time.time(), "method": self.command, "path": self.path,
                         "status": status, "client": self.client_address[0]}  # fmt: skip
                with write, log.open("a", encoding="utf-8") as out:
                    out.write(json.dumps(entry) + "\n")
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            parts = urlsplit(self.path)
            query = {k: v[0] for k, v in parse_qs(parts.query).items()}
            base = f"http://{self.headers.get('Host') or f'{host}:{port}'}"
            if parts.path.startswith("/dl/"):
                name = Path(parts.path).name
                file = torrents / name
                if re.fullmatch(r"[0-9a-f]{40}\.torrent", name) and file.is_file():
                    return self.reply(200, file.read_bytes(), "application/x-bittorrent")
                return self.reply(404, b"unknown torrent", "text/plain")
            if parts.path != "/api":
                return self.reply(404, b"not found", "text/plain")
            if query.get("t") == "caps":
                return self.reply(200, CAPS.encode(), "application/xml")
            if query.get("apikey") != API_KEY:
                return self.reply(
                    401, b"<error code='100' description='Bad key'/>", "application/xml"
                )
            if query.get("t") == "get":  # Torznab: a release's .torrent by info hash
                file = torrents / f"{query.get('id', '')}.torrent"
                if re.fullmatch(r"[0-9a-f]{40}", query.get("id", "")) and file.is_file():
                    return self.reply(200, file.read_bytes(), "application/x-bittorrent")
                return self.reply(
                    404, b"<error code='300' description='No such item'/>", "application/xml"
                )
            if query.get("t") in ("search", "movie", "tvsearch", "music", "book"):
                return self.reply(
                    200, feed(matching(rows.rows(), query), base).encode(), "application/xml"
                )
            return self.reply(
                400, b"<error code='202' description='No such function'/>", "application/xml"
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
