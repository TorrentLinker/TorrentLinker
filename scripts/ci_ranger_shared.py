"""Exercise Ranger and its undo against disposable Docker clients on a chosen disk.

From the checkout, run PYTHONPATH=src:. .venv/bin/python scripts/ci_ranger_shared.py DIRECTORY
where DIRECTORY is an existing, writable, disk-backed fixture directory. Images must be cached.
Each run uses a new internal network, client configurations, storage database and payload.
"""

import argparse
import hashlib
import os
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import ExitStack
from pathlib import Path

from tests.test_ranger import DUNE, World
from tests.torrents import make_torrent
from torrentlinker.deluge import DelugeApi
from torrentlinker.domain import PathMapping
from torrentlinker.file_annotations import seeds_of, seeds_under
from torrentlinker.file_tasks import Tasks
from torrentlinker.paths import MappedStorageClient, PathMapper
from torrentlinker.qbit import QbitApi
from torrentlinker.ranger import RangerQueue
from torrentlinker.torrent_meta import read_torrent

QBIT = "qbittorrentofficial/qbittorrent-nox:5.2.4-1"
DELUGE = "lscr.io/linuxserver/deluge:2.2.0"


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True).strip()


def wait_for(description, probe):
    deadline = time.monotonic() + 90
    error = None
    while time.monotonic() < deadline:
        try:
            if value := probe():
                return value
        except Exception as exc:
            error = exc
        time.sleep(0.3)
    raise RuntimeError(f"Timed out waiting for {description}") from error


def launch(base, payload, network, name, image, cleanup):
    mounts = []
    profile = base / name / "config"
    for folder in ("config", "tmp", "var/tmp", "dev/shm", "downloads"):
        path = base / name / folder
        path.mkdir(parents=True)
        mounts.extend(["-v", f"{path}:/{folder}"])
    if image == QBIT:
        subprocess.run([sys.executable, "scripts/qbit_sandbox.py", profile, "--docker"], check=True)
    container = f"{network}-{name}"
    docker(
        "run",
        "--pull=never",
        "-d",
        "--network",
        network,
        "--name",
        container,
        "-e",
        f"PUID={os.getuid()}",
        "-e",
        f"PGID={os.getgid()}",
        "-e",
        "QBT_LEGAL_NOTICE=confirm",
        *mounts,
        "-v",
        f"{payload}:/media-{name}",
        image,
    )
    cleanup.callback(docker, "rm", "-fv", container)
    ip = docker(
        "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", container
    )
    return container, f"http://{ip}:{8080 if image == QBIT else 8112}"


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def exercise(base, secondary, size):
    world = World(base)
    links = world.root / "Links"
    links.mkdir()
    (world.old / DUNE / f"{DUNE}.mkv").write_bytes(os.urandom(size))
    torrent = make_torrent(world.old / DUNE)
    meta = read_torrent(torrent)
    original = {name: digest(world.old / name) for name in meta.files}
    neighbour = world.old / "IMG_3310.mov"
    neighbour_digest = digest(neighbour)
    network = f"tl-ranger-{uuid.uuid4().hex[:12]}"
    with ExitStack() as cleanup:
        docker("network", "create", "--internal", network)
        cleanup.callback(docker, "network", "rm", network)
        hosts = {
            name: launch(base, world.root, network, name, image, cleanup)
            for name, image in [
                ("qbit", QBIT),
                (secondary, DELUGE if secondary == "deluge" else QBIT),
            ]
        }
        if secondary == "deluge":
            subprocess.run(
                [sys.executable, "scripts/deluge_sandbox.py", hosts[secondary][1]], check=True
            )

        def connect():
            clients = {}
            for name, (_, address) in hosts.items():
                api = DelugeApi(address, "deluge") if name == "deluge" else QbitApi(address, "", "")
                wait_for(f"{name} API", api.check)
                mapper = PathMapper([PathMapping(str(world.root), f"/media-{name}")])
                clients[name] = MappedStorageClient(api, mapper)
            return clients

        clients = connect()
        for name, client in clients.items():
            assert client.add(torrent, str(world.old), []).lower() == meta.infohash
            client.recheck(meta.infohash)

            def ready(client=client):
                job = client.torrent(meta.infohash)
                return job and job.progress == 1 and "checking" not in job.state.lower()

            wait_for(f"{name} initial recheck", ready)
            time.sleep(1)
            client.start(meta.infohash)

        def verify(stage, restored):
            shared_inodes = {}
            for name, client in clients.items():

                def seeding(client=client):
                    job = client.torrent(meta.infohash)
                    return (
                        job
                        if job
                        and job.progress == 1
                        and job.state in {"uploading", "stalledUP", "forcedUP"}
                        else None
                    )

                job = wait_for(f"{name} seeding {stage}", seeding)
                if restored:
                    assert job.save_path == world.old and job.files == meta.files
                elif name == "qbit":
                    assert job.save_path == world.films
                else:
                    assert job.save_path.parent == links and job.files == meta.files
                actual = []
                for relative in job.files:
                    path = job.save_path / relative
                    if path.is_symlink():
                        path = world.root / Path(os.readlink(path)).relative_to(f"/media-{name}")
                    checksum = digest(path)
                    actual.append(checksum)
                    if restored or name != "qbit":
                        assert checksum == original[relative]
                    identity = (path.stat().st_dev, path.stat().st_ino)
                    assert shared_inodes.setdefault(checksum, identity) == identity
                assert sorted(actual) == sorted(original.values())
                print(stage, name, job.state, job.progress, job.save_path, flush=True)
            assert digest(neighbour) == neighbour_digest

        def restart():
            docker("restart", *(container for container, _ in hosts.values()))
            return connect()

        def attach_worker():
            def seeds():
                return seeds_of([(k, k, c.torrent(meta.infohash)) for k, c in clients.items()])

            world.board.seeds = seeds
            world.board.client_of = clients.__getitem__
            world.board.link_root_of = lambda _: str(links)
            world.tasks = Tasks(
                world.storage,
                seeds=lambda path: seeds_under(path, seeds()),
                client_of=clients.__getitem__,
                link_root_of=world.board.link_root_of,
                threaded=False,
            )
            world.queue = RangerQueue(world.data, world.board, lambda: world.tasks)
            world.tasks.planner = world.queue.planner

        verify("original", True)
        attach_worker()
        world.organise()
        world.queue.enqueue(
            "Ranger",
            "owner",
            [{"top": str(world.old / DUNE), "prov": str(world.old), "kind": "film"}],
        )
        task = world.tasks.snapshot()[0]
        assert task["state"] == "done", task["items"][0].get("reason")
        operation = task["items"][0]["operation"]
        assert not (world.old / DUNE).exists()
        verify("after move", False)
        clients = restart()
        verify("after restart", False)
        attach_worker()
        world.tasks.undo_operation(operation, "owner")
        assert (
            next(row for row in world.storage.journal() if row["id"] == operation)["state"]
            == "undone"
        )
        verify("after undo", True)
        clients = restart()
        verify("after undo and restart", True)
        assert not list(links.iterdir()) and not list(world.films.iterdir())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--secondary", choices=["deluge", "qbit2"], default="deluge")
    parser.add_argument("--bytes", type=int, default=96 * 1024 * 1024)
    args = parser.parse_args()
    root = args.directory.resolve(strict=True)
    fstype = subprocess.check_output(["findmnt", "-T", root, "-no", "FSTYPE"], text=True).strip()
    if fstype in {"tmpfs", "ramfs"}:
        parser.error("Choose a disk-backed fixture directory.")
    with tempfile.TemporaryDirectory(prefix="tl-ranger-", dir=root) as scratch:
        exercise(Path(scratch), args.secondary, args.bytes)
