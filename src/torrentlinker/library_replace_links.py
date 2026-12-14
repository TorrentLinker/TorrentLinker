"""Publish a completed replacement in a Ranger-linked film's library before retiring it."""

from __future__ import annotations

import os
from collections.abc import Iterable, Iterator
from pathlib import Path

from torrentlinker.domain import Torrent
from torrentlinker.file_storage import FileStorage, StorageError
from torrentlinker.library_items import is_main_video, is_pack_extra
from torrentlinker.media import VIDEO
from torrentlinker.paths import PathMapper
from torrentlinker.qbit import Qbit
from torrentlinker.reconcile import _hardlink
from torrentlinker.reseed_links import plain_path, relative_path, source_identity


class TorrentFileIndex:
    """Load exact files only for live torrents whose content can contain a requested name."""

    def __init__(self, client: Qbit, mapper: PathMapper) -> None:
        self.client, self.mapper = client, mapper
        self.rows = client.torrents(with_files=False)
        self.details: dict[str, tuple[Torrent, set[Path]]] = {}

    def matching(self, paths: set[Path]) -> Iterator[tuple[Torrent, set[Path]]]:
        for row in self.rows:
            top = Path(self.mapper.to_local(str(row.content_path or row.save_path)))
            if not any(path.is_relative_to(top) for path in paths):
                continue
            if row.hash not in self.details:
                torrent = self.client.torrent(row.hash, with_files=True)
                if torrent is None:
                    continue
                if not torrent.files:
                    raise StorageError("Cannot verify a torrent's files before replacement.")
                base = Path(self.mapper.to_local(str(torrent.save_path)))
                self.details[row.hash] = (
                    torrent,
                    {base / relative_path(name) for name in torrent.files},
                )
            torrent, files = self.details[row.hash]
            if paths.intersection(files):
                yield torrent, files


def registered_names(storage: FileStorage, path: Path) -> set[Path]:
    partners = storage.partners(path)
    if partners:
        inode = _hardlink(plain_path(path))
        if inode is None or any(_hardlink(plain_path(p)) != inode for p in partners):
            raise StorageError("The recorded library hardlink no longer matches its download.")
    return {path, *partners}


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


def notification_cleanup(
    storage: FileStorage, old: Torrent, base: Path, previous: set[Path]
) -> tuple[list[Path], Path | None]:
    """Keep other editions in place when retiring a notified release, including a film
    linked into a shared library directory or an ordinary folder with extra files."""
    from torrentlinker.media import is_episode

    files = {base / relative_path(name) for name in old.files}
    tops = {base / relative_path(name).parts[0] for name in old.files}
    if not files or (previous != tops and previous != files):
        raise StorageError("Cannot verify the original torrent's registered files.")
    paired_files = {path: registered_names(storage, path) for path in files}
    for path, names in paired_files.items():
        if path.is_file() and path.stat().st_nlink > len(names):
            raise StorageError("An original file has unregistered library names.")
    if not any(len(names) > 1 for names in paired_files.values()) and not any(
        storage.partners(path) for path in tops
    ):
        if previous == files or any(
            p not in files and (p.is_symlink() or not p.is_dir())
            for top in tops
            if top.is_dir()
            for p in top.rglob("*")
        ):
            return sorted(files), None
        return sorted(tops), None
    main, _ = movie_file(old)
    if (
        is_episode(main)
        or is_episode(Path(old.name))
        or any(
            path != base / main and path.suffix.lower() in VIDEO and len(names) > 1
            for path, names in paired_files.items()
        )
    ):
        raise StorageError("Cannot verify a replacement for every linked video in this release.")
    library = library_name(files, paired_files[base / main])
    cleanup: set[Path] = set().union(*paired_files.values())
    return sorted(cleanup), library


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
    storage.under_roots(plain_path(folder))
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
        unpair_release_directories(storage, old_library)
        return target
    raise StorageError("No safe library name is available for the completed replacement film.")


def unpair_release_directories(storage: FileStorage, path: Path) -> None:
    """A retained directory with other editions cannot be retired with the old torrent."""
    originals = storage.partners(path)
    if not originals:
        return
    root = storage.under_roots(path)
    for ancestor in path.parents:
        if ancestor == root:
            break
        for other in storage.partners(ancestor):
            if any(original.is_relative_to(other) for original in originals):
                storage.unpair_names(ancestor, other)
