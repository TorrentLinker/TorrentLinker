"""Active native SABnzbd and NZBGet clients for downloads from a case's INN server."""

from __future__ import annotations

import json
import os
import re
import secrets
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import release_sandbox as sandbox
from release_completion_client import checked

from torrentlinker.usenet import NzbgetApi, SabnzbdApi, UsenetError


@dataclass
class Downloader:
    kind: str
    url: str
    native_url: str
    key: str = field(repr=False)
    data: Path
    api: SabnzbdApi | NzbgetApi
    category: str = "tv"

    def register(self, owner, category: str) -> str:
        credentials = (
            {"api_key": self.key}
            if self.kind == "sabnzbd"
            else {"username": "release", "password": self.key}
        )
        result = owner.post(
            "/api/usenet-clients",
            {
                "name": f"L9 {self.kind}",
                "kind": self.kind,
                "host": self.url,
                "category": category,
                "path_mappings": [{"local": "/data", "qbit": "/downloads"}],
                **credentials,
            },
        )
        assert result["version"] == self.api.check()
        return result["id"]

    def local_path(self, native_path: str) -> Path:
        relative = Path(native_path).relative_to("/downloads")
        path = (self.data / relative).resolve(strict=True)
        if not path.is_relative_to(self.data):
            raise ValueError("Completed download is outside the case's data folder")
        return path

    def completed(self, identifier: str) -> dict:
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            if isinstance(self.api, SabnzbdApi):
                rows = self.api._call("history", limit=200)["history"]["slots"]
                for row in rows:
                    if row["nzo_id"] != identifier:
                        continue
                    status = row["status"]
                    if status == "Failed":
                        raise AssertionError(f"SABnzbd failed: {row.get('fail_message', '')}")
                    if status == "Completed":
                        return dict(
                            id=identifier,
                            name=row["name"],
                            status=status,
                            bytes=row["bytes"],
                            path=row["storage"],
                        )
            else:
                for row in self.api._call("history"):
                    if str(row["NZBID"]) != identifier:
                        continue
                    status = row["Status"]
                    if status.split("/")[0] in ("FAILURE", "DELETED"):
                        raise AssertionError(f"NZBGet failed: {status}")
                    if status.startswith("SUCCESS/"):
                        size = (int(row["FileSizeHi"]) << 32) + int(row["FileSizeLo"])
                        return dict(
                            id=identifier,
                            name=row["Name"],
                            status=status,
                            bytes=size,
                            path=row.get("FinalDir") or row["DestDir"],
                        )
            time.sleep(0.5)
        raise AssertionError(f"{self.kind} job {identifier} did not reach completed history")


def configure(config: Path, kind: str, host: str, port: int, name: str, key: str) -> None:
    if kind == "sabnzbd":
        (config / "sabnzbd.ini").write_text(
            f"[misc]\nhost = 0.0.0.0\nport = 8080\nhost_whitelist = {name},\napi_key = {key}\n"
            "check_new_rel = 0\ncomplete_dir = /downloads/complete\n"
            "download_dir = /downloads/incomplete\n"
            f"[servers]\n[[{host}]]\nname = {host}\nhost = {host}\nport = {port}\n"
            "connections = 1\nenable = 1\nssl = 0\n"
            "[categories]\n[[tv]]\nname = tv\ndir = tv\n"
            "[[movies]]\nname = movies\ndir = movies\n"
        )
    else:
        (config / "scripts").mkdir()
        (config / "nzbget.conf").write_text(
            "MainDir=/downloads\nDestDir=/downloads/complete\nInterDir=/downloads/incomplete\n"
            "NzbDir=/config/nzb\nQueueDir=/config/queue\nTempDir=/tmp\n"
            "LogFile=/config/nzbget.log\nLockFile=/config/nzbget.lock\n"
            "ScriptDir=/config/scripts\nWebDir=${AppDir}/webui\n"
            "ConfigTemplate=${AppDir}/webui/nzbget.conf.template\nCertStore=${AppDir}/cacert.pem\n"
            f"ControlIP=0.0.0.0\nControlPort=6789\nControlUsername=release\nControlPassword={key}\n"
            f"Server1.Name=INN\nServer1.Host={host}\nServer1.Port={port}\n"
            "Server1.Connections=1\nServer1.Encryption=no\nServer1.Level=0\n"
            "Category1.Name=movies\nCategory2.Name=tv\n"
        )


@contextmanager
def downloader(case: Path, kind: str, news_host: str, news_port: int) -> Iterator[Downloader]:
    case = case.resolve(strict=True)
    if (
        case.parent != Path(os.environ["TL_REL_DATA"]).resolve() / "scenarios"
        or kind not in {"sabnzbd", "nzbget"}
        or not re.fullmatch(r"tlrel-l9-[a-z0-9-]+", news_host)
        or news_port != 119
    ):
        raise ValueError("Expected a release scenario and an isolated L9 NNTP server")
    network = json.loads(sandbox.run("docker", "network", "inspect", sandbox.NETWORK))[0]
    if not network["Internal"] or network["Labels"].get("tl.throwaway") != "release-beta52":
        raise ValueError("The release network must be isolated")
    role = f"news-{kind}"
    instance = f"l9-{kind}-{secrets.token_hex(4)}"
    name = sandbox.name(instance)
    root = case / role
    config = root / "config"
    config.mkdir(parents=True, mode=0o700)
    mounts = {"/downloads": case / "data", "/config": config, "/run": root / "run"}
    mounts["/run"].mkdir()
    runtime = sandbox.runtime_mounts(case, role)
    for path in runtime.values():
        path.mkdir(parents=True)
        path.chmod(0o1777)
    key = secrets.token_hex(16)
    configure(config, kind, news_host, news_port, name, key)
    cid = sandbox.run(*sandbox.command(role, case, instance=instance))
    expected = {**mounts, **runtime}
    try:
        assert checked(cid, instance, expected)["Id"] == cid
        port = 8080 if kind == "sabnzbd" else 6789
        native = f"http://{sandbox.ip(instance)}:{port}"
        api = (
            SabnzbdApi(native, api_key=key)
            if kind == "sabnzbd"
            else NzbgetApi(native, "release", key)
        )
        try:
            deadline = time.monotonic() + 90
            while True:
                try:
                    if api.check():
                        break
                except UsenetError:
                    pass
                if time.monotonic() >= deadline:
                    raise AssertionError(f"{kind} did not become ready")
                time.sleep(0.5)
            if isinstance(api, NzbgetApi):
                assert not api._call("status")["DownloadPaused"], "NZBGet paused during startup"
            assert not api.jobs(), f"Expected a fresh {kind} client"
            yield Downloader(kind, f"http://{name}:{port}", native, key, mounts["/downloads"], api)
        finally:
            api._http.close()
    finally:
        assert checked(cid, instance, expected)["Id"] == cid
        sandbox.run("docker", "rm", "-f", cid)
