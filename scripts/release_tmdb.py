"""A local TMDb catalogue for the release sandbox (#301, plan beta.52 section 3.1). Standard
library only: it runs in a plain Python container, and offline in the tests.

    python release_tmdb.py --data /data --cert server.pem --key server-key.pem

It answers the routes TorrentLinker's TMDb client calls (`api.themoviedb.org/3/...`) and the
poster host (`image.tmdb.org/t/p/...`) on the real host names, through Docker network aliases, so
the app's code and URLs stay as shipped. The shapes (field names and types) follow TMDb's
documented API; the records are public-domain titles and invented ones, with an invented synopsis:
nothing is copied from a real TMDb record, and the posters are generated placeholders.

A second, plain-HTTP port serves the sandbox's own control routes, which are never under `/3/`:

    GET    /__sandbox/ping       alive
    GET    /__sandbox/routes     the routes this catalogue serves
    PUT    /__sandbox/mode       {"mode": "rate_limit"|"unauthorized"|"not_found"|"slow",
                                 "retry_after": 3, "delay": 2.0, "count": 5}
    DELETE /__sandbox/mode       back to normal answers

Every request is appended to the log as one JSON line. `route` is the name of the route that
answered it, or null when TorrentLinker asked for something this catalogue does not serve: the
contract check fails the run on any such line (`unserved(log)`).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import ssl
import struct
import threading
import time
import unicodedata
import zlib
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

HOSTS = ("api.themoviedb.org", "image.tmdb.org")
TLS_PORT, CONTROL_PORT = 443, 9120
UNMATCHED_TVDB = 7000099  # a series the Sonarr seeds hold and TMDb cannot match
UNMATCHED_TITLE = "The Ledger of Small Hours"  # invented; never in this catalogue

MOVIE_GENRES = {
    28: ("Action", "Action"), 12: ("Adventure", "Aventure"), 16: ("Animation", "Animation"),
    35: ("Comedy", "Comédie"), 80: ("Crime", "Crime"), 99: ("Documentary", "Documentaire"),
    18: ("Drama", "Drame"), 10751: ("Family", "Familial"), 14: ("Fantasy", "Fantastique"),
    36: ("History", "Histoire"), 27: ("Horror", "Horreur"), 10402: ("Music", "Musique"),
    9648: ("Mystery", "Mystère"), 10749: ("Romance", "Romance"),
    878: ("Science Fiction", "Science-Fiction"), 53: ("Thriller", "Thriller"),
    10752: ("War", "Guerre"), 37: ("Western", "Western"),
}  # fmt: skip
TV_GENRES = {
    10759: ("Action & Adventure", "Action & Aventure"), 16: ("Animation", "Animation"),
    35: ("Comedy", "Comédie"), 80: ("Crime", "Crime"), 18: ("Drama", "Drame"),
    9648: ("Mystery", "Mystère"), 10765: ("Sci-Fi & Fantasy", "Science-Fiction & Fantastique"),
}  # fmt: skip

SYNOPSIS = {
    "en": "Invented sandbox synopsis for {title}: placeholder text, not a real record.",
    "fr": "Synopsis inventé du bac à sable pour {title} : texte de remplacement, sans fiche.",
}

# (TMDb id, title, original title if different, release date, genre ids, minutes, French rating)
# The three films of the generated media come first (scripts/release_media.py), then the old
# apps' film seeds (scripts/arr_sandbox.py TOPOLOGY, tt{id:07d} as they hold), then more titles.
FILMS: list[tuple[int, str, str, str, tuple[int, ...], int, str]] = [
    (653, "Nosferatu", "", "1922-03-04", (27, 14), 94, "12"),
    (19, "Metropolis", "", "1927-01-10", (878, 18), 153, "U"),
    (961, "The General", "", "1926-12-31", (35, 12), 78, "U"),
    (603, "The Matrix", "", "1999-03-30", (28, 878), 136, "12"),
    (27205, "Inception", "", "2010-07-15", (28, 878, 12), 148, "12"),
    (680, "Pulp Fiction", "", "1994-09-10", (53, 80), 154, "16"),
    (438631, "Dune", "", "2021-09-15", (878, 12), 155, "12"),
    (693134, "Dune Part Two", "", "2024-02-27", (878, 12), 167, "12"),
    (872585, "Oppenheimer", "", "2023-07-19", (18, 36), 181, "12"),
    (949, "Heat", "", "1995-12-15", (28, 80, 18), 170, "12"),
    (10331, "Night of the Living Dead", "", "1968-10-01", (27, 53), 96, "16"),
    (
        234,
        "The Cabinet of Dr. Caligari",
        "Das Cabinet des Dr. Caligari",
        "1920-02-26",
        (27, 18),
        76,
        "12",
    ),
    (775, "A Trip to the Moon", "Le Voyage dans la Lune", "1902-09-01", (878, 14), 14, "U"),
    (900101, "The Kid", "", "1921-02-06", (35, 18), 68, "U"),
    (900102, "Safety Last!", "", "1923-04-01", (35,), 70, "U"),
    (900103, "Sherlock Jr.", "", "1924-04-21", (35, 12), 45, "U"),
    (900104, "The Gold Rush", "", "1925-06-26", (35, 12), 95, "U"),
    (900105, "Battleship Potemkin", "Броненосец «Потёмкин»", "1925-12-24", (18, 36), 75, "12"),
    (900106, "The Phantom of the Opera", "", "1925-09-06", (27, 18), 93, "12"),
    (900107, "Faust", "", "1926-12-14", (14, 18), 106, "12"),
    (
        900108,
        "The Passion of Joan of Arc",
        "La Passion de Jeanne d'Arc",
        "1928-10-25",
        (18, 36),
        82,
        "12",
    ),
    (900109, "Man with a Movie Camera", "Человек с киноаппаратом", "1929-05-12", (99,), 68, "U"),
    (900110, "Steamboat Bill, Jr.", "", "1928-05-12", (35,), 71, "U"),
    (900111, "His Girl Friday", "", "1940-01-11", (35, 10749), 92, "U"),
    (900112, "Charade", "", "1963-12-05", (35, 9648, 10749), 113, "U"),
    (900113, "Plan 9 from Outer Space", "", "1959-07-22", (878, 27), 79, "U"),
    (900114, "Carnival of Souls", "", "1962-09-26", (27, 9648), 78, "12"),
    (900115, "The Little Shop of Horrors", "", "1960-09-14", (35, 27), 72, "U"),
    (900116, "D.O.A.", "", "1949-12-30", (80, 53), 83, "12"),
    (900117, "Nanook of the North", "", "1922-06-11", (99,), 79, "U"),
    (900118, "The Great Train Robbery", "", "1903-12-01", (37, 80), 12, "U"),
    (900119, "The Lost World", "", "1925-02-02", (12, 14), 106, "U"),
    (900120, "The Cat and the Canary", "", "1927-09-09", (27, 9648), 83, "12"),
]

# (TMDb id, name, first air date, genre ids, TVDB id, episodes per season, French rating)
SERIES: list[tuple[int, str, str, tuple[int, ...], int, tuple[int, ...], str]] = [
    (90001, "The Lighthouse Keepers", "2020-03-01", (18, 9648), 7000001, (3,), "12"),
    (1396, "Breaking Bad", "2008-01-20", (18, 80), 81189, (3, 3), "16"),
    (60059, "Better Call Saul", "2015-02-08", (18, 80), 273181, (3, 3), "12"),
    (1438, "The Wire", "2002-06-02", (18, 80), 79126, (3, 3), "16"),
    (90003, "Harbour Lights", "2019-09-12", (35, 18), 7000003, (3, 3), "U"),
]
IMDB = {653: "tt0013442", 19: "tt0017136", 961: "tt0017925"}  # as scripts/release_media.py
LIGHTHOUSE_EPISODES = ("Pilot", "The Long Night", "Low Tide")  # invented
LIGHTHOUSE_SPECIAL = "Behind the Light"  # S00E01, as the generated media

ROUTES = {
    "configuration": re.compile(r"^/3/configuration$"),
    "search-movie": re.compile(r"^/3/search/movie$"),
    "search-tv": re.compile(r"^/3/search/tv$"),
    "find": re.compile(r"^/3/find/(?P<id>[^/]+)$"),
    "genres": re.compile(r"^/3/genre/(?P<kind>movie|tv)/list$"),
    "movie": re.compile(r"^/3/movie/(?P<id>\d+)$"),
    "tv": re.compile(r"^/3/tv/(?P<id>\d+)$"),
    "season": re.compile(r"^/3/tv/(?P<id>\d+)/season/(?P<season>\d+)$"),
    "release-dates": re.compile(r"^/3/movie/(?P<id>\d+)/release_dates$"),
    "content-ratings": re.compile(r"^/3/tv/(?P<id>\d+)/content_ratings$"),
    "videos": re.compile(r"^/3/(?P<kind>movie|tv)/(?P<id>\d+)/videos$"),
    "image": re.compile(r"^/t/p/(?P<size>[a-z0-9]+)/(?P<file>[A-Za-z0-9_.-]+)$"),
}
MODES = ("rate_limit", "unauthorized", "not_found", "slow")


def plain(text: str) -> list[str]:
    """Lowercase words without accents, for the search."""
    flat = unicodedata.normalize("NFKD", text.lower())
    return [
        w
        for w in re.split(r"[^a-z0-9]+", "".join(c for c in flat if not unicodedata.combining(c)))
        if w
    ]


def slug(text: str) -> str:
    return "-".join(plain(text))


def poster_name(text: str) -> str:
    return f"/{slug(text)}.png"


def synopsis(title: str, language: str) -> str:
    return SYNOPSIS["fr" if language.startswith("fr") else "en"].format(title=title)


def video_key(seed: str) -> str:
    return "tl" + hashlib.sha256(seed.encode()).hexdigest()[:9]  # 11 letters and digits


def png(seed: str, width: int = 200, height: int = 300) -> bytes:
    """A placeholder poster: coloured bands chosen by `seed`. No text, no real artwork."""
    digest = hashlib.sha256(seed.encode()).digest()
    top, bottom = tuple(digest[0:3]), tuple(digest[3:6])
    rows = []
    for y in range(height):
        mix = y / (height - 1)
        colour = bytes(int(top[i] + (bottom[i] - top[i]) * mix) for i in range(3))
        band = (y // 30) % 2
        row = bytearray(b"\0")
        for x in range(width):
            row += colour if (x // 40 + band) % 2 else bytes(min(255, c + 24) for c in colour)
        rows.append(bytes(row))

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(b"".join(rows)))
        + chunk(b"IEND", b"")
    )


@dataclass
class Reply:
    status: int
    body: bytes
    route: str | None
    headers: dict[str, str] = field(default_factory=dict)
    kind: str = "application/json;charset=utf-8"
    mode: object = None  # the error mode that shaped this answer


def failure(status: int, code: int, message: str, **headers: str) -> Reply:
    body = {"success": False, "status_code": code, "status_message": message}
    return Reply(status, json.dumps(body).encode(), None, dict(headers))


class Catalogue:
    """The data and the routes. `answer` is pure apart from the switchable mode."""

    route_names = frozenset(ROUTES)

    def __init__(self) -> None:
        self.mode: dict[str, object] = {}
        self.lock = threading.Lock()

    # -- Modes ---------------------------------------------------------------------------

    def set_mode(self, mode: dict[str, object]) -> None:
        if mode.get("mode") not in MODES:
            raise ValueError(f"mode must be one of {', '.join(MODES)}")
        with self.lock:
            self.mode = dict(mode)

    def clear_mode(self) -> None:
        with self.lock:
            self.mode = {}

    def _take_mode(self) -> dict[str, object]:
        with self.lock:
            mode = dict(self.mode)
            count = mode.get("count")
            if isinstance(count, int):
                self.mode = {**mode, "count": count - 1} if count > 1 else {}
        return mode

    # -- Data ----------------------------------------------------------------------------

    @staticmethod
    def film(identifier: int) -> tuple | None:
        return next((f for f in FILMS if f[0] == identifier), None)

    @staticmethod
    def show(identifier: int) -> tuple | None:
        return next((s for s in SERIES if s[0] == identifier), None)

    @staticmethod
    def genre_rows(ids: tuple[int, ...], table: dict, language: str) -> list[dict]:
        column = 1 if language.startswith("fr") else 0
        return [{"id": g, "name": table[g][column]} for g in ids if g in table]

    def film_card(self, row: tuple, language: str) -> dict:
        identifier, title, original, date, genres, _, _ = row
        return {
            "adult": False, "backdrop_path": poster_name(title + " backdrop"),
            "genre_ids": list(genres), "id": identifier,
            "original_language": "en", "original_title": original or title,
            "overview": synopsis(title, language), "popularity": 10.5,
            "poster_path": poster_name(title), "release_date": date, "title": title,
            "video": False, "vote_average": 7.4, "vote_count": 1200,
        }  # fmt: skip

    def film_details(self, row: tuple, language: str) -> dict:
        identifier, title, original, date, genres, minutes, _ = row
        return {
            **{k: v for k, v in self.film_card(row, language).items() if k != "genre_ids"},
            "belongs_to_collection": None, "budget": 0,
            "genres": self.genre_rows(genres, MOVIE_GENRES, language),
            "homepage": "", "imdb_id": IMDB.get(identifier, f"tt{identifier:07d}"),
            "origin_country": ["US"],
            "production_companies": [], "production_countries": [], "revenue": 0,
            "runtime": minutes, "spoken_languages": [], "status": "Released", "tagline": "",
        }  # fmt: skip

    def show_card(self, row: tuple, language: str) -> dict:
        identifier, name, date, genres, _, _, _ = row
        return {
            "adult": False, "backdrop_path": poster_name(name + " backdrop"),
            "genre_ids": list(genres), "id": identifier, "origin_country": ["US"],
            "original_language": "en", "original_name": name,
            "overview": synopsis(name, language), "popularity": 8.2,
            "poster_path": poster_name(name), "first_air_date": date, "name": name,
            "vote_average": 8.1, "vote_count": 900,
        }  # fmt: skip

    def seasons(self, row: tuple) -> list[dict]:
        identifier, name, date, _, _, per_season, _ = row
        rows = []
        if identifier == 90001:  # the generated media's series has a specials season
            rows.append(self._season_card(identifier, name, 0, 1, date))
        rows += [
            self._season_card(identifier, name, number, count, date)
            for number, count in enumerate(per_season, 1)
        ]
        return rows

    @staticmethod
    def _season_card(identifier: int, name: str, number: int, count: int, date: str) -> dict:
        title = "Specials" if number == 0 else f"Season {number}"
        return {
            "air_date": date, "episode_count": count, "id": identifier * 100 + number,
            "name": title, "overview": f"Invented sandbox season of {name}.",
            "poster_path": poster_name(f"{name} {title}"), "season_number": number,
            "vote_average": 7.0,
        }  # fmt: skip

    def show_details(self, row: tuple, language: str) -> dict:
        identifier, name, date, genres, tvdb, per_season, _ = row
        seasons = self.seasons(row)
        airing = identifier == 90001  # New episodes are published during the sandbox scenario.
        return {
            **{k: v for k, v in self.show_card(row, language).items() if k != "genre_ids"},
            "created_by": [], "episode_run_time": [45],
            "genres": self.genre_rows(genres, TV_GENRES, language), "homepage": "",
            "in_production": airing, "languages": ["en"], "last_air_date": date,
            "networks": [], "number_of_episodes": sum(per_season),
            "number_of_seasons": len(per_season), "production_companies": [],
            "seasons": seasons, "status": "Returning Series" if airing else "Ended",
            "tagline": "", "type": "Scripted",
        }  # fmt: skip

    def season_details(self, row: tuple, number: int, language: str) -> dict | None:
        identifier, name, date, _, _, per_season, _ = row
        if number == 0 and identifier == 90001:
            names = [LIGHTHOUSE_SPECIAL]
        elif 1 <= number <= len(per_season):
            count = per_season[number - 1]
            names = (
                list(LIGHTHOUSE_EPISODES)
                if identifier == 90001
                else [f"Episode {n}" for n in range(1, count + 1)]
            )
        else:
            return None
        episodes = [
            {
                "air_date": date, "episode_number": n, "episode_type": "standard",
                "id": identifier * 10000 + number * 100 + n, "name": title,
                "overview": synopsis(f"{name} S{number:02d}E{n:02d}", language),
                "production_code": "", "runtime": 45 if number else 20,
                "season_number": number, "show_id": identifier, "still_path": None,
                "vote_average": 7.5, "vote_count": 10,
            }
            for n, title in enumerate(names, 1)
        ]  # fmt: skip
        return {
            "_id": f"sandbox-{identifier}-{number}", "air_date": date, "episodes": episodes,
            "name": "Specials" if number == 0 else f"Season {number}",
            "overview": f"Invented sandbox season of {name}.",
            "id": identifier * 100 + number,
            "poster_path": poster_name(f"{name} season {number}"), "season_number": number,
            "vote_average": 7.0,
        }  # fmt: skip

    # -- Routes --------------------------------------------------------------------------

    @staticmethod
    def match(path: str) -> tuple[str, dict[str, str]] | None:
        for name, pattern in ROUTES.items():
            found = pattern.match(path)
            if found:
                return name, found.groupdict()
        return None

    def answer(self, method: str, target: str, headers: dict[str, str], body: bytes = b"") -> Reply:
        """One TMDb request: its status, body and the name of the route that served it."""
        parts = urlsplit(target)
        query = {k: v[0] for k, v in parse_qs(parts.query).items()}
        matched = self.match(parts.path)
        if method not in ("GET", "HEAD"):
            return failure(405, 5, "Invalid method.")
        if matched is None:
            return failure(404, 34, "The resource you requested could not be found.")
        name, args = matched
        if name == "image":
            return self.image(args)
        reply = self._api(name, args, query, headers)
        reply.route = name
        return reply

    @staticmethod
    def image(args: dict[str, str]) -> Reply:
        return Reply(
            200, png(args["file"]), "image", {"Cache-Control": "max-age=86400"}, "image/png"
        )

    def _api(
        self, name: str, args: dict[str, str], query: dict[str, str], headers: dict[str, str]
    ) -> Reply:
        mode = self._take_mode()
        kind = mode.get("mode")
        reply = self._shaped(name, args, query, headers, kind, mode)
        reply.mode = kind
        return reply

    def _shaped(
        self,
        name: str,
        args: dict[str, str],
        query: dict[str, str],
        headers: dict[str, str],
        kind: object,
        mode: dict[str, object],
    ) -> Reply:
        if kind == "slow":
            time.sleep(float(str(mode.get("delay") or 2)))
        if kind == "rate_limit":
            wait = str(int(str(mode.get("retry_after") or 3)))
            return failure(
                429, 25, "Your request count is over the allowed limit.", **{"Retry-After": wait}
            )
        has_key = bool(query.get("api_key")) or headers.get("authorization", "").startswith(
            "Bearer "
        )
        if kind == "unauthorized" or not has_key:
            return failure(401, 7, "Invalid API key: you must be granted a valid key.")
        if kind == "not_found":
            return failure(404, 34, "The resource you requested could not be found.")
        language = query.get("language", "en-US")
        found = self._serve(name, args, query, language)
        if found is None:
            return failure(404, 34, "The resource you requested could not be found.")
        return Reply(200, json.dumps(found, ensure_ascii=False).encode(), name)

    def _serve(self, name: str, args: dict[str, str], query: dict[str, str], language: str):
        if name == "configuration":
            return {
                "images": {
                    "base_url": "http://image.tmdb.org/t/p/", "secure_base_url": "https://image.tmdb.org/t/p/",
                    "backdrop_sizes": ["w300", "w780", "w1280", "original"],
                    "poster_sizes": ["w92", "w154", "w185", "w342", "w500", "w780", "original"],
                },
                "change_keys": [],
            }  # fmt: skip
        if name == "genres":
            table = MOVIE_GENRES if args["kind"] == "movie" else TV_GENRES
            return {"genres": self.genre_rows(tuple(table), table, language)}
        if name in ("search-movie", "search-tv"):
            return self._search(name, query, language)
        if name == "find":
            return self._find(args["id"], query)
        identifier = int(args["id"])
        if (
            name == "movie"
            or (name == "videos" and args["kind"] == "movie")
            or name == "release-dates"
        ):
            row = self.film(identifier)
            if row is None:
                return None
            if name == "movie":
                return self.film_details(row, language)
            if name == "release-dates":
                return self._release_dates(row)
            return self._videos(row[1], identifier)
        row = self.show(identifier)
        if row is None:
            return None
        if name == "tv":
            return self.show_details(row, language)
        if name == "season":
            return self.season_details(row, int(args["season"]), language)
        if name == "content-ratings":
            return {
                "id": identifier,
                "results": [{"descriptors": [], "iso_3166_1": "FR", "rating": row[6]}],
            }
        return self._videos(row[1], identifier)

    def _search(self, name: str, query: dict[str, str], language: str) -> dict:
        words = plain(query.get("query", ""))
        movies = name == "search-movie"
        year = query.get("year" if movies else "first_air_date_year", "")
        rows = []
        for row in FILMS if movies else SERIES:
            title = [row[1], row[2]] if movies else [row[1]]
            date = str(row[3] if movies else row[2])
            if words and any(set(words) <= set(plain(t)) for t in title if t):
                if not year or date.startswith(year):
                    rows.append(
                        self.film_card(row, language) if movies else self.show_card(row, language)
                    )
        page = int(query.get("page") or 1)
        return {
            "page": page, "results": rows if page == 1 else [],
            "total_pages": 1, "total_results": len(rows),
        }  # fmt: skip

    def _find(self, external: str, query: dict[str, str]) -> dict:
        found = [
            s for s in SERIES if query.get("external_source") == "tvdb_id" and str(s[4]) == external
        ]
        return {
            "movie_results": [], "person_results": [], "tv_episode_results": [],
            "tv_results": [self.show_card(s, "en-US") for s in found], "tv_season_results": [],
        }  # fmt: skip

    @staticmethod
    def _release_dates(row: tuple) -> dict:
        def entry(country: str, certification: str) -> dict:
            return {
                "iso_3166_1": country,
                "release_dates": [{
                    "certification": certification, "descriptors": [], "iso_639_1": "",
                    "note": "", "release_date": row[3] + "T00:00:00.000Z", "type": 3,
                }],
            }  # fmt: skip

        us = {"U": "G", "12": "PG-13", "16": "R"}[row[6]]
        return {"id": row[0], "results": [entry("FR", row[6]), entry("US", us)]}

    @staticmethod
    def _videos(title: str, identifier: int) -> dict:
        return {
            "id": identifier,
            "results": [{
                "iso_639_1": "fr", "iso_3166_1": "FR", "name": f"Bande-annonce de {title}",
                "key": video_key(f"{identifier}"), "site": "YouTube", "size": 1080,
                "type": "Trailer", "official": True, "published_at": "2020-01-01T00:00:00.000Z",
                "id": f"sandbox-{identifier}",
            }],
        }  # fmt: skip


def unserved(log: list[dict]) -> list[dict]:
    """The contract check: the requests TorrentLinker made that no route here serves."""
    return [line for line in log if line.get("route") is None]


def routes_served() -> list[str]:
    return sorted(ROUTES)


class Handler(BaseHTTPRequestHandler):
    catalogue: Catalogue
    log: Path | None = None
    protocol_version = "HTTP/1.1"

    def log_message(self, *args: object) -> None:  # the JSON log below replaces stderr
        return

    def _send(self, reply: Reply) -> None:
        self.send_response(reply.status)
        self.send_header("Content-Type", reply.kind)
        self.send_header("Content-Length", str(len(reply.body)))
        for key, value in reply.headers.items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(reply.body)

    def _record(self, reply: Reply, started: float) -> None:
        if self.log is None:
            return
        target = re.sub(r"(api_key=)[^&]*", r"\1-", self.path)
        mode = reply.mode
        line = {
            "time": started, "client": self.client_address[0], "method": self.command,
            "host": self.headers.get("Host", ""),
            "path": target, "status": reply.status, "route": reply.route, "mode": mode,
        }  # fmt: skip
        with self.catalogue.lock, self.log.open("a", encoding="utf-8") as out:
            out.write(json.dumps(line) + "\n")

    def _control(self) -> bool:
        path = urlsplit(self.path).path
        if not path.startswith("/__sandbox/"):
            return False
        body: dict[str, object] = {"ok": True}
        status = 200
        if path == "/__sandbox/routes":
            body = {"routes": sorted(self.catalogue.route_names)}
        elif path == "/__sandbox/mode" and self.command == "PUT":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                self.catalogue.set_mode(json.loads(self.rfile.read(length) or b"{}"))
            except (ValueError, TypeError) as error:
                status, body = 400, {"error": str(error)}
        elif path == "/__sandbox/mode" and self.command == "DELETE":
            self.catalogue.clear_mode()
        elif path != "/__sandbox/ping":
            status, body = 404, {"error": "unknown control route"}
        self._send(Reply(status, json.dumps(body).encode(), None))
        return True

    def do_GET(self) -> None:
        started = time.time()
        if self._control():
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = -1
        if not 0 <= length <= 16_384 or self.headers.get("Transfer-Encoding"):
            self.close_connection = True
            reply = failure(400, 5, "Invalid sandbox request length.")
        else:
            reply = self.catalogue.answer(
                self.command,
                self.path,
                {k.lower(): v for k, v in self.headers.items()},
                self.rfile.read(length) if length else b"",
            )
        self._record(reply, started)
        self._send(reply)

    do_HEAD = do_GET
    do_PUT = do_POST = do_DELETE = do_GET


def serve(
    catalogue: Catalogue,
    log: Path | None,
    port: int = 0,
    host: str = "127.0.0.1",
    context: ssl.SSLContext | None = None,
) -> ThreadingHTTPServer:
    """A server on `port` (0 picks one); plain HTTP, or HTTPS with `context`. The caller runs
    `serve_forever` (the container's main) or a thread (the tests)."""
    handler = type("TmdbHandler", (Handler,), {"catalogue": catalogue, "log": log})
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    if context is not None:
        server.socket = context.wrap_socket(server.socket, server_side=True)
    return server


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--cert", type=Path, required=True)
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--host", default="0.0.0.0")  # noqa: S104 - inside the sandbox network
    parser.add_argument("--other-apps", action="store_true")
    parser.add_argument("--subtitles", action="store_true")
    args = parser.parse_args()
    args.data.mkdir(parents=True, exist_ok=True)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(args.cert, args.key)
    if args.other_apps:
        from release_provider_catalogue import ProviderCatalogue

        catalogue: Catalogue = ProviderCatalogue(args.data)
    elif args.subtitles:
        from release_subtitle_catalogue import Catalogue as SubtitleCatalogue

        catalogue = SubtitleCatalogue()
    else:
        catalogue = Catalogue()
    log = args.data / "tmdb-http.jsonl"
    tls = serve(catalogue, log, TLS_PORT, args.host, context)
    control = serve(catalogue, log, CONTROL_PORT, args.host)
    threading.Thread(target=tls.serve_forever, daemon=True).start()
    control.serve_forever()


if __name__ == "__main__":
    main()
