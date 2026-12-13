"""Import a Readarr library (#270, ADR-0036): its root folders, then its monitored books.

Readarr is retired and can no longer search, so this is a smaller import than the others:

* Readarr's root folders become Library Folders of the Ebooks kind, and the books in them are
  found by scanning them. That is all a Readarr that no longer starts needs: the root folders
  are given by hand, or read from the `readarr.db` of its config folder, opened read-only.
* When Readarr still answers, its monitored books without a file become book follows (by
  ISBN), and its monitored authors author follows (new books only). The Source is not held:
  Readarr cannot search anymore, so there is nothing to wait for.

Nothing is ever written to Readarr: the connector only reads, and the database is opened with
SQLite's read-only mode.
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path, PurePosixPath
from typing import Any

from torrentlinker.arr_preview import rows, source_mapping
from torrentlinker.arr_sources import ArrSource
from torrentlinker.domain import ContentKind
from torrentlinker.web.security import atomic_private

DATABASE = "readarr.db"
NO_LIMIT_GB = 1_000_000
NO_LIMIT_TORRENTS = 1000


def database_roots(config: str) -> list[str]:
    """The root folders a Readarr database lists. `config` is the database, or the folder it
    lives in (the config folder, with its config.xml). Opened read-only."""
    path = Path(config)
    if path.is_file() and path.suffix.lower() == ".xml":
        path = path.parent
    if path.is_dir():
        path = path / DATABASE
    if not path.is_file():
        raise ValueError("Readarr's database was not found there.")
    for suffix in ("mode=ro", "mode=ro&immutable=1"):  # the second: a database in WAL mode
        try:
            with closing(sqlite3.connect(f"{path.resolve().as_uri()}?{suffix}", uri=True)) as db:
                return [str(r[0]) for r in db.execute("SELECT Path FROM RootFolders ORDER BY Id")]
        except sqlite3.Error:
            continue
    raise ValueError("Readarr's database could not be read.")


class ReadarrImport:
    def __init__(
        self,
        setup,
        follows,
        make_source: Callable[[Any], ArrSource],
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.setup, self.follows, self.make_source, self.clock = setup, follows, make_source, clock
        self.path = setup.path.parent / "arr-readarr.json"

    def status(self) -> dict[str, Any]:
        try:
            return dict(json.loads(self.path.read_text()))
        except (OSError, ValueError):
            return {}

    # -- Reading Readarr ---------------------------------------------------------------------

    def _running(self) -> ArrSource | None:
        """The connected Readarr when it answers, else None."""
        try:
            source = self.make_source("readarr")
        except ValueError:  # not connected
            return None
        return source if source.reachable() else None

    @staticmethod
    def _inventory(source: ArrSource) -> dict[str, Any]:
        authors = rows(source, "author")
        books = [b for a in authors for b in rows(source, "book", authorId=a["id"])]
        for book in books:  # a real Readarr lists books without their editions (and ISBNs)
            if "editions" not in book:
                book["editions"] = rows(source, "edition", bookId=book["id"])
        return {"roots": [r["path"] for r in rows(source, "rootfolder")], "authors": authors,
                "books": books}  # fmt: skip

    # -- Folders -----------------------------------------------------------------------------

    def _local(self, remote: str) -> Path | None:
        """Where a root folder of Readarr is for this server: as it is, else through the
        container prefix it lacks."""
        try:
            return self.setup.path_under_root(remote)
        except Exception:  # noqa: BLE001 - not here under that name
            pass
        pure = PurePosixPath(remote)
        candidates = [*self.setup.roots, *(f.path for f in self.setup.settings.library_folders)]
        return source_mapping(pure, candidates)

    def _register(self, remote: str) -> dict[str, Any]:
        from torrentlinker.ebooks import discover_books
        from torrentlinker.web.setup import FolderSetup

        local = self._local(remote)
        if local is None:
            return {"source": remote, "local": None, "reason": "unmapped_root", "books": 0}
        known = [f for f in self.setup.settings.library_folders if f.path == local]
        reason = "already_registered"
        if not known:
            self.setup.folder(
                FolderSetup(
                    local=str(local), purpose="library", kind=ContentKind.EBOOK, depth=None
                ),
                save=True,
            )
            reason = "registered"
        books = len(discover_books([local]).books)
        return {"source": remote, "local": str(local), "reason": reason, "books": books}

    # -- Follows -----------------------------------------------------------------------------

    def _follows(self, inventory: dict[str, Any], libraries: list[str]) -> dict[str, Any]:
        api = self.follows.books
        done: dict[str, list[str]] = {"books": [], "authors": []}
        skipped: dict[str, str] = {}
        by_author = {a["id"]: a for a in inventory["authors"]}
        for author in inventory["authors"]:
            name = str(author.get("authorName") or "")
            if not author.get("monitored") or not name:
                skipped[f"author:{author['id']}"] = "unmonitored" if name else "no_name"
            elif author.get("monitorNewItems") == "none":
                skipped[f"author:{author['id']}"] = "no_new_items"
            else:
                done["authors"].append(str(api.create({"author": name})["id"]))
        for book in inventory["books"]:
            key = f"book:{book['id']}"
            statistics = book.get("statistics") or {}
            isbn = next(
                (
                    str(e["isbn13"])
                    for e in book.get("editions") or []
                    if e.get("monitored") and e.get("isbn13")
                ),
                next((str(e["isbn13"]) for e in book.get("editions") or [] if e.get("isbn13")), ""),
            )
            if not book.get("monitored"):
                skipped[key] = "unmonitored"
            elif statistics.get("bookFileCount", 0) > 0:
                skipped[key] = "held"
            elif not isbn:
                skipped[key] = "no_isbn"
            else:
                author = by_author.get(book.get("authorId"), {})
                made = api.create({
                    "isbn": isbn, "title": book.get("title") or "",
                    "author": author.get("authorName") or "",
                    "year": str(book.get("releaseDate") or "")[:4],
                })  # fmt: skip
                done["books"].append(str(made["id"]))
        return {"made": done, "skipped": skipped}

    def _switches(self) -> None:
        """What Readarr did on its own, TorrentLinker does now: ticked for a migrating user."""
        self.follows.set_settings({
            "auto": True, "retry": True, "keep_library": True,
            "daily_gb": NO_LIMIT_GB, "daily_torrents": NO_LIMIT_TORRENTS,
        })  # fmt: skip

    # -- Running -----------------------------------------------------------------------------

    def run(self, *, roots: list[str] | None = None, config: str = "") -> dict[str, Any]:
        source = self._running()
        inventory = self._inventory(source) if source is not None else None
        if inventory is not None:
            remotes = list(inventory["roots"])
        elif config.strip():
            remotes = database_roots(config.strip())
        else:
            remotes = []
        remotes += [r for r in (roots or []) if r and r not in remotes]
        if not remotes:
            raise ValueError(
                "Readarr does not answer: give its root folders, or its config folder."
            )
        folders = [self._register(r) for r in remotes]
        result: dict[str, Any] = {
            "source": "readarr", "status": "imported" if source else "scanned",
            "running": source is not None, "folders": folders,
            "books": sum(f["books"] for f in folders), "follows": {"made": {}, "skipped": {}},
            "finished": self.clock(),
        }  # fmt: skip
        if inventory is not None:
            self._switches()
            result["follows"] = self._follows(
                inventory, [f["local"] for f in folders if f["local"]]
            )
        atomic_private(self.path, json.dumps(result, sort_keys=True).encode())
        return result
