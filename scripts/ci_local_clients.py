"""Run the Linux CI client matrix in disposable profiles and containers."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from contextlib import ExitStack, contextmanager
from pathlib import Path

PYTHON = sys.executable


def run(*command: str, **env: str) -> None:
    subprocess.run(command, check=True, env={**os.environ, **env})


def tests(*files: str, **env: str) -> None:
    run(PYTHON, "-m", "pytest", "-q", "-rs", *files, **env)


@contextmanager
def container(image: str, port: int, *options: str):
    container_id = subprocess.check_output(
        ["docker", "run", "-d", "-p", f"127.0.0.1::{port}", *options, image], text=True
    ).strip()
    try:
        address = subprocess.check_output(
            ["docker", "port", container_id, f"{port}/tcp"], text=True
        ).splitlines()[0]
        yield address
    finally:
        run("docker", "rm", "-fv", container_id)


def wait_for_http(url: str, expected: int = 200) -> None:
    for _ in range(60):
        try:
            with urllib.request.urlopen(url, timeout=2) as response:
                if response.status == expected:
                    return
        except urllib.error.HTTPError as error:
            if error.code == expected:
                return
        except OSError:
            pass
        time.sleep(0.5)
    raise TimeoutError(f"{url} did not return HTTP {expected}")


def stop(process: subprocess.Popen) -> None:
    if process.poll() is None:
        process.terminate()
    try:
        process.wait(timeout=30)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def qbit_native(work: Path, tag: str) -> None:
    directory = work / tag
    directory.mkdir()
    binary = directory / "x86_64-qbittorrent-nox"
    run(
        "gh",
        "release",
        "download",
        tag,
        "--repo",
        "userdocs/qbittorrent-nox-static",
        "--pattern",
        binary.name,
        "--dir",
        str(directory),
    )
    binary.chmod(0o700)
    endpoints = {}
    with ExitStack() as stack:
        for mode in ("plain", "auth"):
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            profile = directory / mode
            run(
                PYTHON,
                "scripts/qbit_sandbox.py",
                str(profile),
                str(port),
                *(["--auth"] if mode == "auth" else []),
            )
            log = stack.enter_context((directory / f"{mode}.log").open("w"))
            process = subprocess.Popen(
                [binary, f"--profile={profile}"], stdin=subprocess.DEVNULL, stdout=log, stderr=log
            )
            stack.callback(stop, process)
            url = f"http://127.0.0.1:{port}"
            wait_for_http(url + "/api/v2/app/version", 403 if mode == "auth" else 200)
            if process.poll() is not None:
                raise RuntimeError(f"The sandbox exited. See {log.name}")
            endpoints[mode] = url
        tests(
            "tests/test_qbit_integration.py",
            TL_QBIT_SANDBOX=endpoints["plain"],
            TL_QBIT_SANDBOX_AUTH=endpoints["auth"],
            TL_QBIT_SANDBOX_AUTH_PASSWORD_FILE=str(directory / "auth/password"),
        )


def docker_clients(work: Path) -> None:
    identity = ["-e", f"PUID={os.getuid()}", "-e", f"PGID={os.getgid()}"]
    nas = work / "nas"
    nas.mkdir()
    profile = work / "qbit-profile"
    run(PYTHON, "scripts/qbit_sandbox.py", str(profile), "--docker")
    with container(
        "qbittorrentofficial/qbittorrent-nox:5.2.4-1",
        8080,
        *identity,
        "-e",
        "QBT_LEGAL_NOTICE=confirm",
        "-v",
        f"{profile}:/config",
        "-v",
        f"{nas}:/data",
    ) as address:
        url = f"http://{address}"
        wait_for_http(url + "/api/v2/app/version")
        tests("tests/test_docker_paths.py", TL_QBIT_DOCKER=url, TL_QBIT_DOCKER_DATA=str(nas))

    for name, version, port in (
        ("deluge", "2.1.1", 8112),
        ("deluge", "2.2.0", 8112),
        ("transmission", "4.1.3", 9091),
    ):
        image = f"lscr.io/linuxserver/{name}:{version}"
        # As in CI, each client has its own folders: the fixtures create the same names.
        shared, nas = work / f"{name}-{version}-shared", work / f"{name}-{version}-nas"
        shared.mkdir()
        nas.mkdir()
        with (
            container(image, port, *identity, "-v", f"{shared}:{shared}") as a,
            container(image, port, *identity, "-v", f"{nas}:/data") as b,
        ):
            urls = [f"http://{a}", f"http://{b}"]
            for url in urls:
                run(PYTHON, f"scripts/{name}_sandbox.py", url)
            prefix = "TL_" + name.upper()
            tests(
                f"tests/test_{name}_integration.py",
                f"tests/test_{name}_docker_paths.py",
                **{
                    prefix + "_SANDBOX": urls[0],
                    prefix + "_DATA": str(shared),
                    prefix + "_DOCKER": urls[1],
                    prefix + "_DOCKER_DATA": str(nas),
                },
            )

    shared = work / "rtorrent-shared"
    shared.mkdir()
    run("docker", "build", "--network", "host", "-t", "tl-rtorrent", "scripts/rtorrent")
    with container(
        "tl-rtorrent", 5000, "-u", f"{os.getuid()}:{os.getgid()}", "-v", f"{shared}:{shared}"
    ) as address:
        url = f"scgi://{address}"
        run(PYTHON, "scripts/rtorrent_sandbox.py", url)
        tests(
            "tests/test_rtorrent_integration.py",
            TL_RTORRENT_SANDBOX=url,
            TL_RTORRENT_DATA=str(shared),
        )


if __name__ == "__main__":
    # Keep fixture logs and failed data inside the same disposable CI run directory.
    work = Path(tempfile.mkdtemp(prefix="clients-", dir=Path.cwd().parent))
    for tag in ("release-4.6.7_v2.0.10", "release-5.2.4_v2.0.15"):
        qbit_native(work, tag)
    docker_clients(work)
    run(
        "docker",
        "build",
        "--network",
        "host",
        "--build-arg",
        f"SEED_UID={os.getuid()}",
        "-t",
        "torrentlinker-sftp-test:118",
        "tests/docker/seedbox",
    )
    tests(
        "tests/test_seedbox_docker.py",
        "tests/test_transfer_docker.py",
        TL_MULTI_DOCKER="1",
        TL_SEEDBOX_DOCKER="1",
        TL_WEB_BROWSER="1",
    )
