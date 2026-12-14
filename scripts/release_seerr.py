"""Case-owned native Jellyseerr and Ombi data for a repeat import on the private release network."""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

import arr_sandbox
import httpx
import release_sandbox as sandbox
from release_completion_client import checked

APPS = {"seerr": "jellyseerr", "ombi": "ombi"}


def change_source(config: Path, app: str) -> None:
    db = config / ("db/db.sqlite3" if app == "jellyseerr" else "Ombi.db")
    if not db.is_file() or db.resolve() != db:
        raise ValueError("Use the disposable source's initialized database")
    with closing(sqlite3.connect(f"{db.as_uri()}?mode=rw", uri=True)) as conn, conn:
        if app == "jellyseerr":
            alice = conn.execute(
                "UPDATE user SET username=?,movieQuotaLimit=9 WHERE email=? RETURNING id",
                ("Alice upstream", "alice@example.test"),
            ).fetchone()
            if not alice:
                raise ValueError("The initial Jellyseerr user is missing")
            admin = conn.execute("SELECT id FROM user WHERE email='admin@example.test'").fetchone()[
                0
            ]
            updated = conn.execute(
                "UPDATE media_request SET status=2,modifiedById=? WHERE requestedById=? "
                "AND mediaId IN (SELECT id FROM media WHERE tmdbId=603) AND status=1",
                (admin, alice[0]),
            )
            if updated.rowcount != 1:
                raise ValueError("Expected one pending Jellyseerr request")
            dana = arr_sandbox.jellyseerr_user(conn, "dana")
            arr_sandbox.jellyseerr_request(conn, 680, "movie", dana, 1, admin)
        elif app == "ombi":
            alice = conn.execute("UPDATE AspNetUsers SET Alias='Alice upstream' WHERE Id='u-alice'")
            updated = conn.execute(
                "UPDATE MovieRequests SET Approved=1 WHERE RequestedUserId='u-alice' "
                "AND TheMovieDbId=603 AND Approved=0"
            )
            if alice.rowcount != 1 or updated.rowcount != 1:
                raise ValueError("Expected one Ombi user and pending request")
            arr_sandbox.ombi_user(conn, "dana")
            arr_sandbox.ombi_movie(conn, 680, "u-dana", 0)
        else:
            raise ValueError("Unknown L8 source")


class Native:
    def __init__(self, case: Path, app: str, cid: str, mounts: dict[str, Path]):
        self.case, self.app, self.cid, self.mounts = case, app, cid, mounts
        self.role = "l8-" + app
        self.config = case / "config" / app
        self.port = arr_sandbox.APPS[app][1]
        self.url = f"http://{sandbox.name(self.role)}:{self.port}"

    def spec(self) -> dict:
        spec = checked(self.cid, self.role, self.mounts)
        if spec["Id"] != self.cid:
            raise ValueError("The disposable import source changed identity")
        return spec

    @property
    def key(self) -> str:
        value = arr_sandbox.api_key(self.case, self.app)
        if not value:
            raise ValueError("The disposable source has no API key")
        return value

    def seed(self, *, second: bool) -> None:
        if not self.spec()["State"]["Running"]:
            raise ValueError("Expected a running case-owned import source")
        sandbox.run("docker", "stop", self.cid)
        try:
            if self.spec()["State"]["Running"]:
                raise RuntimeError("The import source did not stop before fixture seeding")
            if second:
                change_source(self.config, self.app)
            elif self.app == "jellyseerr":
                arr_sandbox.seed_jellyseerr_config(self.config)
            else:
                arr_sandbox.seed_ombi_config(self.config)
        finally:
            sandbox.run("docker", "start", self.cid)
            sandbox.wait([self.app], instances={self.app: self.role})

    def stage2(self) -> dict:
        self.seed(second=True)
        return self.snapshot()

    def snapshot(self) -> dict:
        """Read a small native source through its actual API. Omit keys, email and raw responses."""
        spec = self.spec()
        if not spec["State"]["Running"]:
            raise ValueError("The import source is stopped")
        host = spec["NetworkSettings"]["Networks"][sandbox.NETWORK]["IPAddress"]
        seerr = self.app == "jellyseerr"
        header = "X-Api-Key" if seerr else "ApiKey"
        with httpx.Client(
            base_url=f"http://{host}:{self.port}/api/v1/",
            headers={header: self.key},
            trust_env=False,
            timeout=15,
        ) as api:

            def get(path: str):
                return api.get(path).raise_for_status().json()

            if seerr:
                if not get("status").get("version"):
                    raise ValueError("The native Jellyseerr version is missing")
                users = []
                for user in get("user?take=100&skip=0")["results"]:
                    quota = get(f"user/{user['id']}/quota")["movie"]
                    users.append(
                        {
                            "id": str(user["id"]),
                            "name": user.get("displayName") or user["username"],
                            "requests_per_week": quota["limit"] if quota.get("days") == 7 else None,
                        }
                    )
                requests = [
                    {
                        "id": str(r["id"]),
                        "user": str(r["requestedBy"]["id"]),
                        "kind": r["type"],
                        "tmdb": str(r["media"]["tmdbId"]),
                        "seasons": [s["seasonNumber"] for s in r.get("seasons") or ()],
                        "state": "pending" if r["status"] == 1 else "other",
                    }
                    for r in get("request?take=100&skip=0&filter=all")["results"]
                ]
            else:
                users = [
                    {
                        "id": str(u["id"]),
                        "name": u.get("alias") or u["userName"],
                        "requests_per_week": None,
                    }
                    for u in get("Identity/Users")
                ]
                requests = [
                    {
                        "id": str(r["id"]),
                        "user": str(r["requestedUserId"]),
                        "kind": "movie",
                        "tmdb": str(r["theMovieDbId"]),
                        "seasons": [],
                        "state": "other"
                        if r.get("approved") or r.get("denied") or r.get("available")
                        else "pending",
                    }
                    for r in get("Request/movie")
                ]
        return {"users": users, "requests": requests}


@contextmanager
def source(case: Path, kind: str) -> Iterator[Native]:
    cases = Path(os.environ["TL_REL_DATA"]).resolve() / "scenarios"
    if kind not in APPS or case != case.resolve() or case.parent != cases or not case.is_dir():
        raise ValueError("Use a fresh direct child of the release scenarios directory")
    app = APPS[kind]
    network = json.loads(sandbox.run("docker", "network", "inspect", sandbox.NETWORK))[0]
    if not network["Internal"] or network["Labels"].get("tl.throwaway") != "release-beta52":
        raise ValueError("The source requires the labelled internal release network")
    config = case / "config" / app
    runtime = sandbox.runtime_mounts(case, app)
    if any(p != p.resolve() for p in (config, *runtime.values())):
        raise ValueError("Use only this case's own source mounts")
    config.mkdir(parents=True, exist_ok=False)
    for path in runtime.values():
        path.mkdir(parents=True, exist_ok=False)
        path.chmod(0o1777)
    role = "l8-" + app
    cid = sandbox.run(*sandbox.command(app, case, instance=role))
    mounts = {"/app/config" if kind == "seerr" else "/config": config, **runtime}
    native = Native(case, app, cid, mounts)
    try:
        native.spec()
        sandbox.wait([app], instances={app: role})
        native.seed(second=False)
        yield native
    finally:
        native.spec()
        sandbox.run("docker", "rm", "-f", cid)
