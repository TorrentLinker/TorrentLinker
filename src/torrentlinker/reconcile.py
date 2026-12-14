"""Reconcile Local Items against the client registrations for the active Indexer."""

from __future__ import annotations

import stat
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path, PurePosixPath

from torrentlinker.domain import ItemState, LocalItem, Torrent
from torrentlinker.matching import IgnoreList


def _hardlink(path: Path) -> tuple[int, int] | None:
    """Identify a regular file with multiple names without following symlinks."""
    try:
        info = path.lstat()
    except OSError:
        return None
    if stat.S_ISREG(info.st_mode) and info.st_nlink > 1 and info.st_ino:
        return info.st_dev, info.st_ino
    return None


@dataclass(frozen=True)
class Coverage:
    state: ItemState
    hashes: frozenset[str]
    hardlinked: bool


class SeededFiles:
    """One set of registrations per scan. Read inodes only when an unmatched item has a link."""

    def __init__(self, torrents: Iterable[Torrent]):
        self.by_path: dict[Path, set[str]] = defaultdict(set)
        self.roots: dict[str, Path] = {}
        self.paths: dict[str, set[Path]] = defaultdict(set)
        for torrent in torrents:
            key = torrent.hash.lower()
            paths = {torrent.save_path / rel for rel in torrent.files}
            self.paths[key].update(paths)
            for path in paths:
                self.by_path[path].add(key)
            roots = {torrent.save_path / PurePosixPath(rel).parts[0] for rel in torrent.files}
            if len(roots) == 1:
                self.roots[key] = roots.pop()

    @cached_property
    def by_inode(self) -> dict[tuple[int, int], set[str]]:
        result: dict[tuple[int, int], set[str]] = defaultdict(set)
        for path, hashes in self.by_path.items():
            if identity := _hardlink(path):
                result[identity].update(hashes)
        return result

    def coverage(self, item: LocalItem, ignore: IgnoreList) -> Coverage:
        if not self.by_path:
            return Coverage(ItemState.ORPHAN, frozenset(), False)
        content = [rel for rel in item.files if not ignore.matches(rel)] or list(item.files)
        covered = 0
        hashes: set[str] = set()
        linked = False
        episode_ids = None
        for rel in content:
            path = item.save_path / rel
            direct = self.by_path.get(path, set())
            hashes.update(direct)
            if item.within is not None:
                # A pack does not independently seed the episodes it contains.
                direct = {
                    h for h in direct if h in self.roots and self.roots[h].is_relative_to(item.path)
                }
            if direct:
                covered += 1
                continue
            identity = _hardlink(path)
            aliases = self.by_inode.get(identity, set()) if identity else set()
            if aliases and item.within is not None:
                # An episode in the detector's virtual pack has its own registration only
                # if that torrent contains just the episode's files, possibly renamed.
                if episode_ids is None:
                    episode_ids = {
                        inode for name in item.files if (inode := _hardlink(item.save_path / name))
                    }
                aliases = {
                    h
                    for h in aliases
                    if path not in self.paths[h]
                    and all(
                        p.is_relative_to(item.path) or _hardlink(p) in episode_ids
                        for p in self.paths[h]
                    )
                }
            if aliases:
                hashes.update(aliases)
                linked = True
                covered += 1
        if not covered:
            state = ItemState.ORPHAN
        elif covered == len(content):
            state = ItemState.SEEDED
        else:
            state = ItemState.PARTIALLY_SEEDED
        return Coverage(state, frozenset(hashes), linked)


def classify(
    items: Iterable[LocalItem], torrents: Iterable[Torrent], ignore: IgnoreList = IgnoreList()
) -> dict[Path, ItemState]:
    files = SeededFiles(torrents)
    return {item.path: files.coverage(item, ignore).state for item in items}
