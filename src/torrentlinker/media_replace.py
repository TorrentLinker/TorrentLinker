"""What Médias knows about replacing a library film (ADR-0029, #203, #204).

`replace_context` describes the old release of a "Meilleure version sur le tracker" film (its
file, whether its torrent still seeds, and where the new release would land);
`follow_replacement` moves the watch state, progress and playlists of the old file to the new one.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from torrentlinker.domain import Torrent
from torrentlinker.file_storage import FileStorage, StorageError
from torrentlinker.library_replace import SEEDING, FinRule, Placement, placement
from torrentlinker.library_replace_links import (
    TorrentFileIndex,
    library_name,
    movie_file,
    registered_names,
)
from torrentlinker.media import VIDEO, identity
from torrentlinker.paths import PathMapper


def _top_level(torrent, mapper: PathMapper) -> list[Path]:
    """What the torrent put on disk: its files, or the folder holding them."""
    base = Path(mapper.to_local(str(torrent.save_path)))
    return sorted({base / Path(name).parts[0] for name in torrent.files})


def _free(folder: Path) -> int:
    stat = os.statvfs(folder)
    return stat.f_bavail * stat.f_frsize


def _linked_release(
    path: Path,
    storage: FileStorage,
    setup,
    mapper: PathMapper,
) -> tuple[Torrent, list[Path], Path]:
    """Identify a Ranger-linked film from its registered files. A library folder can
    contain other editions, so only the old release's individual files go to the trash."""
    names = registered_names(storage, path)
    index = TorrentFileIndex(setup.client(), mapper)
    holders = list(index.matching(names))
    if len(holders) != 1:
        raise StorageError("The linked film needs one confirmed source torrent for replacement.")
    holder, files = holders[0]
    main, _ = movie_file(holder)
    if Path(mapper.to_local(str(holder.save_path))) / main not in names:
        raise StorageError("The selected film does not match the main file of the old torrent.")
    cleanup = set(files)
    for file in files:
        cleanup.update(registered_names(storage, file))
    if any(t.hash != holder.hash for t, _ in index.matching(cleanup)):
        raise StorageError("Another torrent shares files of the linked release.")
    return holder, sorted(cleanup), library_name(files, names)


def replace_context(
    media, client_id: str, setup, infohash: str, storage: FileStorage
) -> dict[str, Any]:
    """The library film this tracker release would replace, or `{"available": False}`."""
    upgrades = media._tracker_cache(client_id, "tracker-upgrade")
    key = next(
        (
            k
            for k, entry in upgrades.items()
            if any(r["hash"] == infohash for r in entry.get("releases") or [])
        ),
        None,
    )
    film = media._library_films(client_id).get(key) if key else None
    if not film or not film.get("files"):
        return {"available": False}
    entry = media.tracker_entry(client_id, infohash)
    release = entry["release"]
    current = max(film["files"], key=lambda f: f["size"])
    with media.lock:
        row = media.db.execute(
            "SELECT path FROM media_items WHERE client=? AND id=?", (client_id, current["id"])
        ).fetchone()
    if row is None:
        return {"available": False}
    path = Path(row["path"])
    mapper = PathMapper(setup.settings.path_mappings)
    old: dict[str, Any] = {
        "hash": "", "paths": [str(path)], "seeding": False, "hours": 0.0, "ratio": 0.0,
    }  # fmt: skip
    live: Torrent | None
    linked = storage.partners(path)
    if linked:
        try:
            live, paths, library_file = _linked_release(path, storage, setup, mapper)
            old["library_file"] = str(library_file)
        except StorageError as error:
            return {"available": False, "problem": str(error)}
        except Exception:  # an offline client cannot confirm which torrent to remove
            return {
                "available": False,
                "problem": "Could not verify the linked film with the Torrent Client.",
            }
    else:
        observed = media.agent.for_client(client_id).observed
        holder = next(
            (
                t
                for t in observed
                if any(
                    (Path(mapper.to_local(str(t.save_path))) / name).absolute() == path.absolute()
                    for name in t.files
                )
            ),
            None,
        )
        live = holder
        paths = _top_level(holder, mapper) if holder is not None else []
        if holder is not None:
            try:
                live = setup.client().torrent(holder.hash, with_files=False) or holder
            except Exception:  # noqa: BLE001 - the observed state is good enough
                pass
        if any(path.is_relative_to(folder.path) for folder in setup.settings.library_folders):
            old["library_file"] = str(path)
            paths = [path]
            if holder is not None:
                try:
                    main, _ = movie_file(holder)
                    if Path(mapper.to_local(str(holder.save_path))) / main != path:
                        raise StorageError(
                            "The selected film is not the main file of this torrent."
                        )
                except StorageError as error:
                    return {"available": False, "problem": str(error)}
    if live is not None:
        old.update(
            hash=live.hash.lower(),
            paths=[str(p) for p in paths],
            seeding=live.progress >= 1 and live.state.lower() in SEEDING,
            hours=round(live.seeding_time / 3600, 1),
            ratio=round(live.ratio, 2),
        )
    try:
        download = setup.verified_download_folder(release.get("category"))
    except Exception:  # noqa: BLE001 - no Download Folder for this category
        download = None
    where = None
    problem = ""
    try:
        found = placement(path.parent, int(release["size"]), download)
        if old.get("library_file"):
            configured = media.agent.for_client(client_id).download_destinations()
            if str(found.folder) not in configured:
                if download is None:
                    raise ValueError("Choose a Download Folder for the replacement film.")
                found = Placement(
                    download, True, "The completed download will be hardlinked into the library."
                )
        stat = os.statvfs(found.folder)
        where = {
            "folder": str(found.folder), "fallback": found.fallback, "reason": found.reason,
            "free": stat.f_bavail * stat.f_frsize, "beside": str(path.parent),
            "beside_free": _free(path.parent),
        }  # fmt: skip
    except (OSError, ValueError) as error:
        problem = str(error)
    return {
        "available": True,
        "film": key,
        "old": {
            "name": path.name, "size": current["size"], "own_score": release.get("own_score"),
            **old,
        },
        "new": {"name": release["name"], "size": release["size"]},
        "placement": where,
        "category": release.get("category"),
        "problem": problem,
    }  # fmt: skip


def old_item_ids(media, client_id: str, old_paths: list[str]) -> list[str]:
    with media.lock:
        rows = media.db.execute(
            "SELECT id, path FROM media_items WHERE client=?", (client_id,)
        ).fetchall()
    chosen = [Path(p).absolute() for p in old_paths]
    return [
        r["id"] for r in rows if any(Path(r["path"]).absolute().is_relative_to(c) for c in chosen)
    ]


def follow_replacement(media, client_id: str, old_ids: list[str], new_paths: list[Path]) -> None:
    """The new file takes the old one's watch state, progress and playlists; Médias then
    lists only the new one."""
    videos = [p for p in new_paths if p.suffix.lower() in VIDEO]
    if not videos or not old_ids:
        return
    new_id = identity(str(videos[0].absolute()))
    old_ids = [old for old in old_ids if old != new_id]
    if not old_ids:
        return
    with media.lock, media.db:
        for old in old_ids:
            media.db.execute(
                "INSERT INTO media_progress"
                " (client, item, position, duration, watched, account, viewer, updated)"
                " SELECT client, ?, position, duration, watched, account, viewer, updated"
                " FROM media_progress WHERE client=? AND item=?"
                " ON CONFLICT(client,item,account,viewer) DO UPDATE SET position=excluded.position,"
                " duration=excluded.duration, watched=excluded.watched, updated=excluded.updated"
                " WHERE COALESCE(excluded.updated,0) >= COALESCE(media_progress.updated,0)",
                (new_id, client_id, old),
            )
            media.db.execute(
                "DELETE FROM media_progress WHERE client=? AND item=?", (client_id, old)
            )
        for row in media.db.execute(
            "SELECT id, items FROM media_playlists WHERE client=?", (client_id,)
        ).fetchall():
            items = json.loads(row["items"])
            swapped: list[str] = []
            for item in items:
                item = new_id if item in old_ids else item
                if item not in swapped:
                    swapped.append(item)
            if swapped != items:
                media.db.execute(
                    "UPDATE media_playlists SET items=? WHERE id=?",
                    (json.dumps(swapped), row["id"]),
                )
        media.db.execute(
            f"DELETE FROM media_items WHERE client=? AND id IN ({','.join('?' * len(old_ids))})",
            (client_id, *old_ids),
        )


def follow_series_replacement(media, run: dict[str, Any]) -> None:
    """Keep playback and playlists with the same episode, including an exact multi-episode file."""
    client = run["client"]
    links = run["series_links"]
    transfers = []
    with media.lock:
        for path, old in run["series_plan"]["episodes"].items():
            items = [old["item"], identity(path), *(identity(a) for a in old.get("aliases", []))]
            matches = [
                (source, link)
                for source, link in links.items()
                if set(link["episodes"]) == set(old["numbers"])
            ]
            if len(matches) == 1:
                source, link = matches[0]
                transfers.append(
                    (list(dict.fromkeys([*items, identity(source)])), Path(link["library"]))
                )
                continue
            # A position in a double episode cannot be translated to a different cut. Keep
            # that edition accessible if a viewer or playlist is still using it.
            for item in items:
                if media.db.execute(
                    "SELECT 1 FROM media_progress WHERE client=? AND item=? UNION ALL "
                    "SELECT 1 FROM media_playlists, json_each(media_playlists.items) "
                    "WHERE client=? AND json_each.value=? LIMIT 1",
                    (client, item, client, item),
                ).fetchone():
                    raise StorageError(
                        "Saved viewing state needs the original multi-episode edition."
                    )
        for items, target in transfers:
            follow_replacement(media, client, items, [target])


class CurrentRelease(ValueError):
    """The selected tracker release is already serving the film on disk."""


def download_replacing(
    media, replacements, client_id: str, setup, infohash: str, *,
    replace: bool, wait: bool, rule: FinRule, actor: str, owner: bool = True,
    send: Callable[[str, str], Any] | None = None, follow_id: str = "",
) -> dict[str, Any]:  # fmt: skip
    """Télécharger on a better version: send the release and record the replacement of the
    library film it beats. One path for the Owner's click and for a follow's upgrade; the
    latter sends through `send`, which checks the follows' limits, and is recorded only once
    the send was accepted."""
    context: dict[str, Any] = (
        replace_context(media, client_id, setup, infohash, replacements.storage)
        if owner
        else {"available": False}
    )
    if context["available"] and context["old"]["hash"].lower() == infohash.lower():
        raise CurrentRelease("This torrent already supplies the library file.")
    if replace and context.get("problem"):
        raise ValueError(context["problem"])
    if replace and context["available"]:
        replacements.storage.refuse_owned(*context["old"]["paths"])
    folder = None
    where: dict[str, Any] | None = None
    if context["available"]:
        where = context["placement"]
        if not where:
            raise ValueError(context["problem"])
        if send is not None:
            # The follows' grant sends only into a configured Download Folder.
            configured = media.agent.for_client(client_id).download_destinations()
            if str(setup.path_under_root(where["folder"])) not in configured:
                download = setup.verified_download_folder(context["category"])
                where = {
                    "folder": str(download), "fallback": True,
                    "reason": "An automatic upgrade downloads into the Download Folder.",
                }  # fmt: skip
        folder = setup.path_under_root(where["folder"])
    if send is None:
        sent = media.tracker_download(client_id, setup, infohash, folder)
    else:
        sent = media.tracker_enqueue(client_id, setup, infohash, folder, follow_id=follow_id)
        send(client_id, infohash)
    if context["available"] and where is not None:
        found = context["old"]
        replacements.start(
            client_id,
            context["film"],
            new_hash=infohash,
            old_hash=found["hash"],
            old_paths=[Path(p) for p in found["paths"]],
            replace=replace,
            wait=replace and wait and found["seeding"],
            rule=rule,
            actor=actor,
            where=Placement(Path(where["folder"]), where["fallback"], where["reason"]),
            old_items=old_item_ids(media, client_id, found["paths"]),
            library_file=found.get("library_file"),
        )
    return sent


def auto_upgrade(
    media, replacements, client_id: str, keys: list[str], cutoff: int, rule: FinRule,
    send: Callable[[str, str], Any], *, target: str = "", follow_id: str = "",
    accept: Callable[[dict[str, Any]], bool] | None = None,
) -> str:  # fmt: skip
    """Replace the library film by the better release Better versions suggests, when the
    film's own file scores below the cutoff. Returns what was replaced, or "" when nothing was."""
    setup = media.setup(client_id)
    current_hashes: set[str] = set()

    def eligible(release):
        return release["hash"].lower() not in current_hashes and (accept is None or accept(release))

    while better := media.better_version(client_id, setup, keys, target=target, accept=eligible):
        # With a target quality the pick already checked the film's own resolution.
        if not target and better["own_score"] >= cutoff:
            break
        if any(
            run["film"] == better["film"] and run["state"] in {"downloading", "seeding-out"}
            for run in replacements.runs(client_id)
        ):
            break
        try:
            download_replacing(
                media, replacements, client_id, setup, better["hash"],
                replace=True, wait=True, rule=rule, actor="follow", send=send, follow_id=follow_id,
            )  # fmt: skip
        except CurrentRelease:
            # A renamed library file can score below the tracker name of its own torrent.
            current_hashes.add(better["hash"].lower())
            continue
        return f"{better['name']} ({better['own_score']:g} to {better['score']:g})"
    return ""
