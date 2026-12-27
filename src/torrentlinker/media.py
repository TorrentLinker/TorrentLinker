"""Read-only local media inventory and instance-bound playback coordination."""

from __future__ import annotations

import glob
import hashlib
import json
import logging
import math
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import cache
from pathlib import Path
from typing import Any
from uuid import uuid4
from xml.etree import ElementTree

from guessit import guessit

from torrentlinker import media_artwork, media_shelves, media_tracks
from torrentlinker.accounts import OWNER, OWNER_ACTOR, Actor, Permission
from torrentlinker.domain import ContentKind
from torrentlinker.fair_lock import FairRLock
from torrentlinker.film_names import FILM_PART, VOLUME, split_film_title, volume_title
from torrentlinker.library_series import SeriesAliases, library_name, name_key
from torrentlinker.media_usage import MediaUsage
from torrentlinker.music_shelf import ORDERS as PLAYLIST_ORDERS
from torrentlinker.music_shelf import TABLES as MUSIC_TABLES
from torrentlinker.music_shelf import MusicShelf, checked_rules
from torrentlinker.sqlite_support import migration
from torrentlinker.tracker_browse import TrackerBrowse
from torrentlinker.tracker_films import TrackerFilms
from torrentlinker.tracker_series import TrackerSeries

log = logging.getLogger(__name__)
VIDEO = {".mp4", ".m4v", ".mkv", ".webm", ".avi", ".mov", ".mpeg", ".mpg", ".ts", ".wmv"}
AUDIO = {".mp3", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".wav", ".aiff", ".wma", ".wv", ".m4b"}
# What makes an audio file a book read aloud (#271): an m4b, a genre tag, a folder named for it,
# or a Library Folder of the Audiobooks kind. Chapters of a book share a `book_id`.
AUDIOBOOK_GENRES = {"audiobook", "audio book", "audiobooks", "livre audio", "livres audio"}
AUDIOBOOK_GENRES |= {"spoken & audio", "spoken word", "speech", "hörbuch", "audiolibro"}
AUDIOBOOK_FOLDERS = {"audiobook", "audiobooks", "audio books", "livre audio", "livres audio"}
AUDIOBOOK_FOLDERS |= {"livres audios", "hörbücher", "audiolibros"}
POSTER_BUDGET = 90.0  # seconds a scan may spend downloading posters; the rest wait for the next one
# How long one listing's rows stand for the next. A Media page asks for a dozen listings
# of the same library within a second, and the player writes a position every second, so
# the window is short on purpose: what a page shows is read again, only which rows match
# a filter may be this far behind.
ROWS_HELD = 2.0  # seconds
SETUP_HELD = 2.0  # seconds a client's Settings copy stands; see MediaLibrary.setup
# `row` reads an item's progress and age rating itself unless they are handed to it; a
# listing hands over what it read for the whole library in one query each.
UNREAD = object()
PARTIAL = (".part", ".partial", ".!qb", ".!ut", ".crdownload", ".tmp")


# A file is an episode only when its name says so (S01E02, S3.EP 27, 1x02, Saison 2) or its
# folder is a season. "Episode 4", "1080" or a year alone made films look like series.
EPISODE_MARK = re.compile(
    r"(?i)(?<![a-z0-9])"
    r"(?:S\d{1,2}[ ._-]?EP?[ ._-]?\d{1,3}|\d{1,2}x\d{2}|(?:season|saison)[ ._-]?\d{1,2})"
    r"(?![a-z0-9])"
)
SEASON_FOLDER = re.compile(
    r"(?i)(?<![a-z0-9])(?:S\d{1,2}|(?:season|saison)[ ._-]?\d{1,2})(?![a-z0-9])"
)


# Anime releases number episodes their own way: "Session 01", "e01m", "OAV 2". An OAV is
# kept apart from the series' episodes.
ANIME_MARK = re.compile(
    r"(?i)(?<![a-z0-9])(?:(?P<oav>oav|ova|oad)[ ._-]?|session[ ._-]?|ep?[ ._-]?(?=\d{2}))"
    r"(?P<number>\d{1,3})m?(?![a-z0-9])"
)
ANIME_FOLDERS = {"anime", "animes", "animé", "animés", "japanimation", "manga", "mangas"}


def _unfinished_path(path: Path, unfinished: set[Path]) -> bool:
    """An incomplete file or a folder with an unknown torrent layout blocks playback."""
    return path in unfinished or any(parent in unfinished for parent in path.parents)


def anime_episode(path: Path) -> tuple[int, bool] | None:
    """The episode number of an anime-style file name, and whether it is an OAV."""
    found = ANIME_MARK.search(path.stem)
    return (int(found["number"]), bool(found["oav"])) if found else None


# Ranger retains consecutive episode numbers; release names may also carry a revision.
NUMBERED_EPISODES = re.compile(r"(?i)(?<![a-z0-9])S(\d{1,2})((?:E\d{1,3})+)(?:v\d+)?(?![a-z0-9])")


def numbered_anime_pack(paths: list[Path]) -> dict[Path, tuple[int, int, str]]:
    """Recognize a flat run of numbered episodes alongside a single named OAV."""
    if len(paths) < 3 or len({p.parent for p in paths}) != 1:
        return {}
    declared = re.search(r"(?<!\w)(\d{1,3})\s*EP(?:S|ISODES)?(?!\w)", paths[0].parent.name, re.I)
    numbered = r"(\d{1,3})(?:\.\s+|\s+[-–]\s+)(.+)"
    if declared:
        numbered = r"(\d{1,3})(?:\.\s+|\s+[-–]\s+|\s+)(.+)"
    result = {}
    regular = set()
    specials = 0
    for path in paths:
        if path.suffix.lower() not in VIDEO:
            return {}
        if match := re.fullmatch(numbered, path.stem):
            number = int(match[1])
            regular.add(number)
            result[path] = (1, number, match[2])
        elif match := re.fullmatch(r"(?:OAV|OVA|OAD)\s*[-–]\s*(.+)", path.stem, re.I):
            specials += 1
            result[path] = (0, 1, match[1])
        else:
            return {}
    count = len(paths) - specials
    if declared and int(declared[1]) != count:
        return {}
    if specials > 1 or (not declared and specials != 1) or regular != set(range(1, count + 1)):
        return {}
    return result


def numbered_episodes(path: Path) -> tuple[int, list[int]] | None:
    match = NUMBERED_EPISODES.search(path.stem)
    if not match:
        return None
    return int(match[1]), [int(n) for n in re.findall(r"\d+", match[2])]


def is_episode(path: Path) -> bool:
    return bool(
        NUMBERED_EPISODES.search(path.stem)
        or EPISODE_MARK.search(path.name)
        or SEASON_FOLDER.search(path.parent.name)
        or anime_episode(path)
    )


def place_oavs(oavs: list[dict], episodes: list[dict]) -> list[dict]:
    """Where each OAV of a series goes in its timeline. Nothing stores which episode an OAV
    follows, so an OAV is shown after the last season that began in or before the OAV's year
    (a season or an OAV with no known year does not count against it: it follows the last
    such season; one older than every season follows the first). An OAV goes after the
    season's last episode, and OAVs of one season are ordered by their number. Each OAV gets
    `after_season`; a series with no regular season places none (its OAVs are its own card)."""
    firsts: dict[int, int] = {}
    for row in episodes:
        if row["season"] is None or row["season"] == 0:
            continue
        year = int(row["year"]) if str(row.get("year") or "").isdigit() else 0
        found = firsts.get(row["season"], 0)
        firsts[row["season"]] = min(filter(None, (found, year)), default=0)
    seasons = sorted(firsts)
    if not seasons:
        return []
    placed = []
    for row in oavs:
        year = int(row["year"]) if str(row.get("year") or "").isdigit() else 0
        fits = [n for n in seasons if not year or not firsts[n] or firsts[n] <= year]
        placed.append({**row, "after_season": fits[-1] if fits else seasons[0]})
    placed.sort(key=lambda r: (r["after_season"], r["episode"] or 0, r["id"]))
    return placed


def is_anime_details(details) -> bool:
    """Japanese animation, as c411's TMDb details describe it."""
    genres = details.get("genres") or []
    keywords = details.get("keywords") or []
    countries = details.get("countries") or []
    return "anime" in keywords or "Animation" in genres and "Japan" in countries


def is_anime(body, path) -> bool:
    """c411's details decide; without them, a folder named Anime (or Manga) does."""
    if body.get("anime") is not None:
        return bool(body["anime"])
    if body.get("kind") != "video":
        return False
    return any(part.casefold() in ANIME_FOLDERS for part in Path(path).parent.parts)


# GuessIt can label the language and audio-description flags after a film year as a subtitle.
RELEASE_AUDIO_SUFFIX = re.compile(r"multi(?:[ ._-]+(?:ad|vff|vfq|vfi|vf2))*", re.I)


def film_title(guessed, path: Path) -> str:
    """`Star Wars Episode 4 – A New Hope` for a film the guesser split into parts."""
    if numbered := split_film_title(path.name):
        return numbered
    title = volume_title(guessed, path.name)
    number, subtitle = guessed.get("episode"), guessed.get("alternative_title")
    if title and isinstance(number, int):
        title += f" Episode {number}"
    if isinstance(subtitle, list):
        subtitle = " – ".join(str(part) for part in subtitle)
    if title and subtitle:
        year = str(guessed.get("year") or "")
        after_year = path.stem.partition(year)[2] if year else ""
        audio_flags = RELEASE_AUDIO_SUFFIX.fullmatch(str(subtitle)) and re.match(
            r"[ ._()-]+multi\b", after_year.replace("_", " "), re.I
        )
        if not audio_flags:
            title += f" – {subtitle}"
    if title:
        from torrentlinker.library_items import bracketed

        return bracketed(path.stem, title)  # "[REC]⁴ – Apocalypse", never "⁴ – Apocalypse"
    return f"Episode {number}" if isinstance(number, int) else path.stem


SEASON_FOLDER = re.compile(r"(?:saison|season)\s*\d{1,3}|specials", re.I)


def series_folder(path: Path) -> str:
    """The series an episode filed as "<Série (Année)>/Saison NN/…" belongs to: its folder's
    name, without its year or ids. Empty when it is not filed so."""
    if path.parent.name != "Ordre absolu" and not SEASON_FOLDER.fullmatch(path.parent.name):
        return ""
    name = re.sub(r"\s*\[(?:tmdbid|imdbid|tvdbid)-[^\]]*\]", "", path.parent.parent.name)
    return re.sub(r"\s*\(\d{4}\)\s*$", "", name).strip()


def wrong_kind(body: dict, details: dict) -> bool:
    """A film's record for a series' episode, or a series' record for a film."""
    kind, series = str(details.get("type") or "").lower(), bool(body.get("series"))
    return (series and kind == "movie") or (not series and kind in {"tv", "series", "show"})


def genres_of(value) -> list[str]:
    """`Horreur, Mystère` -> each genre; release details list several in one field."""
    return [genre.strip() for genre in str(value or "").split(",") if genre.strip()]


def rating_of(row) -> float:
    try:
        return float(row.get("rating") or 0)
    except (TypeError, ValueError):
        return 0.0


HIGHLY_RATED = 7.0  # the "Highly rated" home row and view


def identity(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:32]


def _rebased(value: Any, old: Path, new: Path) -> Any:
    """Every path in a stored body that is `old` or under it, set under `new`."""
    if isinstance(value, dict):
        return {k: _rebased(v, old, new) for k, v in value.items()}
    if isinstance(value, list):
        return [_rebased(v, old, new) for v in value]
    if isinstance(value, str) and value.startswith(str(old)):
        here = Path(value)
        if here == old:
            return str(new)
        if here.is_relative_to(old):
            return str(new / here.relative_to(old))
    return value


def bounded_number(value, maximum=8640000):
    number = float(value)
    if not math.isfinite(number) or not 0 <= number <= maximum:
        raise ValueError("Player value is outside its supported range.")
    return number


@cache
def ffmpeg_available():
    """Whether ffmpeg is installed; asked once, since every listed item needs the answer."""
    return shutil.which("ffmpeg") is not None


_TEXT_SUBTITLE_FORMATS = {"utf-8", "ascii", "subrip", "ass", "ssa", "webvtt", "timed text"}
_LANGUAGE_NAMES = {
    "fr": "Français",
    "en": "Anglais",
    "es": "Espagnol",
    "de": "Allemand",
    "it": "Italien",
    "ja": "Japonais",
    "pt": "Portugais",
    "ru": "Russe",
    "zh": "Chinois",
    "ko": "Coréen",
    "ar": "Arabe",
    "hi": "Hindi",
    "nl": "Néerlandais",
}


def sidecar_language(suffix):
    """The ISO 639-1 code in `.fr`, `.en.forced`… after a video's name, or ''."""
    for part in suffix.lower().split("."):
        code = media_tracks.language(part)
        if len(code) == 2 and code.isalpha():
            return code
    return ""


def sidecar_subtitles(path: Path) -> list[dict[str, Any]]:
    """The .srt and .vtt files named after the video, beside it."""
    found = []
    for subtitle in sorted(path.parent.glob(glob.escape(path.stem) + "*"))[:100]:
        if subtitle.suffix.lower() in {".srt", ".vtt"} and (
            subtitle.stem == path.stem or subtitle.stem.startswith(path.stem + ".")
        ):
            found.append(
                {
                    "id": identity(subtitle.name),
                    "label": subtitle.stem,
                    "language": sidecar_language(subtitle.stem[len(path.stem) :]),
                    "path": str(subtitle),
                }
            )
    return found


def free_subtitle_path(video: Path, language: str) -> Path:
    """`Name.lang.srt` beside the video, or `Name.lang.2.srt`… when a file is already there:
    an existing subtitle is never overwritten."""
    code = language if len(language) == 2 and language.isalpha() else "und"
    candidate = video.with_name(f"{video.stem}.{code}.srt")
    number = 1
    while candidate.exists() or candidate.is_symlink():
        number += 1
        candidate = video.with_name(f"{video.stem}.{code}.{number}.srt")
    return candidate


def embedded_subtitle_tracks(body) -> list[dict[str, Any]]:
    """Every subtitle stream inside the video, for extraction: text ones are extractable,
    picture ones (PGS, VobSub) are listed as not."""
    tracks = []
    for number, track in enumerate(body.get("embedded_subtitles") or []):
        code = media_tracks.language(str(track.get("language", track.get("label", ""))))
        text = str(track.get("format", "")).lower() in _TEXT_SUBTITLE_FORMATS
        tracks.append(
            {
                "number": number,
                "language": code if len(code) == 2 else "",
                "format": str(track.get("format", "")),
                "forced": bool(track.get("forced")),
                "sdh": bool(track.get("sdh")),
                "extractable": text and ffmpeg_available(),
            }
        )
    return tracks


def embedded_subtitle_rows(body):
    """The text subtitle streams inside the video file, which a browser cannot read from
    the container. `n` of `embedded-<n>` is the stream's place among the file's subtitle
    streams (`ffmpeg -map 0:s:<n>`); picture subtitles are skipped but still counted."""
    if not body.get("embedded_subtitles") or not ffmpeg_available():
        return []
    rows = []
    for number, track in enumerate(body["embedded_subtitles"]):
        if str(track.get("format", "")).lower() not in _TEXT_SUBTITLE_FORMATS:
            continue
        code = media_tracks.language(str(track.get("language", track.get("label", ""))))
        label = _LANGUAGE_NAMES.get(code) or (code.upper() if code.isalpha() else "Sous-titres")
        if track.get("sdh"):
            label += " SDH"
        if track.get("forced"):
            label += " forcés"
        rows.append(
            {
                "id": f"embedded-{number}",
                "label": label,
                **({"language": code} if len(code) == 2 else {}),
            }
        )
    return rows


def _parts(items: list, size: int = 500) -> Iterator[list]:
    """`items` in slices that fit one query's bound variables."""
    for start in range(0, len(items), size):
        yield items[start : start + size]


class UnfinishedMedia(ValueError):
    """A registered file belongs to a download or verification still in progress."""


# A title's rows: the item, its other copies, its series' episodes. One indexed lookup each,
# joined by UNION: with OR, SQLite walked every row of the client's library.
SIBLINGS = (
    "SELECT * FROM media_items WHERE client=? AND id=?"
    " UNION SELECT * FROM media_items WHERE client=? AND c_content_id=?"
)
SIBLINGS_SERIES = " UNION SELECT * FROM media_items WHERE client=? AND c_series=?"


class MediaLibrary(TrackerFilms, TrackerSeries, MediaUsage):
    def __init__(self, agent, clock=time.monotonic):
        self.agent = agent
        self.clock = clock
        self.lock = FairRLock()
        self._readers = threading.local()
        self._file = agent.setup.path.parent / "media.sqlite"
        self.db = sqlite3.connect(self._file, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        # The player saves its position every second: without WAL each save waited for
        # several disk syncs. NORMAL keeps the database intact; a power cut may lose the
        # last few position updates.
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.scanning: set[str] = set()
        self.arrived: Callable[[str, list[str]], None] | None = None  # new videos: subtitles
        # Old releases a replaced film leaves while they finish seeding: not listed (#204).
        self.hidden_paths: Callable[[str], list[Path]] = lambda client_id: []
        # Albums with missing tracks: {album card: (tracks it has, tracks there are)} (#46).
        self.album_totals: Callable[[], dict[str, tuple[int, int]]] = dict
        # Requests for the new season packs of the series Members follow (#217).
        self.series_followed: Callable[[str], Any] = lambda client_id: 0
        # The rows one listing builds, for the next listing of the same library to reuse.
        # A Media page asks for a dozen listings of the same items (home_rows), and each
        # one used to build a row for every record before filtering down to a screenful.
        self._rows: dict[tuple, tuple[float, list[dict]]] = {}
        self._setups: dict[str, tuple[float, Any]] = {}
        self.previews: dict[str, dict[str, Any]] = {}
        self.observations: dict[str, tuple[object, tuple, set[Path]]] = {}
        self.unfinished_files: dict[str, dict[str, dict[str, int]]] = {}
        with self.db:
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS media_items
                    (id TEXT, client TEXT, path TEXT, folder TEXT, size INTEGER,
                    modified INTEGER, added REAL, body TEXT, PRIMARY KEY(client,id));
                CREATE TABLE IF NOT EXISTS media_progress
                    (client TEXT, item TEXT, position REAL, duration REAL, watched INTEGER,
                    account TEXT NOT NULL DEFAULT 'owner', viewer TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY(client,item,account,viewer));
                CREATE TABLE IF NOT EXISTS catalogue_credits
                    (kind TEXT, tkey TEXT, source TEXT, body TEXT, PRIMARY KEY(kind,tkey));
                CREATE TABLE IF NOT EXISTS media_options (key TEXT PRIMARY KEY, body TEXT);
                CREATE TABLE IF NOT EXISTS media_sessions
                    (id TEXT PRIMARY KEY, token TEXT, client TEXT, platform TEXT,
                    updated REAL, body TEXT, commands TEXT, actor TEXT DEFAULT '',
                    conversation TEXT DEFAULT '', account TEXT NOT NULL DEFAULT 'owner',
                    viewer TEXT NOT NULL DEFAULT '');
                CREATE TABLE IF NOT EXISTS media_playlists
                    (id TEXT PRIMARY KEY, client TEXT, name TEXT, items TEXT,
                    account TEXT NOT NULL DEFAULT 'owner', viewer TEXT NOT NULL DEFAULT '');
                CREATE TABLE IF NOT EXISTS media_selections
                    (id TEXT PRIMARY KEY, actor TEXT, client TEXT, items TEXT);
            """)
        with self.db:
            if self.db.execute(
                "INSERT OR IGNORE INTO media_options VALUES ('migration-tracker-v1','true')"
            ).rowcount:
                self.db.execute("DELETE FROM media_options WHERE key GLOB 'tracker:*:*'")
        self.migrate_to_actors()
        self.create_usage()
        self.create_ratings()
        self.create_films()
        self.create_series()
        self.browse = TrackerBrowse(self)
        self.shelf = MusicShelf(self)
        self.forget_tr4ker()
        from torrentlinker.curated_catalogue import import_media

        import_media(self.db)
        self.index_items()
        self._restore_indexed_library_facts()
        self._restore_collection_films()
        self._restore_numbered_films()
        self._restore_catalogue_aliases()
        key = "migration-flat-anime-v1"
        with self.lock, self.db:
            if not self.db.execute("SELECT 1 FROM media_options WHERE key=?", (key,)).fetchone():
                for (client,) in self.db.execute("SELECT DISTINCT client FROM media_items"):
                    self._group_numbered_packs(client)
                self.db.execute("INSERT INTO media_options VALUES (?, 'true')", (key,))

    # What a listing narrows by, read out of each item's body so SQLite can index it. The
    # value is computed on read (VIRTUAL), so nothing is stored twice and no write path has
    # to keep it current; the index holds the computed value, which is what makes a filtered,
    # ordered page cost a lookup instead of a row built for every item in the library.
    INDEXED = {
        "kind": "$.kind",
        "year": "$.year",
        "language": "$.language",
        "series": "$.series",
        "album_id": "$.album_id",
        "artist": "$.artist",
        "album": "$.album",
        "content_id": "$.content_id",
    }

    def convert_png_masters(self, stop=None, limit: int | None = None) -> int:
        """Re-encode the posters still stored as PNG, a few at a time. Returns how many moved.

        Posters became WebP, and readers take either suffix, so the ones already stored are
        converted here rather than left for someone to run a script. It is safe to interrupt:
        each master is replaced and its references repointed in one transaction before the
        PNG goes, so stopping leaves every record pointing at a file that exists.
        """
        from torrentlinker import media_artwork

        folder = self.agent.setup.path.parent / "media-artwork"
        moved = 0
        for path in media_artwork.png_masters(folder)[:limit]:
            if stop is not None and stop.is_set():
                break
            try:
                media_artwork.to_webp(path)
            except Exception:  # noqa: BLE001 - one unreadable master stops nothing
                log.warning("A stored poster could not be re-encoded; leaving it as it is.")
                continue
            with self.lock, self.db:
                media_artwork.repoint(self.db, path.name, path.with_suffix(".webp").name)
            path.unlink(missing_ok=True)
            moved += 1
        if moved:
            log.info("Re-encoded %d stored posters as WebP.", moved)
        return moved

    def index_items(self):
        """Give media_items its generated columns and their indexes, once.

        A column cannot be added as STORED, only as VIRTUAL, which suits this: the body is
        the one copy of the truth and these are views onto it. Adding them to a library of
        50,000 items, indexes included, takes under half a second.
        """
        with self.lock, self.db:
            # table_info leaves generated columns out; table_xinfo is the one that lists them.
            present = {row[1] for row in self.db.execute("PRAGMA table_xinfo(media_items)")}
            for name, path in self.INDEXED.items():
                column = "c_" + name
                if column not in present:
                    self.db.execute(
                        f"ALTER TABLE media_items ADD COLUMN {column} TEXT "
                        f"GENERATED ALWAYS AS (json_extract(body, '{path}')) VIRTUAL"
                    )
                self.db.execute(
                    f"CREATE INDEX IF NOT EXISTS media_items_{name} "
                    f"ON media_items(client, {column})"
                )
            # The order every listing returns them in, so a page is a walk of the index.
            self.db.execute(
                "CREATE INDEX IF NOT EXISTS media_items_added ON media_items(client, added DESC)"
            )
            self.db.execute(
                "CREATE INDEX IF NOT EXISTS media_items_folder ON media_items(client, folder)"
            )

            self.db.execute(
                "CREATE INDEX IF NOT EXISTS media_items_rating_groups "
                "ON media_items(client,c_series,id) WHERE c_kind='video'"
            )
            media_shelves.index(self.db)

    def migrate_to_actors(self):
        """Give progress, playlists and sessions an actor (ADR-0022); old rows are the Owner's.

        Runs once, in one transaction: an interrupted migration leaves the old tables intact.
        The account column's default is only for the old rows; new rows always name theirs.
        """

        def columns(table):
            return {r[1] for r in self.db.execute(f"PRAGMA table_info({table})")}

        with self.lock, migration(self.db):
            if "account" not in columns("media_progress"):
                self.db.execute("ALTER TABLE media_progress RENAME TO media_progress_old")
                self.db.execute("""
                    CREATE TABLE media_progress
                        (client TEXT, item TEXT, position REAL, duration REAL, watched INTEGER,
                        account TEXT NOT NULL DEFAULT 'owner', viewer TEXT NOT NULL DEFAULT '',
                        PRIMARY KEY(client,item,account,viewer))
                """)
                self.db.execute("""
                    INSERT INTO media_progress (client, item, position, duration, watched)
                        SELECT client, item, position, duration, watched FROM media_progress_old
                """)
                self.db.execute("DROP TABLE media_progress_old")
            for table in ("media_playlists", "media_sessions"):
                if "account" not in columns(table):
                    self.db.execute(
                        f"ALTER TABLE {table} ADD COLUMN account TEXT NOT NULL DEFAULT 'owner'"
                    )
                    self.db.execute(
                        f"ALTER TABLE {table} ADD COLUMN viewer TEXT NOT NULL DEFAULT ''"
                    )
            if "updated" not in columns("media_progress"):
                # When a position was last saved, for the cleanup rules' "last watched".
                self.db.execute("ALTER TABLE media_progress ADD COLUMN updated REAL")
            session_columns = columns("media_sessions")
            if "screen" not in session_columns:
                self.db.execute(
                    "ALTER TABLE media_sessions ADD COLUMN screen TEXT NOT NULL DEFAULT ''"
                )
            if "reported" not in session_columns:
                self.db.execute("ALTER TABLE media_sessions ADD COLUMN reported REAL")

    @contextmanager
    def reading(self) -> Iterator[sqlite3.Connection]:
        """A connection to read the library with, taking no lock.

        Everything shared one connection behind `self.lock`, so a listing that read every row
        of a large library kept the player's one-row session lookup waiting for it. WAL lets a
        reader of its own run beside the writer; each thread keeps one, and sees what has been
        committed. A thread that already holds the lock may be inside its own write
        transaction, which only the shared connection shows, so it reads there.
        """
        if self.lock.owned():
            yield self.db
            return
        reader = getattr(self._readers, "db", None)
        if reader is None:
            reader = sqlite3.connect(self._file, check_same_thread=False)
            reader.row_factory = sqlite3.Row
            reader.execute("PRAGMA query_only=1")
            self._readers.db = reader
        yield reader

    def setup(self, client_id):
        """This client's Setup, kept for a moment.

        `Settings.for_client` deep-copies the whole settings object, and `row` asks for one
        per item just to read which Torrent Client it is: a listing of 873 items spent 2.8 s
        of its 3.1 s in `copy.deepcopy`. The copy is kept for SETUP_HELD, long enough for one
        page's listings to share it and short enough that a Settings change is picked up.
        """
        client_id = client_id or self.agent.setup.settings.default_client_id
        now = self.clock()
        found = self._setups.get(client_id)
        if found is not None and now - found[0] <= SETUP_HELD:
            return found[1]
        self.agent.setup.settings.profile(client_id)
        setup = self.agent.for_client(client_id).setup
        self._setups[client_id] = (now, setup)
        return setup

    def forget_setups(self) -> None:
        """Drop the kept copies, for when Settings changes under us."""
        self._setups.clear()

    def _registered_path(self, client_id: str, value: str, folder: str) -> tuple[Path, Path]:
        setup = self.setup(client_id)
        roots = [f.path.absolute() for f in setup.settings.library_folders]
        base = Path(folder).absolute()
        path = Path(value).absolute()
        if base not in roots or not path.is_relative_to(base):
            raise ValueError("This media folder is no longer registered.")
        return path, base

    def checked_path(self, client_id: str, value: str, folder: str) -> Path:
        path, base = self._registered_path(client_id, value, folder)
        setup = self.setup(client_id)
        # Reject links in every ancestor, including an in-root symlink to another file.
        for ancestor in (path, *path.parents):
            if ancestor.is_symlink():
                raise ValueError("Media paths containing symbolic links are unavailable.")
        checked = setup.path_under_root(str(path), directory=False)
        if not checked.is_relative_to(base.resolve(strict=True)):
            raise ValueError("Media is outside its registered Library Folder.")
        return checked

    def _progress_follows(self, client_id, before: dict[str, int]) -> None:
        """Watch state of items that left the index goes to the one item of the same exact
        size that came in: the same file, moved or renamed. Called under the lock."""
        now = {
            r["id"]: r["size"]
            for r in self.db.execute(
                "SELECT id, size FROM media_items WHERE client=?", (client_id,)
            )
        }
        arrived: dict[int, list[str]] = {}
        for identifier, size in now.items():
            if identifier not in before:
                arrived.setdefault(size, []).append(identifier)
        for identifier, size in before.items():
            if identifier in now or len(arrived.get(size, [])) != 1:
                continue
            self.db.execute(
                "UPDATE OR IGNORE media_progress SET item=? WHERE client=? AND item=?",
                (arrived[size][0], client_id, identifier),
            )
            self._music_follows(client_id, identifier, arrived[size][0])

    def _music_follows(self, client_id: str, old_id: str, new_id: str) -> None:
        """A track's plays and favourite follow it to its new id (lock held)."""
        for table in MUSIC_TABLES:
            self.db.execute(
                f"UPDATE OR IGNORE {table} SET item=? WHERE client=? AND item=?",
                (new_id, client_id, old_id),
            )

    def record(self, client_id, identifier):
        self.setup(client_id)
        with self.reading() as db:
            row = db.execute(
                "SELECT * FROM media_items WHERE client=? AND id=?", (client_id, identifier)
            ).fetchone()
        if row is None:
            raise ValueError("Media item is unavailable. Refresh the media library.")
        registered = {
            str(folder.path.absolute()) for folder in self.setup(client_id).settings.library_folders
        }
        if row["folder"] not in registered:
            raise ValueError("This media folder is no longer registered.")
        return row

    def visibility(self, client_id, actor: Actor, item=None):
        """Whether the actor sees a library record (ADR-0022): its Library Folder and Content
        Kind are allowed, its Age Rating is at or under the limit (an unrated video is hidden
        under any limit; music has no rating) and adult content needs its Permission. The
        Owner sees everything. `item` narrows the ratings read to one item, or to a list."""
        if actor.owner:
            return lambda record: True
        settings = self.setup(client_id).settings
        adult_folders = {
            str(folder.path.absolute())
            for folder in settings.library_folders
            if folder.kind is ContentKind.ADULT
        }
        ranks: dict[str, int] = {}
        if actor.age_limit is not None:
            query = "SELECT item, rank FROM media_ratings WHERE client=? AND rank IS NOT NULL"
            values = [client_id]
            if isinstance(item, str):
                query, values = query + " AND item=?", [client_id, item]
            with self.reading() as db:
                if item is None or isinstance(item, str):
                    found = db.execute(query, values)
                    ranks = {r["item"]: r["rank"] for r in found}
                else:
                    for part in _parts(list(item)):
                        marks = ",".join("?" for _ in part)
                        found = db.execute(f"{query} AND item IN ({marks})", [client_id, *part])
                        ranks.update({r["item"]: r["rank"] for r in found})

        def sees(record) -> bool:
            if actor.folders is not None and record["folder"] not in actor.folders:
                return False
            if record["folder"] in adult_folders and not (
                settings.adult_content and actor.holds(Permission.ADULT)
            ):
                return False
            body = json.loads(record["body"])
            if body.get("kind") in ("music", "audiobook"):
                return actor.holds(Permission.MUSIC)
            kind = (
                Permission.ANIME
                if is_anime(body, record["path"])
                else Permission.SERIES
                if body.get("series")
                else Permission.FILMS
            )
            if not actor.holds(kind):
                return False
            rank = ranks.get(record["id"])
            return actor.age_limit is None or rank is not None and rank <= actor.age_limit

        return sees

    def visible(self, client_id, identifier, actor: Actor):
        """The item's record when the actor sees it. KeyError for a hidden item, the same as
        for a missing one, so a guessed identifier tells nothing."""
        try:
            record = self.record(client_id, identifier)
        except ValueError:
            raise KeyError(identifier) from None
        if not self.visibility(client_id, actor, identifier)(record):
            raise KeyError(identifier)
        return record

    def holders(self, identifiers) -> dict[str, str]:
        """`holder` for many items at once: the client holding each one that is held."""
        default = self.agent.setup.settings.default_client_id
        held: dict[str, str] = {}
        with self.reading() as db:
            for part in _parts(list(identifiers)):
                marks = ",".join("?" for _ in part)
                for row in db.execute(
                    f"SELECT id, client FROM media_items WHERE id IN ({marks})"
                    " ORDER BY client<>?, rowid",
                    [*part, default],
                ):
                    held.setdefault(row["id"], row["client"])
        return held

    def records(self, client_id, identifiers) -> dict[str, sqlite3.Row]:
        """The rows of these items in one client's library, as `record` would return each:
        ValueError, in the order given, for the first missing one or one outside the
        registered folders. One query for the lot, not one per item."""
        self.setup(client_id)
        if not all(isinstance(identifier, str) for identifier in identifiers):
            raise ValueError("Media item is unavailable. Refresh the media library.")
        wanted = list(dict.fromkeys(identifiers))
        rows: dict[str, sqlite3.Row] = {}
        with self.reading() as db:
            for part in _parts(wanted):
                marks = ",".join("?" for _ in part)
                for row in db.execute(
                    f"SELECT * FROM media_items WHERE client=? AND id IN ({marks})",
                    [client_id, *part],
                ):
                    rows[row["id"]] = row
        registered = {
            str(folder.path.absolute()) for folder in self.setup(client_id).settings.library_folders
        }
        for identifier in wanted:
            if identifier not in rows:
                raise ValueError("Media item is unavailable. Refresh the media library.")
            if rows[identifier]["folder"] not in registered:
                raise ValueError("This media folder is no longer registered.")
        return rows

    def visible_all(self, identifiers, actor: Actor) -> None:
        """`visible` for each of these items, found in the client that holds it (the default
        client when none does). KeyError for the first one the actor does not see."""
        wanted = list(dict.fromkeys(identifiers))
        default = self.agent.setup.settings.default_client_id
        held = self.holders(wanted)
        by_client: dict[str, list[str]] = {}
        for identifier in wanted:
            by_client.setdefault(held.get(identifier) or default, []).append(identifier)
        for client_id, ids in by_client.items():
            try:
                found = self.records(client_id, ids)
            except ValueError:
                # Say which one, the way a lone `visible` would: the first that fails.
                for identifier in ids:
                    self.visible(client_id, identifier, actor)
                raise
            sees = self.visibility(client_id, actor, ids)
            for identifier in ids:
                if not sees(found[identifier]):
                    raise KeyError(identifier)

    def visible_ids(self, client_id, actor: Actor) -> set[str]:
        sees = self.visibility(client_id, actor)
        with self.reading() as db:
            records = db.execute(
                "SELECT * FROM media_items WHERE client=?", (client_id,)
            ).fetchall()
        return {r["id"] for r in records if sees(r)}

    def holder(self, identifier) -> str | None:
        """The Torrent Client whose library holds this item, the default client first: a
        Member never chooses one."""
        default = self.agent.setup.settings.default_client_id
        with self.reading() as db:
            row = db.execute(
                "SELECT client FROM media_items WHERE id=? ORDER BY client<>? LIMIT 1",
                (identifier, default),
            ).fetchone()
        return row["client"] if row else None

    def resolve(self, client_id, identifier, incomplete=None):
        row = self.record(client_id, identifier)
        body = json.loads(row["body"])
        if body.get("incomplete"):
            raise UnfinishedMedia("This file is still downloading or awaiting Verification.")
        path = self.checked_path(client_id, row["path"], row["folder"])
        if not path.is_file() or path.stat().st_size != row["size"] or row["size"] <= 0:
            raise ValueError("This file is missing or has changed. Refresh the media library.")
        unfinished = self.incomplete_paths(client_id) if incomplete is None else incomplete
        if _unfinished_path(path, unfinished):
            raise UnfinishedMedia("This file is still downloading or awaiting Verification.")
        return path

    def incomplete_paths(self, client_id, *, cached_only=False):
        """Which files belong to a torrent that is not finished, so a listing never offers
        one to play.

        `resolve` asks for this per item, and a page resolves every row it shows, so one
        request asked a hundred times or more. It was kept against the identity of the
        Torrent Client's observed list, which a refresh replaces every fifteen seconds: after
        each one the next row walked all of the client's torrents again, 30 ms at 11,766 of
        them, three seconds across a page. A listing therefore builds it once and hands it
        to every row it resolves (`incomplete`), rather than this being kept for a while: a
        window here would offer a file that has just started downloading as playable.
        """
        target = self.agent.for_client(client_id)
        observed = target.observed
        settings = target.setup.settings
        roots = tuple(Path(folder.path.absolute()) for folder in settings.library_folders)
        mappings = tuple((m.local, m.qbit) for m in settings.path_mappings)
        scope = (roots, mappings)
        cached = self.observations.get(client_id)
        if cached is not None and cached[0] is observed and cached[1] == scope:
            return cached[2]
        from torrentlinker.paths import PathMapper

        mapper = PathMapper(settings.path_mappings)
        paths = set()
        known = self.unfinished_files.get(client_id, {})
        kept: dict[str, dict[str, int]] = {}
        for torrent in observed:
            if torrent.progress >= 1 and "checking" not in torrent.state.lower():
                continue
            save_path = Path(mapper.to_local(str(torrent.save_path))).absolute()
            if not any(
                root.is_relative_to(save_path) or save_path.is_relative_to(root) for root in roots
            ):
                continue
            # The refresh every fifteen seconds lists torrents without their files; an unfinished
            # one's list is asked once and kept while it downloads, so its save folder (often a
            # whole Library Folder) is not taken for it.
            files = torrent.files or known.get(torrent.hash)
            if not files and not cached_only:
                files = self._torrent_files(target, torrent)
            if files:
                kept[torrent.hash] = files
                paths.update((save_path / p).absolute() for p in files)
            else:
                # An incomplete torrent without its file list cannot establish safe children.
                paths.add(save_path.absolute())
        if not cached_only:
            self.unfinished_files[client_id] = kept
            self.observations[client_id] = (observed, scope, paths)
        return paths

    @staticmethod
    def _torrent_files(target, torrent) -> dict[str, int]:
        try:
            return target.setup.client().files(torrent.hash)
        except Exception:
            return {}

    def follow(self, old: Path, new: Path) -> int:
        """The app moved or renamed `old` to `new` (a file or a folder): Médias follows it
        without reading the disk again. Each item at or under `old` keeps its facts, its
        progress and its playlists under its new path; a path its facts hold (a subtitle
        renamed beside its video) follows too. A video Médias did not know yet that landed in
        a Library Folder is read alone. Returns the items followed or added."""
        old, new = Path(old), Path(new)
        escaped = json.dumps(str(old))[1:-1]
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM media_items WHERE path=? OR substr(path, 1, ?)=? OR instr(body, ?)",
                (str(old), len(str(old)) + 1, str(old) + "/", escaped),
            ).fetchall()
        series_changes: dict[str, set[str]] = {}
        followed = 0
        for row in rows:
            body = _rebased(json.loads(row["body"]), old, new)
            here = Path(row["path"])
            if here == old or here.is_relative_to(old):
                there = new if here == old else new / here.relative_to(old)
                folder = self._library_folder(row["client"], there)
                with self.lock, self.db:
                    self.db.execute(
                        "DELETE FROM media_items WHERE client=? AND id=?",
                        (row["client"], row["id"]),
                    )
                    if folder is None:  # it left the libraries
                        continue
                    new_id = identity(str(there))
                    if body.get("content_id") == identity(str(here)):
                        body["content_id"] = new_id
                    self._follow_episode(body, there)
                    if body.get("series"):
                        series_changes.setdefault(row["client"], set()).add(body["series"])
                    self._fill_indexed_library_facts(body, there, row["size"])
                    self.db.execute(
                        "INSERT OR REPLACE INTO media_items VALUES (?,?,?,?,?,?,?,?)",
                        (new_id, row["client"], str(there), folder, row["size"],
                         row["modified"], row["added"], json.dumps(body)),
                    )  # fmt: skip
                    self._carry(row["client"], row["id"], new_id)
                followed += 1
            else:
                with self.lock, self.db:
                    self.db.execute(
                        "UPDATE media_items SET body=? WHERE client=? AND id=?",
                        (json.dumps(body), row["client"], row["id"]),
                    )
        if not any(Path(r["path"]) == old or Path(r["path"]).is_relative_to(old) for r in rows):
            followed += self._read_new(new)
        for client, titles in series_changes.items():
            self._resolve_series_folders(client, titles)
        if followed:
            with self.lock, self.db:
                self.db.execute(
                    "INSERT OR REPLACE INTO media_options VALUES (?,?)",
                    ("registered-media-move-generation", str(time.time_ns())),
                )
        return followed

    def settled(self) -> None:
        """Médias is not reading its folders: its library can pass to another client."""
        if self.scanning:
            raise ValueError("Wait for the media refresh to end before changing clients.")

    def hand_over(self, old: str, new: str) -> None:
        """Médias shows the default client's library. When another client becomes the default,
        the library passes to it with its progress, playlists, ratings and favourites; one that
        has a library of its own keeps it."""
        with self.lock, self.db:
            if self.db.execute(
                "SELECT 1 FROM media_items WHERE client=? LIMIT 1", (new,)
            ).fetchone():
                return
            tables = self.db.execute("SELECT name FROM sqlite_master WHERE type='table'")
            for (table,) in tables.fetchall():
                columns = {row[1] for row in self.db.execute(f"PRAGMA table_info({table})")}
                if "client" in columns:
                    self.db.execute(
                        f"UPDATE OR IGNORE {table} SET client=? WHERE client=?", (new, old)
                    )
            self._rows.clear()
        self.forget_setups()

    def _library_folder(self, client_id: str, path: Path) -> str | None:
        for folder in self.setup(client_id).settings.library_folders:
            base = folder.path.absolute()
            if path.absolute().is_relative_to(base):
                return str(base)
        return None

    def _carry(self, client_id: str, old_id: str, new_id: str) -> None:
        """Progress and playlists of an item follow it to its new id (lock held)."""
        if old_id == new_id:
            return
        self.db.execute(
            "UPDATE OR REPLACE media_progress SET item=? WHERE client=? AND item=?",
            (new_id, client_id, old_id),
        )
        self._music_follows(client_id, old_id, new_id)
        for row in self.db.execute(
            "SELECT id, items FROM media_playlists WHERE client=?", (client_id,)
        ).fetchall():
            items = json.loads(row["items"])
            if old_id in items:
                swapped = list(dict.fromkeys(new_id if i == old_id else i for i in items))
                self.db.execute(
                    "UPDATE media_playlists SET items=? WHERE id=?",
                    (json.dumps(swapped), row["id"]),
                )

    def _follow_episode(self, body, path):
        """Refresh filename-derived identity when Ranger files a video under a season."""
        if body.get("kind") != "video" or not (named := series_folder(path)):
            return
        if path.parent.name == "Ordre absolu" and (number := anime_episode(path)):
            body.update(series=named, series_from_folder=True, season=None, episode=number[0])
            return
        if body.get("series_folder_alias") == named:
            named = body["series"]
        if body.get("series"):
            if (
                body.get("identity_source") == "filename"
                and body["series"] != named
                and self._plain(body["series"]) != self._plain(named)
                and body.get("original_title")
                and self._plain(body["original_title"]) != self._plain(named)
                and re.match(r"^\d{1,2}\.\d{2,3}\s+[-–]", Path(body.get("release") or "").stem)
            ):
                # The old scanner used the dotted season number or episode title as a
                # catalogue key. Only discard facts copied from that catalogue row.
                with self.lock:
                    facts = self.db.execute(
                        "SELECT overview,poster FROM series_c411 WHERE original_title=? "
                        "AND overview=? AND poster=? LIMIT 1",
                        (
                            body["original_title"],
                            body.get("description"),
                            body.get("remote_artwork"),
                        ),
                    ).fetchone()
                if facts:
                    for key in ("description", "remote_artwork", "genre", "original_title"):
                        body.pop(key, None)
                    if not body.get("embedded_artwork"):
                        body.pop("artwork", None)
            body["series"], body["series_from_folder"] = named, True
        numbers = numbered_episodes(path)
        if not numbers or body.get("identity_source") != "filename":
            return
        season, episodes = numbers
        was_episode = bool(body.get("series"))
        body.update(series=named, series_from_folder=True, season=season, episode=episodes[0])
        if len(episodes) > 1:
            body["episode_numbers"] = episodes
        else:
            body.pop("episode_numbers", None)
        if not was_episode:
            body["title"] = named
            # A bare number followed by the episode title is common in season packs.
            old = re.fullmatch(r"(\d{1,3})\s*[-–]\s*(.+)", Path(body.get("release") or "").stem)
            if old and int(old[1]) == body["episode"] and not body.get("episode_title"):
                body["episode_title"] = old[2]

    def _restore_indexed_library_facts(self):
        """Apply the move-time lookup once to videos already present before this update."""
        key = "migration-library-index-facts-v7"
        with self.lock, self.db:
            if not self.db.execute(
                "INSERT OR IGNORE INTO media_options VALUES (?, 'true')", (key,)
            ).rowcount:
                return
            rows = self.db.execute(
                "SELECT client, id, path, size, body FROM media_items WHERE c_kind='video'"
            ).fetchall()
            for row in rows:
                body = json.loads(row["body"])
                before = body.copy()
                self._follow_episode(body, Path(row["path"]))
                self._fill_indexed_library_facts(body, Path(row["path"]), row["size"])
                if body != before:
                    self.db.execute(
                        "UPDATE media_items SET body=? WHERE client=? AND id=?",
                        (json.dumps(body), row["client"], row["id"]),
                    )

    def _restore_collection_films(self):
        """Repair older folder moves whose filename-derived title still names a release month."""
        key = "migration-dated-collection-films-v1"
        with self.lock, self.db:
            if not self.db.execute(
                "INSERT OR IGNORE INTO media_options VALUES (?, 'true')", (key,)
            ).rowcount:
                return
            rows = self.db.execute(
                "SELECT client,id,path,size,body FROM media_items WHERE c_kind='video' "
                "AND coalesce(c_series,'')='' "
                "AND json_extract(body,'$.identity_source')='filename' "
                "AND json_extract(body,'$.release') GLOB '[12][0-9][0-9][0-9]*'"
            ).fetchall()
            from torrentlinker.ranger_collections import filed_identity

            for row in rows:
                body = json.loads(row["body"])
                path = Path(row["path"])
                if filed_identity(path, body["release"]):
                    self._fill_indexed_library_facts(body, path, row["size"])
                    self.db.execute(
                        "UPDATE media_items SET body=? WHERE client=? AND id=?",
                        (json.dumps(body), row["client"], row["id"]),
                    )

    def _restore_numbered_films(self):
        key = "migration-library-numbered-film-parts-v1"
        with self.lock, self.db:
            if not self.db.execute(
                "INSERT OR IGNORE INTO media_options VALUES (?, 'true')", (key,)
            ).rowcount:
                return
            rows = self.db.execute(
                "SELECT client,id,body FROM media_items WHERE c_kind='video' "
                "AND coalesce(c_series,'')='' AND json_extract(body,'$.release') LIKE '%part%' "
                "AND json_extract(body,'$.identity_source') IN ('filename','film index')"
            ).fetchall()
            for row in rows:
                body = json.loads(row["body"])
                title = split_film_title(body.get("release") or "")
                if title:
                    before = body.copy()
                    self._match_film_part(body, title)
                    if before != body:
                        self.db.execute(
                            "UPDATE media_items SET body=? WHERE client=? AND id=?",
                            (json.dumps(body), row["client"], row["id"]),
                        )

    def _group_numbered_packs(self, client):
        """Use original release names retained by the index, including after a Ranger move."""
        with self.lock, self.db:
            rows = self.db.execute(
                "SELECT id,path,json_extract(body,'$.release') AS release FROM media_items"
                " WHERE client=? AND c_kind='video'",
                (client,),
            ).fetchall()
            groups = {}
            for row in rows:
                path = Path(row["path"])
                groups.setdefault(path.parent, []).append(
                    (row, path.with_name(Path(row["release"] or path.name).name or path.name))
                )
            for folder, entries in groups.items():
                numbers = numbered_anime_pack([original for _, original in entries])
                if not numbers:
                    continue
                for row, original in entries:
                    body = json.loads(
                        self.db.execute(
                            "SELECT body FROM media_items WHERE client=? AND id=?",
                            (client, row["id"]),
                        ).fetchone()[0]
                    )
                    if body.get("series") or body.get("identity_source") != "filename":
                        continue
                    season, episode, title = numbers[original]
                    body.update(
                        series=folder.name,
                        title=folder.name,
                        season=season,
                        episode=episode,
                        episode_title=title,
                        series_source="pack",
                        anime=True,
                        oav=season == 0,
                    )
                    self._fill_indexed_library_facts(body, Path(row["path"]))
                    self.db.execute(
                        "UPDATE media_items SET body=? WHERE client=? AND id=?",
                        (json.dumps(body), client, row["id"]),
                    )

    def _restore_catalogue_aliases(self):
        key = "migration-catalogue-aliases-v2"
        with self.lock, self.db:
            if self.db.execute("SELECT 1 FROM media_options WHERE key=?", (key,)).fetchone():
                return
            for (client,) in self.db.execute("SELECT DISTINCT client FROM media_items"):
                self._resolve_series_folders(client)
            films = self.db.execute(
                "SELECT client,id,body FROM media_items WHERE c_kind='video'"
                " AND coalesce(c_series,'')='' AND c_year!=''"
            ).fetchall()
            for row in films:
                body = json.loads(row["body"])
                if body.get("remote_artwork") or body.get("artwork"):
                    continue
                facts = self._film_alias_facts(body.get("title"), body["year"])
                if facts and self._library_fill(body, facts):
                    self.db.execute(
                        "UPDATE media_items SET body=? WHERE client=? AND id=?",
                        (json.dumps(body), row["client"], row["id"]),
                    )
            self.db.execute("INSERT OR IGNORE INTO media_options VALUES (?, 'true')", (key,))

    def _resolve_series_folders(self, client, titles=None):
        """Use all indexed episodes in each physical folder after a scan or move is committed."""
        if titles is not None and not titles:
            return
        condition = "client=? AND c_kind='video' AND c_series!=''"
        values = [client]
        if titles is not None:
            condition += " AND c_series IN (" + ",".join("?" for _ in titles) + ")"
            values.extend(titles)
        with self.lock, self.db:
            groups = {}
            for row in self.db.execute(
                f"SELECT id,path,size,body FROM media_items WHERE {condition}", values
            ):
                path = Path(row["path"])
                name = series_folder(path)
                if name:
                    groups.setdefault((path.parent.parent, name), []).append(row)
            folder_counts = {}
            for folder, name in groups:
                key = (folder.parent, name_key(name))
                folder_counts[key] = folder_counts.get(key, 0) + 1
            for (folder, name), rows in groups.items():
                missing = []
                pack_size = 0
                complete = True
                dated = re.search(r" \((\d{4})\)(?:\s*\[[^]]+\])*\s*$", folder.name)
                display_year = (
                    dated[1] if dated and folder_counts[folder.parent, name_key(name)] > 1 else ""
                )
                for row in rows:
                    body = json.loads(row["body"])
                    if (
                        not body.get("registered_series_year")
                        and body.get("series_display_year", "") != display_year
                    ):
                        if display_year:
                            body["series_display_year"] = display_year
                        else:
                            body.pop("series_display_year", None)
                        self.db.execute(
                            "UPDATE media_items SET body=? WHERE client=? AND id=?",
                            (json.dumps(body), client, row["id"]),
                        )
                    pack_size += row["size"]
                    if body.get("incomplete") or body.get("missing"):
                        complete = False
                    if not (
                        body.get("description")
                        and body.get("genre")
                        and (body.get("remote_artwork") or body.get("artwork"))
                    ):
                        missing.append((row["id"], body))
                if not missing:
                    continue
                generation = self.series_revision()
                if getattr(self, "_alias_generation", None) != generation:
                    self._library_aliases = SeriesAliases(self.db)
                    self._alias_generation = generation
                year = re.search(r"\((\d{4})\)(?:\s*\[[^]]+\])*\s*$", folder.name)
                edition_year = year[1] if year else ""
                if not edition_year and complete and len(self._series_years(name)) > 1:
                    # The Media index counts videos only. Registered pack totals include
                    # the season notes/subtitles that travelled with them.
                    total = self._series_pack_size(folder, rows)
                    if total:
                        try:
                            store = self.setup(client).store
                        except (KeyError, ValueError):
                            store = None  # an old index can outlive its client profile
                        edition_year = self._registered_pack_year(store, name, total)
                facts = self._library_aliases.match(
                    self.db, name, edition_year, pack_size if complete else 0
                )
                if facts is None:
                    continue
                for identifier, body in missing:
                    if self._library_fill(body, {**dict(facts), "title": ""}):
                        if name_key(name) != library_name(name):
                            body["series_folder_alias"], body["series"] = name, facts["title"]
                        self.db.execute(
                            "UPDATE media_items SET body=? WHERE client=? AND id=?",
                            (json.dumps(body), client, identifier),
                        )

    @staticmethod
    def _series_pack_size(folder, rows):
        """Only use a whole-folder size when every video matches the indexed inventory."""
        from torrentlinker.organisation import SIDECARS

        videos = {Path(r["path"]): r["size"] for r in rows}
        if not videos or folder.is_symlink():
            return 0
        total = 0
        try:
            for path in folder.rglob("*"):
                if path.is_symlink():
                    return 0
                if path.is_dir():
                    continue
                size = path.stat().st_size
                if path in videos:
                    if size != videos.pop(path):
                        return 0
                elif path.suffix.lower() not in SIDECARS | {".nfo", ".sfv"}:
                    return 0
                total += size
        except OSError:
            return 0
        return 0 if videos else total

    def _fill_indexed_library_facts(self, body, path=None, size=0):
        """Fill gaps from the local tracker index as soon as a video enters the library."""
        from torrentlinker.media_tracker import film_key
        from torrentlinker.ranger_collections import filed_identity

        filed_film = (
            path
            and body.get("kind") == "video"
            and not body.get("series")
            and body.get("identity_source") == "filename"
            and filed_identity(Path(path), body.get("release") or "")
        )
        if filed_film:
            body["title"], body["year"] = filed_film

        if (
            body.get("kind") == "video"
            and not body.get("series")
            and body.get("identity_source") in {"filename", "film index"}
            and (release_title := split_film_title(Path(body.get("release") or "").name))
        ):
            self._match_film_part(body, release_title)
        if body.get("kind") != "video" or (
            body.get("description")
            and body.get("genre")
            and (body.get("remote_artwork") or body.get("artwork"))
        ):
            return
        series = body.get("series")
        title = series or body.get("title")
        if not title:
            return
        if not series:
            year = body.get("year")
            if year:
                release = str(body.get("release") or "")
                if body.get("identity_source") == "filename" and VOLUME.search(release):
                    guessed = guessit(release, {"type": "movie"})
                    if guessed.get("volume") and str(guessed.get("year")) == str(year):
                        if self._plain(title) == self._plain(guessed.get("title")):
                            title = body["title"] = volume_title(guessed, release)
                base, separator, suffix = title.rpartition(" – ")
                if (
                    separator
                    and release
                    and body.get("identity_source") == "filename"
                    and RELEASE_AUDIO_SUFFIX.fullmatch(suffix)
                ):
                    guessed = guessit(release, {"type": "movie"})
                    if str(guessed.get("year")) == str(year) and self._plain(base) == self._plain(
                        film_title(guessed, Path(release))
                    ):
                        title = body["title"] = base
                keys = [film_key(title, year)]
                if match := VOLUME.search(title):
                    alias = "Volume" if match[1].lower() == "vol" else "Vol"
                    keys.append(
                        film_key(title[: match.start(1)] + alias + title[match.end(1) :], year)
                    )
                facts = self._film_facts(keys) or self._film_alias_facts(title, str(year))
                if facts:
                    self._library_fill(body, {**facts, "title": ""} if filed_film else facts)
            elif size and body.get("identity_source") == "filename":
                facts = self._undated_film_facts(title, size)
                if facts:
                    self._library_fill(body, facts)
                    body["year"] = str(facts["year"])
            return
        # An episode's release year need not be the series premiere year. Look up all
        # indexed years for the exact series name and leave remakes to release matching.
        prefix = film_key(title, "")[:-3]
        with self.lock:
            rows = self.db.execute(
                "SELECT original_title, title, year, overview, genres, poster FROM series_c411"
                " WHERE tkey >= ? AND tkey < ? ORDER BY fetched DESC",
                (prefix, prefix + "\uffff"),
            ).fetchall()
        year_match = None
        if path and series_folder(path) == title:
            year_match = re.search(r"\((\d{4})\)(?:\s*\[[^]]+\])*\s*$", path.parent.parent.name)
            if year_match:
                rows = [r for r in rows if r["year"] == year_match[1]]
        if not re.search(r"[^\W\d_]", title) or self._plain(title) in {"les", "the", "le", "la"}:
            rows = [
                r
                for r in rows
                if name_key(title) in {name_key(r["title"]), name_key(r["original_title"])}
            ]
        if not rows and year_match:
            # Release folders and the French index can use different language variants
            # of the animated-series suffix. Require the complete title and premiere year.
            name = self._plain(title)
            for suffix, translated in (
                (" the animated series", " la serie animee"),
                (" la serie animee", " the animated series"),
            ):
                if name.endswith(suffix):
                    year = year_match[1]
                    alias = name.removesuffix(suffix) + translated
                    with self.lock:
                        rows = self.db.execute(
                            "SELECT original_title, title, year, overview, genres, poster"
                            " FROM series_c411 WHERE tkey=? AND year=?",
                            (film_key(alias, year), year),
                        ).fetchall()
                    rows = [
                        r
                        for r in rows
                        if alias in (self._plain(r["title"]), self._plain(r["original_title"]))
                    ]
                    break
        if not rows and body.get("series_from_folder"):
            # Some release folders concatenate two language titles. Accept only if both
            # complete aliases independently identify the same series and premiere year.
            words = self._plain(title).split()
            for split in range(1, min(len(words), 24)):
                keys = [
                    film_key(" ".join(part), "")[:-3] for part in (words[:split], words[split:])
                ]
                with self.lock:
                    matches = [
                        self.db.execute(
                            "SELECT original_title, title, year, overview, genres, poster"
                            " FROM series_c411"
                            " WHERE tkey >= ? AND tkey < ? ORDER BY fetched DESC",
                            (key, key + "\uffff"),
                        ).fetchall()
                        for key in keys
                    ]
                if all(matches):
                    joined = matches[0] + matches[1]
                    if len({(r["title"], r["year"]) for r in joined}) == 1 and (
                        not year_match or joined[0]["year"] == year_match[1]
                    ):
                        rows = joined
                        body["series_folder_alias"] = title
                        body["series"] = rows[0]["title"]
                        break
        identities = {(self._plain(r["original_title"] or r["title"]), r["year"]) for r in rows}
        if len(identities) != 1:
            return
        for row in rows:
            if row["overview"] or row["poster"]:
                # Preserve the episode title and the series folder's display name.
                self._library_fill(body, {**dict(row), "title": ""})
                break

    def _match_film_part(self, body, release_title):
        """A release's explicit part beats a conflicting release year or cached film."""
        original = body.get("original_title") or body.get("title") or ""
        part = FILM_PART.search(original)
        wanted = FILM_PART.search(release_title)
        if not wanted:
            return
        exact = release_title
        if part:
            if self._plain(original[: part.start()]) != self._plain(
                release_title[: wanted.start()]
            ):
                return
            exact = original[: part.start(1)] + wanted[1] + original[part.end(1) :]
            if part[1] == wanted[1] and body.get("description"):
                return
        from torrentlinker.media_tracker import film_key

        prefix = film_key(release_title, "")[:-3]
        with self.lock:
            rows = [
                r
                for r in self.db.execute(
                    "SELECT * FROM film_c411 WHERE tkey >= ? AND tkey < ?",
                    (prefix, prefix + "\uffff"),
                )
                if name_key(release_title) in {name_key(r["title"]), name_key(r["original_title"])}
            ] + [
                r
                for table in ("film_c411", "film_meta")
                for r in self.db.execute(
                    f"SELECT * FROM {table} WHERE original_title=? COLLATE NOCASE "
                    "OR title=? COLLATE NOCASE",
                    (exact, exact),
                )
            ]
        conflicts = part and part[1] != wanted[1]
        if conflicts and body.get("identity_source") == "film index":
            for field in ("description", "genre", "original_title", "remote_artwork", "tmdb_id"):
                body.pop(field, None)
            if not body.get("embedded_artwork"):
                body.pop("artwork", None)
            body.update(title=release_title, identity_source="filename")
        if len({(self._plain(r["original_title"] or r["title"]), r["year"]) for r in rows}) == 1:
            facts = dict(max(rows, key=lambda r: (bool(r["overview"]), bool(r["poster"]))))
            body.update(title=facts["title"], year=facts["year"])
            self._library_fill(body, facts)

    def _read_new(self, new: Path) -> int:
        """Read the videos at `new` alone, for each client whose Library Folders hold it."""
        with self.lock:
            clients = [r[0] for r in self.db.execute("SELECT DISTINCT client FROM media_items")]
        files = [new] if new.is_file() else sorted(p for p in new.rglob("*") if p.is_file())
        added = 0
        for client_id in clients:
            folder = self._library_folder(client_id, new)
            if folder is None:
                continue
            titles = set()
            videos = []
            for path in files:
                extension = path.suffix.lower()
                if extension not in VIDEO | AUDIO or path.is_symlink():
                    continue
                stat = path.stat()
                body = self.inspect(path, extension, client_id, folder)
                self._fill_indexed_library_facts(body, path, stat.st_size)
                body["missing"], body["incomplete"] = False, False
                with self.lock, self.db:
                    self.db.execute(
                        "INSERT OR REPLACE INTO media_items VALUES (?,?,?,?,?,?,?,?)",
                        (identity(str(path)), client_id, str(path), folder, stat.st_size,
                         stat.st_mtime_ns, time.time(), json.dumps(body)),
                    )  # fmt: skip
                if body.get("series"):
                    titles.add(body["series"])
                if body.get("kind") == "video":
                    videos.append(identity(str(path)))
                added += 1
            self._resolve_series_folders(client_id, titles)
            if videos and self.arrived is not None:
                self.arrived(client_id, videos)  # a Ranger arrival: subtitles may be searched
        return added

    def scan(self, client_id, stop, progress):
        setup = self.setup(client_id)
        with self.lock:
            if client_id in self.scanning:
                raise ValueError("A media refresh is already running for this client.")
            self.scanning.add(client_id)
        try:
            before, saves = self.revision(client_id), self.tracker_saves()
            result = self._scan(client_id, setup, stop, progress)
            if not result.get("cancelled"):
                # Lets an automatic refresh reload the screen only when something changed,
                # in the library or in the tracker's suggestions.
                result["changed"] = (
                    self.revision(client_id) != before or self.tracker_saves() != saves
                )
                self._announce_recent(client_id)
            return result
        finally:
            with self.lock:
                self.scanning.discard(client_id)

    def _announce_recent(self, client_id) -> None:
        """Tell the subtitle search of the videos added in the last two days (a download that
        completed since the last refresh)."""
        if self.arrived is None:
            return
        with self.lock:
            rows = self.db.execute(
                "SELECT id FROM media_items WHERE client=? AND added>? AND "
                "json_extract(body,'$.kind')='video'",
                (client_id, time.time() - 2 * 86400),
            ).fetchall()
        if rows:
            self.arrived(client_id, [r["id"] for r in rows])

    def revision(self, client_id) -> str:
        """Changes whenever an item of the library, or what is known of it, changes."""
        digest = hashlib.sha256()
        with self.lock:
            for row in self.db.execute(
                "SELECT id, size, modified, body FROM media_items WHERE client=? ORDER BY id",
                (client_id,),
            ):
                digest.update(json.dumps(tuple(row)).encode())
        return digest.hexdigest()

    def cached_metadata(self, client_id, observed):
        """Reuse saved verified release facts only for an exact local torrent file."""
        from torrentlinker.paths import PathMapper
        from torrentlinker.torrent_meta import read_torrent

        access = self.agent.access
        with access.lock:
            cached = access.db.execute(
                "SELECT i.body FROM selection_presentation_items i JOIN "
                "selection_presentations p ON p.id=i.presentation WHERE p.client=? "
                "ORDER BY i.rowid DESC LIMIT 50000",
                (client_id,),
            ).fetchall()
        by_hash = {}
        for saved in cached:
            item = json.loads(saved[0])
            if item.get("metadata_status") != "verified":
                continue
            for source in item.get("provenance", []):
                if source.get("release_hash"):
                    by_hash.setdefault(source["release_hash"].lower(), item)
        setup = self.setup(client_id)
        mapper = PathMapper(setup.settings.path_mappings)
        result = {}
        for torrent in observed:
            item = by_hash.get(torrent.hash.lower())
            if not item:
                continue
            files = torrent.files
            if not files:
                try:
                    data = setup.store.cached_torrent(torrent.hash)
                    files = read_torrent(data).files if data else {}
                except Exception:
                    continue
            videos = [name for name in files if Path(name).suffix.lower() in VIDEO]
            if len(videos) != 1 or item.get("kind") != "movie":
                continue
            path = Path(mapper.to_local(str(torrent.save_path))) / videos[0]
            result[str(path.absolute())] = (files[videos[0]], item)
        return result

    def _scan(self, client_id, setup, stop, progress):
        found, errors = [], []
        incomplete: set[Path] = set()
        target = self.agent.for_client(client_id)
        observed = target.observed
        if setup.configured:
            try:
                client = setup.client()
                observed = client.torrents(with_files=False)
                hydrated = []
                for torrent in observed:
                    if stop.is_set():
                        return {"cancelled": True}
                    if torrent.progress < 1 or "checking" in torrent.state.lower():
                        try:
                            torrent = client.torrent(torrent.hash) or torrent
                        except Exception:
                            pass
                    hydrated.append(torrent)
                target.observed = hydrated
            except Exception:
                # Ordinary local files remain usable without a Torrent Client.
                errors.append(
                    {"message": "Torrent Client unavailable; using last known download state."}
                )
        incomplete = self.incomplete_paths(client_id)
        hidden = [p.absolute() for p in self.hidden_paths(client_id)]
        enrichment = self.cached_metadata(client_id, target.observed)
        successful = []
        for folder in setup.settings.library_folders:
            if stop.is_set():
                return {"cancelled": True}
            base = str(folder.path.absolute())
            folder_rows = []
            try:
                self.checked_path(client_id, base, base)

                def failed(error):
                    raise error

                for directory, dirs, files in os.walk(base, followlinks=False, onerror=failed):
                    if stop.is_set():
                        return {"cancelled": True}
                    dirs[:] = [d for d in dirs if not (Path(directory) / d).is_symlink()]
                    sidecars = []
                    for name in files:
                        entry = Path(directory) / name
                        if entry.suffix.lower() in {".nfo", ".srt", ".vtt", ".jpg", ".png"}:
                            info = entry.lstat()
                            sidecars.append((name, info.st_size, info.st_mtime_ns))
                    sidecar_signature = identity(json.dumps(sorted(sidecars)))
                    for name in sorted(files):
                        if stop.is_set():
                            return {"cancelled": True}
                        path = Path(directory) / name
                        extension = path.suffix.lower()
                        partial_name = extension == ".!qb"
                        if partial_name:
                            extension = Path(path.stem).suffix.lower()
                        if extension not in VIDEO | AUDIO or path.is_symlink():
                            continue
                        if hidden and any(path.absolute().is_relative_to(h) for h in hidden):
                            continue
                        self.checked_path(client_id, str(path), base)
                        stat = path.stat()
                        identifier = identity(str(path))
                        with self.lock:
                            previous = self.db.execute(
                                "SELECT * FROM media_items WHERE client=? AND id=?",
                                (client_id, identifier),
                            ).fetchone()
                        if (
                            previous
                            and previous["size"] == stat.st_size
                            and (previous["modified"] == stat.st_mtime_ns)
                            and json.loads(previous["body"]).get("sidecar_signature")
                            == sidecar_signature
                        ):
                            body = json.loads(previous["body"])
                            if (
                                body.get("kind") == "video"
                                and bool(body.get("series")) != is_episode(path)
                                and body.get("series_source") not in {"tags", "pack"}
                            ):
                                # Classified as a series by the older filename rule: read again.
                                body = self.inspect(path, extension, client_id, base)
                            elif body.get("kind") == "video" and "certification" not in body:
                                # Read before Age Ratings: only the NFO's rating is new.
                                body.update(self.nfo_age_rating(client_id, path, base))
                            named = series_folder(path)
                            if (
                                body.get("series")
                                and named
                                and named not in (body["series"], body.get("series_folder_alias"))
                            ):
                                # One series per folder, whatever each season's release says.
                                body["series"], body["series_from_folder"] = named, True
                            if (
                                body.get("kind") == "video"
                                and not body.get("series")
                                and body.get("identity_source") == "filename"
                                and path.name.startswith("[")
                            ):
                                # Titled before a bracket opening a title was kept ("[REC]⁴").
                                guessed = guessit(path.name, {"type": "movie"})
                                body["title"] = film_title(guessed, path)
                        else:
                            body = self.inspect(path, extension, client_id, base)
                        known = enrichment.get(str(path))
                        if known and known[0] == stat.st_size:
                            source = known[1]
                            canonical = source.get("content_identity") or {}
                            if canonical.get("provider") in {"tmdb", "imdb"} and canonical.get(
                                "id"
                            ):
                                body["content_id"] = identity(
                                    canonical["provider"] + ":movie:" + str(canonical["id"])
                                )
                                body["identity_source"] = "verified cached release metadata"
                                body["title"] = source.get("content_title") or body["title"]
                                body["description"] = (
                                    source.get("description") or body["description"]
                                )
                                body["remote_artwork"] = source.get("image_url") or ""
                                facts = source.get("facts") or {}
                                body["year"] = str(facts.get("releaseDate") or body["year"])[:4]
                        self._fill_indexed_library_facts(body, path, stat.st_size)
                        body["sidecar_signature"] = sidecar_signature
                        body["incomplete"] = partial_name or _unfinished_path(path, incomplete)
                        body["missing"] = False
                        added = previous["added"] if previous else time.time()
                        folder_rows.append(
                            (
                                identifier,
                                client_id,
                                str(path),
                                base,
                                stat.st_size,
                                stat.st_mtime_ns,
                                added,
                                json.dumps(body),
                            )
                        )
                        if len(folder_rows) % 20 == 0:
                            progress({"items": len(found) + len(folder_rows)})
                successful.append(base)
                found.extend(folder_rows)
            except (ValueError, OSError):
                errors.append(
                    {"message": "A Library Folder is unavailable or contains unsafe paths."}
                )
            progress({"items": len(found)})
        if stop.is_set():
            return {"cancelled": True}
        registered = [str(f.path.absolute()) for f in setup.settings.library_folders]
        with self.lock, self.db:
            # What the index held before: a file Fichiers moved or renamed comes back under a
            # new id, and its watch state follows it (ADR-0029).
            before = {
                r["id"]: r["size"]
                for r in self.db.execute(
                    "SELECT id, size FROM media_items WHERE client=?", (client_id,)
                )
            }
            # Replace only successfully scanned folders. Missing folders retain their cards; a
            # folder no longer registered (replaced after Ranger emptied it) loses them.
            for folder in successful:
                self.db.execute(
                    "DELETE FROM media_items WHERE client=? AND folder=?",
                    (client_id, folder),
                )
            marks = ",".join("?" * len(registered)) or "''"
            self.db.execute(
                f"DELETE FROM media_items WHERE client=? AND folder NOT IN ({marks})",
                (client_id, *registered),
            )
            self.db.executemany(
                "INSERT OR REPLACE INTO media_items VALUES (?,?,?,?,?,?,?,?)", found
            )
            self._progress_follows(client_id, before)
            self.db.execute(
                "INSERT OR REPLACE INTO media_options VALUES (?,?)",
                ("errors:" + client_id, json.dumps(errors)),
            )
        self._group_numbered_packs(client_id)
        details = self.enrich(client_id, setup, stop, progress, target.observed)
        if stop.is_set():
            return {"cancelled": True}
        self.apply_age_ratings(client_id, setup, stop)
        if details not in {"limit", "rejected"}:
            self.tracker_refresh(client_id, setup, stop)
            self.films_refresh(client_id, setup, stop)
            self.series_refresh(client_id, setup, stop)
            self.series_followed(client_id)
        self.library_facts(client_id)
        self._resolve_series_folders(client_id)
        from torrentlinker.library_registration import reconcile

        reconcile(self, client_id, setup, target.observed, stop)
        self.prefetch_posters(client_id, stop, progress)
        if stop.is_set():
            return {"cancelled": True}
        if details in {"limit", "unavailable", "rejected"}:
            # The library is complete; the remaining descriptions come with a later refresh.
            note = {
                "message": "c411 is not answering for now; the remaining film details "
                "will be fetched on the next refresh."
            }
            with self.lock, self.db:
                self.db.execute(
                    "INSERT OR REPLACE INTO media_options VALUES (?,?)",
                    ("errors:" + client_id, json.dumps([*errors, note])),
                )
        return {
            "count": len(found),
            "errors": errors,
            "partial": bool(errors),
            "film_details": details,
        }

    def _release_hashes(self, setup, observed):
        """Local path of each video in the client's torrents, with the torrent's hash.

        A torrent holding several videos is kept only for series episodes, since a film
        collection's release description fits none of its films alone.
        """
        from torrentlinker.paths import PathMapper
        from torrentlinker.torrent_meta import read_torrent

        mapper = PathMapper(setup.settings.path_mappings)
        result = {}
        for torrent in observed:
            files = torrent.files
            if not files:
                try:
                    data = setup.store.cached_torrent(torrent.hash)
                    files = read_torrent(data).files if data else {}
                except Exception:
                    continue
            videos = [name for name in files if Path(name).suffix.lower() in VIDEO]
            for name in videos:
                path = Path(mapper.to_local(str(torrent.save_path))) / name
                result[str(path.absolute())] = (
                    torrent.hash.lower(),
                    len(videos) == 1,
                    torrent.name,
                )
        return result

    @staticmethod
    def _plain(value):
        """A title compared without case, accents or punctuation."""
        import re
        import unicodedata

        value = unicodedata.normalize("NFKD", str(value)).encode("ascii", "ignore").decode()
        return re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()

    def _series_years(self, title):
        from torrentlinker.media_tracker import film_key

        prefix = film_key(title, "")[:-3]
        with self.lock:
            return {
                r[0]
                for r in self.db.execute(
                    "SELECT DISTINCT year FROM series_c411 WHERE tkey >= ? AND tkey < ? "
                    "AND year <> ''",
                    (prefix, prefix + "\uffff"),
                )
            }

    @staticmethod
    def _registered_pack_year(store, title, size):
        """Disambiguate a registered pack using same-size local listings with TV metadata."""
        if not size or not hasattr(store, "catalogue_sized"):
            return ""
        candidates = store.catalogue_sized(size, limit=51)
        if not candidates or len(candidates) > 50:
            return ""
        rows = store.catalogue_metadata([row.infohash for row in candidates])
        years = set()
        for row in rows.values():
            record = row.get("media") or {}
            if not record.get("title"):
                continue
            if record.get("kind") != "tv" or name_key(title) not in {
                name_key(record["title"]),
                name_key(record.get("originalTitle") or ""),
            }:
                return ""
            if re.fullmatch(r"\d{4}", str(record.get("year") or "")):
                years.add(str(record["year"]))
        return years.pop() if len(years) == 1 else ""

    def _catalogue_release(self, setup, title, year, series):
        """The best seeded Catalogue release whose name guesses to the same title and year."""
        import re

        wanted = self._plain(title)
        words = [w for w in re.findall(r"[A-Za-z0-9]+", wanted) if len(w) > 1][:6]
        for row in setup.store.catalogue_titled(words):
            guessed = guessit(row.title)
            if self._plain(volume_title(guessed, row.title)) != wanted:
                continue
            # A complete-series pack ("…INTEGRALE…") has no episode marker, so series accept
            # any release of that title; films still refuse episodes.
            if not series and guessed.get("type") == "episode":
                continue
            if year and str(guessed.get("year") or "") not in {"", year}:
                continue
            return row.infohash.lower()
        return ""

    @staticmethod
    def _catalogue_details(store, release):
        """Adapt the C411 facts already fetched for this release to the library detail format."""
        read = getattr(store, "catalogue_metadata", None)
        if read is None or getattr(store, "tracker", "c411") != "c411":
            return {}
        row = read([release]).get(release, {})
        media = row.get("media") or {}
        kind = media.get("kind")
        if (
            kind not in ("movie", "tv")
            or not media.get("title")
            or not (media.get("overview") or row.get("posterUrl"))
            or not (media.get("cast") or media.get("directors"))
        ):
            return {}
        details = {
            name: media[name]
            for name in (
                "title",
                "originalTitle",
                "year",
                "overview",
                "genres",
                "cast",
                "directors",
                "rating",
            )
            if name in media
        }
        details.update(type=kind, posterUrl=row.get("posterUrl", ""))
        if media.get("tmdbType") == kind and str(media.get("tmdbId", "")).isdigit():
            details["id"] = media["tmdbId"]
        return details

    def enrich(self, client_id, setup, stop, progress, observed=()):
        """Fill film and series facts from c411 release descriptions, in French.

        Never fails the scan: answers are cached per release, so titles left over when
        c411 asks to wait or is unreachable are described by a later refresh.
        """
        from torrentlinker.indexer import KeyRefused, RateLimited

        self._tell_anime_apart(client_id)
        try:
            indexer = setup.indexer()
        except Exception:
            return "off"
        if not indexer.is_c411:
            return "off"
        with self.lock:
            rows = self.db.execute(
                "SELECT id, path, body FROM media_items WHERE client=?", (client_id,)
            ).fetchall()
        downloads = self._release_hashes(setup, observed)
        sizes = {t.hash.lower(): getattr(t, "size", 0) or sum(t.files.values()) for t in observed}
        series_years = {}
        registration_years = {}
        wanted: dict[tuple[str, str, bool], list[tuple[str, dict, str]]] = {}
        with self.lock:
            films = {}
            for (saved,) in self.db.execute(
                "SELECT body FROM media_options WHERE key LIKE 'c411-details:%'"
            ):
                record = json.loads(saved)
                if str(record.get("type") or "").lower() == "movie" and record.get("posterUrl"):
                    films[record["posterUrl"]] = record
        for row in rows:
            body = json.loads(row["body"])
            film = films.get(body.get("remote_artwork") or "")
            if body.get("kind") == "video" and body.get("series") and film:
                # A series' episode wearing a film's poster and synopsis (written before a
                # film's record was refused for a series): they go.
                if self._strip_record(body, film):
                    with self.lock, self.db:
                        self.db.execute(
                            "UPDATE media_items SET body=? WHERE client=? AND id=?",
                            (json.dumps(body), client_id, row["id"]),
                        )
            if body.get("kind") == "video" and body.get("series") and body.get("release_details"):
                # Stamped before a film's record was refused for a series' episode: the cached
                # record says so, without asking c411 again.
                found = downloads.get(str(Path(row["path"]).absolute()))
                self._unstain(client_id, row["id"], body, found[2] if found else "")
            if body.get("kind") != "video" or body.get("release_details"):
                continue
            if body.get("description") and body.get("identity_source") not in {
                "filename",
                "film index",
            }:
                continue  # local or verified metadata already describes it
            series = bool(body.get("series"))
            title = (body["series"] if series else body["title"]).strip()
            known = downloads.get(str(Path(row["path"]).absolute()))
            exact = known[0] if known and (known[1] or series) else ""
            if title or exact:
                year = str(body.get("year") or "")
                if series:
                    path = Path(row["path"])
                    date = (
                        re.search(r" \((\d{4})\)$", path.parent.parent.name)
                        if series_folder(path)
                        else None
                    )
                    year = date[1] if date else ""
                    if not year:
                        if title not in series_years:
                            series_years[title] = self._series_years(title)
                        if len(series_years[title]) > 1 and exact:
                            key = (exact, title)
                            if key not in registration_years:
                                registration_years[key] = self._registered_pack_year(
                                    setup.store, title, sizes.get(exact)
                                )
                            year = registration_years[key]
                    if year and not body.get("description"):
                        from torrentlinker.media_tracker import film_key

                        with self.lock, self.db:
                            facts = self.db.execute(
                                "SELECT * FROM series_c411 WHERE tkey=? AND year=?",
                                (film_key(title, year), year),
                            ).fetchone()
                            if facts and self._library_fill(body, {**dict(facts), "title": ""}):
                                self.db.execute(
                                    "UPDATE media_items SET body=? WHERE client=? AND id=?",
                                    (json.dumps(body), client_id, row["id"]),
                                )
                query = (title, year, series)
                wanted.setdefault(query, []).append((row["id"], body, exact))
        status, failures, done = "complete", 0, 0
        for (title, year, series), items in wanted.items():
            if stop.is_set():
                break
            match_key = "c411-match:" + identity(json.dumps([title.lower(), year, series]))
            with self.lock:
                saved = self.db.execute(
                    "SELECT body FROM media_options WHERE key=?", (match_key,)
                ).fetchone()
            match = json.loads(saved[0]) if saved else None
            if match is None or (
                not match.get("hash") and time.time() - match.get("at", 0) > 7 * 86400
            ):
                match = {"hash": self._catalogue_release(setup, title, year, series)}
                match["at"] = time.time()
                with self.lock, self.db:
                    self.db.execute(
                        "INSERT OR REPLACE INTO media_options VALUES (?,?)",
                        (match_key, json.dumps(match)),
                    )
            if series and not year and len(series_years.get(title, ())) > 1:
                match = {"hash": ""}  # An undated title cannot select among remakes.
            for identifier, body, exact in items:
                release = exact or match["hash"]
                if not release:
                    continue
                for candidate in dict.fromkeys((release, match["hash"])):
                    if not candidate:
                        continue
                    details_key = "c411-details:" + candidate
                    with self.lock:
                        saved = self.db.execute(
                            "SELECT body FROM media_options WHERE key=?", (details_key,)
                        ).fetchone()
                    details = json.loads(saved[0]) if saved else {}
                    if not details.get("title"):
                        details = self._catalogue_details(setup.store, candidate)
                    release = candidate
                    if not wrong_kind(body, details):
                        break
                    if not saved:
                        # A listing can point to the wrong work. Without an alternate
                        # match, let the exact release detail supply its own record.
                        details = {}
                if not details and not saved:
                    try:
                        payload = indexer.torrent_json(release)
                    except (RateLimited, KeyRefused) as error:
                        status = "limit" if isinstance(error, RateLimited) else "rejected"
                        break
                    except Exception:
                        failures += 1
                        if failures >= 3:
                            status = "unavailable"
                            break
                        continue
                    metadata = payload.get("metadata") if isinstance(payload, dict) else None
                    details = (metadata or {}).get("tmdbData") or {}
                    if not isinstance(details, dict):
                        details = {}
                    with self.lock, self.db:
                        self.db.execute(
                            "INSERT OR REPLACE INTO media_options VALUES (?,?)",
                            (details_key, json.dumps(details)),
                        )
                if not details.get("title"):
                    continue
                if (
                    series
                    and year
                    and str(details.get("year") or details.get("releaseDate") or "")[:4]
                    not in {"", year}
                ):
                    continue
                self._apply_release_details(body, details, release)
                with self.lock, self.db:
                    self.db.execute(
                        "UPDATE media_items SET body=? WHERE client=? AND id=?",
                        (json.dumps(body), client_id, identifier),
                    )
            if status != "complete":
                break
            done += 1
            if done % 10 == 0:
                progress({"film_details": done, "of": len(wanted)})
        return status

    def _tell_anime_apart(self, client_id):
        """Films and series described before anime was told apart: their cached c411
        details say whether they are anime, with no request."""
        with self.lock:
            rows = self.db.execute(
                "SELECT id, body FROM media_items WHERE client=?", (client_id,)
            ).fetchall()
        for row in rows:
            body = json.loads(row["body"])
            if not body.get("release_details") or "anime" in body:
                continue
            with self.lock:
                saved = self.db.execute(
                    "SELECT body FROM media_options WHERE key=?",
                    ("c411-details:" + body["release_details"],),
                ).fetchone()
            if saved:
                body["anime"] = is_anime_details(json.loads(saved[0]))
                with self.lock, self.db:
                    self.db.execute(
                        "UPDATE media_items SET body=? WHERE client=? AND id=?",
                        (json.dumps(body), client_id, row["id"]),
                    )

    @staticmethod
    def _strip_record(body: dict, details: dict) -> bool:
        """Remove from a series' episode what a film's record wrote into it (synopsis, poster,
        genre, cast…): the series shows its own, or none. True when something was removed."""
        said = {
            "description": details.get("overview"), "remote_artwork": details.get("posterUrl"),
            "tagline": details.get("tagline"), "original_title": details.get("originalTitle"),
        }  # fmt: skip
        changed = False
        for field, value in said.items():
            if value and body.get(field) and str(body[field]).strip() == str(value).strip():
                if field == "remote_artwork":
                    body["artwork"] = ""  # the poster downloaded from it
                body[field] = ""
                changed = True
        if changed:
            for field in ("genre", "director", "actors", "rating"):
                body.pop(field, None)
        return changed

    def _unstain(self, client_id: str, identifier: str, body: dict, torrent: str) -> None:
        release = str(body["release_details"])
        with self.lock:
            saved = self.db.execute(
                "SELECT body FROM media_options WHERE key=?", ("c411-details:" + release,)
            ).fetchone()
        details = json.loads(saved[0]) if saved else {}
        if str(details.get("type") or "").lower() != "movie":
            return
        shown = body.get("release")
        if torrent:  # the torrent kept the release's own name ("The.X.Files.1993.S01…")
            body["release"] = torrent
        self._apply_release_details(body, details, release)
        body["release"] = shown
        with self.lock, self.db:
            self.db.execute(
                "UPDATE media_items SET body=? WHERE client=? AND id=?",
                (json.dumps(body), client_id, identifier),
            )

    @staticmethod
    def _apply_release_details(body, details, release):
        def text(name, limit=16000):
            value = details.get(name)
            if isinstance(value, list):
                value = ", ".join(
                    str(v.get("name") if isinstance(v, dict) else v) for v in value[:8]
                )
            return str(value or "").strip()[:limit]

        if not body.get("series") and (numbered := split_film_title(body.get("release") or "")):
            requested = FILM_PART.search(numbered)
            offered = FILM_PART.search(text("originalTitle") or text("title"))
            if requested and offered and requested[1] != offered[1]:
                return
        if wrong_kind(body, details):
            # The release links a film's record to a series' episode (or the reverse): an
            # uploader's mistake, never this item's facts. What it wrote before is undone.
            if body.get("release_details") == release:
                if body.get("series"):
                    guessed = guessit(str(body.get("release") or ""), {"type": "episode"})
                    body["series"] = str(guessed.get("title") or body["series"])
                if body.get("tmdb_id") == text("id", 40):
                    body.pop("tmdb_id")
                body.pop("release_details")
                MediaLibrary._strip_record(body, details)
            return
        body["release_details"] = release
        body["anime"] = is_anime_details(details)
        if body.get("series"):
            if not body.get("series_from_folder"):
                # An organised library's series is its folder: one name for all its seasons.
                body["series"] = text("title", 500) or body["series"]
        else:
            body["title"] = text("title", 500) or body["title"]
            body["year"] = (text("year") or text("releaseDate"))[:4] or body["year"]
        body["original_title"] = text("originalTitle", 500)
        if not body.get("description") or body.get("identity_source") == "filename":
            body["description"] = text("overview") or body.get("description", "")
        body["genre"] = body.get("genre") or text("genres", 500)
        for field, name in (
            ("director", "directors"),
            ("actors", "cast"),
            ("rating", "rating"),
            ("tagline", "tagline"),
        ):
            if text(name, 1000):
                body[field] = text(name, 1000)
        if not body.get("artwork") and not body.get("remote_artwork"):
            body["remote_artwork"] = text("posterUrl", 2000)
        content = text("id", 40)
        if content.isdigit() and not body.get("tmdb_id"):
            body["tmdb_id"] = content  # a film's, or a series' (for Age Ratings)
        if content and body.get("identity_source") == "filename" and not body.get("series"):
            body["content_id"] = identity("tmdb:movie:" + content)
            body["identity_source"] = "c411 release description"

    def nfo_age_rating(self, client_id, path, folder) -> dict:
        """The Age Rating and TMDb id of a video's NFO, without reading the video again."""
        found: dict[str, str] = {"certification": ""}
        for nfo in (
            path.with_suffix(".nfo"),
            path.parent / "movie.nfo",
            path.parent / "tvshow.nfo",
        ):
            try:
                metadata = ElementTree.fromstring(self.sidecar(client_id, nfo, folder))
            except (OSError, ValueError, ElementTree.ParseError):
                continue
            if metadata.tag not in {"movie", "tvshow", "episodedetails"}:
                continue
            found["certification"] = " / ".join(
                text.strip()
                for tag in ("certification", "mpaa")
                if (text := metadata.findtext(tag)) and text.strip()
            )[:200]
            for unique in metadata.findall("uniqueid"):
                if unique.get("type") == "tmdb" and (unique.text or "").strip().isdigit():
                    found["tmdb_id"] = unique.text.strip()  # type: ignore[union-attr]
            break
        return found

    def sidecar(self, client_id, path, folder, maximum=262144):
        checked = self.checked_path(client_id, str(path), folder)
        if checked.stat().st_size > maximum:
            raise ValueError("Local metadata file is too large.")
        return checked.read_bytes()

    def _is_audiobook(self, path, client_id, folder, genre) -> bool:
        """An audio file that is a chapter of a book: its genre tag says audiobook, a folder
        between it and its Library Folder is named for audiobooks, or its Library Folder is of
        the Audiobooks kind."""
        if genre.casefold() in AUDIOBOOK_GENRES:
            return True
        try:
            relative = Path(path).relative_to(folder)
        except ValueError:
            relative = Path(path)
        names = {Path(folder).name.casefold(), *(p.casefold() for p in relative.parts[:-1])}
        if names & AUDIOBOOK_FOLDERS:
            return True
        return any(
            f.kind is ContentKind.AUDIOBOOK and str(f.path.absolute()) == str(folder)
            for f in self.setup(client_id).settings.library_folders
        )

    @staticmethod
    def _as_audiobook(body, path) -> None:
        """The author and the book, from the artist and album tags: they never fill the artist
        and album of a music item, so no music view groups an audiobook. The chapters of a
        book (one folder, one author, one title) share a `book_id`."""
        author, book = body.get("artist", ""), body.get("album", "")
        body.update(author=author, book=book, artist="", album="", album_id="")
        body["book_id"] = (
            identity(str(Path(path).parent) + "|" + author + "|" + book) if author and book else ""
        )

    def inspect(self, path, extension, client_id, folder):
        kind = "video" if extension in VIDEO else "music"
        if extension == ".m4b":
            kind = "audiobook"
        body: dict[str, Any] = {
            "kind": kind,
            "title": path.stem,
            "release": path.name,
            "year": "",
            "artist": "",
            "album": "",
            "album_id": "",
            "genre": "",
            "language": "",
            "series": "",
            "season": None,
            "episode": None,
            "duration": 0,
            "description": "",
            "identity_source": "filename",
            "content_id": identity(str(path)),
            "subtitles": [],
            "artwork": "",
        }
        if kind == "video":
            body["certification"] = ""  # read: an NFO's Age Rating, when it has one
        if kind in ("music", "audiobook"):
            from torrentlinker.audio_tags import read_tags

            tags = read_tags(path)
            if tags:
                body.update(
                    title=tags.title or path.stem,
                    artist=tags.artist,
                    album=tags.album,
                    year=tags.year,
                    track=tags.track,
                    duration=tags.duration,
                    codec=tags.codec,
                    identity_source="audio tags",
                )
                if tags.artist and tags.album:
                    body["album_id"] = identity(
                        str(path.parent) + "|" + tags.artist + "|" + tags.album
                    )
            try:
                import mutagen

                audio = mutagen.File(path, easy=True)
                genre = audio.get("genre", []) if audio else []
                body["genre"] = str(genre[0]) if genre else ""
            except Exception:
                pass
            if kind == "music" and self._is_audiobook(path, client_id, folder, body["genre"]):
                kind = body["kind"] = "audiobook"
            if kind == "audiobook":
                self._as_audiobook(body, path)
            try:
                raw_audio = mutagen.File(path)
                pictures = getattr(raw_audio, "pictures", []) or []
                image = pictures[0].data if pictures else None
                raw_tags = getattr(raw_audio, "tags", None)
                if image is None and raw_tags:
                    for tag in raw_tags.values():
                        if getattr(tag, "FrameID", "") == "APIC":
                            image = tag.data
                            break
                    if image is None and raw_tags.get("covr"):
                        image = bytes(raw_tags["covr"][0])
                if image:
                    body["artwork"] = self.cache_artwork(image)
            except Exception:
                pass
        else:
            anime = None if EPISODE_MARK.search(path.name) else anime_episode(path)
            if anime:
                guessed = guessit(path.name, {"type": "episode"})
                title = str(guessed.get("title") or path.stem)
                # The guesser keeps the mark in the title: "tenjo tenge e01m".
                title = ANIME_MARK.split(title)[0].strip(" ._-")
                title = re.sub(r"(?i)[ ._-]*(?:session|oav|ova|oad)$", "", title) or path.stem
                body.update(
                    title=title,
                    series=title,
                    year=str(guessed.get("year") or ""),
                    season=0 if anime[1] else None,
                    episode=anime[0],
                    oav=anime[1],
                )
            elif is_episode(path):
                guessed = guessit(path.name, {"type": "episode"})
                season, episode = guessed.get("season"), guessed.get("episode")
                body.update(
                    title=str(guessed.get("title") or path.stem),
                    year=str(guessed.get("year") or ""),
                    season=season if isinstance(season, int) and season < 100 else None,
                    episode=episode if isinstance(episode, int) else None,
                )
                numbers = numbered_episodes(path)
                if numbers:
                    body["season"], episodes = numbers
                    body["episode"] = episodes[0]
                    if len(episodes) > 1:
                        body["episode_numbers"] = episodes
                body["series"] = body["title"]
                body["episode_title"] = str(guessed.get("episode_title") or "")
                if named := series_folder(path):
                    body["series"], body["series_from_folder"] = named, True
            else:
                guessed = guessit(path.name, {"type": "movie"})
                body.update(title=film_title(guessed, path), year=str(guessed.get("year") or ""))
            from torrentlinker.library_items import season_layout_episode, series_release_title

            if (layout := season_layout_episode(path)) and re.match(
                r"^\d{1,2}\.\d{2,3}\s+[-–]", path.stem
            ):
                series = series_release_title(path.parent.name)
                if re.fullmatch(r"(?:saison|season|s)[ ._-]*\d{1,2}", path.parent.name, re.I):
                    series = series_release_title(path.parent.parent.name)
                body.update(
                    series=re.sub(r" \(\d{4}\)$", "", series),
                    series_source="pack",
                    season=layout[0],
                    episode=layout[1],
                )
            if path.parent.name == "Ordre absolu" and anime:
                body.update(series=series_folder(path), series_from_folder=True)
            from torrentlinker.media_info import read_media

            facts = read_media(path)
            tags = dict(facts.tags) if facts else {}
            if not body["series"] and tags.get("show") and tags.get("episode", "").isdigit():
                # Proper TV tags make an episode even when the file name does not say so.
                season = tags.get("season", "")
                body.update(
                    series=tags["show"][:500],
                    title=tags["show"][:500],
                    season=int(season) if season.isdigit() and int(season) < 100 else None,
                    episode=int(tags["episode"]),
                )
            if body["series"] and tags.get("episode_title") and not body.get("episode_title"):
                body["episode_title"] = tags["episode_title"][:500]
            if tags.get("synopsis") and not body["description"]:
                body["description"] = tags["synopsis"]  # c411 details may still replace it
            if facts:
                body.update(
                    duration=facts.duration,
                    codec=facts.video_codec,
                    audio_codecs=sorted({a.codec for a in facts.audio if a.codec}),
                    language=", ".join(sorted({a.language for a in facts.audio if a.language})),
                    embedded_subtitles=[
                        {
                            "label": s.language or "Unknown language",
                            "format": s.format,
                            "language": s.language,
                            "forced": s.forced,
                            "sdh": s.sdh,
                        }
                        for s in facts.subtitles
                    ],
                )
            for nfo in (
                path.with_suffix(".nfo"),
                path.parent / "movie.nfo",
                path.parent / "tvshow.nfo",
            ):
                try:
                    metadata = ElementTree.fromstring(self.sidecar(client_id, nfo, folder))
                    if metadata.tag not in {"movie", "tvshow", "episodedetails"}:
                        continue
                    for field, tag in (
                        ("title", "title"),
                        ("description", "plot"),
                        ("year", "year"),
                        ("genre", "genre"),
                    ):
                        if text := metadata.findtext(tag):
                            body[field] = text[:16000]
                    # Age Ratings: "FR:12", "Rated R"… (Kodi writes both tags).
                    certification = " / ".join(
                        text.strip()
                        for tag in ("certification", "mpaa")
                        if (text := metadata.findtext(tag)) and text.strip()
                    )
                    if certification:
                        body["certification"] = certification[:200]
                    for unique in metadata.findall("uniqueid"):
                        provider = unique.get("type", "")
                        if provider == "tmdb" and unique.text and unique.text.strip().isdigit():
                            body["tmdb_id"] = unique.text.strip()
                        if provider in {"tmdb", "imdb"} and unique.text:
                            episode_key = (
                                f":{body['season']}:{body['episode']}"
                                if body["season"] is not None
                                else ""
                            )
                            body["content_id"] = identity(
                                provider + ":" + unique.text + episode_key
                            )
                            body["identity_source"] = "local " + provider + " metadata"
                            break
                    break
                except (OSError, ValueError, ElementTree.ParseError):
                    continue
            body["subtitles"].extend(sidecar_subtitles(path))
        candidates = [path.with_suffix(".jpg"), path.with_suffix(".png")]
        candidates += [
            path.parent / name
            for name in ("poster.jpg", "poster.png", "cover.jpg", "cover.png", "folder.jpg")
        ]
        for image in candidates:
            try:
                data = self.sidecar(client_id, image, folder, 8 * 1024 * 1024)
                if data.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")):
                    body["artwork"] = str(image)
                    break
            except (ValueError, OSError):
                continue
        return body

    def row(
        self,
        record,
        *,
        check=True,
        account=OWNER,
        viewer="",
        progress=UNREAD,
        rating=UNREAD,
        incomplete=None,
    ):
        body = json.loads(record["body"])
        public = {
            k: v
            for k, v in body.items()
            if k
            not in {
                "artwork",
                "embedded_artwork",
                "incomplete",
                "missing",
                "sidecar_signature",
                "remote_artwork",
            }
        }
        # Capability only: starting a preview still validates the live torrent,
        # sequential mode, single-file layout and verified piece map.
        public["preview_supported"] = body.get("kind") == "video" and self.setup(
            record["client"]
        ).settings.client in ("qbittorrent", "builtin")
        public["subtitles"] = [
            {
                "id": s["id"],
                "label": s["label"],
                **({"language": s["language"]} if s.get("language") else {}),
            }
            for s in body.get("subtitles", [])
        ] + embedded_subtitle_rows(body)
        if progress is UNREAD:
            with self.reading() as db:
                progress = db.execute(
                    "SELECT * FROM media_progress "
                    "WHERE client=? AND item=? AND account=? AND viewer=?",
                    (record["client"], record["id"], account, viewer),
                ).fetchone()
        saved = progress
        public.update(
            id=record["id"],
            size=record["size"],
            added=record["added"],
            age_rating=self.age_rating(record["client"], record["id"])
            if rating is UNREAD
            else self._public_rating(rating),
            anime=is_anime(body, record["path"]),
            oav=bool(body.get("oav")),
            position=saved["position"] if saved else 0,
            watched=bool(saved["watched"]) if saved else False,
            artwork_url=media_artwork.link(record["id"], record["client"], body),
        )
        if public.get("kind") == "audiobook":
            # Older progress rows predate the playback timestamp.
            public["progress_updated"] = (saved["updated"] or 0.0) if saved else 0.0
        if public.get("series") and (year := body.get("series_display_year")):
            public["series"] = f"{public['series']} ({year})"
        if not check:
            public.update(
                available=not body.get("incomplete") and not body.get("missing"),
                availability="unfinished"
                if body.get("incomplete")
                else "unavailable"
                if body.get("missing")
                else "available",
                reason="File is missing."
                if body.get("missing")
                else "File is unfinished."
                if body.get("incomplete")
                else "",
            )
            return public
        try:
            self.resolve(record["client"], record["id"], incomplete)
            public.update(available=True, availability="available", reason="")
        except (ValueError, OSError) as error:
            reason = str(error)
            # Do not expose paths, which low-level filesystem exceptions can contain.
            public.update(
                available=False,
                availability="unfinished"
                if body.get("incomplete") or isinstance(error, UnfinishedMedia)
                else "unavailable",
                reason=reason
                if isinstance(error, ValueError)
                and not isinstance(error, OSError)
                and "/" not in reason
                else "This file is missing or its storage is unavailable.",
            )
        return public

    def listing(
        self,
        client_id,
        *,
        kind="",
        q="",
        view="all",
        genre="",
        year="",
        language="",
        availability="",
        album_id="",
        artist="",
        offset=0,
        limit=100,
        adult=False,
        anime=None,
        oav=None,
        actor=OWNER_ACTOR,
        indexed=False,
        resume_shelf=False,
        incomplete=False,
        **unused,
    ):
        setup = self.setup(client_id)
        offset, limit = max(0, int(offset)), min(200, max(1, int(limit)))
        if view in {"tracker-available", "tracker-upgrades"}:
            if view == "tracker-available" and self.sees_tracker(actor):
                return self.available_films(
                    client_id, setup, actor, offset=offset, limit=limit, q=q, anime=anime, oav=oav
                )
            row = {}
            if view == "tracker-upgrades" and actor.owner:
                row = self.tracker_rows(client_id, setup, offset=offset, limit=limit, q=q).get(
                    "upgrades", {}
                )
            total = row.get("total", 0)
            more = offset + limit < total
            return {
                "rows": row.get("rows", []),
                "total": total,
                "has_more": more,
                "next_offset": offset + limit if more else None,
            }
        # What the indexes can narrow, narrowed before a row is built for any of it. The rest
        # of the filtering still happens below, on whatever this leaves (index_items).
        where, args = ["client=?"], [client_id]
        for column, value in (
            ("c_kind", kind),
            ("c_year", year),
            ("c_artist", artist),
            # album_id is deliberately absent: a listing matches it against the item's own id
            # when the item has none, which an equality on the column would miss.
        ):
            if value:
                where.append(f"{column}=?")
                args.append(str(value))
        if view == "films":
            where.append("coalesce(c_series,'')=''")
        elif view == "series":
            where.append("coalesce(c_series,'')<>''")
        if view == "continue" and resume_shelf:
            # The resume strip has no filter menu and needs only this viewer’s started items.
            where.append(
                "id IN (SELECT item FROM media_progress WHERE client=? AND account=? "
                "AND viewer=? AND position>0 AND NOT watched)"
            )
            args.extend((client_id, actor.account, actor.viewer))
        order = "added DESC,id"
        if kind == "audiobook" and view == "continue":
            # Order the whole shelf before pagination. A fresh report can move a
            # chapter even while the cached library rows have the same started count.
            order = (
                "(SELECT updated FROM media_progress WHERE client=media_items.client "
                "AND item=media_items.id AND account=? AND viewer=?) DESC,id"
            )
            args.extend((actor.account, actor.viewer))
        with self.reading() as db:
            records = db.execute(
                f"SELECT * FROM media_items WHERE {' AND '.join(where)} ORDER BY {order}",
                tuple(args),
            ).fetchall()
            error = db.execute(
                "SELECT body FROM media_options WHERE key=?", ("errors:" + client_id,)
            ).fetchone()
        settings = self.setup(client_id).settings
        registered = {str(folder.path.absolute()) for folder in settings.library_folders}
        # XXX lives in its own panel, from folders of that kind, only once enabled.
        adult_folders = {
            str(folder.path.absolute())
            for folder in settings.library_folders
            if folder.kind is ContentKind.ADULT
        }
        adult = bool(adult)
        sees = self.visibility(client_id, actor)
        records = [
            record
            for record in records
            if record["folder"] in registered
            and (record["folder"] in adult_folders) == adult
            and (settings.adult_content or not adult)
            and sees(record)
        ]
        who = {"account": actor.account, "viewer": actor.viewer}
        rows = self._built_rows(records, client_id, bool(availability), who, registered, adult)
        rows = [r for r in rows if (not kind or r["kind"] == kind)]
        filters = {
            name: sorted({str(r.get(name) or "") for r in rows if r.get(name)})
            for name in ("year", "language", "artist", "album")
        }
        filters["genre"] = sorted({genre for r in rows for genre in genres_of(r.get("genre"))})
        rows = [
            r
            for r in rows
            if q.casefold()
            in " ".join(
                str(r.get(k) or "") for k in ("title", "artist", "album", "release", "series")
            ).casefold()
            and (not genre or genre in genres_of(r.get("genre")))
            and (not year or r["year"] == year)
            and (not language or language in r["language"].split(", "))
            and (not availability or r["availability"] == availability)
            and (not album_id or (r["album_id"] or r["id"]) == album_id)
            and (not artist or r["artist"] == artist)
            and (anime is None or r["anime"] == bool(anime))
            and (oav is None or r["oav"] == bool(oav))
            and (view != "continue" or r["position"] > 0 and not r["watched"])
            and (view != "films" or not r["series"])
            and (view != "series" or r["series"])
            and (view != "unwatched" or not r["watched"] and not r["position"])
            and (view != "rated" or rating_of(r) >= HIGHLY_RATED)
        ]
        if view == "rated":
            rows.sort(key=rating_of, reverse=True)
        if view == "series":
            rows = self._series_cards(rows)
        elif view not in {"continue", "films", "tracks", "albums", "artists"}:
            # What is new, unwatched or rated mixes films and episodes: a series is one card
            # there too, where its first episode came, not a row of the same poster.
            rows = self._fold_series(rows)
        releases_by_content = {}
        for row in rows:
            releases_by_content.setdefault(row["content_id"], []).append(row["id"])
        if view not in {"tracks", "artists", "albums"}:
            seen = set()
            grouped = []
            for row in rows:
                key = row["content_id"] if row["kind"] == "video" else row["id"]
                if key not in seen:
                    grouped.append(row)
                    seen.add(key)
                elif row["available"]:
                    for position, selected in enumerate(grouped):
                        if selected["content_id"] == key and not selected["available"]:
                            grouped[position] = row
                            break
            rows = grouped
        if view in {"albums", "artists"}:
            grouped = {}
            for row in rows:
                key = (
                    (row["album_id"] or row["id"])
                    if view == "albums"
                    else (row["artist"] or row["id"])
                )
                if key not in grouped:
                    grouped[key] = {**row, "track_count": 0}
                grouped[key]["track_count"] += 1
            rows = list(grouped.values())
        partial = None
        if view == "albums" and kind == "music":
            totals = self.album_totals()
            for row in rows:
                if known := totals.get(row["album_id"] or row["id"]):
                    row["track_matched"], row["track_total"] = known
            partial = sum("track_total" in r for r in rows)
            if incomplete:
                rows = [r for r in rows if "track_total" in r]
        if view == "tracks":
            rows.sort(key=lambda r: (r["artist"], r["album"], r.get("track", 0), r["title"]))
        total = len(rows)
        by_id = {record["id"]: record for record in records}
        page = []
        # Which files are still downloading, walked once for this page instead of once per row
        # it shows and once per alternative it tries (incomplete_paths).
        unfinished = self.incomplete_paths(client_id)

        def page_row(identifier):
            record = by_id[identifier]
            if not indexed or availability:
                return self.row(record, incomplete=unfinished, **who)
            item = self.row(record, check=False, **who)
            if _unfinished_path(Path(record["path"]), unfinished):
                item.update(
                    available=False, availability="unfinished", reason="File is unfinished."
                )
            return item

        for row in rows[offset : offset + limit]:
            checked = page_row(row["id"])
            if not checked["available"] and row["kind"] == "video" and not availability:
                for alternative in releases_by_content[row["content_id"]][:200]:
                    candidate = page_row(alternative)
                    if candidate["available"]:
                        checked = candidate
                        break
            entry = {**row, **checked}
            if row.get("series_card"):
                # A series card keeps its series name, counts and artwork over the episode's.
                for key in ("title", "series_card", "episode_count", "seasons", "content_id"):
                    entry[key] = row[key]
                for key in ("description", "artwork_url"):
                    entry[key] = row.get(key) or checked.get(key) or ""
            page.append(entry)
        return {
            "rows": page,
            "total": total,
            "filters": filters,
            "scanning": client_id in self.scanning,
            "errors": json.loads(error[0]) if error else [],
            "has_more": offset + limit < total,
            "next_offset": offset + limit if offset + limit < total else None,
            **({} if partial is None else {"incomplete": partial}),
        }

    def items_revision(self, client_id) -> tuple:
        """What the items of this library are, cheaply: how many, how much body between them,
        and the newest modification. `revision` hashes every body, which costs as much as the
        work this guards; this measures 1.3 ms on a library of 873.
        """
        with self.lock:
            return tuple(
                self.db.execute(
                    "SELECT count(*), coalesce(sum(length(body)), 0), coalesce(max(modified), 0) "
                    "FROM media_items WHERE client=?",
                    (client_id,),
                ).fetchone()
            )

    def _built_rows(self, records, client_id, check, who, registered, adult):
        """A row for each of these records, built once and kept for a moment.

        One Media page asks for a dozen listings of the same library, differing only in the
        kind, view or genre they then filter by, so every one of them rebuilt a row for every
        record. They are kept against what they were built from: which records, the folders
        Settings registers, who is asking, whether availability was checked, and what the
        items of this library are (`items_revision`), so an edited item is classified and
        filtered on its new body straight away.

        It is the items alone, not every write this library makes. A scan writes constantly
        and the player writes a position every second, and keying on all of that voided these
        rows between one shelf of a page and the next: a Media home asks for twelve, and
        during a scan every one of them rebuilt the whole library while contending for the
        lock that scan takes for each of its writes. That is how a page measuring a tenth of
        a second on its own came to answer in nineteen.

        ROWS_HELD then bounds what the revision misses — a body edited to the same length
        and modification time — and every row a listing shows is read again below
        (`checked`), so a stale position or watched mark never reaches the page.

        The rows are never changed after this: each step copies what it keeps
        (`{**row, ...}`) and filters into a new list, so handing out the same objects is safe.
        """
        with self.reading() as db:
            # Which items are started or watched: what "continue" and "unwatched" filter on.
            # It changes when one starts or ends, not with each second's position.
            started = db.execute(
                "SELECT count(*), coalesce(sum(watched), 0) FROM media_progress"
                " WHERE client=? AND account=? AND viewer=? AND (position > 0 OR watched)",
                (client_id, who["account"], who["viewer"]),
            ).fetchone()
        key = (
            tuple(record["id"] for record in records),
            self.items_revision(client_id),
            tuple(started),
            frozenset(registered),
            check,
            adult,
            who["account"],
            who["viewer"],
        )
        now = self.clock()
        found = self._rows.get(key)
        if found is None or now - found[0] > ROWS_HELD:
            # Two queries for the library instead of two per record: `row` would otherwise
            # read each item's progress and age rating on its own, which is about 1700
            # queries over a library of 873 and most of what building these rows cost.
            with self.reading() as db:
                progress = {
                    saved["item"]: saved
                    for saved in db.execute(
                        "SELECT * FROM media_progress WHERE client=? AND account=? AND viewer=?",
                        (client_id, who["account"], who["viewer"]),
                    )
                }
                ratings = {
                    rated["item"]: rated
                    for rated in db.execute(
                        "SELECT * FROM media_ratings WHERE client=?", (client_id,)
                    )
                }
            built = [
                self.row(
                    record,
                    check=check,
                    progress=progress.get(record["id"]),
                    rating=ratings.get(record["id"]),
                    **who,
                )
                for record in records
            ]
            # A handful is plenty: a page reuses one key, and a changed library makes another.
            while len(self._rows) >= 8:
                self._rows.pop(next(iter(self._rows)))
            found = self._rows[key] = (now, built)
        return list(found[1])

    @staticmethod
    def _episode_key(row):
        from torrentlinker.library_items import part_number

        numbers = row.get("episode_numbers") or [row["episode"]]
        if row["season"] is None or None in numbers:
            return (row["id"],)
        return (
            row["series"],
            bool(row.get("oav")),
            row["season"],
            tuple(numbers),
            part_number(row.get("release") or ""),
        )

    @staticmethod
    def _episode_choice(row):
        return (
            row.get("available") is not False,
            bool(row.get("position") or row.get("watched")),
            bool(row.get("episode_title")),
            row["id"],
        )

    @staticmethod
    def _series_cards(rows):
        """One card per series instead of every episode: the first episode stands for the
        series, with how many episodes and seasons it has."""
        cards: dict[tuple[str, bool], dict] = {}
        seen = set()
        for row in sorted(rows, key=lambda r: (r["season"] or 0, r["episode"] or 0)):
            # A series' OAVs make a card of their own.
            key = (row["series"], bool(row.get("oav")))
            card = cards.get(key)
            if card is None:
                card = cards[key] = {
                    **row,
                    "title": row["series"] + (" (OAV)" if key[1] else ""),
                    "series_card": True,
                    "episode_count": 0,
                    "seasons": [],
                    "content_id": ("oav:" if key[1] else "series:")
                    + identity(row["series"].casefold()),
                }
            episode = MediaLibrary._episode_key(row)
            if episode not in seen:
                seen.add(episode)
                card["episode_count"] += 1
            if row["season"] is not None and row["season"] not in card["seasons"]:
                card["seasons"].append(row["season"])
            if not card.get("artwork_url") and row.get("artwork_url"):
                card["artwork_url"] = row["artwork_url"]
            for field in ("description", "genre"):
                if not card.get(field) and row.get(field):
                    card[field] = row[field]
        order = {(row["series"], bool(row.get("oav"))): i for i, row in enumerate(rows)}
        return sorted(cards.values(), key=lambda card: order[card["series"], card["oav"]])

    @classmethod
    def _fold_series(cls, rows):
        """Films as they are; each series' episodes as one card, at its first episode's place."""
        cards = {
            (card["series"], bool(card.get("oav"))): card
            for card in cls._series_cards([r for r in rows if r.get("series")])
        }
        folded, placed = [], set()
        for row in rows:
            if not row.get("series"):
                folded.append(row)
                continue
            key = (row["series"], bool(row.get("oav")))
            if key not in placed:
                placed.add(key)
                folded.append(cards[key])
        return folded

    def home_rows(
        self,
        client_id,
        *,
        kind="video",
        limit=20,
        genres=8,
        scope="home",
        actor=OWNER_ACTOR,
        include="all",
        anime=None,
        oav=None,
    ):
        """Video browsing as rows. The home: what to continue, what is new, the main genres,
        series, the best rated and what is not watched yet. The Films and Series views: what
        is new and the main genres of that kind. Each row says how to see all of it.

        `include` splits the answer where it costs. The rows about what is on c411 are read
        from the tracker and take about as long as every library row together, so a page can
        ask for `library` first, show it, and ask for `tracker` after: the library appears
        without waiting on the tracker. `all` answers both, as one request.
        """
        if include == "opening":
            return media_shelves.opening(
                self, client_id, scope, actor, limit, genres, anime=anime, oav=oav
            )

        rows = []

        def add(key, title, **filters):
            page = self.listing(
                client_id, indexed=True, kind=kind, limit=limit, actor=actor, **filters
            )
            if page["rows"]:
                rows.append(
                    {
                        "key": key,
                        "title": title,
                        "filters": filters,
                        "total": page["total"],
                        "rows": page["rows"],
                    }
                )

        def genre_rows(view, least=3, **extra):
            page = self.listing(
                client_id, indexed=True, kind=kind, view=view, limit=200, actor=actor, **extra
            )
            counts: dict[str, int] = {}
            while True:
                for row in page["rows"]:
                    for genre in genres_of(row.get("genre")):
                        counts[genre] = counts.get(genre, 0) + 1
                if page["next_offset"] is None:
                    break
                page = self.listing(
                    client_id,
                    indexed=True,
                    kind=kind,
                    view=view,
                    limit=200,
                    offset=page["next_offset"],
                    actor=actor,
                    **extra,
                )
            top = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
            for genre, count in top[:genres]:
                if count >= least:
                    add("genre", genre, view=view, genre=genre, **extra)

        if scope == "adult":
            # The XXX panel: what is new, then its main genres, in XXX folders only.
            add("recent", "", view="recent", adult=True)
            genre_rows("all", adult=True)
            add("unwatched", "", view="unwatched", adult=True)
            return {"rows": rows}
        # The Animés and OAV chips narrow every row of the Films, Séries and Home views alike.
        apart = {
            name: bool(value)
            for name, value in (("anime", anime), ("oav", oav))
            if value is not None
        }
        base = scope if scope in {"films", "series"} else "films"
        if include == "tracker":
            # Only what c411 has: the library rows were answered by the request before this.
            tracker = (
                self.tracker_rows(client_id, self.setup(client_id))
                if scope in {"home", "films"} and kind == "video"
                else {}
            )
            if not actor.owner:
                tracker.pop("upgrades", None)
                if not self.sees_tracker(actor):
                    tracker.pop("tracker", None)
            if apart:
                # Better versions of library films are not "on the tracker" for a chip.
                tracker.pop("upgrades", None)
            if "tracker" in tracker:
                tracker["tracker"] = self.films_row(client_id, actor, tracker["tracker"], **apart)
            return {"rows": [tracker[key] for key in ("tracker", "upgrades") if key in tracker]}
        if scope == "home":
            add("continue", "", view="continue", **apart)
            add("recent", "", view="recent", **apart)
        else:
            add("recent", "", view=base, **apart)
        # Films on c411 whose release scores well: the newest right after the library's,
        # better versions of library films last.
        tracker = (
            self.tracker_rows(client_id, self.setup(client_id))
            if include != "library" and scope in {"home", "films"} and kind == "video"
            else {}
        )
        if not actor.owner:
            # Films not in the library yet: films, with no Age Rating, so hidden under a
            # limit. Better versions of library films are the Owner's concern.
            tracker.pop("upgrades", None)
            if not self.sees_tracker(actor):
                tracker.pop("tracker", None)
        if apart:
            tracker.pop("upgrades", None)
        if "tracker" in tracker:
            rows.append(self.films_row(client_id, actor, tracker["tracker"], **apart))
        # Libraries hold far fewer series than films.
        genre_rows(base, least=2 if base == "series" else 3, **apart)
        if scope == "home":
            add("series", "", view="series", **apart)
            add("rated", "", view="rated", **apart)
            add("unwatched", "", view="unwatched", **apart)
        if "upgrades" in tracker:
            rows.append(tracker["upgrades"])
        return {"rows": rows}

    @staticmethod
    def sees_tracker(actor: Actor) -> bool:
        """Tracker films are shown with the Films Permission. An Age Rating limit narrows
        them by each film's rating (a film without one is hidden), not all at once."""
        return actor.owner or actor.holds(Permission.FILMS)

    def _siblings(self, client_id, identifier, actor, *, indexed=False):
        """The item and every row of its title (its episodes, or its other copies) the actor
        sees."""
        who = {"account": actor.account, "viewer": actor.viewer}
        record = self.record(client_id, identifier)
        item = self.row(record, check=not indexed, **who)
        # Only this title's rows (its episodes, or its other copies), read through the
        # series and content indexes, with their progress and ratings in one query each:
        # reading the whole library and one progress row per record took seconds a page.
        # The stored series name, not the shown one: "Doctor Who (2005)" is stored as
        # "Doctor Who", and `_editions` keeps that edition's rows.
        series = record["c_series"] if item["series"] else ""
        with self.reading() as db:
            records = db.execute(
                SIBLINGS + (SIBLINGS_SERIES if series else ""),
                (
                    *(client_id, item["id"], client_id, item["content_id"]),
                    *((client_id, series) if series else ()),
                ),
            ).fetchall()
            ids = [r["id"] for r in records]
            progress, ratings = {}, {}
            for part in _parts(ids):
                marks = ",".join("?" for _ in part)
                progress.update(
                    (saved["item"], saved)
                    for saved in db.execute(
                        "SELECT * FROM media_progress WHERE client=? AND account=? AND viewer=?"
                        f" AND item IN ({marks})",
                        (client_id, who["account"], who["viewer"], *part),
                    )
                )
                ratings.update(
                    (rated["item"], rated)
                    for rated in db.execute(
                        f"SELECT * FROM media_ratings WHERE client=? AND item IN ({marks})",
                        (client_id, *part),
                    )
                )
        sees = self.visibility(client_id, actor, ids)
        others = [
            self.row(
                r,
                check=False,
                progress=progress.get(r["id"]),
                rating=ratings.get(r["id"]),
                **who,
            )
            for r in records
            if sees(r)
        ]
        return item, others

    def _editions(self, item, others):
        """The visible copies of each episode of the item's series, by episode. An OAV card
        holds the series' OAVs; any other card, its episodes."""
        editions: dict[tuple, list[dict]] = {}
        if item["series"]:
            for row in others:
                if row["series"] == item["series"] and row["oav"] == item["oav"]:
                    editions.setdefault(self._episode_key(row), []).append(row)
        return editions

    def _episodes(self, editions):
        episodes = []
        for copies in editions.values():
            episode = max(copies, key=self._episode_choice)
            if not episode.get("episode_title"):
                title = next((r["episode_title"] for r in copies if r.get("episode_title")), "")
                episode = {**episode, "episode_title": title}
            episodes.append(episode)
        episodes.sort(key=lambda r: (r["season"] or 0, r["episode"] or 0))
        return episodes

    @staticmethod
    def _season_progress(episodes):
        """Watched and total episodes per season, counted from each viewer's progress rows
        (stored nowhere else): what the season picker shows as "8/24 vus"."""
        found: dict[str, dict[str, int]] = {}
        for row in episodes:
            if row["season"] is None:
                continue
            count = found.setdefault(str(row["season"]), {"watched": 0, "total": 0})
            count["total"] += 1
            count["watched"] += bool(row["watched"])
        return found

    def _oav_episodes(self, item, others, episodes):
        """The series' OAV files (same series, oav), one per OAV, each with the season it is
        shown after (`after_season`), for the "Afficher les OAV" toggle."""
        oavs = self._episodes(
            self._editions({**item, "oav": True}, [r for r in others if r["oav"]])
        )
        return place_oavs(oavs, episodes)

    def detail(
        self,
        client_id,
        identifier,
        *,
        episodes_offset=0,
        releases_offset=0,
        limit=200,
        actor=OWNER_ACTOR,
        indexed=False,
    ):
        item, others = self._siblings(client_id, identifier, actor, indexed=indexed)
        releases = [r for r in others if r["content_id"] == item["content_id"]]
        editions = self._editions(item, others)
        if item["series"]:
            releases = editions.get(self._episode_key(item), releases)
        episodes = self._episodes(editions)
        if item["series"]:
            item["season_progress"] = self._season_progress(episodes)
            item["oav_episodes"] = [] if item["oav"] else self._oav_episodes(item, others, episodes)
        limit = min(200, max(1, int(limit)))
        episodes_offset, releases_offset = (
            max(0, int(episodes_offset)),
            max(0, int(releases_offset)),
        )
        item["releases"] = releases[releases_offset : releases_offset + limit]
        item["episodes"] = episodes[episodes_offset : episodes_offset + limit]
        for label, rows, offset in (
            ("episodes", episodes, episodes_offset),
            ("releases", releases, releases_offset),
        ):
            item[label + "_total"] = len(rows)
            item[label + "_has_more"] = offset + limit < len(rows)
            item[label + "_next_offset"] = offset + limit if offset + limit < len(rows) else None
        return item

    def cache_artwork(self, data):
        if len(data) > 8 * 1024 * 1024:
            raise ValueError("Artwork is too large.")
        from io import BytesIO

        from PIL import Image

        with Image.open(BytesIO(data)) as picture:
            if picture.width * picture.height > 32_000_000:
                raise ValueError("Artwork dimensions are too large.")
            picture.load()
            picture.thumbnail((1200, 1200))
            folder = self.agent.setup.path.parent / "media-artwork"
            folder.mkdir(exist_ok=True)
            key = hashlib.sha256(data).hexdigest() + ".webp"
            destination = folder / key
            if destination.is_symlink():
                raise ValueError("Artwork cache contains an unsafe path.")
            if not destination.exists():
                # Written whole, then moved: two items with the same poster are cached at once.
                partial = destination.with_name(f".{uuid4().hex}.tmp")
                try:
                    # A poster is a photograph: it arrives from the tracker as a JPEG of
                    # about 50 KB and PNG stored it losslessly at ten times that. WebP at 90
                    # is indistinguishable at this size and matches what `variant` writes.
                    # The decode above stays: it is what proves these remote bytes are an
                    # image and bounds their dimensions before any of it is served back.
                    picture.convert("RGB").save(partial, format="WEBP", quality=90, method=4)
                    os.replace(partial, destination)
                finally:
                    partial.unlink(missing_ok=True)
        return "asset:" + key

    def artwork(self, client_id, identifier, *, for_variant=False):
        if identifier.startswith("album-"):
            return self.browse.cover(identifier[6:])
        if identifier.startswith("film-"):
            return self.film_artwork(client_id, identifier[5:])
        if identifier.startswith("tracker-"):
            return self.tracker_artwork(client_id, identifier[8:], for_variant=for_variant)
        if identifier.startswith("tseries-"):
            return self.series_artwork(client_id, identifier[8:])
        row = self.record(client_id, identifier)
        image = json.loads(row["body"]).get("artwork")
        if not image:
            image = self.remote_poster(client_id, row)
            if not image:
                return None
        if image.startswith("asset:"):
            self._registered_path(client_id, row["path"], row["folder"])
            key = image[6:]
            if not re.fullmatch(r"[a-f0-9]{64}\.(png|webp)", key):
                raise ValueError("Artwork unavailable.")
            path = self.agent.setup.path.parent / "media-artwork" / key
            if path.is_symlink() or not path.is_file():
                raise ValueError("Artwork unavailable.")
            return path
        self.checked_path(client_id, row["path"], row["folder"])
        checked = self.checked_path(client_id, image, row["folder"])
        if checked.stat().st_size > 8 * 1024 * 1024:
            raise ValueError("Artwork is unavailable.")
        if for_variant:
            # The decoder checks the local format when generating a missing size.
            return checked
        with checked.open("rb") as source:
            head = source.read(8)
        if not head.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")):
            raise ValueError("Artwork is unavailable.")
        return checked

    def remote_poster(self, client_id, row) -> str:
        """The cached poster of a row known only remotely, downloaded once ("" without one)."""
        if not json.loads(row["body"]).get("remote_artwork"):
            return ""
        self._registered_path(client_id, row["path"], row["folder"])
        with media_artwork.download_lock(f"{client_id}|{row['id']}"):
            body = json.loads(self.record(client_id, row["id"])["body"])
            remote = body.get("remote_artwork")
            if body.get("artwork") or not remote:
                return body.get("artwork") or ""
            from torrentlinker.assistant.images import fetch_image

            data, _ = fetch_image(remote)
            asset = self.cache_artwork(data)
            with self.lock, self.db:
                current = self.db.execute(
                    "SELECT body FROM media_items WHERE client=? AND id=?", (client_id, row["id"])
                ).fetchone()
                if current is None:
                    return ""
                body = json.loads(current["body"])
                if body.get("artwork") or body.get("remote_artwork") != remote:
                    return body.get("artwork") or ""
                body["artwork"] = asset
                self.db.execute(
                    "UPDATE media_items SET body=? WHERE client=? AND id=?",
                    (json.dumps(body), client_id, row["id"]),
                )
            return asset

    def prefetch_posters(self, client_id, stop, progress, limit: float = POSTER_BUDGET) -> int:
        """Cache the remote posters, and their grid and hero sizes, so Médias opens from disk.

        Bounded by `limit` seconds (the remaining posters come with the next refresh); a
        poster that fails is skipped, never failing the scan; `stop` ends it at once.
        """
        with self.reading() as db:
            rows = db.execute("SELECT * FROM media_items WHERE client=?", (client_id,)).fetchall()
        pending = [r for r in rows if json.loads(r["body"]).get("remote_artwork")]
        pending += self.tracker_poster_entries(client_id)
        pending += self.film_poster_entries(client_id)
        deadline = time.monotonic() + limit
        done = 0

        def one(item) -> bool:
            if stop.is_set() or time.monotonic() > deadline:
                return False
            try:
                if isinstance(item, dict) and "film" in item:
                    path = self.film_artwork(client_id, item["film"])
                elif isinstance(item, dict):
                    path = self.tracker_artwork(
                        client_id, item["hash"], item.get("entry"), for_variant=True
                    )
                else:
                    path = self.artwork(client_id, item["id"], for_variant=True)
                if path is not None:
                    for size in media_artwork.WIDTHS:
                        if stop.is_set():
                            return False
                        media_artwork.variant(
                            path, self.agent.setup.path.parent / "media-artwork", size
                        )
            except Exception:
                return False  # no poster for now: the placeholder shows, a later scan retries
            return True

        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=4) as pool:
            for ok in pool.map(one, pending):
                done += ok
                if ok:
                    progress({"posters": done})
        return done

    def artwork_variant(self, client_id, identifier, size):
        """The poster as the small WebP of `size` ("grid" or "hero"), or None without a poster."""
        path = self.artwork(client_id, identifier, for_variant=True)
        if path is None:
            return None
        return media_artwork.variant(path, self.agent.setup.path.parent / "media-artwork", size)

    def subtitle(self, client_id, identifier, subtitle_id):
        row = self.record(client_id, identifier)
        video = self.resolve(client_id, identifier)
        if subtitle_id.startswith("embedded-"):
            return self.embedded_subtitle(video, subtitle_id), "text/vtt; charset=utf-8"
        found = next(
            (s for s in json.loads(row["body"]).get("subtitles", []) if s["id"] == subtitle_id),
            None,
        )
        if found is None:
            raise ValueError("Subtitle unavailable.")
        data = self.sidecar(client_id, Path(found["path"]), row["folder"], 2 * 1024 * 1024)
        text = data.decode("utf-8-sig", errors="replace")
        if Path(found["path"]).suffix.lower() == ".srt":
            import re

            text = "WEBVTT\n\n" + re.sub(r"(\d\d:\d\d:\d\d),(\d{3})", r"\1.\2", text)
        return text.encode(), "text/vtt; charset=utf-8"

    def embedded_subtitle(self, video, subtitle_id):
        """One text subtitle stream of the video as WebVTT, read from the file once and kept."""
        match = re.fullmatch(r"embedded-(\d{1,3})", subtitle_id)
        if not match or not ffmpeg_available():
            raise ValueError("Subtitle unavailable.")
        number = int(match.group(1))
        stat = video.stat()
        key = hashlib.sha256(
            f"{video}\0{stat.st_size}\0{stat.st_mtime_ns}\0{number}".encode()
        ).hexdigest()
        cached = self.agent.setup.path.parent / "media-subtitles" / (key + ".vtt")
        try:
            return cached.read_bytes()
        except OSError:
            pass
        try:
            done = subprocess.run(
                ["ffmpeg", "-v", "error", "-i", str(video), "-map", f"0:s:{number}"]
                + ["-f", "webvtt", "-"],
                capture_output=True,
                timeout=120,
                check=False,
                stdin=subprocess.DEVNULL,
            )
        except (OSError, subprocess.SubprocessError) as error:
            raise ValueError("Subtitle unavailable.") from error
        if done.returncode or not done.stdout.startswith(b"WEBVTT"):
            raise ValueError("Subtitle unavailable.")
        try:
            cached.parent.mkdir(parents=True, exist_ok=True)
            temporary = cached.with_name(f"{cached.name}.{uuid4().hex}.tmp")
            temporary.write_bytes(done.stdout)
            temporary.replace(cached)
        except OSError:
            pass
        return done.stdout

    def embedded_tracks(self, client_id, identifier) -> list[dict[str, Any]]:
        row = self.record(client_id, identifier)
        return embedded_subtitle_tracks(json.loads(row["body"]))

    def extract_subtitle(self, client_id, identifier, number: int) -> dict[str, Any]:
        """Write one embedded text track as `Name.lang.srt` beside the video (never over a file
        there), then read the item's sidecars again. The video itself is not touched, and the
        new file belongs to no torrent."""
        row = self.record(client_id, identifier)
        body = json.loads(row["body"])
        tracks = embedded_subtitle_tracks(body)
        if not 0 <= number < len(tracks):
            raise ValueError("This subtitle track does not exist.")
        track = tracks[number]
        if not track["extractable"]:
            raise ValueError("This is a picture subtitle: it cannot be extracted to text.")
        video = self.checked_path(
            client_id, str(self.resolve(client_id, identifier)), row["folder"]
        )
        data = self._ffmpeg_srt(video, number)
        written = self.add_subtitle(client_id, identifier, data, track["language"])
        return {"path": written, "subtitles": self.record_subtitles(client_id, identifier)}

    def add_subtitle(self, client_id, identifier, data: bytes, language: str) -> str:
        """Save `data` as a sidecar .srt beside the item's video, never over a file there, and
        read the item's sidecars again. Returns the new file's name."""
        row = self.record(client_id, identifier)
        video = self.checked_path(
            client_id, str(self.resolve(client_id, identifier)), row["folder"]
        )
        written = self.write_subtitle(video, data, language)
        self.record_subtitles(client_id, identifier)
        return written.name

    def record_subtitles(self, client_id, identifier) -> list[dict[str, Any]]:
        """Read the item's sidecar subtitles again into its row."""
        row = self.record(client_id, identifier)
        with self.lock, self.db:
            current = json.loads(row["body"])
            current["subtitles"] = sidecar_subtitles(Path(row["path"]))
            self.db.execute(
                "UPDATE media_items SET body=? WHERE client=? AND id=?",
                (json.dumps(current), client_id, identifier),
            )
        return current["subtitles"]

    @staticmethod
    def _ffmpeg_srt(video: Path, number: int) -> bytes:
        try:
            done = subprocess.run(
                ["ffmpeg", "-v", "error", "-i", str(video), "-map", f"0:s:{number}"]
                + ["-f", "srt", "-"],
                capture_output=True,
                timeout=300,
                check=False,
                stdin=subprocess.DEVNULL,
            )
        except (OSError, subprocess.SubprocessError) as error:
            raise ValueError("The subtitle could not be read from the video.") from error
        if done.returncode or not done.stdout.strip():
            raise ValueError("The subtitle could not be read from the video.")
        return done.stdout

    def write_subtitle(self, video: Path, data: bytes, language: str) -> Path:
        """A new sidecar .srt beside `video`, which is already a checked library file."""
        self.agent.setup.path_under_root(str(video.parent), directory=True)
        for _ in range(50):
            target = free_subtitle_path(video, language)
            try:
                with open(target, "xb") as handle:  # exclusive: a racing writer is not erased
                    handle.write(data)
            except FileExistsError:
                continue
            return target
        raise ValueError("No free subtitle name beside the video.")

    def watched(self, client_id, identifier, watched, *, account=OWNER, viewer=""):
        who = {"account": account, "viewer": viewer}
        item = self.row(self.record(client_id, identifier), **who)
        with self.lock, self.db:
            self.save_progress(
                client_id, identifier, item["position"], item["duration"], watched, **who
            )
        return self.row(self.record(client_id, identifier), **who)

    def mark_season(
        self, client_id, identifier, season, watched, *, actor=OWNER_ACTOR, account=OWNER, viewer=""
    ):
        """Mark every episode of one season of the item's series as watched, or as not
        watched, for this account and viewer only: one progress row per file, the same rows
        the player and `watched` write (a season is never stored). Files the actor does not
        see are left alone; episodes added later stay unwatched. KeyError when the item has
        no such season."""
        item, others = self._siblings(client_id, identifier, actor, indexed=True)
        files = [
            row
            for row in others
            if item["series"]
            and row["series"] == item["series"]
            and row["oav"] == item["oav"]
            and row["season"] == season
        ]
        if not files:
            raise KeyError(identifier)
        with self.lock, self.db:
            for row in files:
                self.save_progress(
                    client_id,
                    row["id"],
                    row["position"] if watched else 0,
                    row["duration"],
                    watched,
                    account=account,
                    viewer=viewer,
                )
        return {"season": season, "watched": bool(watched), "marked": len(files)}

    def save_progress(self, client_id, identifier, position, duration, watched, *, account, viewer):
        self.db.execute(
            "INSERT OR REPLACE INTO media_progress "
            "(client, item, position, duration, watched, account, viewer, updated)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (
                client_id,
                identifier,
                position,
                duration,
                bool(watched),
                account,
                viewer,
                time.time(),
            ),
        )

    def forget_account(self, account):
        """Erase a deleted Member's progress, playlists and Media sessions, Viewers' included."""
        with self.lock, self.db:
            for table in ("media_progress", "media_playlists", "media_sessions", *MUSIC_TABLES):
                self.db.execute(f"DELETE FROM {table} WHERE account=?", (account,))

    def forget_viewer(self, account, viewer):
        """Erase a removed Viewer's progress, playlists and Media sessions."""
        with self.lock, self.db:
            for table in ("media_progress", "media_playlists", "media_sessions", *MUSIC_TABLES):
                self.db.execute(
                    f"DELETE FROM {table} WHERE account=? AND viewer=?", (account, viewer)
                )

    def move_viewer(self, account, viewer, member):
        """A Viewer promoted to Member keeps their history under their new account."""
        with self.lock, self.db:
            for table in ("media_progress", "media_playlists", "media_sessions", *MUSIC_TABLES):
                self.db.execute(
                    f"UPDATE {table} SET account=?, viewer='' WHERE account=? AND viewer=?",
                    (member, account, viewer),
                )

    def forget_progress(self, client_id, identifier, *, account=OWNER, viewer=""):
        """Reset playback progress so the title leaves Continue watching."""
        self.record(client_id, identifier)
        with self.lock, self.db:
            self.db.execute(
                "DELETE FROM media_progress WHERE client=? AND item=? AND account=? AND viewer=?",
                (client_id, identifier, account, viewer),
            )

    def playlists(self, client_id, *, account=OWNER, viewer="", actor: Actor | None = None):
        """The playlists of one account or Viewer. An automatic one is filled as it is read,
        with what `actor` sees."""
        self.setup(client_id)
        with self.reading() as db:
            rows = db.execute(
                "SELECT * FROM media_playlists WHERE client=? AND account=? AND viewer=? "
                "ORDER BY name",
                (client_id, account, viewer),
            ).fetchall()
        who = actor or Actor(account, OWNER_ACTOR.permissions, viewer)
        found = []
        for r in rows:
            rules = json.loads(r["rules"]) if r["rules"] else None
            found.append(
                {
                    "id": r["id"],
                    "name": r["name"],
                    "media_ids": self.shelf.matching(client_id, who, rules)
                    if rules
                    else json.loads(r["items"]),
                    "description": r["description"],
                    "rules": rules,
                    "sort": r["sort"],
                    "updated": r["updated"],
                }
            )
        return found

    def playlist_left(self, client_id, identifier, media_ids, *, account=OWNER, viewer=""):
        """`media_ids` without the tracks of this saved playlist whose files are gone: they must
        not keep it from being changed. Any other unknown track is still refused."""
        if not identifier:
            return media_ids
        with self.reading() as db:
            row = db.execute(
                "SELECT items FROM media_playlists WHERE client=? AND id=? AND account=?"
                " AND viewer=?",
                (client_id, identifier, account, viewer),
            ).fetchone()
            saved = set(json.loads(row["items"])) if row else set()
            here = {
                r["id"]
                for r in db.execute("SELECT id FROM media_items WHERE client=?", (client_id,))
            }
        return [item for item in media_ids if item in here or item not in saved]

    def save_playlist(
        self,
        client_id,
        name,
        media_ids,
        identifier="",
        *,
        account=OWNER,
        viewer="",
        description: str | None = None,
        rules: dict | None = None,
        sort: str | None = None,
        actor: Actor | None = None,
    ):
        """Create a playlist, or replace one. The description and the order it is shown in stay
        as they were when they are not given; rules make it automatic."""
        if not name.strip() or len(name) > 100 or len(media_ids) > 1000:
            raise ValueError("Use a playlist name and at most 1,000 tracks.")
        if description is not None and len(description) > 1000:
            raise ValueError("Use a description of at most 1,000 characters.")
        if sort is not None and sort not in PLAYLIST_ORDERS:
            raise ValueError("Unknown playlist order.")
        rules = checked_rules(rules) if rules else None
        for row in {} if rules else self.records(client_id, media_ids).values():
            if json.loads(row["body"])["kind"] != "music":
                raise ValueError("Music playlists accept tracks only.")
        with self.reading() as db:
            kept = db.execute(
                "SELECT * FROM media_playlists WHERE client=? AND account=? AND viewer=? AND id=?",
                (client_id, account, viewer, identifier),
            ).fetchone()
        if identifier and not kept:
            raise ValueError("Playlist unavailable for this client.")
        identifier = identifier or uuid4().hex
        body = {
            "description": description
            if description is not None
            else kept["description"]
            if kept
            else "",
            "sort": sort if sort is not None else kept["sort"] if kept else "",
        }
        with self.lock, self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO media_playlists "
                "(id, client, name, items, account, viewer, description, rules, sort, updated)"
                " VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    identifier,
                    client_id,
                    name.strip(),
                    json.dumps([] if rules else media_ids),
                    account,
                    viewer,
                    body["description"].strip(),
                    json.dumps(rules) if rules else "",
                    body["sort"],
                    time.time(),
                ),
            )
        if media_ids:
            from torrentlinker.achievements import record_completion

            record_completion(
                self.agent.setup.path.parent, "playlist", identifier, account=account, viewer=viewer
            )
        saved = self.playlists(client_id, account=account, viewer=viewer, actor=actor)
        return next(p for p in saved if p["id"] == identifier)

    def delete_playlist(self, client_id, identifier, *, account=OWNER, viewer=""):
        self.setup(client_id)
        with self.lock, self.db:
            self.db.execute(
                "DELETE FROM media_playlists WHERE client=? AND id=? AND account=? AND viewer=?",
                (client_id, identifier, account, viewer),
            )
        return {"ok": True}

    def open_session(self, client_id, platform="web", *, account=OWNER, viewer="", screen=""):
        self.setup(client_id)
        identifier, token = uuid4().hex, secrets.token_urlsafe(32)
        state = {
            "current_id": "",
            "queue": [],
            "index": 0,
            "position": 0,
            "duration": 0,
            "paused": True,
            "volume": 1,
            "shuffle": False,
            "repeat": "off",
            "context": {},
            "command_ack": 0,
        }
        with self.lock, self.db:
            self.db.execute(
                "INSERT INTO media_sessions (id, token, client, platform, updated, body, commands, "
                "account, viewer, screen) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    identifier,
                    identity(token),
                    client_id,
                    platform,
                    time.time(),
                    json.dumps(state),
                    "[]",
                    account,
                    viewer,
                    screen,
                ),
            )
        return {"id": identifier, "token": token, "state": state, "commands": []}

    def screen_resume(self, actor: Actor, identifier: str) -> dict | None:
        """Return playback only for the selected profile on its authenticated screen."""
        with self.reading() as db:
            row = db.execute(
                "SELECT client, body FROM media_sessions WHERE id=? AND screen=? AND account=?"
                " AND viewer=? AND platform='web' AND reported BETWEEN ? AND ?",
                (
                    identifier,
                    actor.screen,
                    actor.account,
                    actor.viewer,
                    time.time() - 600,
                    time.time(),
                ),
            ).fetchone()
        if row is None:
            return None
        state = json.loads(row["body"])
        current = state.get("current_id")
        if (
            not current
            or state.get("ended")
            or state.get("context", {}).get("preview")
            or state["duration"] > 0
            and state["position"] >= state["duration"]
        ):
            return None
        try:
            visible = self.visible(row["client"], current, actor)
        except KeyError:
            return None
        item = self.row(visible, account=actor.account, viewer=actor.viewer)
        if not item["available"]:
            return None
        inventory = state.get("track_state") or {}
        tracks = {}
        if inventory.get("media_id") == current and "converted_audio" in inventory:
            tracks["converted_audio"] = inventory["converted_audio"]
        if inventory.get("media_id") == current and inventory.get("ready"):
            for name in ("audio", "subtitles"):
                tracks[name] = next(
                    (
                        {key: track[key] for key in ("id", "label", "language")}
                        for track in inventory.get(name, ())
                        if track["selected"]
                    ),
                    None,
                )
        return {
            "client_id": row["client"],
            "kind": item["kind"],
            "current_id": current,
            "position": state["position"],
            "paused": state["paused"],
            "tracks": tracks,
        }

    def session_record(self, identifier, token):
        with self.reading() as db:
            row = db.execute("SELECT * FROM media_sessions WHERE id=?", (identifier,)).fetchone()
        if row is None or not secrets.compare_digest(row["token"], identity(token)):
            raise ValueError("Player session unavailable for this instance.")
        self.setup(row["client"])
        return row

    @contextmanager
    def session_write(self):
        """Reserve the SQLite writer before reading a player's state and pending commands."""
        with self.lock:
            if self.db.in_transaction:
                yield  # the caller already owns this write transaction
            else:
                with self.db:
                    self.db.execute("BEGIN IMMEDIATE")
                    yield

    @staticmethod
    def append_command(state, commands, command):
        if len(commands) >= 100:
            raise ValueError("This player is not consuming commands. Reopen its Media view.")
        command["sequence"] = (
            max(
                [
                    state.get("command_ack", 0),
                    state.get("command_sequence", 0),
                    *[c["sequence"] for c in commands],
                ]
            )
            + 1
        )
        state["command_sequence"] = command["sequence"]
        return [*commands, command]

    def session(
        self,
        identifier,
        token,
        *,
        report=None,
        action="",
        media_ids=None,
        index=None,
        position=None,
        volume=None,
        shuffle=None,
        repeat=None,
        context=None,
        command_ack=None,
        kind=None,
        track_id=None,
        source_token=None,
    ):
        with self.session_write():
            row = self.session_record(identifier, token)
            state, commands = json.loads(row["body"]), json.loads(row["commands"])
            # A final browser keepalive may reach us before earlier playback reports.
            if isinstance(report, dict) and "report_sequence" in report:
                sequence = report["report_sequence"]
                if type(sequence) is not int or sequence < 0:
                    raise ValueError("Invalid playback report sequence.")
                if sequence <= state.get("report_sequence", -1):
                    report = None
                else:
                    state["report_sequence"] = sequence
            if report is not None:
                if not isinstance(report, dict):
                    raise ValueError("Invalid player report.")
                queue = report.get("queue", state["queue"])
                if not isinstance(queue, list) or len(queue) > 1000:
                    raise ValueError("Playback queues accept at most 1,000 items.")
                self.records(row["client"], queue)
                current = report.get("current_id", state["current_id"]) or ""
                if current and current not in queue:
                    raise ValueError("The current media must belong to this player's queue.")
                player_index = report.get("index", state["index"])
                if (
                    not isinstance(player_index, int)
                    or isinstance(player_index, bool)
                    or player_index < 0
                    or player_index >= max(1, len(queue))
                ):
                    raise ValueError("Choose an index inside this player's queue.")
                for key in ("paused", "shuffle"):
                    if key in report and not isinstance(report[key], bool):
                        raise ValueError("Player toggles must be true or false.")
                if current and queue[player_index] != current:
                    raise ValueError("The current item must match the player's queue index.")
                state["ended"] = report.get("ended") is True
                for key in ("index", "paused", "shuffle", "repeat"):
                    if key in report:
                        state[key] = report[key]
                if current != state["current_id"]:
                    state.pop("track_state", None)
                    state.pop("track_result", None)
                state.update(queue=queue, current_id=current)
                if "track_state" in report:
                    tracks = media_tracks.inventory(report["track_state"], current)
                    if tracks["source_token"] != state.get("track_state", {}).get("source_token"):
                        state.pop("track_result", None)
                    state["track_state"] = tracks
                if "track_result" in report:
                    if report["track_result"] is None:
                        state.pop("track_result", None)
                    else:
                        state["track_result"] = media_tracks.result_report(report["track_result"])
                for key in ("position", "duration", "volume"):
                    if key in report:
                        state[key] = bounded_number(report[key], 1 if key == "volume" else 8640000)
                if state["repeat"] not in {"off", "one", "all"}:
                    raise ValueError("Choose a supported repeat mode.")
                ack = int(report.get("command_ack", state.get("command_ack", 0)))
                state["command_ack"] = max(state.get("command_ack", 0), ack)
                if current:
                    previous = self.db.execute(
                        "SELECT watched FROM media_progress "
                        "WHERE client=? AND item=? AND account=? AND viewer=?",
                        (row["client"], current, row["account"], row["viewer"]),
                    ).fetchone()
                    watched = bool(previous[0]) if previous else False
                    browsing = context or state.get("context", {})
                    # Settings > General "Marquer comme vu à" (80 to 100 %, 95 by default).
                    seen = self.setup(row["client"]).settings.watched_threshold / 100
                    if (
                        state["duration"] > 0
                        and state["position"] >= state["duration"] * seen
                        and not browsing.get("preview_id")
                        and not browsing.get("preview")
                    ):
                        try:
                            self.resolve(row["client"], current)
                            watched = True
                        except (ValueError, OSError):
                            pass
                    if not browsing.get("preview_id") and not browsing.get("preview"):
                        self.shelf.heard(state, row["client"], row["account"], row["viewer"])
                    self.save_progress(
                        row["client"],
                        current,
                        state["position"],
                        state["duration"],
                        watched,
                        account=row["account"],
                        viewer=row["viewer"],
                    )
            if command_ack is not None:
                state["command_ack"] = max(state.get("command_ack", 0), int(command_ack))
            commands = [c for c in commands if c["sequence"] > state.get("command_ack", 0)]
            if context is not None:
                if not isinstance(context, dict) or len(json.dumps(context)) > 16000:
                    raise ValueError("Player browsing context is too large.")
                state["context"] = context
            if action:
                commands = self.cancel_track_request(state, commands)
                command = (
                    media_tracks.selection(state, kind, track_id, source_token)
                    if action == "select_track"
                    else self.command(
                        row["client"], action, media_ids, index, position, volume, shuffle, repeat
                    )
                )
                commands = self.append_command(state, commands, command)
            if report is not None:
                self.record_usage(row, state)
            allowed = False
            if state.get("track_request"):
                try:
                    grant = self.agent.access.grant(row["actor"])
                    allowed = (
                        grant.mode == "execute"
                        and "media" in grant.permissions
                        and row["client"] in grant.clients
                        and row["actor"] == state["track_request"]["actor"]
                    )
                except PermissionError:
                    pass
                commands = media_tracks.advance(state, commands, self.append_command, allowed)
            self.db.execute(
                "UPDATE media_sessions SET body=?,commands=?,updated=?,"
                " reported=coalesce(?,reported) WHERE id=?",
                (
                    json.dumps(state),
                    json.dumps(commands),
                    time.time(),
                    time.time() if report is not None else None,
                    identifier,
                ),
            )
            return {"id": identifier, "state": state, "commands": commands}

    @staticmethod
    def cancel_track_request(state, commands):
        request = state.get("track_request")
        if request and request["status"] in {"failed", "completed"}:
            state.pop("track_request", None)
            return commands
        if request and request["status"] not in {"failed", "completed"}:
            request.update(
                status="failed",
                error="Another player command cancelled automatic track preparation.",
            )
            commands = [c for c in commands if c.get("request_token") != request["source_token"]]
        return commands

    def command(self, client_id, action, media_ids, index, position, volume, shuffle, repeat):
        if action not in {
            "play",
            "pause",
            "seek",
            "volume",
            "queue",
            "next",
            "previous",
            "shuffle",
            "repeat",
        }:
            raise ValueError("Unknown playback action.")
        required = {
            "seek": position,
            "volume": volume,
            "shuffle": shuffle,
            "repeat": repeat,
            "queue": media_ids,
        }
        if action in required and required[action] is None:
            raise ValueError("Supply the value required by this player action.")
        command: dict[str, Any] = {"action": action}
        if media_ids is not None:
            if not isinstance(media_ids, list) or len(media_ids) > 1000:
                raise ValueError("Playback queues accept at most 1,000 items.")
            for item in media_ids:
                self.resolve(client_id, item)
            command["media_ids"] = media_ids
        if index is not None:
            index = int(index)
            if index < 0 or media_ids and index >= len(media_ids):
                raise ValueError("Choose an item in the playback queue.")
            command["index"] = index
        for key, value, maximum in (("position", position, 8640000), ("volume", volume, 1)):
            if value is not None:
                command[key] = bounded_number(value, maximum)
        if shuffle is not None:
            command["shuffle"] = bool(shuffle)
        if repeat is not None:
            if repeat not in {"off", "one", "all"}:
                raise ValueError("Choose a supported repeat mode.")
            command["repeat"] = repeat
        return command

    def actor_session(self, actor):
        grant = self.agent.access.grant(actor)
        with self.lock:
            row = self.db.execute("SELECT * FROM media_sessions WHERE actor=?", (actor,)).fetchone()
        if row is None or row["client"] not in grant.clients:
            raise ValueError("Open Chat from the Media player to attach this discussion.")
        self.agent.target(actor, row["client"])
        if time.time() - row["updated"] > 90:
            raise ValueError("The attached player is offline. Reopen its Media view.")
        return row

    def actor_context(self, actor):
        try:
            session = self.actor_session(actor)
        except (ValueError, PermissionError):
            return None
        state = json.loads(session["body"])
        result = {
            key: state[key]
            for key in ("position", "duration", "paused", "shuffle", "repeat", "context")
        }
        browsing = state.get("context") or {}
        result["context"] = {
            key: browsing[key]
            for key in ("kind", "view", "q", "filters", "genre", "year", "language", "playlist")
            if key in browsing
        }
        selected = browsing.get("selected_ids") or (
            [browsing["selection"]] if browsing.get("selection") else []
        )
        selected = selected[:200] if isinstance(selected, list) else []
        known = []
        for media_id in selected:
            try:
                self.record(session["client"], media_id)
                known.append(media_id)
            except ValueError:
                continue
        if known:
            selection_id = identity(session["id"] + ":browsing-selection")
            with self.lock, self.db:
                self.db.execute(
                    "INSERT OR REPLACE INTO media_selections VALUES (?,?,?,?)",
                    (selection_id, actor, session["client"], json.dumps(known)),
                )
            result["context"].update(selection_id=selection_id, selected_count=len(known))
        result["partial_preview"] = bool(browsing.get("preview_id") or browsing.get("preview"))
        if isinstance(browsing.get("preview"), dict):
            result["preview"] = {
                key: browsing["preview"][key]
                for key in ("verified_bytes", "total_bytes")
                if key in browsing["preview"]
            }
        result["client_id"] = session["client"]
        result["queue_count"] = len(state["queue"])
        if state.get("track_request"):
            result["track_request"] = {
                key: state["track_request"][key]
                for key in ("status", "error", "preferences")
                if key in state["track_request"]
            }
        if state["current_id"]:
            try:
                item = self.row(self.record(session["client"], state["current_id"]))
            except ValueError:
                result["current_unavailable"] = True
                return result
            result["current"] = {
                key: item[key]
                for key in (
                    "title",
                    "release",
                    "kind",
                    "artist",
                    "album",
                    "series",
                    "season",
                    "episode",
                    "year",
                    "available",
                )
            }
        return result

    @staticmethod
    def preview_path_matches(expected, actual):
        expected, actual = expected.absolute(), actual.absolute()
        return expected == actual or (
            actual.suffix.lower() == ".!qb" and expected == actual.with_suffix("")
        )

    def preview_window(self, client_id, identifier, torrent_hash):
        path, size, piece_size, pieces = self.preview_pieces(client_id, identifier, torrent_hash)
        count = 0
        for done in pieces:
            if not done:
                break
            count += 1
        verified = min(size, count * piece_size, path.stat().st_size)
        if verified <= 0:
            raise ValueError(
                "The start of this file is not downloaded yet. Wait and refresh preview."
            )
        return path, verified, size

    def preview_map(self, client_id, preview_id):
        """The live piece map of an open preview: which pieces qBittorrent has verified, so
        the player can read the file as it downloads."""
        with self.lock:
            preview = self.previews.get(preview_id)
        if preview is None or preview["client"] != client_id:
            raise ValueError("Preview expired. Select Preview downloaded portion again.")
        _, size, piece_size, pieces = self.preview_pieces(
            client_id, preview["item"], preview["hash"]
        )
        return size, piece_size, pieces

    def preview_pieces(self, client_id, identifier, torrent_hash):
        """The file and its verified pieces, once qBittorrent proves their offsets."""
        setup = self.setup(client_id)
        if setup.settings.client not in ("qbittorrent", "builtin"):
            raise ValueError(
                "Partial preview requires a confirmed qBittorrent sequential download."
            )
        record = self.record(client_id, identifier)
        path = self.checked_path(client_id, record["path"], record["folder"])
        client = setup.client()
        reader = getattr(client, "media_preview_state", None)
        if reader is None:
            raise ValueError("This Torrent Client cannot prove a safe partial preview.")
        state = reader(torrent_hash)
        if not state.get("sequential") or "checking" in state.get("state", "").lower():
            raise ValueError(
                "Enable sequential download in qBittorrent and finish its hash check first."
            )
        files = state.get("files") or []
        if len(files) != 1:
            raise ValueError(
                "Partial preview currently supports single-file torrents only. "
                "Multi-file offsets are unproven."
            )
        file = files[0]
        size, piece_size = int(file["size"]), int(state.get("piece_size") or 0)
        if size <= 0 or piece_size <= 0 or file.get("piece_range") != [0, (size - 1) // piece_size]:
            raise ValueError("qBittorrent did not prove this file's piece offsets.")
        # Match the live file layout to the exact registered local file before reading bytes.
        torrent = client.torrent(torrent_hash, with_files=False)
        if torrent is None:
            raise ValueError("Torrent is no longer present in qBittorrent.")
        from torrentlinker.paths import PathMapper

        mapper = PathMapper(setup.settings.path_mappings)
        expected = Path(mapper.to_local(str(torrent.save_path))) / str(file["name"])
        if not self.preview_path_matches(expected, path):
            raise ValueError("The torrent's file layout no longer matches this local media.")
        pieces = state.get("piece_states") or []
        if len(pieces) != (size + piece_size - 1) // piece_size:
            raise ValueError("qBittorrent returned an incomplete piece map.")
        return path, size, piece_size, [piece == 2 for piece in pieces]

    def create_preview(self, client_id, identifier, *, account=OWNER):
        from torrentlinker.paths import PathMapper

        setup = self.setup(client_id)
        record = self.record(client_id, identifier)
        path = Path(record["path"]).absolute()
        mapper = PathMapper(setup.settings.path_mappings)
        target = self.agent.for_client(client_id)
        torrent_hash = ""
        for torrent in target.observed:
            root = Path(mapper.to_local(str(torrent.save_path)))
            candidates = torrent.files or {torrent.name: 0}
            if any(self.preview_path_matches(root / name, path) for name in candidates):
                torrent_hash = torrent.hash
                break
        if not torrent_hash:
            raise ValueError("Refresh Media to identify this qBittorrent download first.")
        _, verified, size = self.preview_window(client_id, identifier, torrent_hash)
        preview_id = uuid4().hex
        with self.lock:
            # Each attempt has a fixed prefix. It never grows implicitly.
            self.previews[preview_id] = {
                "client": client_id,
                "item": identifier,
                "account": account,
                "hash": torrent_hash,
                "bytes": verified,
                "created": time.time(),
            }
            while len(self.previews) > 100:
                self.previews.pop(next(iter(self.previews)))
        return {
            "preview_id": preview_id,
            "verified_bytes": verified,
            "total_bytes": size,
            "progress": verified / size,
            "label": "Preview of downloaded portion",
            "note": "Fixed verified prefix. Refresh preview as the download progresses. "
            "Formats needing the missing end of the file may not play yet.",
        }

    def preview_owner(self, preview_id) -> tuple[str, str, str] | None:
        """The client, item and account of an open preview."""
        with self.lock:
            preview = self.previews.get(preview_id)
        return (preview["client"], preview["item"], preview["account"]) if preview else None

    def preview_source(self, client_id, preview_id):
        with self.lock:
            preview = self.previews.get(preview_id)
        if (
            preview is None
            or preview["client"] != client_id
            or time.time() - preview["created"] > 14400
        ):
            raise ValueError("Preview expired. Select Preview downloaded portion again.")
        path, verified, _ = self.preview_window(client_id, preview["item"], preview["hash"])
        if verified < preview["bytes"]:
            raise ValueError("Downloaded pieces changed. Wait and refresh preview.")
        return path, preview["bytes"]

    def close_preview(self, client_id, preview_id):
        with self.lock:
            preview = self.previews.get(preview_id)
            if preview and preview["client"] == client_id:
                del self.previews[preview_id]
        return {"ok": True}

    def _video_device_ids(self) -> list[str]:
        with self.lock:
            row = self.db.execute(
                "SELECT body FROM media_options WHERE key='playback-gpus'"
            ).fetchone()
        return json.loads(row[0]) if row else []

    def video_devices(self):
        from torrentlinker.media_hardware import video_devices

        enabled = self._video_device_ids()
        return (
            tuple(device for device in video_devices() if device.id in enabled) if enabled else ()
        )

    def video_processing(self, enabled: list[str] | None = None) -> dict:
        from torrentlinker.media_hardware import video_devices

        devices = video_devices()
        if enabled is not None:
            if not isinstance(enabled, list) or not all(isinstance(s, str) for s in enabled):
                raise ValueError("Invalid video devices.")
            if set(enabled) - {device.id for device in devices}:
                raise ValueError("This video device is unavailable on the playback server.")
            with self.lock, self.db:
                self.db.execute(
                    "INSERT OR REPLACE INTO media_options VALUES ('playback-gpus',?)",
                    (json.dumps(sorted(set(enabled))),),
                )
        selected = self._video_device_ids()
        return {
            "devices": [{"id": d.id, "name": d.name, "enabled": d.id in selected} for d in devices]
        }

    def close(self):
        """Release application-owned state after workers and players have stopped."""
        with self.lock:
            if getattr(self, "closed", False):
                return
            self.closed = True
            self.previews.clear()
            self.observations.clear()
            self.db.close()
