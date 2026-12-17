"""Owner follows of films (#245, ADR-0034): a standing wish for a TMDb film.

A follow keeps looking for releases of its film on every Indexer: new c411 Catalogue entries
(the Tracker Film index), the releases RSS subscriptions already read, and paced live searches
of every Indexer (ADR-0032), by TMDb or IMDb id where the Indexer's caps accept one, else by
title and year. A release counts as the film only with a verified identity: an id the Indexer
gave, or the Catalogue's own identification. A title-and-year match is shown for review and
never downloads on its own.

The best release (ReleaseScore, then the Indexer order, then seeders) is chosen once the
follow's delay has passed. It waits for the Owner's Valider, or, when the follow downloads
automatically (#246), goes through the RSS dispatcher and its daily-byte, daily-torrent and
disk-reserve checks. A followed film remembers its library for Auto (#247).
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from pydantic import ValidationError

from torrentlinker.feeds import Preferences as Rules
from torrentlinker.feeds import evaluate
from torrentlinker.indexer import Candidate
from torrentlinker.torrent_meta import DANGEROUS, dangerous_file

POSTER_BASE = "https://image.tmdb.org/t/p/w342"
SEARCH_EVERY = 6 * 3600  # a follow's live search is repeated this often at most
SEARCHES_PER_TICK = 3  # follows searched live by one tick; each Indexer paces its own reads
LIBRARY_HELD = 60.0  # seconds the library's film keys are kept
MAX_CANDIDATES = 40
DEFAULTS = {
    "auto": False, "daily_gb": 50, "daily_torrents": 10, "reserve_gb": 10, "keep_library": False,
    "retry": False, "upgrade": False, "upgrade_cutoff": 90, "episodes": False,
    "stall_hours": 72,
}  # fmt: skip
# A sent release whose progress has not moved this long has failed (#251); the limit is the
# follows' `stall_hours` setting (#262), this many hours until the Owner changes it.
STALL_HOURS = 72


def is_dangerous(reason: str) -> bool:
    return reason.startswith(DANGEROUS)


# The client's error and missingFiles states come from its disk (unmounted, full, no right):
# never the release's fault, so they never reject it; the Owner sees them in the client.
DOWNLOADING_STATES = ("downloading", "stalledDL", "metaDL", "forcedDL", "queuedDL")
GB = 1024**3
FILM_CATEGORY = 2000


def _plain(value: Any) -> str:
    from torrentlinker.media_tracker import plain

    return str(plain(value))


def _imdb(value: Any) -> str:
    """An IMDb id compared as its number: `tt0133093`, `133093` and `0133093` are one."""
    digits = re.sub(r"\D", "", str(value or ""))
    return digits.lstrip("0")


class Follows:
    def __init__(self, control, clock: Callable[[], float] = time.time) -> None:
        self.control, self.clock = control, clock
        from torrentlinker.typed_newznab import NewznabObservations

        self.service = control.service
        self.newznab = NewznabObservations(self)
        self.db, self.lock = control.feeds.db, control.feeds.lock
        self._busy = threading.RLock()
        # The organised libraries a follow may name: set by the app once Organisation exists.
        self.libraries: Callable[[], list[dict[str, Any]]] = lambda: []
        # Replaces a held film by a better release (client, film keys, cutoff) -> what it
        # replaced, "" when nothing: set by the app, which owns Replace.
        self.upgrader: Callable[..., str] | None = None
        self._library: dict[str, tuple[float, set[str], set[str]]] = {}
        self._genres: dict[str, str] | None = None
        with self.lock, self.db:
            self.db.executescript(
                """
                CREATE TABLE IF NOT EXISTS follow (
                    id TEXT PRIMARY KEY, tmdb TEXT NOT NULL UNIQUE, client TEXT NOT NULL,
                    title TEXT NOT NULL, original_title TEXT DEFAULT '', year TEXT DEFAULT '',
                    release_date TEXT DEFAULT '', imdb TEXT DEFAULT '', runtime INTEGER DEFAULT 0,
                    poster TEXT DEFAULT '', library TEXT DEFAULT 'auto',
                    delay INTEGER DEFAULT 0, profile TEXT DEFAULT '', auto INTEGER DEFAULT 0,
                    created REAL, last_search REAL DEFAULT 0, next_search REAL DEFAULT 0,
                    first_found REAL DEFAULT 0, candidates TEXT DEFAULT '[]',
                    found TEXT DEFAULT '', sent TEXT DEFAULT '', note TEXT DEFAULT '',
                    detail TEXT DEFAULT '', retry INTEGER DEFAULT 0, watch TEXT DEFAULT '',
                    upgrade INTEGER DEFAULT 0, cutoff INTEGER DEFAULT 90,
                    upgrade_checked REAL DEFAULT 0, keep_library INTEGER DEFAULT 0);
                CREATE TABLE IF NOT EXISTS follow_rejected (
                    follow TEXT, infohash TEXT, PRIMARY KEY(follow, infohash));
                CREATE TABLE IF NOT EXISTS follow_dangerous (
                    infohash TEXT PRIMARY KEY, reason TEXT DEFAULT '');
                CREATE TABLE IF NOT EXISTS follow_setting (key TEXT PRIMARY KEY, value TEXT);
                CREATE TABLE IF NOT EXISTS title_library (
                    kind TEXT, tmdb TEXT, library TEXT, PRIMARY KEY(kind, tmdb));
                CREATE TABLE IF NOT EXISTS follow_poster (path TEXT PRIMARY KEY, asset TEXT);
                """
            )
            have = {r[1] for r in self.db.execute("PRAGMA table_info(follow)")}
            for column, ddl in (
                ("retry", "INTEGER DEFAULT 0"),
                ("watch", "TEXT DEFAULT ''"),
                ("upgrade", "INTEGER DEFAULT 0"),
                ("cutoff", "INTEGER DEFAULT 90"),
                ("upgrade_checked", "REAL DEFAULT 0"),
                ("keep_library", "INTEGER DEFAULT 0"),
                ("held_by", "TEXT DEFAULT ''"),
                ("rules", "TEXT DEFAULT ''"),
                ("upgrade_to", "TEXT DEFAULT ''"),
            ):
                if column not in have:
                    self.db.execute(f"ALTER TABLE follow ADD COLUMN {column} {ddl}")
                    if column == "keep_library":  # existing follows keep what the setting said
                        saved = self.db.execute(
                            "SELECT value FROM follow_setting WHERE key='keep_library'"
                        ).fetchone()
                        if saved and json.loads(saved["value"]):
                            self.db.execute("UPDATE follow SET keep_library=1")
        from torrentlinker.owner_series import OwnerSeries

        self.series = OwnerSeries(self)  # the Owner's follows of series (#253)
        from torrentlinker.owner_music import OwnerMusic

        self.music = OwnerMusic(self)  # the Owner's follows of artists and albums (#267)
        from torrentlinker.owner_books import OwnerBooks

        self.books = OwnerBooks(self)  # the Owner's follows of books and authors (#269)
        from torrentlinker.owner_adult import OwnerAdult

        self.adult = OwnerAdult(self)  # the Owner's follows of adult titles (#285)
        from torrentlinker.owner_comics import OwnerComics

        self.comics = OwnerComics(self)  # the Owner's follows of comic series (#287)
        from torrentlinker.usenet_budget import restore_target_units

        restore_target_units(self.service.access, self.db, self.lock)

    # -- Settings ---------------------------------------------------------------------------

    def settings(self) -> dict[str, Any]:
        with self.lock:
            saved = {
                row["key"]: json.loads(row["value"])
                for row in self.db.execute("SELECT * FROM follow_setting")
            }
        return {**DEFAULTS, **{k: v for k, v in saved.items() if k in DEFAULTS}}

    @staticmethod
    def _cutoff(value: Any) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 100:
            raise ValueError("The ReleaseScore cutoff is between 0 and 100.")
        return value

    def set_settings(self, body: dict[str, Any]) -> dict[str, Any]:
        wanted = {k: body[k] for k in DEFAULTS if k in body}
        for key in ("auto", "keep_library", "retry", "upgrade", "episodes"):
            if key in wanted:
                wanted[key] = bool(wanted[key])
        if "upgrade_cutoff" in wanted:
            wanted["upgrade_cutoff"] = self._cutoff(wanted["upgrade_cutoff"])
        if "stall_hours" in wanted:
            hours = wanted["stall_hours"]
            if isinstance(hours, bool) or not isinstance(hours, int) or not 1 <= hours <= 720:
                raise ValueError("A download stalls after 1 to 720 hours without progress.")
        for key in ("daily_gb", "daily_torrents", "reserve_gb"):
            if key in wanted:
                value = wanted[key]
                if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
                    raise ValueError("Give a number that is zero or more.")
                wanted[key] = int(value) if key == "daily_torrents" else value
        if wanted.get("daily_torrents", 0) > 1000:
            raise ValueError("At most 1000 torrents a day.")
        with self.lock, self.db:
            for key, value in wanted.items():
                self.db.execute(
                    "INSERT OR REPLACE INTO follow_setting VALUES (?,?)", (key, json.dumps(value))
                )
        return self.settings()

    # -- Each title keeps its library (#247) -------------------------------------------------

    def remember_library(self, kind: str, tmdb: str, library: str) -> None:
        """Remember the library of a title (`kind` is "film" or "series"); Auto forgets it."""
        with self.lock, self.db:
            if library and library != "auto":
                self.db.execute(
                    "INSERT OR REPLACE INTO title_library VALUES (?,?,?)", (kind, tmdb, library)
                )
            else:
                self.db.execute("DELETE FROM title_library WHERE kind=? AND tmdb=?", (kind, tmdb))

    def kept_library(self, infohash: str, media: dict[str, Any]) -> str:
        """The library a completed release goes to: its title's remembered one, when the switch
        is on. The title is the follow that sent this infohash, else the TMDb id Auto already
        knows for the release; never a guess from its name."""
        key = infohash.lower()
        title: tuple[str, str] | None = None
        keeps = bool(self.settings()["keep_library"])
        with self.lock:
            sent = self.db.execute(
                "SELECT tmdb, sent, keep_library FROM follow WHERE sent != ''"
            ).fetchall()
        for row in sent:
            try:
                if str(json.loads(row["sent"]).get("hash") or "").lower() == key:
                    title = ("film", row["tmdb"])
                    keeps = bool(row["keep_library"])  # the follow's own switch
                    break
            except (ValueError, AttributeError):
                continue
        if title is None:
            with self.lock:
                owned = self.db.execute(
                    "SELECT o.tmdb, o.keep_library FROM owner_series_sent s"
                    " JOIN owner_series o ON o.id=s.follow WHERE s.hash=?",
                    (key,),
                ).fetchone()
            if owned is not None:
                title, keeps = ("series", owned["tmdb"]), bool(owned["keep_library"])
        if title is None:  # a music follow keeps its own library
            with self.lock:
                album = self.db.execute(
                    "SELECT o.library, o.keep_library FROM owner_music_sent s"
                    " JOIN owner_music o ON o.id=s.follow WHERE s.hash=?",
                    (key,),
                ).fetchone()
            if album is not None:
                return (
                    str(album["library"])
                    if album["keep_library"] and album["library"] != "auto"
                    else ""
                )
        if title is None:  # an adult follow keeps its own library
            with self.lock:
                scene = self.db.execute(
                    "SELECT o.library, o.keep_library FROM owner_adult_sent s"
                    " JOIN owner_adult o ON o.id=s.follow WHERE s.hash=?",
                    (key,),
                ).fetchone()
            if scene is not None:
                return (
                    str(scene["library"])
                    if scene["keep_library"] and scene["library"] != "auto"
                    else ""
                )
        if title is None:  # a comic follow keeps its own library
            with self.lock:
                comic = self.db.execute(
                    "SELECT o.library, o.keep_library FROM owner_comics_sent s"
                    " JOIN owner_comics o ON o.id=s.follow WHERE s.hash=?",
                    (key,),
                ).fetchone()
            if comic is not None:
                return (
                    str(comic["library"])
                    if comic["keep_library"] and comic["library"] != "auto"
                    else ""
                )
        if title is None:  # a book follow keeps its own library
            with self.lock:
                book = self.db.execute(
                    "SELECT o.library, o.keep_library FROM owner_books_sent s"
                    " JOIN owner_books o ON o.id=s.follow WHERE s.hash=?",
                    (key,),
                ).fetchone()
            if book is not None:
                return (
                    str(book["library"])
                    if book["keep_library"] and book["library"] != "auto"
                    else ""
                )
        if title is None:
            kind = {"movie": "film", "tv": "series"}.get(str(media.get("tmdbType") or ""))
            tmdb = str(media.get("tmdbId") or "")
            if kind and tmdb:
                title = (kind, tmdb)
        if title is None or not keeps:
            return ""
        with self.lock:
            found = self.db.execute(
                "SELECT library FROM title_library WHERE kind=? AND tmdb=?", title
            ).fetchone()
        return str(found["library"]) if found else ""

    # -- Options -----------------------------------------------------------------------------

    def options(self) -> dict[str, Any]:
        profiles = self._profiles()
        libraries = [{"id": "auto", "label": ""}]
        for lib in self.libraries():
            path = str(lib["path"])
            libraries.append(
                {
                    "id": path,
                    "label": path.rstrip("/").rsplit("/", 1)[-1] or path,
                    "kind": lib["kind"],
                }
            )
        return {
            "libraries": libraries,
            "profiles": {"active": profiles[0], "names": profiles[1]},
            "delays": [0, 360, 1440, 4320],
        }

    def _profiles(self) -> tuple[str, list[str]]:
        from torrentlinker.release_score.preferences import Preferences

        prefs = Preferences.model_validate(self.service.setup.settings.release_score)
        return prefs.active, list(prefs.profiles)

    # -- Reading -----------------------------------------------------------------------------

    def _row(self, identifier: str) -> dict[str, Any]:
        with self.lock:
            row = self.db.execute("SELECT * FROM follow WHERE id=?", (identifier,)).fetchone()
        if row is None:
            raise ValueError("This follow does not exist.")
        return self._decode(row)

    @staticmethod
    def _decode(row) -> dict[str, Any]:
        found = dict(row)
        for key in ("candidates", "found", "sent"):
            found[key] = (
                json.loads(found[key]) if found[key] else ([] if key == "candidates" else None)
            )
        found["rules"] = json.loads(found["rules"]) if found.get("rules") else {}
        found["auto"] = bool(found["auto"])
        found["retry"] = bool(found["retry"])
        found["upgrade"] = bool(found["upgrade"])
        found["keep_library"] = bool(found["keep_library"])
        return found

    def _rows(self) -> list[dict[str, Any]]:
        with self.lock:
            rows = self.db.execute("SELECT * FROM follow ORDER BY created DESC").fetchall()
        return [self._decode(row) for row in rows]

    def listing(self) -> dict[str, Any]:
        queue = self._queue_status()
        held = {}
        out = []
        for row in self._rows():
            held[row["id"]] = self._held(row)
            out.append(self._public(row, held[row["id"]], queue.get(row["client"], {})))
        return {
            "follows": out,
            "settings": self.settings(),
            "options": self.options(),
            "indexers": {c["id"]: c["label"] for c in self.service.setup.indexer_choices()},
        }

    def follow(self, identifier: str) -> dict[str, Any]:
        row = self._row(identifier)
        return self._public(row, self._held(row), self._queue_status().get(row["client"], {}))

    def _public(self, row: dict[str, Any], held: bool, queue: dict[str, tuple[str, str]]):
        state = (
            "library" if held else "sent" if row["sent"] else "found" if row["found"] else "waiting"
        )
        sent = row["sent"]
        if sent:
            status, reason = queue.get(sent["hash"].lower(), ("", ""))
            sent = {**sent, "queue_status": status, "queue_reason": reason}
        found = row["found"]
        return {
            "id": row["id"],
            "tmdb": row["tmdb"],
            "client_id": row["client"],
            "title": row["title"],
            "original_title": row["original_title"],
            "year": row["year"],
            "release_date": row["release_date"],
            "poster": f"api/follows/poster?path={row['poster']}" if row["poster"] else "",
            "state": state,
            "library": row["library"],
            "delay": row["delay"],
            "profile": row["profile"],
            "auto": row["auto"],
            "retry": row["retry"],
            "upgrade": row["upgrade"],
            "cutoff": row["cutoff"],
            "rules": row["rules"],
            "upgrade_to": row["upgrade_to"],
            "keep_library": row["keep_library"],
            "held_until_takeover": bool(row["held_by"]),
            "held_source": row["held_by"].partition(":")[0],
            "last_search": row["last_search"] or None,
            "next_search": row["next_search"] or None,
            "found": found,
            "sent": sent,
            "note": row["note"],
            "detail": row["detail"],
            "candidates": len(row["candidates"]),
        }

    def by_tmdb(self, tmdb: str) -> dict[str, Any] | None:
        with self.lock:
            row = self.db.execute("SELECT id FROM follow WHERE tmdb=?", (str(tmdb),)).fetchone()
        return self.follow(row["id"]) if row else None

    def _queue_status(self) -> dict[str, dict[str, tuple[str, str]]]:
        from torrentlinker.download_queue import entries

        try:
            found = entries(self.service.setup.store, all_clients=True)
        except Exception:  # noqa: BLE001 - the queue is context; a listing never fails on it
            return {}
        by_client: dict[str, dict[str, tuple[str, str]]] = {}
        for entry in found:
            if not entry.candidate.infohash:
                continue
            infohash = entry.candidate.infohash.lower()
            statuses = by_client.setdefault(entry.client_id, {})
            previous = statuses.get(infohash)
            # Two indexers can offer the same torrent. An unconfirmed add on this
            # client must stay pending even if the other indexer refused its copy.
            if previous is None or previous[0] != "uncertain":
                statuses[infohash] = (entry.status, entry.reason)
        return by_client

    # -- The library -------------------------------------------------------------------------

    def _library_facts(self, client: str) -> tuple[set[str], set[str]]:
        """The TMDb ids and film keys the library holds, kept for a moment."""
        now = self.clock()
        kept = self._library.get(client)
        if kept is not None and now - kept[0] < LIBRARY_HELD:
            return kept[1], kept[2]
        media = self.service.media
        ids: set[str] = set()
        keys: set[str] = set()
        try:
            with media.lock:
                rows = media.db.execute(
                    "SELECT json_extract(body,'$.tmdb_id') FROM media_items WHERE client=? "
                    "AND json_extract(body,'$.kind')='video'",
                    (client,),
                ).fetchall()
            ids = {str(r[0]) for r in rows if r[0]}
            keys = set(media._library_films(client))
        except Exception:  # noqa: BLE001 - no Media database yet: nothing is held
            pass
        self._library[client] = (now, ids, keys)
        return ids, keys

    def _held(self, row: dict[str, Any]) -> bool:
        from torrentlinker.media_tracker import film_key

        ids, keys = self._library_facts(row["client"])
        if row["tmdb"] in ids:
            return True
        titles = {t for t in (row["title"], row["original_title"]) if t}
        return any(film_key(t, row["year"]) in keys for t in titles)

    # -- TMDb --------------------------------------------------------------------------------

    def _tmdb(self):
        key = self.service.setup.secrets.get("tmdb-api-key") or ""
        return self.service.media.tmdb_client(key) if key else None

    def _facts(self, tmdb_id: str) -> dict[str, Any]:
        """What TMDb says of a film: title, year, release date, IMDb id, runtime, poster."""
        client = self._tmdb()
        if client is None:
            return {}
        try:
            info = client.details(tmdb_id, "movie")
        except Exception:  # noqa: BLE001 - the follow stands without TMDb's facts
            return {}
        if info is None:
            return {}
        raw = info.raw
        return {
            "title": info.title,
            "original_title": info.original_title,
            "year": info.year,
            "release_date": str(raw.get("release_date") or ""),
            "imdb": str(raw.get("imdb_id") or ""),
            "runtime": int(raw.get("runtime") or 0),
            "poster": str(raw.get("poster_path") or ""),
        }

    def tmdb_search(self, query: str) -> list[dict[str, Any]]:
        """The films TMDb knows for a Médias search that no Indexer holds: not in the Tracker
        Film index, not in the library. A followed one stays, to show it is followed."""
        query = query.strip()[:200]
        client = self._tmdb()
        if not query or client is None:
            return []
        try:
            found = client.search_movies(query)
        except Exception:  # noqa: BLE001 - TMDb unavailable: the search shows no extra row
            return []
        on_trackers = {film["tmdb"] for film in self.service.media._film_index() if film["tmdb"]}
        library = self._library_facts(self.service.setup.settings.default_client_id)[0]
        today = datetime.fromtimestamp(self.clock(), UTC).date().isoformat()
        genres = self._genre_names(client)
        rows = []
        for film in found[:20]:
            tmdb = str(film["id"])
            if tmdb in on_trackers or tmdb in library:
                continue
            date = str(film.get("release_date") or "")
            rows.append(
                {
                    "id": "tmdb-" + tmdb,
                    "kind": "video",
                    "tmdbOnly": True,
                    "tmdb": tmdb,
                    "title": film.get("title") or film.get("original_title") or "",
                    "year": date[:4],
                    "genre": ", ".join(
                        genres[str(g)] for g in film.get("genre_ids") or [] if str(g) in genres
                    ),
                    "description": film.get("overview") or "",
                    "duration": 0,
                    "artwork_url": (
                        f"api/follows/poster?path={film['poster_path']}"
                        if film.get("poster_path")
                        else ""
                    ),
                    "available": True,
                    "release_date": date,
                    "released": bool(date) and date <= today,
                    "poster": film.get("poster_path") or "",
                    "followed": self.by_tmdb(tmdb) is not None,
                }
            )  # fmt: skip
        return rows

    def _genre_names(self, client) -> dict[str, str]:
        if self._genres is None:
            try:
                self._genres = {
                    str(g["id"]): g["name"] for g in client.genre_list("movie", "fr-FR")
                }
            except Exception:  # noqa: BLE001
                return {}
        return self._genres

    # -- Posters -----------------------------------------------------------------------------

    def poster(self, path: str):
        """A TMDb poster, downloaded once and kept with Médias' artwork; None when there is none."""
        if not re.fullmatch(r"/[A-Za-z0-9_-]{8,60}\.(jpg|png|webp)", path):
            return None
        media = self.service.media
        from torrentlinker import media_artwork

        with media_artwork.download_lock("follow:" + path):
            with self.lock:
                kept = self.db.execute(
                    "SELECT asset FROM follow_poster WHERE path=?", (path,)
                ).fetchone()
            asset = kept["asset"] if kept else ""
            if not asset:
                from torrentlinker.assistant.images import fetch_image

                data, _ = fetch_image(POSTER_BASE + path)
                asset = media.cache_artwork(data)
                with self.lock, self.db:
                    self.db.execute(
                        "INSERT OR REPLACE INTO follow_poster VALUES (?,?)", (path, asset)
                    )
        if not re.fullmatch(r"asset:[a-f0-9]{64}\.(png|webp)", asset):
            return None
        return self.service.setup.path.parent / "media-artwork" / asset[6:]

    # -- Creating and changing ---------------------------------------------------------------

    def _checked(self, body: dict[str, Any], base: dict[str, Any]) -> dict[str, Any]:
        """The fields of a follow a request may set, validated."""
        out: dict[str, Any] = {}
        if "library" in body:
            library = str(body["library"] or "auto")
            if library != "auto" and library not in {str(lib["path"]) for lib in self.libraries()}:
                raise ValueError("Choose one of the organised libraries, or Auto.")
            out["library"] = library
        if "delay" in body:
            delay = body["delay"]
            if isinstance(delay, bool) or not isinstance(delay, int) or not 0 <= delay <= 10080:
                raise ValueError("The delay is between 0 and 10080 minutes.")
            out["delay"] = delay
        if "profile" in body:
            profile = str(body["profile"] or "")
            if profile and profile not in self._profiles()[1]:
                raise ValueError("Choose an existing ReleaseScore profile.")
            out["profile"] = profile
        if "auto" in body:
            out["auto"] = int(bool(body["auto"]))
        if "retry" in body:
            out["retry"] = int(bool(body["retry"]))
        if "upgrade" in body:
            out["upgrade"] = int(bool(body["upgrade"]))
        if "keep_library" in body:
            out["keep_library"] = int(bool(body["keep_library"]))
        if "cutoff" in body:
            out["cutoff"] = self._cutoff(body["cutoff"])
        if "rules" in body:
            rules = body["rules"] or {}
            if not isinstance(rules, dict):
                raise ValueError("The rules are an object of release preferences.")
            try:
                checked = Rules.model_validate(rules).model_dump(mode="json", exclude_defaults=True)
            except ValidationError:
                raise ValueError("Give valid release rules.") from None
            out["rules"] = json.dumps(checked) if checked else ""
        if "upgrade_to" in body:
            out["upgrade_to"] = str(body["upgrade_to"] or "")[:20]
        return out

    def create(self, body: dict[str, Any]) -> dict[str, Any]:
        tmdb = str(body.get("tmdb") or "")
        if not re.fullmatch(r"\d{1,9}", tmdb):
            raise ValueError("Give a TMDb film number.")
        existing = self.by_tmdb(tmdb)
        if existing is not None:  # a film is followed once
            return existing
        client = str(body.get("client_id") or self.service.setup.settings.default_client_id)
        self.service.setup.settings.profile(client)
        facts = self._facts(tmdb)
        title = facts.get("title") or str(body.get("title") or "").strip()
        if not title:
            raise ValueError("TMDb does not know this film: give its title.")
        fields = self._checked(body, {})
        auto = fields.pop("auto", int(self.settings()["auto"]))
        retry = fields.pop("retry", int(self.settings()["retry"]))
        upgrade = fields.pop("upgrade", int(self.settings()["upgrade"]))
        cutoff = fields.pop("cutoff", self.settings()["upgrade_cutoff"])
        keep = fields.pop("keep_library", int(self.settings()["keep_library"]))
        poster = facts.get("poster") or str(body.get("poster") or "")
        if poster and not re.fullmatch(r"/[A-Za-z0-9_-]{8,60}\.(jpg|png|webp)", poster):
            poster = ""
        row = {
            "id": uuid.uuid4().hex[:12], "tmdb": tmdb, "client": client, "title": title[:300],
            "original_title": facts.get("original_title", ""),
            "year": facts.get("year") or str(body.get("year") or "")[:4],
            "release_date": facts.get("release_date") or str(body.get("release_date") or ""),
            "imdb": facts.get("imdb", ""), "runtime": facts.get("runtime", 0), "poster": poster,
            "library": "auto", "delay": 0, "profile": "", "auto": auto, "retry": retry,
            "upgrade": upgrade, "cutoff": cutoff, "keep_library": keep,
            "created": self.clock(), "held_by": str(body.get("held_by") or ""), **fields,
        }  # fmt: skip
        with self.lock, self.db:
            self.db.execute(
                f"INSERT INTO follow ({','.join(row)}) VALUES ({','.join('?' * len(row))})",
                list(row.values()),
            )
        self.remember_library("film", tmdb, row["library"])
        self.refresh(row["id"])
        return self.follow(row["id"])

    def update(self, identifier: str, body: dict[str, Any]) -> dict[str, Any]:
        row = self._row(identifier)
        fields = self._checked(body, row)
        if fields:
            with self.lock, self.db:
                self.db.execute(
                    f"UPDATE follow SET {','.join(f'{k}=?' for k in fields)} WHERE id=?",
                    [*fields.values(), identifier],
                )
            if "library" in fields:
                self.remember_library("film", row["tmdb"], fields["library"])
            self.refresh(identifier)
        return self.follow(identifier)

    def remove(self, identifier: str) -> None:
        self._row(identifier)
        with self.lock, self.db:
            self.db.execute("DELETE FROM follow WHERE id=?", (identifier,))
            self.db.execute("DELETE FROM follow_rejected WHERE follow=?", (identifier,))

    # -- Review ------------------------------------------------------------------------------

    def ignore(self, identifier: str) -> dict[str, Any]:
        """Remember the proposed release as rejected for this follow, and look again."""
        with self._busy:
            row = self._row(identifier)
            found = row["found"]
            if not found:
                raise ValueError("No release is waiting for review.")
            with self.lock, self.db:
                self.db.execute(
                    "INSERT OR IGNORE INTO follow_rejected VALUES (?,?)",
                    (identifier, found["hash"]),
                )
            self._unqueue(row, found["hash"])
            self.refresh(identifier)
            self._note(identifier, "ignored", "")
            return self.follow(identifier)

    @staticmethod
    def _refuse_held(row: dict[str, Any]) -> None:
        if row["held_by"]:
            source = row["held_by"].partition(":")[0].title()
            raise ValueError(
                f"{source} gère encore ce film : le suivi démarre quand {source} s'arrête."
            )

    def adopt(self, identifier: str, infohash: str, name: str) -> bool:
        """A download another app started for this title (#258): the follow counts it as sent,
        so it does not search again, and its completion keeps the title's library. Nothing is
        replaced when the follow already sent a release."""
        row = self._row(identifier)
        if row["sent"]:
            return False
        sent = {"hash": infohash.lower(), "title": name, "adopted": True, "at": self.clock()}
        self._write(identifier, {"sent": json.dumps({**sent, "auto": False}), "found": ""})
        return True

    def unadopt(self, identifier: str, infohash: str) -> None:
        """Undo `adopt` when the follow still holds that adopted download."""
        try:
            row = self._row(identifier)
        except ValueError:
            return
        sent = row["sent"] or {}
        if sent.get("adopted") and sent.get("hash") == infohash.lower():
            self._write(identifier, {"sent": "", "watch": ""})

    #: The fields the Owner sets on a follow: an import's rollback tells a follow it left
    #: alone from one the Owner changed since (#258).
    FINGERPRINT = (
        "client", "library", "delay", "profile", "auto", "retry", "upgrade", "cutoff",
        "keep_library", "rules", "upgrade_to",
    )  # fmt: skip

    def facts(self, identifier: str) -> dict[str, Any]:
        """The Owner-set fields of a follow, to tell later which one changed."""
        row = self._row(identifier)
        return {k: row[k] for k in self.FINGERPRINT}

    def fingerprint(self, identifier: str) -> str:
        return hashlib.sha256(
            json.dumps(self.facts(identifier), sort_keys=True).encode()
        ).hexdigest()

    def follow_of(self, tmdb: str) -> dict[str, Any] | None:
        """The follow made for a TMDb id, if there is one."""
        return next((r for r in self._rows() if str(r["tmdb"]) == str(tmdb)), None)

    def release_holds(self, source: str) -> int:
        """Takeover of a Source (#256): its imported follows, of films, series and music, start
        on the next tick."""
        with self.lock, self.db:
            films = self.db.execute(
                "UPDATE follow SET held_by='' WHERE held_by LIKE ?", (f"{source}:%",)
            ).rowcount
        return films + (
            self.series.release_holds(source)
            + self.music.release_holds(source)
            + self.books.release_holds(source)
            + self.adult.release_holds(source)
            + self.comics.release_holds(source)
        )

    def validate(self, identifier: str) -> dict[str, Any]:
        """Send the proposed release through the download queue into its Download Folder."""
        with self._busy:
            row = self._row(identifier)
            self._refuse_held(row)
            found = row["found"]
            if not found:
                raise ValueError("No release is waiting for review.")
            if found.get("protocol") == "usenet":  # sent to SABnzbd or NZBGet, never queued
                sent = self._send_usenet(row, found)
                self._mark_sent(row, sent, auto=False)
                return {**self.follow(identifier), "job": None, "queue_key": None}
            key = self._enqueue(row, found)
            self._mark_sent(row, found, auto=False)
            from torrentlinker.web.operations import JobRequest

            target = self.service.for_client(row["client"])
            request = JobRequest(kind="send-queue", hashes=[found["hash"]])
            job = self.service.jobs.submit(
                "search-send-queue",
                lambda stop, progress: target.run(request, stop, progress),
                client_id=row["client"],
                parameters=request.model_dump(),
            )
            return {**self.follow(identifier), "job": job, "queue_key": key}

    def search_now(self, identifier: str) -> dict[str, Any]:
        """One paced search of every Indexer for this film."""
        with self._busy:
            self._refuse_held(self._row(identifier))
            self.refresh(identifier, live=True, force=True)
            return self.follow(identifier)

    # -- Finding -----------------------------------------------------------------------------

    def _order(self) -> list[str]:
        return [c["id"] for c in self.service.setup.indexer_choices()]

    def _from_catalogue(self, row: dict[str, Any]) -> list[dict[str, Any]]:
        """The Tracker Film index's releases of this film: identified by TMDb, so verified."""
        found = []
        for film in self.service.media._film_index():
            if film["tmdb"] != row["tmdb"]:
                continue
            for r in film["releases"]:
                found.append(
                    {
                        "hash": str(r["hash"]).lower(), "name": r["name"], "size": r["size"],
                        "seeders": r["seeders"], "indexer": r.get("tracker") or "c411",
                        "download_url": r.get("download_url") or "",
                        "categories": [r["category"]] if r.get("category") else [],
                        "published_at": r.get("published_at"), "verified": True,
                        "source": "catalogue",
                    }
                )  # fmt: skip
        return found

    def _from_rss(self, row: dict[str, Any]) -> list[dict[str, Any]]:
        """The releases RSS read: verified when their own metadata carries the film's id."""
        found = []
        imdb = _imdb(row["imdb"])
        for raw in self._feed_releases():
            facts = raw.get("metadata") or {}
            by_id = str(facts.get("tmdbid") or "") == row["tmdb"] or (
                bool(imdb) and _imdb(facts.get("imdbid")) == imdb
            )
            if facts.get("kind") not in (None, "movie"):
                continue
            if not by_id and not self._titled(raw.get("title", ""), row):
                continue
            infohash = str(raw.get("infohash") or "").lower()
            if not re.fullmatch(r"[a-f0-9]{40}", infohash) or not raw.get("download_url"):
                continue  # a client inventory row has no link to download from
            found.append(
                {
                    "hash": infohash, "name": raw["title"], "size": raw.get("size") or 0,
                    "seeders": raw.get("seeders") or 0, "indexer": facts.get("tracker") or "c411",
                    "download_url": raw["download_url"],
                    "categories": list(raw.get("categories") or []),
                    "published_at": raw.get("published_at"), "verified": by_id, "source": "rss",
                }
            )  # fmt: skip
        return found

    def _feed_releases(self) -> list[dict[str, Any]]:
        """What RSS read, decoded once for all the follows of a tick."""
        now = self.clock()
        kept = getattr(self, "_rss", None)
        if kept is None or now - kept[0] > 20:
            kept = self._rss = (now, self.control.feeds.releases())
        return kept[1]

    @staticmethod
    def _titled(name: str, row: dict[str, Any]) -> bool:
        """A release name that reads as this film's title then its year, with at most two words
        between (an edition, a language): the match with no id, which is never verified."""
        year = str(row["year"])
        if not name or not year:
            return False
        words = _plain(name).split()
        for title in (row["title"], row["original_title"]):
            wanted = _plain(title).split()
            if not wanted:
                continue
            for start in range(len(words) - len(wanted) + 1):
                if words[start : start + len(wanted)] != wanted:
                    continue
                after = words[start + len(wanted) : start + len(wanted) + 3]
                if year in after:
                    return True
        return False

    def _live(
        self, row: dict[str, Any], background: bool, only: str = ""
    ) -> tuple[list[dict[str, Any]], dict[str, str]]:
        """Search every Indexer once (only the one named, when an IRC announce sent us), each
        through its own pacer. One that cannot answer is reported and never hides the others'
        rows."""
        import httpx

        from torrentlinker.indexer import KeyRefused, RateLimited, SearchMode, SearchQuery
        from torrentlinker.merged_search import covers
        from torrentlinker.usenet_clients import UsenetClients, release_key

        setup = self.service.setup
        usenet_ready = UsenetClients(setup).enabled()
        errors: dict[str, str] = {}
        found: list[dict[str, Any]] = []
        imdb = _imdb(row["imdb"])
        text = f"{row['title']} {row['year']}".strip()
        for choice in setup.indexer_choices():
            identifier = choice["id"]
            if only and identifier != only:
                continue
            try:
                source = setup.indexer() if identifier == "c411" else setup.indexer_for(identifier)
                modes = source.supported_modes() or {}
                movie = modes.get(SearchMode.MOVIE, set())
                if "tmdbid" in movie and row["tmdb"]:
                    query = SearchQuery(mode=SearchMode.MOVIE, tmdbid=row["tmdb"], limit=100)
                elif "imdbid" in movie and imdb:
                    query = SearchQuery(mode=SearchMode.MOVIE, imdbid=imdb, limit=100)
                else:
                    query = SearchQuery(q=text, categories=(FILM_CATEGORY,), limit=100)
                if background:
                    with source.background(self.control.stop):
                        results = self._search(source, query)
                else:
                    results = self._search(source, query)
            except (RateLimited, KeyRefused, httpx.HTTPError, ValueError, KeyError) as error:
                errors[identifier] = setup.secrets.redact(str(error)) or type(error).__name__
                continue
            for c in results:
                infohash = (c.infohash or "").lower()
                usenet = c.is_usenet and bool(usenet_ready) and bool(c.download_url)
                if c.is_usenet and not usenet:
                    continue  # nothing to send it to: no Usenet client is connected
                if usenet:  # an NZB has no hash: its Indexer and address name it (#290)
                    infohash = release_key(identifier, c.details_url or c.download_url, source)
                elif not re.fullmatch(r"[a-f0-9]{40}", infohash) or not c.download_url:
                    continue  # no hash: the queue cannot track it, and a magnet link is refused
                if c.download_url.startswith("magnet:") or not covers(
                    (2000,), c.categories or (2000,)
                ):
                    continue
                by_id = (
                    bool(row["tmdb"]) and str(c.metadata.get("tmdbid") or "") == row["tmdb"]
                ) or (bool(imdb) and _imdb(c.metadata.get("imdbid")) == imdb)
                if not by_id and not self._titled(c.title, row):
                    continue
                found.append(
                    {
                        "hash": infohash, "name": c.title, "size": c.size, "seeders": c.seeders,
                        "indexer": identifier, "download_url": source.redact(c.download_url),
                        "categories": list(c.categories), "published_at": c.published_at,
                        "verified": by_id, "source": "search",
                        **({"protocol": "usenet"} if usenet else {}),
                    }
                )  # fmt: skip
        return found, errors

    @staticmethod
    def _search(source, query):
        if source.is_c411:
            return source.search(query, cached=False)
        return source.search(query)

    # -- Deciding ----------------------------------------------------------------------------

    def _preferences(self, profile: str) -> dict[str, Any]:
        from torrentlinker.release_score.preferences import Preferences

        prefs = Preferences.model_validate(self.service.setup.settings.release_score)
        if profile and profile in prefs.profiles:
            prefs = prefs.model_copy(update={"active": profile})
        return prefs.model_dump(by_alias=True)

    def _scored(self, row: dict[str, Any], c: dict[str, Any]) -> dict[str, Any]:
        from torrentlinker.release_score.estimate import estimate
        from torrentlinker.release_score.service import score

        facts = {
            "title": row["title"],
            "year": row["year"],
            "runtime": row["runtime"],
            "kind": "movie",
            "tmdb": row["tmdb"],
        }
        result = score(
            estimate(c["name"], c["size"], self.service.media._with_language(facts)),
            self._preferences(row["profile"]),
        )
        return {**c, "score": result.get("score"), "color": result.get("color", "grey")}

    def _allowed(self, row: dict[str, Any], pool: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """The releases the follow's rules let through, each with how well it fits the rules'
        preferences (0 is the first preferred); all of them when the follow has no rules."""
        if not row["rules"]:
            return [{**c, "fit": 0} for c in pool]
        rules = Rules.model_validate(row["rules"])
        trust = bool(self.service.setup.settings.release_score.get("trust_names"))
        kept = []
        for c in pool:
            seen = Candidate(
                title=c["name"], size=c["size"], download_url="", seeders=c["seeders"],
                categories=tuple(c.get("categories") or ()), protocol=c.get("protocol", ""),
            )  # fmt: skip
            verdict = evaluate(seen, rules, trust_names=trust)
            if verdict["eligible"]:
                fit = sum(r for r in verdict["rank"] if isinstance(r, int))
                kept.append({**c, "fit": fit})
        return kept

    def _accepts(self, row: dict[str, Any]) -> Callable[[dict[str, Any]], bool] | None:
        """Whether a release passes the follow's rules, for the automatic upgrade."""
        rejected = self.dangerous()
        if not row["rules"]:
            return (lambda release: release["hash"].lower() not in rejected) if rejected else None
        return lambda release: release["hash"].lower() not in rejected and bool(
            self._allowed(
                row,
                [{"name": release["name"], "size": release["size"],
                  "seeders": release.get("seeders", 0), "categories": []}],
            )
        )  # fmt: skip

    def _best(self, row: dict[str, Any], pool: list[dict[str, Any]]) -> dict[str, Any] | None:
        order = {identifier: i for i, identifier in enumerate(self._order())}
        scored = [self._scored(row, c) for c in self._allowed(row, pool)]
        scored.sort(
            key=lambda c: (
                -1 if c["score"] is None else c["score"],
                -c["fit"],
                -order.get(c["indexer"], len(order)),
                c["seeders"],
            ),
            reverse=True,
        )
        return {k: v for k, v in scored[0].items() if k != "fit"} if scored else None

    def refresh(
        self,
        identifier: str,
        *,
        live: bool = False,
        force: bool = False,
        background: bool = False,
        only: str = "",
    ) -> list[dict[str, Any]]:
        """Read what the Catalogue and RSS know, optionally search the Indexers, then decide:
        choose the best release once the delay has passed, and send it when the follow does."""
        with self._busy:
            row = self._row(identifier)
            if row["held_by"] or self._held(row) or row["sent"]:
                return []
            now = self.clock()
            known = {c["hash"]: c for c in row["candidates"]}
            for c in [*self._from_catalogue(row), *self._from_rss(row)]:
                self._merge(known, c, now)
            fields: dict[str, Any] = {}
            errors: dict[str, str] = {}
            if live and (force or self._released(row, now)):
                found, errors = self._live(row, background, only)
                for c in found:
                    self._merge(known, c, now)
                if not only:  # an IRC lookup on one Indexer is not the regular all-Indexer search
                    fields.update(last_search=now, next_search=now + SEARCH_EVERY)
            candidates = sorted(known.values(), key=lambda c: -c["seen"])[:MAX_CANDIDATES]
            first = row["first_found"] or (now if candidates else 0)
            fields.update(candidates=json.dumps(candidates), first_found=first)
            self._write(identifier, fields)
            self._decide(identifier, errors)
            return candidates

    @staticmethod
    def _merge(known: dict[str, dict[str, Any]], c: dict[str, Any], now: float) -> None:
        old = known.get(c["hash"])
        if old is None:
            known[c["hash"]] = {**c, "seen": now}
        else:
            # A verified sighting settles the identity; the rest is refreshed.
            known[c["hash"]] = {
                **old,
                **c,
                "seen": old["seen"],
                "verified": old["verified"] or c["verified"],
            }

    def _released(self, row: dict[str, Any], now: float) -> bool:
        today = datetime.fromtimestamp(now, UTC).date().isoformat()
        return not row["release_date"] or row["release_date"] <= today

    def _write(self, identifier: str, fields: dict[str, Any]) -> None:
        with self.lock, self.db:
            self.db.execute(
                f"UPDATE follow SET {','.join(f'{k}=?' for k in fields)} WHERE id=?",
                [*fields.values(), identifier],
            )

    def _note(self, identifier: str, note: str, detail: str) -> None:
        self._write(identifier, {"note": note, "detail": detail})

    def _decide(self, identifier: str, errors: dict[str, str]) -> None:
        row = self._row(identifier)
        now = self.clock()
        with self.lock:
            rejected = {
                r["infohash"]
                for r in self.db.execute(
                    "SELECT infohash FROM follow_rejected WHERE follow=?", (identifier,)
                )
            } | self.dangerous()
        pool = [c for c in row["candidates"] if c["hash"] not in rejected]
        verified = [c for c in pool if c["verified"]]
        pool = verified or pool
        found: dict[str, Any] | None = None
        note, detail = "", ""
        if not pool:
            if not self._released(row, now):
                note = "unreleased"
            else:
                note = "none"
                detail = "; ".join(f"{k}: {v}" for k, v in errors.items())
        else:
            ready = row["first_found"] + row["delay"] * 60
            if now < ready:
                note, detail = "delay", str(int(ready))
            else:
                found = self._best(row, pool)
                if found and not found["verified"]:
                    note = "unverified"
                elif not found and row["rules"]:
                    note, detail = "none", "rules"
        self._write(
            identifier,
            {"found": json.dumps(found) if found else "", "note": note, "detail": detail},
        )
        if found and row["auto"] and found["verified"] and self._fits(row, found):
            self._dispatch(identifier, found)

    def _fits(self, row: dict[str, Any], found: dict[str, Any]) -> bool:
        from torrentlinker.release_score.preferences import Preferences

        threshold = Preferences.model_validate(self.service.setup.settings.release_score).threshold
        return found.get("score") is not None and found["score"] >= threshold

    # -- Sending -----------------------------------------------------------------------------

    def _setup(self, client: str):
        return self.service.for_client(client).setup

    def _enqueue(
        self,
        row: dict[str, Any],
        found: dict[str, Any],
        folder: Path | None = None,
        *,
        target: str = "title",
        upgrade: bool = False,
    ) -> str:
        """Queue the release in the Download Folder of its category. Returns its queue key."""
        from torrentlinker.catalogue_sync import download_url
        from torrentlinker.category_tags import category_path
        from torrentlinker.download_queue import enqueue, entries
        from torrentlinker.indexer import Candidate
        from torrentlinker.usenet_budget import check_target, target_units

        check_target(self.service.access, row["id"], target_units(target, found))
        setup = self._setup(row["client"])
        identifier = found["indexer"]
        source = setup.indexer() if identifier == "c411" else setup.indexer_for(identifier)
        categories = tuple(found.get("categories") or ()) or (FILM_CATEGORY,)
        category = max(
            categories, key=lambda c: len(category_path(c, setup.settings.indexer_categories))
        )
        if folder is None:  # no folder chosen (an Approver chooses one): the category's own
            chosen = setup.download_folder(category)
            if chosen is None:
                raise ValueError("Choose a Download Folder for films in Settings first.")
            folder = setup.path_under_root(str(chosen))
        url = found["download_url"] or download_url(found["hash"])
        candidate = Candidate(
            found["name"], found["size"], source.unredact(url), found["seeders"], found["hash"],
            categories=categories, published_at=found.get("published_at"),
            tracker="" if identifier == "c411" else identifier,
        )  # fmt: skip
        origin = {"follow": row["id"], **({"upgrade": True} if upgrade else {})}
        enqueue(setup.store, source, candidate, folder, origin=origin)
        for entry in entries(setup.store):
            if entry.candidate.infohash == found["hash"]:
                return entry.key
        raise ValueError("The release could not be queued.")

    def _unqueue(self, row: dict[str, Any], infohash: str) -> None:
        from torrentlinker.download_queue import entries

        setup = self._setup(row["client"])
        keys = [
            e.key
            for e in entries(setup.store)
            if e.candidate.infohash == infohash and e.status == "queued"
        ]
        if keys:
            setup.store.remove_downloads(keys)

    def _mark_sent(self, row: dict[str, Any], found: dict[str, Any], *, auto: bool) -> None:
        sent = {**found, "at": self.clock(), "auto": auto}
        self._write(row["id"], {"sent": json.dumps(sent), "found": "", "note": "", "detail": ""})

    def _grant(self, client: str) -> str:
        """The internal authority follows send under: its daily limits and disk reserve are the
        Owner's, from the Suivis header; the dispatcher checks them as for an RSS rule."""
        from torrentlinker.agent.access import Grant

        settings = self.settings()
        grant = Grant(
            name=f"Suivis: {client}"[:100], clients=[client], mode="execute",
            permissions=["downloads"], daily_bytes=int(settings["daily_gb"] * GB),
            daily_torrents=int(settings["daily_torrents"]),
            reserve_bytes=int(settings["reserve_gb"] * GB),
        )  # fmt: skip
        access = self.service.access
        key = f"actor:{client}"
        with self.lock:
            saved = self.db.execute(
                "SELECT value FROM follow_setting WHERE key=?", (key,)
            ).fetchone()
        if saved:
            actor = json.loads(saved["value"])
            try:
                access.grant(actor)
            except PermissionError:
                actor = ""
            if actor:
                access.update_internal(actor, grant)
                return str(actor)
        actor = access.create(grant, internal=True)["id"]
        with self.lock, self.db:
            if saved:
                claimed = self.db.execute(
                    "UPDATE follow_setting SET value=? WHERE key=? AND value=?",
                    (json.dumps(actor), key, saved["value"]),
                )
            else:
                claimed = self.db.execute(
                    "INSERT OR IGNORE INTO follow_setting VALUES (?,?)", (key, json.dumps(actor))
                )
            if claimed.rowcount:
                return str(actor)
            winner = self.db.execute(
                "SELECT value FROM follow_setting WHERE key=?", (key,)
            ).fetchone()
        # The other host established this client's shared quota first.
        access.revoke(actor)
        return str(json.loads(winner["value"]))

    def screen_automatic_download(self, actor: str, client: str, data: bytes) -> None:
        """A restored proposal can predate queue provenance; its follow grant still applies."""
        from torrentlinker.download_queue import screen_follow_torrent
        from torrentlinker.torrent_meta import read_torrent

        with self.lock:
            automatic = self.db.execute(
                "SELECT 1 FROM follow_setting WHERE key=? AND value=?",
                (f"actor:{client}", json.dumps(actor)),
            ).fetchone()
        if automatic:
            setup = self.service.setup
            screen_follow_torrent(setup.store, read_torrent(data), setup.secrets.redact)

    def _send(self, identifier: str, client: str, infohash: str, key: str) -> None:
        """Send a queued release under the follows' grant: the daily limits and the disk
        reserve are checked; an error means it was not sent."""
        from torrentlinker.agent.service import AgentRequest

        actor = self._grant(client)
        request_id = self.control.dispatch_request_id(
            SimpleNamespace(id=f"follow-{identifier}"), key, actor
        )
        outcome = self.service.request(
            actor, request_id, AgentRequest(kind="send-queue", client_id=client, hashes=[infohash])
        )
        if outcome.get("status") == "pending":
            self.service.execute(outcome["id"], approved=False)

    def _send_upgrade(self, identifier: str, client: str, infohash: str) -> None:
        from torrentlinker.download_queue import entries

        key = next(
            e.key for e in entries(self._setup(client).store) if e.candidate.infohash == infohash
        )
        self._send(identifier, client, infohash, key)

    def _dispatch(self, identifier: str, found: dict[str, Any]) -> None:
        """Queue the verified release and send it through the RSS dispatcher: its daily-byte,
        daily-torrent and disk-reserve checks apply. Blocked, it stays queued and is tried
        again; a send that comes back uncertain is never tried again."""
        row = self._row(identifier)
        if row["sent"]:
            return
        try:
            if found.get("protocol") == "usenet":
                found = self._send_usenet(row, found)
            else:
                self._send(identifier, row["client"], found["hash"], self._enqueue(row, found))
        except Exception as error:  # noqa: BLE001 - recorded for the Owner, tried again later
            self._note(identifier, "blocked", self.service.setup.secrets.redact(str(error)))
            return
        self._mark_sent(row, found, auto=True)

    def _send_usenet(
        self, row: dict[str, Any], found: dict[str, Any], target: str = "title"
    ) -> dict[str, Any]:
        """Send a Newznab release to the first enabled Usenet client. The film's category and
        the client's own folders decide where it lands; no torrent queue is involved. Returns
        the release with where it went, which is what the follow remembers as sent."""
        return {**found, "usenet": self.send_usenet(row["client"], found, row["id"], target)}

    def send_usenet(
        self, client: str, release: dict[str, Any], follow: str, target: str = "title"
    ) -> dict[str, Any]:
        """Send a Usenet release under the follows' grant, as a torrent is: the daily byte and
        count limits (shared with the torrents) and the disk reserve on the client's completed
        folder are checked first, and the send is counted once it has gone (#290)."""
        from torrentlinker.usenet_budget import target_units

        candidate = Candidate(
            release["name"], release["size"], release["download_url"], 0, None,
            categories=tuple(release.get("categories") or ()), tracker=release["indexer"],
            protocol="usenet",
        )  # fmt: skip
        return self.send_nzb(
            client,
            candidate,
            attempt=f"{follow}:{release['hash']}",
            units=target_units(target, release),
        )

    def send_nzb(
        self,
        client: str,
        candidate: Candidate,
        usenet_client: str = "",
        category: str = "",
        *,
        attempt: str = "",
        units: list[list[str]] | None = None,
    ) -> dict[str, Any]:
        """Manual Search and follows share this client's daily quota and disk reserve."""
        from torrentlinker.usenet_clients import send_release

        with self.lock:
            actor = self._grant(client)
        access = self.service.access
        return send_release(
            self._setup(client),
            candidate,
            usenet_client,
            category,
            access=access,
            actor=actor,
            grant=access.grant(actor),
            attempt=attempt,
            units=units,
        )

    # -- Running -----------------------------------------------------------------------------

    def tick(self, stop: threading.Event | None = None) -> int:
        """Every follow reads the Catalogue and RSS; the few whose turn has come search the
        Indexers, one paced search each. Returns how many searched."""
        now = self.clock()
        due = []
        queue = self._queue_status()
        for row in self._rows():
            if row["held_by"]:  # a Source still manages this film (#256)
                continue
            if self._held(row):
                if row["upgrade"]:
                    self._upgrade(row, now)
                continue
            if row["sent"]:
                self._review_sent(row, queue.get(row["client"], {}))
                continue
            self.refresh(row["id"])
            if row["next_search"] <= now and self._released(row, now):
                due.append(row)
        due.sort(key=lambda r: r["last_search"])
        searched = 0
        for row in due[:SEARCHES_PER_TICK]:
            if stop is not None and stop.is_set():
                break
            self.refresh(row["id"], live=True, background=True)
            searched += 1
        self.series.tick()
        self.music.tick()
        self.books.tick()
        self.adult.tick()
        self.comics.tick()
        return searched

    # -- IRC announces (#291) ---------------------------------------------------------------

    def announced(self, indexer: str, announce) -> tuple[int, bool]:
        """A tracker announced `name` on IRC: the film follows it can be (its title, then its
        year) search that Indexer now, and the series follows it can be read it again. What is
        found goes through the same verification, review and limits as at the next tick."""
        from torrentlinker.tracker_series import parse_series_release

        name = announce.title
        looked = 0
        seen = False
        for row in self._rows():
            if row["held_by"] or self._held(row) or row["sent"] or not self._titled(name, row):
                continue
            candidates = self.refresh(row["id"], live=True, background=True, only=indexer)
            seen |= any(c["indexer"] == indexer and announce.matches(c["name"]) for c in candidates)
            looked += 1
        self._rss = (0.0, [])  # the releases RSS knows were just read again: read them anew
        title = _plain(parse_series_release(name).title)
        if title:
            for row in self.series._rows():
                if row["held_by"] or title not in {
                    _plain(row["title"]), _plain(row["original_title"])
                }:  # fmt: skip
                    continue
                candidates = self.series.refresh(row["id"], announcing=indexer)
                seen |= any(
                    c["tracker"] == indexer and announce.matches(c["name"]) for c in candidates
                )
                looked += 1
        return looked, seen

    # -- Upgrade automatically (#250) -------------------------------------------------------

    def upgrade_failure(self, row: dict[str, Any]) -> str:
        """Keep a refused upgrade visible until its owner permits trying another release."""
        refused = self._setup(row["client"]).store.refused_follow_upgrades(row["id"])
        if not refused:
            return ""
        with self.lock, self.db:
            for infohash, title, reason in refused:
                if self.db.execute(
                    "SELECT 1 FROM follow_rejected WHERE follow=? AND infohash=?",
                    (row["id"], infohash),
                ).fetchone():
                    continue
                if not row["retry"]:
                    return f"{title}: {reason}"
                self.db.execute(
                    "INSERT OR IGNORE INTO follow_rejected VALUES (?,?)", (row["id"], infohash)
                )
        return ""

    def _upgrade(self, row: dict[str, Any], now: float) -> None:
        """A held film below its cutoff is replaced by the better release Better versions
        suggests, through Replace; looked at once per SEARCH_EVERY."""
        from torrentlinker.media_tracker import film_key
        from torrentlinker.usenet_budget import check_target

        if reason := self.upgrade_failure(row):
            if row["note"] != "failed" or row["detail"] != reason:
                self._note(row["id"], "failed", reason)
            return
        if self.upgrader is None or now - row["upgrade_checked"] < SEARCH_EVERY:
            return
        self._write(row["id"], {"upgrade_checked": now})
        identifier = row["id"]
        titles = {t for t in (row["title"], row["original_title"]) if t}
        keys = [film_key(t, row["year"]) for t in sorted(titles)]
        try:
            check_target(self.service.access, identifier, [["title"]])
            replaced = self.upgrader(
                row["client"], keys, int(row["cutoff"]),
                lambda client, infohash: self._send_upgrade(identifier, client, infohash),
                target=row["upgrade_to"], accept=self._accepts(row), follow_id=identifier,
            )  # fmt: skip
        except Exception as error:  # noqa: BLE001 - blocked: tried again at the next tick
            reason = self.service.setup.secrets.redact(str(error))[:300]
            self._write(identifier, {"note": "blocked", "detail": reason, "upgrade_checked": 0})
            return
        if replaced:
            self._note(row["id"], "upgraded", replaced)

    # -- A failed download (#251) ---------------------------------------------------------------

    def _failure(self, row: dict[str, Any], queue: dict[str, tuple[str, str]]) -> str:
        """Why the sent release has cleanly failed, or "" while it is fine or uncertain."""
        watch = json.loads(row["watch"]) if row["watch"] else {}
        if row["sent"].get("usenet"):
            return self._usenet_failure(row, row["sent"]["usenet"])
        reason, update = self.judge(row["client"], row["sent"]["hash"], watch, queue)
        if update is not None:
            self._write(row["id"], {"watch": json.dumps(update)})
        return reason

    def _usenet_failure(self, row: dict[str, Any], sent: dict[str, Any]) -> str:
        reason, done = self.usenet_check(row["client"], sent)
        if done:
            self._write(row["id"], {"watch": json.dumps({"done": True})})
        return reason

    def usenet_check(self, client: str, sent: dict[str, Any]) -> tuple[str, bool]:
        """Why a release sent to a Usenet client has failed ("" while it downloads or is
        unknown), and whether it has completed, after which it is never looked at again."""
        from torrentlinker.usenet_clients import UsenetClients

        try:
            job = UsenetClients(self._setup(client)).progress(sent["client_id"], sent["job_id"])
        except Exception:  # noqa: BLE001 - the client does not answer: judge nothing
            return "", False
        if job is None:
            return "", False
        if job.state == "completed":
            return "", True
        if job.state == "failed":
            return job.error or "The Usenet client reported a failure.", False
        return "", False

    def usenet_remove(self, client: str, sent: dict[str, Any]) -> None:
        from torrentlinker.usenet_clients import UsenetClients

        try:
            UsenetClients(self._setup(client)).client(sent["client_id"]).remove(sent["job_id"])
        except Exception:  # noqa: BLE001 - left in the client; the Owner removes it
            pass

    def judge(
        self, client: str, infohash: str, watch: dict[str, Any], queue: dict[str, tuple[str, str]]
    ) -> tuple[str, dict[str, Any] | None]:
        """Judge a sent release: (why it has cleanly failed or "", the watch to store or None).
        Films and series follows share it."""
        if watch.get("usenet"):
            reason, done = self.usenet_check(client, watch["usenet"])
            return reason, {**watch, "done": True} if done else None
        status, reason = queue.get(infohash.lower(), ("", ""))
        if status == "uncertain":
            return "", None  # the client may hold it: the Owner checks, whatever the switch
        if status in ("failed", "refused"):
            return reason or "The client did not take the release.", None
        safe = bool(watch.get("safe"))
        try:
            torrent = self._setup(client).client().torrent(infohash, with_files=not safe)
        except Exception:  # noqa: BLE001 - the client is unreachable: judge nothing
            return "", None
        if torrent is None:
            return "", None
        if not safe and torrent.files:
            if bad := dangerous_file(torrent.files):
                return f"{DANGEROUS}: {bad}", None
            safe = True  # its file list is known and holds nothing that runs: looked at once
        keep: dict[str, Any] = {"safe": True} if safe else {}
        now = self.clock()
        if torrent.progress >= 1:
            return "", {"done": True, **keep}  # complete: never looked at again
        if not torrent.state.startswith(DOWNLOADING_STATES):
            moving = True
        else:
            moving = watch.get("progress") != torrent.progress
        if moving:
            fresh = {"progress": torrent.progress, "since": now, **keep}
            return "", (fresh if watch != fresh else None)
        hours = int(self.settings()["stall_hours"])
        if now - watch["since"] >= hours * 3600:
            return f"No progress for {hours} hours.", None
        return "", (None if watch.get("safe") == keep.get("safe") else {**watch, **keep})

    def _review_sent(self, row: dict[str, Any], queue: dict[str, tuple[str, str]]) -> None:
        """A sent release that failed cleanly is blocked and the next one is chosen, when the
        follow's switch is on; off, the failure waits for the Owner."""
        with self._busy:
            row = self._row(row["id"])
            if not row["sent"] or '"done"' in (row["watch"] or ""):
                return
            reason = self._failure(row, queue)
            if not reason:
                return
            if not row["retry"]:
                if row["note"] != "failed":
                    self._note(row["id"], "failed", reason)
                return
            infohash = row["sent"]["hash"]
            with self.lock, self.db:
                self.db.execute(
                    "INSERT OR IGNORE INTO follow_rejected VALUES (?,?)", (row["id"], infohash)
                )
            self.block_dangerous(infohash, reason)
            self._withdraw(row, infohash, queue)
            self._write(row["id"], {"sent": "", "watch": "", "found": ""})
            self.refresh(row["id"])

    def dangerous(self) -> set[str]:
        """The releases found dangerous: no follow proposes them again."""
        with self.lock:
            rejected = {
                r["infohash"] for r in self.db.execute("SELECT infohash FROM follow_dangerous")
            }
        return rejected | self.service.setup.store.unsafe_media_hashes()

    def block_dangerous(self, infohash: str, reason: str) -> None:
        """Remember a dangerous release for every follow; any other failure is the follow's."""
        if is_dangerous(reason):
            with self.lock, self.db:
                self.db.execute(
                    "INSERT OR REPLACE INTO follow_dangerous VALUES (?,?)", (infohash, reason)
                )

    def _withdraw(
        self, row: dict[str, Any], infohash: str, queue: dict[str, tuple[str, str]]
    ) -> None:
        """Take the failed release out of the queue and, when TorrentLinker added it, out of the
        client; its files stay (the client's plain removal never deletes them)."""
        from torrentlinker.download_queue import SEARCH_TAG, entries

        setup = self._setup(row["client"])
        if (usenet := (row.get("sent") or {}).get("usenet")) is not None:
            self.usenet_remove(row["client"], usenet)
            return
        keys = [
            e.key
            for e in entries(setup.store)
            if e.candidate.infohash == infohash and e.status in ("queued", "failed", "refused")
        ]
        if keys:
            setup.store.remove_downloads(keys)
        status, _ = queue.get(infohash.lower(), ("", ""))
        if status in ("failed", "refused"):
            # This attempt never added the torrent. An earlier search may own the same hash.
            return
        try:
            client = setup.client()
            torrent = client.torrent(infohash, with_files=False)
            if torrent is not None and SEARCH_TAG in torrent.tags:
                client.remove(infohash)
        except Exception:  # noqa: BLE001 - left in the client; the Owner removes it
            pass

    # -- Workspace ---------------------------------------------------------------------------

    def request(self, parts: list[str], body: dict[str, Any], method: str, query: dict[str, str]):
        """The follows' operations by path, for the web routes and both hosts' workspaces."""
        if parts and parts[0] == "series":
            return self.series.request(parts[1:], body, method)
        if parts and parts[0] == "music":
            return self.music.request(parts[1:], body, method)
        if parts and parts[0] == "books":
            return self.books.request(parts[1:], body, method)
        if parts and parts[0] == "comics":
            return self.comics.request(parts[1:], body, method)
        if parts and parts[0] == "adult":
            return self.adult.request(parts[1:], body, method)
        if not parts:
            if method == "GET":
                return self.listing()
            if method == "POST":
                return self.create(body)
        if parts == ["settings"]:
            if method == "GET":
                return self.settings()
            if method in ("POST", "PUT"):
                return self.set_settings(body)
        if parts in (["music-search"], ["book-search"]) and method == "GET":
            term = query.get("q", "").strip()
            music = parts == ["music-search"]
            kind = query.get("type", "artist" if music else "book")
            if kind not in (("artist", "album") if music else ("book", "author")):
                raise ValueError("Unknown search type.")
            if len(term) > 200:
                raise ValueError("Search names must be at most 200 characters.")
            if len(term) < 2:
                return {"results": []}
            catalogue = self.music.client() if music else self.books.client()
            try:
                return {"results": catalogue.search(term, kind)}
            except FileNotFoundError as error:
                raise ValueError("The offline Open Library catalogue is not installed.") from error
        if parts == ["tmdb-search"] and method == "GET":
            return {"rows": self.tmdb_search(query.get("q", ""))}
        if len(parts) == 1 and method == "DELETE":
            self.remove(parts[0])
            return {"deleted": parts[0]}
        if len(parts) == 1 and method in ("PATCH", "POST"):
            return self.update(parts[0], body)
        if len(parts) == 2 and method == "POST":
            action = {"validate": self.validate, "ignore": self.ignore, "search": self.search_now}
            if parts[1] in action:
                return action[parts[1]](parts[0])
        raise ValueError("Unknown follow operation.")
