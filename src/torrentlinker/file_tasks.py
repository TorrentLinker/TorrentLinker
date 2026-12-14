"""Explorateur's operations on files no torrent uses, run as Tâches (ADR-0029, #207).

Move, copy, rename, new folder and trash, each journaled before it starts (`FileStorage`). A move
on one disk is an instant rename; across disks it is a copy that is verified (size and hash)
before the source goes to its disk's Corbeille. A name already taken is a conflict: Ignorer,
Remplacer (the old file goes to the Corbeille) or Renommer, and two identical files offer
Garder un seul. Nothing fails silently: each item ends verified, failed with a reason, or
cancelled. A finished move or rename can be undone.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import shutil
import stat
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from torrentlinker import file_move_undo, ranger_undo
from torrentlinker.file_storage import FileStorage, StorageError, fingerprint, inventory, rename_new

logger = logging.getLogger(__name__)
CHUNK = 1024 * 1024
RENAME_WITHIN = 60.0  # seconds a client takes to rename a file on disk after it answered
CONFLICTS = ("skip", "replace", "rename", "keep-one")


def listing(storage: FileStorage, path: Path) -> list[dict[str, Any]]:
    """The entries of a folder under the storage roots, folders first."""
    storage.under_roots(path)
    rows = []
    with os.scandir(path) as entries:
        for entry in entries:
            if entry.name == ".corbeille":
                continue
            info = entry.stat(follow_symlinks=False)
            rows.append(
                {"name": entry.name, "dir": entry.is_dir(follow_symlinks=False),
                 "size": info.st_size, "modified": info.st_mtime, "link": entry.is_symlink()}
            )  # fmt: skip
    return sorted(rows, key=lambda r: (not r["dir"], r["name"].casefold()))


def same_device(a: Path, b: Path) -> bool:
    return a.stat().st_dev == b.stat().st_dev


def digest(path: Path, cancelled: Callable[[], bool] = lambda: False) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(CHUNK):
            if cancelled():
                raise InterruptedError("cancelled")
            h.update(chunk)
    return h.hexdigest()


def free_name(folder: Path, name: str) -> Path:
    stem, dot, suffix = name.rpartition(".") if "." in name[1:] else (name, "", "")
    n = 2
    while (candidate := folder / f"{stem} ({n}){dot}{suffix}").exists():
        n += 1
    return candidate


def _identical(a: Path, b: Path) -> bool:
    if a.is_dir() or b.is_dir() or a.stat().st_size != b.stat().st_size:
        return False
    return digest(a) == digest(b)


def _empty(folder: Path) -> bool:
    """A folder holding no file at all, however deep (folders only)."""
    return not any(p.is_file() or p.is_symlink() for p in folder.rglob("*"))


class _Mirror(dict):  # type: ignore[type-arg]
    """A step of an item: its progress and time left show on the item itself."""

    def __init__(self, parent: dict[str, Any], values: dict[str, Any]) -> None:
        super().__init__(values)
        self.parent = parent

    def __setitem__(self, key: str, value: Any) -> None:
        super().__setitem__(key, value)
        if key in {"progress", "eta"}:
            self.parent[key] = value


class Tasks:
    def __init__(
        self,
        storage: FileStorage,
        seeds: Callable[[Path], list[tuple[Path, dict[str, Any]]]] = lambda _: [],
        allowed: Callable[[Path], bool] = lambda _: True,
        threaded: bool = True,
        followed: Callable[[Path, Path], Any] = lambda old, new: None,
        client_of: Callable[[str], Any] = lambda _: None,
        link_root_of: Callable[[str], str] = lambda _: "",
        planner: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        refresh: Callable[[list[str]], None] = lambda client_ids: None,
    ) -> None:
        """`seeds(path)` gives the torrents whose files overlap a path, with the content each
        puts on disk; `client_of(id)` is that torrent's client (ADR-0029: a seeded file moves
        and renames through its client); `allowed(path)` is the actor's right to touch it.
        `planner(item)` says what ranging one item does (renames, then the move), worked out when
        the item runs; `refresh(client ids)` reads those clients' torrents again."""
        self.storage, self.seeds, self.allowed, self.threaded = storage, seeds, allowed, threaded
        self.client_of = client_of
        self.link_root_of = link_root_of  # a client id -> its Link Folder ("" when none)
        self.planner, self.refresh = planner, refresh
        self.followed = followed  # settings and grants keyed by a path follow a moved folder
        self.shutdown_requested: Callable[[], bool] = lambda: False
        # What a task or item needs on: "files", "ranger" or "disks" (a rebalancing move).
        self.enabled: Callable[[str], bool] = lambda feature: True
        self._workers: set[threading.Thread] = set()
        self.tasks: dict[str, dict[str, Any]] = {}
        self._cancel: dict[str, threading.Event] = {}
        self._allowed: dict[str, Callable[[Path], bool]] = {}
        self._hooks: dict[str, tuple[Any, Any]] = {}
        self._lock = threading.RLock()

    # -- Submitting ---------------------------------------------------------------------

    def submit(
        self,
        kind: str,
        items: list[dict[str, str]],
        actor: str,
        conflict: str = "skip",
        apply_all: bool = True,
        allowed: Callable[[Path], bool] | None = None,
        label: str = "",
        on_item: Callable[[dict[str, Any], dict[str, Any]], None] | None = None,
        on_done: Callable[[dict[str, Any]], None] | None = None,
        override: bool = False,
    ) -> dict[str, Any]:
        """`items`: `{"from": path, "to": path}` (the destination folder for move and copy, the
        new full path for rename); trash and mkdir take `from` only. "ranger" takes the item's
        path and the destination library (empty: the planner picks), and any other key a
        planner needs, kept in the item's `meta`. `on_item(task, item)` is called as each item
        ends and `on_done(task)` when the task does."""
        if any(
            not i.get("from") or (kind in {"move", "rename", "copy"} and not i.get("to"))
            for i in items
        ):
            raise StorageError("Every item needs its source and destination paths.")
        if kind not in {"move", "copy", "rename", "mkdir", "trash", "ranger"}:
            raise StorageError("Unknown operation.")
        if conflict not in CONFLICTS:
            raise StorageError("Unknown conflict choice.")
        if kind != "ranger":  # Ranger's queue checks its own items (#241)
            for i in items:
                # A folder another app manages is left alone unless the Owner overrides
                # this one action; copying out of it changes nothing there.
                paths = (i.get("to", ""),) if kind == "copy" else (i["from"], i.get("to", ""))
                self.storage.refuse_owned(*paths, override=override)
        identifier = uuid.uuid4().hex[:12]
        task = {
            "id": identifier, "kind": kind, "actor": actor, "state": "queued",
            "created": time.time(), "conflict": conflict, "apply_all": apply_all, "label": label,
            "items": [
                {"from": i["from"], "to": i.get("to", ""), "state": "queued", "progress": 0.0,
                 "reason": "", "verified": False, "note": "", "final": "", "undo": None,
                 "meta": {k: v for k, v in i.items() if k not in {"from", "to"}}}
                for i in items
            ],
        }  # fmt: skip
        with self._lock:
            self._allowed[identifier] = allowed or self.allowed
            self.tasks[identifier] = task
            self._cancel[identifier] = threading.Event()
            self._hooks[identifier] = (on_item, on_done)
        if self.threaded:
            worker = threading.Thread(target=self._run_worker, args=(identifier,), daemon=True)
            with self._lock:
                self._workers.add(worker)
                worker.start()
        else:
            self.run(identifier)
        return task

    def _run_worker(self, identifier: str) -> None:
        try:
            self.run(identifier)
        finally:
            with self._lock:
                self._workers.discard(threading.current_thread())

    def wait_for_workers(self) -> None:
        # A batch completion hook may submit the next task before its worker exits.
        while True:
            with self._lock:
                workers = list(self._workers)
            if not workers:
                return
            for worker in workers:
                worker.join()

    def cancel(self, identifier: str) -> None:
        self._cancel[identifier].set()

    def snapshot(self) -> list[dict[str, Any]]:
        with self._lock:
            return sorted(self.tasks.values(), key=lambda t: -t["created"])

    # -- Running ------------------------------------------------------------------------

    def run(self, identifier: str) -> None:
        task, stop = self.tasks[identifier], self._cancel[identifier]
        for item in task["items"]:
            if stop.is_set():
                item.update(state="cancelled", reason="Cancelled before it started.")
                self._hook(identifier, 0, task, item)
                continue
            started = time.monotonic()
            operation = None
            try:
                with self.storage.mutations:
                    # Ranger persists each queued item before submitting its worker. On shutdown
                    # finish the current mutation and leave the rest for RangerQueue.resume().
                    if (
                        task["kind"] == "ranger"
                        and item["meta"].get("job")
                        and self.shutdown_requested()
                    ):
                        return
                    feature = (
                        "ranger"
                        if task["kind"] == "ranger"
                        else "disks"
                        if item["meta"].get("rebalance")
                        else "files"
                    )
                    if not self.enabled(feature):
                        if task["kind"] == "ranger" and item["meta"].get("job"):
                            return
                        raise InterruptedError("File operations are disabled.")
                    if stop.is_set():
                        raise InterruptedError("cancelled")
                    task["state"] = item["state"] = "running"
                    operation = self.storage.begin(
                        task["kind"], task["actor"], {"from": item["from"], "to": item["to"]}, {}
                    )
                    self._item(task, item, stop.is_set, self._allowed.get(identifier, self.allowed))
                    if item["state"] == "running":
                        item.update(state="done", progress=1.0)
                    self.storage.finish_item(operation, item)
                    item["operation"] = operation
            except Exception as error:  # Client and journal failures also settle the item.
                state = "cancelled" if isinstance(error, InterruptedError) else "failed"
                item.update(state=state, reason=str(error) or type(error).__name__)
                if operation:
                    try:
                        self.storage.finish(operation, "failed", item["reason"])
                    except Exception:
                        logger.exception("Could not journal the failed operation %s", operation)
            item["seconds"] = round(time.monotonic() - started, 2)
            self._hook(identifier, 0, task, item)
        states = {i["state"] for i in task["items"]}
        task["state"] = "done" if states <= {"done", "skipped"} else (
            "cancelled" if "cancelled" in states else "failed"
        )  # fmt: skip
        self._hook(identifier, 1, task)

    def _hook(self, identifier: str, which: int, *args: Any) -> None:
        """Tell whoever queued the task how it went; a hook that fails never stops the task."""
        call = self._hooks.get(identifier, (None, None))[which]
        if call is not None:
            try:
                call(*args)
            except Exception:  # noqa: BLE001 - the bookkeeping must not undo a finished item
                logger.warning("A task hook failed.", exc_info=True)

    def _guard(self, path: Path, allowed: Callable[[Path], bool] | None = None) -> Path:
        self.storage.under_roots(path)
        if not (allowed or self.allowed)(path):
            raise StorageError(f"You may not touch {path}.")
        return path

    def _item(self, task: dict[str, Any], item: dict[str, Any], cancelled, allowed) -> None:
        kind, source = task["kind"], Path(item["from"])
        if kind == "ranger":
            return self._ranger(task, item, cancelled, allowed)
        if kind == "mkdir":
            target = self._guard(source, allowed)
            target.mkdir(parents=True, exist_ok=False)
            item.update(final=str(target), verified=target.is_dir(), undo=None)
            return
        self._guard(source, allowed)
        if not os.path.lexists(source):
            raise StorageError(f"{source} does not exist.")
        if kind == "trash":
            self._unseed(source, task["actor"])
            stored = self.storage.trash(source, task["actor"])
            item.update(verified=True, final=stored["from"], undo={"restore": stored["id"]})
            return
        target = Path(item["to"])
        if kind in {"move", "copy"}:
            self._guard(target, allowed)
            if not target.is_dir():
                raise StorageError(f"{target} is not a folder.")
            if item.get("meta", {}).get("rebalance") == "1":
                from torrentlinker.disk_report import usage
                from torrentlinker.rebalance import check_margin

                check_margin(usage(target).usable, [source])
            target = target / source.name
        else:  # rename
            self._guard(target.parent, allowed)
        self._guard(target, allowed)
        if source == target or (source.is_dir() and target.is_relative_to(source)):
            raise StorageError("The destination is the source or inside it.")
        if os.path.lexists(target):
            chosen = self._conflict(task, item, source, target)
            if chosen is None:
                return
            target = chosen
        replacement = item.pop("_replaced", None)
        try:
            self._transfer(kind, source, target, item, cancelled)
        except Exception:
            if replacement and not os.path.lexists(target):
                self.storage.restore(replacement, task["actor"])
            raise

    # -- Ranger: rename to the library's template, then move, in one pass (#223) -------------

    def _ranger(self, task: dict[str, Any], item: dict[str, Any], cancelled, allowed) -> None:
        """Rename an item's files to its library's template inside their own folder, then move
        the result into the library, each step through the client when a torrent seeds it. Any
        failure puts the names back: nothing is left half done."""
        if self.planner is None:
            raise StorageError("Nothing plans the ranging.")
        plan = self.planner({**item["meta"], "from": item["from"], "to": item["to"]})
        if plan.get("skip"):
            item.update(state="skipped", reason=plan["skip"])
            return
        item["meta"]["plan"] = plan
        if plan.get("error"):
            raise StorageError(plan["error"])
        if plan.get("link_transaction"):
            from torrentlinker.ranger_links import RangerLinks

            RangerLinks(self, task, item, plan, cancelled, allowed).run()
            return
        if plan.get("hardlink") and same_device(Path(item["from"]).parent, Path(plan["dest"])):
            from torrentlinker.ranger_hardlinks import link_release

            return link_release(self, item, plan, cancelled, allowed)
        if plan.get("duplicate"):
            return self._duplicate(task, item, plan, cancelled, allowed)
        destination, new_top = Path(plan["dest"]), Path(plan["new_top"])
        landed = destination / new_top.name
        if (
            plan.get("move_first")
            or plan.get("merge")
            or not same_device(Path(item["from"]).parent, destination)
        ):
            return self._ranger_across(task, item, plan, cancelled, allowed)
        journal = ranger_undo.RangerSteps(self, item, plan.get("resumed"))
        steps = [
            r for r in plan["renames"]
            if os.path.lexists(r["from"]) or not os.path.lexists(r["to"])
        ]  # fmt: skip
        if plan.get("resumed") and new_top != landed and os.path.lexists(landed):
            if os.path.lexists(new_top) or os.path.lexists(item["from"]):
                raise StorageError(f"Both the source and {landed} exist after the interruption.")
            if not all(
                os.path.lexists(landed / Path(step["to"]).relative_to(new_top))
                for step in plan["renames"]
            ):
                raise StorageError(f"The saved plan could not be verified at {landed}.")
            item.update(
                verified=True,
                final=str(landed),
                progress=1.0,
                undo=journal.receipt(),
                note="Déjà rangé",
            )
            return
        clients = sorted({info["client_id"] for _, info in self.seeds(Path(item["from"]))})
        done: list[dict[str, str]] = []
        rename = {"kind": "rename", "actor": task["actor"], "conflict": "skip"}
        try:
            for step in steps:
                if cancelled():
                    raise InterruptedError("cancelled")
                part = {"from": step["from"], "to": step["to"], "state": "running", "note": ""}
                journal.run(rename, part, cancelled, allowed)
                if part["state"] == "skipped":
                    raise StorageError(f"« {Path(step['to']).name} » existe déjà.")
                done.append(step)
            if done and clients:
                self.refresh(clients)
            move = {"kind": "move", "actor": task["actor"], "conflict": "skip"}
            if plan.get("merge"):
                # A series already in the library: its new seasons go into its folder.
                for season in sorted(new_top.iterdir()):
                    part = _Mirror(
                        item, {"from": str(season), "to": str(landed), "state": "running"}
                    )
                    journal.run(move, part, cancelled, allowed)
                    if part["state"] == "skipped":
                        raise StorageError(f"« {season.name} » existe déjà dans {landed.name}.")
                with contextlib.suppress(OSError):
                    new_top.rmdir()
            elif new_top.parent == destination:  # ranged inside its own library: no move
                part = _Mirror(item, {"from": str(new_top), "to": str(destination)})
            else:
                part = _Mirror(
                    item, {"from": str(new_top), "to": str(destination), "state": "running"}
                )
                journal.run(move, part, cancelled, allowed)
                if part["state"] == "skipped":
                    raise StorageError(f"« {new_top.name} » existe déjà dans {destination.name}.")
        except BaseException:
            for step in reversed(done):
                back = {"from": step["to"], "to": step["from"], "state": "running", "note": ""}
                try:
                    if clients:
                        self.refresh(clients)
                    self._item(rename, back, cancelled, allowed)
                except Exception:  # noqa: BLE001 - put every other name back too
                    logger.warning("Could not put %s back.", step["from"], exc_info=True)
            raise
        item.update(
            verified=part.get("verified", True),
            final=str(landed),
            progress=1.0,
            undo=journal.receipt(),
            note=part.get("note") or "Rangé",
        )
        if clients:
            self.refresh(clients)

    def _duplicate(self, task, item, plan, cancelled, allowed) -> None:
        """The library holds the same media already: one copy stays. The one a torrent seeds
        is kept, so the seed goes on; otherwise the library's, and the other goes to its
        trash (where it lies when its disk is full)."""
        top, other = Path(item["from"]), Path(plan["duplicate"])
        keep = plan.get("keep")
        if keep == "source":  # a better version than the library's: only it stays
            self._unseed(other, task["actor"])  # its torrent leaves the client, data kept
            self.storage.trash(other, "system", "Remplacée par une meilleure version")
            item["meta"].pop("plan", None)
            return self._ranger(task, item, cancelled, allowed)
        if keep == "library":  # the library's is better: only it stays
            self._unseed(top, task["actor"])  # its torrent leaves the client, data kept
            self.storage.trash(top, "system", "Une meilleure version est dans la bibliothèque")
            item.update(verified=True, final=str(other), progress=1.0, undo=None,
                        note="Moins bonne version : à la corbeille")  # fmt: skip
            return None
        if self.seeds(top) and self.seeds(other):
            raise StorageError(
                f"« {other.name} » est déjà dans la bibliothèque et les deux sont partagés : "
                "rien n'est supprimé."
            )
        if self.seeds(top):
            self.storage.trash(other, "system", "Copie en double : la version partagée la remplace")
            item["meta"].pop("plan", None)
            return self._ranger(task, item, cancelled, allowed)
        self.storage.trash(top, "system", "Déjà dans la bibliothèque")
        item.update(verified=True, final=str(other), progress=1.0, undo=None,
                    note="Déjà dans la bibliothèque : l'original est à la corbeille")  # fmt: skip

    def _ranger_across(self, task, item, plan, cancelled, allowed) -> None:
        """To another disk: move the item as it is named first, then rename it there. Nothing
        is made on the source disk, which may be full; a season or a part joins the folder the
        library already has, file by file."""
        journal = ranger_undo.RangerSteps(self, item, plan.get("resumed"))
        top, destination = Path(item["from"]), Path(plan["dest"])
        base, landed = top.parent, destination / Path(plan["new_top"]).name
        save_root = landed if plan.get("nested_merge") else destination
        moved = save_root / top.name
        owner = plan.get("collection_owner")
        loose = [
            Path(r["from"]) for r in plan["renames"]
            if Path(r["from"]) != top and not Path(r["from"]).is_relative_to(top)
        ]  # fmt: skip
        move = {"kind": "move", "actor": task["actor"], "conflict": "skip"}
        if os.path.lexists(top) and top.parent != destination:  # already in its library
            if (
                not plan.get("resumed")
                and moved != landed
                and moved.is_dir()
                and not moved.is_symlink()
                and _empty(moved)
            ):
                # An attempt that stopped left an empty folder here: nothing to keep in it.
                shutil.rmtree(moved)
            if os.path.lexists(moved) and moved != landed:
                raise StorageError(f"« {top.name} » existe déjà dans {destination.name}.")
            part = _Mirror(item, {"from": str(top), "to": str(save_root), "state": "running"})
            if owner:
                part["collection_owner"] = owner
            journal.run(move, part, cancelled, allowed)
            if part["state"] == "skipped":
                raise StorageError(f"« {top.name} » existe déjà dans {destination.name}.")
        for side in loose:  # the subtitles beside a lone file follow it
            if os.path.lexists(side):
                aside = {"from": str(side), "to": str(destination), "state": "running", "note": ""}
                journal.run(move, aside, cancelled, allowed)
        clients = sorted({info["client_id"] for _, info in self.seeds(moved)})
        if clients:
            self.refresh(clients)
        rename = {"kind": "rename", "actor": task["actor"], "conflict": "skip"}
        done: list[tuple[Path, Path]] = []
        try:
            for step in plan["renames"]:
                old = save_root / Path(step["from"]).relative_to(base)
                new = destination / Path(step["to"]).relative_to(base)
                if cancelled():
                    raise InterruptedError("cancelled")
                if not os.path.lexists(old) and os.path.lexists(new):
                    continue  # renamed before a stop
                renamed = {"from": str(old), "to": str(new), "state": "running", "note": ""}
                if owner:
                    renamed["collection_owner"] = owner
                journal.run(rename, renamed, cancelled, allowed)
                if renamed["state"] == "skipped":
                    raise StorageError(f"« {new.relative_to(destination)} » existe déjà.")
                done.append((old, new))
            if owner:
                client_id, key = owner
                client = self.client_of(client_id)
                current = client.torrent(key, with_files=True) if client else None
                names = {
                    Path(r["from"]).relative_to(base).as_posix(): Path(r["to"])
                    .relative_to(base / landed.name if plan.get("nested_merge") else base)
                    .as_posix()
                    for r in plan["renames"]
                }
                expected = {names.get(n, n): size for n, size in plan["collection_files"].items()}
                if (
                    current is None
                    or current.progress != 1
                    or current.save_path != save_root
                    or current.files != expected
                    or any(
                        not (save_root / n).is_file() or (save_root / n).stat().st_size != size
                        for n, size in expected.items()
                    )
                ):
                    raise StorageError(
                        "The client did not confirm every file in the organised film collection."
                    )
        except BaseException:
            # The item stays in the library under its old names: nothing is lost or half named.
            for old, new in reversed(done):
                back = {"from": str(new), "to": str(old), "state": "running", "note": ""}
                try:
                    if owner:
                        back["collection_owner"] = owner
                    self._item(rename, back, lambda: False, allowed)
                except Exception:  # noqa: BLE001 - put every other name back too
                    logger.warning("Could not put %s back.", old, exc_info=True)
            raise
        if moved != landed and moved.is_dir():
            for folder in sorted((p for p in moved.rglob("*") if p.is_dir()), reverse=True):
                with contextlib.suppress(OSError):
                    folder.rmdir()
            with contextlib.suppress(OSError):
                moved.rmdir()
            # What a release folder keeps once its media left (Thumbs.db, uTorrent's part file)
            # goes to the trash rather than staying in the library as a folder of its own.
            from torrentlinker.ranger import junk

            left = [p for p in moved.rglob("*") if p.is_file()] if moved.is_dir() else []
            if moved.is_dir() and all(junk(p.name) for p in left):
                with contextlib.suppress(StorageError):
                    journal.save(pending=True)
                    journal.leftover = self.storage.trash(
                        moved, "system", "Fichiers sans intérêt laissés par un rangement"
                    )
                    journal.save()
        item.update(
            verified=True,
            final=str(landed),
            progress=1.0,
            undo=journal.receipt(),
            note=item.get("note") or "Rangé",
        )
        if clients:
            self.refresh(clients)

    def _conflict(self, task, item, source: Path, target: Path) -> Path | None:
        choice = task["conflict"]
        if choice == "keep-one":
            if not _identical(source, target):
                raise StorageError(f"{target.name} differs from the source: choose another way.")
            if task["kind"] == "move":
                if self.seeds(source):
                    raise StorageError("The source is used by a torrent; keep both or skip it.")
                self.storage.trash(source, task["actor"], "Doublon identique : copie gardée")
            item.update(state="done", verified=True, final=str(target), progress=1.0,
                        note="Un seul exemplaire gardé")  # fmt: skip
            return None
        if choice == "skip":
            item.update(state="skipped", reason="Ignored: the name is taken.", progress=1.0)
            return None
        if choice == "replace":
            if self.seeds(target):
                raise StorageError("The destination is used by a torrent; keep both or skip it.")
            replaced = self.storage.trash(target, task["actor"], "Remplacé par un autre fichier")
            if replaced["in_place"]:
                self.storage.restore(replaced["id"], task["actor"])
                raise StorageError("The disk cannot hold the replaced file in its trash.")
            item["_replaced"] = replaced["id"]
            item["note"] = "Ancien fichier à la corbeille"
            return target
        return free_name(target.parent, target.name)

    def _transfer(self, kind: str, source: Path, target: Path, item, cancelled) -> None:
        self._transfer_files(kind, source, target, item, cancelled)
        if kind != "copy" and item.get("verified"):
            # Every move and rename, free or seeded, file or folder, is told once: what keeps
            # track of paths (settings, grants, Médias) follows it without reading the disk.
            final = Path(item.get("final") or target)
            if inverse := (item.get("undo") or {}).get("client"):
                inverse["identity"] = fingerprint(final)
            try:
                self.followed(source, final)
            except Exception:  # noqa: BLE001 - the files moved; a stale index is read again later
                logger.warning("Could not follow %s to %s.", source, final, exc_info=True)

    def _transfer_files(self, kind: str, source: Path, target: Path, item, cancelled) -> None:
        seeds = self.seeds(source) if kind != "copy" else []
        if owner := item.get("collection_owner"):
            # Once a pack spans multiple folders a client's transient content_path can
            # name only one of them. Never fall back to a filesystem rename of seeded data.
            client_id, key = owner
            client = self.client_of(client_id)
            current = client.torrent(key, with_files=True) if client else None
            if current is None or not source.is_relative_to(current.save_path):
                raise StorageError("The film collection registration changed.")
            if (
                source.is_file()
                and current.files.get(source.relative_to(current.save_path).as_posix())
                != source.stat().st_size
            ):
                raise StorageError(f"The torrent no longer owns {source}.")
            if not any((info["client_id"], info["hash"]) == (client_id, key) for _, info in seeds):
                seeds = [
                    *seeds,
                    (
                        source,
                        {
                            "client_id": client_id,
                            "client": client_id,
                            "hash": key,
                            "save_path": str(current.save_path),
                            "name": current.name,
                        },
                    ),
                ]
        if seeds:
            return self._seeded(kind, source, target, seeds, item, cancelled)
        target.parent.mkdir(parents=True, exist_ok=True)
        same_disk = same_device(source, target.parent)
        if kind == "rename" or (kind == "move" and same_disk):
            rename_new(source, target)
            if kind == "rename":
                self._prune(source.parent, target)
            item.update(
                verified=target.exists() and not source.exists(),
                final=str(target),
                undo={"rename": [str(target), str(source)], "identity": fingerprint(target)},
                note="instantané",
            )
            return
        copied = self._copy(source, target, item, cancelled)
        item.update(final=str(target), verified=True)
        if kind == "move":  # Recheck after publication, before relinquishing the source.
            if inventory(source) != copied:
                raise StorageError("The source changed; the verified copy and source were kept.")
            try:
                stored = self.storage.trash(source, "system", "Déplacé vers un autre disque")
            except StorageError as error:
                # A full disk cannot even take a trash folder: the copy is done and verified,
                # the original stays where it was until there is room.
                item.update(note=f"Copié ; l'original reste en place ({error})", undo=None)
                return
            item["undo"] = {
                "restore": stored["id"],
                "remove": str(target),
                "identity": fingerprint(target),
            }

    # -- Files a torrent seeds: through its client (ADR-0029) -----------------------------

    def _owner(self, source: Path, seeds, what: str) -> tuple[Path, dict[str, Any], Any]:
        """The one torrent a path belongs to, and its client; anything else is refused."""
        if any(info.get("linked") for _, info in seeds):
            raise StorageError("This file is shared through a protected Link Folder.")
        if len(seeds) != 1:
            raise StorageError(
                f"{source.name} holds the files of {len(seeds)} torrents: {what} them one by one."
            )
        top, info = seeds[0]
        client = self.client_of(info["client_id"])
        if client is None:
            raise StorageError(f"The Torrent Client {info['client']} is not reachable.")
        return top, info, client

    # -- Files several torrents share (ADR-0029, rule 3, #222) -------------------------------

    def _shared(self, kind: str, source: Path, target: Path, seeds, item, cancelled) -> None:
        """Move or rename once, through the first torrent's client; every other torrent on the
        same files is then re-pointed to the new place and rechecked, through symlinks in its
        client's Link Folder when its names or folders differ. Any failure puts every torrent
        back at its old place, still seeding."""
        from torrentlinker.storage_moves import StorageMoveError

        group = []
        for top, info in seeds:
            client = self.client_of(info["client_id"])
            if client is None:
                raise StorageError(f"The Torrent Client {info['client']} is not reachable.")
            group.append((top, info, client))
        # A native client moves the shared bytes. A repoint-only follower can then
        # change its registration without attempting a second filesystem move.
        group.sort(key=lambda member: getattr(member[2], "set_location", None) is None)
        records = [file_move_undo.registration(c, i) for _, i, c in group]
        top, info, client = group[0]
        others = []
        try:
            for member in group[1:]:
                others.append(self._plan_other(kind, source, target, group[0], member))
        except Exception:
            for _, _, _, links in others:
                if links is not None:
                    shutil.rmtree(links, ignore_errors=True)
            raise
        item["torrents"] = [i["name"] for _, i, _ in group]
        moved = False
        done: list[tuple[Any, dict[str, Any], Path, Path | None]] = []
        try:
            try:
                if kind == "rename":
                    self._rename_in_client(source, target, info, client, item)
                else:
                    self._move_in_client(source, target, top, info, client, item, cancelled)
            except StorageMoveError as error:
                raise StorageError(str(error)) from error
            moved = True
            for other, other_info, where, links in others:
                old = Path(other_info["save_path"])
                done.append((other, other_info, old, links))
                self._repoint_checked(other, other_info["hash"], where)
            primary = records[0]
            if item.get("link_layout"):
                primary["layout"] = item["link_layout"]
            else:
                primary["mode"] = "repoint" if item.get("trashed") else kind
                current = file_move_undo.registration(client, info)
                primary.update(current=current["save_path"], current_files=current["files"])
            for record, (_, _, where, links) in zip(records[1:], others, strict=True):
                record["current"] = str(where)
                if links:
                    record["layout"] = str(links)
            file_move_undo.finish_receipt(item, source, target, records)
            names = ", ".join(i["client"] for _, i, _, _ in others)
            item["note"] = (
                f"{len(group)} torrents partagent ces fichiers : tous continuent ({names})"
            )
        except Exception as failure:
            item["verified"] = False
            item["undo"] = None
            # Pause followers before restoring the bytes. Only restart once each client
            # has verified its original registration; keep its link tree if recovery fails.
            errors = []
            retain = set()
            for other, other_info, _, _ in done:
                try:
                    other.pause(other_info["hash"])
                except Exception as error:
                    errors.append(str(error))
            if moved:
                try:
                    self._shared_back(kind, source, target, info, client, item)
                except Exception as error:
                    errors.append(str(error))
            for other, other_info, old, links in reversed(done):
                try:
                    self._repoint_checked(other, other_info["hash"], old)
                except Exception as error:
                    errors.append(f"{other_info['client']}: {error}")
                    retain.add(links)
            for _, _, _, links in others:
                if links is not None and links not in retain:
                    shutil.rmtree(links, ignore_errors=True)
            if not errors and item.get("trashed") and target.exists():
                self.storage.trash(target, "system", "Shared move rolled back")
            if errors:
                raise StorageError(
                    f"{failure}. Recovery needs attention: {'; '.join(errors)}"
                ) from failure
            raise

    @staticmethod
    def _whole_torrent(torrent, source: Path, info) -> None:
        """Check the client's full file list before acting on an entire registration."""
        from torrentlinker.reseed_links import relative_path

        if torrent is None or not torrent.files or torrent.save_path != Path(info["save_path"]):
            raise StorageError("The client cannot confirm all files at the original save path.")
        for name in torrent.files:
            relative = relative_path(name)
            file = torrent.save_path / relative
            if not file.is_relative_to(source):
                raise StorageError(f"{source.name} is part of a torrent: select the whole torrent.")

    @staticmethod
    def _save_for_move(source: Path, target: Path, save: Path) -> Path:
        """Preserve the paths recorded in the torrent, including series and season folders."""
        if not source.is_relative_to(save) or source == save:
            raise StorageError("The torrent's save path does not contain the selected layout.")
        suffix = source.relative_to(save)
        if (
            len(target.parts) <= len(suffix.parts)
            or target.parts[-len(suffix.parts) :] != suffix.parts
        ):
            raise StorageError("The torrent's layout does not fit the selected destination.")
        return target.parents[len(suffix.parts) - 1]

    def _plan_other(self, kind, source: Path, target: Path, primary, member):
        """Where another torrent of the group points after the move: (client, info, folder, the
        links folder to remove on a rollback). Refused up front when a Link Folder is needed
        and not set."""
        from torrentlinker.storage_moves import refusal

        _, first, _ = primary
        _, info, client = member
        torrent = client.torrent(info["hash"])
        if torrent is None:
            raise StorageError(f"{info['name']} is no longer in {info['client']}.")
        if (why := refusal(torrent)) is not None:
            raise StorageError(why)
        same = (
            kind == "move" and Path(info["save_path"]) == Path(first["save_path"]) == source.parent
        )
        self._whole_torrent(torrent, source, info)
        if same:
            return client, info, target.parent, None
        root = self.link_root_of(info["client_id"])
        if not root:
            raise StorageError(
                f"Dossier de liens requis : {info['name']} ({info['client']}) garde ses noms, "
                "il faut un Dossier de liens pour ce client (Paramètres)."
            )
        links = Path(tempfile.mkdtemp(prefix="torrentlinker-", dir=root))
        try:
            from torrentlinker.reseed_links import relative_path

            links.chmod(Path(root).stat().st_mode & 0o777)
            for name in torrent.files:
                name = relative_path(name)
                old = Path(info["save_path"]) / name
                rel = old.relative_to(source) if old != source else Path()
                link = links / name
                link.parent.mkdir(parents=True, exist_ok=True)
                translated = getattr(client, "client_path", str)(str(target / rel))
                if not Path(translated).is_absolute():
                    raise StorageError(
                        "The client needs an absolute, compatible Link Folder target."
                    )
                link.symlink_to(translated)
        except Exception:
            shutil.rmtree(links, ignore_errors=True)
            raise
        return client, info, links, links

    def _point(self, client, hash: str, folder: Path) -> None:
        repoint = getattr(client, "repoint", None)
        if repoint is not None:
            from torrentlinker.storage_moves import metadata

            repoint(hash, str(folder), metadata(client, hash))
        else:
            client.set_location(hash, str(folder))

    def _repoint_checked(self, client, hash: str, folder: Path) -> None:
        from torrentlinker.storage_moves import verify_at

        client.pause(hash)
        self._point(client, hash, folder)
        verify_at(client, hash, folder)
        client.start(hash)

    def _shared_back(self, kind, source: Path, target: Path, info, client, item) -> None:
        from torrentlinker.storage_moves import move_torrent, rename_in_torrent

        save = Path(info["save_path"])
        if item.get("trashed"):
            self.storage.restore(item["trashed"], "system")
            self._repoint_checked(client, info["hash"], save)
        elif item.get("link_layout"):
            client.pause(info["hash"])
            if os.path.lexists(source):
                raise StorageError(f"Cannot restore {source}: the name is in use.")
            rename_new(target, source)
            self._repoint_checked(client, info["hash"], save)
            shutil.rmtree(item["link_layout"])
        elif kind == "rename":
            rename_in_torrent(
                client, info["hash"], target.relative_to(save).as_posix(),
                source.relative_to(save).as_posix(),
            )  # fmt: skip
        else:
            move_torrent(client, info["hash"], save)
        if not source.exists():
            raise StorageError(f"The original data was not restored at {source}.")

    def _unseed(self, source: Path, actor: str) -> None:
        """Trashing seeded files takes the torrent out of its client, without its data."""
        if not (seeds := self.seeds(source)):
            return
        top, info, client = self._owner(source, seeds, "trash")
        if top != source:
            raise StorageError(f"{source.name} is part of a torrent: trash the torrent as a whole.")
        self._whole_torrent(client.torrent(info["hash"], with_files=True), source, info)
        client.remove(info["hash"], delete_files=False)

    def _seeded(self, kind: str, source: Path, target: Path, seeds, item, cancelled) -> None:
        from torrentlinker.storage_moves import StorageMoveError

        seeds = list(
            {(info["client_id"], info["hash"]): (top, info) for top, info in seeds}.values()
        )
        if any(info.get("linked") for _, info in seeds):
            raise StorageError("This file is shared through a protected Link Folder.")
        if len(seeds) > 1 and all(top == source for top, _ in seeds):
            return self._shared(kind, source, target, seeds, item, cancelled)
        if len(seeds) > 1 and kind == "rename" and source.is_file():
            return self._shared_names(source, target, seeds, item)
        top, info, client = self._owner(source, seeds, kind)
        try:
            if kind == "rename":
                self._rename_in_client(source, target, info, client, item)
            else:
                self._move_in_client(source, target, top, info, client, item, cancelled)
        except StorageMoveError as error:
            raise StorageError(str(error)) from error

    def _shared_names(self, source: Path, target: Path, seeds, item) -> None:
        """A file several torrents hold, each from its own folder (a season's torrent and the
        whole series'): renamed on disk through the first, then inside every other, where only
        its name changes (the data is the same file: nothing is rechecked). A torrent that does
        not take the new name puts every name back."""
        group = [(info, self.client_of(info["client_id"])) for _, info in seeds]
        # Only the torrents whose file list really holds this file take part.
        held = []
        for info, client in group:
            save = Path(info["save_path"])
            listed = client.torrent(info["hash"], with_files=True) if client is not None else None
            if listed is None or not source.is_relative_to(save):
                held.append((info, client))
            elif source.relative_to(save).as_posix() in listed.files or not listed.files:
                held.append((info, client))
        group = held or group
        if len(group) == 1:
            info, client = group[0]
            return self._rename_in_client(source, target, info, client, item)
        for info, client in group:
            save = Path(info["save_path"])
            if (
                client is None
                or getattr(client, "repoint", None) is not None  # renames only its own folder
                or not (source.is_relative_to(save) and target.is_relative_to(save))
            ):
                raise StorageError(
                    f"{source.name} holds the files of {len(group)} torrents: "
                    "rename them one by one."
                )
        records = [file_move_undo.registration(c, i) for i, c in group]
        (first, client), others = group[0], group[1:]
        self._rename_in_client(source, target, first, client, item)
        from torrentlinker.storage_moves import rename_in_torrent

        touched = [(first, client)]
        try:
            for info, other in others:
                save = Path(info["save_path"])
                old, new = source.relative_to(save).as_posix(), target.relative_to(save).as_posix()
                touched.append((info, other))
                rename_in_torrent(other, info["hash"], old, new, timeout=RENAME_WITHIN)
        except Exception as failure:
            item.update(verified=False, undo=None)
            errors = []
            for info, other in reversed(touched):
                save = Path(info["save_path"])
                old, new = source.relative_to(save).as_posix(), target.relative_to(save).as_posix()
                try:
                    current = other.torrent(info["hash"], with_files=True)
                    if current is None:
                        raise StorageError("The torrent is no longer registered.")
                    if new in current.files and old not in current.files:
                        rename_in_torrent(other, info["hash"], new, old, timeout=RENAME_WITHIN)
                    elif old not in current.files or new in current.files:
                        raise StorageError("The torrent's current filename is ambiguous.")
                except Exception as rollback:
                    errors.append(f"{info['client']}: {rollback}")
            if errors or not source.exists() or target.exists():
                reason = ", ".join(errors) or "Check both file paths."
                raise StorageError(f"{failure}. Recovery needs attention: {reason}") from failure
            raise
        for record in records:
            save = Path(record["save_path"])
            old_path, new_path = source.relative_to(save), target.relative_to(save)
            names = {}
            for name, size in record["files"].items():
                member = Path(name)
                if member.is_relative_to(old_path):
                    name = (new_path / member.relative_to(old_path)).as_posix()
                names[name] = size
            record.update(mode="rename", current=str(save), current_files=names)
        file_move_undo.finish_receipt(item, source, target, records)
        item["note"] = f"Renommé dans les {len(group)} torrents qui partagent ce fichier"

    def _rename_in_client(self, source: Path, target: Path, info, client, item) -> None:
        from torrentlinker.storage_moves import rename_in_torrent

        if source.is_file() and getattr(client, "repoint", None) is not None:
            return self._rename_with_links(source, target, info, client, item)
        save = Path(info["save_path"])
        if not (target.is_relative_to(save) and source.is_relative_to(save)):
            raise StorageError("A seeded file is renamed inside its torrent's folder.")
        old, new = source.relative_to(save).as_posix(), target.relative_to(save).as_posix()
        rename_in_torrent(client, info["hash"], old, new)
        # The client renames on disk a moment after it answers.
        deadline = time.monotonic() + RENAME_WITHIN
        while (source.exists() or not target.exists()) and time.monotonic() < deadline:
            time.sleep(0.2)
        if source.exists() or not target.exists():
            raise StorageError(
                "The client recorded the rename but the files are not at the expected path."
            )
        self._prune(source.parent, target)
        item.update(
            verified=target.exists() and not source.exists(), final=str(target),
            undo={"client": {"id": info["client_id"], "hash": info["hash"],
                             "old": old, "new": new}},
            note=f"Renommé dans le client ({info['client']})",
        )  # fmt: skip
        if not item["verified"]:
            raise StorageError(f"{info['client']} did not rename {source.name} on disk.")

    def _rename_with_links(self, source, target, info, client, item):
        """Keep a single-file torrent's original name for a repoint-only client."""
        record = file_move_undo.registration(client, info)
        member = (source, info, client)
        torrent = client.torrent(info["hash"])
        save = Path(info["save_path"])
        if torrent is None or len(torrent.files) != 1 or save / next(iter(torrent.files)) != source:
            raise StorageError("Link-backed rename requires the whole single-file torrent.")
        _, _, _, links = self._plan_other("rename", source, target, member, member)
        moved = False
        paused = False
        try:
            client.pause(info["hash"])
            paused = True
            target.parent.mkdir(parents=True, exist_ok=True)
            rename_new(source, target)
            moved = True
            self._repoint_checked(client, info["hash"], links)
        except Exception as error:
            if moved:
                if source.exists() or not target.exists():
                    raise StorageError(
                        f"{error}. Check the current file and client location."
                    ) from error
                rename_new(target, source)
            if paused:
                try:
                    self._repoint_checked(client, info["hash"], save)
                except Exception as rollback:
                    raise StorageError(f"{error}. Recovery needs attention: {rollback}") from error
            shutil.rmtree(links)
            raise
        item.update(
            verified=True,
            final=str(target),
            undo=None,
            link_layout=str(links),
            note="Renommé ; le client partage le fichier via son Dossier de liens",
        )

        record["layout"] = str(links)
        file_move_undo.finish_receipt(item, source, target, [record])

    def _move_in_client(self, source, target, top, info, client, item, cancelled) -> None:
        from torrentlinker.storage_moves import move_torrent

        if not source.is_relative_to(top):
            raise StorageError(f"{source.name} is part of a torrent: move the torrent as a whole.")
        if target.name != source.name:
            raise StorageError(
                f"A seeded torrent keeps its name: {target.name} is taken. Skip it or replace it."
            )
        self._whole_torrent(client.torrent(info["hash"], with_files=True), source, info)
        save = Path(info["save_path"])
        destination = self._save_for_move(source, target, save)
        nested = source.parent != save
        if nested and getattr(client, "set_location", None) is None:
            raise StorageError(
                "This client cannot move this nested layout without moving its parent."
            )

        target.parent.mkdir(parents=True, exist_ok=True)
        same = same_device(source, target.parent)
        if same or getattr(client, "repoint", None) is None:
            move_torrent(client, info["hash"], destination)
            if nested or not same:
                self._recheck(client, info["hash"], source, target, save, destination)
            item.update(
                final=str(target),
                verified=target.exists() and not os.path.lexists(source),
                undo={"client": {"id": info["client_id"], "hash": info["hash"], "back": str(save)}},
                note=(
                    f"Déplacé par {info['client']} : il continue de partager"
                    if same
                    else f"Copié par {info['client']}, revérifié : il partage depuis ici"
                ),
            )
        else:
            self._copy_then_repoint(source, target, info, client, item, cancelled)
        if not item["verified"]:
            raise StorageError(f"{info['client']} did not move {source.name}.")

    def _prune(self, folder: Path, kept: Path) -> None:
        """A rename into a new folder leaves the old one empty: that empty folder goes."""
        while (
            folder not in self.storage.roots
            and not kept.is_relative_to(folder)
            and folder.is_dir()
            and not any(folder.iterdir())
        ):
            folder.rmdir()
            folder = folder.parent

    @staticmethod
    def _recheck(
        client, hash: str, source: Path, target: Path, save: Path, destination: Path
    ) -> None:
        from torrentlinker.storage_moves import move_torrent, verify_at

        try:
            # The client's own check can be too quick to be seen: confirm locally if so.
            verify_at(client, hash, destination, verify_files=True)
            if not target.exists() or os.path.lexists(source):
                raise StorageError(f"The move to {target} was not confirmed on disk.")
        except Exception as error:
            if os.path.lexists(source):
                client.pause(hash)
                raise StorageError(f"{error} Rollback would overwrite {source}.") from error
            try:
                move_torrent(client, hash, save)
                verify_at(client, hash, save, verify_files=True)
            except Exception as rollback:
                client.pause(hash)
                raise StorageError(f"{error}. Could not verify rollback: {rollback}.") from error
            raise StorageError(str(error)) from error

    def _copy_then_repoint(self, source, target, info, client, item, cancelled) -> None:
        """Keep the original until the client verifies its copy at the new location."""
        from torrentlinker.storage_moves import _found, metadata, verify_at

        hash = info["hash"]
        record = file_move_undo.registration(client, info)
        torrent = _found(client, hash)
        data = metadata(client, hash)
        self._copy(source, target, item, cancelled)
        client.pause(hash)
        try:
            client.repoint(hash, str(target.parent), data)
            verify_at(client, hash, target.parent)
        except Exception as error:
            try:
                client.repoint(hash, str(torrent.save_path), data)
                verify_at(client, hash, torrent.save_path)
            except Exception as rollback:
                raise StorageError(f"{error}. Both copies were kept: {rollback}.") from error
            self._discard(target)
            client.start(hash)
            raise
        client.start(hash)
        stored = self.storage.trash(source, "system", "Déplacé vers un autre disque")
        item.update(
            final=str(target), verified=True, undo=None,
            note=f"Copié, vérifié : {info['client']} partage depuis la copie",
        )  # fmt: skip
        item["trashed"] = stored["id"]
        record["current"] = str(target.parent)
        file_move_undo.finish_receipt(item, source, target, [record])

    @staticmethod
    def _discard(copy: Path) -> None:
        """Remove the copy this task made when it could not be used."""
        if copy.is_dir():
            shutil.rmtree(copy, ignore_errors=True)
        else:
            copy.unlink(missing_ok=True)

    def _copy(self, source: Path, target: Path, item, cancelled) -> dict[Path, tuple[int, ...]]:
        tree = inventory(source)
        if any(not (stat.S_ISREG(info[0]) or stat.S_ISDIR(info[0])) for info in tree.values()):
            raise StorageError(
                "The source contains a symbolic link or special file; nothing copied."
            )
        total = max(1, sum(info[3] for info in tree.values() if stat.S_ISREG(info[0])))
        done = 0
        began = time.monotonic()
        with tempfile.TemporaryDirectory(prefix=".tl-copy-", dir=target.parent) as temporary:
            staged = Path(temporary) / target.name
            for relative, info in tree.items():
                if cancelled():
                    raise InterruptedError("cancelled")
                src, dst = source / relative, staged / relative
                if stat.S_ISDIR(info[0]):
                    dst.mkdir()
                    continue
                with src.open("rb") as r, dst.open("xb") as w:
                    while chunk := r.read(CHUNK):
                        if cancelled():
                            raise InterruptedError("cancelled")
                        w.write(chunk)
                        done += len(chunk)
                        item["progress"] = round(done / total, 3)
                        item["eta"] = round((time.monotonic() - began) * (total - done) / done)
                shutil.copystat(src, dst)
                if src.stat().st_size != dst.stat().st_size or digest(src, cancelled) != digest(
                    dst, cancelled
                ):
                    raise StorageError(f"Verification failed for {src.name}: the copy was removed.")
            if inventory(source) != tree:
                raise StorageError("The source changed during the copy; it was kept.")
            rename_new(staged, target)
        return tree

    # -- Undo ---------------------------------------------------------------------------

    def undo(self, identifier: str, index: int, actor: str, allowed=None) -> str:
        with self.storage.mutations:
            if index < 0:
                raise StorageError("Unknown task item.")
            item = self.tasks[identifier]["items"][index]
            if item["state"] != "done" or not item.get("undo"):
                raise StorageError("This cannot be undone.")
            return self.undo_operation(item["operation"], actor, allowed)

    def undo_operation(self, operation: str, actor: str, allowed=None) -> str:
        with self.storage.mutations:
            item = self.storage.undo_item(operation)
            if item is None:
                return self.storage.undo(operation, actor)
            try:
                result = self._reverse_item(item, actor, allowed)
            except file_move_undo.RestoredForwardState:
                self.storage.finish_item(operation, item)
                raise
            self.storage.finish(operation, "undone")
            with self._lock:
                for task in self.tasks.values():
                    for live_item in task["items"]:
                        if live_item.get("operation") == operation:
                            live_item.update(state="undone", undo=None)
            return result

    def _reverse_item(self, item: dict, actor: str, allowed) -> str:
        action = item.get("undo")
        if not action:
            raise StorageError("This cannot be undone.")
        for path in (item["from"], item.get("final")):
            if path:
                self._guard(Path(path), allowed)
        if "ranger_mixed" in action:
            from torrentlinker import ranger_links

            ranger_links.undo_mixed(self, item, actor, allowed)
            return str(item["from"])
        if "ranger_hardlinks" in action:
            from torrentlinker.ranger_hardlinks import reverse

            reverse(self, action["ranger_hardlinks"], allowed)
            return str(item["from"])
        if "ranger_steps" in action:
            ranger_undo.reverse(self, action["ranger_steps"], actor, allowed)
            return str(item["from"])
        registered = action.get("registered") or action.get("ranger_links")
        if registered:
            file_move_undo.reverse_registered(self, registered, actor, allowed)
            return item["from"]
        if "identity" in action:
            current = Path(item["final"])
            if (
                not current.exists()
                or fingerprint(current) != action["identity"]
                or self.seeds(current)
            ):
                raise StorageError("The files changed since: nothing was undone.")
        if "client" in action:
            result = self._undo_in_client(action["client"], Path(item["final"]), Path(item["from"]))
        elif "rename" in action:
            now, before = Path(action["rename"][0]), Path(action["rename"][1])
            if os.path.lexists(before) or not os.path.lexists(now):
                raise StorageError("The files changed since: nothing was undone.")
            rename_new(now, before)
            self.followed(now, before)
            result = str(before)
        else:
            result = self.storage.restore(action["restore"], actor)
            if "remove" in action:
                copy = Path(action["remove"])
                self.storage.trash(copy, actor, "Déplacement annulé")
                self.followed(copy, Path(result))
        return result

    def _undo_in_client(self, action: dict[str, Any], current: Path, original: Path) -> str:
        """Only reverse the recorded operation while the same torrent still owns the files."""
        from torrentlinker.storage_moves import StorageMoveError

        if os.path.lexists(original) or not current.exists():
            raise StorageError("The files changed since: nothing was undone.")
        if action.get("identity") and action["identity"] != fingerprint(current):
            raise StorageError("The files changed since: nothing was undone.")
        owner = (action["id"], action["hash"])
        seeds = self.seeds(current)
        owners = {(info["client_id"], info["hash"]) for _, info in seeds}
        if owners != {owner} or any(info.get("linked") for _, info in seeds):
            raise StorageError("The current file has different torrent owners; nothing was undone.")
        if any((i["client_id"], i["hash"]) != owner for _, i in self.seeds(original)):
            raise StorageError("Another torrent uses the original path; nothing was undone.")
        client = self.client_of(action["id"])
        if client is None:
            raise StorageError("The Torrent Client is not reachable.")
        torrent = client.torrent(action["hash"], with_files=True)
        if torrent is None or not torrent.files:
            raise StorageError("The client cannot confirm the recorded files.")
        save = Path(torrent.save_path)
        files = [save / name for name in torrent.files]
        top, info = seeds[0]
        try:
            if "back" in action:
                if (
                    save != self._save_for_move(original, current, Path(action["back"]))
                    or not current.is_relative_to(top)
                    or not all(p.is_relative_to(current) for p in files)
                ):
                    raise StorageError("The torrent has moved since this task.")
                self._move_in_client(current, original, top, info, client, {}, lambda: False)
            else:
                if (
                    save / action["new"] != current
                    or save / action["old"] != original
                    or not any(p.is_relative_to(current) for p in files)
                    or any(p.is_relative_to(original) for p in files)
                ):
                    raise StorageError("The torrent has been renamed since this task.")
                self._rename_in_client(current, original, info, client, {})
        except StorageMoveError as error:
            raise StorageError(str(error)) from error
        self.followed(current, original)
        return str(original)
