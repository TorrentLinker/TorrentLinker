"""Configure release-sandbox Sonarr and Radarr through their native APIs."""

from __future__ import annotations

import json
from collections.abc import Callable, Collection
from pathlib import Path

import arr_sandbox
import httpx
import release_sandbox as sandbox


def configure_api(
    api: httpx.Client, roots: Collection[str], category_field: str, category: str, downloader: str
) -> int:
    existing = {r["path"] for r in api.get("rootfolder").raise_for_status().json()}
    for root in roots:
        if root not in existing:
            api.post("rootfolder", json={"path": root}).raise_for_status()

    clients = api.get("downloadclient").raise_for_status().json()
    client = next((c for c in clients if c["name"] == "Release Transmission"), None)
    new = client is None
    if client is None:
        schemas = api.get("downloadclient/schema").raise_for_status().json()
        client = next(c for c in schemas if c["implementation"] == "Transmission")
    if client["implementation"] != "Transmission":
        raise ValueError("Release Transmission has a different implementation")
    fields = {f["name"]: f for f in client["fields"]}
    desired = {"host": sandbox.name(downloader), category_field: category}
    if new or not client["enable"] or any(fields[k].get("value") != v for k, v in desired.items()):
        for key, value in desired.items():
            fields[key]["value"] = value
        body = {**client, "name": "Release Transmission", "enable": True}
        if new:
            api.post("downloadclient", json=body).raise_for_status()
        else:
            api.put(f"downloadclient/{client['id']}", json=body).raise_for_status()
    profiles = api.get("qualityprofile").raise_for_status().json()
    return int(next(p["id"] for p in profiles if p["name"] == "Any"))


def seed_instance(
    base: Path,
    app: str,
    role: str,
    downloader: str,
    roots: Collection[str],
    category_field: str,
    category: str,
    seed_metadata: Callable[[Path, int], None],
) -> None:
    instances = sandbox.containers()
    if any(sandbox.name(r) not in instances for r in (role, downloader)):
        raise SystemExit(f"Start the release sandbox {app} and downloader before seeding")
    spec = json.loads(sandbox.run("docker", "inspect", sandbox.name(role)))[0]
    mounts = {m["Destination"]: Path(m["Source"]) for m in spec["Mounts"]}
    dirs = sandbox.folders(base)
    if (
        mounts.get("/config") != dirs[app].resolve()
        or mounts.get("/data") != dirs["data"].resolve()
    ):
        raise SystemExit(f"{app}'s config or library does not belong to this sandbox")
    if set(spec["NetworkSettings"]["Networks"]) != {sandbox.NETWORK}:
        raise SystemExit(f"{app} must run on the private release network alone")
    key = arr_sandbox.api_key(base, app)
    if not key:
        raise SystemExit(f"{app} has not created its sandbox API key")
    for root in roots:
        (dirs["data"] / Path(root).relative_to("/data")).mkdir(parents=True, exist_ok=True)
    _, port, prefix = arr_sandbox.APPS[app]
    with httpx.Client(
        base_url=f"http://{sandbox.ip(role)}:{port}{prefix}/",
        headers={"X-Api-Key": key},
        trust_env=False,
        timeout=30,
    ) as api:
        profile = configure_api(api, roots, category_field, category, downloader)
    sandbox.run("docker", "stop", sandbox.name(role))
    try:
        seed_metadata(mounts["/config"] / f"{app}.db", profile)
    finally:
        sandbox.run("docker", "start", sandbox.name(role))
        sandbox.wait([app], instances={app: role})
