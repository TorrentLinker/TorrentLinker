"""What Explorateur knows about the entries of a folder: the film they hold and the torrent
that seeds them (ADR-0029, #207, #208)."""

from __future__ import annotations

import ntpath
import os
import posixpath
import stat
import time
from pathlib import Path
from typing import Any

from torrentlinker.media import VIDEO


def seeds_of(torrents: list[tuple[str, str, Any]]) -> list[tuple[Path, dict[str, Any]]]:
    """The content each torrent puts on disk (a file, or a folder), with who seeds it.

    `torrents` holds (client id, client name, Torrent)."""
    found: list[tuple[Path, dict[str, Any]]] = []
    for client_id, client_name, torrent in torrents:
        # Without its file list a torrent still says where its content is: the client's
        # content path, which follows every rename inside the torrent; its name only when the
        # client gives none. Never "no torrent here" for want of a list (the files would be
        # taken for free and renamed or copied away behind the client's back).
        save = Path(torrent.save_path)
        # Its own folders: in each first-level folder it touches, the deepest one holding its
        # files there ("Series/Saison 01"), never the whole series beside the other seasons'
        # torrents, even once its files sit under two series' names.
        groups: dict[str, list[str]] = {}
        for name in torrent.files:
            groups.setdefault(Path(name).parts[0], []).append(name)
        tops = set()
        for first, names in groups.items():
            if len(names) > 1:
                tops.add(save / Path(os.path.commonpath(names)))
            elif len(Path(names[0]).parts) > 1:
                tops.add(save / Path(names[0]).parent)
            else:
                tops.add(save / first)
        if not tops and torrent.content_path is not None:
            content = Path(torrent.content_path)
            inside = content.relative_to(save).parts if content.is_relative_to(save) else ()
            # The save folder itself is never one torrent's content (files in several
            # folders): its file list says which, or its name at worst.
            tops = {save / inside[0]} if inside else set()
        tops = tops or {save / torrent.name}
        for top in sorted(tops):
            found.append(
                (
                    top,
                    {
                        "client": client_name, "client_id": client_id,
                        "hash": torrent.hash.lower(), "ratio": round(torrent.ratio, 2),
                        "name": torrent.name, "save_path": str(torrent.save_path),
                        "seeding": torrent.is_seeding,
                        "complete": torrent.progress >= 1.0,
                        "verifying": "check" in torrent.state.lower(),
                    },
                )
            )  # fmt: skip
    return found


def link_sources(client_id, client_name, torrent, mapper):
    """Locate originals behind links in a client's configured Link Folder.

    The symlink text belongs to the client namespace, including relative links on
    SSHFS. The torrent still owns the original even when its save path names links.
    """
    from torrentlinker.reseed_links import relative_path

    save = Path(torrent.save_path)
    found = []
    for filename in torrent.files:
        link = save / relative_path(filename)
        if not link.is_symlink():
            continue
        raw = os.readlink(link)
        parent = mapper.to_qbit(str(link.parent))
        namespace = ntpath if ntpath.splitdrive(parent)[0] or "\\" in parent else posixpath
        remote = namespace.normpath(namespace.join(parent, raw))
        source = Path(mapper.to_local(remote))
        if source.is_absolute():
            found.append(
                (
                    source,
                    {
                        "client": client_name,
                        "client_id": client_id,
                        "hash": torrent.hash.lower(),
                        "name": torrent.name,
                        "save_path": str(save),
                        "ratio": round(torrent.ratio, 2),
                        "seeding": torrent.is_seeding,
                        "complete": torrent.progress >= 1.0,
                        "verifying": "check" in torrent.state.lower(),
                        "linked": True,
                    },
                )
            )
    return found


def seeds_under(
    path: Path, seeds: list[tuple[Path, dict[str, Any]]]
) -> list[tuple[Path, dict[str, Any]]]:
    """The torrents whose content is the path, inside it or holds it."""
    return [(top, info) for top, info in seeds if _related(path, top)]


def torrents_using(
    path: Path,
    rows: list[tuple[str, str, Any]],
    originals: list[tuple[Path, dict[str, Any]]] = (),  # type: ignore[assignment]
) -> list[dict[str, Any]]:
    """Every torrent that uses the path: through a file it lists, a hard link of one, or a
    symlink of a Link Folder (`originals`, the files those symlinks point at). `rows` holds
    (client id, client name, Torrent) with their files, read fresh."""
    found: dict[tuple[str, str], dict[str, Any]] = {
        (info["client_id"], info["hash"]): info for top, info in originals if _related(path, top)
    }
    names = _hardlinks(path)
    for client_id, client_name, torrent in rows:
        save = Path(torrent.save_path)
        if torrent.files:
            files = [save / name for name in torrent.files]
        else:
            files = [Path(torrent.content_path) if torrent.content_path else save / torrent.name]
        for file in files:
            same = _related(path, file)
            if not same and names:
                try:
                    info = file.lstat()
                except OSError:
                    continue
                same = stat.S_ISREG(info.st_mode) and (info.st_dev, info.st_ino) in names
            if same:
                found.setdefault(
                    (client_id, torrent.hash.lower()),
                    {
                        "client": client_name, "client_id": client_id,
                        "hash": torrent.hash.lower(), "name": torrent.name,
                    },
                )  # fmt: skip
                break
    return list(found.values())


def _hardlinks(path: Path) -> set[tuple[int, int]]:
    """The identities of the files under the path that have another name somewhere."""
    found: set[tuple[int, int]] = set()
    try:
        if path.is_symlink() or not path.is_dir():
            files = [path]
        else:
            files = [Path(root) / name for root, _, names in os.walk(path) for name in names]
        for file in files:
            info = file.lstat()
            if stat.S_ISREG(info.st_mode) and info.st_nlink > 1 and info.st_ino:
                found.add((info.st_dev, info.st_ino))
    except OSError:
        pass
    return found


def _related(entry: Path, other: Path) -> bool:
    return entry == other or entry.is_relative_to(other) or other.is_relative_to(entry)


# The torrents' hard-linked files, per disk: walking every torrent's tree is slow on a large
# library, so the map is kept a short while for the same torrents (#248).
_SHARED_FOR = 120.0
_shared_cache: dict[int, tuple[float, frozenset[str], dict[tuple[int, int], dict[str, Any]]]] = {}


def _shared(
    device: int, seeds: list[tuple[Path, dict[str, Any]]]
) -> dict[tuple[int, int], dict[str, Any]]:
    """The identities of the hard-linked files of the torrents on this disk, to their torrent."""
    tops = frozenset(str(top) for top, _ in seeds)
    kept = _shared_cache.get(device)
    now = time.monotonic()
    if kept is not None and kept[1] == tops and now - kept[0] < _SHARED_FOR:
        return kept[2]
    shared: dict[tuple[int, int], dict[str, Any]] = {}
    for top, info in seeds:
        try:
            if top.lstat().st_dev != device:
                continue  # a hard link never crosses disks
        except OSError:
            continue
        for identity in _hardlinks(top):
            shared.setdefault(identity, info)
    _shared_cache[device] = (now, tops, shared)
    return shared


def annotate(
    folder: Path,
    entries: list[dict[str, Any]],
    films: list[dict[str, Any]],
    seeds: list[tuple[Path, dict[str, Any]]],
) -> None:
    """Add `seed` (the torrent using the entry) and `film` (title, Médias id) to each entry.

    An entry no torrent holds by path but whose files are hard links of a torrent's files
    (#238, #248) gets that torrent as `seed` and `linked`: the library's name of the file.

    `films` holds Médias' video items under the folder: {id, path, title}."""
    shared: dict[tuple[int, int], dict[str, Any]] | None = None
    for entry in entries:
        path = folder / entry["name"]
        related = [info for top, info in seeds if _related(path, top)]
        if not related:
            names = _hardlinks(path)
            if names:
                if shared is None:
                    shared = _shared(next(iter(names))[0], seeds)
                found = next((shared[i] for i in names if i in shared), None)
                if found:
                    related = [found]
                    entry["linked"] = True
        if related:
            entry["seed"] = related[0]
            torrents = {(i["client_id"], i["hash"]): i for i in related}
            if len(torrents) > 1:
                entry["seeds"] = [
                    {key: info[key] for key in ("client_id", "hash", "client", "name")}
                    for info in torrents.values()
                ]
        inside = [f for f in films if Path(f["path"]).is_relative_to(path)]
        if inside and (not entry["dir"] or len(inside) == 1 or _one_film(inside)):
            entry["film"] = {"id": inside[0]["id"], "title": inside[0]["title"]}
        elif len(inside) > 1:
            entry["films"] = len(inside)


def _one_film(items: list[dict[str, Any]]) -> bool:
    """Several files of one film (the film and its extras) are still one film."""
    return len({f["title"] for f in items}) == 1


def media_films(media: Any, client_id: str, folder: Path) -> list[dict[str, Any]]:
    """The films Médias lists under a folder, read without parsing every item."""
    prefix = str(folder.absolute()).rstrip("/") + "/"
    escaped = prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    with media.lock:
        rows = media.db.execute(
            "SELECT id, path, json_extract(body, '$.title') AS title FROM media_items"
            " WHERE client=? AND path LIKE ? ESCAPE '\\'"
            " AND json_extract(body, '$.kind')='video' AND json_extract(body, '$.series') IS NULL",
            (client_id, escaped + "%"),
        ).fetchall()
    return [
        {"id": r["id"], "path": r["path"], "title": r["title"] or ""}
        for r in rows
        if Path(r["path"]).suffix.lower() in VIDEO
    ]
