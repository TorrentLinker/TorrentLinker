"""Fichiers: the operation journal and the Corbeille, one trash folder per disk (ADR-0029).

Every file operation is written to the journal before it starts, with who asked for it and
how to undo it. Delete always means trash: the item is renamed into its disk's trash folder
(an instant move), remembered with its original path, and purged once the retention passed.
Only emptying the trash deletes data for good.
"""

from __future__ import annotations

import contextlib
import ctypes
import errno
import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import stat
import sys
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from torrentlinker.sqlite_support import concurrent

TRASH_NAME = ".corbeille"
DEFAULT_RETENTION_DAYS = 7
DAY = 86400.0

logger = logging.getLogger(__name__)


class StorageError(ValueError):
    """An operation refused or failed; the message says why."""


def rename_new(source: Path, target: Path) -> None:
    """Rename atomically without overwriting a destination another process just created."""
    if os.name == "nt":
        return os.rename(source, target)
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "darwin" and hasattr(libc, "renamex_np"):
        result = libc.renamex_np(os.fsencode(source), os.fsencode(target), 4)  # RENAME_EXCL
    elif hasattr(libc, "renameat2"):
        result = libc.renameat2(-100, os.fsencode(source), -100, os.fsencode(target), 1)
    else:
        raise StorageError("Atomic rename without overwrite is unavailable on this platform.")
    if result:
        number = ctypes.get_errno()
        raise OSError(number, os.strerror(number), str(target))


def inventory(path: Path) -> dict[Path, tuple[int, ...]]:
    """Identity of every entry, including empty directories. Never follow symlinks."""
    entries: dict[Path, tuple[int, ...]] = {}

    def visit(relative: Path) -> None:
        current = path / relative
        st = current.lstat()
        identity = (st.st_mode, st.st_dev, st.st_ino)
        if stat.S_ISDIR(st.st_mode):
            entries[relative] = identity
            for child in sorted(current.iterdir()):
                visit(relative / child.name)
        else:
            entries[relative] = (*identity, st.st_size, st.st_ctime_ns, st.st_mtime_ns)

    visit(Path("."))
    return entries


def fingerprint(path: Path) -> str:
    contents = [(str(name), ident) for name, ident in inventory(path).items()]
    return hashlib.sha256(json.dumps(contents).encode()).hexdigest()


@dataclass(frozen=True)
class Disk:
    """The storage roots that share one device, with the trash folder that serves them."""

    id: str
    roots: tuple[Path, ...]
    trash: Path
    writable: bool
    reason: str

    @property
    def name(self) -> str:
        return str(self.roots[0])


def _read_only(path: Path) -> str:
    """Why nothing can be written under `path`, or an empty string."""
    try:
        if os.statvfs(path).f_flag & os.ST_RDONLY:
            return "The disk is mounted read-only."
    except OSError as error:
        return f"The disk cannot be read: {error.strerror or error}"
    if not os.access(path, os.W_OK):
        return "The folder is not writable by the application."
    return ""


class FileStorage:
    def __init__(self, directory: Path, roots: tuple[Path, ...], now=time.time) -> None:
        self.roots = tuple(p.resolve() for p in roots)
        self.now = now
        self.mutations = threading.RLock()
        # Who manages a folder (a connected Sonarr or Radarr, #241): the refusal, else None.
        self.owner_of: Callable[[Path], str | None] = lambda path: None
        # The torrents of every enabled client that use a path (it raises when a client does
        # not answer); wired by the app, so a bare storage trusts its caller.
        self.torrents_using: Callable[[Path], list[dict[str, Any]]] = lambda path: []
        # Reads every enabled client once and answers torrents_using for any path from that
        # read. Set by the app; without it each path asks torrents_using.
        self.client_reader: Callable[[], Callable[[Path], list[dict[str, Any]]]] | None = None
        self._client_read: Callable[[Path], list[dict[str, Any]]] | None = None
        self._settings = directory / "files-settings.json"
        self._lock = threading.RLock()
        self._db = concurrent(sqlite3.connect(directory / "files.sqlite", check_same_thread=False))
        self._db.row_factory = sqlite3.Row
        with self._db:
            self._db.executescript(
                """
                CREATE TABLE IF NOT EXISTS ranger_links (id TEXT PRIMARY KEY, state TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS operations (
                    id TEXT PRIMARY KEY, kind TEXT NOT NULL, actor TEXT NOT NULL,
                    started REAL NOT NULL, finished REAL, state TEXT NOT NULL,
                    detail TEXT NOT NULL, undo TEXT NOT NULL DEFAULT '',
                    error TEXT NOT NULL DEFAULT '');
                CREATE TABLE IF NOT EXISTS trash (
                    id TEXT PRIMARY KEY, disk TEXT NOT NULL, name TEXT NOT NULL,
                    original TEXT NOT NULL, stored TEXT NOT NULL, actor TEXT NOT NULL,
                    at REAL NOT NULL, size INTEGER NOT NULL, is_dir INTEGER NOT NULL,
                    reason TEXT NOT NULL DEFAULT '');
                CREATE TABLE IF NOT EXISTS name_pairs (
                    a TEXT NOT NULL, b TEXT NOT NULL, PRIMARY KEY (a, b));
                CREATE TABLE IF NOT EXISTS trash_pairs (
                    id TEXT NOT NULL, other TEXT NOT NULL, PRIMARY KEY (id, other));
                """
            )

            if "identity" not in {r[1] for r in self._db.execute("PRAGMA table_info(trash)")}:
                self._db.execute("ALTER TABLE trash ADD COLUMN identity TEXT NOT NULL DEFAULT ''")

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # Settings ------------------------------------------------------------------------

    def retention_days(self) -> int:
        try:
            value = int(json.loads(self._settings.read_text(encoding="utf-8"))["retention_days"])
        except (OSError, ValueError, KeyError, TypeError):
            return DEFAULT_RETENTION_DAYS
        return value if 1 <= value <= 365 else DEFAULT_RETENTION_DAYS

    def set_retention_days(self, days: int) -> None:
        if not 1 <= days <= 365:
            raise StorageError("Keep the trash between 1 and 365 days.")
        try:
            current = json.loads(self._settings.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            current = {}
        self._settings.write_text(json.dumps({**current, "retention_days": days}), encoding="utf-8")

    def link_into_library(self) -> bool:
        """Link into the library (ADR-0035): on the same disk a finished download is hardlinked
        into its library and the torrent stays where it is. Off by default."""
        try:
            return bool(json.loads(self._settings.read_text(encoding="utf-8"))["link_into_library"])
        except (OSError, ValueError, KeyError, TypeError):
            return False

    def set_link_into_library(self, on: bool) -> None:
        with self._lock:
            try:
                current = json.loads(self._settings.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                current = {}
            self._settings.write_text(
                json.dumps({**current, "link_into_library": bool(on)}), encoding="utf-8"
            )

    def unpack_on_completion(self) -> bool:
        """Unpack on completion (#261, ADR-0007): a release that completes as a rar, zip or 7z
        archive is unpacked next to it and the unpacked copy is ranged. Off by default."""
        try:
            return bool(
                json.loads(self._settings.read_text(encoding="utf-8"))["unpack_on_completion"]
            )
        except (OSError, ValueError, KeyError, TypeError):
            return False

    def set_unpack_on_completion(self, on: bool) -> None:
        with self._lock:
            try:
                current = json.loads(self._settings.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                current = {}
            self._settings.write_text(
                json.dumps({**current, "unpack_on_completion": bool(on)}), encoding="utf-8"
            )

    # The two names of a linked release (ADR-0035) -----------------------------------

    def pair_names(self, first: Path, second: Path) -> None:
        """Record that two top paths are one release under two names."""
        rows = [(str(first), str(second)), (str(second), str(first))]
        with self._lock, self._db:
            self._db.executemany("INSERT OR IGNORE INTO name_pairs VALUES (?,?)", rows)

    def unpair_names(self, first: Path, second: Path) -> None:
        with self._lock, self._db:
            self._db.execute(
                "DELETE FROM name_pairs WHERE (a=? AND b=?) OR (a=? AND b=?)",
                (str(first), str(second), str(second), str(first)),
            )

    def partners(self, path: Path) -> list[Path]:
        """The other names of a release, as recorded when it was linked into its library."""
        rows = self._db.execute("SELECT b FROM name_pairs WHERE a=?", (str(path),)).fetchall()
        return [Path(r["b"]) for r in rows]

    def scrutiny_url(self) -> str:
        try:
            return str(json.loads(self._settings.read_text(encoding="utf-8")).get("scrutiny", ""))
        except (OSError, ValueError, TypeError):
            return ""

    def set_scrutiny_url(self, url: str) -> None:
        url = url.strip()
        if url and not re.fullmatch(r"https?://[^\s/]+(:\d+)?(/\S*)?", url):
            raise StorageError("Enter Scrutiny's address, for example http://scrutiny:8080.")
        try:
            current = json.loads(self._settings.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            current = {}
        self._settings.write_text(json.dumps({**current, "scrutiny": url}), encoding="utf-8")

    def templates(self) -> dict[str, dict[str, str]]:
        """The Organisation naming templates, per Library Folder and Content Kind."""
        try:
            found = json.loads(self._settings.read_text(encoding="utf-8")).get("templates", {})
        except (OSError, ValueError, TypeError):
            return {}
        return found if isinstance(found, dict) else {}

    def set_template(self, folder: str, kind: str, template: str) -> None:
        """Save one template; an empty text brings back the Jellyfin default."""
        with self._lock:
            try:
                current = json.loads(self._settings.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                current = {}
            templates = current.get("templates", {})
            mine = {**templates.get(folder, {})}
            if template:
                mine[kind] = template
            else:
                mine.pop(kind, None)
            templates[folder] = mine
            self._settings.write_text(
                json.dumps({**current, "templates": templates}), encoding="utf-8"
            )

    def auto_tidy(self) -> dict[str, bool]:
        """The old per-Download-Folder "Ranger automatiquement" switches (#212), read once to
        migrate them into the provenance links (#223)."""
        try:
            found = json.loads(self._settings.read_text(encoding="utf-8")).get("auto_tidy", {})
        except (OSError, ValueError, TypeError):
            return {}
        return {k: bool(v) for k, v in found.items()} if isinstance(found, dict) else {}

    # Organisation's board: roles, provenance links, fixed titles (#223) -------------------

    def board(self) -> dict[str, Any]:
        """`roles` {path: lib|prov|none}; `links` {provenance: {to, auto}} (`to` is an organised
        library, empty for Automatique); `titles` {item path: fixed title}; `kept` the items the
        Owner keeps as they are; `swapped` {old Library Folder: its organised libraries}."""
        try:
            found = json.loads(self._settings.read_text(encoding="utf-8")).get("board", {})
        except (OSError, ValueError, TypeError):
            found = {}
        found = found if isinstance(found, dict) else {}
        return {
            "roles": dict(found.get("roles", {})), "links": dict(found.get("links", {})),
            "titles": dict(found.get("titles", {})), "kept": list(found.get("kept", [])),
            "swapped": dict(found.get("swapped", {})),
        }  # fmt: skip

    def update_board(self, change) -> None:
        """Apply `change(board)` to the board and save it."""
        with self._lock:
            try:
                current = json.loads(self._settings.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                current = {}
            board = self.board()
            change(board)
            self._settings.write_text(json.dumps({**current, "board": board}), encoding="utf-8")

    # Disks ---------------------------------------------------------------------------

    def disks(self) -> list[Disk]:
        groups: dict[int, list[Path]] = {}
        for root in self.roots:
            try:
                groups.setdefault(root.stat().st_dev, []).append(root)
            except OSError:
                continue
        result = []
        for device, roots in groups.items():
            ordered = tuple(sorted(roots, key=lambda p: (len(p.parts), str(p))))
            reasons = [_read_only(r) for r in ordered]
            host = next((r for r, why in zip(ordered, reasons, strict=True) if not why), ordered[0])
            result.append(
                Disk(
                    str(device),
                    ordered,
                    host / TRASH_NAME,
                    writable=any(not why for why in reasons),
                    reason="" if any(not why for why in reasons) else reasons[0],
                )
            )
        return sorted(result, key=lambda d: d.name)

    def disk_of(self, path: Path) -> Disk:
        root = self.under_roots(path)
        device = str(root.stat().st_dev)
        for disk in self.disks():
            if disk.id == device:
                return disk
        raise StorageError("This path is on no known disk.")

    def refuse_owned(self, *paths: Path | str, override: bool = False) -> None:
        """Refuse a path another app manages, naming it, unless the Owner overrides this one
        action."""
        if override:
            return
        for path in paths:
            if path and (why := self.owner_of(Path(path))):
                raise StorageError(why)

    @contextlib.contextmanager
    def one_client_read(self) -> Iterator[None]:
        """Hold the file operations and check every path of one action against a single read
        of the clients (#49): a client lists each torrent's files in one request per torrent.
        The read happens at the first check."""
        with self.mutations:
            if self._client_read is not None or self.client_reader is None:
                yield
                return
            reader = self.client_reader
            read: list[Callable[[Path], list[dict[str, Any]]]] = []

            def lazily(path: Path) -> list[dict[str, Any]]:
                if not read:
                    read.append(reader())
                return read[0](path)

            self._client_read = lazily
            try:
                yield
            finally:
                self._client_read = None

    def refuse_used(self, *paths: Path, ignoring: Iterable[tuple[str, str]] = ()) -> None:
        """Refuse paths a torrent of an enabled client still uses, directly, through a hard link
        or through a symlink, or when a client cannot say. `ignoring` holds (client id, hash) of
        a torrent the caller is itself retiring."""
        skipped = {(client, key.lower()) for client, key in ignoring}
        using = self._client_read or (
            self.client_reader() if self.client_reader else self.torrents_using
        )
        for path in paths:
            for info in using(Path(os.path.abspath(path))):
                if (info["client_id"], info["hash"].lower()) not in skipped:
                    raise StorageError(
                        f"{info['name']} ({info['client']}) still uses {Path(path).name}."
                    )

    def under_roots(self, path: Path) -> Path:
        """The storage root holding `path`; refuses anything outside, and symbolic links."""
        candidate = Path(os.path.abspath(path))
        for root in self.roots:
            if candidate == root or candidate.is_relative_to(root):
                current = candidate
                while current != root:
                    if current.is_symlink():
                        raise StorageError(f"Not through a symbolic link: {current}")
                    current = current.parent
                return root
        raise StorageError("This path is outside the configured storage roots.")

    # Journal -------------------------------------------------------------------------

    def begin(self, kind: str, actor: str, detail: dict[str, Any], undo: dict[str, Any]) -> str:
        identifier = uuid.uuid4().hex
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO operations (id, kind, actor, started, state, detail, undo)"
                " VALUES (?, ?, ?, ?, 'pending', ?, ?)",
                (identifier, kind, actor, self.now(), json.dumps(detail), json.dumps(undo)),
            )
        return identifier

    def finish(self, identifier: str, state: str, error: str = "") -> None:
        with self._lock, self._db:
            self._db.execute(
                "UPDATE operations SET state=?, finished=?, error=? WHERE id=?",
                (state, self.now(), error, identifier),
            )

    def finish_item(self, identifier: str, item: dict[str, Any]) -> None:
        """Commit the final state and undo record together, before reporting completion."""
        with self._lock, self._db:
            undo = (
                {"item": {k: item[k] for k in ("from", "final", "undo")}}
                if item.get("undo")
                else {}
            )
            self._db.execute(
                "UPDATE operations SET state='done', finished=?, undo=? WHERE id=?",
                (self.now(), json.dumps(undo), identifier),
            )

    def undo_item(self, identifier: str) -> dict | None:
        row = self._db.execute(
            "SELECT state,undo FROM operations WHERE id=?", (identifier,)
        ).fetchone()
        if row is None or row["state"] != "done":
            raise StorageError("Only a finished operation can be undone.")
        return json.loads(row["undo"]).get("item")

    def journal(self, limit: int = 200) -> list[dict[str, Any]]:
        rows = self._db.execute(
            "SELECT * FROM operations ORDER BY started DESC, rowid DESC LIMIT ?", (limit,)
        ).fetchall()
        trashed = {r["id"] for r in self._db.execute("SELECT id FROM trash").fetchall()}
        return [
            {
                "undoable": r["state"] == "done"
                and (
                    (r["kind"] == "trash" and json.loads(r["undo"]).get("restore") in trashed)
                    or (
                        r["kind"] in {"move", "rename", "ranger"}
                        and "item" in json.loads(r["undo"])
                    )
                ),
                "id": r["id"],
                "kind": r["kind"],
                "actor": r["actor"],
                "started": r["started"],
                "finished": r["finished"],
                "state": r["state"],
                "detail": json.loads(r["detail"]),
                "error": r["error"],
            }
            for r in rows
        ]

    def undo(self, identifier: str, actor: str) -> str:
        """Undo a finished operation from the journal; only trashing can be undone so far."""
        row = self._db.execute("SELECT * FROM operations WHERE id=?", (identifier,)).fetchone()
        if row is None or row["state"] != "done":
            raise StorageError("Only a finished operation can be undone.")
        trashed = json.loads(row["undo"]).get("restore")
        if row["kind"] != "trash" or not trashed:
            raise StorageError("This operation cannot be undone.")
        return self.restore(trashed, actor)

    def ranger_checkpoint(self, identifier: str, state: dict | None = None) -> dict:
        """Persist each Ranger phase independently of task history so a restart can finish it."""
        with self._lock, self._db:
            if state is not None:
                self._db.execute(
                    "INSERT OR REPLACE INTO ranger_links VALUES (?,?)",
                    (identifier, json.dumps(state)),
                )
                return state
            row = self._db.execute(
                "SELECT state FROM ranger_links WHERE id=?", (identifier,)
            ).fetchone()
            return json.loads(row[0]) if row else {}

    def ranger_trash_entry(self, source: Path, reason: str) -> str | None:
        """Recover a trash operation completed just before a Ranger checkpoint."""
        with self._lock:
            row = self._db.execute(
                "SELECT id FROM trash WHERE original=? AND reason=?", (str(source), reason)
            ).fetchone()
            return row[0] if row else None

    def reconcile(self) -> int:
        """Settle what a stop left half done: what moved is done, what did not is failed."""
        settled = 0
        with self._lock:
            for row in self._db.execute(
                "SELECT * FROM operations WHERE state='pending'"
            ).fetchall():
                detail = json.loads(row["detail"])
                source, target = Path(detail.get("from", "")), Path(detail.get("to", ""))
                if row["kind"] == "trash" and target.exists() and not source.exists():
                    # The rename may have reached disk just before the trash row was committed.
                    restore_id = json.loads(row["undo"]).get("restore") or target.parent.name
                    disk = self.disk_of(source)
                    if target != disk.trash / restore_id / source.name:
                        self.finish(row["id"], "failed", "Unexpected trash destination.")
                        settled += 1
                        continue
                    with self._db:
                        self._db.execute(
                            "INSERT OR IGNORE INTO trash VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                            (
                                restore_id,
                                disk.id,
                                source.name,
                                str(source),
                                str(target),
                                row["actor"],
                                row["started"],
                                self._size(target),
                                int(target.is_dir()),
                                detail.get("reason", ""),
                                "",
                            ),
                        )
                        self._db.execute(
                            "UPDATE operations SET undo=? WHERE id=?",
                            (json.dumps({"restore": restore_id}), row["id"]),
                        )
                    self.finish(row["id"], "done")
                elif row["kind"] == "restore" and target.exists() and not source.exists():
                    with self._db:
                        self._db.execute(
                            "DELETE FROM trash WHERE stored=? AND original=?",
                            (str(source), str(target)),
                        )
                    self.finish(row["id"], "done")
                elif (
                    row["kind"] in {"trash", "restore"} and source.exists() and not target.exists()
                ):
                    self.finish(row["id"], "failed", "Interrupted before anything moved.")
                elif row["kind"] in {"purge", "empty"}:
                    self.finish(
                        row["id"], "failed", "Interrupted during deletion; check the trash."
                    )
                else:
                    self.finish(row["id"], "failed", "Interrupted; check both places.")
                settled += 1
        return settled

    # Corbeille -----------------------------------------------------------------------

    @staticmethod
    def _size(path: Path) -> int:
        if path.is_symlink() or not path.is_dir():
            return path.lstat().st_size
        return sum(f.lstat().st_size for f in path.rglob("*") if f.is_file() and not f.is_symlink())

    def trash(
        self,
        path: Path,
        actor: str,
        reason: str = "",
        *,
        with_partners: bool = False,
        retired: Iterable[tuple[str, str]] = (),
    ) -> dict[str, Any]:
        """`with_partners`: the other names of a linked release go too. Only a caller whose
        torrent has already left its client asks for it (Replace); otherwise trashing one name
        never takes the name a torrent may still be seeding from. It is also refused while any
        torrent still uses one of the names, except those of `retired` (client id, hash): the
        torrents the caller has just removed, which a client may still list for a moment."""
        with self.mutations:
            if with_partners:
                path = Path(os.path.abspath(path))
                self.refuse_used(path, *self.partners(path), ignoring=retired)
            return self._trash(path, actor, reason, with_partners=with_partners)

    def _trash(
        self, path: Path, actor: str, reason: str = "", *, with_partners: bool = False
    ) -> dict[str, Any]:
        """Move a file or folder into its disk's trash. Never deletes."""
        path = Path(os.path.abspath(path))
        self.under_roots(path)
        if not os.path.lexists(path):
            raise StorageError(f"{path} does not exist.")
        disk = self.disk_of(path)
        if not disk.writable:
            raise StorageError(f"{disk.name} is read-only: {disk.reason}")
        if path == disk.trash or path.is_relative_to(disk.trash):
            raise StorageError("This is already in the trash.")
        if path in self.roots:
            raise StorageError("A storage root cannot be trashed.")
        identifier = uuid.uuid4().hex[:12]
        stored = disk.trash / identifier / path.name
        size, is_dir = self._size(path), path.is_dir() and not path.is_symlink()
        operation = self.begin(
            "trash",
            actor,
            {"from": str(path), "to": str(stored), "size": size, "reason": reason},
            {"restore": identifier},
        )
        try:
            stored.parent.mkdir(parents=True)
            os.rename(path, stored)
        except OSError as error:
            if stored.parent.is_dir() and not any(stored.parent.iterdir()):
                stored.parent.rmdir()
            if error.errno != errno.ENOSPC:
                self.finish(operation, "failed", error.strerror or str(error))
                raise StorageError(
                    f"Could not trash {path.name}: {error.strerror or error}"
                ) from error
            # A full disk cannot even take a trash folder: the item is put in the trash where
            # it lies. The trash lists it, emptying it or the purge deletes it, and restoring
            # only takes it off the list.
            stored = path
            reason = reason or "Disque plein : mis à la corbeille sur place"
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO trash VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (
                    identifier,
                    disk.id,
                    path.name,
                    str(path),
                    str(stored),
                    actor,
                    self.now(),
                    size,
                    int(is_dir),
                    reason,
                    fingerprint(path) if path == stored else "",
                ),
            )
        self.finish(operation, "done")
        for other in self.partners(path) if with_partners else []:  # a linked pair together
            if not os.path.lexists(other):
                continue
            try:
                twin = self._trash(other, actor, reason)
            except StorageError:
                logger.warning("Could not trash the other name %s.", other, exc_info=True)
                continue
            with self._lock, self._db:
                self._db.executemany(
                    "INSERT OR IGNORE INTO trash_pairs VALUES (?,?)",
                    [(identifier, twin["id"]), (twin["id"], identifier)],
                )
        return self._item(self._row(identifier), self.retention_days())

    def trash_identity(self, identifier: str) -> str:
        """Verify the retained original while preparing or replaying a composite undo."""
        return fingerprint(Path(self._row(identifier)["stored"]))

    def retained_original(self, identifier: str, original: Path) -> Path | None:
        """Locate this move's retained original, if still in the Corbeille."""
        with self._lock:
            row = self._db.execute(
                "SELECT original, stored, identity FROM trash WHERE id=?", (identifier,)
            ).fetchone()
        if row is None:
            return None
        stored = Path(row["stored"])
        if Path(row["original"]) != original:
            raise StorageError("The recorded trash entry belongs to another path.")
        self.under_roots(stored)
        if stored == original and fingerprint(original) != row["identity"]:
            raise StorageError("The in-place trash item changed.")
        return stored

    def _row(self, identifier: str) -> sqlite3.Row:
        row = self._db.execute("SELECT * FROM trash WHERE id=?", (identifier,)).fetchone()
        if row is None:
            raise StorageError("This item is no longer in the trash.")
        return row

    def _item(self, row: sqlite3.Row, retention: int) -> dict[str, Any]:
        left = max(0.0, row["at"] + retention * DAY - self.now())
        return {
            "id": row["id"],
            "disk": row["disk"],
            "name": row["name"],
            "from": row["original"],
            "by": row["actor"],
            "at": row["at"],
            "size": row["size"],
            "dir": bool(row["is_dir"]),
            "reason": row["reason"],
            "in_place": row["stored"] == row["original"],
            "days_left": int(-(-left // DAY)),
        }

    def listing(self) -> dict[str, Any]:
        retention = self.retention_days()
        items = [
            self._item(r, retention)
            for r in self._db.execute("SELECT * FROM trash ORDER BY at DESC").fetchall()
        ]
        return {
            "retention_days": retention,
            "disks": [
                {
                    "id": d.id,
                    "name": d.name,
                    "writable": d.writable,
                    "reason": d.reason,
                    "items": [i for i in items if i["disk"] == d.id],
                }
                for d in self.disks()
            ],
        }

    def restore(self, identifier: str, actor: str) -> str:
        with self.mutations:
            return self._restore(identifier, actor)

    def _restore(self, identifier: str, actor: str) -> str:
        """Put an item back where it came from; refuses to overwrite what is there now."""
        row = self._row(identifier)
        original = Path(row["original"])
        self.under_roots(original)
        twins = self._twins(identifier)
        for twin in twins:  # nothing is restored unless every name can be
            if os.path.lexists(twin["original"]):
                raise StorageError(f"{twin['original']} exists already; rename or move it first.")
        if twins:
            with self._lock, self._db:
                self._db.execute("DELETE FROM trash_pairs WHERE id=? OR other=?", (identifier,) * 2)
            result = self._restore_one(identifier, actor, row)
            for twin in twins:
                self._restore_one(twin["id"], actor, twin)
            return result
        return self._restore_one(identifier, actor, row)

    def _twins(self, identifier: str) -> list[sqlite3.Row]:
        rows = self._db.execute(
            "SELECT t.* FROM trash t JOIN trash_pairs p ON p.other=t.id WHERE p.id=?",
            (identifier,),
        ).fetchall()
        return [r for r in rows if r["stored"] != r["original"]]

    def _restore_one(self, identifier: str, actor: str, row: sqlite3.Row) -> str:
        original, stored = Path(row["original"]), Path(row["stored"])
        self.under_roots(original)
        if original == stored:  # put in the trash where it lay: it only leaves the list
            with self._lock, self._db:
                self._db.execute("DELETE FROM trash WHERE id=?", (identifier,))
            return str(original)
        if os.path.lexists(original):
            raise StorageError(f"{original} exists already; rename or move it first.")
        if not os.path.lexists(stored):
            raise StorageError("The item is no longer in the trash folder.")
        operation = self.begin(
            "restore", actor, {"from": str(stored), "to": str(original)}, {"trash": str(original)}
        )
        try:
            original.parent.mkdir(parents=True, exist_ok=True)
            rename_new(stored, original)
        except OSError as error:
            self.finish(operation, "failed", error.strerror or str(error))
            raise StorageError(f"Could not restore: {error.strerror or error}") from error
        shutil.rmtree(stored.parent, ignore_errors=True)
        with self._lock, self._db:
            self._db.execute("DELETE FROM trash WHERE id=?", (identifier,))
        self.finish(operation, "done")
        return str(original)

    def _erase(self, row: sqlite3.Row) -> None:
        if row["stored"] == row["original"]:
            return self._erase_in_place(row)
        folder = Path(row["stored"]).parent
        if folder.parent.name != TRASH_NAME:
            raise StorageError("Refusing to delete outside a trash folder.")
        shutil.rmtree(folder, ignore_errors=False)
        with self._lock, self._db:
            self._db.execute("DELETE FROM trash WHERE id=?", (row["id"],))
            self._db.execute("DELETE FROM trash_pairs WHERE id=? OR other=?", (row["id"],) * 2)

    def _erase_in_place(self, row: sqlite3.Row) -> None:
        """Delete only a still-identical tree. A legacy row without an identity is restorable."""
        path = Path(row["original"])
        self.under_roots(path)
        if os.path.lexists(path):
            if path.is_symlink() or path.is_dir() != bool(row["is_dir"]):
                raise StorageError(f"{path} changed since it was trashed: it is kept.")
            if not row["identity"] or fingerprint(path) != row["identity"]:
                raise StorageError(f"{path} changed since it was trashed: it is kept.")
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink()
        with self._lock, self._db:
            self._db.execute("DELETE FROM trash WHERE id=?", (row["id"],))

    def trashed_in_place(self) -> list[Path]:
        """What the trash holds where it lay: listings and scans leave it out."""
        rows = self._db.execute("SELECT original FROM trash WHERE stored = original").fetchall()
        return [Path(r["original"]) for r in rows]

    def empty(self, actor: str, disk: str | None = None) -> int:
        with self.mutations:
            return self._empty(actor, disk)

    def _empty(self, actor: str, disk: str | None = None) -> int:
        """Delete trashed data for good: the Owner's explicit action."""
        rows = [
            r
            for r in self._db.execute("SELECT * FROM trash").fetchall()
            if disk is None or r["disk"] == disk
        ]
        operation = self.begin("empty", actor, {"disk": disk or "all", "items": len(rows)}, {})
        try:
            for row in rows:
                self._erase(row)
        except (OSError, StorageError) as error:
            self.finish(operation, "failed", str(error))
            raise StorageError(f"Could not empty the trash: {error}") from error
        self.finish(operation, "done")
        return len(rows)

    def purge_expired(self) -> int:
        with self.mutations:
            return self._purge_expired()

    def _purge_expired(self) -> int:
        """The daily purge: what stayed past the retention is deleted for good."""
        limit = self.now() - self.retention_days() * DAY
        rows = self._db.execute("SELECT * FROM trash WHERE at <= ?", (limit,)).fetchall()
        if not rows:
            return 0
        operation = self.begin("purge", "system", {"items": len(rows)}, {})
        failed = ""
        removed = 0
        for row in rows:
            try:
                self._erase(row)
                removed += 1
            except (OSError, StorageError) as error:
                failed = str(error)
        self.finish(operation, "failed" if failed else "done", failed)
        return removed
