"""Move a registered release to its library while retaining each client's original names."""

from __future__ import annotations

import contextlib
import logging
import os
import stat
import tempfile
from functools import cached_property
from pathlib import Path

from torrentlinker.file_storage import StorageError, fingerprint, rename_new
from torrentlinker.ranger_mixed_undo import undo_mixed as undo_mixed
from torrentlinker.reseed_links import plain_path, relative_path
from torrentlinker.storage_moves import metadata, verify_at


def file_id(path: Path) -> list[int]:
    st = path.lstat()
    if not stat.S_ISREG(st.st_mode):
        raise StorageError(f"Expected a regular file at {path}.")
    return [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns]


def directory_id(path: Path) -> list[int]:
    st = path.lstat()
    if not stat.S_ISDIR(st.st_mode):
        raise StorageError(f"The reserved directory changed: {path}")
    return [st.st_dev, st.st_ino]


class RangerLinks:
    """Keep originals until every client has verified the complete destination layout."""

    def __init__(self, tasks, task, item, plan, cancelled, allowed):
        self.tasks, self.storage = tasks, tasks.storage
        self.actor, self.item, self.plan = task["actor"], item, plan
        self.cancelled, self.allowed = cancelled, allowed
        self.key = plan["link_transaction"]
        self.top = Path(item["from"])
        self.dest = Path(plan["dest"])
        self.landed = self.dest / Path(plan["new_top"]).name
        self.state = self.storage.ranger_checkpoint(self.key)
        self.clients = {}

    @cached_property
    def native(self):
        from torrentlinker.ranger_native import NativePrimary

        return NativePrimary(self) if self.state.get("native") else None

    def save(self):
        self.storage.ranger_checkpoint(self.key, self.state)

    def check_cancel(self):
        if self.cancelled():
            raise InterruptedError("cancelled")

    def prepare(self):
        steps = {
            Path(step["from"]): self.dest / Path(step["to"]).relative_to(self.top.parent)
            for step in self.plan["renames"]
        }
        if self.top.is_dir():
            for file in self.top.rglob("*"):
                if file.is_symlink():
                    raise StorageError(f"Cannot organise a release containing a link: {file}")
                if not file.is_dir():
                    steps.setdefault(file, self.landed / file.relative_to(self.top))
        else:
            steps.setdefault(self.top, self.landed)
        destinations = set(steps.values())
        if len(destinations) != len(steps):
            raise StorageError("Two source files map to the same destination.")
        files = []
        for source, final in steps.items():
            self.tasks._guard(source, self.allowed)
            self.tasks._guard(final, self.allowed)
            if not final.is_relative_to(self.landed):
                raise StorageError(f"Unexpected destination {final}.")
            if source != final and os.path.lexists(final):
                raise StorageError(f"{final} already exists.")
            files.append(dict(source=str(source), final=str(final), original=file_id(source)))
        clients = []
        for desc in self.plan["link_clients"]:
            save = Path(desc["save_path"])
            for name, size in desc["files"].items():
                source = save / relative_path(name)
                if source not in steps or source.stat().st_size != size:
                    raise StorageError(f"Cannot locate the whole registered file {name}.")
                if desc.get("from_empty_layout") and source in destinations:
                    raise StorageError(
                        f"The planned library layout still uses the follower's source {source}."
                    )
            clients.append(dict(desc, layout=None, touched=False))
        self.state = dict(phase="prepare", files=files, clients=clients, directories=[])
        if self.plan.get("native_primary"):
            self.state["native"] = self.plan["native_primary"]
        self.save()

    def connect(self):
        for desc in self.state["clients"]:
            client = self.tasks.client_of(desc["client_id"])
            if desc.get("from_empty_layout"):
                if not self.native or not getattr(client, "can_move_from_empty_layout", False):
                    raise StorageError("The configured client cannot follow this native move.")
            elif not (getattr(client, "repoint", None) or getattr(client, "locate_existing", None)):
                raise StorageError("The configured client cannot repoint this torrent.")
            if str(self.tasks.link_root_of(desc["client_id"])) != desc["link_root"]:
                raise StorageError("The configured Link Folder changed.")
            torrent = client.torrent(desc["hash"], with_files=True)
            if (
                torrent is None
                or torrent.hash.lower() != desc["hash"].lower()
                or torrent.files != desc["files"]
                or str(torrent.save_path) not in {desc["save_path"], desc["layout"]}
            ):
                raise StorageError("The torrent's registered paths changed. Review its location.")
            data = (
                None if getattr(client, "locate_existing", None) else metadata(client, desc["hash"])
            )
            self.clients[desc["client_id"], desc["hash"]] = client, data

    def publish(self, row):
        source, final = Path(row["source"]), Path(row["final"])
        if file_id(source) != row["original"]:
            raise StorageError(f"The source file changed at {source}.")
        if source == final:
            return
        if os.path.lexists(final):
            if file_id(final) != row.get("published"):
                raise StorageError(f"Cannot verify ownership of {final}.")
            return
        missing = []
        parent = final.parent
        while not parent.exists():
            missing.append(parent)
            parent = parent.parent
        for parent in reversed(missing):
            try:
                parent.mkdir()
            except FileExistsError:
                if not parent.is_dir() or parent.is_symlink():
                    raise
            else:
                st = parent.stat()
                self.state["directories"].append([str(parent), st.st_dev, st.st_ino])
                self.save()
        if not row.get("stage"):
            row["stage"] = tempfile.mkdtemp(prefix=".tl-ranger-", dir=final.parent)
            row["stage_identity"] = directory_id(Path(row["stage"]))
            self.save()
        if directory_id(Path(row["stage"])) != row["stage_identity"]:
            raise StorageError("The staging directory was replaced.")
        staged = Path(row["stage"]) / "payload"
        if not os.path.lexists(staged):
            try:
                os.link(source, staged)
            except OSError:
                self.tasks._copy(source, staged, self.item, self.cancelled)
        elif file_id(staged) != row.get("published"):
            # A crash between staging and recording identity must not adopt unrelated bytes.
            from torrentlinker.file_tasks import digest

            if digest(staged, self.cancelled) != digest(source, self.cancelled):
                raise StorageError(f"The staged copy of {source} could not be verified.")
        row["published"] = file_id(staged)
        self.save()
        rename_new(staged, final)
        Path(row["stage"]).rmdir()

    def layout(self, desc):
        root = Path(desc["link_root"])
        if desc["layout"] is None:
            directory = Path(tempfile.mkdtemp(prefix="torrentlinker-", dir=root))
            directory.chmod(root.stat().st_mode & 0o777)
            desc["layout"] = str(directory)
            desc["layout_identity"] = directory_id(directory)
            self.save()
        directory = Path(desc["layout"])
        if directory.parent != root or directory_id(directory) != desc["layout_identity"]:
            raise StorageError("The reserved Link Folder is no longer available.")
        finals = {r["source"]: r["final"] for r in self.state["files"]}
        client, _ = self.clients[desc["client_id"], desc["hash"]]
        for name in desc["files"]:
            name = relative_path(name)
            link = directory / name
            if any(p.is_symlink() for p in link.parents if p.is_relative_to(directory)):
                raise StorageError("A Link Folder directory has changed.")
            link.parent.mkdir(parents=True, exist_ok=True)
            target = getattr(client, "client_path", str)(
                finals[str(Path(desc["save_path"]) / name)]
            )
            if os.path.lexists(link):
                if not link.is_symlink() or os.readlink(link) != target:
                    raise StorageError(f"A prepared link has changed: {link}")
            else:
                link.symlink_to(target)

    def point(self, desc, key):
        client, data = self.clients[desc["client_id"], desc["hash"]]
        hash = desc["hash"]
        client.pause(hash)
        if desc.get("from_empty_layout"):
            self.move_from_empty_layout(desc, key, client)
        elif locate := getattr(client, "locate_existing", None):
            locate(hash, desc[key])
        else:
            client.repoint(hash, desc[key], data)
        self.verify_follower(desc, key)
        client.start(hash)

    def verify_follower(self, desc, key):
        client, data = self.clients[desc["client_id"], desc["hash"]]
        root = Path(desc[key])

        def verify_pieces(torrent):
            # A small torrent can finish checking between polls. Verify its actual
            # bytes in metainfo order, including pieces that cross file boundaries.
            from dataclasses import replace

            from torrentlinker.ranger_mixed_undo import _check_links
            from torrentlinker.torrent_meta import read_torrent
            from torrentlinker.transfer_storage import verify

            original = data
            if not original and self.native.key.lower() == desc["hash"].lower():
                original = metadata(self.native.client, self.native.key)
            if not original:
                cached = getattr(client, "cached_metadata", None)
                original = cached(desc["hash"]) if cached else None
            if not original:
                raise StorageError("Original torrent metadata is required to verify this layout.")
            meta = read_torrent(original)
            if (
                meta.infohash.lower() != torrent.hash.lower()
                or meta.files != torrent.files
                or meta.files != desc["files"]
            ):
                raise StorageError("The follower's registered torrent changed before verification.")
            if key == "save_path":
                verify(root, meta)
                return
            _check_links(self, desc, cleanup=False)
            finals = {Path(r["source"]): Path(r["final"]) for r in self.state["files"]}
            saved = Path(desc["save_path"])
            names = {
                str(finals[saved / n].relative_to(self.dest)): size
                for n, size in meta.files.items()
            }
            verify(self.dest, replace(meta, files=names))
            _check_links(self, desc, cleanup=False)

        verify_at(
            client,
            desc["hash"],
            root,
            verify_layout=verify_pieces if desc.get("from_empty_layout") else None,
        )

    def move_from_empty_layout(self, desc, key, client):
        """A native follower may adopt prepared data only after its old payload has gone."""
        from torrentlinker.ranger_mixed_undo import _check_links
        from torrentlinker.storage_moves import _busy, _wait

        target = Path(desc[key])
        old_key = "save_path" if key == "layout" else "layout"
        torrent = client.torrent(desc["hash"], with_files=True)
        if torrent is None or torrent.files != desc["files"]:
            raise StorageError("The follower's registered file list changed.")
        if torrent.save_path == target:
            return
        old = Path(desc[old_key])
        if torrent.save_path != old:
            raise StorageError("The follower moved outside the recorded layout.")
        if key == "layout":
            self.layout(desc)
        else:
            # These are only the symlinks recorded in our private Link Folder. Check
            # the entire tree before removing any, including on an interrupted retry.
            _check_links(self, desc, cleanup=True)
            for name in desc["files"]:
                link = old / relative_path(name)
                if link.is_symlink():
                    link.unlink()
        for name in desc["files"]:
            source = old / relative_path(name)
            plain_path(source.parent)
            if os.path.lexists(source):
                raise StorageError(f"The follower still has data at {source}.")
        client.set_location(desc["hash"], str(target))
        if not _wait(client, desc["hash"], lambda t: t.save_path == target and not _busy(t), 60):
            raise StorageError("The follower did not confirm its new location.")

    def validate_finals(self):
        for row in self.state["files"]:
            if file_id(Path(row["final"])) != row.get("published", row["original"]):
                raise StorageError(f"The organised file changed: {row['final']}")

    def rollback(self):
        # Leave both sets of bytes and link trees available if even one rollback is uncertain.
        if self.native:
            self.check_owners()
            for desc in self.state["clients"]:
                if desc["touched"]:
                    self.clients[desc["client_id"], desc["hash"]][0].pause(desc["hash"])
            self.native.revert()
        errors = []
        for desc in reversed(self.state["clients"]):
            if desc["touched"]:
                try:
                    self.point(desc, "save_path")
                    desc["touched"] = False
                    self.save()
                except Exception as error:
                    errors.append(str(error))
        if errors:
            raise StorageError("Could not verify the original registration: " + ", ".join(errors))
        if not self.native:
            self.discard_staged_files()
        self.clean_layouts()
        for path, device, inode in reversed(self.state["directories"]):
            folder = Path(path)
            with contextlib.suppress(OSError):
                st = folder.lstat()
                if (st.st_dev, st.st_ino) == (device, inode):
                    folder.rmdir()
        self.state["phase"] = "rolled_back"
        self.save()

    def discard_staged_files(self):
        for row in self.state["files"]:
            source, final = Path(row["source"]), Path(row["final"])
            if source != final and os.path.lexists(final) and row.get("published"):
                if file_id(final) != row["published"] or file_id(source) != row["original"]:
                    raise StorageError(f"Keep both files for review: {source}, {final}")
                final.unlink()
            if row.get("stage"):
                stage = Path(row["stage"])
                if not os.path.lexists(stage):
                    continue
                if directory_id(stage) != row["stage_identity"]:
                    raise StorageError("The staging directory was replaced.")
                staged = stage / "payload"
                if (
                    row.get("published")
                    and staged.is_file()
                    and file_id(staged) == row["published"]
                ):
                    staged.unlink()
                with contextlib.suppress(OSError):
                    stage.rmdir()

    def clean_layouts(self):
        for desc in self.state["clients"]:
            if desc["layout"]:
                directory = Path(desc["layout"])
                if self.state.get("mixed_undo") == "cleanup" and not os.path.lexists(directory):
                    continue
                if directory_id(directory) != desc["layout_identity"]:
                    raise StorageError("The reserved Link Folder changed during rollback.")
                finals = {r["source"]: r["final"] for r in self.state["files"]}
                client, _ = self.clients[desc["client_id"], desc["hash"]]
                for name in desc["files"]:
                    link = directory / relative_path(name)
                    if any(p.is_symlink() for p in link.parents if p.is_relative_to(directory)):
                        raise StorageError("A Link Folder directory has changed.")
                    target = finals[str(Path(desc["save_path"]) / name)]
                    if link.is_symlink() and os.readlink(link) == getattr(
                        client, "client_path", str
                    )(target):
                        link.unlink()
                    self.prune_within(link.parent, directory)

    @staticmethod
    def prune_within(folder, root):
        while folder.is_relative_to(root):
            try:
                folder.rmdir()
            except FileNotFoundError:
                pass  # The client can prune its empty subdirectories during relocation.
            except OSError:
                return
            folder = folder.parent

    def linked_receipt(self):
        owners = {(d["client_id"], d["hash"]) for d in self.state["clients"]}
        reason = f"Ranger {self.key}"
        for row in self.state["files"]:
            source, final = Path(row["source"]), Path(row["final"])
            if source != final:
                previous = self.storage.ranger_trash_entry(source, reason)
                if previous is None:
                    if file_id(source) != row["original"]:
                        raise StorageError(f"The original changed at {source}.")
                    if any(
                        (s["client_id"], s["hash"]) not in owners
                        for _, s in self.tasks.seeds(source)
                    ):
                        raise StorageError(f"Another torrent now uses {source}.")
                    previous = self.storage.trash(source, self.actor, reason)["id"]
                if os.path.lexists(source):
                    raise StorageError(
                        f"The original path remains occupied: {source}. Review its trash entry."
                    )
                row["trash_id"] = previous
                self.prune_within(source.parent, self.top)
        return {
            "ranger_links": {
                "files": [
                    dict(
                        source=r["source"],
                        final=r["final"],
                        identity=fingerprint(Path(r["final"])),
                        trash_id=r.get("trash_id"),
                    )
                    for r in self.state["files"]
                ],
                "clients": [
                    {k: d[k] for k in ("client_id", "hash", "save_path", "layout", "files")}
                    for d in self.state["clients"]
                ],
            }
        }

    def finish(self):
        self.validate_finals()
        if self.native:
            for row in self.state["files"]:
                source, final = Path(row["source"]), Path(row["final"])
                if source != final and os.path.lexists(source):
                    raise StorageError(f"The original path remains occupied: {source}.")
                self.prune_within(source.parent, self.top)
            receipt = {
                "ranger_mixed": {
                    "transaction": self.key,
                    "top": str(self.top),
                    "dest": str(self.dest),
                    "new_top": self.plan["new_top"],
                }
            }
        else:
            receipt = self.linked_receipt()
        self.item.update(
            final=str(self.landed),
            verified=True,
            progress=1.0,
            note="Rangé et revérifié via le Dossier de liens",
            undo=receipt,
        )
        for row in self.state["files"]:
            if row["source"] != row["final"]:
                try:
                    self.tasks.followed(Path(row["source"]), Path(row["final"]))
                except Exception:  # the move is complete even if the index needs refreshing
                    logging.getLogger(__name__).warning(
                        "Could not follow %s to %s.", row["source"], row["final"], exc_info=True
                    )
        ids = {d["client_id"] for d in self.state["clients"]}
        if self.native:
            ids.add(self.state["native"]["client_id"])
        self.tasks.refresh(sorted(ids))

    def check_owners(self):
        owners = {
            (d["client_id"], d["hash"]) for d in [self.state["native"], *self.state["clients"]]
        }
        paths = {Path(row[key]) for row in self.state["files"] for key in ("source", "final")}
        paths.update(Path(d["layout"]) for d in self.state["clients"] if d["layout"])
        for path in paths:
            if any((s["client_id"], s["hash"]) not in owners for _, s in self.tasks.seeds(path)):
                raise StorageError(f"Another torrent now uses {path}.")

    def run(self):
        if not self.state:
            self.prepare()
        self.connect()
        if self.state["phase"] in {"rollback", "rolled_back"}:
            if self.state["phase"] == "rollback":
                self.rollback()
            raise StorageError("The interrupted operation was rolled back.")
        if self.state["phase"] == "verified":
            if self.native:
                self.native.verify_final()
            # A crash after client verification can precede the last source cleanup.
            # Verify again before removing any more originals, even if a client was
            # manually moved back while TorrentLinker was offline.
            for desc in self.state["clients"]:
                client, _ = self.clients[desc["client_id"], desc["hash"]]
                torrent = client.torrent(desc["hash"], with_files=True)
                if torrent is None or str(torrent.save_path) != desc["layout"]:
                    raise StorageError(
                        "The verified seed moved since the interruption. Review both paths."
                    )
                self.layout(desc)
                self.verify_follower(desc, "layout")
                client.start(desc["hash"])
        else:
            try:
                if self.native:
                    if not any(d["touched"] for d in self.state["clients"]):
                        self.native.validate_initial()
                    self.check_owners()
                    for desc in self.state["clients"]:
                        self.check_cancel()
                        self.layout(desc)
                        desc["touched"] = True
                        self.save()
                        self.clients[desc["client_id"], desc["hash"]][0].pause(desc["hash"])
                    self.native.apply()
                else:
                    for row in self.state["files"]:
                        self.check_cancel()
                        self.publish(row)
                for desc in self.state["clients"]:
                    self.check_cancel()
                    self.layout(desc)
                    desc["touched"] = True
                    self.save()
                    self.point(desc, "layout")
                self.validate_finals()
                self.state["phase"] = "verified"
                self.save()
            except Exception as error:
                self.state["phase"] = "rollback"
                self.save()
                self.rollback()
                raise StorageError(f"The original files were kept: {error}") from error
        self.finish()
