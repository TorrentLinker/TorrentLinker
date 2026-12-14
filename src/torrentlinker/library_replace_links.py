"""Publish a completed replacement in a Ranger-linked film's library before retiring it."""

from __future__ import annotations

import os
from collections.abc import Iterable
from pathlib import Path

from torrentlinker.domain import Torrent
from torrentlinker.file_storage import FileStorage, StorageError
from torrentlinker.library_items import is_main_video, is_pack_extra
from torrentlinker.media import VIDEO
from torrentlinker.reseed_links import plain_path, relative_path, source_identity


def library_name(source_names: set[Path], names: Iterable[Path]) -> Path:
    aliases = set(names) - source_names
    if len(aliases) != 1:
        raise StorageError("Cannot identify a unique library name for this film.")
    return aliases.pop()


def snapshot(storage: FileStorage, paths: Iterable[Path]) -> dict[str, list[int]]:
    result = {}
    for path in paths:
        storage.under_roots(plain_path(path))
        if path.exists():
            stamp = source_identity(path)
            if any(source_identity(alias) != stamp for alias in storage.partners(path)):
                raise StorageError(f"The original hardlinks no longer match: {path}")
            result[str(path)] = stamp
    return result


def verify_cleanup(
    storage: FileStorage, paths: set[Path], expected: dict[str, list[int]], *, override: bool
) -> None:
    for path in paths:
        storage.under_roots(plain_path(path))
        if path.exists() and source_identity(path) != expected.get(str(path)):
            raise StorageError(f"The old release file has changed: {path}")
        if set(storage.partners(path)) - paths:
            raise StorageError(f"Another library name now uses the old release: {path}")
    storage.refuse_owned(*paths, override=override)


def film_source(torrent: Torrent, base: Path) -> Path:
    state = torrent.state.lower()
    if torrent.progress < 1 or any(word in state for word in ("checking", "missing", "error")):
        raise StorageError("The replacement download is incomplete.")
    rel, size = movie_file(torrent)
    source = base / rel
    if source_identity(source)[2] != size:
        raise StorageError("The replacement film's size differs from the Torrent Client.")
    return source


def movie_file(torrent: Torrent) -> tuple[Path, int]:
    videos = [
        (rel, size)
        for name, size in torrent.files.items()
        if (rel := relative_path(name)).suffix.lower() in VIDEO and not is_pack_extra(rel)
    ]
    biggest = max((size for _, size in videos), default=0)
    main = [(rel, size) for rel, size in videos if size > 0 and is_main_video(rel, size, biggest)]
    if len(main) != 1:
        raise StorageError("Cannot identify a single completed replacement film.")
    return main[0]


def publish_link(
    storage: FileStorage,
    source: Path,
    old_library: Path,
    infohash: str,
    old_paths: set[Path],
    saved: str,
    *,
    override: bool,
) -> Path:
    """Never overwrite a name. An interrupted link creation is rediscovered on retry."""
    storage.under_roots(plain_path(source))
    folder = old_library.parent
    root = storage.under_roots(plain_path(folder))
    if source in old_paths or any(p.exists() and source.samefile(p) for p in old_paths):
        raise StorageError("The replacement and the old release share a file.")
    candidates: list[Path]
    if saved:
        candidates = [Path(saved)]
    else:
        registered = sorted(p for p in storage.partners(source) if p.parent == folder)
        preferred = folder / source.name
        fallback = folder / f"{source.stem} [{infohash[:12]}]{source.suffix}"
        candidates = [*registered, preferred, fallback]
    for target in candidates:
        if target.parent != folder or target in old_paths or target == source:
            continue
        if set(storage.partners(target)) - {source}:
            continue
        if os.path.lexists(target):
            if target.is_symlink() or not target.is_file() or not source.samefile(target):
                continue
        else:
            storage.refuse_owned(source, target, override=override)
            target.hardlink_to(source)
        plain_path(target)
        storage.refuse_owned(source, target, override=override)
        if not source.samefile(target) or target.stat().st_nlink < 2:
            raise StorageError("The replacement library hardlink could not be verified.")
        if os.name == "posix":
            fd = os.open(folder, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        storage.pair_names(source, target)
        # Ranger originally paired the two release directories as well as each file.
        # The library directory now also contains another torrent and cannot be trashed
        # together with the old download directory.
        originals = storage.partners(old_library)
        for ancestor in old_library.parents:
            if ancestor == root:
                break
            for other in storage.partners(ancestor):
                if any(original.is_relative_to(other) for original in originals):
                    storage.unpair_names(ancestor, other)
        return target
    raise StorageError("No safe library name is available for the completed replacement film.")
