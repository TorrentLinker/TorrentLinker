"""Undo a Ranger move shared by a native client and Link Folder registrations."""

import logging
import os
from pathlib import Path

from torrentlinker.file_storage import StorageError
from torrentlinker.reseed_links import plain_path, relative_path

logger = logging.getLogger(__name__)


def _check_links(tx, desc, cleanup):
    from torrentlinker.ranger_links import directory_id

    layout = Path(desc["layout"])
    configured = Path(desc["link_root"])
    plain_path(configured)
    if layout.parent != configured or not (tx.allowed or tx.tasks.allowed)(layout):
        raise StorageError(f"Cannot access the recorded Link Folder at {layout}.")
    owners = {
        (d["client_id"], d["hash"]) for d in tx.state["clients"] if d["layout"] == str(layout)
    }
    if any((d["client_id"], d["hash"]) not in owners for _, d in tx.tasks.seeds(layout)):
        raise StorageError(f"Another torrent now uses the Link Folder at {layout}.")
    if cleanup and not os.path.lexists(layout):
        return
    if directory_id(layout) != desc["layout_identity"]:
        raise StorageError(f"The Link Folder was replaced at {layout}.")
    files = {relative_path(name) for name in desc["files"]}
    dirs = {parent for file in files for parent in file.parents}
    client, _ = tx.clients[desc["client_id"], desc["hash"]]
    translate = getattr(client, "client_path", str)
    finals = {Path(row["source"]): row["final"] for row in tx.state["files"]}
    seen = set()
    for entry in layout.rglob("*"):
        rel = entry.relative_to(layout)
        if not (tx.allowed or tx.tasks.allowed)(entry):
            raise StorageError(f"You may not touch {entry}.")
        if rel in dirs and not entry.is_symlink() and entry.is_dir():
            continue
        if rel not in files or not entry.is_symlink():
            raise StorageError(f"Unexpected entry in the Link Folder at {entry}.")
        expected = translate(finals[Path(desc["save_path"]) / rel])
        if os.readlink(entry) != expected:
            raise StorageError(f"The registered link was changed at {entry}.")
        seen.add(rel)
    if not cleanup and seen != files:
        raise StorageError(f"Files are missing from the Link Folder at {layout}.")


def _check_paths(tx):
    descs = [tx.state["native"], *tx.state["clients"]]
    owners = {(d["client_id"], d["hash"]) for d in descs}
    paths = {tx.top, tx.landed}
    native = tx.state["native"]
    registered = {Path(native["save_path"]) / relative_path(name) for name in native["files"]}
    if registered != {Path(row["source"]) for row in tx.state["files"]}:
        raise StorageError("The recorded files no longer match the native torrent.")
    for row in tx.state["files"]:
        source, final = Path(row["source"]), Path(row["final"])
        if not (
            (source.is_relative_to(tx.top) or source.parent == tx.top.parent)
            and final.is_relative_to(tx.dest)
        ):
            raise StorageError("The recorded move no longer fits the selected release.")
        paths.update((source, final))
    for path in paths:
        tx.tasks._guard(path, tx.allowed)
        if any((d["client_id"], d["hash"]) not in owners for _, d in tx.tasks.seeds(path)):
            raise StorageError(f"Another torrent now owns files at {path}.")


def _pause_followers(tx):
    for desc in tx.state["clients"]:
        client, _ = tx.clients[desc["client_id"], desc["hash"]]
        client.pause(desc["hash"])


def _resume_layout(tx):
    _pause_followers(tx)
    tx.native.apply()
    tx.native.verify_final()
    for desc in tx.state["clients"]:
        tx.layout(desc)
        tx.point(desc, "layout")
    for row in tx.state["files"]:
        row.pop("restored_identity", None)
    tx.state.pop("mixed_undo", None)
    tx.save()


def _verify_restored(tx):
    from torrentlinker.ranger_links import file_id

    if not tx.native.matches(tx.native.registered(), 0):
        raise StorageError("The native torrent no longer has its restored registration.")
    for row in tx.state["files"]:
        # A cross-device inverse may legitimately create a new inode. Capture the
        # restored identities immediately, then require them on any cleanup retry.
        identity = file_id(Path(row["source"]))
        if row.get("restored_identity", identity) != identity:
            raise StorageError(f"The restored original changed: {row['source']}")
        row["restored_identity"] = identity
    tx.native.verify_bytes(0, tx.native.files)
    tx.native.verified(0)
    tx.save()


def undo_mixed(tasks, item, actor, allowed=None):
    from torrentlinker.ranger_links import RangerLinks

    receipt = item["undo"]["ranger_mixed"]
    plan = {
        "link_transaction": receipt["transaction"],
        "dest": receipt["dest"],
        "new_top": receipt["new_top"],
    }
    tx = RangerLinks(
        tasks, {"actor": actor}, {"from": receipt["top"]}, plan, lambda: False, allowed
    )
    if (
        tx.state.get("phase") != "verified"
        or not tx.state.get("native")
        or not tx.state.get("clients")
    ):
        raise StorageError("The recorded native and linked registrations are unavailable.")
    if Path(item["from"]) != tx.top or Path(item["final"]) != tx.landed:
        raise StorageError("The recorded move and its journal entry disagree.")
    phase = tx.state.get("mixed_undo")
    _check_paths(tx)
    if phase == "done":
        return str(tx.top)
    tx.connect()
    followers = tx.state["clients"]
    for desc in followers:
        _check_links(
            tx,
            desc,
            phase == "cleanup"
            or (desc.get("from_empty_layout") and phase in {"reverting", "compensating"}),
        )
        if phase in {None, "cleanup"}:
            key = "save_path" if phase == "cleanup" else "layout"
            client, _ = tx.clients[desc["client_id"], desc["hash"]]
            job = client.torrent(desc["hash"], with_files=True)
            if job is None or str(job.save_path) != desc[key] or job.files != desc["files"]:
                raise StorageError("The linked client moved since the Ranger operation.")
    if phase == "compensating":
        _resume_layout(tx)
        raise StorageError("The previous undo failed. Seeding from the library was restored.")
    if phase is None:
        tx.native.preflight_revert()
        tx.validate_finals()
        tx.native.verify_final()
        for desc in followers:
            tx.verify_follower(desc, "layout")
        tx.state["mixed_undo"] = "reverting"
        tx.save()
    if phase != "cleanup":
        try:
            _pause_followers(tx)
            if tx.state["native"].get("attempted"):
                tx.native.revert()
            _verify_restored(tx)
            for desc in followers:
                tx.point(desc, "save_path")
        except Exception as error:
            tx.state["mixed_undo"] = "compensating"
            tx.save()
            try:
                _resume_layout(tx)
            except Exception as recovery:
                raise StorageError(
                    f"Undo failed: {error}. Recovery needs attention: {recovery}"
                ) from error
            raise StorageError(
                f"Undo failed: {error}. The library registration was restored."
            ) from error
        tx.state["mixed_undo"] = "cleanup"
        tx.save()
    else:
        _verify_restored(tx)
        for desc in followers:
            tx.verify_follower(desc, "save_path")
    for desc in followers:
        _check_links(tx, desc, True)
    tx.clean_layouts()
    tx.state["mixed_undo"] = "done"
    tx.save()
    for row in tx.state["files"]:
        if row["final"] != row["source"]:
            try:
                tasks.followed(Path(row["final"]), Path(row["source"]))
            except Exception:
                logger.warning("Could not follow restored file %s", row["source"], exc_info=True)
    tasks.refresh(sorted({d["client_id"] for d in [tx.state["native"], *followers]}))
    return str(tx.top)
