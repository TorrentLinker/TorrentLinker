"""Fresh L11 clients and native readbacks of piece verification and downloaded payload."""

from __future__ import annotations

import base64
import json
import os
import re
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import httpx
import release_sandbox as sandbox

KINDS = {"transmission": 9091, "qbittorrent": 8080, "deluge": 8112}


def transmission_snapshot(rpc: Callable) -> dict:
    session = rpc("session-stats")["current-stats"]["downloadedBytes"]
    rows = rpc(
        "torrent-get",
        fields=[
            "hashString",
            "name",
            "files",
            "downloadDir",
            "pieces",
            "pieceCount",
            "downloadedEver",
            "status",
            "addedDate",
            "doneDate",
        ],
    )["torrents"]
    torrents = {}
    for row in rows:
        count = row["pieceCount"]
        bits = base64.b64decode(row["pieces"], validate=True)
        if len(bits) * 8 < count:
            raise ValueError("Incomplete native Transmission piece bitfield")
        have = sum(bool(bits[i // 8] & (0x80 >> (i % 8))) for i in range(count))
        torrents[row["hashString"]] = {
            "name": row["name"],
            "files": {f["name"]: f["length"] for f in row["files"]},
            "save_path": row["downloadDir"],
            "pieces_have": have,
            "pieces_total": count,
            "downloaded": row["downloadedEver"],
            "added_at": row["addedDate"],
            "completed_at": row["doneDate"],
            "seeding": row["status"] == 6,
        }
    return {"session_downloaded": session, "torrents": torrents}


def qbit_snapshot(http: httpx.Client) -> dict:
    def get(path: str, **params: str):
        return http.get("/api/v2/" + path, params=params).raise_for_status().json()

    session = get("transfer/info")["dl_info_data"]
    torrents = {}
    for row in get("torrents/info"):
        h = row["hash"]
        files = get("torrents/files", hash=h)
        pieces = get("torrents/pieceStates", hash=h)
        torrents[h] = {
            "name": row["name"],
            "files": {f["name"]: f["size"] for f in files},
            "save_path": row["save_path"],
            "pieces_have": pieces.count(2),
            "pieces_total": len(pieces),
            "downloaded": row["downloaded"],
            "added_at": row["added_on"],
            "completed_at": row["completion_on"],
            "seeding": row["state"] in ("uploading", "stalledUP", "forcedUP"),
        }
    return {"session_downloaded": session, "torrents": torrents}


def deluge_snapshot(rpc: Callable) -> dict:
    metric = "net.recv_payload_bytes"
    session = rpc("core.get_session_status", [metric])[metric]
    rows = rpc(
        "core.get_torrents_status",
        {},
        [
            "name",
            "files",
            "save_path",
            "pieces",
            "num_pieces",
            "all_time_download",
            "state",
            "progress",
            "time_added",
            "completed_time",
        ],
    )
    torrents = {}
    for h, row in rows.items():
        total = row["num_pieces"]
        pieces = row["pieces"]
        # Deluge returns None for a seed with every piece. Require its independent completion state.
        have = pieces.count(3) if pieces is not None else None
        if pieces is None and total and row["progress"] == 100:
            have = total
        torrents[h] = {
            "name": row["name"],
            "files": {f["path"]: f["size"] for f in row["files"]},
            "save_path": row["save_path"],
            "pieces_have": have,
            "pieces_total": total,
            "downloaded": row["all_time_download"],
            "added_at": row["time_added"],
            "completed_at": row["completed_time"],
            "seeding": row["state"] == "Seeding",
        }
    return {"session_downloaded": session, "torrents": torrents}


def checked(container: str, role: str, expected: dict[str, Path]) -> dict:
    spec = json.loads(sandbox.run("docker", "inspect", container))[0]
    mounts = {m["Destination"]: (m["Type"], Path(m["Source"])) for m in spec["Mounts"]}
    if (
        spec["Name"] != "/" + sandbox.name(role)
        or spec["Config"]["Labels"].get("tl.throwaway") != "release-beta52"
        or spec["HostConfig"]["PortBindings"]
        or set(spec["NetworkSettings"]["Networks"]) != {sandbox.NETWORK}
        or any(
            mounts.get(target) != ("bind", path) or path != path.resolve()
            for target, path in expected.items()
        )
    ):
        raise ValueError(f"{role} does not match the isolated L11 scenario")
    return spec


class Native:
    def __init__(self, case: Path, kind: str, role: str, host: str, http: httpx.Client):
        self.case, self.kind, self.role, self.host, self.http = case, kind, role, host, http
        self.url = f"http://{sandbox.name(role)}:{KINDS[kind]}"

    def configure(self, owner, *, app_role: str = "l11-tl") -> dict:
        if not re.fullmatch(r"l11-(?:[a-z0-9]+-)*tl", app_role):
            raise ValueError("Unexpected L11 application role")
        config = sandbox.folders(self.case)
        spec = checked(
            sandbox.name(app_role), app_role, {"/config": config["tl"], "/data": config["data"]}
        )
        app_host = spec["NetworkSettings"]["Networks"][sandbox.NETWORK]["IPAddress"]
        if str(owner.http.base_url).rstrip("/") != f"http://{app_host}:8787":
            raise ValueError("Use the configured L11 application's Owner session")
        payload = {"client": self.kind, "host": self.url}
        if self.kind == "deluge":
            payload["password"] = "deluge"  # the unmodified synthetic image password
        owner.post("/api/setup/client", payload)
        return owner.post(
            "/api/setup/folder",
            {
                "purpose": "download",
                "local": "/data/complete",
                "client_path": "/downloads/complete",
            },
        )

    def deluge(self, method: str, *args: object):
        result = (
            self.http.post("/json", json={"method": method, "params": args, "id": 1})
            .raise_for_status()
            .json()
        )
        if result["error"]:
            raise RuntimeError(f"The L11 Deluge read failed: {method}")
        return result["result"]

    def snapshot(self) -> dict:
        if self.kind == "transmission":

            def rpc(method: str, **kwargs):
                reply = sandbox.rpc(self.host, method, **kwargs)
                if reply["result"] != "success":
                    raise RuntimeError(f"Native Transmission read failed: {method}")
                return reply["arguments"]

            return transmission_snapshot(rpc)
        if self.kind == "qbittorrent":
            return qbit_snapshot(self.http)
        return deluge_snapshot(self.deluge)


@contextmanager
def client(case: Path, kind: str, *, role: str | None = None) -> Iterator[Native]:
    role = role or f"l11-{kind}"
    case = case.resolve()
    cases = Path(os.environ["TL_REL_DATA"]).resolve() / "scenarios"
    if (
        kind not in KINDS
        or not re.fullmatch(r"l11-(?:[a-z0-9]+-)*" + re.escape(kind), role)
        or case.parent != cases
    ):
        raise ValueError("The L11 downloader must be owned by this release scenario")
    net = json.loads(sandbox.run("docker", "network", "inspect", sandbox.NETWORK))[0]
    if not net["Internal"] or net["Labels"].get("tl.throwaway") != "release-beta52":
        raise ValueError("L11 requires the private release network")
    dirs = sandbox.folders(case)
    mounts = {
        "/config": dirs[kind],
        "/downloads": dirs["data"],
        **sandbox.runtime_mounts(case, kind),
    }
    if any(not p.is_dir() or p != p.resolve() for p in mounts.values()):
        raise ValueError("Prepare local L11 client folders before starting it")
    cmd = sandbox.command(kind, case, instance=role)
    cmd.insert(2, "--pull=never")
    cid = sandbox.run(*cmd)
    try:
        spec = checked(cid, role, mounts)
        host = spec["NetworkSettings"]["Networks"][sandbox.NETWORK]["IPAddress"]
        sandbox.wait([kind], instances={kind: role})
        address = f"http://{host}:{KINDS[kind]}"
        if kind == "deluge":
            sandbox.run(sys.executable, str(sandbox.ROOT / "scripts/deluge_sandbox.py"), address)
        with httpx.Client(base_url=address, trust_env=False, timeout=30) as http:
            connection = Native(case, kind, role, host, http)
            if kind == "deluge" and not connection.deluge("auth.login", "deluge"):
                raise RuntimeError("The L11 Deluge session was refused")
            yield connection
    finally:
        if checked(cid, role, mounts)["Id"] == cid:
            sandbox.run("docker", "rm", "-f", cid)
