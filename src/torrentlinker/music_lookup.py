"""What the music of the Library is: its albums looked up on MusicBrainz, then Discogs (#46).

Off until the Owner turns it on, since it sends artist and album names. Only the albums of the
Library are looked up, one at a time in the background, each once: the answer is kept with a
signature of the album's files, so a rescan asks again for new and changed albums alone, and a
restart goes on where it stopped.

An album is the files of one folder with one album tag; the folders of its discs are joined.
It is looked up in this order:

1. the MusicBrainz id a tagger such as Picard wrote in the files;
2. with a Discogs token, the Discogs number an image of the folder is named after;
3. MusicBrainz, by artist and album;
4. with a Discogs token, by the catalogue number in the folder's name, then by name.

It is `found` only when its tracklist agrees (`music_compare.verdict`). An uncertain one is
`unsure` and waits for the Owner in Médias; nothing near is `unknown`. An overloaded service
is none of these: the album keeps waiting.

MusicBrainz data is CC0 and its tracklist is stored. Of a Discogs record only the number, the
Owner's choice and the two track counts are, and the rest is read again when shown (its terms:
see `torrentlinker.discogs`). The files themselves are never changed.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
from collections import Counter, OrderedDict
from collections.abc import Callable, Iterable
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from torrentlinker import net
from torrentlinker.discogs import BadToken, Discogs
from torrentlinker.domain import ContentKind
from torrentlinker.music_compare import (
    Track,
    candidates,
    compare,
    counted,
    counts,
    disc_of,
    title_key,
    verdict,
    words,
)
from torrentlinker.musicbrainz import USER_AGENT, Busy, MusicBrainz

log = logging.getLogger(__name__)

TOKEN = "discogs-token"
IGNORED = ["Samples", "Drum Kits"]
IMAGES = {".jpg", ".jpeg", ".png", ".webp"}
MBID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")
# "133346-1082770371.jpg" and "R-858198-1166179912.jpeg": images saved from a Discogs record.
_DISCOGS_IMAGE = re.compile(r"(?:R-)?(\d{2,9})-\d{6,}(?:\D.*)?$", re.IGNORECASE)
_BRACKETED = re.compile(r"[\[(]([^\])]{3,24})[\])]")
_IMAGE_HOSTS = ("discogs.com", "coverartarchive.org", "archive.org")
FIRST_WAIT, LONGEST_WAIT = 60.0, 900.0  # seconds between two tries of an overloaded service
KEPT = 5 * 3600.0  # an answer shown from memory: under the six hours Discogs allows


def _identity(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def file_ids(path: Path) -> tuple[str, int]:
    """(MusicBrainz release id, disc number) from a file's tags; ("", 1) when it has none."""
    import mutagen

    try:
        audio = mutagen.File(path, easy=True)
        tags: Any = (audio.tags if audio else None) or {}

        def text(key: str) -> str:
            value = tags.get(key)
            return str(value[0] if isinstance(value, list | tuple) and value else value or "")

        mbid = text("musicbrainz_albumid").strip().lower()
        disc = text("discnumber").partition("/")[0].strip()
    except Exception:  # noqa: BLE001 - a damaged file or an odd container says nothing
        return "", 1
    return mbid if MBID.fullmatch(mbid) else "", int(disc) if disc.isdigit() and int(disc) else 1


class Album:
    """The files of one album of the Library."""

    def __init__(self, identifier: str, folder: str, title: str) -> None:
        self.id, self.folder, self.title = identifier, folder, title
        self.files: list[dict[str, Any]] = []

    @property
    def artist(self) -> str:
        """The artist most of the files name; "" for a compilation."""
        names = Counter(f["artist"] for f in self.files if f["artist"])
        if not names:
            return ""
        name, times = names.most_common(1)[0]
        return name if times * 5 >= len(self.files) * 3 else ""

    @property
    def year(self) -> str:
        years = Counter(f["year"] for f in self.files if f["year"])
        return years.most_common(1)[0][0] if years else ""

    @property
    def signature(self) -> str:
        return _identity(
            "|".join(sorted(f"{f['id']}:{f['size']}:{f['modified']}" for f in self.files))
        )

    @property
    def folders(self) -> list[Path]:
        return sorted({Path(f["path"]).parent for f in self.files})

    def tracks(self, discs: dict[str, int] | None = None) -> list[Track]:
        """The files in order. The same track in two formats counts once."""
        found, seen = [], set()
        numbers = counted([f["title"] for f in self.files])
        for position, f in enumerate(self.files):
            disc = f["disc"] or (discs or {}).get(f["id"], 1)
            key = (disc, f["track"], title_key(f["title"]))
            if key not in seen:
                seen.add(key)
                number = f["track"] or (numbers[position] if numbers else 0)
                seconds = round(f["seconds"] or 0)
                found.append(Track(f["id"], f["title"], number, disc, seconds, bool(numbers)))
        return sorted(found, key=lambda t: (t.disc, t.number, t.title))

    def images(self) -> list[Path]:
        """The images beside the files that can show the album: not the thumbnails players write."""
        found = []
        for folder in self.folders:
            try:
                entries = sorted(folder.iterdir())
            except OSError:
                continue
            for entry in entries:
                if entry.suffix.lower() not in IMAGES or entry.name.startswith((".", "AlbumArt")):
                    continue
                try:
                    if not entry.is_symlink() and 8_000 < entry.stat().st_size < 12_000_000:
                        found.append(entry)
                except OSError:
                    continue
        return found[:24]


def albums_of(files: Iterable[dict[str, Any]], roots: Iterable[str]) -> dict[str, Album]:
    """The albums these files make.

    Loose tracks are not albums: a single file, or one or two titles among many others in a
    folder of downloads. Untagged files make one only when they last like songs, since folders
    of samples hold thousands of short ones."""
    grouped: dict[tuple[str, str], Album] = {}
    tops = {str(Path(r)) for r in roots}
    for f in files:
        folder = Path(f["path"]).parent
        disc = 0
        parent, mark = disc_of(folder.name)
        if re.fullmatch(r"(?:cd|dis[ck]|disque)[ ._-]*\d{1,2}", folder.name, re.IGNORECASE):
            disc, home = int(re.sub(r"\D", "", folder.name)), folder.parent
        elif mark and str(folder) not in tops:
            disc, home = mark, folder.with_name(parent or folder.name)
        else:
            home = folder
        title, marked = disc_of(f["album"])
        disc = disc or marked
        key = (str(home), words(title))
        album = grouped.setdefault(key, Album(_identity(f"{key[0]}|{key[1]}"), key[0], title))
        album.files.append({**f, "disc": disc})
    per_folder = Counter(a.folder for a in grouped.values())
    kept = {}
    for album in grouped.values():
        size = len(album.files)
        if size < 2 or (per_folder[album.folder] > 3 and size < 4):
            continue
        if not words(album.title):
            lengths = sorted(f["seconds"] or 0 for f in album.files)
            if album.folder in tops or not 4 <= size <= 60 or lengths[size // 2] < 60:
                continue
        kept[album.id] = album
    return kept


class MusicLookup:
    def __init__(self, media: Any, clock: Callable[[], float] = time.time) -> None:
        self.media, self.clock = media, clock
        self.db, self.lock = media.db, media.lock
        # Factories: tests put fakes here, so nothing reaches the network.
        self.musicbrainz: Callable[[], Any] = MusicBrainz
        self.discogs: Callable[[str], Any] = Discogs
        self.fetch: Callable[[str], bytes] = _download
        self.wake = threading.Event()
        self.busy = ""  # the service that does not answer, while it does not
        self.refused = ""  # the token Discogs refused, not to ask with it again
        self._wait = 0.0
        self._discogs: Any = None
        self._musicbrainz: Any = None
        self._albums: tuple[Any, dict[str, Album]] | None = None
        self._totals: tuple[Any, dict[str, Any]] | None = None
        self._version = 0
        self._shown: OrderedDict[str, tuple[float, list[dict[str, Any]]]] = OrderedDict()
        self._images: dict[str, Path | str] = {}
        self._pixels: OrderedDict[str, tuple[float, bytes]] = OrderedDict()
        with self.lock, self.db:
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS music_lookup (album TEXT PRIMARY KEY, signature TEXT, "
                "state TEXT, tried REAL, body TEXT)"
            )

    # -- Settings ----------------------------------------------------------------------------

    def config(self) -> dict[str, Any]:
        with self.lock:
            row = self.db.execute(
                "SELECT body FROM media_options WHERE key='music-lookup'"
            ).fetchone()
        saved = json.loads(row["body"]) if row else {}
        return {
            "on": bool(saved.get("on")), "paused": bool(saved.get("paused")),
            "ignored": list(saved.get("ignored", IGNORED)),
        }  # fmt: skip

    def save_config(self, **changes: Any) -> None:
        config = self.config()
        if "ignored" in changes:
            names = [str(n).strip() for n in changes.pop("ignored") if str(n).strip()]
            config["ignored"] = list({n.casefold(): n for n in names}.values())
        config.update({k: bool(v) for k, v in changes.items() if k in ("on", "paused")})
        with self.lock, self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO media_options VALUES ('music-lookup', ?)",
                (json.dumps(config),),
            )
        self._changed()
        self.wake.set()

    def token(self) -> str:
        return str(self.media.agent.setup.secrets.get(TOKEN) or "")

    def save_token(self, token: str) -> None:
        """Keep a token Discogs accepts. The albums nothing knew are looked up again with it."""
        token = token.strip()
        if token:
            try:
                self.discogs(token).check()
            except Busy as error:
                raise ValueError(f"{error} Try again in a moment.") from error
        self.media.agent.setup.secrets.update({TOKEN: token})
        self.refused, self._discogs = "", None
        if token:
            with self.lock, self.db:
                rows = self.db.execute(
                    "SELECT album, body FROM music_lookup WHERE state='unknown'"
                ).fetchall()
                for row in rows:
                    body = json.loads(row["body"])
                    if not body.get("chosen") and not body.get("discogs"):
                        self.db.execute("DELETE FROM music_lookup WHERE album=?", (row["album"],))
        self._changed()
        self.wake.set()

    def _brainz(self) -> Any:
        if self._musicbrainz is None:
            self._musicbrainz = self.musicbrainz()
        return self._musicbrainz

    def _records(self) -> Any:
        """The Discogs client, None without a token it accepts."""
        token = self.token()
        if not token or token == self.refused:
            return None
        if self._discogs is None or getattr(self._discogs, "token", token) != token:
            self._discogs = self.discogs(token)
        return self._discogs

    # -- The Library -------------------------------------------------------------------------

    def _changed(self) -> None:
        self._version += 1

    def _music_revision(self) -> tuple[Any, ...]:
        with self.media.reading() as db:
            row = db.execute(
                "SELECT count(*), coalesce(sum(size),0), coalesce(sum(modified % 1000003),0), "
                "coalesce(sum(length(path)),0) FROM media_items WHERE c_kind='music'"
            ).fetchone()
        return tuple(row)

    def _roots(self) -> tuple[set[str], set[str]]:
        """The Library Folders of every client, and those whose music is never looked up."""
        kept: set[str] = set()
        adult: set[str] = set()
        settings = self.media.agent.setup.settings
        for profile in settings.client_profiles:
            for folder in self.media.setup(profile.id).settings.library_folders:
                path = str(folder.path.absolute())
                (adult if folder.kind is ContentKind.ADULT else kept).add(path)
        return kept, adult

    def albums(self) -> dict[str, Album]:
        """The albums of the Library that may be looked up, outside the skipped folders."""
        ignored = {n.casefold().strip("/") for n in self.config()["ignored"]}
        roots, _ = self._roots()
        key = (self._music_revision(), frozenset(ignored), frozenset(roots))
        if self._albums and self._albums[0] == key:
            return self._albums[1]
        with self.media.reading() as db:
            rows = db.execute(
                "SELECT id, path, folder, size, modified, "
                "json_extract(body,'$.title') AS title, c_artist AS artist, c_album AS album, "
                "c_album_id AS card, c_year AS year, json_extract(body,'$.track') AS track, "
                "json_extract(body,'$.duration') AS seconds "
                "FROM media_items WHERE c_kind='music' GROUP BY id ORDER BY path"
            ).fetchall()
        files = []
        for row in rows:
            if row["folder"] not in roots:
                continue
            inside = row["path"][len(row["folder"]) :].casefold().strip("/")
            names = set(inside.split("/")[:-1]) | {Path(row["folder"]).name.casefold()}
            if names & ignored or any("/" in n and inside.startswith(n + "/") for n in ignored):
                continue
            files.append({
                **dict(row), "track": int(row["track"] or 0), "artist": row["artist"] or "",
                "album": row["album"] or "", "year": row["year"] or "",
                "title": row["title"] or "", "card": row["card"] or row["id"],
            })  # fmt: skip
        found = albums_of(files, roots)
        self._albums = (key, found)
        return found

    def _saved(self) -> dict[str, dict[str, Any]]:
        with self.media.reading() as db:
            rows = db.execute("SELECT * FROM music_lookup").fetchall()
        return {r["album"]: {**dict(r), "body": json.loads(r["body"])} for r in rows}

    def _keep(self, album: Album, state: str, body: dict[str, Any]) -> None:
        with self.lock, self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO music_lookup VALUES (?,?,?,?,?)",
                (album.id, album.signature, state, self.clock(), json.dumps(body)),
            )
        self._changed()

    # -- Looking up --------------------------------------------------------------------------

    def pending(self) -> list[Album]:
        saved = self._saved()
        return [
            a for a in self.albums().values()
            if a.id not in saved or saved[a.id]["signature"] != a.signature
        ]  # fmt: skip

    def step(self) -> float:
        """Look up the next album. Returns the seconds to wait before the one after."""
        config = self.config()
        if not config["on"] or config["paused"]:
            return 60.0
        waiting = self.pending()
        if not waiting:
            self.busy = ""
            return 60.0
        album = waiting[0]
        previous = self._saved().get(album.id)
        try:
            self._look_up(album, previous["body"] if previous else {})
        except Busy as error:
            self.busy = str(error).split(" ")[0]
            self._wait = min(LONGEST_WAIT, self._wait * 2 or FIRST_WAIT)
            return self._wait
        except Exception:  # noqa: BLE001 - one album nobody can read must not stop the others
            log.exception("An album could not be looked up.")
            self._keep(album, "unknown", {"failed": True})
        self.busy, self._wait = "", 0.0
        return 0.0

    def run(self, stop: threading.Event) -> None:
        """The background worker, until `stop`."""
        while not stop.is_set():
            try:
                wait = self.step()
            except Exception:  # noqa: BLE001 - e.g. the database is being replaced by a restore
                log.warning("The music lookup will try again.", exc_info=True)
                wait = 300.0
            if wait:
                self.wake.wait(wait)
                self.wake.clear()

    def _look_up(self, album: Album, before: dict[str, Any]) -> None:
        ids = {f["id"]: file_ids(Path(f["path"])) for f in album.files}
        discs = {item: disc for item, (_, disc) in ids.items() if disc > 1}
        mine = album.tracks(discs)
        kept = before.get("match") or {}
        if kept.get("tracks"):  # MusicBrainz, known already: the files alone changed
            rows = compare(mine, kept["tracks"])
            if before.get("chosen") or not counts(rows)["extra"]:
                return self._found(album, kept, rows, discs, chosen=bool(before.get("chosen")))
        elif kept and before.get("chosen"):
            again = self._edition(kept["source"], kept["id"])
            if again:
                rows = compare(mine, again["tracks"])
                return self._found(album, again, rows, discs, chosen=True)
        elif before.get("chosen"):  # "none of these" still holds
            return self._keep(album, "unknown", {"chosen": True, "discs": discs})
        written = Counter(mbid for mbid, _ in ids.values() if mbid)
        if written and written.most_common(1)[0][1] * 2 > len(ids):
            named = self._brainz().release(written.most_common(1)[0][0])
            if named and named["tracks"]:
                return self._found(album, named, compare(mine, named["tracks"]), discs)
        pool: list[dict[str, Any]] = []
        records = self._records()
        found: list[dict[str, Any]] = []
        sources = [self._by_name]
        if records is not None:
            sources = [self._by_image, self._by_name, self._by_record]
        for source in sources:
            fresh = source(album)
            if not fresh:
                continue
            pool += fresh
            found = self._ranked(album, mine, pool)
            state, _ = verdict(mine, album.artist, album.title, found)
            if state == "found":
                return self._found(album, found[0], found[0]["rows"], discs)
        state, why = verdict(mine, album.artist, album.title, found)
        body: dict[str, Any] = {"discogs": records is not None, "discs": discs}
        if state == "unsure":
            body.update(why=why, candidates=[_remembered(c) for c in found[:6]])
            self._show(album.id, found[:6])
        self._keep(album, state, body)
        return None

    def _found(
        self, album: Album, match: dict[str, Any], rows: list[dict[str, Any]],
        discs: dict[str, int], *, chosen: bool = False,
    ) -> None:  # fmt: skip
        body = {
            "match": _remembered(match), "discs": discs, "chosen": chosen,
            **counts(rows), "discogs": True,
        }  # fmt: skip
        self._keep(album, "found", body)
        if match["source"] == "MusicBrainz":
            self._cover(album, match)

    def _ranked(
        self, album: Album, mine: list[Track], editions: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        text = " ".join([Path(album.folder).name, *(p.name for p in album.folders), album.title])
        return candidates(mine, editions, text, " ".join(_image_numbers(album)))

    def _with_discogs(self, ask: Callable[[Any], Any], otherwise: Any) -> Any:
        records = self._records()
        if records is None:
            return otherwise
        try:
            return ask(records)
        except BadToken:
            self.refused = self.token()
            return otherwise

    def _releases(self, numbers: Iterable[str]) -> list[dict[str, Any]]:
        return self._with_discogs(
            lambda d: [r for n in dict.fromkeys(numbers) if (r := d.release(n))], []
        )

    def _by_image(self, album: Album) -> list[dict[str, Any]]:
        return self._releases(_image_numbers(album)[:2])

    def _by_name(self, album: Album) -> list[dict[str, Any]]:
        client = self._brainz()
        title = album.title
        if words(title):
            plain = re.sub(r"[\[(].*?[\])]", " ", title).strip() or title
            groups = client.groups(plain, album.artist)
            if not groups and album.artist:
                groups = client.words(f"{plain} {album.artist}")
            if not groups and album.artist:
                # "30 Seconds to Mars" is "Thirty Seconds to Mars" there: the title alone, and
                # the track titles decide.
                groups = client.groups(plain)
        else:
            groups = client.words(_folder_words(album))
        # The two closest titles: each costs a request.
        return [e for g in groups[:2] for e in client.editions(g)]

    def _by_record(self, album: Album) -> list[dict[str, Any]]:
        def numbers(d: Any) -> list[str]:
            found: list[str] = []
            for number in _catalogue_numbers(album):
                found += d.search(3, catno=number)
            if words(album.title) and album.artist and not found:
                found = d.search(4, artist=album.artist, release_title=album.title)
            return found or d.search(4, q=_folder_words(album))

        return self._releases(self._with_discogs(numbers, [])[:6])

    def _edition(self, source: str, identifier: str) -> dict[str, Any] | None:
        if source == "Discogs":
            return next(iter(self._releases([identifier])), None)
        found: dict[str, Any] | None = self._brainz().release(identifier)
        return found

    def _cover(self, album: Album, match: dict[str, Any]) -> None:
        """Give the files that show no picture the front cover of the album."""
        bare = [f["id"] for f in album.files]
        with self.lock:
            rows = self.db.execute(
                "SELECT client, id, body FROM media_items "
                f"WHERE id IN ({','.join('?' * len(bare))})",
                bare,
            ).fetchall()
        rows = [r for r in rows if not json.loads(r["body"]).get("artwork")]
        if not rows:
            return
        try:
            data = self.fetch(f"https://coverartarchive.org/release/{match['id']}/front-500")
            asset = self.media.cache_artwork(data)
        except Exception:  # noqa: BLE001 - no cover, or none now: the album is recognised anyway
            return
        with self.lock, self.db:
            for row in rows:
                body = {**json.loads(row["body"]), "artwork": asset}
                self.db.execute(
                    "UPDATE media_items SET body=? WHERE client=? AND id=? AND body=?",
                    (json.dumps(body), row["client"], row["id"], row["body"]),
                )

    # -- What the screens show ---------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        config, token = self.config(), self.token()
        states: Counter[str] = Counter()
        total = 0
        if config["on"]:
            albums, saved = self.albums(), self._saved()
            total = len(albums)
            states = Counter(
                saved[a.id]["state"] for a in albums.values()
                if a.id in saved and saved[a.id]["signature"] == a.signature
            )  # fmt: skip
        return {
            **config, "total": total, "done": sum(states.values()),
            "found": states["found"], "unsure": states["unsure"], "unknown": states["unknown"],
            "busy": self.busy if config["on"] else "",
            "discogs_token": f"…{token[-4:]}" if token else "",
            "discogs_refused": bool(token) and token == self.refused,
        }  # fmt: skip

    def totals(self) -> dict[str, tuple[int, int]]:
        """For each Médias card of an album with missing tracks, what it has and the total.

        Médias shows the discs of an album, or the artists of a compilation, as cards of their
        own. Each disc counts its own tracks; cards that share a disc are left unmarked."""
        if not self.config()["on"]:
            return {}
        key = (self._version, self._music_revision())
        if self._totals and self._totals[0] == key:
            return self._totals[1]
        saved, found = self._saved(), {}
        for album in self.albums().values():
            entry = saved.get(album.id)
            if not entry or entry["state"] != "found" or not entry["body"].get("missing"):
                continue
            body = entry["body"]
            cards = {f["card"] for f in album.files}
            if len(cards) == 1:
                found[cards.pop()] = (body["matched"], body["total"])
            elif tracks := body["match"].get("tracks"):
                rows = compare(album.tracks(body.get("discs")), tracks)
                for card, own in _by_card(album, rows).items():
                    if own["missing"]:
                        found[card] = (own["matched"], own["total"])
        self._totals = (key, found)
        return found

    def _album_of(self, item: str) -> Album | None:
        return next(
            (a for a in self.albums().values() if any(f["id"] == item for f in a.files)), None
        )

    def tracklist(self, item: str) -> dict[str, Any]:
        """The full tracklist of the album this file belongs to, {} when it is not recognised."""
        album = self._album_of(item) if self.config()["on"] else None
        entry = self._saved().get(album.id) if album else None
        if album is None or entry is None or entry["state"] != "found":
            return {}
        match = entry["body"]["match"]
        if match["source"] == "Discogs":  # read again: its data is not kept
            try:
                match = self._edition("Discogs", match["id"]) or {}
            except Busy:
                match = {}
            if not match:
                return {}
        rows = compare(album.tracks(entry["body"].get("discs")), match["tracks"])
        card = next(f["card"] for f in album.files if f["id"] == item)
        own = _by_card(album, rows).get(card)
        if own is None:
            return {}
        return {
            "album": album.id, "missing": own["missing"], "source": match["source"],
            "record": match["id"], "format": match["format"], "year": match["year"],
            "catno": match["catno"],
            "tracks": [{
                "number": r["number"], "disc": r["disc"], "title": r["mine"] or r["title"],
                "duration": r["mine_seconds"] or r["seconds"], "media_id": r["item"],
            } for r in own["rows"]],
        }  # fmt: skip

    def groups(self) -> set[str]:
        """The MusicBrainz release groups the Library holds."""
        if not self.config()["on"]:
            return set()
        held = self.albums()
        return {
            r["body"]["match"]["group"] for k, r in self._saved().items()
            if k in held and r["state"] == "found" and r["body"]["match"].get("group")
        }  # fmt: skip

    # -- « À vérifier » ----------------------------------------------------------------------

    def to_check(self) -> list[dict[str, Any]]:
        """The albums waiting for the Owner, those sent back by hand first."""
        if not self.config()["on"]:
            return []
        saved = self._saved()
        found = [
            (a, saved[a.id]) for a in self.albums().values()
            if a.id in saved and saved[a.id]["state"] == "unsure"
        ]  # fmt: skip
        found.sort(key=lambda pair: (pair[1]["body"].get("why") != "reopened", pair[0].folder))
        return [{
            "id": album.id, "folder": self._shown_folder(album), "artist": album.artist,
            "album": album.title, "year": album.year, "count": len(album.tracks()),
            "why": entry["body"].get("why", "numbers"),
        } for album, entry in found]  # fmt: skip

    @staticmethod
    def _shown_folder(album: Album) -> str:
        root = Path(album.files[0]["folder"])
        return str(Path(album.folder).relative_to(root.parent))

    def _asked(self, identifier: str) -> tuple[Album, dict[str, Any]]:
        album, entry = self.albums().get(identifier), self._saved().get(identifier)
        if album is None or entry is None:
            raise KeyError(identifier)
        return album, entry

    def _show(self, identifier: str, found: list[dict[str, Any]]) -> None:
        self._shown[identifier] = (time.monotonic(), found)
        self._shown.move_to_end(identifier)
        while len(self._shown) > 60:
            self._shown.popitem(last=False)

    def possible(self, identifier: str) -> dict[str, Any]:
        """The albums this one may be, with the titles side by side and the pictures."""
        album, entry = self._asked(identifier)
        kept = self._shown.get(identifier)
        if kept and time.monotonic() - kept[0] < KEPT:
            found = kept[1]
        else:
            editions = [
                c if c.get("tracks") else self._edition(c["source"], c["id"])
                for c in entry["body"].get("candidates", [])
            ]
            if entry["body"].get("why") == "reopened":
                editions += self._by_name(album) or self._by_record(album)
            mine = album.tracks(entry["body"].get("discs"))
            found = self._ranked(album, mine, [e for e in editions if e])[:6]
            self._show(identifier, found)
        return {
            "images": [self._picture(p) for p in album.images()[:2]],
            "candidates": [self._public(c) for c in found],
        }

    def find(self, identifier: str, query: str) -> list[dict[str, Any]]:
        """The Owner's own search for this album: MusicBrainz, and Discogs with a token."""
        album, entry = self._asked(identifier)
        client = self._brainz()
        editions, busy = [], None
        try:
            editions = [e for g in client.words(query, 3) for e in client.editions(g)]
        except Busy as error:
            busy = error
        numbers = self._with_discogs(
            lambda d: (d.search(3, catno=query) if any(c.isdigit() for c in query) else [])
            + d.search(4, q=query), []
        )  # fmt: skip
        editions += self._releases(numbers[:5])
        if busy and not editions:
            raise busy
        mine = album.tracks(entry["body"].get("discs"))
        found = self._ranked(album, mine, editions)[:6]
        known = self._shown.get(identifier, (0.0, []))[1]
        ids = {c["id"] for c in found}
        self._show(identifier, found + [c for c in known if c["id"] not in ids])
        return [self._public(c) for c in found]

    def choose(self, identifier: str, choice: str | None) -> None:
        """The Owner's answer: this edition, or None for none of these."""
        album, entry = self._asked(identifier)
        discs = entry["body"].get("discs") or {}
        if choice is None:
            self._keep(album, "unknown", {"chosen": True, "discs": discs})
            return
        shown = self._shown.get(identifier, (0.0, []))[1]
        picked = next((c for c in shown if c["id"] == choice), None)
        if picked is None:
            source = "MusicBrainz" if MBID.fullmatch(choice) else "Discogs"
            if source == "Discogs" and not choice.isdigit():
                raise ValueError("Unknown album.")
            picked = self._edition(source, choice)
        if picked is None:
            raise ValueError("This album is no longer available.")
        rows = compare(album.tracks(discs), picked["tracks"])
        self._found(album, picked, rows, discs, chosen=True)

    def reopen(self, item: str) -> str:
        """Send a recognised album back to « À vérifier » for another edition."""
        album = self._album_of(item)
        entry = self._saved().get(album.id) if album else None
        if album is None or entry is None or entry["state"] != "found":
            raise KeyError(item)
        body = entry["body"]
        self._shown.pop(album.id, None)
        self._keep(album, "unsure", {
            "why": "reopened", "candidates": [body["match"]], "discs": body.get("discs") or {},
        })  # fmt: skip
        return album.id

    # -- Pictures ----------------------------------------------------------------------------

    def _public(self, found: dict[str, Any]) -> dict[str, Any]:
        """A candidate as the screen draws it. Pictures are this app's own addresses: the page
        may load no other, and a Discogs image keeps its signed address on the server."""
        pictures = found["pictures"]
        if found["source"] == "MusicBrainz":
            base = f"https://coverartarchive.org/release/{found['id']}"
            pictures = [f"{base}/front-500"]
        return {
            **{k: found[k] for k in (
                "source", "id", "title", "artist", "country", "label", "catno", "year", "format",
                "pressings", "in_folder", "in_image", "total", "matched", "missing", "extra",
            )},
            "sources": found["sources"], "images": [self._picture(p) for p in pictures],
            "rows": [{k: v for k, v in r.items() if k != "item"} for r in found["rows"]],
        }  # fmt: skip

    def _picture(self, where: Path | str) -> str:
        key = _identity(str(where))
        if len(self._images) > 5000:
            self._images.clear()
        self._images[key] = where
        return f"api/music/lookup/picture/{key}"

    def picture(self, key: str) -> bytes:
        """One of the pictures named above, as a JPEG of at most 600 pixels. KeyError when it
        is not one of them, or when there is none."""
        kept = self._pixels.get(key)
        if kept and time.monotonic() - kept[0] < KEPT:
            return kept[1]
        where = self._images[key]
        try:
            data = where.read_bytes() if isinstance(where, Path) else self.fetch(where)
            shown = _jpeg(data)
        except Exception as error:  # noqa: BLE001 - no cover, or not an image
            raise KeyError(key) from error
        self._pixels[key] = (time.monotonic(), shown)
        while len(self._pixels) > 200:
            self._pixels.popitem(last=False)
        return shown


def _remembered(found: dict[str, Any]) -> dict[str, Any]:
    """What is stored of an edition: all of MusicBrainz's (CC0), a Discogs record's number."""
    if found["source"] == "Discogs":
        return {"source": "Discogs", "id": found["id"]}
    return {k: found[k] for k in (
        "source", "id", "group", "title", "artist", "artist_ids", "country", "label", "catno",
        "year", "format", "tracks", "pictures",
    )}  # fmt: skip


def _by_card(album: Album, rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """The rows of each Médias card of the album: all of them for its only card, else those of
    the discs it alone holds."""
    cards = {f["id"]: f["card"] for f in album.files}
    if len(set(cards.values())) == 1:
        return {next(iter(cards.values())): {"rows": rows, **counts(rows)}}
    holders: dict[int, set[str]] = {}
    for row in rows:
        if row["item"]:
            holders.setdefault(row["disc"], set()).add(cards[row["item"]])
    if any(len(held) > 1 for held in holders.values()):
        return {}
    found = {}
    for card in {c for held in holders.values() for c in held}:
        own = [r for r in rows if holders.get(r["disc"]) == {card}]
        found[card] = {"rows": own, **counts(own)}
    return found


def _image_numbers(album: Album) -> list[str]:
    found = [m[1] for p in album.images() if (m := _DISCOGS_IMAGE.match(p.stem))]
    return list(dict.fromkeys(found))


def _catalogue_numbers(album: Album) -> list[str]:
    """What the folder or the album tag gives as a catalogue number: "[NTW 23-20]", "(SX1)"."""
    texts = [p.name for p in album.folders] + [album.title]
    found = [m[1].strip() for t in texts for m in _BRACKETED.finditer(t)]
    if len(album.title) <= 24 and re.search(r"[^\W\d].*\d", album.title):
        found.append(album.title)
    keep = [
        n for n in found
        if any(c.isdigit() for c in n) and not re.fullmatch(r"(?:19|20)\d\d|\d+ ?kbps|\d", n, re.I)
        and not disc_of(f"x {n}")[1]
    ]  # fmt: skip
    return list(dict.fromkeys(keep))[:2]


def _folder_words(album: Album) -> str:
    """The folder's name for a free search, without the format, the group and the year."""
    name = f"{album.artist} {album.title}" if words(album.title) else Path(album.folder).name
    name = re.sub(
        r"(?i)\b(?:19|20)\d\d\b|\b(?:flac|mp3|wav|320|v0|vinyl|vinyle|cd|web|ep|lp|kbps|fra?)\b",
        " ", name,
    )  # fmt: skip
    return " ".join(dict.fromkeys(words(name).split()))


def _jpeg(data: bytes) -> bytes:
    from PIL import Image

    with Image.open(BytesIO(data)) as picture:
        if picture.width * picture.height > 64_000_000:
            raise ValueError("Picture dimensions are too large.")
        picture.draft("RGB", (1200, 1200))
        picture.thumbnail((600, 600))
        out = BytesIO()
        picture.convert("RGB").save(out, format="JPEG", quality=85)
    return out.getvalue()


def _download(url: str) -> bytes:
    """A picture of the two services, from their own hosts only, redirects included."""
    for _ in range(5):
        parts = urlsplit(url)
        host = parts.hostname or ""
        if parts.scheme not in ("http", "https") or not any(
            host == h or host.endswith("." + h) for h in _IMAGE_HOSTS
        ):
            raise ValueError("Unexpected picture address.")
        with net.client(timeout=20, headers={"User-Agent": USER_AGENT}) as http:
            answer = http.get(url, follow_redirects=False)
        if answer.is_redirect:
            url = str(answer.next_request.url) if answer.next_request else ""
            continue
        answer.raise_for_status()
        if len(answer.content) > 12_000_000:
            raise ValueError("Picture is too large.")
        return answer.content
    raise ValueError("Too many redirects.")
