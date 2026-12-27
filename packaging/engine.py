"""The VPN engine the installers carry: sing-box's own release for this system, unmodified.

    python packaging/engine.py        fetches it, checks it and prints where it is

The spec calls it, so every build has it. Its version is the Dockerfile's.
"""

import hashlib
import io
import platform
import sys
import tarfile
import zipfile
from pathlib import Path

VERSION = "1.14.11"
RELEASE = f"https://github.com/SagerNet/sing-box/releases/download/v{VERSION}/"
FINGERPRINTS = {
    "linux-amd64.tar.gz": "4ee312005becc6cdb9315508f42238d2908eac62cde895d2000aa278ec7feeec",
    "windows-amd64.zip": "8cccfc8e6c8f1fe5c52095f62140b86c0b507a94b94010db4281b7dec7c27405",
    "darwin-arm64.tar.gz": "d0a70b99f597a6c8fdda1e74f3d378f534dea04c2ca43517f25717545b33f01a",
    "darwin-amd64.tar.gz": "b279108c39f7ad7c5c949e41abf451277df2ef6b09c5561739d2df63eb53607b",
}
FOLDER = Path(__file__).resolve().parents[1] / "build" / "engine"


def build_for(system: str = sys.platform, machine: str = "") -> str:
    machine = (machine or platform.machine()).lower()
    processor = {"x86_64": "amd64", "amd64": "amd64", "arm64": "arm64", "aarch64": "arm64"}
    name = {"win32": "windows", "darwin": "darwin", "linux": "linux"}.get(system, system)
    build = f"{name}-{processor.get(machine, machine)}" + (
        ".zip" if name == "windows" else ".tar.gz"
    )
    if build not in FINGERPRINTS:
        raise SystemExit(f"No checked sing-box for {system} on {machine}.")
    return build


def fetch(build: str = "", folder: Path = FOLDER) -> tuple[Path, Path]:
    """The program and its licence. The archive is downloaded once and checked each time."""
    build = build or build_for()
    archive = folder / f"sing-box-{VERSION}-{build}"
    if not archive.exists():
        import httpx  # the app's own dependency, with its certificates

        answer = httpx.get(RELEASE + archive.name, follow_redirects=True, timeout=120)
        answer.raise_for_status()
        folder.mkdir(parents=True, exist_ok=True)
        archive.write_bytes(answer.content)
    data = archive.read_bytes()
    if hashlib.sha256(data).hexdigest() != FINGERPRINTS[build]:
        archive.unlink()
        raise SystemExit(f"{archive.name} is not the file that was checked. It was removed.")
    inside = f"sing-box-{VERSION}-{build.split('.')[0]}/"
    name = "sing-box.exe" if build.endswith(".zip") else "sing-box"
    out = folder / build.split(".")[0]
    out.mkdir(exist_ok=True)
    program, licence = out / name, out / "sing-box.txt"
    if build.endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(data)) as packed:
            program.write_bytes(packed.read(inside + name))
            licence.write_bytes(packed.read(inside + "LICENSE"))
    else:
        with tarfile.open(fileobj=io.BytesIO(data)) as packed:
            for member, target in ((name, program), ("LICENSE", licence)):
                content = packed.extractfile(inside + member)
                assert content is not None
                target.write_bytes(content.read())
    program.chmod(0o755)
    return program, licence


if __name__ == "__main__":
    print(*fetch(), sep="\n")
