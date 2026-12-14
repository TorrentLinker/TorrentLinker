"""L4 loses confirmation of one genuine add to the scenario's own Transmission."""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
import re
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath

PORT = 19091
RPC = "/transmission/rpc"
SESSION = "X-Transmission-Session-Id"
LIMIT = 4 * 1024 * 1024  # only the generated release metainfo is accepted
Reply = tuple[int, str, bytes]


def count(path: Path) -> int:
    try:
        return int(path.read_text())
    except FileNotFoundError:
        return 0


def wait_file(path: Path, timeout: float | None) -> None:
    deadline = None if timeout is None else time.monotonic() + timeout
    while not path.exists():
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError(f"Timed out waiting for {path.name}")
        time.sleep(0.05)


class AddGate:
    def __init__(
        self,
        control: Path,
        digest: str,
        infohash: str,
        rpc: Callable[[bytes, str], Reply],
        *,
        hold: bool = True,
    ) -> None:
        self.control, self.digest, self.infohash, self.rpc = control, digest, infohash, rpc
        self.hold = hold
        self.lock = threading.Lock()

    def _count(self, filename: str) -> None:
        with self.lock:
            path = self.control / filename
            pending = path.with_suffix(".new")
            pending.write_text(str(count(path) + 1))
            pending.replace(path)

    def _reject_add(self) -> Reply:
        self._count("rejected-count")
        return 403, "", b""

    def dispatch(self, data: bytes, session: str) -> Reply | None:
        if len(data) > LIMIT:
            return 413, "", b""
        try:
            request = json.loads(data)
            method, args = request["method"], request.get("arguments", {})
            if method == "torrent-add":
                if not isinstance(args, dict) or set(args) - {
                    "metainfo",
                    "paused",
                    "labels",
                    "download-dir",
                    "sequential_download",
                }:
                    return self._reject_add()
                try:
                    metainfo = base64.b64decode(args.get("metainfo", ""), validate=True)
                    dest = PurePosixPath(args.get("download-dir", "/downloads"))
                except (ValueError, TypeError):
                    return self._reject_add()
                if (
                    hashlib.sha256(metainfo).hexdigest() != self.digest
                    or not dest.is_relative_to("/downloads")
                    or ".." in dest.parts
                ):
                    return self._reject_add()
            elif method not in ("session-get", "session-stats", "torrent-get", "free-space"):
                return 403, "", b""
        except (ValueError, KeyError, TypeError, AttributeError):
            return 400, "", b""
        try:
            reply = self.rpc(data, session)
        except (OSError, http.client.HTTPException):
            reply = 503, "", b""
        if method != "torrent-add" or reply[0] == 409:
            return reply
        self._count("attempt-count")
        with self.lock:
            if reply[0] != 200 or (self.control / "accepted").exists():
                return reply
            result = json.loads(reply[2])
            added = result.get("arguments", {}).get("torrent-added", {})
            if (
                result.get("result") != "success"
                or added.get("hashString", "").lower() != self.infohash
            ):
                return reply
            (self.control / "accepted").touch()
            if not self.hold:
                return reply
        # The sender's HTTP request is still open; only the scenario host can release it.
        # The host bounds its wait for acceptance. Once accepted, only interrupt() or context
        # cleanup can drop this acknowledgement; a slow test cannot kill a later idle client.
        wait_file(self.control / "disconnect", None)
        return None


def serve() -> None:
    control = Path("/control")
    upstream = os.environ["L4_UPSTREAM"]
    if not re.fullmatch(r"tlrel-l4-[a-z0-9-]*transmission", upstream):
        raise ValueError("Invalid scenario Transmission name")

    def forward(data: bytes, session: str) -> Reply:
        conn = http.client.HTTPConnection(upstream, 9091, timeout=8)
        try:
            conn.request(
                "POST",
                RPC,
                body=data,
                headers={"Content-Type": "application/json", SESSION: session},
            )
            response = conn.getresponse()
            return response.status, response.getheader(SESSION, ""), response.read()
        finally:
            conn.close()

    gate = AddGate(
        control,
        os.environ["L4_DIGEST"],
        os.environ["L4_HASH"],
        forward,
        hold=os.environ["L4_HOLD"] == "1",
    )

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass  # the fixture records counts and markers only

        def do_POST(self):  # noqa: N802
            if self.path != RPC or self.headers.get("Transfer-Encoding"):
                self.send_error(404)
                return
            try:
                size = int(self.headers.get("Content-Length", ""))
            except ValueError:
                size = 0
            if not 0 < size <= LIMIT:
                self.send_error(413)
                return
            self.connection.settimeout(10)
            result = gate.dispatch(self.rfile.read(size), self.headers.get(SESSION, ""))
            if result is None:
                self.close_connection = True
                return
            status, session, body = result
            self.send_response(status)
            if session:
                self.send_header(SESSION, session)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", PORT), Handler) as server:
        (control / "ready").touch()
        server.serve_forever()


def checked_id(
    spec: dict, role: str, image: str, mounts: dict[str, Path], *, mapping: bool = False
) -> str:
    actual = {m["Destination"]: (m["Type"], Path(m["Source"])) for m in spec["Mounts"]}
    if (
        not (
            re.fullmatch(r"l4-[a-z0-9-]+", role)
            or (
                mapping
                and role
                in (
                    "l6-transmission",
                    "l9-transmission",
                    "l10-transmission",
                    "l12-transmission",
                    "l14-transmission",
                )
            )
        )
        or spec["Name"] != "/tlrel-" + role
        or spec["Config"]["Labels"].get("tl.throwaway") != "release-beta52"
        or spec["Image"] != image
        or spec["HostConfig"]["PortBindings"]
        or set(spec["NetworkSettings"]["Networks"]) != {"tl-release-net"}
        or any(actual.get(dest) != ("bind", folder.resolve()) for dest, folder in mounts.items())
        or not re.fullmatch(r"[a-f0-9]{64}", spec["Id"])
    ):
        raise ValueError(f"{role} is not the expected isolated L4 container")
    return spec["Id"]


class HeldAdd:
    url = f"http://127.0.0.1:{PORT}"

    def __init__(
        self,
        control: Path,
        client_id: str,
        role: str,
        image: str,
        mounts: dict[str, Path],
        hold: bool,
    ):
        self.control, self.client_id, self.role = control, client_id, role
        self.image, self.mounts = image, mounts
        self.hold = hold
        self.interrupted = False

    def _client(self) -> dict:
        import release_sandbox as sandbox

        spec = json.loads(sandbox.run("docker", "inspect", self.client_id))[0]
        if checked_id(spec, self.role, self.image, self.mounts) != self.client_id:
            raise ValueError("The L4 Transmission container changed")
        return spec

    def interrupt(self, timeout: float = 60) -> None:
        import release_sandbox as sandbox

        if not self.hold:
            raise ValueError("An observe-only L4 request cannot interrupt the client")
        wait_file(self.control / "accepted", timeout)
        try:
            if not self._client()["State"]["Running"] or self.interrupted:
                raise ValueError("The L4 Transmission is not ready to interrupt")
            self.interrupted = True
            sandbox.run("docker", "kill", self.client_id)
            if self._client()["State"]["Running"]:
                raise RuntimeError("The L4 Transmission did not stop")
        finally:
            (self.control / "disconnect").touch()

    def restore(self) -> None:
        import release_sandbox as sandbox

        if self.interrupted:
            if not self._client()["State"]["Running"]:
                sandbox.run("docker", "start", self.client_id)
            sandbox.wait(["transmission"], instances={"transmission": self.role})
            self.interrupted = False

    def accepted(self) -> bool:
        return (self.control / "accepted").is_file()

    def attempts(self) -> int:
        return count(self.control / "attempt-count")

    def rejected_attempts(self) -> int:
        return count(self.control / "rejected-count")


def running_role(
    role: str, tag: str, mounts: dict[str, Path], *, mapping: bool = False
) -> tuple[dict, str]:
    import release_sandbox as sandbox

    image = sandbox.run("docker", "image", "inspect", "-f", "{{.Id}}", tag)
    spec = json.loads(sandbox.run("docker", "inspect", sandbox.name(role)))[0]
    checked_id(spec, role, image, mounts, mapping=mapping)
    if not spec["State"]["Running"]:
        raise ValueError(f"{role} is not running")
    return spec, image


def scenario_client(
    case: Path, downloader: str, *, mapping: bool = False
) -> tuple[dict, str, dict[str, Path]]:
    import release_sandbox as sandbox

    base = Path(os.environ["TL_REL_DATA"]).resolve()
    if not case.is_relative_to(base / "scenarios") or case == base / "scenarios":
        raise ValueError("Use a fresh release scenario's config")
    if not (
        re.fullmatch(r"l4-[a-z0-9-]*transmission", downloader)
        or (
            mapping
            and downloader
            in (
                "l6-transmission",
                "l9-transmission",
                "l10-transmission",
                "l12-transmission",
                "l14-transmission",
            )
            and case.parent == base / "scenarios"
        )
    ):
        raise ValueError("Unexpected L4 Transmission role")
    network = json.loads(sandbox.run("docker", "network", "inspect", sandbox.NETWORK))[0]
    if not network["Internal"] or network["Labels"].get("tl.throwaway") != "release-beta52":
        raise ValueError("L4 requires the isolated internal release network")
    folders = sandbox.folders(case)
    mounts = {"/config": folders["transmission"], "/downloads": folders["data"]}
    if any(path != path.resolve() for path in mounts.values()):
        raise ValueError("L4 mounts must stay in the scenario")
    spec, image = running_role(downloader, sandbox.TRANSMISSION, mounts, mapping=mapping)
    return spec, image, mounts


@contextmanager
def folder_sample(case: Path, *, downloader: str) -> Iterator[str]:
    """Supply one stopped, private local file for the app's existing-file mapping proof."""
    import release_sandbox as sandbox
    import torf

    spec, image, mounts = scenario_client(case.resolve(), downloader, mapping=True)
    folder = mounts["/downloads"] / "complete"
    if folder != folder.resolve():
        raise ValueError("The L4 sample directory must stay in the scenario")

    def rpc(method: str, **kwargs: object) -> dict:
        current = json.loads(sandbox.run("docker", "inspect", spec["Id"]))[0]
        if (
            checked_id(current, downloader, image, mounts, mapping=True) != spec["Id"]
            or not current["State"]["Running"]
        ):
            raise ValueError("The L4 sample client changed or stopped")
        host = current["NetworkSettings"]["Networks"][sandbox.NETWORK]["IPAddress"]
        answer = sandbox.rpc(host, method, **kwargs)
        if answer["result"] != "success":
            raise RuntimeError(f"L4 sample {method} failed")
        return answer["arguments"]

    with tempfile.NamedTemporaryFile(
        prefix=downloader.split("-", 1)[0] + "-mapping-", suffix=".bin", dir=folder, delete=False
    ) as handle:
        sample = Path(handle.name)
        handle.write(os.urandom(16384))
        handle.flush()
        identity = os.fstat(handle.fileno())
    try:
        torrent = torf.Torrent(path=sample, private=True, piece_size=16384)
        if not torrent.generate():
            raise RuntimeError("The L4 sample could not be hashed")
        infohash = str(torrent.infohash)

        def rows() -> list:
            return rpc(
                "torrent-get", ids=[infohash], fields=["hashString", "downloadDir", "name", "files"]
            )["torrents"]

        if rows():
            raise ValueError("The L4 mapping sample is already registered")
        try:
            added = rpc(
                "torrent-add",
                metainfo=base64.b64encode(torrent.dump()).decode(),
                paused=True,
                **{"download-dir": "/downloads/complete"},
            )
            if added.get("torrent-added", {}).get("hashString") != infohash:
                raise RuntimeError("Transmission did not register the L4 sample")
            yield "/data/complete/" + sample.name
        finally:
            remaining = rows()
            if remaining:
                (row,) = remaining
                if (
                    row["hashString"] != infohash
                    or row["name"] != sample.name
                    or row["downloadDir"] != "/downloads/complete"
                    or [(f["name"], f["length"]) for f in row["files"]]
                    != [(sample.name, identity.st_size)]
                ):
                    raise ValueError("Unexpected native L4 sample registration")
                rpc("torrent-remove", ids=[infohash], **{"delete-local-data": False})
                if rows():
                    raise RuntimeError("The L4 mapping sample is still registered")
    finally:
        if os.path.samestat(sample.lstat(), identity):
            sample.unlink()
        else:
            raise ValueError("The L4 sample path changed")


@contextmanager
def held_add(
    case: Path, *, app: str, downloader: str, torrent: bytes, infohash: str, hold: bool = True
) -> Iterator[HeldAdd]:
    """Route only this app's RPC through its own loopback until the scope ends."""
    import release_sandbox as sandbox

    from torrentlinker.torrent_meta import read_torrent

    case = case.resolve()
    if read_torrent(torrent).infohash != infohash:
        raise ValueError("Unexpected L4 metainfo")
    client, image, mounts = scenario_client(case, downloader)
    client_id = client["Id"]
    folders = sandbox.folders(case)
    application, _ = running_role(
        app, sandbox.IMAGE, {"/config": folders["tl"], "/data": folders["data"]}
    )
    app_id = application["Id"]
    control = Path(tempfile.mkdtemp(prefix="uncertain-add-", dir=case))
    role = app + "-add-confirmation"
    args = [
        "docker",
        "run",
        "-d",
        "--pull=never",
        "--name",
        sandbox.name(role),
        "--label",
        sandbox.LABEL,
        "--network",
        "container:" + app_id,
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges:true",
        "--user",
        f"{os.getuid()}:{os.getgid()}",
        "-v",
        f"{Path(__file__).resolve()}:/gate.py:ro",
        "-v",
        f"{control}:/control",
        "-e",
        "L4_UPSTREAM=" + sandbox.name(downloader),
        "-e",
        "L4_DIGEST=" + hashlib.sha256(torrent).hexdigest(),
        "-e",
        "L4_HASH=" + infohash,
        "-e",
        f"L4_HOLD={int(hold)}",
    ]
    for target, path in sandbox.runtime_mounts(case, role).items():
        path.mkdir(parents=True, exist_ok=True)
        path.chmod(0o1777)
        args.extend(["-v", f"{path}:{target}"])
    gate_id = sandbox.run(*args, sandbox.PYTHON, "python", "-B", "/gate.py")
    fault = HeldAdd(control, client_id, downloader, image, mounts, hold)
    try:
        wait_file(control / "ready", 15)
        yield fault
    finally:
        (control / "disconnect").touch()
        try:
            fault.restore()
        finally:
            spec = json.loads(sandbox.run("docker", "inspect", gate_id))[0]
            if (
                spec["Id"] != gate_id
                or spec["Name"] != "/" + sandbox.name(role)
                or spec["Config"]["Labels"].get("tl.throwaway") != "release-beta52"
                or spec["HostConfig"]["NetworkMode"] != "container:" + app_id
            ):
                raise ValueError("Unexpected L4 RPC helper container")
            sandbox.run("docker", "rm", "-f", gate_id)


if __name__ == "__main__":
    serve()
