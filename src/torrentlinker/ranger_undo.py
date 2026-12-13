"""Journal the individual moves and renames of an Organisation task in execution order."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import stat
import uuid
from pathlib import Path

from torrentlinker.file_storage import StorageError, fingerprint, inventory


def _state(path):
    return fingerprint(path) if os.path.lexists(path) else None


def _layout(path):
    # A verified reverse move can recreate directories and change inodes and change times.
    entries = []
    for name, identity in inventory(path).items():
        if stat.S_ISDIR(identity[0]):
            signature = (stat.S_IFDIR,)
        else:
            # Renaming changes ctime. Preserve device, inode, type, size and mtime.
            signature = (*identity[:4], identity[-1])
        entries.append((str(name), signature))
    return hashlib.sha256(json.dumps(entries).encode()).hexdigest()


def _registration(tasks, client_id, key):
    client = tasks.client_of(client_id)
    torrent = client.torrent(key, with_files=True) if client else None
    if not torrent or not torrent.files:
        raise StorageError("The client cannot confirm the recorded files.")
    return [str(torrent.save_path), dict(torrent.files)]


class RangerSteps:
    def __init__(self, tasks, item, resumed):
        self.tasks = tasks
        meta = item["meta"]
        self.key = f"steps:{meta['job']}:{meta['seq']}" if "job" in meta and "seq" in meta else ""
        saved = tasks.storage.ranger_checkpoint(self.key) if self.key and resumed else {}
        self.steps = saved.get("steps", [])
        self.created = set(saved.get("created", []))
        self.complete = not resumed or (
            bool(saved.get("complete"))
            and not saved.get("pending")
            and all(_state(Path(p)) == state for p, state in saved["paths"].items())
        )
        self.leftover = saved.get("leftover")

    def save(self, pending=False):
        if not self.key:
            return
        paths = {p for step in self.steps for p in (step["from"], step["final"])}
        self.tasks.storage.ranger_checkpoint(
            self.key,
            {
                "steps": self.steps,
                "created": sorted(self.created),
                "leftover": self.leftover,
                "complete": self.complete,
                "pending": pending,
                "paths": {p: _state(Path(p)) for p in paths} if not pending else {},
            },
        )

    def run(self, task, part, cancelled, allowed):
        destination = Path(part["to"])
        if task["kind"] == "rename":
            folder = destination.parent
            while not os.path.lexists(folder):
                self.created.add(str(folder))
                folder = folder.parent
        self.save(pending=True)
        self.tasks._item(task, part, cancelled, allowed)
        action = part.get("undo")
        if not part.get("verified") or not action:
            self.complete = False
            self.save()
            return
        final = Path(part["final"])
        self.steps.append(
            {"from": part["from"], "final": str(final), "undo": action, "layout": _layout(final)}
        )

        self.save()

    def receipt(self):
        if not self.complete or not self.steps:
            return None
        paths = {p for step in self.steps for p in (step["from"], step["final"])}
        if self.leftover:
            paths.add(self.leftover["from"])
        clients = {}
        stored = {}
        for step in self.steps:
            action = step["undo"]
            if client := action.get("client"):
                key = (client["id"], client["hash"])
                clients[key] = None
            if identifier := action.get("restore"):
                stored[identifier] = self.tasks.storage.trash_identity(identifier)
        if self.leftover:
            key = self.leftover["id"]
            stored[key] = self.tasks.storage.trash_identity(key)
        return {
            "ranger_steps": {
                "id": uuid.uuid4().hex,
                "steps": self.steps,
                "paths": {p: _state(Path(p)) for p in paths},
                "created": sorted(self.created, key=lambda p: len(Path(p).parts), reverse=True),
                "clients": [[*key, _registration(self.tasks, *key)] for key in clients],
                "trash": stored,
                "leftover": self.leftover,
            }
        }


def reverse(tasks, receipt, actor, allowed):
    key = f"reverse:{receipt['id']}"
    progress = tasks.storage.ranger_checkpoint(key) or {
        "remaining": len(receipt["steps"]),
        "paths": receipt["paths"],
        "clients": receipt["clients"],
        "trash": receipt["trash"],
        "leftover": receipt.get("leftover"),
    }
    owners = {(client, key) for client, key, _ in progress["clients"]}
    for name, expected in progress["paths"].items():
        path = tasks._guard(Path(name), allowed)
        if _state(path) != expected:
            raise StorageError(f"{path} changed since the organisation task.")
        if any((info["client_id"], info["hash"]) not in owners for _, info in tasks.seeds(path)):
            raise StorageError(f"Another torrent now uses {path}.")
    for client, torrent_hash, expected in progress["clients"]:
        if _registration(tasks, client, torrent_hash) != expected:
            raise StorageError("A torrent changed since the organisation task.")
    for identifier, expected in progress["trash"].items():
        if tasks.storage.trash_identity(identifier) != expected:
            raise StorageError("An original file changed in the trash.")

    def checkpoint():
        progress["paths"] = {p: _state(Path(p)) for p in progress["paths"]}
        progress["clients"] = [[c, h, _registration(tasks, c, h)] for c, h in owners]
        tasks.storage.ranger_checkpoint(key, progress)

    if leftover := progress["leftover"]:
        tasks.storage.restore(leftover["id"], actor)
        del progress["trash"][leftover["id"]]
        progress["leftover"] = None
        checkpoint()
    for step in reversed(receipt["steps"][: progress["remaining"]]):
        current = Path(step["final"])
        original = Path(step["from"])
        tasks._guard(original, allowed)
        tasks._guard(current, allowed)
        if os.path.lexists(original) or not current.exists() or _layout(current) != step["layout"]:
            raise StorageError(f"The recorded move from {original} cannot be reversed safely.")
        original.parent.mkdir(parents=True, exist_ok=True)
        # The final identities were verified before reversal. Later forward steps may
        # have renamed this very file or moved its parent, changing its old fingerprint.
        action = dict(step["undo"])
        if "identity" in action:
            action["identity"] = fingerprint(current)
        if "client" in action:
            action["client"] = {**action["client"], "identity": fingerprint(current)}
        tasks._reverse_item({**step, "undo": action}, actor, allowed)
        if "client" in action:
            tasks.refresh([action["client"]["id"]])
        if identifier := action.get("restore"):
            del progress["trash"][identifier]
        progress["remaining"] -= 1
        checkpoint()
    for folder in receipt["created"]:
        with contextlib.suppress(OSError):
            tasks._guard(Path(folder), allowed).rmdir()
