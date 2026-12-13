"""Orphaned files (#263): files in Download Folders that no torrent of any client uses.

A file is used when a torrent lists it (or sits in a folder a torrent says is its content), or
when another name of the same file (same device and inode, a hardlink) is used: a release
ranged by hardlink keeps seeding from the Download Folder and the Library name, and neither
is an orphan. Nothing here deletes: the Owner sends the files to the Corbeille as a Tâche.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from torrentlinker.file_storage import TRASH_NAME

# A client adds these to a file it has not finished.
PARTIAL = (".!qB", ".part", ".!ut")


def _identity(path: Path) -> tuple[int, int] | None:
    try:
        info = path.lstat()
    except OSError:
        return None
    if not stat.S_ISREG(info.st_mode) or not info.st_ino:
        return None
    return info.st_dev, info.st_ino


def _files(folder: Path) -> Iterable[Path]:
    for root, dirs, names in os.walk(folder):
        dirs[:] = [d for d in dirs if d != TRASH_NAME]
        for name in names:
            yield Path(root) / name


def orphans(folders: Iterable[Path], used: Iterable[Path]) -> list[dict[str, Any]]:
    """The regular files under `folders` no `used` path accounts for, largest first.

    `used` holds the files and the content folders of every torrent, in this app's view."""
    names: set[Path] = set()
    identities: set[tuple[int, int]] = set()
    for path in used:
        names.add(path)
        for partial in PARTIAL:
            names.add(path.with_name(path.name + partial))
        if path.is_dir() and not path.is_symlink():
            for inside in _files(path):
                names.add(inside)
                if found := _identity(inside):
                    identities.add(found)
        elif found := _identity(path):
            identities.add(found)
    rows: dict[Path, dict[str, Any]] = {}
    for folder in dict.fromkeys(Path(f) for f in folders):
        for file in _files(folder):
            if file in rows or file in names or any(p in names for p in file.parents):
                continue
            found = _identity(file)
            if found is None or found in identities:
                continue
            rows[file] = {
                "path": str(file),
                "name": file.name,
                "folder": str(folder),
                "size": file.lstat().st_size,
                "linked": file.lstat().st_nlink > 1,
            }
    return sorted(rows.values(), key=lambda r: (-r["size"], r["path"]))
