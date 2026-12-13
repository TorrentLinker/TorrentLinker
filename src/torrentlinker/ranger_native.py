"""Restartable client-owned moves and renames for Ranger's single native primary."""

from __future__ import annotations

import os
import time
from dataclasses import replace
from pathlib import Path

from torrentlinker.file_storage import StorageError
from torrentlinker.file_tasks import digest
from torrentlinker.ranger_links import file_id
from torrentlinker.reseed_links import relative_path
from torrentlinker.storage_moves import (
    _busy,
    _check_result,
    metadata,
    move_torrent,
    rename_in_torrent,
)
from torrentlinker.torrent_meta import read_torrent
from torrentlinker.transfer_storage import verify


class NativePrimary:
    """The cursor counts confirmed client operations; pending brackets a single uncertain RPC."""

    def __init__(self, tx):
        self.tx = tx
        self.desc = tx.state["native"]
        self.original = Path(self.desc["save_path"])
        self.dest = Path(tx.dest)
        self.files = self.desc["files"]
        self.key = self.desc["hash"]
        self.client = tx.tasks.client_of(self.desc["client_id"])
        if self.client is None:
            raise StorageError("The native Torrent Client is unavailable.")
        rows = {Path(row["source"]): row for row in tx.state["files"]}
        if {self.original / relative_path(n) for n in self.files} != rows.keys():
            raise StorageError(
                "Ranger requires one complete native torrent over the selected files."
            )
        self.rows = {n: rows[self.original / relative_path(n)] for n in self.files}
        self.names = {
            n: relative_path(Path(r["final"]).relative_to(self.dest).as_posix()).as_posix()
            for n, r in self.rows.items()
        }
        if len(set(self.names.values())) != len(self.names):
            raise StorageError("Two native torrent files have the same destination.")
        # Neither a permutation nor a file-to-parent conversion can be made one file at a time.
        occupied = {relative_path(n) for n in set(self.names.values()) | self.files.keys()}
        for name, target in self.names.items():
            if (name != target and target in self.files) or any(
                p in occupied for p in relative_path(target).parents
            ):
                raise StorageError("The native renames overlap another registered path.")
        self.steps = [None] if self.original != self.dest else []
        self.steps.extend(n for n in self.files if n != self.names[n])

    def layout(self, cursor):
        root = self.dest if self.original == self.dest or cursor > 0 else self.original
        renamed = set(self.steps[:cursor])
        return root, {n: self.names[n] if n in renamed else n for n in self.files}

    def registered(self):
        torrent = self.client.torrent(self.key, with_files=True)
        if torrent is None or torrent.hash.lower() != self.key.lower() or _busy(torrent):
            raise StorageError("The native torrent is missing or busy; retry once it is idle.")
        return torrent

    def matches(self, torrent, cursor):
        root, names = self.layout(cursor)
        return torrent.save_path == root and torrent.files == {
            path: self.files[n] for n, path in names.items()
        }

    def guard(self, path):
        self.tx.tasks._guard(path, self.tx.allowed)

    @staticmethod
    def stamp(path):
        # A changed inode or ctime requires a fresh digest even when size and mtime match.
        return [*file_id(path), path.stat().st_ctime_ns]

    def verify_bytes(self, cursor, keys):
        root, names = self.layout(cursor)
        stamps = self.desc.setdefault("verified_identity", {})
        for key in keys:
            path = root / names[key]
            self.guard(path)
            identity = self.stamp(path)
            if identity == stamps.get(key):
                continue
            if (
                identity[2] != self.files[key]
                or digest(path) != self.desc["hashes"][key]
                or self.stamp(path) != identity
            ):
                raise StorageError(f"The native file changed: {path}")
            stamps[key] = identity

    def check_move_tree(self, root, names, expected):
        # Client set-location implementations may move whole top-level directories.
        for top in {root / relative_path(n).parts[0] for n in names}:
            self.guard(top)
            if top.is_dir():
                for path in top.rglob("*"):
                    if path.is_symlink() or (not path.is_dir() and path not in expected):
                        raise StorageError(
                            f"Unregistered content in the native torrent folder: {path}"
                        )

    def check_destinations(self, start, end):
        live_root, live_names = self.layout(start)
        live_files = {live_root / name for name in live_names.values()}
        direction = 1 if end >= start else -1
        for cursor in range(start, end, direction):
            following = cursor + direction
            key = self.steps[min(cursor, following)]
            root, before = self.layout(cursor)
            newroot, after = self.layout(following)
            keys = self.files if key is None else [key]
            for n in keys:
                path = newroot / after[n]
                self.guard(path)
                if os.path.lexists(path):
                    raise StorageError(f"Native destination already exists: {path}")
                for parent in path.parents:
                    if parent.exists() and not parent.is_dir():
                        raise StorageError(f"Cannot create a native directory at {parent}.")
            if key is None:
                # An existing directory may hold foreign files that the client's move would merge.
                for top in {newroot / relative_path(n).parts[0] for n in after.values()}:
                    if top.is_dir() and any(
                        p.is_symlink() or not p.is_dir() for p in top.rglob("*")
                    ):
                        raise StorageError(f"Native move would overlay an occupied folder: {top}")
                # Even before reverse renames, catch unrelated files in a directory the
                # later client move will pick up. The currently owned names are allowed.
                self.check_move_tree(root, before.values(), live_files)

    def validate_initial(self):
        torrent = self.registered()
        if (
            not self.matches(torrent, 0)
            or torrent.progress != 1
            or torrent.state.lower() in {"error", "missingfiles"}
        ):
            raise StorageError("The native torrent's original registration changed.")
        self.check_destinations(0, len(self.steps))
        if "hashes" in self.desc:
            self.verify_bytes(0, self.files)
            return
        hashes, stamps = {}, {}
        for key, row in self.rows.items():
            path = Path(row["source"])
            self.guard(path)
            stamp = self.stamp(path)
            if stamp[:-1] != row["original"] or stamp[2] != self.files[key]:
                raise StorageError(f"The original native file changed: {path}")
            hashes[key] = digest(path, self.tx.cancelled)
            if self.stamp(path) != stamp:
                raise StorageError(f"The source changed while hashing: {path}")
            stamps[key] = stamp
        self.desc.update(cursor=0, hashes=hashes, verified_identity=stamps)
        self.tx.save()

    def reconcile(self):
        torrent = self.registered()
        cursor = self.desc["cursor"]
        pending = self.desc.get("pending")
        if pending:
            before, after = pending
            for candidate in (after, before):
                if self.matches(torrent, candidate):
                    self.check_transition(candidate, before if candidate == after else after)
                    cursor = candidate
                    self.desc.update(cursor=cursor, pending=None)
                    self.tx.save()
                    break
            else:
                raise StorageError("The native registration differs from both recorded layouts.")
        elif not self.matches(torrent, cursor):
            raise StorageError("The native registration changed outside the Ranger transaction.")
        return cursor

    def check_transition(self, at, other):
        root, names = self.layout(at)
        other_root, other_names = self.layout(other)
        step = self.steps[min(at, other)]
        keys = self.files if step is None else [step]
        for key in keys:
            src = other_root / other_names[key]
            if src != root / names[key] and os.path.lexists(src):
                raise StorageError(f"Both sides of a native operation may exist; inspect {src}.")
        self.verify_bytes(at, keys)

    def run_step(self, before, after):
        root, names = self.layout(before)
        dest, next_names = self.layout(after)
        key = self.steps[min(before, after)]
        self.check_destinations(before, after)
        self.verify_bytes(before, self.files if key is None else [key])
        if not self.matches(self.registered(), before):
            raise StorageError("The native file map changed before the move.")
        self.desc.update(pending=[before, after], attempted=True)
        self.tx.save()
        if key is None:
            move_torrent(self.client, self.key, dest)
        else:
            rename_in_torrent(self.client, self.key, names[key], next_names[key])
        # A native rename can update its API file map before applying the name on disk.
        changed = self.files if key is None else [key]
        deadline = time.monotonic() + 60
        while any(
            os.path.lexists(root / names[n]) or not (dest / next_names[n]).exists() for n in changed
        ):
            if time.monotonic() >= deadline:
                raise StorageError("The client did not finish moving its files on disk.")
            time.sleep(0.2)
        if self.reconcile() != after:
            raise StorageError("The client did not confirm the native move.")

    def verified(self, cursor):
        if not self.matches(self.registered(), cursor):
            raise StorageError("The client does not own the expected native layout.")
        result = _check_result(self.client, self.key, 600)
        if result == "timed_out":
            raise StorageError("The native torrent's recheck did not finish.")
        root, names = self.layout(cursor)
        if result == "unobserved":
            # A tiny torrent can finish checking between polls. Prove its renamed files
            # against the original torrent's piece stream, in metainfo order.
            data = metadata(self.client, self.key)
            if not data:
                raise StorageError(
                    "Need the original torrent to verify an unobserved native check."
                )
            meta = read_torrent(data)
            if meta.infohash.lower() != self.key.lower() or meta.files != self.files:
                raise StorageError("Cannot verify the native files from the original torrent.")
            verify(root, replace(meta, files={names[k]: v for k, v in meta.files.items()}))
        self.verify_bytes(cursor, self.files)
        torrent = self.registered()
        if (
            not self.matches(torrent, cursor)
            or torrent.progress != 1
            or torrent.state.lower() in {"error", "missingfiles"}
        ):
            raise StorageError("The native torrent did not verify at the expected location.")

    def apply(self):
        if "hashes" not in self.desc:
            self.validate_initial()
        cursor = self.reconcile()
        self.check_destinations(cursor, len(self.steps))
        for i in range(cursor, len(self.steps)):
            self.tx.check_cancel()
            self.run_step(i, i + 1)
        self.verify_final()
        self.client.start(self.key)
        for row in self.rows.values():
            row["published"] = file_id(Path(row["final"]))
        self.tx.save()

    def verify_final(self):
        if self.reconcile() != len(self.steps):
            raise StorageError("The native Ranger move did not finish.")
        self.verified(len(self.steps))

    def preflight_revert(self):
        if not self.desc.get("attempted"):
            return
        cursor = self.reconcile()
        self.verify_bytes(cursor, self.files)
        self.check_destinations(cursor, 0)

    def revert(self):
        if not self.desc.get("attempted"):
            return
        self.preflight_revert()
        for i in range(self.desc["cursor"], 0, -1):
            self.run_step(i, i - 1)
        self.verified(0)
        self.client.start(self.key)
        self.desc["attempted"] = False
        self.tx.save()
