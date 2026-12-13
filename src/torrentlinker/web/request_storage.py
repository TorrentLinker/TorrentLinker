"""Destination capacity for the Demandes approval screen (#225)."""

from __future__ import annotations

import hashlib
import logging
import threading
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from torrentlinker.accounts import Permission
from torrentlinker.disk_report import usage
from torrentlinker.paths import PathMapper
from torrentlinker.web.permissions import needs
from torrentlinker.web.setup import FolderSetup

log = logging.getLogger(__name__)


def storage_id(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()[:32]


def reservations(plans, disk_for):
    """Journaled bytes already copied are reflected in the live filesystem measurement."""
    rows = []
    by_copy = {}
    unresolved = set()
    for plan in plans:
        destination = plan["destination"]
        for row in plan["rows"]:
            if not row.get("folder") or "total" not in row:
                continue
            verified = row["status"] == "confirmed"
            pending = (
                row.get("method") == "copy"
                and plan["can_start"]
                and not verified
                and row["status"] != "blocked"
            )
            remaining = max(0, row["total"] - row.get("bytes", 0)) if pending else 0
            disk = disk_for(destination, row["folder"]) if remaining else None
            if remaining and disk is None:
                unresolved.add(destination)
            # Repeated previews of the same copy are alternatives; distinct targets each
            # require their own copy, even on one filesystem.
            key = disk, destination, row["folder"], row["hash"].lower()
            by_copy[key] = max(by_copy.get(key, 0), remaining)
            rows.append(
                {
                    "hash": row["hash"],
                    "name": row.get("name", ""),
                    "source_client_id": row["client_id"],
                    "destination_client_id": destination,
                    "source_path": row.get("source", ""),
                    "destination_path": row["folder"],
                    "status": row["status"],
                    "reserved_bytes": remaining,
                    "verified": verified,
                    "source_released": bool(
                        verified and plan["remove_files"] and row["cleanup_done"]
                    ),
                }
            )
    reserved = {}
    for (disk, *_), amount in by_copy.items():
        if disk is not None:
            reserved[disk] = reserved.get(disk, 0) + amount
    return reserved, rows, unresolved


class DestinationCheck(BaseModel):
    client_id: str
    destination_id: str


class RequestStorage:
    def __init__(self, setup, workspace):
        self.setup = setup
        self.workspace = workspace
        self.previous = {}
        self.lock = threading.Lock()

    def verify_destination(self, client_id: str, destination_id: str) -> None:
        if not destination_id:
            raise ValueError("Choose a configured Download Folder.")
        board = self.snapshot(client_id, destination_id=destination_id)
        destination = next(d for d in board["destinations"] if d["id"] == destination_id)
        if destination["verified"]:
            return
        answer = self.setup.for_client(board["client_id"]).folder(
            FolderSetup(
                local=destination["local_path"],
                client_path=destination["client_path"],
                purpose="download",
            ),
            probe=True,
        )
        if not answer.get("verification"):
            raise ValueError("The Torrent Client could not verify this Download Folder.")

    def snapshot(self, client_id="", category=None, destination_id=""):
        settings = self.setup.settings
        clients = [{"id": p.id, "name": p.name} for p in settings.client_profiles if p.enabled]
        client_id = client_id or settings.default_client_id
        if client_id not in {c["id"] for c in clients}:
            raise ValueError("Unknown or disabled Torrent Client.")
        setup = self.setup.for_client(client_id)
        mapper = PathMapper(setup.settings.path_mappings)
        folders = setup.settings.download_folders
        default = setup.download_folder(category)
        paths = sorted({p for p in (folders.default, *folders.by_category.values()) if p})
        profile = setup.settings.profile()
        remote = self.workspace.remote
        disks, options, aliases = {}, [], {}
        selected = None

        def record(key, path, space, source, measured_at, stale):
            disk = disks.get(key)
            if disk is None or (disk["stale"] and not stale):
                disk = disks[key] = {
                    "id": key,
                    "folders": disk["folders"] if disk else [],
                    "total_bytes": space.total,
                    "free_bytes": space.free,
                    "margin_bytes": space.margin,
                    "source": source,
                    "measured_at": measured_at,
                    "stale": stale,
                }
            if path not in disk["folders"]:
                disk["folders"].append(path)

        for path in paths:
            client_path = mapper.to_qbit(path)
            option_id = storage_id(client_id, path)
            if option_id == destination_id if destination_id else Path(path) == default:
                selected = option_id
            verified = False
            verify_on_accept = False
            reading = None
            source = "mounted-filesystem"
            cache_key = (client_id, profile.host, path, client_path, remote.fingerprint(client_id))
            try:
                # Never create the temporary torrent/file probe on a GET request.
                checked = setup.folder(
                    FolderSetup(local=path, client_path=client_path), probe=False
                )
                verified_mapping = bool(checked.get("verification"))
                if verified_mapping or (
                    checked.get("readable") and client_id not in remote.profiles
                ):
                    local = Path(checked["local"])
                    reading = str(local.stat().st_dev), usage(local)
                    verified = verified_mapping
                    verify_on_accept = not verified_mapping
            except Exception:
                log.debug("Unable to confirm mounted Request destination", exc_info=True)
            if not reading and client_id in remote.checked:
                try:
                    reading = remote.path_for(client_id, client_path).disk_usage()
                    source = "sftp-statvfs"
                    verified = True
                except Exception:
                    log.debug("Unable to measure remote Request destination", exc_info=True)
            with self.lock:
                if reading:
                    key, space = reading
                    stored = (key, space, source, time.time())
                    if verified:
                        self.previous[cache_key] = stored
                else:
                    stored = self.previous.get(cache_key)
            key = None
            if stored:
                key, space, source, measured_at = stored
                record(key, path, space, source, measured_at, not reading)
                if verified:
                    aliases[(client_id, client_path)] = key
                    aliases[(client_id, path)] = key
            options.append(
                {
                    "id": option_id,
                    "local_path": path,
                    "client_path": client_path,
                    "disk_id": key,
                    "verified": verified,
                    "verify_on_accept": verify_on_accept,
                }
            )
        library_paths = {str(f.path) for f in setup.settings.library_folders}
        unavailable = []
        for path in sorted(library_paths):
            if any(path in disk["folders"] for disk in disks.values()):
                continue
            try:
                local = setup.path_under_root(path)
                record(
                    str(local.stat().st_dev),
                    path,
                    usage(local),
                    "mounted-filesystem",
                    time.time(),
                    False,
                )
            except (ValueError, OSError):
                unavailable.append(path)

        if destination_id and selected is None:
            raise ValueError("Unknown destination for this Torrent Client.")

        def disk_for(identifier, folder):
            known = aliases.get((identifier, folder))
            if known is not None:
                return known
            try:
                self.workspace.transfer_accessible(identifier, folder)
                target = remote.path_for(identifier, folder)
                if identifier in remote.profiles:
                    return target.disk_usage()[0]
                return str(target.stat().st_dev)
            except Exception:
                return None

        reserved, transfers, unresolved = reservations(self.workspace.transfers.list(), disk_for)
        for disk in disks.values():
            hold = reserved.get(disk["id"], 0)
            disk["folder_roles"] = {
                path: {"library": path in library_paths, "download": path in paths}
                for path in disk["folders"]
            }
            disk["reserved_bytes"] = hold
            disk["available_bytes"] = (
                None if unresolved else max(0, disk["free_bytes"] - disk["margin_bytes"] - hold)
            )
        complete = bool(disks) and not unavailable and all(o["verified"] for o in options)
        return {
            "client_id": client_id,
            "clients": clients,
            "unavailable_folders": unavailable,
            "free_bytes": sum(d["free_bytes"] for d in disks.values()) if complete else None,
            "selected_id": selected,
            "destinations": options,
            "disks": list(disks.values()),
            "transfers": transfers,
            "total_bytes": sum(d["total_bytes"] for d in disks.values()) if complete else None,
            "available_bytes": sum(d["available_bytes"] for d in disks.values())
            if complete and not unresolved
            else None,
        }


def request_storage_routes(app: FastAPI, setup, workspace):
    storage = app.state.request_storage = RequestStorage(setup, workspace)

    @app.get("/api/requests/storage-options")
    @needs(Permission.APPROVE)
    def storage_options(client_id: str = "", category: int | None = None, destination_id: str = ""):
        try:
            return storage.snapshot(client_id, category, destination_id)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error

    @app.post("/api/requests/storage-options/verify")
    @needs(Permission.APPROVE)
    def verify_destination(body: DestinationCheck):
        try:
            storage.verify_destination(body.client_id, body.destination_id)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        return {"verified": True}
