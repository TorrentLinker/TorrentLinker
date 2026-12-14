"""One case-owned INN server serving generated yEnc articles to the native downloaders."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import re
import socket
import subprocess
import tarfile
import time
import uuid
import zlib
from contextlib import contextmanager
from dataclasses import dataclass
from email.utils import formatdate
from pathlib import Path
from xml.etree import ElementTree as ET

import release_sandbox as sandbox

IMAGE = "greenbender/inn@sha256:31e93b1ea2e21f1e161ee1d23398864789a6774ff102e8887e0c5fbb1124f7a1"
ROLE = "l9-inn"
GROUP = "local.tlrelease"
DIRECTORIES = ("db", "etc", "log", "run", "spool")
NZB_NS = "http://www.newzbin.com/DTD/2003/nzb"


def yenc(payload: bytes, filename: str) -> list[bytes]:
    """A single-part binary article. Escape line controls and trailing-sensitive whitespace."""
    if not payload or not re.fullmatch(r"[a-zA-Z0-9 _.-]{1,180}", filename):
        raise ValueError("A generated nonempty file with a safe article name is required")
    result = [f"=ybegin line=128 size={len(payload)} name={filename}".encode()]
    line = bytearray()
    for value in payload:
        encoded = (value + 42) & 255
        chunk = (
            bytes((61, (encoded + 64) & 255))
            if encoded in (0, 9, 10, 13, 32, 61)
            else bytes((encoded,))
        )
        if len(line) + len(chunk) > 128:
            result.append(bytes(line))
            line.clear()
        line.extend(chunk)
    result += [bytes(line), f"=yend size={len(payload)} crc32={zlib.crc32(payload):08x}".encode()]
    return result


@dataclass(frozen=True)
class PostedFile:
    filename: str
    size: int
    sha256: str
    message_id: str
    nzb: bytes
    article_bytes: int


@dataclass
class News:
    case: Path
    ip: str
    host: str = sandbox.name(ROLE)
    port: int = 119

    def post_file(self, path: Path) -> PostedFile:
        path = path.resolve(strict=True)
        if (
            not path.is_relative_to(self.case)
            or not path.is_file()
            or path.stat().st_size > 8 * 1024**2
        ):
            raise ValueError("Post only a small generated file from this release case")
        payload = path.read_bytes()
        body = yenc(payload, path.name)
        identifier = uuid.uuid4().hex + "@fixture.invalid"
        subject = f'"{path.name}" yEnc (1/1)'
        headers = [
            "From: Fixture <poster@fixture.invalid>",
            f"Newsgroups: {GROUP}",
            f"Subject: {subject}",
            f"Date: {formatdate(usegmt=True)}",
            f"Message-ID: <{identifier}>",
            "",
        ]
        lines = [*map(str.encode, headers), *body]
        wire = b"\r\n".join(b"." + line if line.startswith(b".") else line for line in lines)
        with (
            socket.create_connection((self.ip, self.port), timeout=12) as sock,
            sock.makefile("rb") as stream,
        ):

            def command(value: str) -> bytes:
                sock.sendall(value.encode() + b"\r\n")
                return stream.readline(4096)

            def block() -> list[bytes]:
                result: list[bytes] = []
                for _ in range(len(body) + 32):
                    line = stream.readline(4096)
                    if line == b".\r\n":
                        return result
                    if not line.endswith(b"\r\n"):
                        break
                    result.append(
                        line.removeprefix(b".")[:-2] if line.startswith(b"..") else line[:-2]
                    )
                raise AssertionError("Incomplete NNTP response")

            assert stream.readline(4096).startswith(b"200")
            assert command("MODE READER").startswith(b"200")
            ready = command("POST")
            assert ready.startswith(b"340"), ready
            sock.sendall(wire + b"\r\n.\r\n")
            posted = stream.readline(4096)
            assert posted.startswith(b"240"), posted
            deadline = time.monotonic() + 20
            while True:
                answer = command(f"BODY <{identifier}>")
                if answer.startswith(b"222"):
                    break
                if not answer.startswith(b"430") or time.monotonic() >= deadline:
                    raise AssertionError(answer)
                time.sleep(0.25)
            assert block() == body, "INN returned different article data"
            group = command(f"GROUP {GROUP}").split()
            assert group[0] == b"211" and int(group[1]) >= 1, group
            overview = command(f"OVER {int(group[2])}-{int(group[3])}")
            assert overview.startswith(b"224"), overview
            (entry,) = [
                fields
                for row in block()
                if (fields := row.split(b"\t"))[4] == f"<{identifier}>".encode()
            ]
            article_bytes = int(entry[6])
            assert article_bytes >= len(payload)
        nzb = ET.Element("nzb", {"xmlns": NZB_NS})
        listing = ET.SubElement(
            nzb,
            "file",
            poster="poster@fixture.invalid",
            date=str(int(time.time())),
            subject=subject,
        )
        ET.SubElement(ET.SubElement(listing, "groups"), "group").text = GROUP
        ET.SubElement(
            ET.SubElement(listing, "segments"), "segment", bytes=str(article_bytes), number="1"
        ).text = identifier
        return PostedFile(
            path.name,
            len(payload),
            hashlib.sha256(payload).hexdigest(),
            identifier,
            ET.tostring(nzb, encoding="utf-8", xml_declaration=True),
            article_bytes,
        )


def seed_defaults(identifier: str, root: Path) -> None:
    # Docker export reads the image's original directories beneath fresh bind mounts. Keep its
    # installed INN schema and storage layout without creating an anonymous Docker volume.
    archive = root / "initial-files.tar"
    try:
        subprocess.run(
            ["docker", "export", "-o", str(archive), identifier], timeout=120, check=True
        )
        with tarfile.open(archive, "r:") as source:
            for entry in source:
                name = Path(entry.name.removeprefix("./"))
                if name.parts[:3] != ("usr", "local", "news") or len(name.parts) < 4:
                    continue
                if name.parts[3] not in DIRECTORIES:
                    continue
                entry.name = str(Path(*name.parts[3:]))
                source.extract(entry, path=root, filter="data")
    finally:
        archive.unlink(missing_ok=True)


@contextmanager
def news_server(case: Path):
    from release_completion_client import checked

    case = case.resolve(strict=True)
    root = case / "inn"
    root.mkdir()
    info = json.loads(sandbox.run("docker", "network", "inspect", sandbox.NETWORK))[0]
    assert info["Internal"] and info["Labels"]["tl.throwaway"] == "release-beta52"
    subnet = ipaddress.ip_network(info["IPAM"]["Config"][0]["Subnet"])
    mounts = {f"/usr/local/news/{part}": root / part for part in DIRECTORIES}
    mounts.update(sandbox.runtime_mounts(case, "inn"))
    for dest, path in mounts.items():
        path.mkdir(parents=True, exist_ok=True)
        if dest in ("/tmp", "/dev/shm"):
            path.chmod(0o1777)
    cmd = [
        "docker",
        "create",
        "--pull=never",
        "--name",
        sandbox.name(ROLE),
        "--hostname",
        sandbox.name(ROLE),
        "--network",
        sandbox.NETWORK,
        "--label",
        sandbox.LABEL,
        "--read-only",
        "--cap-drop=ALL",
        "--cap-add=CHOWN",
        "--cap-add=DAC_OVERRIDE",
        "--cap-add=SETUID",
        "--cap-add=SETGID",
        "--security-opt=no-new-privileges",
        "--sysctl",
        "net.ipv4.ip_unprivileged_port_start=0",
    ]
    for dest, path in mounts.items():
        cmd.extend(["-v", f"{path}:{dest}"])
    # Installed history files must belong to INN's service user; only the case mounts are writable.
    cmd.extend(
        [
            "--entrypoint",
            "/bin/sh",
            IMAGE,
            "-ec",
            "chown -R news:news /usr/local/news/db /usr/local/news/etc /usr/local/news/log "
            "/usr/local/news/run /usr/local/news/spool; "
            "exec su-exec news tini -- /docker-entrypoint.sh -f",
        ]
    )
    cid = sandbox.run(*cmd)
    try:
        seed_defaults(cid, root)
        (root / "etc/readers.conf").write_text(
            'auth "case" {\n    hosts: "'
            + str(subnet)
            + ',localhost,127.0.0.1"\n    default: "<fixture>"\n}\n'
            'access "case" {\n    users: "<fixture>"\n    newsgroups: "'
            + GROUP
            + '"\n    access: "RP"\n}\n'
        )
        sandbox.run("docker", "start", cid)
        spec = checked(cid, ROLE, mounts)
        ip = spec["NetworkSettings"]["Networks"][sandbox.NETWORK]["IPAddress"]
        assert ipaddress.ip_address(ip) in subnet
        deadline = time.monotonic() + 45
        while True:
            result = subprocess.run(
                ["docker", "exec", "-u", "news", cid, "ctlinnd", "-t", "2", "mode"],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=5,
            )
            if result.returncode == 0 and b"running" in result.stdout.lower():
                break
            if time.monotonic() >= deadline:
                raise RuntimeError(f"Local INN startup failed: {result.stdout!r}")
            time.sleep(0.5)
        sandbox.run(
            "docker", "exec", "-u", "news", cid, "ctlinnd", "-t", "10", "newgroup", GROUP, "y"
        )
        yield News(case, ip)
    finally:
        current = json.loads(sandbox.run("docker", "inspect", cid))[0]
        if (
            current["Name"] == "/" + sandbox.name(ROLE)
            and current["Config"]["Labels"].get("tl.throwaway") == "release-beta52"
        ):
            sandbox.run("docker", "rm", "-f", cid)
