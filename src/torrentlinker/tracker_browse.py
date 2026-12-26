"""« Sur le tracker »: the films, series and albums the Trackers hold, on one page.

The film and series indexes (tracker_films, tracker_series) stay the source of what exists and
of who may see it; this module only reads what a visitor browses by (genre, year, language and
quality of a release, rating, people) and adds the index of albums. Everything comes from the
local Catalogue; c411 is asked only for words nothing here matches (`near`). Albums are the
Owner's alone, since a Member cannot ask for one yet."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path
from typing import Any

import httpx

from torrentlinker.accounts import Permission
from torrentlinker.media_tracker import plain
from torrentlinker.music_matching import base_music_key

KINDS = ("films", "series", "albums")
SORTS = ("new", "shared", "rated", "year", "title")
ROW = 24  # titles in a row
TILES = 12
WELL_RATED = 7.5  # the "Bien notés" row
WIDELY_SHARED = 15  # seeders a title of that row has at least
ALBUMS_AGE = 600  # seconds the album index is served before it is read again
SEEN_AGE = 60.0  # seconds a visitor's titles are kept (a series they start downloading…)
SEEN_KEPT = 12  # visitors and kinds kept at once
NEAR = 12  # titles of a kind c411's own search may propose
NEAR_AGE = 600.0  # seconds one of its answers is kept
NEAR_KEPT = 60
COVER = re.compile(r"https://(?:cdn-images|e-cdns-images)\.dzcdn\.net/images/cover/[0-9a-f]{20,64}")

# c411 gives some genres in English and TMDb's in French: one name for one genre.
GENRES = {
    "Drama": "Drame",
    "Comedy": "Comédie",
    "Documentary": "Documentaire",
    "History": "Histoire",
    "Family": "Familial",
    "Horror": "Horreur",
    "Animated": "Animation",
    "Adventure": "Aventure",
    "Mystery": "Mystère",
    "Fantasy": "Fantastique",
    "War": "Guerre",
    "Music": "Musique",
    "Science Fiction": "Science-Fiction",
    "Action & Adventure": "Action et aventure",
    "Kids": "Enfants",
    "Reality": "Téléréalité",
    "War & Politics": "Guerre et politique",
    "Electronic": "Électro",
    "Electro": "Électro",
    "Classical": "Classique",
}
_QUEBEC = re.compile(r"\b(?:VFQ|QU[EÉ]B[EÉ]COIS)\b", re.I)
_FRENCH = re.compile(r"\b(?:MULTI|TRUEFRENCH|FRENCH|VFF|VF2|VFI|VOF|VF)\d?\b", re.I)
_FRANCE = re.compile(r"\b(?:MULTI|TRUEFRENCH|VFF|VF2|VFI|VOF)\d?\b", re.I)
_SUBTITLED = re.compile(r"\b(?:VOSTFR|VOSTF|SUBFRENCH|VFSTFR)\b", re.I)
_RESOLUTION = re.compile(r"\b(2160|1080|720)[pi]\b|\b(4K|UHD)\b", re.I)


@lru_cache(maxsize=200_000)
def release_facets(name: str) -> tuple[str, str]:
    """The language a release name announces (fr, vfq, vostfr, vo) and its quality ("" when it
    names none)."""
    text = name.replace("_", " ")
    if _QUEBEC.search(text) and not _FRANCE.search(text):
        spoken = "vfq"
    elif _FRENCH.search(text):
        spoken = "fr"
    else:
        spoken = "vostfr" if _SUBTITLED.search(text) else "vo"
    found = _RESOLUTION.search(text)
    quality = "" if not found else "2160p" if found[2] or found[1] == "2160" else f"{found[1]}p"
    return spoken, quality


@dataclass(slots=True)
class Title:
    """What one film, series or album is browsed by. `source` is what its card is drawn from."""

    id: str
    title: str
    text: str  # what a search matches, spelled plainly
    year: int
    genres: tuple[str, ...]
    seeders: int
    added: float
    rating: float = 0.0
    people: tuple[str, ...] = ()
    who: str = ""
    facets: frozenset[tuple[str, str]] = frozenset()
    kind: str = ""  # an album's: album, ep, live, compilation, single
    formats: frozenset[str] = frozenset()
    poster: bool = False
    have: bool = False
    yours: bool = False  # an album by an artist of the library
    source: Any = None


@dataclass(frozen=True, slots=True)
class Filters:
    genre: str = ""
    year_from: int = 0
    year_to: int = 0
    language: str = ""
    quality: str = ""
    rating: float = 0.0
    kind: str = ""
    format: str = ""
    person: str = ""
    absent: bool = False

    def keep(self, t: Title) -> bool:
        # The language and the quality have to be those of one same release.
        return (
            (not self.genre or self.genre in t.genres)
            and (not self.year_from or t.year >= self.year_from)
            and (not self.year_to or 0 < t.year <= self.year_to)
            and (not self.rating or t.rating >= self.rating)
            and (not self.kind or t.kind == self.kind)
            and (not self.format or self.format in t.formats)
            and (not self.absent or not t.have)
            and (not self.person or plain(self.person) in map(plain, t.people))
            and (
                not (self.language or self.quality)
                or any(
                    (not self.language or language == self.language)
                    and (not self.quality or quality == self.quality)
                    for language, quality in t.facets
                )
            )
        )


ORDER: dict[str, Callable[[Title], Any]] = {
    "new": lambda t: (-t.added, t.text),
    "shared": lambda t: (-t.seeders, t.text),
    "rated": lambda t: (-t.rating, -t.seeders),
    "year": lambda t: (-t.year, t.text),
    "title": lambda t: t.text,
}


def _genres(names: Iterable[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(GENRES.get(n, n) for n in names if n))


def _people(credits: dict[str, Any]) -> tuple[str, ...]:
    names = f"{credits.get('actors') or ''}, {credits.get('director') or ''}".split(",")
    return tuple(dict.fromkeys(n.strip() for n in names if n.strip()))


def _said(words: list[str], text: str) -> bool:
    """Every word starts one of the text's words."""
    spaced = " " + text
    return all(" " + word in spaced for word in words)


def _titled(words: list[str], title: Title) -> bool:
    """Every word is of the title; a year may be the title's own ("dune 1984")."""
    if _said(words, title.text):
        return True
    others = [w for w in words if w != str(title.year)]
    return bool(others) and len(others) < len(words) and _said(others, title.text)


def top_genres(titles: Iterable[Title], limit: int = 0) -> list[str]:
    counts: dict[str, int] = {}
    for title in titles:
        for genre in title.genres:
            counts[genre] = counts.get(genre, 0) + 1
    names = sorted(counts, key=lambda g: (-counts[g], g))
    return names[:limit] if limit else names


def album_id(key: tuple[str, str]) -> str:
    return hashlib.sha256("\n".join(key).encode()).hexdigest()[:16]


@dataclass
class Album:
    """One album, whatever the number of its releases."""

    id: str
    key: tuple[str, str]
    title: str
    artist: str
    year: int = 0
    kind: str = ""
    genres: tuple[str, ...] = ()
    cover: str = ""
    releases: list[dict[str, Any]] = field(default_factory=list)


class TrackerBrowse:
    def __init__(self, media: Any):
        self.media = media
        self._albums: tuple[float, list[Album], dict[str, Album]] | None = None
        self._albums_lock = threading.Lock()
        self._reading = False
        self._seen: dict[Any, tuple[Any, tuple, float, list[Title]]] = {}
        self._seen_lock = threading.Lock()
        self._facts: dict[str, tuple[Any, dict[str, Title]]] = {}
        self._near: dict[str, tuple[float, list[dict[str, Any]]]] = {}
        with media.lock, media.db:
            media.db.execute(
                "CREATE TABLE IF NOT EXISTS album_cover (url TEXT PRIMARY KEY, artwork TEXT)"
            )

    # -- What a visitor may browse ----------------------------------------------------------

    @staticmethod
    def kinds(actor: Any) -> list[str]:
        if actor.owner:
            return list(KINDS)
        kinds = ["films"] if actor.holds(Permission.FILMS) else []
        if actor.holds(Permission.SERIES) or actor.holds(Permission.ANIME):
            kinds.append("series")
        return kinds

    def titles(self, kind: str, client_id: str, setup: Any, actor: Any) -> list[Title]:
        if kind not in self.kinds(actor):
            raise KeyError(kind)
        if kind == "albums":
            index: Any = self.albums()
        else:
            index = self.media._film_index() if kind == "films" else self.media.series_index()
        # One page asks for the same titles several times, and a search once per pause while
        # typing: they are kept against the index, the library and the visitor's rules.
        key = (kind, client_id, actor)
        library = self.media.items_revision(client_id)
        now = time.monotonic()
        with self._seen_lock:
            kept = self._seen.get(key)
        if kept and kept[0] is index and kept[1] == library and now - kept[2] < SEEN_AGE:
            return kept[3]
        if kind == "albums":
            found = self._album_titles(client_id)
        else:
            read = self._films if kind == "films" else self._series
            found = read(client_id, setup, actor)
        with self._seen_lock:
            self._seen.pop(key, None)
            self._seen[key] = (index, library, now, found)
            while len(self._seen) > SEEN_KEPT:
                self._seen.pop(next(iter(self._seen)))
        return found

    def _known(self, kind: str, index: Any, read: Callable[[], dict[str, Title]]):
        """The facts of an index, read once for as long as that index is served."""
        cached = self._facts.get(kind)
        if cached is None or cached[0] is not index:
            cached = self._facts[kind] = (index, read())
        return cached[1]

    def _films(self, client_id: str, setup: Any, actor: Any) -> list[Title]:
        media = self.media
        index = media._film_index()

        def read() -> dict[str, Title]:
            found = {}
            for film in index:
                credits = film["credits"] or film["listed"]
                people = _people(credits)
                found[film["id"]] = Title(
                    id=film["id"],
                    title=film["title"],
                    text=plain(f"{film['title']} {film['original_title']}"),
                    year=int(film["year"]) if str(film["year"]).isdigit() else 0,
                    genres=_genres(film["genres"]),
                    seeders=film["seeders"],
                    added=film["published_at"] or film["position"],
                    rating=float(credits.get("audience_score") or 0),
                    people=people,
                    who=plain(" | ".join(people)),
                    facets=frozenset(release_facets(r["name"]) for r in film["releases"]),
                    poster=bool(film["poster"]),
                )
            return found

        facts = self._known("films", index, read)
        rules = {k: v for k, v in media._rules(actor).items() if k != "choose"}
        return [
            _held(facts[film["id"]], held, (film, held))
            for film, held in media._films_found(client_id, **rules)
            if film["id"] in facts
        ]

    def _series(self, client_id: str, setup: Any, actor: Any) -> list[Title]:
        from torrentlinker import tracker_series_view as view

        index = self.media.series_index()

        def read() -> dict[str, Title]:
            found = {}
            for entry in index:
                meta = entry["meta"] or {}
                credits = json.loads(meta["credits"]) if meta.get("credits") else {}
                people = _people(credits)
                found[entry["id"]] = Title(
                    id=entry["id"],
                    title=entry["title"],
                    text=plain(f"{entry['title']} {meta.get('original_title') or ''}"),
                    year=int(meta["year"]) if str(meta.get("year") or "").isdigit() else 0,
                    genres=_genres(json.loads(meta.get("genres") or "[]")),
                    seeders=max((r["seeders"] for r in entry["releases"]), default=0),
                    added=max((r["position"] or 0 for r in entry["releases"]), default=0),
                    rating=float(credits.get("audience_score") or 0),
                    people=people,
                    who=plain(" | ".join(people)),
                    facets=frozenset(release_facets(r["name"]) for r in entry["releases"]),
                    poster=bool(meta.get("poster")),
                )
            return found

        facts = self._known("series", index, read)
        return [
            _held(facts[card["tseries"]], bool(card["in_library"]), card)
            for card in view.catalogue(self.media, client_id, actor)
            if card["tseries"] in facts
        ]

    # -- Albums -------------------------------------------------------------------------------

    def _read_albums(self) -> list[Album]:
        media = self.media
        albums: dict[tuple[str, str], Album] = {}
        setup = media.setup(None)
        for site in media._catalogue_trackers(setup):
            store = media._site_store(setup, site)
            if not hasattr(store, "catalogue_music"):
                continue
            for row, meta in store.catalogue_music():
                music = meta.get("music") if isinstance(meta, dict) else None
                if not isinstance(music, dict) or not (music.get("artist") and music.get("title")):
                    continue
                key = base_music_key(music)
                if not all(key):
                    continue
                album = albums.get(key)
                if album is None:
                    album = albums[key] = Album(
                        album_id(key), key, str(music["title"]), str(music["artist"])
                    )
                year = str(music.get("year") or "")[:4]
                cover = COVER.match(str(meta.get("posterUrl") or ""))
                album.year = album.year or (int(year) if year.isdigit() else 0)
                album.kind = album.kind or str(music.get("type") or "").casefold()
                album.genres = album.genres or _genres(
                    str(g).split("/")[0].strip().capitalize() for g in music.get("genres") or []
                )
                album.cover = album.cover or (cover[0] if cover else "")
                album.releases.append(
                    {
                        "tracker": site,
                        "hash": row.infohash.lower(),
                        "name": row.title,
                        "size": row.size,
                        "seeders": row.seeders,
                        "category": row.category,
                        "download_url": row.download_url,
                        "published_at": getattr(row, "published_at", None) or 0,
                        "quality": str(meta.get("quality") or "").split(" (")[0],
                    }
                )
        for album in albums.values():
            album.releases.sort(key=lambda r: (not r["quality"].startswith("FLAC"), -r["seeders"]))
        return list(albums.values())

    def refresh_albums(self) -> None:
        """Read the Catalogue's music now; one reader at a time, the others keep what they had."""
        with self._albums_lock:
            if self._reading:
                return
            self._reading = True
        try:
            albums = self._read_albums()
            self._albums = (time.monotonic(), albums, {a.id: a for a in albums})
        finally:
            self._reading = False

    def albums(self) -> list[Album] | None:
        """Every album, None while they are read for the first time. Sixty thousand listings
        take a few seconds: they are read beside the request, never in it."""
        cached = self._albums
        if (cached is None or time.monotonic() - cached[0] > ALBUMS_AGE) and not self._reading:
            threading.Thread(target=self._refresh_quietly, name="album-index", daemon=True).start()
        return cached[1] if cached else None

    def _refresh_quietly(self) -> None:
        try:
            self.refresh_albums()
        except Exception:  # the page keeps what it had and the next visit reads again
            logging.getLogger(__name__).warning("The album index was not read.", exc_info=True)

    def unread(self) -> bool:
        return self._albums is None

    def album(self, identifier: str) -> Album:
        if self._albums is None or identifier not in self._albums[2]:
            raise KeyError(identifier)
        return self._albums[2][identifier]

    def album_release(self, infohash: str) -> dict[str, Any] | None:
        """The release of an album, as `tracker_entry` gives a film's."""
        for album in self.albums() or []:
            for release in album.releases:
                if release["hash"] == infohash:
                    return {"title": album.title, "releases": album.releases, "release": release}
        return None

    def _owned_music(self, client_id: str) -> tuple[set[tuple[str, str]], set[str]]:
        with self.media.reading() as db:
            rows = db.execute(
                "SELECT DISTINCT c_artist, c_album FROM media_items WHERE client=? AND"
                " c_kind='music'",
                (client_id,),
            ).fetchall()
        albums = {base_music_key({"artist": r[0] or "", "title": r[1] or ""}) for r in rows}
        return {k for k in albums if all(k)}, {artist for artist, _ in albums if artist}

    def _album_title(self, album: Album, owned: set, artists: set) -> Title:
        return Title(
            id=album.id,
            title=album.title,
            text=plain(f"{album.title} {album.artist}"),
            year=album.year,
            genres=album.genres,
            seeders=max(r["seeders"] for r in album.releases),
            added=max(r["published_at"] for r in album.releases),
            kind=album.kind,
            formats=frozenset(r["quality"].split(" ")[0] for r in album.releases if r["quality"]),
            poster=bool(album.cover),
            have=album.key in owned,
            yours=album.key[0] in artists,
            source=album,
        )

    def _album_titles(self, client_id: str) -> list[Title]:
        owned, artists = self._owned_music(client_id)
        return [self._album_title(a, owned, artists) for a in self.albums() or []]

    def artist_albums(self, client_id: str, name: str) -> list[dict[str, Any]]:
        """The albums of one artist, newest first."""
        artist = base_music_key({"artist": name, "title": "x"})[0]
        owned, artists = self._owned_music(client_id)
        found = [a for a in self.albums() or [] if artist and a.key[0] == artist]
        found.sort(key=lambda a: (-a.year, a.title))
        return [self._album_card(self._album_title(a, owned, artists)) for a in found]

    def cover(self, identifier: str) -> Path | None:
        """An album's cover, downloaded once and kept as the posters are."""
        from torrentlinker import media_artwork

        try:
            url = self.album(identifier).cover
        except KeyError:
            return None
        if not url:
            return None
        media = self.media
        with media_artwork.download_lock(f"album:{url}"):
            with media.lock:
                kept = media.db.execute(
                    "SELECT artwork FROM album_cover WHERE url=?", (url,)
                ).fetchone()
            image = kept["artwork"] if kept else ""
            if not image:
                from torrentlinker.assistant.images import fetch_image

                data, _ = fetch_image(f"{url}/300x300-000000-80-0-0.jpg")
                image = media.cache_artwork(data)
                with media.lock, media.db:
                    media.db.execute(
                        "INSERT OR REPLACE INTO album_cover VALUES (?,?)", (url, image)
                    )
        if not re.fullmatch(r"asset:[a-f0-9]{64}\.(png|webp)", image):
            return None
        return media.agent.setup.path.parent / "media-artwork" / image[6:]

    # -- Cards --------------------------------------------------------------------------------

    @staticmethod
    def _album_card(title: Title) -> dict[str, Any]:
        album: Album = title.source
        shown = ("tracker", "hash", "name", "size", "seeders", "quality", "published_at")
        return {
            "id": "album-" + album.id,
            "kind": "music",
            "talbum": album.id,
            "title": album.title,
            "artist": album.artist,
            "year": str(album.year or ""),
            "type": album.kind,
            "genre": ", ".join(album.genres),
            "artwork": bool(album.cover),
            "in_library": title.have,
            "releases": [{k: r[k] for k in shown} for r in album.releases[:20]],
        }

    def cards(self, kind: str, titles: list[Title], setup: Any, actor: Any) -> list[dict]:
        if kind == "albums":
            return [self._album_card(t) for t in titles]
        if kind == "films":
            cards = self.media.film_cards(setup, actor, [t.source for t in titles])
        else:
            cards = [{k: v for k, v in t.source.items() if not k.startswith("_")} for t in titles]
        return [
            {
                **card,
                "genre": ", ".join(title.genres) or card.get("genre"),
                "audience_score": card.get("audience_score") or title.rating or None,
            }
            for card, title in zip(cards, titles, strict=True)
        ]

    # -- The page -------------------------------------------------------------------------------

    def _waiting(self, kinds: list[str]) -> list[str]:
        """The kinds whose index is not read yet: the page says so and asks again."""
        waiting = []
        for kind in kinds:
            if kind == "albums":
                empty = self.albums() is None
            else:
                empty = not (
                    self.media._film_index() if kind == "films" else self.media.series_index()
                )
            if empty:
                waiting.append(kind)
        return waiting

    def landing(self, client_id: str, setup: Any, actor: Any, scope: str) -> dict[str, Any]:
        """The rows and genre tiles of one kind, or a first look at each of them ("all")."""
        kinds = self.kinds(actor) if scope == "all" else [scope]
        rows: list[dict[str, Any]] = []
        tiles: list[dict[str, Any]] = []
        genres: list[str] = []

        def row(key: str, kind: str, titles: list[Title], order: str) -> None:
            chosen = _varied(sorted(titles, key=ORDER[order]), kind)
            if chosen:
                cards = self.cards(kind, chosen, setup, actor)
                rows.append({"key": key, "kind": kind, "rows": cards})

        for kind in kinds:
            titles = self.titles(kind, client_id, setup, actor)
            if kind == "albums":
                row("yours", kind, [t for t in titles if t.yours and not t.have], "shared")
            row("new", kind, titles, "new")
            if scope != "all":
                row("shared", kind, titles, "shared")
                if kind != "albums":
                    worth = [
                        t
                        for t in titles
                        if t.rating >= WELL_RATED and not t.have and t.seeders > WIDELY_SHARED
                    ]
                    row("rated", kind, worth, "shared")
                genres = sorted(top_genres(titles, 40), key=plain)
            if scope != "all" or not tiles:
                tiles = self._tiles(kind, titles)
        return {
            "rows": rows,
            "tiles": tiles,
            "genres": genres,
            "kinds": self.kinds(actor),
            "loading": self._waiting(kinds),
        }

    @staticmethod
    def _tiles(kind: str, titles: list[Title]) -> list[dict[str, Any]]:
        """The most common genres, each with the poster of its most shared title."""
        tiles, used = [], set()
        prefix = {"films": "film-", "series": "tseries-", "albums": "album-"}[kind]
        for genre in top_genres(titles, TILES):
            pictured = (
                t for t in titles if t.genres[:1] == (genre,) and t.poster and t.id not in used
            )
            best = max(pictured, key=lambda t: t.seeders, default=None)
            if best:
                used.add(best.id)
            tiles.append(
                {"genre": genre, "kind": kind, "picture": prefix + best.id if best else ""}
            )
        return tiles

    def grid(
        self,
        client_id: str,
        setup: Any,
        actor: Any,
        kind: str,
        filters: Filters,
        sort: str,
        offset: int,
        limit: int,
    ) -> dict[str, Any]:
        titles = self.titles(kind, client_id, setup, actor)
        found = sorted((t for t in titles if filters.keep(t)), key=ORDER[sort])
        more = offset + limit < len(found)
        return {
            "rows": self.cards(kind, found[offset : offset + limit], setup, actor),
            "total": len(found),
            "has_more": more,
            "next_offset": offset + limit if more else None,
            "genres": sorted(top_genres(titles, 40), key=plain),
            "loading": self._waiting([kind]),
        }

    def search(
        self, client_id: str, setup: Any, actor: Any, scope: str, q: str, offset: int, limit: int
    ) -> dict[str, Any]:
        """Titles, original titles, artists and people. `offset` pages the results of one kind."""
        words = plain(q).split()
        kinds = self.kinds(actor) if scope == "all" else [scope]
        whole = " ".join(words)
        people: dict[str, int] = {}
        results = []

        def rank(t: Title) -> tuple[int, int, str]:
            name = plain(t.title)
            near = 0 if name == whole else 1 if name.startswith(whole) else 2
            return near, -t.seeders, t.text

        for kind in kinds if words else []:
            titles = self.titles(kind, client_id, setup, actor)
            for t in titles:
                if t.who and _said(words, t.who):
                    for name in t.people:
                        if _said(words, plain(name)):
                            people[name] = people.get(name, 0) + 1
            found = sorted((t for t in titles if _titled(words, t)), key=rank)
            if found:
                page = found[offset : offset + limit]
                results.append(
                    {
                        "kind": kind,
                        "total": len(found),
                        "rows": self.cards(kind, page, setup, actor),
                        "has_more": offset + limit < len(found),
                    }
                )
        named = sorted(people, key=lambda n: (-people[n], n))[:6]
        return {
            "people": [{"name": n, "count": people[n]} for n in named],
            "results": results,
            "loading": self._waiting(kinds),
        }

    def near(self, client_id: str, setup: Any, actor: Any, scope: str, q: str) -> dict[str, Any]:
        """The films and series c411's own search gives for words no title here has: it
        forgives spelling and knows English titles. Only titles the visitor may browse are
        answered, in c411's order."""
        kinds = [k for k in self.kinds(actor) if k != "albums" and scope in ("all", k)]
        works = self._c411_works(setup, " ".join(q.split()).casefold()) if kinds else []
        results = []
        for kind in kinds if works else []:
            named: dict[str, list[Title]] = {}
            for title in self.titles(kind, client_id, setup, actor):
                named.setdefault(plain(title.title), []).append(title)
            found: dict[str, Title] = {}
            for work in works:
                if (work.get("tmdbType") == "tv") != (kind == "series"):
                    continue
                same = named.get(plain(work.get("title")), [])
                year = work.get("year")
                # A series is often listed without its year; a film's tells two apart.
                match = [t for t in same if t.year == year] or [
                    t for t in same if kind == "series" and not (t.year and year)
                ]
                found.update((t.id, t) for t in match)
            if page := list(found.values())[:NEAR]:
                results.append(
                    {
                        "kind": kind,
                        "total": len(page),
                        "rows": self.cards(kind, page, setup, actor),
                        "has_more": False,
                    }
                )
        return {"results": results}

    def _c411_works(self, setup: Any, q: str) -> list[dict[str, Any]]:
        """What c411's grouped search answers; nothing when it cannot be asked now."""
        from torrentlinker.indexer import KeyRefused, RateLimited

        now = time.monotonic()
        with self._seen_lock:
            kept = self._near.get(q)
        if kept and now - kept[0] < NEAR_AGE:
            return kept[1]
        try:
            indexer = setup.indexer()
            if not indexer.is_c411:
                return []
            answer = indexer.catalogue_json(
                {
                    "category": "1",
                    "viewMode": "grouped",
                    "name": q,
                    "sortBy": "relevance",
                    "sortOrder": "desc",
                    "page": "1",
                    "perPage": "25",
                }
            )
            rows = answer.get("data")
            if not isinstance(rows, list):
                raise ValueError("Invalid c411 search answer")
        except (KeyRefused, RateLimited, httpx.HTTPError, ValueError) as error:
            logging.getLogger(__name__).info(
                "c411's search could not be asked: %s", type(error).__name__
            )
            return []
        works = [r for r in rows if isinstance(r, dict) and r.get("title") and r.get("tmdbId")]
        with self._seen_lock:
            self._near.pop(q, None)
            self._near[q] = (now, works)
            while len(self._near) > NEAR_KEPT:
                self._near.pop(next(iter(self._near)))
        return works


def _held(title: Title, held: bool, source: Any) -> Title:
    return replace(title, have=held, source=source)


def _varied(titles: list[Title], kind: str) -> list[Title]:
    """The first titles of a row; one album per artist, or a discography would fill it."""
    chosen, artists = [], set()
    for title in titles:
        if kind == "albums":
            if title.source.key[0] in artists:
                continue
            artists.add(title.source.key[0])
        chosen.append(title)
        if len(chosen) == ROW:
            break
    return chosen
