"""Auto: a download that finishes in an Auto provenance is ranged like the rest (#212, #223).

A provenance with Auto on (the default for a Download Folder, off for an old library) ranges
each release that finishes while it is on: the same move and rename as Ranger, queued as a
Tâche, to the provenance's pinned library or, for Automatique, the one the kind and the
placement rule pick. The board worker also reconciles completed releases missed by this
completion watcher, including unfinished naming in destination libraries.
"""

from __future__ import annotations

import logging
import queue
import sqlite3
import threading
import time
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from typing import Any

from guessit import guessit

from torrentlinker.archives import ArchiveError, Unpacked, unpack, unpacked
from torrentlinker.domain import LocalItem
from torrentlinker.media import VIDEO
from torrentlinker.music_organisation import AUDIO
from torrentlinker.storage_moves import refusal

MEDIA_SUFFIXES = {*VIDEO, *AUDIO, ".m4b"}
ACTOR = "Rangement automatique"
logger = logging.getLogger(__name__)


class AutoTidy:
    def __init__(
        self,
        directory: Path,
        enqueue: Callable[[str, str, list[dict[str, Any]]], Any],
        release_media: Callable[[str, str], dict] = lambda client, key: {},
        owner_of: Callable[[Path], str | None] = lambda path: None,
        kept_library: Callable[[str, dict], str] | None = None,
        unpack_on_completion: Callable[[], bool] = lambda: False,
        background: bool = True,
        completed: Callable[[str, str, str], Any] | None = None,
        enabled: Callable[[], bool] = lambda: True,
        activity=lambda: nullcontext(True),
    ):
        """`enqueue(label, actor, rows)` queues a batch of {top, prov, kind, title}."""
        self.enabled = enabled
        self.activity = activity
        self.enqueue = enqueue
        self.release_media = release_media
        self.owner_of = owner_of  # who manages a folder (a connected Sonarr or Radarr)
        # `kept_library(infohash, media)`: the library a followed title keeps, or "" (#247).
        self.kept_library = kept_library
        self.unpack_on_completion = unpack_on_completion  # the switch (#261, ADR-0007)
        # An unpack can take minutes: one worker does them one at a time, off the completion
        # loop (`background=False` runs it inline, for tests that read the result at once).
        self.background = background
        # `completed(name, state, detail)`: what became of a finished download, for the
        # Owner's webhooks (#265).
        self.completed = completed
        self._jobs: queue.Queue[tuple[str, Any, Path] | None] = queue.Queue()
        self._archive_polls: dict[str, tuple[set[Path], set[str]]] = {}
        self._pending: set[tuple[str, str]] = set()
        self._worker: threading.Thread | None = None
        self._lock = threading.RLock()
        self._db = sqlite3.connect(directory / "auto-tidy.sqlite", check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        with self._db:
            self._db.executescript(
                """
                CREATE TABLE IF NOT EXISTS seen (client TEXT, hash TEXT, PRIMARY KEY(client, hash));
                CREATE TABLE IF NOT EXISTS tidied (
                    client TEXT, hash TEXT, at REAL, state TEXT, detail TEXT,
                    PRIMARY KEY(client, hash));
                CREATE TABLE IF NOT EXISTS ownership_refusals (
                    client TEXT, hash TEXT, at REAL, detail TEXT, name TEXT,
                    PRIMARY KEY(client, hash));
                """
            )
            if "name" not in {r["name"] for r in self._db.execute("PRAGMA table_info(tidied)")}:
                self._db.execute("ALTER TABLE tidied ADD COLUMN name TEXT NOT NULL DEFAULT ''")

    def close(self) -> None:
        if self._worker is not None:
            self._jobs.put(None)
            self._worker.join(timeout=5)
        with self._lock:
            self._db.close()

    def wait(self) -> None:
        """Return once every queued unpack has ended."""
        self._jobs.join()

    def results(self) -> list[dict[str, Any]]:
        """What Auto did lately, newest first, each with the release's `name` (empty for a row
        recorded before the name was kept)."""
        with self._lock:
            rows = self._db.execute(
                "SELECT client, hash, at, state, detail, name FROM tidied UNION ALL "
                "SELECT client, hash, at, 'skipped', detail, name FROM ownership_refusals r "
                "WHERE NOT EXISTS (SELECT 1 FROM tidied t "
                "WHERE t.client=r.client AND t.hash=r.hash) "
                "ORDER BY at DESC LIMIT 50"
            ).fetchall()
        return [dict(r) for r in rows]

    def _owned(self, client_id: str, torrent, where: Path) -> bool:
        """Record who declined this completion without marking it as already tidied."""
        reason = self.owner_of(where)
        key = (client_id, torrent.hash.lower())
        with self._lock, self._db:
            if reason:
                self._db.execute(
                    "INSERT INTO ownership_refusals (client, hash, at, detail, name) "
                    "VALUES (?, ?, ?, ?, ?) ON CONFLICT(client, hash) DO UPDATE SET "
                    "at=excluded.at, detail=excluded.detail, name=excluded.name "
                    "WHERE detail != excluded.detail OR name != excluded.name",
                    (*key, time.time(), reason, torrent.name),
                )
            else:
                self._db.execute("DELETE FROM ownership_refusals WHERE client=? AND hash=?", key)
        return bool(reason)

    def poll(self, client_id: str, client, roots: list[Path]) -> list[str]:
        """Read completion from the mapped client even when no UI refresh is running."""
        return self.tick(client_id, client.torrents(with_files=False), roots, client.files)

    def retain_archive_polls(self, clients: set[str]) -> None:
        """A re-enabled client starts with its current inventory as the baseline."""
        for client_id in self._archive_polls.keys() - clients:
            del self._archive_polls[client_id]

    def tick(
        self,
        client_id: str,
        torrents,
        roots: list[Path],
        files: Callable[[str], dict[str, int]] | None = None,
    ) -> list[str]:
        """Remember what is still downloading in an Auto provenance; range what finished.
        `files(hash)` reads a finished torrent's files from its client: the snapshot the
        loop gets is read without them."""
        if not self.enabled():
            self._archive_polls.pop(client_id, None)
            return []
        watching = bool(roots) and self.unpack_on_completion()
        previous_roots, previous_hashes = self._archive_polls.get(client_id, (set(), set()))
        observed: set[str] = set()
        queued = []
        for torrent in torrents:
            infohash = torrent.hash.lower()
            if watching:
                observed.add(infohash)
            where = Path(torrent.save_path)
            root = next((r for r in roots if where == r or where.is_relative_to(r)), None)
            if root is None or "cross-seed" in torrent.tags:
                continue
            key = (client_id, infohash)
            with self._lock, self._db:
                if torrent.progress < 1:
                    if not refusal(torrent) and "check" not in torrent.state.lower():
                        self._db.execute("INSERT OR IGNORE INTO seen VALUES (?,?)", key)
                    continue
                known = self._db.execute(
                    "SELECT 1 FROM seen WHERE client=? AND hash=?", key
                ).fetchone()
                tidied = self._db.execute(
                    "SELECT 1 FROM tidied WHERE client=? AND hash=?", key
                ).fetchone()
            # A small archive can arrive and finish entirely between inventories. Only a
            # new hash in a continuously watched folder qualifies. Historical archives and
            # torrents moved from elsewhere in the same client are already in the baseline.
            fresh = watching and root in previous_roots and infohash not in previous_hashes
            if tidied or (not known and not fresh):
                continue
            if not known and not torrent.downloaded:
                continue
            if (
                refusal(torrent)
                or "check" in torrent.state.lower()
                or self._owned(client_id, torrent, where)
            ):
                if fresh:
                    observed.discard(infohash)  # reconsider when the check or ownership ends
                continue
            if not torrent.files and files is not None:
                try:
                    torrent = replace(torrent, files=files(torrent.hash))
                except Exception:  # noqa: BLE001 - a transient RPC failure: next poll
                    observed.discard(infohash)
                    continue
            if not torrent.files:
                observed.discard(infohash)
                continue
            # A stopped or queued torrent may have been seen at 0% before the client
            # checked existing archive data. Its explicit zero transfer rules out an unpack.
            if watching and torrent.downloaded == 0 and self._archive(torrent) is not None:
                with self._lock, self._db:
                    self._db.execute("DELETE FROM seen WHERE client=? AND hash=?", key)
                continue
            if not known:
                if self._archive(torrent) is None:
                    continue
                with self._lock, self._db:
                    self._db.execute("INSERT OR IGNORE INTO seen VALUES (?,?)", key)
            if state := self._queue(client_id, torrent, root):
                queued.append(state)
        if watching:
            self._archive_polls[client_id] = (set(roots), observed)
        else:
            self._archive_polls.pop(client_id, None)
        return queued

    def range_one(
        self, client_id: str, torrent, files: Callable[[str], dict[str, int]] | None = None
    ) -> str:
        """Range one finished torrent where it lies, whatever its folder's role (an adopted
        download, #258). "" while it cannot be ranged yet; else what happened, once: the
        torrent is remembered like any other Auto completion."""
        if not self.enabled():
            return ""
        key = (client_id, torrent.hash.lower())
        with self._lock:
            if self._db.execute("SELECT 1 FROM tidied WHERE client=? AND hash=?", key).fetchone():
                return "done"
        where = Path(torrent.save_path)
        if torrent.progress < 1 or "check" in torrent.state.lower() or refusal(torrent):
            return ""
        if self._owned(client_id, torrent, where):
            return ""
        if not torrent.files and files is not None:
            try:
                torrent = replace(torrent, files=files(torrent.hash))
            except Exception:  # noqa: BLE001 - the client did not answer: tried again
                return ""
        if not torrent.files:
            return ""
        return self._queue(client_id, torrent, where)

    def followed_library(self, client_id: str, infohash: str) -> str:
        if self.kept_library is None:
            return ""
        try:
            media = self.release_media(client_id, infohash)
        except Exception:  # noqa: BLE001 - no client holds it (a Usenet job): the follow decides
            media = {}
        try:
            return self.kept_library(infohash, media)
        except Exception:  # noqa: BLE001 - routing as usual rather than losing the release
            return ""

    def _queue(self, client_id: str, torrent, root: Path) -> str:
        save = Path(torrent.save_path)
        tops = sorted({Path(name).parts[0] for name in torrent.files})
        videos = sorted(n for n in torrent.files if Path(n).suffix.lower() in VIDEO)
        audiobook = not videos and any(Path(n).suffix.lower() == ".m4b" for n in torrent.files)
        music = (
            not videos
            and not audiobook
            and any(Path(n).suffix.lower() in AUDIO for n in torrent.files)
        )
        if not videos and not music and not audiobook and self.unpack_on_completion():
            found = self._unpack(client_id, torrent, root)
            if found is not None:
                return found
        state, detail = "skipped", "No video in this torrent."
        kind = ""
        if audiobook:
            kind = "audiobook"  # an m4b: the author, the book (#271)
        elif music:
            kind = "music"  # a release of audio: ranged by its tags (#266)
        elif videos:
            kind = "series" if guessit(videos[0]).get("type") == "episode" else "film"
        elif torrent.files and all(Path(name).suffix.lower() == ".iso" for name in torrent.files):
            media = self.release_media(client_id, torrent.hash.lower())
            if media.get("title") and media.get("year"):
                kind = {"tv": "series", "movie": "film"}.get(media.get("kind", ""), "")
        if kind:
            rows: list[dict[str, Any]] = [
                {"top": str(save / t), "prov": str(root), "kind": kind} for t in tops
            ]
            keep = self.followed_library(client_id, torrent.hash.lower())
            if keep:
                for row in rows:
                    row["keep"] = keep
            if len(tops) == 1:
                rows[0]["pack_members"] = [(client_id, torrent.hash.lower())]
            try:
                if self.enqueue(f"Ranger {torrent.name}", ACTOR, rows) == "":
                    return ""  # A film replacement or another manager owns this release.
                state, detail = "queued", str(root)
            except Exception as error:  # noqa: BLE001 - recorded, and never tried again
                state, detail = "failed", str(error)
        with self._lock, self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO tidied (client, hash, at, state, detail, name) "
                "VALUES (?,?,?,?,?,?)",
                (client_id, torrent.hash.lower(), time.time(), state, detail, torrent.name),
            )
        self._announce(torrent, state, detail)
        return state

    # Unpack on completion (#261) ---------------------------------------------------------

    @staticmethod
    def _archive(torrent) -> Path | None:
        """The archive to open: the only .zip or .7z, or a rar's first volume."""
        found = []
        for name in sorted(torrent.files):
            low = Path(name).name.lower()
            if Path(low).suffix in MEDIA_SUFFIXES:
                return None  # Auto ranges the media itself in a mixed release
            if low.endswith((".zip", ".7z")):
                found.append(name)
            elif low.endswith(".rar") and not _later_volume(low):
                found.append(name)
        return Path(found[0]) if len(found) == 1 else None

    def _unpack(self, client_id: str, torrent, root: Path) -> str | None:
        """Hand the release's archive to the unpack worker; None when the torrent holds no
        single archive. "unpacking" until the worker ends, which records the outcome."""
        if self._archive(torrent) is None:
            return None
        key = (client_id, torrent.hash.lower())
        with self._lock:
            if key in self._pending:
                return "unpacking"
            self._pending.add(key)
        if not self.background:
            self._unpack_now(client_id, torrent, root)
            return self._state(client_id, torrent)
        with self._lock:
            if self._worker is None:
                self._worker = threading.Thread(target=self._work, daemon=True, name="unpack")
                self._worker.start()
        self._jobs.put((client_id, torrent, root))
        return "unpacking"

    def _work(self) -> None:
        while (job := self._jobs.get()) is not None:
            try:
                with self.activity() as allowed:
                    if allowed and self.enabled():
                        self._unpack_now(*job)
                    else:
                        with self._lock:
                            self._pending.discard((job[0], job[1].hash.lower()))
            except Exception:  # noqa: BLE001 - the next archive still goes ahead
                logger.warning("An unpack could not run.", exc_info=True)
            finally:
                self._jobs.task_done()
        self._jobs.task_done()

    def _state(self, client_id: str, torrent) -> str:
        with self._lock:
            row = self._db.execute(
                "SELECT state FROM tidied WHERE client=? AND hash=?",
                (client_id, torrent.hash.lower()),
            ).fetchone()
        return row["state"] if row else ""

    def _unpack_now(self, client_id: str, torrent, root: Path) -> None:
        """Unpack the archive into a new folder next to it and range that copy; the torrent
        keeps seeding the archive. Nothing is overwritten."""
        key = (client_id, torrent.hash.lower())
        try:
            name = self._archive(torrent)
            assert name is not None
            path = Path(torrent.save_path) / name
            try:
                target = unpacked(LocalItem(path, {name.name: path.stat().st_size}))
                if target is None:
                    raise ArchiveError("no tool to read this archive: install 7-Zip")
                unpack(target)  # never overwrites; a failure removes only the folder it made
            except (OSError, ArchiveError) as error:
                detail = f"Non dépaqueté, l'archive est intacte : {_reason(error)}"
                self._record(client_id, torrent, "failed", detail)
                return
            self._range_unpacked(client_id, torrent, root, target)
        finally:
            with self._lock:
                self._pending.discard(key)

    def _range_unpacked(self, client_id: str, torrent, root: Path, target: Unpacked) -> str:
        folder = target.item.path
        videos = sorted(n for n in target.item.files if Path(n).suffix.lower() in VIDEO)
        if not videos:
            return self._record(
                client_id, torrent, "skipped", "Aucune vidéo dans l'archive dépaquetée."
            )
        kind = "series" if guessit(videos[0]).get("type") == "episode" else "film"
        row: dict[str, Any] = {"top": str(folder), "prov": str(root), "kind": kind}
        if keep := self.followed_library(client_id, torrent.hash.lower()):
            row["keep"] = keep
        try:
            self.enqueue(f"Ranger {folder.name}", ACTOR, [row])
        except Exception as error:  # noqa: BLE001 - recorded, and never tried again
            return self._record(client_id, torrent, "failed", str(error))
        return self._record(client_id, torrent, "queued", f"Dépaqueté dans {folder}")

    def _announce(self, torrent, state: str, detail: str) -> None:
        if self.completed is None:
            return
        try:
            self.completed(torrent.name, state, detail)
        except Exception:  # noqa: BLE001 - a notice never undoes the ranging
            logger.warning("A completion could not be announced.", exc_info=True)

    def _record(self, client_id: str, torrent, state: str, detail: str) -> str:
        with self._lock, self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO tidied (client, hash, at, state, detail, name) "
                "VALUES (?,?,?,?,?,?)",
                (client_id, torrent.hash.lower(), time.time(), state, detail, torrent.name),
            )
        self._announce(torrent, state, detail)
        return state


def _later_volume(name: str) -> bool:
    """`x.part02.rar` and the like: a volume 7-Zip finds from the first one."""
    stem = name.removesuffix(".rar")
    _, _, number = stem.rpartition(".part")
    return number.isdigit() and int(number) > 1


_REASONS = (
    ("already exists", "le dossier {0} existe déjà"),
    ("no tool", "7-Zip est nécessaire (ou unrar pour un rar)"),
    ("links inside archives", "les liens dans une archive ne sont pas pris en charge"),
    ("unsafe path", "chemin dangereux dans l'archive : {0}"),
    ("was not unpacked whole", "{0} n'a pas été dépaqueté en entier"),
)


def _reason(error: Exception) -> str:
    """Why an unpack failed, in French where the Owner reads it; a tool's own words stay."""
    text = str(error)
    if isinstance(error, FileNotFoundError):
        return "l'archive est introuvable"
    for needle, french in _REASONS:
        if needle in text:
            detail = text.split(" already exists")[0].split(": ", 1)[-1]
            if needle == "was not unpacked whole":
                detail = text.removesuffix(" was not unpacked whole")
            return french.format(detail)
    return text or type(error).__name__
