"""Folders a connected Sonarr or Radarr owns, and the refusal that names the owner (#241).

While an instance is connected and answers, its root folders and its download clients'
category folders are its own: Ranger, Auto, Replace and Fichiers leave them alone unless the
Owner overrides one action (ADR-0036 Ownership). Only what is proven is guarded:

- a root folder or a client directory that maps to exactly one existing folder of this app;
- a category folder that a Torrent Client shows holding a torrent of that category in a folder
  named like the category.

A path nothing proves is not guarded. An instance that does not answer keeps its last known
folders (kept in arr-owned.json beside the connection) until it is disconnected or taken over;
one never read successfully guards nothing, and says so once in the log.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path, PurePosixPath

from torrentlinker.arr_preview import rows, source_mapping
from torrentlinker.arr_sources import API, ArrConnections, ArrSource
from torrentlinker.paths import PathMapper
from torrentlinker.web.security import atomic_private

logger = logging.getLogger(__name__)


class ArrGuard:
    def __init__(
        self,
        setup,
        make_source: Callable[[str, str], ArrSource] = ArrSource,
        ttl: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.setup, self.connections = setup, ArrConnections(setup)
        self.make_source, self.ttl, self.clock = make_source, ttl, clock
        self.path = self.connections.path.parent / "arr-owned.json"
        self.taken_path = self.connections.path.parent / "arr-takeover.json"
        self._lock = threading.Lock()
        self._cache: tuple[str, float, list[tuple[str, Path]]] | None = None
        self._warned: set[str] = set()

    def _remembered(self) -> dict:
        try:
            return json.loads(self.path.read_text())
        except (OSError, ValueError):
            return {}

    def taken(self) -> dict:
        """Sources this app took over (#256): their folders are no longer guarded."""
        try:
            return json.loads(self.taken_path.read_text())
        except (OSError, ValueError):
            return {}

    def folders(self) -> list[tuple[str, Path]]:
        """Every owned folder in this app's paths, with its owner's name."""
        taken = self.taken()
        state = {
            a: d
            for a, d in self.connections.state().items()
            if taken.get(a, {}).get("url") != d.get("url")
        }
        stamp = json.dumps(state, sort_keys=True)
        with self._lock:
            if self._cache and self._cache[0] == stamp and self.clock() - self._cache[1] < self.ttl:
                return self._cache[2]
            memory = self._remembered()
            kept = {
                a: m for a, m in memory.items() if a in state and m.get("url") == state[a]["url"]
            }
            if kept != memory:  # a disconnected source forgets its folders
                if kept or memory:
                    atomic_private(self.path, json.dumps(kept).encode())
                memory = kept
        found: list[tuple[str, Path]] = []
        changed = False
        for app, details in sorted(state.items()):
            name = details.get("instance_name") or app.title()
            label = app.title() if name.lower() == app else f"{app.title()} ({name})"
            last = memory.get(app, {"url": details["url"], "roots": [], "categories": {}})
            try:
                key = self.setup.secrets.get(ArrConnections._credential(app, details["url"]))
                if not key:
                    raise ValueError("no API key")
                roots, categories = self._owned(details["url"], key, last["categories"], app)
                last = {"url": details["url"], "roots": roots, "categories": categories}
                memory[app], changed = last, True
                self._warned.discard(app)
            except Exception as error:  # noqa: BLE001 - an outage never ends the guard
                if app not in memory and app not in self._warned:
                    self._warned.add(app)
                    logger.warning("%s does not answer and none of its folders is known: %s",
                                   label, error)  # fmt: skip
            found += [(label, Path(p)) for p in last["roots"]]
            found += [(label, Path(p)) for paths in last["categories"].values() for p in paths]
        with self._lock:
            if changed:
                atomic_private(self.path, json.dumps(memory).encode())
            self._cache = (stamp, self.clock(), found)
        return found

    def _owned(
        self, url: str, key: str, last: dict, app: str = ""
    ) -> tuple[list[str], dict[str, list[str]]]:
        source = self.make_source(url, key)
        if app in API:
            source.api = API[app]
        candidates = [*self.setup.roots, *(f.path for f in self.setup.settings.library_folders)]
        owned: set[Path] = set()
        for row in rows(source, "rootfolder"):
            if found := source_mapping(PurePosixPath(row.get("path") or ""), candidates):
                owned.add(found)
        categories: set[str] = set()
        for client in rows(source, "downloadclient"):
            for field in client.get("fields") or []:
                name, value = str(field.get("name", "")).lower(), field.get("value")
                if not isinstance(value, str) or not value:
                    continue
                if name.endswith("category"):
                    categories.add(value)
                elif name in {"tvdirectory", "moviedirectory", "musicdirectory"} and (
                    found := source_mapping(PurePosixPath(value), candidates)
                ):
                    owned.add(found)
        return sorted(map(str, owned)), self._category_folders(categories, last)

    def _category_folders(self, categories: set[str], last: dict) -> dict[str, list[str]]:
        """Per Torrent Client; one that does not answer keeps its last known folders."""
        folders: dict[str, list[str]] = {}
        if not categories:
            return folders
        for profile in self.setup.settings.client_profiles:
            try:
                scope = self.setup.for_client(profile.id)
                mapper = PathMapper(scope.settings.path_mappings)
                torrents = scope.client().torrents(with_files=False)
            except Exception:  # noqa: BLE001 - this client does not answer
                if profile.id in last:
                    folders[profile.id] = last[profile.id]
                continue
            found = set()
            for torrent in torrents:
                local = Path(mapper.to_local(str(torrent.save_path)))
                if torrent.category in categories and local.name == torrent.category:
                    found.add(str(Path(os.path.realpath(local))))
            folders[profile.id] = sorted(found)
        return folders

    def owner(self, path: Path) -> str | None:
        """The refusal naming who manages `path` (or a folder inside it), else None."""
        target = Path(os.path.realpath(path))
        for label, folder in self.folders():
            if target.is_relative_to(folder) or folder.is_relative_to(target):
                return f"{label} manages this folder."
        return None
