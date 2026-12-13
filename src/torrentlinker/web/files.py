"""Fichiers routes: the Corbeille and the operation journal (ADR-0029). Owner only for now."""

from __future__ import annotations

import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, Field

from torrentlinker.accounts import Actor, Permission
from torrentlinker.disk_health import alert as health_alert
from torrentlinker.disk_health import disk_health, scrutiny
from torrentlinker.disk_report import disk_cards, place
from torrentlinker.file_storage import FileStorage, StorageError
from torrentlinker.file_tasks import Tasks, listing
from torrentlinker.orphans import orphans
from torrentlinker.web.permissions import needs


class TrashPath(BaseModel):
    path: str = Field(max_length=4096)
    override: bool = False  # this one action, in a folder a connected Sonarr or Radarr manages


class Emptying(BaseModel):
    confirm: bool = False
    disk: str = Field(default="", max_length=40)


class Placement(BaseModel):
    size: int = Field(ge=0)
    together_with: str = Field(default="", max_length=4096)


class Scrutiny(BaseModel):
    url: str = Field(default="", max_length=300)


class Operation(BaseModel):
    kind: str = Field(pattern="^(move|copy|rename|mkdir|trash)$")
    items: list[dict[str, str]] = Field(min_length=1, max_length=500)
    conflict: str = Field(default="skip", pattern="^(skip|replace|rename|keep-one)$")
    override: bool = False  # this one action, in a folder a connected Sonarr or Radarr manages


class Rebalancing(BaseModel):
    target: str = Field(default="", max_length=4096)
    paths: list[str] = Field(min_length=1, max_length=500)


class OrphanPaths(BaseModel):
    paths: list[str] = Field(min_length=1, max_length=500)


class Retention(BaseModel):
    days: int = Field(ge=1, le=365)


def file_routes(
    app: FastAPI,
    storage: FileStorage,
    folders=lambda: ([], []),
    films=None,
    notice=None,
    followed=lambda old, new: None,
    annotate=lambda folder, entries: None,
    seeds=lambda path: [],
    client_of=lambda client_id: None,
    rebalance=None,
    link_root_of=lambda client_id: "",
    used_files=None,
) -> None:
    """`folders` gives the Library and Download Folders; `films(path)` counts a folder's films."""
    app.state.file_storage = storage

    def granted(actor: Actor) -> list[Path]:
        """The folders an actor may touch: every storage root for the Owner, the Member's
        granted Library Folders (or all Library Folders when none is named) otherwise."""
        if actor.owner:
            return list(storage.roots)
        library = folders()[0]
        if actor.folders is None:
            return list(library)
        return [f for f in library if str(f) in actor.folders]

    def within(actor: Actor):
        def allowed(path: Path) -> bool:
            if not path.is_absolute() or ".." in path.parts:
                return False
            current = actor
            if not actor.owner:
                accounts = app.state.accounts
                current = (
                    accounts.viewer_actor(actor.account, actor.viewer, actor.screen)
                    if actor.viewer
                    else accounts.actor(actor.account)
                )
            return bool(
                current
                and current.holds(Permission.MANAGE_FILES)
                and any(path.is_relative_to(f) for f in granted(current))
            )

        return allowed

    def who(request: Request) -> str:
        actor = request.state.actor
        return actor.viewer or actor.account

    def refuse(error: StorageError) -> HTTPException:
        return HTTPException(409, str(error))

    @app.get("/api/files/trash")
    @needs(Permission.MANAGE_FILES)
    def trash_listing(request: Request) -> dict:
        actor = request.state.actor
        found = storage.listing()
        if not actor.owner:
            ok = within(actor)
            for disk in found["disks"]:
                disk["items"] = [i for i in disk["items"] if ok(Path(i["from"]))]
        found["owner"] = actor.owner
        return found

    @app.post("/api/files/trash")
    @needs(Permission.MANAGE_FILES)
    def trash(body: TrashPath, request: Request) -> dict:
        try:
            if not within(request.state.actor)(Path(body.path)):
                raise StorageError("You may only trash files in your granted folders.")
            storage.refuse_owned(body.path, override=body.override)
            with storage.mutations:
                if seeds(Path(body.path)):
                    raise StorageError("Use an Explorer trash task for files used by a torrent.")
                return storage.trash(Path(body.path), who(request))
        except StorageError as error:
            raise refuse(error) from error

    @app.post("/api/files/trash/{identifier}/restore")
    @needs(Permission.MANAGE_FILES)
    def restore(identifier: str, request: Request) -> dict:
        try:
            if not within(request.state.actor)(Path(storage._row(identifier)["original"])):
                raise StorageError("This item did not come from your granted folders.")
            return {"restored": storage.restore(identifier, who(request))}
        except StorageError as error:
            raise refuse(error) from error

    @app.post("/api/files/trash/empty")
    def empty(body: Emptying, request: Request) -> dict:
        if not body.confirm:
            raise HTTPException(400, "Emptying the trash deletes its data for good: confirm it.")
        try:
            return {"deleted": storage.empty(who(request), body.disk or None)}
        except StorageError as error:
            raise refuse(error) from error

    @app.post("/api/files/trash/retention")
    def retention(body: Retention) -> dict:
        storage.set_retention_days(body.days)
        return {"retention_days": storage.retention_days()}

    @app.get("/api/files/journal")
    def journal() -> dict:
        return {"operations": storage.journal()}

    @app.post("/api/files/journal/{identifier}/undo")
    def undo(identifier: str, request: Request) -> dict:
        try:
            return {
                "restored": tasks.undo_operation(
                    identifier, who(request), allowed=within(request.state.actor)
                )
            }
        except StorageError as error:
            raise refuse(error) from error

    tasks = Tasks(
        storage, followed=followed, seeds=seeds, client_of=client_of, link_root_of=link_root_of
    )
    app.state.file_tasks = tasks

    @app.get("/api/files/browse")
    @needs(Permission.MANAGE_FILES)
    def browse(request: Request, path: str = "") -> dict:
        actor = request.state.actor
        if not path:
            return {"path": "", "roots": [str(r) for r in granted(actor)], "entries": []}
        try:
            target = Path(path)
            if not within(actor)(target):
                raise StorageError("You may only browse your granted folders.")
            entries = listing(storage, target)
            annotate(target, entries)
            return {"path": str(target), "entries": entries}
        except StorageError as error:
            raise refuse(error) from error
        except OSError as error:
            raise HTTPException(404, error.strerror or str(error)) from error

    @app.post("/api/files/tasks", status_code=202)
    @needs(Permission.MANAGE_FILES)
    def run(body: Operation, request: Request) -> dict:
        try:
            return tasks.submit(
                body.kind, body.items, who(request), body.conflict,
                allowed=within(request.state.actor), override=body.override,
            )  # fmt: skip
        except StorageError as error:
            raise refuse(error) from error

    @app.get("/api/files/tasks")
    @needs(Permission.MANAGE_FILES)
    def queue(request: Request) -> dict:
        actor = request.state.actor
        mine = [t for t in tasks.snapshot() if actor.owner or t["actor"] == who(request)]
        return {"tasks": mine, "owner": actor.owner}

    @app.post("/api/files/tasks/{identifier}/cancel")
    @needs(Permission.MANAGE_FILES)
    def cancel(identifier: str, request: Request) -> dict:
        found = tasks.tasks.get(identifier)
        if found is None or not (request.state.actor.owner or found["actor"] == who(request)):
            raise HTTPException(404, "Unknown task.")
        tasks.cancel(identifier)
        return {"ok": True}

    @app.post("/api/files/tasks/{identifier}/undo/{index}")
    @needs(Permission.MANAGE_FILES)
    def undo_item(identifier: str, index: int, request: Request) -> dict:
        found = tasks.tasks.get(identifier)
        if found is not None and not (request.state.actor.owner or found["actor"] == who(request)):
            raise HTTPException(404, "Unknown task.")
        try:
            return {
                "restored": tasks.undo(
                    identifier, index, who(request), allowed=within(request.state.actor)
                )
            }
        except (StorageError, KeyError, IndexError) as error:
            raise HTTPException(409, str(error) or "Unknown task.") from error

    def orphan_rows() -> list[dict]:
        """Every file in a Download Folder no torrent of any client uses (#263). A client that
        does not answer stops the listing: its files would pass for free."""
        if used_files is None:
            raise StorageError("Aucun client ne dit quels fichiers il utilise.")
        return orphans(folders()[1], used_files())

    @app.get("/api/files/orphans")  # no declaration: the Owner's alone
    def orphan_listing(request: Request) -> dict:
        if not request.state.actor.owner:
            raise HTTPException(403, "Only the Owner may review orphaned files.")
        try:
            rows = orphan_rows()
        except StorageError as error:
            raise refuse(error) from error
        return {"orphans": rows, "count": len(rows), "size": sum(r["size"] for r in rows)}

    @app.post("/api/files/orphans/trash", status_code=202)  # no declaration: the Owner's alone
    def orphan_trash(body: OrphanPaths, request: Request) -> dict:
        """Send orphans to the Corbeille as a Tâche; a path that is no orphan now is refused."""
        if not request.state.actor.owner:
            raise HTTPException(403, "Only the Owner may trash orphaned files.")
        try:
            known = {r["path"] for r in orphan_rows()}
            if stray := [p for p in body.paths if p not in known]:
                raise StorageError(f"Ce n'est pas un fichier orphelin : {stray[0]}")
            return tasks.submit(
                "trash", [{"from": p} for p in body.paths], who(request),
                allowed=within(request.state.actor), label="Fichiers orphelins",
            )  # fmt: skip
        except StorageError as error:
            raise refuse(error) from error

    seen: dict[str, tuple[float, dict]] = {}

    def health(roots: list[Path]) -> dict:
        """Read at most every ten minutes: smartctl wakes a sleeping disk."""
        key = str(roots[0])
        if key in seen and time.monotonic() - seen[key][0] < 600:
            return seen[key][1]
        found = disk_health(roots, scrutiny_url=storage.scrutiny_url())
        seen[key] = (time.monotonic(), found)
        if (why := health_alert(found)) and notice is not None:
            notice("disk", f"Disk alert: {roots[0]}", "failing", why, f"disk:{key}:{why}")
        return found

    def cards() -> dict:
        library, downloads = folders()
        report = disk_cards(storage, library, downloads, films or (lambda _: 0), health=health)
        report["scrutiny_url"] = storage.scrutiny_url()
        return report

    @app.post("/api/files/disks/scrutiny")
    def save_scrutiny(body: Scrutiny) -> dict:
        try:
            storage.set_scrutiny_url(body.url)
        except StorageError as error:
            raise refuse(error) from error
        seen.clear()
        return {"scrutiny_url": storage.scrutiny_url()}

    @app.post("/api/files/disks/scrutiny/test")
    def test_scrutiny(body: Scrutiny) -> dict:
        import httpx

        try:
            known = scrutiny(body.url)
        except (httpx.HTTPError, ValueError, OSError) as error:
            raise HTTPException(409, f"Scrutiny does not answer: {error}") from error
        return {"disks": sorted(known)}

    @app.get("/api/files/disks")
    def disks() -> dict:
        return cards()

    @app.get("/api/files/rebalance")
    def rebalance_proposal() -> dict:
        if rebalance is None:
            return {"state": "balanced", "sources": []}
        return rebalance(cards()["disks"])

    @app.post("/api/files/rebalance/apply", status_code=202)
    def rebalance_apply(body: Rebalancing, request: Request) -> dict:
        """Queue the ticked films as moves; the paths are checked against a fresh proposal."""
        from torrentlinker.rebalance import destination

        found = rebalance(cards()["disks"]) if rebalance else {}
        if found.get("state") != "proposal":
            raise HTTPException(409, "There is nothing to rebalance now.")
        if body.target and body.target != found["target"]["folder"]:
            raise HTTPException(409, "The destination changed. Review the new proposal.")
        try:
            folder, paths = destination(found, body.paths)
            if not paths:
                raise HTTPException(409, "None of these films is part of the proposal.")
            task = tasks.submit(
                "move", [{"from": p, "to": folder, "rebalance": "1"} for p in paths], who(request)
            )
        except StorageError as error:
            raise refuse(error) from error
        return {"task": task["id"], "queued": len(paths)}

    @app.post("/api/files/disks/placement")
    def placement(body: Placement) -> dict:
        together = Path(body.together_with) if body.together_with else None
        return place(cards()["disks"], body.size, together)
