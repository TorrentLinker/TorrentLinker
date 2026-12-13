"""Journal receipts for moves that change several registrations or use a Link Folder."""

from __future__ import annotations

import logging
import os
import stat
from pathlib import Path

from torrentlinker.file_storage import StorageError, fingerprint, inventory, rename_new
from torrentlinker.reseed_links import relative_path
from torrentlinker.storage_moves import move_torrent, refusal, rename_in_torrent, verify_at

logger = logging.getLogger(__name__)


def registration(client, info):
    torrent = client.torrent(info["hash"], with_files=True)
    if torrent is None or not torrent.files or torrent.hash.lower() != info["hash"].lower():
        raise StorageError("Cannot record the torrent's complete registration.")
    return {
        "client_id": info["client_id"],
        "hash": info["hash"],
        "save_path": str(torrent.save_path),
        "files": dict(torrent.files),
    }


def finish_receipt(item, source, target, clients):
    item["undo"] = {
        "registered": {
            "files": [
                {
                    "source": str(source),
                    "final": str(target),
                    "identity": fingerprint(target),
                    "trash_id": item.get("trashed"),
                }
            ],
            "clients": clients,
        }
    }


def _target(old, paths):
    for source, final in paths.items():
        if old.is_relative_to(source):
            return final / old.relative_to(source)
    raise StorageError(f"The journal has no final path for {old}.")


def _check_layout(tasks, row, client, paths):
    layout = Path(row["layout"])
    root = tasks.link_root_of(row["client_id"])
    if not root or layout.parent != Path(root) or layout.is_symlink() or not layout.is_dir():
        raise StorageError("The configured Link Folder or recorded layout changed.")
    expected = {}
    for name in row["files"]:
        rel = relative_path(name)
        final = _target(Path(row["save_path"]) / rel, paths)
        expected[layout / rel] = getattr(client, "client_path", str)(str(final))
    directories = {d for link in expected for d in link.parents if d.is_relative_to(layout)} - {
        layout
    }
    if (
        layout.resolve() != layout
        or set(layout.rglob("*")) != expected.keys() | directories
        or any(d.is_symlink() or not d.is_dir() for d in directories)
        or any(not p.is_symlink() or os.readlink(p) != value for p, value in expected.items())
    ):
        raise StorageError("The Link Folder contents changed since this move.")
    return expected, directories


def _check_registration(client, row, original=False):
    expected = row["save_path"] if original else row.get("layout") or row["current"]
    files = row["files"] if original else row.get("current_files", row["files"])
    torrent = client.torrent(row["hash"], with_files=True)
    if (
        torrent is None
        or torrent.hash.lower() != row["hash"].lower()
        or torrent.save_path != Path(expected)
        or torrent.files != files
        or refusal(torrent)
    ):
        raise StorageError("The torrent registration changed since the recorded move.")


def _restore_client(tasks, client, row, paths, original):
    before = Path(row["save_path"])
    after = Path(row.get("layout") or row["current"])
    where = before if original else after
    mode = row.get("mode", "repoint")
    if mode == "rename":
        source, final = next(iter(paths.items()))
        old, new = (final, source) if original else (source, final)
        rename_in_torrent(
            client,
            row["hash"],
            old.relative_to(before).as_posix(),
            new.relative_to(before).as_posix(),
        )
    elif mode == "move":
        move_torrent(client, row["hash"], where)
    elif row.get("layout") and (locate := getattr(client, "locate_existing", None)):
        locate(row["hash"], str(where))
    else:
        tasks._point(client, row["hash"], where)


def _same_tree(before: Path, after: Path) -> bool:
    """Check retained bytes as well as names; the trash can be accessed outside the app."""
    from torrentlinker.file_tasks import digest

    first, second = inventory(before), inventory(after)
    if first.keys() != second.keys():
        return False
    for name, info in first.items():
        other = second[name]
        if stat.S_ISDIR(info[0]) and stat.S_ISDIR(other[0]):
            continue
        if not (stat.S_ISREG(info[0]) and stat.S_ISREG(other[0]) and info[3] == other[3]):
            return False
        if info[1:3] != other[1:3] and digest(before / name) != digest(after / name):
            return False
    return True


class RestoredForwardState(StorageError):
    """Undo failed after restoring and verifying the forward state."""


def _stable_identity(path):
    # Moving an inode changes ctime. All other inventory fields must survive compensation.
    return {name: info[:4] + info[5:] for name, info in inventory(path).items()}


def reverse_registered(tasks, receipt, actor, allowed):
    """Retain the verified forward layout until every restored client passes its recheck."""
    files = receipt["files"]
    paths = {Path(f["source"]): Path(f["final"]) for f in files}
    rows = receipt["clients"]
    owners = {(r["client_id"], r["hash"].lower()) for r in rows}
    retained = {}
    identities = {}
    clients = []
    layouts = []
    tasks.refresh(sorted({cid for cid, _ in owners}))
    for f in files:
        source, final = Path(f["source"]), Path(f["final"])
        for path in (source, final):
            tasks._guard(path, allowed)
            if any((i["client_id"], i["hash"].lower()) not in owners for _, i in tasks.seeds(path)):
                raise StorageError("Another torrent uses a recorded path.")
        if not final.exists() or fingerprint(final) != f["identity"]:
            raise StorageError("The files changed since the recorded move.")
        identities[final] = _stable_identity(final)
        if f.get("trash_id"):
            stored = tasks.storage.retained_original(f["trash_id"], source)
            if stored is not None:
                if not _same_tree(stored, final):
                    raise StorageError(
                        "The retained original differs from the verified destination."
                    )
                retained[source] = stored
        if source != final and os.path.lexists(source) and retained.get(source) != source:
            raise StorageError(f"The original name is occupied: {source}")
    for row in rows:
        client = tasks.client_of(row["client_id"])
        if client is None:
            raise StorageError("A recorded Torrent Client is unavailable.")
        _check_registration(client, row)
        if row.get("layout"):
            layout = Path(row["layout"])
            if any(
                (i["client_id"], i["hash"].lower()) not in owners for _, i in tasks.seeds(layout)
            ):
                raise StorageError("Another torrent uses the Link Folder.")
            layouts.append((layout, _check_layout(tasks, row, client, paths)))
        clients.append((row, client))

    native = any(row.get("mode") in {"move", "rename"} for row in rows)
    paused, transferred, changed = [], [], []
    try:
        for row, client in clients:
            client.pause(row["hash"])
            paused.append((row, client))
        for f in files:
            source, final = Path(f["source"]), Path(f["final"])
            if source == final:
                continue
            source.parent.mkdir(parents=True, exist_ok=True)
            if not native:
                if source in retained:
                    tasks.storage.restore(f["trash_id"], actor)
                elif f.get("trash_id"):
                    # The forward copy may have outlived trash retention. Rebuild from the
                    # verified destination; keep it until every client confirms the original.
                    tasks._copy(final, source, {}, lambda: False)
                else:
                    rename_new(final, source)
                transferred.append((source, final, bool(f.get("trash_id"))))
        for row, client in clients:
            changed.append((row, client))
            _restore_client(tasks, client, row, paths, True)
        for row, client in clients:
            verify_at(client, row["hash"], Path(row["save_path"]), verify_files=True)
            _check_registration(client, row, original=True)
        for f in files:
            source, final = Path(f["source"]), Path(f["final"])
            if not source.exists() or (
                source != final and not f.get("trash_id") and final.exists()
            ):
                raise StorageError(f"Undo could not verify the restored path {source}.")
        for row, client in clients:
            client.start(row["hash"])
    except Exception as error:
        # Restore the forward layout first, then confirm the registrations before restarting.
        try:
            for row, client in paused:
                client.pause(row["hash"])
            for source, final, copied in reversed(transferred):
                if not copied:
                    rename_new(source, final)
            for row, client in changed:
                try:
                    _check_registration(client, row)
                except StorageError:
                    _check_registration(client, row, original=True)
                    _restore_client(tasks, client, row, paths, False)
            for row, client in paused:
                _check_registration(client, row)
                verify_at(
                    client,
                    row["hash"],
                    Path(row.get("layout") or row["current"]),
                    verify_files=True,
                )
                client.start(row["hash"])
            for source, _, copied in transferred:
                if copied:
                    replacement = tasks.storage.trash(source, actor, "Undo rolled back")
                    entry = next(f for f in files if Path(f["source"]) == source)
                    entry["trash_id"] = replacement["id"]
            for f in files:
                final = Path(f["final"])
                if _stable_identity(final) != identities[final]:
                    raise StorageError(f"Forward file identity changed at {final}.")
                f["identity"] = fingerprint(final)
        except Exception as rollback:
            raise StorageError(f"{error}. Recovery needs attention: {rollback}") from error
        raise RestoredForwardState(str(error)) from error
    # Restored registrations now own the original paths. Keep anything that changed
    # during verification, even when a third party wrote into a transaction directory.
    for _, final, copied in transferred:
        if copied:
            try:
                if _stable_identity(final) != identities[final]:
                    raise StorageError(f"Changed since undo started: {final}")
                tasks.storage.trash(final, actor, "Déplacement annulé")
            except (OSError, StorageError) as error:
                logger.warning("Undo kept the destination copy: %s", error)
    for layout, (expected, directories) in layouts:
        try:
            for path, value in expected.items():
                if (
                    path.parent.resolve() == path.parent
                    and path.is_symlink()
                    and os.readlink(path) == value
                ):
                    path.unlink()
            for directory in sorted(directories, reverse=True):
                if directory.resolve() == directory:
                    directory.rmdir()
            layout.rmdir()
        except OSError as error:
            logger.warning("Undo kept the remaining Link Folder entries: %s", error)
    try:
        tasks.refresh(sorted({cid for cid, _ in owners}))
        for source, final in paths.items():
            if source != final:
                tasks.followed(final, source)
    except Exception:
        logger.exception("Could not refresh the index after undo")
