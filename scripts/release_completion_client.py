"""Fresh L11 clients and native readbacks of piece verification and downloaded payload."""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import os
import re
import sys
import time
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
            "uploadRatio",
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
            "paused": row["status"] == 0,
            "ratio": row["uploadRatio"],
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
            "state": row["state"],
            "progress": row["progress"],
            "tags": [tag.strip() for tag in row["tags"].split(",") if tag.strip()],
            "name": row["name"],
            "files": {f["name"]: f["size"] for f in files},
            "save_path": row["save_path"],
            "pieces_have": pieces.count(2),
            "pieces_total": len(pieces),
            "downloaded": row["downloaded"],
            "added_at": row["added_on"],
            "completed_at": row["completion_on"],
            "seeding": row["state"] in ("uploading", "stalledUP", "forcedUP"),
            "paused": row["state"] in {"stoppedDL", "pausedDL", "stoppedUP", "pausedUP"},
            "ratio": row["ratio"],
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
            "paused",
            "ratio",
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
            "paused": row["paused"],
            "ratio": row["ratio"],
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


L20_TRACKER = "tk.c411.tw"


def checked_tracker(case: Path, host: str, *, downloader: str = "") -> None:
    address = ipaddress.IPv4Address(host)
    spec = checked(
        sandbox.name("l20-tracker"), "l20-tracker", sandbox.runtime_mounts(case, "tracker")
    )
    network = spec["NetworkSettings"]["Networks"][sandbox.NETWORK]
    if (
        not address.is_private
        or address.is_loopback
        or network["IPAddress"] != host
        or L20_TRACKER not in (network.get("Aliases") or ())
        or not spec["State"]["Running"]
    ):
        raise ValueError("The L20 tracker must be the running tracker for this case")
    if downloader:
        entries = sandbox.run("docker", "exec", downloader, "cat", "/etc/hosts").splitlines()
        pins = {
            words[0] for line in entries if (words := line.split()) and L20_TRACKER in words[1:]
        }
        if pins != {host}:
            raise ValueError("The L20 downloader must pin its tracker to this case")


class Native:
    def __init__(
        self,
        case: Path,
        kind: str,
        role: str,
        host: str,
        http: httpx.Client,
        *,
        container_id: str = "",
        tracker_host: str | None = None,
    ):
        self.case, self.kind, self.role, self.host, self.http = case, kind, role, host, http
        self.url = f"http://{sandbox.name(role)}:{KINDS[kind]}"
        self.container_id = container_id
        self.tracker_host = tracker_host

    def configure(self, owner, *, app_role: str | None = None) -> dict:
        scenario = self.role.split("-", 1)[0]
        app_role = app_role or scenario + "-tl"
        if scenario not in ("l11", "l20") or not re.fullmatch(
            scenario + r"-(?:[a-z0-9]+-)*tl", app_role
        ):
            raise ValueError("Unexpected release application role")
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

    def _l20_adapter(self, infohash: str, *, original: bool = False):
        from release_c411 import SUPERSEDED_ID

        from torrentlinker.deluge import DelugeApi
        from torrentlinker.qbit import QbitApi
        from torrentlinker.transmission import TransmissionApi

        if not re.fullmatch(r"l20-(?:[a-z0-9]+-)*" + re.escape(self.kind), self.role):
            raise ValueError("Use the dedicated L20 downloader")
        replacement = json.loads((self.case / "c411/notifications.json").read_text())[
            SUPERSEDED_ID
        ]["data"]
        allowed = {replacement["supersededTorrent"]["infoHash"]}
        if not original:
            allowed.add(replacement["alternativeTorrent"]["infoHash"])
        if not re.fullmatch(r"[a-f0-9]{40}", infohash) or infohash not in allowed:
            raise ValueError(
                "The hash does not belong to this scenario's supersession notification"
            )
        dirs = sandbox.folders(self.case)
        spec = checked(
            self.container_id, self.role, {"/config": dirs[self.kind], "/downloads": dirs["data"]}
        )
        if (
            spec["Id"] != self.container_id
            or not spec["State"]["Running"]
            or spec["NetworkSettings"]["Networks"][sandbox.NETWORK]["IPAddress"] != self.host
        ):
            raise ValueError("The L20 downloader changed")
        address = f"http://{self.host}:{KINDS[self.kind]}"
        if self.kind == "transmission":
            return TransmissionApi(address)
        if self.kind == "qbittorrent":
            return QbitApi(address, "", "")
        return DelugeApi(address, "deluge")

    def add_original(self, row: dict) -> str:
        import torf

        from torrentlinker.torrent_meta import read_torrent

        h = row["infohash"]
        client = self._l20_adapter(h, original=True)
        path = self.case / "indexer/torrents" / (h + ".torrent")
        if path != path.resolve():
            raise ValueError("Use the scenario's own original metainfo")
        data = path.read_bytes()
        meta = read_torrent(data)
        t = torf.Torrent.read(path)
        announce = sandbox.release_media.TRACKER
        if self.tracker_host is not None:
            checked_tracker(self.case, self.tracker_host, downloader=self.container_id)
            announce = f"http://{L20_TRACKER}:6969/announce"
        if (
            meta.infohash != h
            or meta.name != row["name"]
            or list(t.trackers.flat) != [announce]
            or t.webseeds
            or t.httpseeds
            or not t.private
            or h in self.snapshot()["torrents"]
        ):
            raise ValueError("Use the verified, unregistered local original")
        added = client.download(data, "/downloads/complete", [])
        if added != h:
            raise RuntimeError("The native client did not register the original hash")
        return added

    def pause_hash(self, infohash: str) -> None:
        client = self._l20_adapter(infohash)
        if infohash not in self.snapshot()["torrents"]:
            raise ValueError("The local torrent is not registered")
        client.pause(infohash)

    def resume_hash(self, infohash: str) -> None:
        client = self._l20_adapter(infohash)
        if infohash not in self.snapshot()["torrents"]:
            raise ValueError("The local torrent is not registered")
        client.resume(infohash)

    def _local_archive(self, row: dict) -> tuple[bytes, Path, Path]:
        from torrentlinker.torrent_meta import read_torrent

        infohash = row["infohash"]
        if (
            self.kind != "qbittorrent"
            or row["source"] != "harbour"
            or not re.fullmatch("[0-9a-f]{40}", infohash)
        ):
            raise ValueError(
                "This stopped import requires the isolated qBittorrent and a Harbour archive"
            )
        (name,) = row["files"]
        folder = row["name"]
        if any(
            Path(n).name != n or n in {"", ".", ".."} for n in (name, folder)
        ) or not name.endswith(".zip"):
            raise ValueError("Expected the single ZIP file in its release folder")
        src = self.case / "seeder/complete" / folder / name
        dst = self.case / "data/complete" / folder / name
        meta_path = self.case / "indexer/harbour/torrents" / (infohash + ".torrent")
        if any(p.resolve() != p for p in (src, dst, meta_path)):
            raise ValueError("The L11 archive must stay within its assigned scenario paths")
        data = meta_path.read_bytes()
        meta = read_torrent(data)
        if (
            meta.infohash != infohash
            or meta.name != folder
            or meta.files != {f"{folder}/{name}": row["size"]}
            or hashlib.sha256(src.read_bytes()).hexdigest() != row["payload_sha256"][name]
        ):
            raise ValueError("The staged ZIP does not match the scenario release")
        return data, src, dst

    def _wait_archive(self, infohash: str, phase: str) -> dict:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            row = self.snapshot()["torrents"].get(infohash)
            if row:
                if row["downloaded"] or row["tags"]:
                    raise ValueError("The observed local import received data or acquired a tag")
                full = row["pieces_have"] == row["pieces_total"] > 0
                if (
                    phase == "stopped"
                    and row["state"] in {"stoppedDL", "pausedDL"}
                    and row["progress"] == 0
                    and row["pieces_have"] == 0
                ):
                    return row
                if phase == "verified" and full and row["state"] in {"stoppedUP", "pausedUP"}:
                    return row
                if phase == "seeding" and full and row["seeding"]:
                    return row
            time.sleep(0.25)
        raise TimeoutError(f"Local qBittorrent archive did not reach {phase}")

    def stage_stopped_archive(self, row: dict) -> dict:
        """Register a stopped, untagged torrent; its bytes still live in local import storage."""
        from torrentlinker.qbit import QbitApi

        data, _, dst = self._local_archive(row)
        if dst.exists():
            raise FileExistsError(dst)
        h = row["infohash"]
        if h in self.snapshot()["torrents"]:
            raise ValueError("The local import is already registered")
        if QbitApi(str(self.http.base_url), "", "").add(data, "/downloads/complete", []) != h:
            raise ValueError("qBittorrent registered a different local import")
        return self._wait_archive(h, "stopped")

    def verify_staged_archive(self, row: dict) -> dict:
        """Attach the existing bytes and ask the stopped client to verify before resuming it."""
        from torrentlinker.qbit import QbitApi

        _, src, dst = self._local_archive(row)
        h = row["infohash"]
        stopped = self._wait_archive(h, "stopped")
        if (
            stopped["files"] != {f"{dst.parent.name}/{dst.name}": src.stat().st_size}
            or stopped["save_path"] != "/downloads/complete"
        ):
            raise ValueError("The native local registration uses unexpected paths or sizes")
        dst.parent.mkdir(exist_ok=True)
        dst.hardlink_to(src)  # creates the previously missing filename without replacing anything
        qbit = QbitApi(str(self.http.base_url), "", "")
        qbit.recheck(h)
        self._wait_archive(h, "verified")
        qbit.resume(h)
        return self._wait_archive(h, "seeding")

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
def client(
    case: Path, kind: str, *, role: str | None = None, tracker_host: str | None = None
) -> Iterator[Native]:
    role = role or f"l11-{kind}"
    case = case.resolve()
    cases = Path(os.environ["TL_REL_DATA"]).resolve() / "scenarios"
    if (
        kind not in KINDS
        or not re.fullmatch(r"(?:l11|l20)-(?:[a-z0-9]+-)*" + re.escape(kind), role)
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
    if tracker_host is not None:
        if not role.startswith("l20-"):
            raise ValueError("Only L20 clients can pin the synthetic c411 tracker")
        checked_tracker(case, tracker_host)
        cmd[2:2] = ["--add-host", f"{L20_TRACKER}:{tracker_host}"]
    cmd.insert(2, "--pull=never")
    cid = sandbox.run(*cmd)
    try:
        spec = checked(cid, role, mounts)
        if tracker_host is not None:
            checked_tracker(case, tracker_host, downloader=cid)
        host = spec["NetworkSettings"]["Networks"][sandbox.NETWORK]["IPAddress"]
        sandbox.wait([kind], instances={kind: role})
        address = f"http://{host}:{KINDS[kind]}"
        if kind == "deluge":
            sandbox.run(sys.executable, str(sandbox.ROOT / "scripts/deluge_sandbox.py"), address)
        with httpx.Client(base_url=address, trust_env=False, timeout=30) as http:
            connection = Native(
                case, kind, role, host, http, container_id=cid, tracker_host=tracker_host
            )
            if kind == "deluge" and not connection.deluge("auth.login", "deluge"):
                raise RuntimeError("The L11 Deluge session was refused")
            yield connection
    finally:
        if checked(cid, role, mounts)["Id"] == cid:
            sandbox.run("docker", "rm", "-f", cid)
