"""Replace a library film with a better release (ADR-0029, #203, #204).

The better release downloads next to the old one, in the same Library Folder and on the same
disk, or in the Download Folder when that disk lacks space above the margin. Once it is
complete it becomes the film's file: the old one is hidden from Médias, and when it still
seeds it can wait for the "Fin du partage" rule (a time and/or a ratio, either or both) before
its torrent is removed without its data and its files go to the Corbeille. Nothing is deleted
for good, and every step is journaled by the file storage.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable, Iterable
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from torrentlinker.file_storage import FileStorage, StorageError
from torrentlinker.library_replace_links import (
    TorrentFileIndex,
    film_source,
    library_name,
    movie_file,
    notification_cleanup,
    publish_link,
    snapshot,
    unpair_release_directories,
    verify_cleanup,
)
from torrentlinker.media import VIDEO
from torrentlinker.qbit import Qbit
from torrentlinker.reseed_links import relative_path, source_identity
from torrentlinker.series_replace_links import publish_episodes

logger = logging.getLogger(__name__)

MARGIN = 0.10  # a disk keeps this share of its space free
SEEDING = {"uploading", "stalledup", "forcedup", "seeding", "queuedup", "checkingup"}


@dataclass(frozen=True)
class FinRule:
    """When a replaced release that still seeds may be removed: a time and/or a ratio."""

    use_time: bool = True
    hours: float = 7 * 24.0
    use_ratio: bool = True
    ratio: float = 1.0
    combine: str = "any"  # "any": l'un ou l'autre; "all": les deux

    def met(self, seeding_hours: float, ratio: float) -> bool:
        checks = []
        if self.use_time:
            checks.append(seeding_hours >= self.hours)
        if self.use_ratio:
            checks.append(ratio >= self.ratio)
        if not checks:
            return True  # no condition: removed as soon as the new release is complete
        return all(checks) if self.combine == "all" else any(checks)

    @classmethod
    def parse(cls, value: dict[str, Any]) -> FinRule:
        rule = cls(
            use_time=bool(value.get("use_time", True)),
            hours=float(value.get("hours", 7 * 24)),
            use_ratio=bool(value.get("use_ratio", True)),
            ratio=float(value.get("ratio", 1.0)),
            combine="all" if value.get("combine") == "all" else "any",
        )
        if rule.hours <= 0 or rule.ratio <= 0:
            raise ValueError("The Fin du partage rule needs a positive time and ratio.")
        return rule


@dataclass(frozen=True)
class Placement:
    folder: Path
    fallback: bool  # the Download Folder, because the film's disk lacks space
    reason: str


def placement(
    film_folder: Path, size: int, download_folder: Path | None, margin: float = MARGIN
) -> Placement:
    """Beside the old release when its disk keeps the margin after this download, else in the
    Download Folder, with the reason."""
    stat = os.statvfs(film_folder)
    free, total = stat.f_bavail * stat.f_frsize, stat.f_blocks * stat.f_frsize
    if free - size >= total * margin:
        return Placement(film_folder, False, "")
    if download_folder is None:
        raise ValueError("The film's disk lacks space and no Download Folder is set.")
    return Placement(
        download_folder,
        True,
        f"{film_folder} has {free} bytes free, {size} are needed above a {margin:.0%} margin.",
    )


# How often the host (web service or desktop app) follows the replacements being downloaded.
FOLLOW_SECONDS = 60.0
ACTIVE = ("downloading", "seeding-out")
SAME_TORRENT = "The old release and its replacement are the same torrent."


class Replacements:
    def __init__(self, directory: Path, storage: FileStorage, now=time.time) -> None:
        self.storage, self.now = storage, now
        # Called once the better release is complete and the old one is to be replaced: Médias
        # moves the watch state, progress and playlists to the new file.
        self.on_complete: Callable[[Qbit, dict[str, Any]], None] | None = None
        self.local_path: Callable[[str, Path], Path] = lambda client, path: path
        self.library_roots: Callable[[str], Iterable[Path]] = lambda client: ()
        self.other_file_indexes: Callable[[str], Iterable[TorrentFileIndex]] = lambda client: ()
        self.unsafe_media_reason: Callable[[str], str] = lambda infohash: ""
        self.recover_series: Callable[[dict[str, Any]], dict] | None = None
        self.series_root_allowed: Callable[[dict[str, Any]], bool] = lambda run: True
        self._tick_lock = threading.Lock()
        self._lock = threading.RLock()
        self._db = sqlite3.connect(directory / "replacements.sqlite", check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        with self._db:
            self._db.executescript(
                """
                CREATE TABLE IF NOT EXISTS replacement (
                    id TEXT PRIMARY KEY, client TEXT NOT NULL, film TEXT NOT NULL,
                    old_hash TEXT NOT NULL, new_hash TEXT NOT NULL, old_paths TEXT NOT NULL,
                    replace INTEGER NOT NULL, wait INTEGER NOT NULL, rule TEXT NOT NULL,
                    actor TEXT NOT NULL, state TEXT NOT NULL, since REAL, started REAL NOT NULL,
                    destination TEXT NOT NULL DEFAULT '', reason TEXT NOT NULL DEFAULT '',
                    error TEXT NOT NULL DEFAULT '', old_items TEXT NOT NULL DEFAULT '[]');
                """
            )
            # The web and desktop hosts may open and upgrade the same profile concurrently.
            self._db.execute("BEGIN IMMEDIATE")
            columns = {row["name"] for row in self._db.execute("PRAGMA table_info(replacement)")}
            for name, kind in (
                ("old_items", "TEXT DEFAULT '[]'"),
                ("library_file", "TEXT"),
                ("new_library_file", "TEXT NOT NULL DEFAULT ''"),
                ("old_files", "TEXT NOT NULL DEFAULT '{}'"),
                ("external_source", "TEXT NOT NULL DEFAULT ''"),
                ("external_retiring", "INTEGER NOT NULL DEFAULT 0"),
                ("new_file_identity", "TEXT"),
                ("series_plan", "TEXT NOT NULL DEFAULT '{}'"),
                ("series_links", "TEXT NOT NULL DEFAULT '{}'"),
                ("ownership_override", "INTEGER NOT NULL DEFAULT 0"),
            ):
                if name not in columns:
                    self._db.execute(f"ALTER TABLE replacement ADD COLUMN {name} {kind}")

    @staticmethod
    def interrupted(directory: Path) -> bool:
        """Whether a replacement is still to be followed in this data folder, read without
        opening the runner: a restarted host resumes it, as the web service does."""
        path = directory / "replacements.sqlite"
        if not path.exists():
            return False
        db = sqlite3.connect(path)
        try:
            marks = ",".join("?" * len(ACTIVE))
            found = db.execute(
                f"SELECT 1 FROM replacement WHERE state IN ({marks}) LIMIT 1", ACTIVE
            ).fetchone()
        except sqlite3.Error:
            return False
        finally:
            db.close()
        return found is not None

    def active(self) -> set[str]:
        """The clients that have a replacement still to follow."""
        return {r["client"] for r in self.runs() if r["state"] in ACTIVE}

    def follow(self, client_for: Callable[[str], Qbit]) -> None:
        """One pass of the host's loop: tick the clients that have a replacement under way.
        A client that fails is tried again on the next pass."""
        for client_id in self.active():
            try:
                self.tick(client_for(client_id), client_id)
            except Exception:  # noqa: BLE001 - tried again a minute later
                logger.warning("A replacement could not be followed.", exc_info=True)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def start(
        self,
        client: str,
        film: str,
        *,
        new_hash: str,
        old_hash: str = "",
        old_paths: list[Path],
        replace: bool,
        wait: bool,
        rule: FinRule,
        actor: str,
        where: Placement | None = None,
        old_items: list[str] | None = None,
        library_file: str | None = None,
        film_run: bool = True,
        series_files: dict[str, list[int]] | None = None,
        series_plan: dict[str, Any] | None = None,
        override: bool = False,
    ) -> str:
        """Record a better release being downloaded; `wait` only counts with `replace`.
        Old files in a folder a connected Sonarr or Radarr manages are refused, Fin du partage
        included, unless the Owner overrides this one run (#241)."""
        if replace and old_hash and old_hash.lower() == new_hash.lower():
            raise ValueError(SAME_TORRENT)
        if replace:
            self.storage.refuse_owned(*old_paths, override=override)
        library_file = (library_file or "") if replace else ""
        old_files = series_files or {}
        if replace and film_run and not library_file:
            roots = tuple(self.library_roots(client))
            managed = any(
                (p.suffix.lower() in VIDEO or p.is_dir())
                and (self.storage.partners(p) or any(p.is_relative_to(r) for r in roots))
                for p in old_paths
            )
            if managed:
                if any(p.is_dir() for p in old_paths):
                    raise StorageError(
                        "Select the library film's files instead of a whole directory."
                    )
                library_file = None  # confirm the library side against this client's file list
                old_paths = sorted(
                    set(old_paths).union(*(self.storage.partners(p) for p in old_paths))
                )
                self.storage.refuse_owned(*old_paths, override=override)
        if library_file != "":
            old_files = snapshot(self.storage, old_paths)
        identifier = uuid.uuid4().hex[:12]
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO replacement (id, client, film, old_hash, new_hash, old_paths,"
                " replace, wait, rule, actor, state, started, destination, reason, old_items, "
                "library_file, old_files, ownership_override, series_plan)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,'downloading',?,?,?,?,?,?,?,?)",
                (
                    identifier, client, film, old_hash.lower(), new_hash.lower(),
                    json.dumps([str(p) for p in old_paths]), int(replace), int(replace and wait),
                    json.dumps(rule.__dict__), actor, self.now(),
                    str(where.folder) if where else "", where.reason if where else "",
                    json.dumps(old_items or []), library_file, json.dumps(old_files), int(override),
                    json.dumps(series_plan or {}),
                ),
            )  # fmt: skip
        return identifier

    def _row(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"], "client": row["client"], "film": row["film"], "state": row["state"],
            "replace": bool(row["replace"]), "wait": bool(row["wait"]), "since": row["since"],
            "old_hash": row["old_hash"], "new_hash": row["new_hash"],
            "destination": row["destination"], "reason": row["reason"], "error": row["error"],
            "rule": json.loads(row["rule"]), "actor": row["actor"],
            "old_paths": json.loads(row["old_paths"]),
            "old_items": json.loads(row["old_items"]), "override": bool(row["ownership_override"]),
            "library_file": row["library_file"], "new_library_file": row["new_library_file"],
            "series_plan": json.loads(row["series_plan"]),
            "series_links": json.loads(row["series_links"]),
            "series_files": row["library_file"] == "" and row["old_files"] != "{}",
        }  # fmt: skip

    def runs(self, client: str | None = None) -> list[dict[str, Any]]:
        rows = self._db.execute(
            "SELECT * FROM replacement WHERE ? IS NULL OR client=? ORDER BY started DESC",
            (client, client),
        ).fetchall()
        return [self._row(r) for r in rows]

    def holds_for_library(self, path: Path, members: Iterable[tuple[str, str]]) -> bool:
        """Leave files claimed by a film or season upgrade to the replacement worker."""
        hashes = {(client, infohash.lower()) for client, infohash in members if infohash}
        with self._lock:
            rows = self._db.execute(
                "SELECT client, old_hash, new_hash, library_file, new_library_file, old_paths,"
                " series_links FROM replacement WHERE replace=1"
                " AND state IN ('downloading', 'seeding-out')"
                " AND (library_file != '' OR library_file IS NULL"
                " OR (actor='follow' AND film LIKE 'series:%'))"
            ).fetchall()
        for row in rows:
            if any((row["client"], row[key]) in hashes for key in ("old_hash", "new_hash")):
                return True
            names = [row["library_file"], row["new_library_file"], *json.loads(row["old_paths"])]
            for source, link in json.loads(row["series_links"] or "{}").items():
                names.extend((source, link["library"]))
            if any(path.is_relative_to(n) or Path(n).is_relative_to(path) for n in names if n):
                return True
        return False

    def hidden(self, client: str) -> set[str]:
        """The films whose old release Médias no longer shows: replaced, or ending its share."""
        rows = self._db.execute(
            "SELECT film FROM replacement WHERE client=? AND replace=1"
            " AND state IN ('seeding-out','done')",
            (client,),
        ).fetchall()
        return {r["film"] for r in rows}

    def hidden_paths(self, client: str) -> list[Path]:
        """The old files Médias no longer lists while they finish seeding."""
        rows = self._db.execute(
            "SELECT old_paths FROM replacement WHERE client=? AND replace=1"
            " AND state='seeding-out'",
            (client,),
        ).fetchall()
        return [Path(p) for r in rows for p in json.loads(r["old_paths"])]

    def ending(self, client: str) -> dict[str, dict[str, Any]]:
        """The old torrents Torrents marks "en fin de partage", with their rule."""
        rows = self._db.execute(
            "SELECT old_hash, rule FROM replacement WHERE client=? AND state='seeding-out'",
            (client,),
        ).fetchall()
        return {r["old_hash"]: json.loads(r["rule"]) for r in rows}

    def _set(
        self, identifier: str, state: str, error: str = "", since: float | None = None
    ) -> None:
        with self._lock, self._db:
            self._db.execute(
                "UPDATE replacement SET state=?, error=?, since=COALESCE(?, since) WHERE id=?",
                (state, error, since, identifier),
            )

    def tick(self, client: Qbit, client_id: str) -> list[str]:
        """Move every run of this client one step: complete, wait for the rule, or finish."""
        with self._tick_lock:
            return self._tick(client, client_id)

    def _tick(self, client: Qbit, client_id: str) -> list[str]:
        moved = []
        for run in self.runs(client_id):
            if run["state"] not in {"downloading", "seeding-out"}:
                continue
            before = run["state"]
            try:
                # Ranger can register a directory pair while a notification replacement waits.
                # Its final inventory and any resulting cleanup share the same mutation lock.
                guard = self.storage.mutations if run["actor"] == "c411" else nullcontext()
                with guard:
                    state = self._step(client, run)
            except Exception as error:  # noqa: BLE001 - recorded, and tried again next tick
                self._set(run["id"], before, f"{type(error).__name__}: {error}")
                continue
            if state != before:
                moved.append(run["id"])
        return moved

    def _resolve_library_file(self, client: Qbit, run: dict[str, Any]) -> None:
        """Identify the library side of a legacy or manually entered run from recorded paths."""
        library_file = ""
        paths = {Path(p) for p in run["old_paths"]}
        linked = {p for p in paths if p.suffix.lower() in VIDEO and self.storage.partners(p)}
        # Rows created before film_run was recorded used distinct internal caller keys.
        film_run = not (
            (run["actor"] == "follow" and run["film"].startswith("series:"))
            or (run["actor"] == "c411" and run["film"].startswith("c411:"))
        )
        if film_run and any(self.storage.partners(p) and p.is_dir() for p in paths):
            raise StorageError("Cannot verify individual files of this legacy linked replacement.")
        if linked and film_run:
            old = client.torrent(run["old_hash"], with_files=True)
            if old is None:
                raise StorageError("Cannot verify the original torrent of this linked film.")
            base = self.local_path(run["client"], old.save_path)
            files = {base / relative_path(name) for name in old.files}
            main, _ = movie_file(old)
            source = base / main
            aliases = self.storage.partners(source)
            library = library_name(files, aliases)
            if not linked.intersection({library, source}) or not library.samefile(source):
                raise StorageError("Cannot verify the original library hardlink.")
            permitted = files.union(*(self.storage.partners(p) for p in files))
            if paths - permitted:
                raise StorageError("The replacement includes files outside the old film's torrent.")
            paths.update({source, library})
            library_file = str(library)
        elif film_run:
            roots = tuple(self.library_roots(run["client"]))
            inside = [p for p in paths if any(p.is_relative_to(root) for root in roots)]
            if inside:
                names = [p for p in inside if p.suffix.lower() in VIDEO and p.is_file()]
                if len(names) != 1 or paths != {names[0]}:
                    raise StorageError("Cannot verify the original film's library path.")
                library_file = str(names[0])
        with self._lock:
            recorded = self._db.execute(
                "SELECT old_files FROM replacement WHERE id=?", (run["id"],)
            ).fetchone()
        previous_files = json.loads(recorded["old_files"])
        if film_run and not library_file and (previous_files or run["old_items"]):
            raise StorageError("Cannot verify the library destination of this recorded film.")
        old_files = previous_files or (snapshot(self.storage, paths) if library_file else {})
        run["old_paths"] = sorted(str(p) for p in paths)
        with self._lock, self._db:
            self._db.execute(
                "UPDATE replacement SET library_file=?, old_files=?, old_paths=? WHERE id=?",
                (library_file, json.dumps(old_files), json.dumps(run["old_paths"]), run["id"]),
            )
        run["library_file"] = library_file

    def _verify_external_film(
        self,
        client: Qbit,
        run: dict[str, Any],
        paths: set[Path],
        identities: dict[str, list[int]],
        recorded_source: str,
        retirement_started: bool,
    ) -> bool:
        """Prove the two names of an externally hardlinked film. Repeat the ownership
        check when its sharing rule expires, including on resumption after a restart."""
        library = Path(run["library_file"])
        if not recorded_source and (
            run["actor"] != "owner"
            or not run["old_hash"]
            or paths != {library}
            or self.storage.partners(library)
        ):
            return False
        if recorded_source and paths != {library, Path(recorded_source)}:
            raise StorageError("The recorded film no longer has the same two paths.")
        if not any(library.is_relative_to(root) for root in self.library_roots(run["client"])):
            raise StorageError("The original film is outside its configured library.")
        old = client.torrent(run["old_hash"], with_files=True)
        if old is None:
            # Retirement may have removed the torrent before moving both names to the trash.
            if (
                not recorded_source
                and run["new_library_file"]
                and (not library.exists() or library.stat().st_nlink == 1)
            ):
                return False  # Existing in-place runs can resume their journaled cleanup.
            if not recorded_source or not retirement_started:
                raise StorageError("Cannot verify the original torrent of this linked film.")
            source = Path(recorded_source)
            if any(path.exists() and path.stat().st_nlink > 2 for path in (source, library)):
                raise StorageError("The original film has acquired another hardlink.")
        else:
            source = film_source(old, self.local_path(run["client"], old.save_path))
            if not recorded_source and source == library:
                return False
            self.storage.under_roots(source)
            if (
                (recorded_source and source != Path(recorded_source))
                or source_identity(source) != identities.get(str(library))
                or not source.samefile(library)
                or source.stat().st_nlink != 2
            ):
                raise StorageError("Cannot verify the original film's two hardlink names.")
        paths.add(source)
        if any(
            next(index.matching(paths), None) for index in self.other_file_indexes(run["client"])
        ):
            raise StorageError("Another torrent is now using files of the old release.")
        verified = sorted(map(str, paths))
        self._refuse_other_torrents(client, {**run, "old_paths": verified})
        if not recorded_source:
            identities[str(source)] = identities[str(library)]
            with self._lock, self._db:
                self._db.execute(
                    "UPDATE replacement SET old_files=?, old_paths=?, external_source=? WHERE id=?",
                    (json.dumps(identities), json.dumps(verified), str(source), run["id"]),
                )
            run["old_paths"] = verified
        return True

    def _publish(self, client: Qbit, run: dict[str, Any], *, retiring: bool = False) -> None:
        """Publish or recheck the library link inside the same mutation lock as cleanup."""
        new = client.torrent(run["new_hash"], with_files=True)
        if new is None:
            raise StorageError("The replacement torrent is missing.")
        paths = {Path(p) for p in run["old_paths"]}
        with self._lock:
            row = self._db.execute(
                "SELECT old_files,new_file_identity,external_source,external_retiring "
                "FROM replacement WHERE id=?",
                (run["id"],),
            ).fetchone()
        identities = json.loads(row["old_files"])
        checked = self._verify_external_film(
            client, run, paths, identities, row["external_source"], bool(row["external_retiring"])
        )
        if retiring and not checked:
            self._refuse_other_torrents(client, run)
        verify_cleanup(self.storage, paths, identities, override=run["override"])
        source = film_source(new, self.local_path(run["client"], new.save_path))
        stamp = source_identity(source)
        if row["new_file_identity"] and json.loads(row["new_file_identity"]) != stamp:
            raise StorageError("The completed replacement file has changed since publication.")
        target = publish_link(
            self.storage,
            source,
            Path(run["library_file"]),
            run["new_hash"],
            paths,
            run["new_library_file"],
            override=run["override"],
        )
        if not row["new_file_identity"]:
            with self._lock, self._db:
                self._db.execute(
                    "UPDATE replacement SET new_library_file=?, new_file_identity=? WHERE id=?",
                    (str(target), json.dumps(stamp), run["id"]),
                )
            run["new_library_file"] = str(target)
        run["download_file"] = str(source)

    def _publish_series(self, client: Qbit, run: dict[str, Any]) -> None:
        if not run["series_plan"]:
            if self.recover_series is None:
                raise StorageError("Cannot recover this replacement's original episode library.")
            run["series_plan"] = self.recover_series(run)
            with self._lock, self._db:
                self._db.execute(
                    "UPDATE replacement SET series_plan=? WHERE id=?",
                    (json.dumps(run["series_plan"]), run["id"]),
                )
        if not self.series_root_allowed(run):
            raise StorageError("The original TV library is no longer assigned to this series.")
        with self._lock:
            row = self._db.execute(
                "SELECT old_files FROM replacement WHERE id=?", (run["id"],)
            ).fetchone()
        paths = {Path(p) for p in run["old_paths"]}
        verify_cleanup(self.storage, paths, json.loads(row["old_files"]), override=False)
        if not run["series_plan"].get("retiring") and any(not p.is_file() for p in paths):
            raise StorageError("An original episode file is missing before retirement.")
        for path in paths:
            if path.exists() and path.stat().st_nlink > len(self.storage.partners(path)) + 1:
                raise StorageError("An original episode has additional unregistered names.")
        new = client.torrent(run["new_hash"], with_files=True)
        if new is None:
            raise StorageError("The replacement season torrent is missing.")
        links = publish_episodes(
            self.storage, new, self.local_path(run["client"], new.save_path), run
        )
        if run["series_links"] != links:
            with self._lock, self._db:
                self._db.execute(
                    "UPDATE replacement SET series_links=? WHERE id=?",
                    (json.dumps(links), run["id"]),
                )
            run["series_links"] = links

    def _step(self, client: Qbit, run: dict[str, Any]) -> str:
        # Older builds could record the incumbent as its own upgrade.
        if (
            run["replace"]
            and run["old_hash"]
            and run["old_hash"].lower() == run["new_hash"].lower()
        ):
            self._set(run["id"], "cancelled", SAME_TORRENT)
            return "cancelled"
        if run["actor"] == "follow" and run["state"] == "downloading":
            if reason := self.unsafe_media_reason(run["new_hash"]):
                # The asynchronous queue refused the descriptor before adding the new release.
                self._set(run["id"], "cancelled", reason)
                return "cancelled"
        if run["library_file"] is None and run["replace"]:
            self._resolve_library_file(client, run)
        if (
            run["actor"] == "follow"
            and run["film"].startswith("series:")
            and not run["series_files"]
        ):
            raise StorageError(
                "Cannot verify the original files of this legacy season replacement."
            )
        if run["state"] == "downloading":
            new = client.torrent(run["new_hash"], with_files=False)
            if new is None or new.progress < 1 or "checking" in new.state.lower():
                return "downloading"
            if not run["replace"]:
                self._set(run["id"], "done")
                return "done"
            if run["actor"] == "c411" and not run["library_file"]:
                self._recover_notification_library(client, run)
            if run["library_file"]:
                with self.storage.mutations:
                    self._publish(client, run)
            if run["series_files"]:
                with self.storage.mutations:
                    self._publish_series(client, run)
                if run["wait"] and run["old_hash"]:
                    self._set(run["id"], "seeding-out", since=self.now())
                    return "seeding-out"
            elif self.on_complete is not None:
                self.on_complete(client, run)
            old = client.torrent(run["old_hash"], with_files=False) if run["old_hash"] else None
            seeds = old is not None and old.state.lower() in SEEDING
            if not (run["wait"] and seeds):
                return self._finish(client, run)
            self._set(run["id"], "seeding-out", since=self.now())
            return "seeding-out"
        old = client.torrent(run["old_hash"], with_files=False)
        if old is None or FinRule.parse(run["rule"]).met(old.seeding_time / 3600, old.ratio):
            if run["actor"] == "c411" and not run["library_file"]:
                self._recover_notification_library(client, run)
            return self._finish(client, run)
        return "seeding-out"

    def _recover_notification_library(self, client: Qbit, run: dict[str, Any]) -> None:
        """An older, pending c411 run may still name the whole paired library directory."""
        tops = {Path(p) for p in run["old_paths"]}
        old = client.torrent(run["old_hash"], with_files=True)
        if old is None:
            raise StorageError("Cannot verify which original library files may be retired.")
        files, library = notification_cleanup(
            self.storage, old, self.local_path(run["client"], old.save_path), tops
        )
        if library is None:
            clean = [str(p) for p in files]
            if clean != sorted(run["old_paths"]):
                with self._lock, self._db:
                    self._db.execute(
                        "UPDATE replacement SET old_paths=? WHERE id=?",
                        (json.dumps(clean), run["id"]),
                    )
                run["old_paths"] = clean
            return
        identities = snapshot(self.storage, files)
        run.update(old_paths=[str(p) for p in files], library_file=str(library))
        with self._lock, self._db:
            self._db.execute(
                "UPDATE replacement SET old_paths=?, library_file=?, old_files=? WHERE id=?",
                (json.dumps(run["old_paths"]), str(library), json.dumps(identities), run["id"]),
            )

    def _finish(self, client: Qbit, run: dict[str, Any]) -> str:
        """The torrent leaves the client without its data; its files go to the Corbeille."""
        if run["library_file"]:
            with self.storage.mutations:
                # The seeding rule can take days. Revalidate at the actual point of retirement.
                self._publish(client, run, retiring=True)
                # Retrying the transfer is safe even if a previous tick stopped after linking.
                if run["state"] == "seeding-out" and self.on_complete is not None:
                    self.on_complete(client, run)
                return self._retire(client, run)
        if run["series_files"]:
            with self.storage.mutations:
                self._publish_series(client, run)
                self._refuse_other_torrents(client, run)
                if run["old_hash"] and run["wait"]:
                    old = client.torrent(run["old_hash"], with_files=False)
                    if old is None and not run["series_plan"].get("retiring"):
                        raise StorageError(
                            "Cannot verify the original torrent's sharing condition."
                        )
                    if old is not None and not FinRule.parse(run["rule"]).met(
                        old.seeding_time / 3600, old.ratio
                    ):
                        return "seeding-out"
                if self.on_complete is not None:
                    self.on_complete(client, run)
                # A restart after removing the torrent can finish trashing its recorded files.
                run["series_plan"]["retiring"] = True
                with self._lock, self._db:
                    self._db.execute(
                        "UPDATE replacement SET series_plan=? WHERE id=?",
                        (json.dumps(run["series_plan"]), run["id"]),
                    )
                for path in run["old_paths"]:
                    unpair_release_directories(self.storage, Path(path))
                return self._retire(client, run)
        # A film outside every library is checked like a series, and its trash below checks
        # against the same read of the clients.
        with self.storage.one_client_read():
            self._refuse_other_torrents(client, run, identity=False)
            self.storage.refuse_used(
                *(Path(p) for p in run["old_paths"]),
                ignoring=[(run["client"], run["old_hash"])],
            )
            return self._retire(client, run)

    def _refuse_other_torrents(
        self, client: Qbit, run: dict[str, Any], *, identity: bool = True
    ) -> None:
        paths = {Path(p) for p in run["old_paths"]}
        if run["old_hash"] and identity:
            old = client.torrent(run["old_hash"], with_files=True)
            if old is not None:
                base = self.local_path(run["client"], old.save_path)
                if run["series_files"]:
                    videos = {
                        base / relative_path(name)
                        for name in old.files
                        if Path(name).suffix.lower() in VIDEO
                    }
                    if not videos or not videos.issubset(paths):
                        raise StorageError("The original torrent now holds different episodes.")
                else:
                    main, _ = movie_file(old)
                    if base / main not in paths:
                        raise StorageError("The original torrent now points to a different file.")
        for row in client.torrents(with_files=False):
            if row.hash.lower() == run["old_hash"]:
                continue
            top = self.local_path(run["client"], row.content_path or row.save_path)
            if not any(path.is_relative_to(top) for path in paths):
                continue
            torrent = client.torrent(row.hash, with_files=True)
            if torrent is None:
                continue
            if not torrent.files:
                raise StorageError("Cannot verify the files of another torrent before cleanup.")
            base = self.local_path(run["client"], torrent.save_path)
            if any(
                f == p or f.is_relative_to(p)
                for name in torrent.files
                if (f := base / relative_path(name))
                for p in paths
            ):
                raise StorageError("Another torrent is now using files of the old release.")

    def _retire(self, client: Qbit, run: dict[str, Any]) -> str:
        if run["old_hash"] and client.torrent(run["old_hash"], with_files=False) is not None:
            if run["library_file"]:
                with self._lock, self._db:
                    self._db.execute(
                        "UPDATE replacement SET external_retiring=1 "
                        "WHERE id=? AND external_source!=''",
                        (run["id"],),
                    )
            client.remove(run["old_hash"], delete_files=False)
        failed = []
        for path in run["old_paths"]:
            target = Path(path)
            if not os.path.lexists(target):
                continue  # already trashed or moved: nothing is lost by skipping
            try:
                self.storage.trash(
                    target,
                    run["actor"],
                    "Remplacé par une meilleure version",
                    with_partners=True,
                    retired=[(run["client"], run["old_hash"])] if run["old_hash"] else (),
                )
            except StorageError as error:
                if run["library_file"] or run["series_files"]:
                    raise  # resume the remaining recorded files on the next tick
                failed.append(str(error))
        self._set(run["id"], "done" if not failed else "trash-failed", "; ".join(failed))
        return "done" if not failed else "trash-failed"
