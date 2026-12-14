"""Fresh ntfy, Gotify and generic JSON receivers on the release sandbox's internal network."""

from __future__ import annotations

import json
import os
import secrets
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Any

import httpx
import release_sandbox as sandbox
import release_webhook
from release_completion_client import checked

ROLES = {"ntfy": "ntfy", "gotify": "gotify", "json": "webhook"}
TOPIC = "release-l14"


class Receiver:
    def __init__(self, case: Path, role: str, cid: str, mounts: dict[str, Path]):
        self.case, self.role, self.cid, self.mounts = case, role, cid, mounts
        self.name = "l14-" + role
        self.port = sandbox.PROBES[role][1]

    def spec(self) -> dict:
        info = checked(self.cid, self.name, self.mounts)
        if info["Id"] != self.cid:
            raise ValueError(f"{self.name} changed identity")
        return info

    def origin(self, *, native: bool = False) -> str:
        host = sandbox.name(self.name)
        if native:
            info = self.spec()
            if not info["State"]["Running"]:
                raise ValueError(f"{self.name} is stopped")
            host = info["NetworkSettings"]["Networks"][sandbox.NETWORK]["IPAddress"]
        return f"http://{host}:{self.port}"


class Receivers:
    def __init__(self, endpoints: dict[str, Receiver], password: str):
        self.endpoints = endpoints
        with httpx.Client(
            base_url=endpoints["gotify"].origin(native=True),
            auth=("release", password),
            trust_env=False,
            timeout=10,
        ) as admin:
            app = admin.post("/application", json={"name": "TorrentLinker release"})
            app.raise_for_status()
            client = admin.post("/client", json={"name": "Release evidence"})
            client.raise_for_status()
        self._app_id = app.json()["id"]
        self._send_token = app.json()["token"]
        self._read_token = client.json()["token"]

    def url(self, fmt: str, *, native: bool = False) -> str:
        origin = self.endpoints[fmt].origin(native=native)
        if fmt == "gotify":
            return origin + "/message?token=" + self._send_token
        if fmt == "ntfy":
            return origin + "/" + TOPIC
        return origin + release_webhook.PATH

    def snapshot(self, fmt: str) -> list[dict[str, Any]]:
        receiver = self.endpoints[fmt]
        if fmt == "json":
            receiver.spec()
            return release_webhook.receipts(receiver.case)
        with httpx.Client(
            base_url=receiver.origin(native=True), trust_env=False, timeout=10
        ) as api:
            if fmt == "ntfy":
                reply = api.get("/" + TOPIC + "/json", params={"poll": 1, "since": "all"})
                reply.raise_for_status()
                events = (json.loads(line) for line in reply.iter_lines() if line)
                return [
                    {k: row[k] for k in ("id", "time", "title", "message", "tags")}
                    for row in events
                    if row.get("event") == "message"
                ]
            reply = api.get(
                "/message", headers={"X-Gotify-Key": self._read_token}, params={"limit": 100}
            )
            reply.raise_for_status()
            return [
                {k: row[k] for k in ("id", "date", "title", "message", "priority")}
                for row in reply.json()["messages"]
                if row["appid"] == self._app_id
            ]

    def stop_gotify(self) -> str:
        gotify = self.endpoints["gotify"]
        if not gotify.spec()["State"]["Running"]:
            raise ValueError("The case's Gotify is already stopped")
        sandbox.run("docker", "stop", gotify.cid)
        if gotify.spec()["State"]["Running"]:
            raise RuntimeError("The case's Gotify did not stop")
        return gotify.cid

    def start_gotify(self) -> str:
        gotify = self.endpoints["gotify"]
        if gotify.spec()["State"]["Running"]:
            raise ValueError("The case's Gotify is already running")
        sandbox.run("docker", "start", gotify.cid)
        sandbox.wait(["gotify"], seconds=30, instances={"gotify": gotify.name})
        if not gotify.spec()["State"]["Running"]:
            raise RuntimeError("The case's Gotify did not restart")
        return gotify.cid


@contextmanager
def _receiver(case: Path, role: str) -> Iterator[Receiver]:
    name = "l14-" + role
    runtime = sandbox.runtime_mounts(case, role)
    data = case / ("webhook" if role == "webhook" else role + "/data")
    if any(p.resolve() != p for p in (data, *runtime.values())):
        raise ValueError("Receiver mounts must stay in the case")
    data.mkdir(parents=True, exist_ok=True)
    if any(data.iterdir()):
        raise ValueError("Use a fresh receiver data directory")
    for path in runtime.values():
        path.mkdir(parents=True, exist_ok=True)
        path.chmod(0o1777)
    cmd = sandbox.command(role, case, instance=name)
    if role == "webhook":
        cmd.insert(2, "--pull=never")
    cid = sandbox.run(*cmd)
    inside = {"ntfy": "/var/cache/ntfy", "gotify": "/app/data", "webhook": "/log"}[role]
    receiver = Receiver(case, role, cid, {inside: data, **runtime})
    try:
        receiver.spec()
        sandbox.wait([role], seconds=45, instances={role: name})
        yield receiver
    finally:
        receiver.spec()
        sandbox.run("docker", "rm", "-f", cid)


@contextmanager
def receivers(case: Path) -> Iterator[Receivers]:
    parent = Path(os.environ["TL_REL_DATA"]).resolve() / "scenarios"
    if case.parent != parent or case != case.resolve() or not case.is_dir():
        raise ValueError("Use a fresh release scenario for webhook receivers")
    network = json.loads(sandbox.run("docker", "network", "inspect", sandbox.NETWORK))[0]
    if not network["Internal"] or network["Labels"].get("tl.throwaway") != "release-beta52":
        raise ValueError("Use the labelled internal release network")
    config = case / "gotify"
    config.mkdir()
    password = secrets.token_urlsafe(32)
    env = config / "settings.env"
    with open(env, "x", opener=lambda path, flags: os.open(path, flags, 0o600)) as f:
        f.write("GOTIFY_SERVER_PORT=8080\nGOTIFY_DEFAULTUSER_NAME=release\n")
        f.write(f"GOTIFY_DEFAULTUSER_PASS={password}\n")
    try:
        with ExitStack() as stack:
            endpoints = {
                fmt: stack.enter_context(_receiver(case, role)) for fmt, role in ROLES.items()
            }
            yield Receivers(endpoints, password)
    finally:
        env.unlink(missing_ok=True)
