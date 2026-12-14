"""A paused native SABnzbd for checking delivery of synthetic Newznab descriptors."""

from __future__ import annotations

import gzip
import json
import os
import secrets
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import release_sandbox as sandbox


@dataclass
class PausedSab:
    url: str
    native_url: str
    key: str = field(repr=False)
    backup: Path
    http: httpx.Client = field(repr=False)

    def api(self, mode: str) -> dict:
        response = self.http.get(
            "/api", params={"mode": mode, "output": "json", "apikey": self.key}
        )
        if response.status_code != 200:
            raise RuntimeError(f"SABnzbd {mode} returned HTTP {response.status_code}")
        return response.json()

    def jobs(self) -> list[dict]:
        queue = self.api("queue")["queue"]
        if not queue["paused"]:
            raise RuntimeError("The fixture's SABnzbd queue must stay paused")
        return queue["slots"]

    def backup_matches(self, data: bytes) -> bool:
        for path in self.backup.iterdir():
            if path.name.lower().endswith(".nzb.gz"):
                with gzip.open(path, "rb") as stream:
                    if stream.read() == data:
                        return True
            elif path.suffix.lower() == ".nzb" and path.read_bytes() == data:
                return True
        return False


@contextmanager
def paused_sab(case: Path) -> Iterator[PausedSab]:
    case = case.resolve(strict=True)
    if case.parent != Path(os.environ["TL_REL_DATA"]).resolve() / "scenarios":
        raise ValueError("Use a dedicated release scenario for SABnzbd")
    network = json.loads(sandbox.run("docker", "network", "inspect", sandbox.NETWORK))[0]
    if not network["Internal"] or network["Labels"].get("tl.throwaway") != "release-beta52":
        raise ValueError("SABnzbd requires the isolated release network")
    role = "l5-sab-" + secrets.token_hex(5)
    name = sandbox.name(role)
    root = case / "sabnzbd"
    root.mkdir()
    config = root / "config"
    config.mkdir(mode=0o700)
    backup = root / "downloads/backup"
    backup.mkdir(parents=True)
    (root / "run").mkdir()
    for path in sandbox.runtime_mounts(case, "sabnzbd").values():
        path.mkdir(exist_ok=True, parents=True)
        path.chmod(0o1777)
    key = secrets.token_hex(16)
    (config / "sabnzbd.ini").write_text(
        f"[misc]\nhost = 0.0.0.0\nport = 8080\nhost_whitelist = {name},\napi_key = {key}\n"
        "check_new_rel = 0\ncomplete_dir = /downloads/complete\n"
        "download_dir = /downloads/incomplete\n"
        "nzb_backup_dir = /downloads/backup\n"
    )
    cid = sandbox.run(*sandbox.command("sabnzbd", case, instance=role))
    try:
        native_url = f"http://{sandbox.ip(role)}:8080"
        with httpx.Client(base_url=native_url, timeout=5, trust_env=False) as http:
            sab = PausedSab(f"http://{name}:8080", native_url, key, backup, http)
            deadline = time.monotonic() + 90
            while True:
                try:
                    if sab.api("version").get("version"):
                        break
                except (httpx.TransportError, RuntimeError):
                    pass
                if time.monotonic() >= deadline:
                    raise RuntimeError("SABnzbd failed to start")
                time.sleep(0.5)
            if not sab.api("pause")["status"] or sab.jobs():
                raise RuntimeError("Expected an empty, paused SABnzbd queue")
            yield sab
    finally:
        spec = json.loads(sandbox.run("docker", "inspect", cid))[0]
        mounts = {m["Destination"]: Path(m["Source"]) for m in spec["Mounts"]}
        if not (
            spec["Id"] == cid
            and spec["Name"] == "/" + name
            and spec["Config"]["Labels"].get("tl.throwaway") == "release-beta52"
            and set(spec["NetworkSettings"]["Networks"]) == {sandbox.NETWORK}
            and mounts.get("/config") == config
        ):
            raise RuntimeError("The SABnzbd container does not match this scenario")
        sandbox.run("docker", "rm", "-f", cid)
