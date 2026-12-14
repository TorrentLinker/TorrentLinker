"""Organisation's board: folder roles, provenance links, and Ranger (ADR-0029, #223).

A folder is an organised library (the app names and places everything in it), a provenance (an
old library or a Download Folder whose content goes to an organised library) or ignored. A
provenance goes to Automatique (each item is routed by kind, then by the placement rule) or is
pinned to one library. Ranger moves and renames each item to the library's template in one pass,
as Tâches; every torrent keeps seeding because a seeded file goes through its client (and a file
several torrents share follows #222). An item with no recognisable title is "to check": it is
never moved before the Owner gives it a title or keeps it as it is.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from torrentlinker import file_tasks
from torrentlinker.audio_tags import read_tags
from torrentlinker.auto_tidy import ACTOR as AUTO_ACTOR
from torrentlinker.disk_report import place, usage
from torrentlinker.domain import ContentKind, LibraryFolder
from torrentlinker.file_storage import TRASH_NAME, FileStorage, StorageError
from torrentlinker.library_items import (
    Item,
    SeedIndex,
    absolute_episodes,
    discover,
    episode_number,
    fixed_kind,
    is_main_video,
    is_pack_extra,
    one,
    pack_episode_numbers,
    part_number,
    season_layout_episode,
    series_release_title,
    video_height,
)
from torrentlinker.media import VIDEO
from torrentlinker.music_organisation import audiobook_facts, music_facts
from torrentlinker.organisation import (
    DEFAULTS,
    SIDECARS,
    TOKENS,
    Organisation,
    clean,
    facts_of,
    fill,
    template_error,
    template_tokens,
)
from torrentlinker.reconcile import _hardlink
from torrentlinker.reseed_links import plain_path, relative_path, source_identity
from torrentlinker.storage_moves import refusal

logger = logging.getLogger(__name__)
SPEED = 150e6  # bytes per second of a copy to another disk, for the estimate
ROLES = ("lib", "prov", "none")
# What Windows and macOS leave in folders: never moved with an item, never a season.
JUNK = {"thumbs.db", "desktop.ini", ".ds_store"}


def junk(name: str) -> bool:
    """What a system or a client leaves beside media: never moved with an item, never a
    season (uTorrent's ~uTorrentPartFile_….dat holds pieces of files it skipped)."""
    lowered = name.lower()
    return lowered in JUNK or lowered.startswith("~utorrentpartfile")


def _videos(path: Path) -> list[Path]:
    files = [path] if path.is_file() else [p for p in path.rglob("*") if p.is_file()]
    return sorted((p for p in files if p.suffix.lower() in VIDEO), key=lambda p: p.stat().st_size)


def same_media(a: Path, b: Path) -> bool:
    """Whether two items hold the same videos: the same sizes, and the same first and last
    megabyte of the largest one (enough for copies, quick on 50 GB)."""

    def ends(path: Path) -> bytes:
        size = path.stat().st_size
        with path.open("rb") as handle:
            head = handle.read(1 << 20)
            handle.seek(max(0, size - (1 << 20)))
            return head + handle.read(1 << 20)

    try:
        left, right = _videos(a), _videos(b)
        if not left or [p.stat().st_size for p in left] != [p.stat().st_size for p in right]:
            return False
        return ends(left[-1]) == ends(right[-1])
    except OSError:
        return False


def one_file(a: Path, b: Path) -> bool:
    """Whether the videos of two items are names of the same files (one device and inode,
    as Sonarr and Radarr hardlink them): one file, never two versions (#239)."""
    try:
        left = {_hardlink(p) for p in _videos(a)}
        right = {_hardlink(p) for p in _videos(b)}
    except OSError:
        return False
    return None not in left and bool(left) and left == right


DB_ID = re.compile(r"\s*\[(?:tmdbid|imdbid|tvdbid)-([^\]]*)\]", re.I)


def _twin(lib: Path, landed: Path, top: Path) -> Path | None:
    """A film folder of the library with the same title and year as `landed`, one of the two
    without its TMDB id ("Poltergeist (2015)" and "Poltergeist (2015) [tmdbid-243688]");
    two different ids are two films."""
    key, ids = folded(DB_ID.sub("", landed.name)), set(DB_ID.findall(landed.name))
    if not key or not lib.is_dir() or not re.search(r"\(\d{4}\)", landed.name):
        return None  # without a year, one title may be several films ("Monty Python")
    for other in sorted(lib.iterdir()):
        if other in (top, landed) or not other.is_dir():
            continue
        if folded(DB_ID.sub("", other.name)) != key:
            continue
        theirs = set(DB_ID.findall(other.name))
        if ids and theirs and ids != theirs:
            continue
        if any(p.suffix.lower() in VIDEO for p in other.rglob("*") if p.is_file()):
            return other
    return None


def _one_file_plan(top: Path, lib: Path, why: str) -> dict[str, Any]:
    """Nothing to move, rename or trash: the item is already in the library under another
    name (same device and inode), and its torrent goes on seeding from where it is."""
    return {
        "renames": [], "new_top": str(top), "dest": str(lib), "merge": False,
        "linked": True, "skip": f"{why} Rien n'est déplacé ni supprimé.", "error": "",
    }  # fmt: skip


def _episode_twin(folder: Path, videos: list[Path]) -> str:
    """The name of a file of the series folder that is another name of one of the episodes
    ranged (same device and inode), else ""."""
    if not folder.is_dir():
        return ""
    mine = {p: _hardlink(p) for p in videos}
    wanted = {i for i in mine.values() if i}
    if not wanted:
        return ""
    for other in folder.rglob("*"):
        if other not in mine and _hardlink(other) in wanted:
            return other.name
    return ""


def folded(name: str) -> str:
    """A title compared as people read it: no case, accent, punctuation or spaces, so
    "MONTY PYTHONS-FLYING CIRCUS" is "Monty Python's Flying Circus"."""
    from torrentlinker.media_tracker import plain

    return plain(name).replace(" ", "")


LIBRARY_RECOUNT = 10.0  # seconds between two readings of a library a batch fills
TITLES_FOR = 300.0  # seconds the suggestions keep the indexes' titles
KINDS = {
    ContentKind.MOVIE: "films", ContentKind.SERIES: "series", ContentKind.MUSIC: "music",
    ContentKind.AUDIOBOOK: "audiobook",
}  # fmt: skip
CONTENT = {
    "films": ContentKind.MOVIE, "series": ContentKind.SERIES, "music": ContentKind.MUSIC,
    "audiobook": ContentKind.AUDIOBOOK, "other": ContentKind.OTHER,
}  # fmt: skip
ACTOR = "Rangement"
BACKLOG_ACTOR = "Rangement automatique (rattrapage)"
HIDDEN = {TRASH_NAME, ".liens"}


def _wanted(kind: str) -> str:
    return kind if kind in ("series", "music", "audiobook") else "films"


class Board:
    """Roles, links and the contents of the folders, as Fichiers' Organisation shows them."""

    def __init__(
        self,
        storage: FileStorage,
        organisation: Organisation,
        media: Any,
        library_folders: Callable[[], list[LibraryFolder]],
        download_folders: Callable[[], list[Path]],
        seeds: Callable[[], list[tuple[Path, dict[str, Any]]]],
        client_of: Callable[[str], Any],
        default_client: Callable[[], str],
        link_root_of: Callable[[str], str] = lambda _: "",
        register_library: Callable[[Path, ContentKind], Any] = lambda path, kind: None,
        swap: Callable[[Path, list[Path]], Any] = lambda old, new: None,
        threaded: bool = True,
        release_media: Callable[[str, str], dict] = lambda client, key: {},
        replacement_holds: Callable[[Path, Iterable[tuple[str, str]]], bool] = lambda *_: False,
        current_seeds: Callable[[Path], list[tuple[Path, dict[str, Any]]]] | None = None,
    ) -> None:
        self.storage, self.organisation, self.media = storage, organisation, media
        self.library_folders, self.download_folders = library_folders, download_folders
        self.seeds, self.client_of, self.default_client = seeds, client_of, default_client
        self.link_root_of, self.register_library, self.swap = link_root_of, register_library, swap
        self.release_media = release_media
        self.replacement_holds = replacement_holds
        self.current_seeds = current_seeds or (lambda path: self.seeds())
        self.threaded = threaded
        self._scans: dict[str, dict[str, Any]] = {}
        self._bodies: dict[str, dict[str, Any]] = {}
        self._pending: list[str] = []
        self._lock = threading.RLock()
        self._worker: threading.Thread | None = None

    # -- Roles and links ----------------------------------------------------------------------

    def roles(self) -> dict[str, str]:
        """The roles the Owner chose. A folder has none until then: nothing is organised, and
        nothing moved, on a guess."""
        return {k: v for k, v in self.storage.board()["roles"].items() if v in ROLES}

    def libraries(self) -> list[dict[str, Any]]:
        roles, known = self.roles(), {str(f.path): f for f in self.library_folders()}
        found = []
        for path, role in sorted(roles.items()):
            if role != "lib":
                continue
            entry = known.get(path)
            kind = KINDS.get(entry.kind, "other") if entry else "other"
            found.append({"path": path, "kind": kind, "disk": self._disk(path)})
        return found

    def provenances(self) -> list[str]:
        return sorted(p for p, r in self.roles().items() if r == "prov")

    def pinned(self, path: str) -> str:
        to = self.storage.board()["links"].get(path, {}).get("to", "")
        return to if any(lib["path"] == to for lib in self.libraries()) else ""

    def auto_of(self, path: str) -> bool:
        """Auto is on for a download folder and off for an old library, unless the Owner chose
        (the old per-Download-Folder switches of #212 are kept)."""
        link = self.storage.board()["links"].get(path, {})
        if "auto" in link:
            return bool(link["auto"])
        legacy = self.storage.auto_tidy()
        if path in legacy:
            return legacy[path]
        return path in {str(p) for p in self.download_folders()}

    def auto_roots(self) -> list[Path]:
        return [Path(p) for p in self.provenances() if self.auto_of(p)]

    def set_role(self, path: str, role: str, kind: str = "") -> None:
        if role not in ROLES:
            raise StorageError("Unknown role.")
        target = Path(path)
        self.storage.under_roots(target)
        if path not in {row["path"] for row in self.folders()}:
            raise StorageError("Roles go to the Library and Download Folders of Paramètres.")
        if not target.is_dir():
            raise StorageError(f"{path} is not a folder.")
        if role == "lib":
            if any(
                path != other
                and (Path(other).is_relative_to(target) or target.is_relative_to(other))
                for other, r in self.roles().items()
                if r == "lib"
            ):
                raise StorageError("An organised library cannot hold or sit inside another.")
            wanted = kind if kind in CONTENT else self._kind_of(path) or "films"
            self.register_library(target, CONTENT[wanted])

        def change(board: dict[str, Any]) -> None:
            board["roles"][path] = role
            board["links"].pop(path, None)
            board["swapped"].pop(path, None)
            for link in board["links"].values():
                if link.get("to") == path and role != "lib":
                    link["to"] = ""

        self.storage.update_board(change)
        self.scan([path] if role != "none" else [])

    def _kind_of(self, path: str) -> str:
        known = next((f for f in self.library_folders() if str(f.path) == path), None)
        return KINDS.get(known.kind, "") if known else ""

    def set_link(self, path: str, to: str) -> None:
        if path not in self.provenances():
            raise StorageError("This folder is not a provenance.")
        if to and to not in {lib["path"] for lib in self.libraries()}:
            raise StorageError("This is not an organised library.")

        def change(board: dict[str, Any]) -> None:
            board["links"].setdefault(path, {})["to"] = to

        self.storage.update_board(change)

    def set_auto(self, path: str, on: bool) -> None:
        if path not in self.provenances():
            raise StorageError("This folder is not a provenance.")

        def change(board: dict[str, Any]) -> None:
            board["links"].setdefault(path, {})["auto"] = on

        self.storage.update_board(change)

    # -- Folders ------------------------------------------------------------------------------

    def _root(self, path: str) -> str:
        here = Path(path)
        roots = [r for r in self.storage.roots if here == r or here.is_relative_to(r)]
        return str(max(roots, key=lambda r: len(r.parts))) if roots else ""

    def _disk(self, path: str) -> str:
        return self._root(path)

    def disks(self) -> list[dict[str, Any]]:
        """Each storage root with its space (roots on one device share the numbers)."""
        found = []
        for root in self.storage.roots:
            try:
                u = usage(root)
            except OSError:
                continue
            found.append({"name": str(root), "total": u.total, "used": u.used, "free": u.free})
        return found

    def folders(self) -> list[dict[str, Any]]:
        """The folders the Owner set up in Paramètres, and only those: their Library Folders and
        Download Folders, one row each. A role is given to these, never to any folder on a disk."""
        roles = self.roles()
        configured = {str(f.path) for f in self.library_folders()}
        configured |= {str(p) for p in self.download_folders()}
        libs = {lib["path"]: lib for lib in self.libraries()}
        rows = []
        for path in sorted(configured, key=str.casefold):
            scan = self._scans.get(path)
            rows.append({
                "path": path, "role": roles.get(path, ""), "disk": self._root(path),
                "kind": libs.get(path, {}).get("kind", ""), "parent": "",
                "videos": len(scan["items"]) if scan and scan["state"] == "ready" else None,
            })  # fmt: skip
        return rows

    # -- Scanning -----------------------------------------------------------------------------

    def scan(self, paths: Iterable[str] | None = None) -> None:
        """Read what the folders hold, in the background; the board shows it when it is ready."""
        roles = self.roles()
        wanted = [
            p for p in (paths if paths is not None else roles) if roles.get(p) in {"lib", "prov"}
        ]
        with self._lock:
            for path in wanted:
                if path not in self._pending:
                    self._pending.append(path)
                self._scans[path] = {**self._scans.get(path, {"items": []}), "state": "scanning"}
            if not self._pending or (self._worker and self._worker.is_alive()):
                return
            if self.threaded:
                self._worker = threading.Thread(target=self._drain, daemon=True, name="ranger-scan")
                self._worker.start()
                return
        self._drain()

    def wait_for_scan(self) -> None:
        if self._worker is not None:
            self._worker.join()

    def ready(self, path: str) -> bool:
        return self._scans.get(path, {}).get("state") == "ready"

    def refresh_backlog(self, folders: set[str]) -> None:
        with self._lock:
            due = [
                path
                for path in folders
                if self._scans.get(path, {}).get("state") != "scanning"
                and time.time() - self._scans.get(path, {}).get("at", 0) >= 900
            ]
        if due:
            self.scan(due)

    def ensure_scanned(self) -> None:
        """Read the folders the first time the board is asked for, then keep what was read."""
        if not self._scans:
            self.scan()

    def scanning(self) -> bool:
        return any(s["state"] == "scanning" for s in self._scans.values())

    def _drain(self) -> None:
        while True:
            with self._lock:
                if not self._pending:
                    return
                path = self._pending.pop(0)
            try:
                items = self._discover(path)
                snapshot = {"state": "ready", "items": items, "at": time.time()}
                if path in {lib["path"] for lib in self.libraries()}:
                    kept = set(self.storage.board()["kept"])
                    snapshot["todo"] = self._items_to_tidy(
                        path, [i for i in items if i.path not in kept]
                    )
            except Exception:  # noqa: BLE001 - keep the last complete reading on failure
                logger.warning("Could not check %s.", path, exc_info=True)
                with self._lock:
                    self._scans[path]["state"] = "scanning" if path in self._pending else "error"
                continue
            with self._lock:
                if path in self._pending:
                    snapshot["state"] = "scanning"
                self._scans[path] = snapshot

    def _discover(self, path: str) -> list[Item]:
        client = self.default_client()
        prefix = path.rstrip("/") + "/"
        with self.media.lock:
            rows = self.media.db.execute(
                "SELECT path, body FROM media_items WHERE client=? AND substr(path, 1, ?) = ?",
                (client, len(prefix), prefix),
            ).fetchall()
        bodies = {r["path"]: json.loads(r["body"]) for r in rows}
        self._bodies[path] = bodies
        board = self.storage.board()
        series = any(
            str(f.path) == path and f.kind == ContentKind.SERIES
            for f in self.library_folders()
        )  # fmt: skip
        items = discover(
            Path(path), bodies, board["titles"], series_folder=series, require_folder=True
        )
        if self._music_wanted(path):
            from torrentlinker.music_organisation import discover_music

            taken = {i.path for i in items}
            items += [i for i in discover_music(Path(path), self.tag_reader) if i.path not in taken]
        if self._audiobook_wanted(path):
            from torrentlinker.music_organisation import AUDIOBOOK, discover_music

            taken = {i.path for i in items}
            items += [
                i
                for i in discover_music(Path(path), self.tag_reader, "audiobook", AUDIOBOOK)
                if i.path not in taken
            ]  # an audiobook library holds books, a music library holds albums (#271)
        # What the trash holds where it lay (a full disk) is no longer to be ranged.
        trashed = self.storage.trashed_in_place()
        items = [
            i for i in items
            if not any(Path(i.path) == t or Path(i.path).is_relative_to(t) for t in trashed)
        ]  # fmt: skip
        index = SeedIndex(self.seeds())
        for item in items:
            item.torrents = index.under(item.path)
            if not item.recognised:
                self._catalogued_item(Path(item.path), item, item.torrents)
        # Disc images are not playable video files. Only an exact registered movie
        # or TV release can admit them to this board (never a game or installer).
        root = Path(path)
        visited = {Path(i.path).relative_to(root).parts[0] for i in items}
        for registered in index.by_top:
            top = Path(registered)
            if not top.is_relative_to(root) or top == root:
                continue
            top = root / top.relative_to(root).parts[0]
            if top.name in visited:
                continue
            visited.add(top.name)
            if any(top == t or top.is_relative_to(t) for t in trashed):
                continue
            if top.suffix.lower() != ".iso" and not top.is_dir():
                continue
            if recovered := self._catalogued_item(top, None, index.under(str(top))):
                items.append(recovered)
        # Older Ranger versions flattened season packs into film-style parts. Recover
        # only a complete registered folder whose original episode names can be proven.
        by_folder: set[Path] = set()
        for item in items:
            top = Path(item.path)
            if top.is_file() and part_number(top.name) and top.parent.parent == Path(path):
                by_folder.add(top.parent)
            elif (
                top.is_dir()
                and top.parent == Path(path)
                and item.videos
                and all(part_number(name) for name, _ in item.videos)
            ):
                by_folder.add(top)
            elif top.is_relative_to(path) and any(
                re.search(r"(?i)S(?:19|20)\d{2}E\d+", Path(n).stem) for n, _ in item.videos
            ):
                folder = Path(path) / top.relative_to(path).parts[0]
                by_folder.add(folder)
        for folder in sorted(by_folder):
            if str(folder) in board["titles"]:
                continue
            members = index.under(str(folder))
            if len(members) != 1 or not members[0].get("complete"):
                continue
            recovered = self._registered_series(folder, members[0])
            if recovered:
                items = [item for item in items if not Path(item.path).is_relative_to(folder)]
                items.append(recovered)
        return items

    tag_reader = staticmethod(read_tags)  # tests put a fake in: no real audio is needed

    def _audiobook_wanted(self, path: str) -> bool:
        """Audiobooks are looked for in an audiobook library, and in a provenance when one
        exists. A library of audiobooks never gets music: `_music_wanted` is false there."""
        books = {str(f.path) for f in self.library_folders() if f.kind == ContentKind.AUDIOBOOK}
        return path in books or (self.roles().get(path) == "prov" and bool(books))

    def _music_wanted(self, path: str) -> bool:
        """Music is looked for in a music library, and in a provenance when one exists."""
        music = {str(f.path) for f in self.library_folders() if f.kind == ContentKind.MUSIC}
        return path in music or (self.roles().get(path) == "prov" and bool(music))

    def _catalogued_item(self, top: Path, item: Item | None, members: list[dict]) -> Item | None:
        """Recover an unreadable title from the complete registration's exact tracker hash."""
        if len(members) != 1:
            return None
        member = members[0]
        if not member.get("complete") or member.get("verifying") or member.get("linked"):
            return None
        key = member["hash"]
        media = self.release_media(member["client_id"], key)
        kind = {"movie": "film", "tv": "series"}.get(media.get("kind", ""))
        title, year = media.get("title"), str(media.get("year") or "")
        if not kind or not isinstance(title, str) or not title.strip() or not year.isdigit():
            return None
        if item is not None and (
            kind != "film" or not any("sample" not in Path(v).stem.lower() for v, _ in item.videos)
        ):
            return None
        try:
            client = self.client_of(member["client_id"])
            torrent = client.torrent(key, with_files=True) if client else None
        except Exception:  # an offline client cannot establish the registered identity
            return None
        if not torrent or torrent.hash.lower() != key or torrent.progress != 1 or not torrent.files:
            return None
        physical = {}
        for name, size in torrent.files.items():
            path = Path(torrent.save_path) / relative_path(name)
            if not path.is_relative_to(top) or path.resolve() != path or not path.is_file():
                return None
            if path.stat().st_size != size:
                return None
            physical[path] = size
        if top.is_dir() and any(
            p.is_symlink() or (p.is_file() and p not in physical and not junk(p.name))
            for p in top.rglob("*")
        ):
            return None
        if item is None:
            if not all(p.suffix.lower() == ".iso" for p in physical):
                return None
            item = Item(
                str(top),
                top.name,
                kind,
                sum(physical.values()),
                [(str(p), size) for p, size in physical.items()],
            )
        elif len(item.videos) != 1 or Path(item.videos[0][0]) not in physical:
            return None
        item.kind = kind
        item.title = self.storage.board()["titles"].get(str(top)) or (
            f"{title.strip().replace('/', ' - ')} ({year})"
        )
        item.recognised = True
        item.catalogue_hash = key
        item.torrents = members
        return item

    def _registered_files(self, folder: Path, member: dict) -> dict[Path, str]:
        """Match original names by torrent index, wanted state and current on-disk size."""
        from torrentlinker.torrent_meta import read_torrent

        if not member.get("complete") or member.get("verifying") or member.get("linked"):
            return {}
        client = self.client_of(member["client_id"])
        try:
            meta = read_torrent(client.export_torrent(member["hash"]))
            if meta.infohash.lower() != member["hash"].lower():
                return {}
            original = list(meta.files.items())
            listing = client.file_listing(member["hash"])
            if sorted(f.index for f in listing) != list(range(len(original))):
                return {}
            names = {}
            for f in listing:
                source, size = original[f.index]
                current = Path(member["save_path"]) / relative_path(f.name)
                if (
                    not f.wanted
                    or not current.is_relative_to(folder)
                    or current.resolve() != current
                    or not current.is_file()
                    or current.stat().st_size != size
                    or f.size != size
                    or current in names
                ):
                    return {}
                names[current] = relative_path(source).as_posix()
            return names
        except Exception:  # client offline or incomplete metadata: don't infer episode order
            return {}

    def _registered_series(self, folder: Path, member: dict) -> Item | None:
        files = self._registered_files(folder, member)
        if not files or any(p.suffix.lower() not in VIDEO for p in files):
            return None
        originals = [Path(n) for n in files.values()]
        flat = pack_episode_numbers(originals)
        absolute = absolute_episodes(originals)
        if not (flat or absolute or all(season_layout_episode(p) for p in originals)):
            return None
        names = {str(current): source for current, source in files.items()}
        try:
            videos = [(str(p), p.stat().st_size) for p in files]
            entries = list(folder.rglob("*"))
            if (
                len(names) < 2
                or any(p.is_symlink() for p in entries)
                or {p for p in entries if p.is_file()} != {Path(n) for n in names}
            ):
                return None
        except Exception:  # client offline or incomplete metadata: don't infer episode order
            return None
        title = series_release_title(originals[0].parts[0])
        return Item(
            str(folder),
            folder.name,
            "series",
            sum(size for _, size in videos),
            videos,
            title,
            True,
            torrents=[member],
            original_names=names,
        )

    def todo(self, path: str) -> list[Item]:
        """What ranging a folder takes: a provenance's items, or what an organised library
        holds that its template does not name yet."""
        if path in {lib["path"] for lib in self.libraries()}:
            return self.unorganised(path)
        return self.items(path)

    def unorganised(self, library: str, compute: bool = False) -> list[Item]:
        """The items of an organised library that its template would rename or move: a
        release left under its own name, a season beside its series. Worked out once per
        reading of the library."""
        scan = self._scans.get(library)
        if not scan or scan.get("state") != "ready":
            return []
        cached = scan.get("todo")
        if cached is not None:
            return cached
        if not compute:
            return []  # the background reading works it out
        scan["todo"] = self._items_to_tidy(library, self.items(library))
        return scan["todo"]

    def _items_to_tidy(self, library: str, items: list[Item]) -> list[Item]:
        found = []
        library_kind = self._kind_of(library)
        for item in items:
            if not item.recognised:
                found.append(item)
                continue
            try:
                plan = self.plan_item(item, library)
            except FileNotFoundError:
                continue  # another task finished moving this item during the scan
            if plan.get("duplicate"):
                # Two versions of a film both in the library: listed once, the pair is one
                # choice of which stays.
                if plan["duplicate"] not in {i.path for i in found}:
                    found.append(item)
                continue
            if (
                plan.get("error")
                or plan["renames"]
                or Path(plan["new_top"]) != Path(item.path)
                or library_kind in {"films", "series"}
                and library_kind != _wanted(item.kind)
            ):
                found.append(item)
        return found

    def moved(self, prov: str, top: str, library: str) -> None:
        """One item was ranged: it leaves its provenance's count now; the library that took it
        is read again at most every LIBRARY_RECOUNT seconds."""
        with self._lock:
            scan = self._scans.get(prov)
            if scan:
                scan["items"] = [i for i in scan["items"] if i.path != top]
                if "todo" in scan:
                    scan["todo"] = [i for i in scan["todo"] if i.path != top]
            last = self.__dict__.setdefault("_recounted", {})
            due = library and time.monotonic() - last.get(library, 0.0) >= LIBRARY_RECOUNT
            if due:
                last[library] = time.monotonic()
        if due:
            self.scan([library])

    def items(self, path: str) -> list[Item]:
        """The items the Owner has not chosen to keep as they are."""
        kept = set(self.storage.board()["kept"])
        scan = self._scans.get(path)
        return [i for i in scan["items"] if i.path not in kept] if scan else []

    def fix_title(self, path: str, title: str) -> None:
        title = title.strip()
        if not title:
            raise StorageError("Write a title first.")
        item = self._find(path)
        if item is None:
            raise StorageError("This item is not in a folder the board knows.")
        if not any("sample" not in Path(name).stem.lower() for name, _ in item.videos):
            raise StorageError("Only sample videos are present.")
        item.title, item.recognised = title, True
        if item.kind != "series":  # a series' folder keeps its kind (#223)
            item.kind = fixed_kind(Path(path).name)
        self.storage.update_board(lambda board: board["titles"].__setitem__(path, title))

    def keep(self, path: str) -> None:
        if self._find(path) is None:
            raise StorageError("This item is not in a folder the board knows.")
        self.storage.update_board(
            lambda board: board["kept"].append(path) if path not in board["kept"] else None
        )

    def _find(self, path: str) -> Item | None:
        for scan in self._scans.values():
            for item in scan["items"]:
                if item.path == path:
                    return item
        return None

    # -- Routing ------------------------------------------------------------------------------

    def cards(self) -> list[dict[str, Any]]:
        """The disks the placement rule chooses between, with what each can still take."""
        found = []
        for disk in self.storage.disks():
            try:
                u = usage(disk.roots[0])
            except OSError:
                continue
            found.append({"id": disk.id, "name": disk.name, "roots": [str(r) for r in disk.roots],
                          "usable": u.usable, "writable": disk.writable})  # fmt: skip
        return found

    def route(
        self,
        prov: str,
        item: Item,
        cards: list[dict[str, Any]],
        reserve: bool = True,
        keep: str = "",
    ) -> dict[str, Any]:
        """The organised library an item goes to, and why not when none. `keep` is the library
        a followed title keeps (#247): it is pinned while organised, and still needs room."""
        libs = [lib for lib in self.libraries() if Path(lib["path"]).is_dir()]
        kept = keep if keep and any(lib["path"] == keep for lib in libs) else ""
        pinned = kept or self.pinned(prov)
        if pinned and all(lib["path"] != pinned for lib in libs):
            return {"lib": None, "why": "no-library", "routed": False}
        own = next((lib for lib in libs if lib["path"] == prov), None)
        if own is not None and not kept and own["kind"] in {_wanted(item.kind), "other"}:
            disk = self._card_of(cards, prov)
            if not any(c["id"] == disk and c["writable"] for c in cards):
                return {"lib": None, "why": "no-room", "routed": False}
            return {"lib": own, "why": "", "routed": False}  # ranged where it is
        want = _wanted(item.kind)
        fitting = [lib for lib in libs if lib["kind"] == want] or [
            lib for lib in libs if lib["kind"] == "other"
        ]
        chosen: dict[str, Any] | None = None
        routed = False
        if pinned:
            fixed = next(lib for lib in libs if lib["path"] == pinned)
            if fixed in fitting or fixed["kind"] == "other":
                chosen = fixed
            else:
                routed = True
        if chosen is None:
            if not fitting:
                return {"lib": None, "why": "no-library", "routed": routed}
            chosen = fitting[0]
            if len(fitting) > 1:
                together = next(
                    (
                        Path(lib["path"]) / clean(self._segments(lib, item)[0])
                        for lib in fitting
                        if (Path(lib["path"]) / clean(self._segments(lib, item)[0])).exists()
                    ),
                    None,
                )
                eligible = {self._card_of(cards, lib["path"]) for lib in fitting}
                candidates = [card for card in cards if card["id"] in eligible]
                decided = place(candidates, item.size, together)
                if decided["disk"] is None:
                    local = self._card_of(cards, item.path)
                    # An in-place rename needs no extra disk space.
                    decided = place([c for c in candidates if c["id"] == local], 0)

                chosen = next(
                    (
                        lib for lib in fitting
                        if decided["disk"] and self._card_of(cards, lib["path"]) == decided["disk"]
                    ),
                    None,
                )  # fmt: skip
                if chosen is None:
                    return {"lib": None, "why": "no-room", "routed": routed}
        card = next((c for c in cards if c["id"] == self._card_of(cards, chosen["path"])), None)
        if card is None or not card["writable"]:
            return {"lib": None, "why": "no-room", "routed": routed}
        if self._card_of(cards, item.path) != card["id"]:
            if card["usable"] < item.size:
                return {"lib": None, "why": "no-room", "routed": routed}
            if reserve:
                card["usable"] -= item.size
        return {"lib": chosen, "why": "", "routed": routed}

    @staticmethod
    def _card_of(cards: list[dict[str, Any]], path: str) -> str:
        for card in cards:
            if any(Path(path) == Path(r) or Path(path).is_relative_to(r) for r in card["roots"]):
                return str(card["id"])
        return ""

    def _segments(self, lib: dict[str, Any], item: Item) -> list[str]:
        template = self.organisation.template(Path(lib["path"]), item.kind)
        if template_error(template):
            return [item.title or item.name]
        if item.kind in ("music", "audiobook"):
            tags = self.tag_reader(Path(item.videos[0][0])) if item.videos else None
            facts = audiobook_facts if item.kind == "audiobook" else music_facts
            return fill(template, facts(tags)) if tags else [item.title or item.name]
        return fill(template, facts_of(self._body(item, item.videos[0][0] if item.videos else ""),
                                       Path(item.path).name))  # fmt: skip

    def _body(self, item: Item, video: str) -> dict[str, Any]:
        body: dict[str, Any] = next((b[video] for b in self._bodies.values() if video in b), {})
        if not body.get("tmdb_id"):
            # Médias reads a renamed folder again a while later: until then the TMDB id the
            # name already carries is kept, never dropped.
            for name in (Path(item.path).name, Path(video).name):
                if found := re.search(r"\[tmdbid-(\d+)\]", name):
                    body = {**body, "tmdb_id": found.group(1)}
                    break
        if item.title:
            # A title picked from the suggestions carries its year: "Titre (2011)".
            dated = re.fullmatch(r"(.+?)\s*\((\d{4})\)", item.title)
            title, year = (dated.group(1), dated.group(2)) if dated else (item.title, "")
            body = {**body, "series" if item.kind == "series" else "title": title}
            if year:
                body["year"] = year
        return body

    def suggest(self, query: str, limit: int = 8) -> list[dict[str, str]]:
        """Titles the film and series indexes know, for the title a Review fixes: compared
        without case, accents or punctuation ("episode" finds "Épisode 50")."""
        from torrentlinker.media_tracker import plain

        wanted = plain(query)
        if len(wanted) < 2:
            return []
        starts, contains = [], []
        for row in self._known_titles():
            names = row["keys"]
            if any(n.startswith(wanted) for n in names):
                starts.append(row)
            elif any(wanted in n for n in names):
                contains.append(row)
        seen, out = set(), []
        for row in [*starts, *contains]:
            key = (row["keys"][0], row["year"])
            if key not in seen:
                seen.add(key)
                out.append({"title": row["title"], "year": row["year"], "kind": row["kind"]})
            if len(out) >= limit:
                break
        return out

    def _known_titles(self) -> list[dict[str, Any]]:
        """Every title of the indexes, read once every few minutes for the suggestions."""
        from torrentlinker.media_tracker import plain

        cached = self.__dict__.get("_titles")
        if cached and time.monotonic() - cached[0] < TITLES_FOR:
            return cached[1]
        rows: list[dict[str, Any]] = []
        with self.media.lock:
            for table, kind in (("film_meta", "film"), ("film_c411", "film"),
                                ("series_meta", "series"), ("series_c411", "series")):  # fmt: skip
                try:
                    found = self.media.db.execute(
                        f"SELECT title, original_title, year FROM {table} WHERE title <> ''"
                    ).fetchall()
                except sqlite3.OperationalError:
                    continue
                for title, original, year in found:
                    keys = [plain(title)] + ([plain(original)] if original else [])
                    rows.append(
                        {"title": title, "year": str(year or ""), "kind": kind, "keys": keys}
                    )
        rows.sort(key=lambda r: r["year"], reverse=True)
        self._titles = (time.monotonic(), rows)
        return rows

    def better(self, source: Path, other: Path) -> str:
        """Which of two versions of a film to keep, the one that goes into the library: the
        higher picture; at equal picture the one a torrent seeds; else the larger. "source"
        or "library"."""

        def main(path: Path) -> Path | None:
            files = [path] if path.is_file() else [p for p in path.rglob("*") if p.is_file()]
            videos = [p for p in files if p.suffix.lower() in VIDEO]
            return max(videos, key=lambda p: p.stat().st_size, default=None)

        mine, theirs = main(source), main(other)
        if theirs is None:
            return "source"
        if mine is None:
            return "library"
        heights = video_height(str(mine)), video_height(str(theirs))
        if heights[0] != heights[1]:
            return "source" if heights[0] > heights[1] else "library"
        index = SeedIndex(self.seeds())
        seeded = bool(index.under(str(source))), bool(index.under(str(other)))
        if seeded[0] != seeded[1]:
            return "source" if seeded[0] else "library"
        return "source" if mine.stat().st_size > theirs.stat().st_size else "library"

    def series_names(self, name: str) -> set[str]:
        """Every name a series goes by, compared plainly: its own, and the French and original
        titles the series indexes (TMDb, c411) give it."""

        wanted = folded(re.sub(r"\s*\(\d{4}\)$", "", name))
        names = {folded(name), wanted}
        for row in self._known_titles():
            keys = {k.replace(" ", "") for k in row["keys"]}
            if row["kind"] == "series" and wanted in keys:
                names.update(keys)
        return names - {""}

    def proposals(self, item: Item, limit: int = 4) -> list[dict[str, str]]:
        """What an unrecognised item might be, guessed from its file name."""
        from guessit import guessit

        name = Path(item.name).name
        try:
            guessed = str(guessit(name).get("title") or "")
        except Exception:  # noqa: BLE001  (a name guessit cannot read proposes nothing)
            guessed = ""
        # guessit reads "Episode.50.2011…" as an episode number: the words before the year
        # or the quality are the title then.
        leading = re.split(r"[ ._-](?:19|20)\d{2}(?:[ ._-]|$)|[ ._-]\d{3,4}p", Path(name).stem)[0]
        leading = re.sub(r"[._]+", " ", leading).strip()
        for wanted in dict.fromkeys(w for w in (guessed, leading) if w):
            if found := self.suggest(wanted, limit):
                return found
        return []

    # -- The board ----------------------------------------------------------------------------

    def state(self) -> dict[str, Any]:
        board = self.storage.board()
        libs, cards = self.libraries(), self.cards()
        out_libs = []
        for lib in libs:
            scan = self._scans.get(lib["path"])
            state = scan["state"] if scan else "pending"
            measured = bool(scan and "at" in scan and state != "error")
            items = scan["items"] if scan else []
            out_libs.append({
                **lib, "name": Path(lib["path"]).name, "state": state,
                "n": len(items) if measured else None,
                "bytes": sum(i.size for i in items),
                "pinned": sum(1 for p in self.provenances() if self.pinned(p) == lib["path"]),
                "todo": len(scan.get("todo", ())) if scan else 0,
                "pending_paths": [item.path for item in scan.get("todo", ())] if scan else [],
                "ready": bool(scan and scan["state"] == "ready"),
                "templates": self._templates(lib),
            })  # fmt: skip
        library_set = {str(f.path) for f in self.library_folders()}
        downloads = {str(p) for p in self.download_folders()}
        provs = [self._prov(p, board, library_set, downloads, cards) for p in self.provenances()]
        return {
            "libraries": out_libs, "provenances": provs, "disks": self.disks(),
            "scanning": self.scanning(), "tokens": list(TOKENS), "defaults": DEFAULTS,
            "link_root": self._link_root(),
            "link_into_library": self.storage.link_into_library(),
            "unpack_on_completion": self.storage.unpack_on_completion(),
        }  # fmt: skip

    def _link_root(self) -> str:
        return next((r for r in (self.link_root_of(c) for c in self._clients()) if r), "")

    def _clients(self) -> list[str]:
        return [self.default_client()]

    def _templates(self, lib: dict[str, Any]) -> list[dict[str, Any]]:
        from torrentlinker.organisation import example

        kinds = {
            "films": ["film"],
            "series": ["series"],
            "music": ["music"],
            "audiobook": ["audiobook"],
        }.get(lib["kind"], ["film", "series"])
        found = []
        for kind in kinds:
            template = self.organisation.template(Path(lib["path"]), kind)
            found.append({
                "kind": kind, "template": template, "default": DEFAULTS[kind],
                "error": template_error(template, kind), "example": example(template, kind),
                "tokens": template_tokens(kind),
            })  # fmt: skip
        return found

    def _prov(self, path, board, library_set, downloads, cards) -> dict[str, Any]:
        scan = self._scans.get(path)
        items = self.items(path) if scan else []
        ready = [i for i in items if i.recognised]
        review = [i for i in items if not i.recognised]
        films = [i for i in ready if i.kind == "film"]
        series = [i for i in ready if i.kind == "series"]
        groups: dict[str, int] = {}
        for item in ready:
            if item.group:
                groups[item.group] = groups.get(item.group, 0) + 1
        torrents = {(t["client_id"], t["hash"]) for i in ready for t in i.torrents}
        routes = {
            kind: self.route(path, sample, cards, reserve=False)["lib"]
            for kind, sample in (
                ("film", films[0] if films else None),
                ("series", series[0] if series else None),
            )
            if sample is not None
        }
        kind = "download" if path in downloads else "library" if path in library_set else "other"
        return {
            "path": path, "name": Path(path).name, "disk": self._root(path), "kind": kind,
            "state": scan["state"] if scan else "scanning",
            "films": len(films), "series": len(series),
            "bytesFilms": sum(i.size for i in films), "bytesSeries": sum(i.size for i in series),
            "subs": sorted(groups.items(), key=lambda kv: -kv[1])[:4],
            "review": [
                {"path": i.path, "name": i.name, "size": i.size, "proposals": self.proposals(i)}
                for i in review
            ],
            "torrents": len(torrents),
            "cross": sum(1 for i in ready if len(i.torrents) > 1),
            "liens": sum(max(0, len(i.torrents) - 1) for i in ready),
            "to": self.pinned(path), "auto": self.auto_of(path),
            "ready": bool(ready) and any(routes.values()),
            "swapped": board["swapped"].get(path, []),
        }  # fmt: skip

    # -- The summary of a Ranger -------------------------------------------------------------

    def summary(self, paths: list[str]) -> dict[str, Any]:
        cards = self.cards()
        total: dict[str, Any] = {
            "n": 0, "bytes": 0, "crossing": 0, "torrents": set(), "liens": 0, "cross": 0,
        }  # fmt: skip
        dests: dict[tuple[str, str], dict[str, Any]] = {}
        routed: dict[tuple[str, str, str], int] = {}
        unrouted: dict[tuple[str, str, str], int] = {}
        blocked: list[dict[str, str]] = []
        link_roots: set[str] = set()
        examples: dict[str, list[dict[str, str]]] = {"film": [], "series": []}
        review = 0
        known = set(self.provenances()) | {lib["path"] for lib in self.libraries()}
        seed_index = SeedIndex(self.seeds())
        for prov in paths:
            if prov not in known:
                raise StorageError("This folder is not a provenance.")
            if self._scans.get(prov, {}).get("state") != "ready":
                raise StorageError("The folder is still being read: try again in a moment.")
            review += sum(1 for i in self.todo(prov) if not i.recognised)
            for item in (i for i in self.todo(prov) if i.recognised):
                found = self.route(prov, item, cards)
                lib = found["lib"]
                if lib is None:
                    key = (prov, item.kind, found["why"])
                    unrouted[key] = unrouted.get(key, 0) + 1
                    continue
                example_needed = len(examples[item.kind]) < (3 if item.kind == "film" else 1)
                plan = self.plan_item(item, lib["path"])
                if plan.get("skip"):
                    continue  # already in the library as one file: nothing to range
                members = self._plan_members(item, plan, seed_index)
                why, links = self._seed_plan(item, plan, members)
                if why or plan.get("error"):
                    blocked.append({"name": item.name, "reason": why or plan["error"]})
                    continue
                key2 = (lib["path"], item.kind)
                row = dests.setdefault(key2, {"lib": lib["path"], "kind": item.kind, "n": 0,
                                              "bytes": 0})  # fmt: skip
                row["n"] += 1
                row["bytes"] += item.size
                total["n"] += 1
                total["bytes"] += item.size
                if self._card_of(cards, item.path) != self._card_of(cards, lib["path"]):
                    total["crossing"] += item.size
                total["torrents"].update((t["client_id"], t["hash"]) for t in members)
                total["liens"] += len(links)
                link_roots.update(links)
                total["cross"] += 1 if len(members) > 1 else 0
                if found["routed"]:
                    key3 = (prov, item.kind, lib["path"])
                    routed[key3] = routed.get(key3, 0) + 1
                if example_needed and plan["renames"]:
                    main = plan["renames"][0]
                    examples[item.kind].append({
                        "from": item.name,
                        "to": Path(main["to"]).relative_to(Path(item.path).parent).as_posix(),
                    })  # fmt: skip
        return {
            "paths": paths, "n": total["n"], "bytes": total["bytes"],
            "seconds": round(total["crossing"] / SPEED),
            "dests": sorted(dests.values(), key=lambda d: (d["kind"], d["lib"])),
            "routed": [{"prov": p, "kind": k, "lib": lib, "n": n}
                       for (p, k, lib), n in routed.items()],
            "unrouted": [{"prov": p, "kind": k, "why": w, "n": n}
                         for (p, k, w), n in unrouted.items()],
            "blocked": blocked[:50], "nblocked": len(blocked),
            "torrents": len(total["torrents"]), "liens": total["liens"], "cross": total["cross"],
            "examples": [*examples["film"], *examples["series"]], "review": review,
            "link_root": ", ".join(sorted(link_roots)),
        }  # fmt: skip

    def _plan_members(self, item: Item, plan: dict, index: SeedIndex) -> list[dict]:
        """Include torrents sharing a loose subtitle that will follow a standalone video."""
        top = Path(item.path)
        stationary = {tuple(key) for key in plan.get("stationary_registrations", ())}
        members = {
            (t["client_id"], t["hash"]): t
            for t in index.under(item.path)
            if (t["client_id"], t["hash"]) not in stationary
        }
        for step in plan.get("renames", []):
            if not Path(step["from"]).is_relative_to(top):
                for info in index.under(step["from"]):
                    members[info["client_id"], info["hash"]] = info
        return list(members.values())

    def _client_descriptor(self, top, plan, info, client, root=None):
        """Validate every old torrent name against its physical source and proposed landing."""
        landed = Path(plan["dest"]) / Path(plan["new_top"]).name
        mapped = getattr(client, "client_path", str)
        if root is not None:
            link_root = plain_path(Path(root))
            if not link_root.is_dir() or not os.access(link_root, os.W_OK | os.X_OK):
                raise ValueError(f"Choose a writable Link Folder for {info['client']}.")
            if link_root.is_relative_to(top) or link_root.is_relative_to(landed):
                raise ValueError("Choose a Link Folder outside the item being ranged.")
            if not Path(mapped(str(link_root))).is_absolute():
                raise ValueError("The client needs an absolute, compatible Link Folder path.")
        torrent = client.torrent(info["hash"], with_files=True)
        if torrent is None or not torrent.files:
            raise ValueError(f"{info['client']} did not provide the files of {info['name']}.")
        if why := refusal(torrent):
            raise ValueError(why)
        save = plain_path(Path(torrent.save_path))
        if save != Path(info["save_path"]) or torrent.progress < 1:
            raise ValueError(f"{info['name']} changed in its Torrent Client. Refresh the plan.")
        renames = {Path(step["from"]): Path(step["to"]) for step in plan["renames"]}
        native = root is None
        dest = Path(plan["dest"])
        if native and (
            save != top.parent
            or not all(
                callable(getattr(client, op, None)) for op in ("set_location", "rename_file")
            )
        ):
            raise ValueError("The native client cannot move the complete release from this folder.")
        finals, moving_targets = set(), set()
        names = set()
        for name, size in torrent.files.items():
            rel = relative_path(name)
            if rel in names:
                raise ValueError(f"Duplicate filename in {info['name']}: {name}")
            names.add(rel)
            old = save / rel
            if old in renames:
                final = Path(plan["dest"]) / renames[old].relative_to(top.parent)
            elif old.is_relative_to(top):
                final = landed / old.relative_to(top)
            else:
                raise ValueError(f"{info['name']} also uses files outside the Ranger selection.")
            if native:
                target = final.relative_to(dest)
                transfer_root = dest / rel.parts[0]
                if dest != save and os.path.lexists(transfer_root):
                    raise ValueError(f"The native move would overlap {transfer_root}.")
                if (
                    getattr(client, "rename_within_parent_only", False)
                    and rel.parent != target.parent
                ):
                    raise ValueError(f"{info['client']} cannot relocate files within a torrent.")
                if not final.is_relative_to(landed) or final in finals:
                    raise ValueError("The native client's destination names overlap.")
                plain_path(final)
                if final != old and os.path.lexists(final):
                    raise ValueError(f"{final} already exists.")
                finals.add(final)
                if target != rel:
                    moving_targets.add(final)
            if source_identity(old)[2] != size:
                raise ValueError(f"The file size changed for {old}.")
            if not Path(mapped(str(final))).is_absolute():
                raise ValueError("The client needs an absolute, compatible Link Folder target.")
        if native:
            selected = set(renames)
            if top.is_dir():
                for path in top.rglob("*"):
                    if path.is_symlink():
                        raise ValueError(f"Cannot organise a release containing a link: {path}")
                    if not path.is_dir():
                        selected.add(path)
            else:
                selected.add(top)
            original_names = {dest / rel for rel in names}
            if original_names.intersection(moving_targets):
                raise ValueError("The native rename would overlap another original file.")
            if {save / rel for rel in names} != selected:
                raise ValueError("The native torrent must own all files in the Ranger selection.")
        return {
            "client_id": info["client_id"], "hash": info["hash"], "save_path": str(save),
            **({"link_root": str(link_root)} if not native else {}), "files": dict(torrent.files),
        }  # fmt: skip

    def _seed_plan(self, item: Item, plan: dict, members: list[dict]) -> tuple[str, list[str]]:
        """Check native operations or describe the complete layouts required by a linked move."""
        if any(t.get("linked") for t in members):
            return "This torrent already shares the file through a Link Folder.", []
        if any(t.get("verifying") for t in members):
            return "This torrent is being checked.", []
        if any(t.get("complete") is False for t in members):
            return "Téléchargement en cours : il sera rangé une fois terminé.", []
        if not members or plan.get("error"):
            return "", []
        top, destination = Path(item.path), Path(plan["dest"])
        renames = plan["renames"]
        in_place = top.parent == destination
        clients = []
        for info in members:
            client = self.client_of(info["client_id"])
            if client is None:
                return f"{info['client']} is not reachable.", []
            clients.append(client)
        # If both series folders have the same name, moving to the library root
        # would overlay the existing series. Land inside it under the original
        # pack name, then rename each registered file into its season folder.
        nested_merge = plan.get("merge") and not in_place and top.name == Path(plan["new_top"]).name
        if plan.get("film_collection") or nested_merge:
            if (
                len(members) != 1
                or not callable(getattr(clients[0], "set_location", None))
                or not callable(getattr(clients[0], "rename_file", None))
                or getattr(clients[0], "rename_within_parent_only", False)
            ):
                return (
                    "This collection needs a client that can move files between folders.",
                    [],
                )
            info = members[0]
            current = clients[0].torrent(info["hash"], with_files=True)
            if (
                current is None
                or current.progress != 1
                or Path(current.save_path) != top.parent
                or not current.files
            ):
                return "The client could not confirm the complete collection.", []
            registered_sizes = {
                top.parent / relative_path(name): size for name, size in current.files.items()
            }
            paths = [p for p in top.rglob("*") if p.is_file()]
            if (
                any(p.is_symlink() for p in top.rglob("*"))
                or set(registered_sizes) != set(paths)
                or any(p.stat().st_size != registered_sizes[p] for p in paths)
            ):
                return "The torrent and collection folder do not contain the same files.", []
            plan["collection_owner"] = [info["client_id"], info["hash"]]
            plan["collection_files"] = dict(current.files)
            if nested_merge:
                landing = destination / top.name / top.name
                if os.path.lexists(landing):
                    return f"The temporary pack destination already exists: {landing}", []
                by_source = {Path(r["from"]): Path(r["to"]) for r in renames}
                for source in registered_sizes:
                    target = destination / by_source.get(source, source).relative_to(top.parent)
                    if os.path.lexists(target) or target.is_relative_to(landing):
                        return f"The series destination is already occupied: {target}", []
                    if source not in by_source:
                        renames.append({"from": str(source), "to": str(source)})
                plan["nested_merge"] = True
            return "", []
        repoints = [callable(getattr(client, "repoint", None)) for client in clients]
        cross_parent = any(Path(step["from"]).parent != Path(step["to"]).parent for step in renames)
        # In a common series folder, different seasons can have independent owners.
        # The in-place executor journals each filename separately. Check the original
        # registrations before treating these as independent native renames.
        if (
            len(members) > 1
            and in_place
            and Path(plan["new_top"]) == top
            and not plan.get("merge")
            and not plan.get("duplicate")
            and renames
            and not any(repoints)
            and all(callable(getattr(c, "rename_file", None)) for c in clients)
            and not any(
                getattr(c, "rename_within_parent_only", False) and cross_parent for c in clients
            )
            and all(Path(step["to"]).is_relative_to(destination) for step in renames)
        ):
            layouts = [self._registered_files(top, info) for info in members]
            owned = {path for layout in layouts for path in layout}
            if (
                all(layouts)
                and len(owned) == sum(map(len, layouts))
                and all(Path(step["from"]) in owned for step in renames)
            ):
                return "", []
        single_rename = (
            len(members) == 1
            and top.is_file()
            and in_place
            and len(renames) == 1
            and renames[0]["from"] == item.path
            and not plan.get("merge")
            and not (cross_parent and callable(getattr(clients[0], "locate_existing", None)))
        )
        # A locate-only RPC can follow a native mover or retain the original names
        # when a native rename cannot cross directories.
        native_count = repoints.count(False)
        for index, client in enumerate(clients):
            if repoints[index] or not callable(getattr(client, "locate_existing", None)):
                continue
            if cross_parent or (
                native_count > 1 and self.link_root_of(members[index]["client_id"])
            ):
                repoints[index] = True
                native_count -= 1
        compound = bool(renames or plan.get("merge")) and not single_rename
        empty_layout_followers = set()
        if compound and native_count > 1:
            natives = [i for i in range(len(clients)) if not repoints[i]]
            # Keep the client that requires a native move as primary. With two
            # movable clients, prefer one without a Link Folder, then one that
            # can export metainfo for independent verification of a fast recheck.
            primary = max(
                natives,
                key=lambda i: (
                    not getattr(clients[i], "can_move_from_empty_layout", False),
                    not self.link_root_of(members[i]["client_id"]),
                    callable(getattr(clients[i], "export_torrent", None)),
                ),
            )
            for index in natives:
                if index != primary and getattr(
                    clients[index], "can_move_from_empty_layout", False
                ):
                    repoints[index] = True
                    empty_layout_followers.add(index)
        transaction = any(repoints) and compound
        if any(repoints) and plan.get("duplicate") and renames:
            return "This shared duplicate requires a separate review.", []
        if transaction and repoints.count(False) > 1:
            return "This group has several clients that would move the same data.", []
        primary_save = Path(members[0]["save_path"])
        descriptors, links = [], []
        native_primary = None
        for index, (info, client) in enumerate(zip(members, clients, strict=True)):
            shares_native_location = Path(info["save_path"]) == primary_save == top.parent
            secondary_link = index > 0 and (
                (top.is_file() and renames) or (not in_place and not shares_native_location)
            )
            needs_link = transaction or (repoints[index] and renames) or secondary_link
            if not needs_link:
                continue
            native = transaction and not repoints[index]
            root = None if native else self.link_root_of(info["client_id"])
            if not native and not root:
                return f"Dossier de liens requis : {info['name']} ({info['client']}).", []
            try:
                descriptor = self._client_descriptor(top, plan, info, client, root)
            except (OSError, ValueError) as error:
                return str(error), []
            if index in empty_layout_followers:
                descriptor["from_empty_layout"] = True
            if native:
                native_primary = descriptor
                continue
            if repoints[index] and single_rename:
                files = descriptor["files"]
                if len(files) != 1 or Path(info["save_path"]) / next(iter(files)) != top:
                    return f"{info['client']} can only rename the whole single-file torrent.", []
            descriptors.append(descriptor)
            links.extend([descriptor["link_root"]] * len(descriptor["files"]))
        if transaction:
            plan["link_transaction"] = uuid.uuid4().hex
            plan["link_clients"] = descriptors
            if native_primary:
                plan["native_primary"] = native_primary
        return "", links

    # -- Planning one item ---------------------------------------------------------------------

    def _split_editions(self, item: Item, lib: Path, main: list[Path], template: str):
        """Undo an old merge of same-named series when their registrations prove the split."""
        top = Path(item.path)
        if top.parent != lib or len(item.torrents) < 2 or not top.is_dir():
            return None
        slots = [p.with_suffix("") for p in main]
        if len(set(slots)) == len(slots) or str(top) in self.storage.board()["titles"]:
            return None
        registrations = [self._registered_files(top, t) for t in item.torrents]
        if not all(registrations):
            return None
        editions: dict[Path, str] = {}
        for files in registrations:
            for current, original in files.items():
                if current in editions:  # genuine cross-seed
                    return None
                filename = Path(original).stem
                match = re.match(
                    r"^(.+?)[ ._(\-]+((?:19|20)\d{2})[ ._)\-]+S\d{1,2}E\d+", filename, re.I
                )
                editions[current] = (
                    match[2] if match and folded(match[1]) == folded(top.name) else ""
                )
        if any(p not in editions for p in main):
            return None
        by_slot: dict[Path, set[str]] = {}
        for path in main:
            by_slot.setdefault(path.with_suffix(""), set()).add(editions[path])
        years = {y for values in by_slot.values() if len(values) > 1 for y in values if y}
        if not years:
            return None
        renames = []
        targets = set()
        stationary = []
        for member, files in zip(item.torrents, registrations, strict=True):
            if not any(editions[p] in years for p in files):
                # Its verified files stay in the shared folder. It does not participate
                # in the rename, even when both registrations use the same native client.
                stationary.append([member["client_id"], member["hash"]])
                continue
            if any(p.suffix.lower() not in VIDEO or editions[p] not in years for p in files):
                return {"error": "The release does not establish one edition for all its files."}
            for p, original in files.items():
                facts = facts_of({"series": top.name, "year": editions[p]}, original)
                segments = fill(template, facts)
                dest = lib.joinpath(*segments).with_name(segments[-1] + p.suffix.lower())
                if (
                    len(segments) < 2
                    or dest.is_relative_to(top)
                    or os.path.lexists(dest)
                    or dest in targets
                ):
                    return {"error": "The series editions need distinct available destinations."}
                targets.add(dest)
                renames.append({"from": str(p), "to": str(dest)})
        # Only the listed file renames are journaled. No operation on the common folder.
        return {
            "error": "",
            "renames": renames,
            "dest": str(lib),
            "new_top": str(top),
            "merge": False,
            "stationary_registrations": stationary,
        }

    def plan_item(self, item: Item, library: str) -> dict[str, Any]:
        """The renames (inside the item's own folder) and the move that put an item in a
        library under its template, or why not."""
        top, lib = Path(item.path), Path(library)
        template = self.organisation.template(lib, item.kind)
        if why := template_error(template):
            return {"error": why}
        if item.kind in ("music", "audiobook"):
            return self._plan_music(item, lib, template)
        base = top.parent
        if top.is_dir():
            files = sorted(
                p for p in top.rglob("*")
                if p.is_file() and not p.is_symlink() and not junk(p.name)
            )  # fmt: skip
        else:
            files = [top]
        discs = item.catalogue_hash and all(
            Path(name).suffix.lower() == ".iso" for name, _ in item.videos
        )
        if discs and (item.kind == "series" or len(item.videos) > 1):
            # Optical discs can hold several episodes or films. Retain the supplied
            # disc names and ordering instead of inventing episode or film numbers.
            folder = fill(template, facts_of(self._body(item, ""), top.name))[0]
            if not folder or Path(folder).name != folder or folder in {".", ".."}:
                return {"error": "The disc collection needs a valid library folder."}
            new_top = base / folder
            renames = []
            for source in files:
                target = new_top / (source.relative_to(top) if top.is_dir() else source.name)
                landed = lib / target.relative_to(base)
                if source != landed and os.path.lexists(landed):
                    return {"error": f"The disc destination is already occupied: {landed}"}
                if source != target:
                    renames.append({"from": str(source), "to": str(target)})
            return {
                "renames": renames,
                "dest": str(lib),
                "new_top": str(new_top),
                "merge": False,
                "move_first": lib != base,
                "error": "",
            }
        videos = [
            p for p in files if p.suffix.lower() in VIDEO or (discs and p.suffix.lower() == ".iso")
        ]
        sizes = {p: p.stat().st_size for p in videos}
        if not videos:
            return {"error": f"{top.name} no longer holds a video."}
        biggest = max(sizes.values())
        main = [p for p in videos if is_main_video(p, sizes[p], biggest)]
        if not main:
            return {"error": "Only sample videos are present.", "review": True}
        if item.kind == "series" and (split := self._split_editions(item, lib, main, template)):
            return split
        if item.kind == "film":
            from torrentlinker.ranger_collections import edition_layout, plan_collection

            if edition_layout(top, lib, main):
                return {
                    "renames": [],
                    "new_top": str(top),
                    "dest": str(lib),
                    "merge": False,
                    "error": "",
                }
            if collection := plan_collection(top, lib, files, main, template):
                return collection
            parts = {p: part_number(p.name) for p in main}
            if len(main) > 1 and None not in parts.values():
                main = sorted(main, key=lambda p: (parts[p], p.name))  # CD1, CD2… in order
            else:
                main = sorted(main, key=lambda p: -sizes[p])
        # A series collection can include a separately named feature film. Preserve its
        # title in Extras instead of assigning it the first episode's identity.
        features: set[Path] = set()
        if item.kind == "series" and any(re.search(r"S\d+E\d+", v.name, re.I) for v in main):
            features = {
                v
                for v in main
                if not re.search(r"S\d+E\d+", v.name, re.I)
                and (
                    v.parent.name == "Extras"
                    or (
                        v.parent == top
                        and re.search(r"[. (](?:19|20)\d{2}[. )]", v.name)
                        and not episode_number(str(v))
                    )
                )
            }
            main = [v for v in main if v not in features]
        if item.kind == "series":
            # A French hors-série has its own numbering within a season. Retain its
            # explicit release name in Extras; mapping HS01 to E01 loses that distinction.
            features.update(
                v
                for v in main
                if re.search(r"(?<![a-z0-9])S\d{1,2}[ ._-]+HS\d{1,3}(?![a-z0-9])", v.stem, re.I)
            )
            # Credit sequences and explicitly labelled bonus directories describe the
            # parent episode(s), but do not take those episodes' slots.
            for v in videos:
                entry_path = v.relative_to(top) if top.is_dir() else Path(v.name)
                if is_pack_extra(entry_path):
                    features.add(v)
            # When the release supplies a main episode and a separately suffixed cut,
            # keep the latter by its supplied name. Never choose between unrelated files.
            stems = {(v.parent, v.stem.casefold()) for v in main}
            for v in main:
                suffix = re.search(
                    r"(?i)[ ._-]+(?:alternative|alternate|version[ ._-].+|\d{2})$", v.stem
                )
                if (
                    suffix
                    and (v.parent, v.stem[: suffix.start()].casefold()) in stems
                    and re.search(r"(?i)S\d+E\d+", v.stem)
                ):
                    features.add(v)
            main = [v for v in main if v not in features]
            if not main:
                return {"error": "Only specials in this release.", "review": True}
        keep_folder_alias = (
            item.kind == "series" and base == lib and str(top) not in self.storage.board()["titles"]
        )
        # A country and year distinguish the original series from a foreign remake.
        edition = (
            re.match(
                r"^(.+?)[ ._-]+(UK|US|AU)(?:[ ._(\-]+((?:19|20)\d{2})(?=[ )._-]|$)|$)",
                top.name,
                re.I,
            )
            if item.kind == "series" and str(top) not in self.storage.board()["titles"]
            else None
        )
        flat_pack = (
            pack_episode_numbers([Path(item.original_names.get(str(v), str(v))) for v in videos])
            if item.kind == "series"
            else {}
        )
        absolute = (
            absolute_episodes([Path(item.original_names.get(str(v), str(v))) for v in videos])
            if item.kind == "series"
            else {}
        )
        video_facts = {}
        for video in main:
            relative = (
                f"{top.name}/{video.relative_to(top).as_posix()}" if top.is_dir() else video.name
            )
            body = self._body(item, "" if item.original_names else str(video))
            if item.kind == "series" and top.parent == lib and re.search(r" \(\d{4}\)$", top.name):
                body = {**body, "year": top.name[-5:-1]}
            if edition:
                body = {
                    **body,
                    "series": re.sub(r"[._]+", " ", edition[1]) + " " + edition[2].upper(),
                    "year": edition[3] or "",
                }
            # Enrichment may translate a series after it was filed. Its verified
            # folder alias remains the on-disk title on subsequent organisation passes.
            if keep_folder_alias and body.get("series_folder_alias") == top.name:
                body = {**body, "series": top.name}
            if item.kind == "series" and not flat_pack and not body.get("episode"):
                # "Cowboy Bebop Session - part1.mkv" lost its number; the video still says
                # "Session #12".
                if (number := episode_number(str(video))) is not None:
                    body = {**body, "episode": number}
            relative = item.original_names.get(str(video), relative)
            flat = flat_pack.get(Path(item.original_names.get(str(video), str(video))))
            if flat:
                body = {**body, "season": flat[0], "episode": flat[1][0]}
            elif item.kind == "series" and (numbering := season_layout_episode(Path(relative))):
                body = {**body, "season": numbering[0], "episode": numbering[1]}
            video_facts[video] = facts_of(body, relative)
            if flat:
                video_facts[video]["épisode"] = "E".join(f"{n:02}" for n in flat[1])
        if item.kind == "series" and "{année}" in template.split("/")[0]:
            years = {v["année"] for v in video_facts.values()}
            # A year attached to a season number may date that season rather than
            # the series. Only an unambiguous series catalogue identity can replace it.
            season_date = re.search(
                r"(?i)(?:^|[ ._-])(?:S|(?:season|saison)[ ._-]*)\d{1,2}[ ._-]+\(((?:19|20)\d{2})\)",
                top.name,
            )
            if len(years) > 1 or (season_date and years == {season_date[1]}):
                from torrentlinker.media_tracker import plain

                title = plain(item.title)
                matches = {
                    (row["keys"][-1], row["year"])
                    for row in self._known_titles()
                    if row["kind"] == "series" and title in row["keys"]
                }
                if len(matches) == 1 and (year := next(iter(matches))[1]):
                    for facts in video_facts.values():
                        facts["année"] = year
        targets: dict[Path, Path] = {}
        revised_episode = False
        for index, (video, facts) in enumerate(video_facts.items()):
            segments = fill(template, facts)
            original = Path(item.original_names.get(str(video), str(video)))
            if original in absolute and template == DEFAULTS["series"]:
                segments = [
                    segments[0],
                    "Ordre absolu",
                    clean(f"{facts['titre']} E{absolute[original]:02}"),
                ]
            segments[-1] += f" - part{index + 1}" if item.kind == "film" and len(main) > 1 else ""
            if (
                item.kind == "series"
                and re.search(r"S\d+[ ._-]?E\d+", video.stem, re.I)
                and (part := part_number(video.name)) is not None
            ):
                segments[-1] += f" - part{part}"
            if item.kind == "series" and (
                cut := re.search(
                    r"(?i)S\d+E\d+(?:E\d+)*[ ._-]+"
                    r"(SPECIAL|CGI|EXTENDED[ ._-]CUT|ALTERNATE[ ._-]CUT|THEATRICAL[ ._-]CUT|"
                    r"DIRECTOR'?S[ ._-]CUT)(?=$|[ ._-]+(?:MULTI|CUSTOM|FINAL|VFF|VOSTFR|"
                    r"WEB|BluRay|REPACK\d*|PROPER\d*|\d{3,4}p)\b)",
                    original.stem,
                )
            ):
                label = re.sub(r"[._-]+", " ", cut[1]).title()
                segments[-1] += " - " + ("CGI" if label == "Cgi" else label)
            if item.kind == "series" and (
                marker := re.search(
                    r"(?i)(?:^|[ ._-])S\d+E\d+.*?[ ._-](REPACK\d*|PROPER\d*)(?=$|[ ._-])",
                    original.stem,
                )
            ):
                revised_episode = True
                segments[-1] += " - " + marker[1].upper()
            segments[-1] += video.suffix.lower()
            if any(len(os.fsencode(segment)) > 255 for segment in segments):
                return {"error": "The organisation template produced a filename that is too long."}
            targets[video] = base.joinpath(*segments)
        tops = {t.relative_to(base).parts[0] for t in targets.values()}
        if len(tops) > 1:
            return {"error": "The episodes do not give the same folder: give the series a title."}
        first = next(iter(targets.values())).relative_to(base).parts
        layered = len(first) > 1
        new_top = base / first[0]
        target_dir = new_top if item.kind == "series" else next(iter(targets.values())).parent
        for feature in features:
            extra_path = feature.relative_to(top) if top.is_dir() else Path(feature.name)
            extra = target_dir / "Extras"
            if extra_path.parts[0].casefold() == "extras":
                extra_path = Path(*extra_path.parts[1:])
            elif len(extra_path.parts) > 1 and extra_path.parts[0].casefold() in {
                "bonus",
                "featurettes",
            }:
                seasons = {facts["saison"] for facts in video_facts.values()}
                if len(seasons) == 1:
                    extra /= "Saison " + next(iter(seasons))
                extra_path = Path(*extra_path.parts[1:])
            targets[feature] = extra / extra_path
        for other in files:
            if other in targets:
                continue
            owner = next(
                (
                    v
                    for v in sorted((*main, *features), key=lambda p: -len(p.stem))
                    if v.parent == other.parent and other.name.startswith(v.stem + ".")
                ),
                None,
            )
            if other.suffix.lower() in SIDECARS and owner is not None:
                tail = other.name[len(owner.stem) :]
                targets[other] = targets[owner].with_name(targets[owner].stem + tail)
            elif top.is_dir() and layered:
                targets[other] = target_dir / other.relative_to(top)
        if not top.is_dir():  # a lone file: the subtitles beside it follow
            video = main[0]
            for neighbour in sorted(base.iterdir()):
                if neighbour.suffix.lower() in SIDECARS and neighbour.name.startswith(video.stem):
                    tail = neighbour.name[len(video.stem) :]
                    targets[neighbour] = targets[video].with_name(targets[video].stem + tail)
        if item.kind == "series" and not os.path.lexists(lib / new_top.name):
            # The series already in the library under another case or accent joins it:
            # "Shingeki No Kyojin" goes into "Shingeki no Kyojin".

            # Or under another of its names: the indexes know a series' French and original
            # titles, so "L'Attaque des Titans" joins "Shingeki no Kyojin".
            names = self.series_names(new_top.name)
            dated = re.search(r" \(\d{4}\)$", new_top.name)
            if dated and top.parent != lib:
                # A dated release may be a remake of the undated series already here.
                # Only collapse a proven cosmetic alias of the same dated edition.
                names = {folded(new_top.name)}
            twin = next((d for d in lib.iterdir() if d.is_dir() and folded(d.name) in names), None)
            if twin is not None:
                # Its episodes take the series' name too: "Monty Python's Flying Circus S03E27".
                renamed, old_name = base / twin.name, new_top.name

                def joined(b: Path) -> Path:
                    if not b.is_relative_to(new_top):
                        return b
                    moved = renamed / b.relative_to(new_top)
                    if moved.name.startswith(old_name):
                        moved = moved.with_name(twin.name + moved.name[len(old_name) :])
                    return moved

                targets = {a: joined(b) for a, b in targets.items()}
                new_top = renamed
        renames = [{"from": str(a), "to": str(b)} for a, b in targets.items() if a != b]
        if top.is_dir() and not layered and any(p not in targets for p in files):
            if item.torrents:
                return {
                    "error": "This template has no folder: the torrent's other files cannot follow."
                }
        across = os.stat(base).st_dev != os.stat(lib).st_dev
        if not across and base != lib and new_top != top and os.path.lexists(new_top):
            return {"error": f"« {new_top.name} » existe déjà dans {base.name}."}
        # Two files given one name (a release numbering two episodes 31) is checked before
        # anything moves: the item waits in À vérifier instead of half moving.
        seen: dict[Path, Path] = {}
        for source, target in targets.items():
            if target in seen:
                return {
                    "error": f"Deux fichiers recevraient le même nom « {target.name} » : "
                    f"{seen[target].name} et {source.name}. Corrigez le nom de l'un d'eux.",
                    "review": True,
                }
            seen[target] = source
        landed = lib / new_top.name
        # Two names of one file (a Sonarr or Radarr hardlink) are one file: nothing is
        # moved beside it, and nothing goes to the trash (#239).
        if item.kind == "series" and (twin_name := _episode_twin(landed, main)):
            return _one_file_plan(
                top, lib, f"« {twin_name} » est déjà dans la série (même fichier)."
            )
        # The same media already in the library (a copy an earlier run could not finish):
        # one of the two goes to the trash instead of failing on the name.
        for other in dict.fromkeys((landed, lib / top.name)):
            if other != top and os.path.lexists(other) and one_file(top, other):
                return _one_file_plan(top, lib, f"« {other.name} » est déjà dans la bibliothèque.")
            if other != top and os.path.lexists(other) and same_media(top, other):
                return {
                    "renames": renames, "new_top": str(new_top), "dest": str(lib),
                    "duplicate": str(other), "error": "",
                }  # fmt: skip
        holds_video = landed.is_dir() and any(
            p.suffix.lower() in VIDEO for p in landed.rglob("*") if p.is_file()
        )
        version = (
            landed if holds_video and top != landed
            else _twin(lib, landed, top)
        )  # fmt: skip
        if item.kind == "film" and version is not None and one_file(top, version):
            return _one_file_plan(top, lib, f"« {version.name} » est déjà dans la bibliothèque.")
        if item.kind == "film" and version is not None:
            # Another version of the film is in the library already, under this name or the
            # same title and year with or without its TMDB id: the better one stays.
            return {
                "renames": renames, "new_top": str(new_top), "dest": str(lib),
                "duplicate": str(version), "keep": self.better(top, version), "error": "",
            }  # fmt: skip
        if not renames and top.is_relative_to(lib):
            # Every file is already where its name says (a season in its series' folder):
            # nothing to do, never a merge with itself.
            return {"renames": [], "new_top": str(top), "dest": str(lib), "merge": False,
                    "error": ""}  # fmt: skip
        merge = False
        if os.path.lexists(landed) and new_top != landed:
            # Another season, or another part of a season, of a series already in the library
            # joins its folder: only a file already there stops it.
            if item.kind != "series" or not landed.is_dir():
                return {"error": f"« {new_top.name} » existe déjà dans {lib.name}."}
            taken = sorted(
                t.relative_to(base) for t in targets.values()
                if os.path.lexists(lib / t.relative_to(base))
            )  # fmt: skip
            if taken:
                return {"error": f"« {taken[0]} » existe déjà dans {lib.name}."}
            merge = True
        return {
            "renames": renames, "new_top": str(new_top), "dest": str(lib), "merge": merge,
            "error": "",
            **({"move_first": True}
               if (item.original_names or revised_episode) and top.parent != lib else {}),
        }  # fmt: skip

    def _plan_music(self, item: Item, lib: Path, template: str) -> dict[str, Any]:
        """A music item under the library's template, from its tags (#266): each track, and the
        cover or booklet beside it, goes to its album's folder in the artist's folder."""
        from torrentlinker.music_organisation import (
            AUDIO,
            AUDIOBOOK,
            DISC_FOLDER,
            plan_music,
        )

        book = item.kind == "audiobook"  # the author, the book and its chapters (#271)
        top = Path(item.path)
        base = top.parent
        files = sorted(
            p for p in (top.rglob("*") if top.is_dir() else [top])
            if p.is_file() and not p.is_symlink() and not junk(p.name)
        )  # fmt: skip
        tagged = []
        for path in (p for p in files if p.suffix.lower() in (AUDIOBOOK if book else AUDIO)):
            tags = self.tag_reader(path)
            if tags is None or not tags.artist or not tags.album:
                what = "author or title" if book else "artist or album"
                return {"error": f"{path.name} has no {what} tag.", "review": True}
            tagged.append((path, tags))
        if not tagged:
            return {"error": f"{top.name} no longer holds {'an audiobook' if book else 'music'}."}
        editions = (
            plan_music(tagged, template, audiobook_facts, discs=False)
            if book
            else plan_music(tagged, template)
        )
        targets: dict[Path, Path] = {}
        folders: dict[Path, Path] = {}  # an edition's source folder, and where its album goes
        for edition in editions:
            for move in edition["moves"]:
                segments = move["segments"]
                if any(len(os.fsencode(s)) > 255 for s in segments):
                    return {
                        "error": "The organisation template produced a filename that is too long."
                    }
                targets[move["source"]] = base.joinpath(*segments)
            from torrentlinker.music_organisation import album_folder

            folders[album_folder(edition["moves"][0]["source"])] = base.joinpath(*edition["folder"])
        if len({t.relative_to(base).parts[0] for t in targets.values()}) > 1:
            return {
                "error": "The files do not give the same author folder." if book
                else "The tracks do not give the same artist folder.",
                "review": True,
            }  # fmt: skip
        for other in files:
            if other in targets:
                continue
            source = next((f for f in folders if other.is_relative_to(f)), None)
            if source is None:
                continue
            relative = other.relative_to(source)
            if (
                relative.parts
                and DISC_FOLDER.fullmatch(relative.parts[0])
                and len(relative.parts) > 1
            ):
                relative = Path(*relative.parts[1:])  # a cover in a disc folder joins the album
            targets[other] = folders[source] / relative
        new_top = base / next(iter(targets.values())).relative_to(base).parts[0]
        seen: dict[Path, Path] = {}
        for source, target in targets.items():
            if target in seen:
                return {
                    "error": f"Deux fichiers recevraient le même nom « {target.name} » : "
                    f"{seen[target].name} et {source.name}.",
                    "review": True,
                }
            seen[target] = source
        renames = [{"from": str(a), "to": str(b)} for a, b in targets.items() if a != b]
        across = os.stat(base).st_dev != os.stat(lib).st_dev
        # A seeded release moves to the library as it is named, with its torrent, and is
        # renamed there: the client never has to move a folder that is not its own.
        first = bool(item.torrents) and base != lib and not self.storage.link_into_library()
        if not first and not across and base != lib and new_top != top:
            if os.path.lexists(new_top):
                return {"error": f"« {new_top.name} » existe déjà dans {base.name}."}
        landed = lib / new_top.name
        if not renames and top.is_relative_to(lib):
            return {"renames": [], "new_top": str(top), "dest": str(lib), "merge": False,
                    "error": ""}  # fmt: skip
        merge = False
        if os.path.lexists(landed) and new_top != landed:
            if not landed.is_dir():
                return {"error": f"« {new_top.name} » existe déjà dans {lib.name}."}
            taken = sorted(
                t.relative_to(base) for t in targets.values()
                if os.path.lexists(lib / t.relative_to(base))
            )  # fmt: skip
            if taken:
                return {"error": f"« {taken[0]} » existe déjà dans {lib.name}."}
            merge = not first
        return {"renames": renames, "new_top": str(new_top), "dest": str(lib), "merge": merge,
                "error": "", **({"move_first": True} if first else {})}  # fmt: skip

    def plan(self, entry: dict[str, Any]) -> dict[str, Any]:
        """What ranging one queued item does, worked out as it runs: where it goes (the
        provenance's link, else the placement rule now), then its renames and its move."""
        if entry.get("plan"):
            return {**entry["plan"], "resumed": True}
        top = Path(entry["from"])
        # A queued scan can reach the worker just after the move removes its
        # temporary landing folder. Resume saved work above, and distinguish a
        # vanished automatic item from a missing root or an inaccessible path.
        if entry.get("automatic_backlog") and entry.get("prov"):
            root = Path(entry["prov"])
            if top != root and top.is_relative_to(root) and root.is_dir():
                try:
                    top.lstat()
                except FileNotFoundError:
                    return {"skip": "Source no longer present in the managed folder."}
        if not os.path.lexists(top):
            return {"error": f"{top} n'existe plus."}
        # A download can finish between the summary and the job. Choose its move or
        # hardlink using current client ownership, including torrents sharing a sidecar.
        index = SeedIndex(self.current_seeds(top))
        if entry.get("automatic_backlog") and top.is_file() and part_number(top.name):
            for member in index.under(str(top)):
                if top.parent != Path(member["save_path"]) and self._registered_series(
                    top.parent, member
                ):
                    return {"error": "The complete registered series is scheduled as one item."}
        if entry.get("automatic") and self.replacement_holds(
            top, ((t["client_id"], t["hash"]) for t in index.under(str(top)))
        ):
            return {"skip": "The replacement is managing these files."}
        item = self._item_of(entry, index)
        if item is None:
            return {"error": f"{top.name} no longer holds a video."}
        if not item.recognised:
            return {
                "error": "This item has no title yet: it is never moved before you give it one."
            }
        library = entry.get("to")
        if not library:
            found = self.route(
                entry.get("prov", ""), item, self.cards(), keep=entry.get("keep") or ""
            )
            if found["lib"] is None:
                reasons = {"no-room": "Aucune bibliothèque n'a la place.",
                           "no-library": "Aucune bibliothèque organisée pour ce type."}  # fmt: skip
                return {"error": reasons.get(found["why"], "Pas de bibliothèque.")}
            library = found["lib"]["path"]
        if not entry.get("override") and (why := self.storage.owner_of(Path(library))):
            return {"error": why}  # never into the library another app manages
        plan = self.plan_item(item, library)
        if plan.get("skip"):
            return plan
        members = self._plan_members(item, plan, index)
        if self._links_into(item, plan, members):
            plan["hardlink"] = True  # the torrent stays where it is (ADR-0035)
            return plan
        why, _ = self._seed_plan(item, plan, members)
        return {"error": why} if why else plan

    def _links_into(self, item: Item, plan: dict, members: list[dict]) -> bool:
        """Link into the library: a seeded release on the library's own disk is hardlinked
        there and its torrent left alone. Another disk, or a release no torrent seeds, goes
        the way it always did."""
        top, lib = Path(item.path), Path(plan.get("dest", ""))
        if (
            not members
            or plan.get("error")
            or plan.get("duplicate")
            or plan.get("move_first")
            or not self.storage.link_into_library()
            or top.parent == lib
            or top.is_relative_to(lib)
            or any(m.get("linked") or m.get("verifying") or m.get("complete") is False
                   for m in members)
        ):  # fmt: skip
            return False
        try:
            return file_tasks.same_device(top.parent, lib)
        except OSError:
            return False

    def _item_of(self, entry: dict[str, Any], index: SeedIndex) -> Item | None:
        path = entry["from"]
        item = self._find(path)
        if item is not None and item.catalogue_hash:
            if [m["hash"] for m in index.under(path)] != [item.catalogue_hash]:
                return None
            return self._catalogued_item(
                Path(path),
                None if Path(item.videos[0][0]).suffix.lower() == ".iso" else item,
                index.under(path),
            )
        if item is not None and item.original_names:
            members = index.under(path)
            return self._registered_series(Path(path), members[0]) if len(members) == 1 else None
        if Path(path).is_dir() and (item is None or item.kind != "series"):
            members = index.under(path)
            if len(members) == 1 and any(part_number(p.name) for p in Path(path).iterdir()):
                item = self._registered_series(Path(path), members[0]) or item
        if item is not None:
            item.torrents = index.under(path)
            return item
        # Read again after a restart: as the provenance reads it (a folder of series), and
        # never turned from the series it was queued as into a film.
        prov = entry.get("prov", "")
        series = entry.get("kind") == "series" or any(
            str(f.path) == prov and f.kind == ContentKind.SERIES for f in self.library_folders()
        )
        match = one(Path(path), self._bodies.get(prov, {}), self.storage.board()["titles"], series)
        if match is not None and entry.get("kind") == "series":
            match.kind = "series"
        if match is not None:
            match.torrents = index.under(path)
        if match is None or not match.recognised:
            return self._catalogued_item(Path(path), match, index.under(path)) or match
        return match

    # -- After a job ----------------------------------------------------------------------------

    def settle(self, prov: str, libraries: list[str]) -> bool:
        """A provenance that was a Library Folder and is now empty is replaced in the settings
        by the organised libraries that took its content; Member grants follow."""
        if self.roles().get(prov) != "prov" or not libraries:
            return False
        if prov not in {str(f.path) for f in self.library_folders()}:
            return False
        self._scans[prov] = {"state": "scanning", "items": []}
        self._scans[prov] = {"state": "ready", "items": self._discover(prov), "at": time.time()}
        if self._scans[prov]["items"]:
            return False
        news = [Path(p) for p in dict.fromkeys(libraries)]
        self.swap(Path(prov), news)
        self.storage.update_board(
            lambda board: board["swapped"].__setitem__(prov, [str(p) for p in news])
        )
        return True


class RangerQueue:
    """The batches the Owner (or Auto) queued, kept on disk: a stop never loses what is left."""

    def __init__(
        self, directory: Path, board: Board, tasks: Callable[[], Any], now=time.time
    ) -> None:
        self.board, self.tasks, self.now = board, tasks, now
        self.followed_library: Callable[[str, str], str] = lambda *_: ""
        self._overridden: set[str] = set()  # batches the Owner let into a managed folder
        self._lock = threading.RLock()
        self._db = sqlite3.connect(directory / "ranger.sqlite", check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        with self._db:
            self._db.executescript(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY, label TEXT, actor TEXT, created REAL, state TEXT);
                CREATE TABLE IF NOT EXISTS items (
                    job TEXT, seq INTEGER, prov TEXT, top TEXT, kind TEXT, title TEXT,
                    state TEXT, reason TEXT DEFAULT '', note TEXT DEFAULT '',
                    dest TEXT DEFAULT '', plan TEXT DEFAULT '', PRIMARY KEY (job, seq));
                CREATE TABLE IF NOT EXISTS pack_members (
                    job TEXT, seq INTEGER, client TEXT, hash TEXT,
                    PRIMARY KEY(job, seq, client, hash));
                """
            )
            if "keep" not in {r["name"] for r in self._db.execute("PRAGMA table_info(items)")}:
                self._db.execute("ALTER TABLE items ADD COLUMN keep TEXT DEFAULT ''")

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def _arrivals(self) -> dict[Path, str]:
        """A cross-folder move lands under the release name before the client follows it."""
        return {
            Path(dest) / Path(top).name: job
            for top, dest, job in self._db.execute(
                "SELECT top,dest,job FROM items WHERE state IN ('running','queued') "
                "AND dest!='' AND plan!=''"
            )
            if Path(top).parent != Path(dest)
        }

    def enqueue(
        self, label: str, actor: str, rows: list[dict[str, Any]], override: bool = False
    ) -> str:
        """Keep a batch, then run it as one Tâche. `rows`: {top, prov, kind, title, keep?}. An
        item in a folder a connected Sonarr or Radarr manages is refused, naming it, unless the
        Owner overrides this batch; Auto and the backlog leave it alone and queue nothing (#241)."""
        storage = self.board.storage
        if actor in (AUTO_ACTOR, BACKLOG_ACTOR):
            rows = [
                r
                for r in rows
                if not storage.owner_of(Path(r["top"]))
                and not self.board.replacement_holds(Path(r["top"]), r.get("pack_members", ()))
            ]
            if not rows:
                return ""
        else:
            storage.refuse_owned(*(r["top"] for r in rows), override=override)
        identifier = uuid.uuid4().hex[:12]
        if override:
            self._overridden.add(identifier)
        with self._lock, self._db:
            if actor in (AUTO_ACTOR, BACKLOG_ACTOR):
                active = {
                    r["top"]: r["job"]
                    for r in self._db.execute(
                        "SELECT top,job FROM items WHERE state IN ('queued','running')"
                    )
                }
                claims = {
                    (r["client"], r["hash"]): r["job"]
                    for r in self._db.execute(
                        "SELECT m.* FROM pack_members m JOIN items i USING(job,seq) "
                        "WHERE i.state IN ('queued','running')"
                    )
                }
                arrivals = self._arrivals()
                pending = []
                for row in rows:
                    members = row.get("pack_members", ())
                    existing = active.get(row["top"]) or next(
                        (claims[key] for key in members if key in claims), None
                    )
                    if not existing and not members:
                        existing = next(
                            (
                                job
                                for path, job in arrivals.items()
                                if Path(row["top"]).is_relative_to(path)
                            ),
                            None,
                        )
                    if existing:
                        continue
                    pending.append(row)
                    active[row["top"]] = identifier
                    claims.update((key, identifier) for key in members)
                if rows and not pending:
                    assert existing is not None
                    return existing
                rows = pending
            self._db.execute(
                "INSERT INTO jobs VALUES (?,?,?,?,'queued')", (identifier, label, actor, self.now())
            )
            self._db.executemany(
                "INSERT INTO items (job, seq, prov, top, kind, title, keep, state)"
                " VALUES (?,?,?,?,?,?,?,'queued')",
                [
                    (
                        identifier,
                        n,
                        r["prov"],
                        r["top"],
                        r["kind"],
                        r.get("title", ""),
                        r.get("keep", ""),
                    )
                    for n, r in enumerate(rows)
                ],
            )
            self._db.executemany(
                "INSERT OR IGNORE INTO pack_members VALUES (?,?,?,?)",
                [
                    (identifier, n, client, infohash)
                    for n, row in enumerate(rows)
                    for client, infohash in row.get("pack_members", ())
                ],
            )
        self._launch(identifier)
        return identifier

    def _retire_stale(self, index: SeedIndex) -> None:
        """Retain journal history and any saved move, retire obsolete automatic work."""
        rows = self._db.execute(
            "SELECT i.job,i.seq,i.top,i.prov FROM items i JOIN jobs j ON i.job=j.id "
            "WHERE i.state='queued' AND COALESCE(i.plan,'')='' AND j.actor IN (?,?) "
            "ORDER BY j.created,i.seq",
            (AUTO_ACTOR, BACKLOG_ACTOR),
        ).fetchall()
        seen = set()
        arrivals = self._arrivals()
        for row in rows:
            path, root = Path(row["top"]), Path(row["prov"])
            if not path.is_relative_to(root) or not root.is_dir():
                continue
            try:
                path.stat()
            except FileNotFoundError:
                reason = "Source no longer present in the managed folder."
            except OSError:
                continue
            else:
                if any(
                    str(p) in index.by_top
                    for p in path.parents
                    if p.is_relative_to(root) and p != root
                ):
                    reason = "Superseded by whole torrent pack."
                elif any(path.is_relative_to(arrival) for arrival in arrivals):
                    reason = "The running move already owns this destination."
                elif path in seen:
                    reason = "Already queued for organisation."
                else:
                    seen.add(path)
                    continue
            self._db.execute(
                "UPDATE items SET state='skipped',reason=? WHERE job=? AND seq=?",
                (reason, row["job"], row["seq"]),
            )

    def reconcile(self) -> None:
        """Finish eligible work left in managed folders, even after a restart or missed poll."""
        library_kinds = {lib["path"]: lib["kind"] for lib in self.board.libraries()}
        roots = set(library_kinds)
        sources = {str(path) for path in self.board.auto_roots()}
        folders = roots | sources
        if not folders:
            return
        self.board.refresh_backlog(folders)
        index = SeedIndex(self.board.seeds())
        with self._lock, self._db:
            self._retire_stale(index)
            recent = self._db.execute(
                "SELECT i.top FROM items i JOIN jobs j ON i.job=j.id "
                "WHERE i.state IN ('queued','running') OR (j.created > ? AND i.state != 'skipped')",
                (self.now() - 900,),
            ).fetchall()
        busy = {Path(row[0]) for row in recent}
        rows = []
        for folder in sorted(folders):
            if not self.board.ready(folder):
                continue
            for item in self.board.todo(folder):
                path = Path(item.path)
                if folder in sources or item.torrents:
                    if not item.torrents:
                        continue
                    # Discovery can split a season with independently titled episodes into
                    # several entries. Move the registered release as a unit, like AutoTidy.
                    tops = set()
                    for parent in (path, *path.parents):
                        if (
                            str(parent) in index.by_top
                            and parent.is_relative_to(folder)
                            and str(parent) != folder
                        ):
                            tops.add(parent)
                            break
                    for torrent in () if tops else item.torrents:
                        save = Path(torrent["save_path"])
                        if path.is_relative_to(save) and (parts := path.relative_to(save).parts):
                            tops.add(save / parts[0])
                    if len(tops) != 1:
                        continue
                    path = tops.pop()
                    if not path.is_relative_to(folder) or str(path) == folder:
                        continue
                # A library scan can overlap a move. Its snapshot may still name the
                # former source after the stale queue row was retired.
                if not path.exists() or self.board.storage.owner_of(path):
                    continue  # gone, or a folder another app manages (#241)
                if not item.recognised or any(
                    path.is_relative_to(other) or other.is_relative_to(path) for other in busy
                ):
                    continue
                if any(
                    t.get("complete") is not True or t.get("linked") or t.get("verifying")
                    for t in item.torrents
                ):
                    continue
                if folder in roots:
                    if path != Path(item.path):
                        whole = self.board._item_of({"from": str(path), "prov": folder}, index)
                        if whole is None or not whole.recognised:
                            continue
                        item = whole
                    try:
                        plan = self.board.plan_item(item, folder)
                    except FileNotFoundError:
                        continue
                    if plan.get("error") or plan.get("duplicate"):
                        continue
                    if (
                        not plan["renames"]
                        and str(path) == plan["new_top"]
                        and library_kinds[folder] == ("films" if item.kind == "film" else "series")
                    ):
                        continue
                rows.append(
                    {
                        "top": str(path),
                        "prov": folder,
                        "kind": item.kind if path == Path(item.path) else "",
                        "pack_members": [
                            (t["client_id"], t["hash"])
                            for t in item.torrents
                            if t.get("client_id") and t.get("hash")
                        ],
                    }
                )
                busy.add(path)
        if rows:
            self.enqueue("Ranger les éléments en attente", BACKLOG_ACTOR, rows)

    def resume(self) -> int:
        """After a restart: what was running goes back to the queue, and every batch with
        items left is run again; items already done are never repeated."""
        with self._lock, self._db:
            self._db.execute("UPDATE items SET state='queued' WHERE state='running'")
            if self._db.execute("SELECT 1 FROM items WHERE state='queued' LIMIT 1").fetchone():
                try:
                    index = SeedIndex(self.board.seeds())
                except StorageError:
                    logger.warning("Client unavailable during startup queue reconciliation.")
                else:
                    self._retire_stale(index)
                    for row in self._db.execute(
                        "SELECT job,seq,top FROM items WHERE state='queued'"
                    ).fetchall():
                        self._db.executemany(
                            "INSERT OR IGNORE INTO pack_members VALUES (?,?,?,?)",
                            [
                                (row["job"], row["seq"], t["client_id"], t["hash"])
                                for t in index.by_top.get(row["top"], ())
                            ],
                        )
            jobs = [
                r["job"]
                for r in self._db.execute(
                    "SELECT DISTINCT job FROM items WHERE state='queued'"
                ).fetchall()
            ]
            finished = [
                row[0]
                for row in self._db.execute(
                    "SELECT id FROM jobs WHERE state IN ('queued','running') AND NOT EXISTS "
                    "(SELECT 1 FROM items WHERE job=jobs.id AND state='queued')"
                )
            ]
        for identifier in finished:
            self._job_done(identifier)
        for identifier in jobs:
            self._launch(identifier, resumed=True)
        return len(jobs)

    def _launch(self, identifier: str, resumed: bool = False) -> None:
        with self._lock:
            job = self._db.execute("SELECT * FROM jobs WHERE id=?", (identifier,)).fetchone()
            rows = self._db.execute(
                "SELECT * FROM items WHERE job=? AND state='queued' ORDER BY seq", (identifier,)
            ).fetchall()
            if not rows:
                return
            self._db.execute("UPDATE jobs SET state='queued' WHERE id=?", (identifier,))
            self._db.commit()
        items = [
            {"from": r["top"], "to": "", "job": identifier, "seq": r["seq"], "prov": r["prov"],
             "kind": r["kind"], "title": r["title"], "keep": r["keep"] or "",
             "automatic": job["actor"] in (AUTO_ACTOR, BACKLOG_ACTOR),
             "automatic_backlog": job["actor"] == BACKLOG_ACTOR,
             "override": identifier in self._overridden,
             **({"plan": json.loads(r["plan"])} if r["plan"] else {})}
            for r in rows
        ]  # fmt: skip
        label = job["label"] + (" (reprise)" if resumed else "")
        self.tasks().submit(
            "ranger", items, job["actor"], "skip", label=label,
            on_item=self._item_done, on_done=lambda _: self._job_done(identifier),
        )  # fmt: skip

    def planner(self, entry: dict[str, Any]) -> dict[str, Any]:
        with self._lock, self._db:
            current = self._db.execute(
                "SELECT state,reason FROM items WHERE job=? AND seq=?", (entry["job"], entry["seq"])
            ).fetchone()
            if current and current["state"] == "skipped":
                return {"skip": current["reason"]}
            self._db.execute(
                "UPDATE items SET state='running' WHERE job=? AND seq=?",
                (entry["job"], entry["seq"]),
            )
            self._db.execute("UPDATE jobs SET state='running' WHERE id=?", (entry["job"],))
        if (
            entry.get("automatic_backlog")
            and not entry.get("plan")
            and (
                entry["from"] in self.board.storage.board()["kept"]
                or not (
                    self.board.roles().get(entry["prov"]) == "lib"
                    or Path(entry["prov"]) in self.board.auto_roots()
                )
            )
        ):
            return {"error": "Automatic organisation is disabled for this item."}
        members = []
        if entry.get("automatic"):
            with self._lock:
                members = [
                    (r["client"], r["hash"])
                    for r in self._db.execute(
                        "SELECT client,hash FROM pack_members WHERE job=? AND seq=?",
                        (entry["job"], entry["seq"]),
                    )
                ]
        if (
            entry.get("automatic_backlog")
            and not entry.get("plan")
            and not entry.get("keep")
            and self.board.roles().get(entry["prov"]) != "lib"
        ):
            # A fast download can finish between completion polls. Recover the same
            # follow destination that the completion watcher would have sent with it.
            destinations = {
                lib for client, key in members if (lib := self.followed_library(client, key))
            }
            if len(destinations) > 1:
                return {"error": "These followed titles have different destination libraries."}
            entry["keep"] = next(iter(destinations), "")
        plan = self.board.plan(entry)
        if entry.get("automatic"):
            paths = {Path(entry["from"])}
            if plan.get("duplicate"):
                paths.add(Path(plan["duplicate"]))
            if plan.get("dest") and plan.get("new_top"):
                paths.add(Path(plan["dest"]) / Path(plan["new_top"]).name)
            if any(self.board.replacement_holds(path, members) for path in paths):
                return {"skip": "The replacement is managing these files."}
        if entry.get("automatic_backlog") and plan.get("duplicate"):
            plan = {"error": "Two editions share a destination. Review which edition to keep."}
        with self._lock, self._db:
            self._db.execute(
                "UPDATE items SET state='running', dest=?, plan=?, keep=? WHERE job=? AND seq=?",
                (plan.get("dest", ""), json.dumps(plan) if not plan.get("error") else "",
                 entry.get("keep", ""), entry["job"], entry["seq"]),
            )  # fmt: skip
        return plan

    def _item_done(self, task: dict[str, Any], item: dict[str, Any]) -> None:
        meta = item["meta"]
        with self._lock, self._db:
            self._db.execute(
                "UPDATE items SET state=?, reason=?, note=? WHERE job=? AND seq=?",
                (item["state"], item["reason"], item["note"], meta["job"], meta["seq"]),
            )
            row = self._db.execute(
                "SELECT prov, top, dest FROM items WHERE job=? AND seq=?",
                (meta["job"], meta["seq"]),
            ).fetchone()
        if row is not None and item["state"] == "done":
            # The board's counts follow the batch: the item leaves its provenance at once, and
            # its library is read again now and then.
            self.board.moved(row["prov"], row["top"], row["dest"])

    def _job_done(self, identifier: str) -> None:
        with self._lock, self._db:
            # A resumed worker only sees the unfinished items. The journal includes
            # outcomes from before the restart as well.
            states = {
                row[0]
                for row in self._db.execute(
                    "SELECT DISTINCT state FROM items WHERE job=?", (identifier,)
                )
            }
            if states & {"queued", "running"}:
                state = "running"
            elif "cancelled" in states:
                state = "cancelled"
            elif states <= {"done", "skipped"}:
                state = "done"
            else:
                state = "failed"
            self._db.execute("UPDATE jobs SET state=? WHERE id=?", (state, identifier))
            rows = self._db.execute(
                "SELECT prov, dest FROM items WHERE job=? AND state='done'", (identifier,)
            ).fetchall()
        provs = list(dict.fromkeys(r["prov"] for r in self._db.execute(
            "SELECT prov FROM items WHERE job=?", (identifier,)).fetchall()))  # fmt: skip
        self.board.scan(list(dict.fromkeys(r["dest"] for r in rows if r["dest"])))
        for prov in provs:
            libraries = [r["dest"] for r in rows if r["prov"] == prov and r["dest"]]
            try:
                self.board.scan([prov])
                self.board.settle(prov, libraries)
            except Exception:  # noqa: BLE001 - the ranging itself is done
                logger.warning("Could not settle %s.", prov, exc_info=True)

    def active(self) -> list[dict[str, Any]]:
        rows = self._db.execute(
            "SELECT j.id, j.label, j.state, COUNT(i.seq) total,"
            " SUM(i.state IN ('done','skipped','failed','cancelled')) ended"
            " FROM jobs j JOIN items i ON i.job=j.id GROUP BY j.id"
            " HAVING SUM(i.state IN ('queued','running')) > 0"
        ).fetchall()
        return [dict(r) for r in rows]
