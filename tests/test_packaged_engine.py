"""The VPN engine each installer carries is the checked one, and the app finds it there."""

import hashlib
import importlib.util
import io
import os
import re
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

from torrentlinker import network

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def engine(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("packaging_engine", ROOT / "packaging/engine.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    files = {"sing-box": b"program", "sing-box.exe": b"windows program", "LICENSE": b"licence"}
    for build in module.FINGERPRINTS:
        folder = f"sing-box-{module.VERSION}-{build.split('.')[0]}"
        data = io.BytesIO()
        if build.endswith(".zip"):
            with zipfile.ZipFile(data, "w") as packed:
                for name, content in files.items():
                    packed.writestr(f"{folder}/{name}", content)
        else:
            with tarfile.open(fileobj=data, mode="w:gz") as packed:
                for name, content in files.items():
                    member = tarfile.TarInfo(f"{folder}/{name}")
                    member.size = len(content)
                    packed.addfile(member, io.BytesIO(content))
        (tmp_path / f"sing-box-{module.VERSION}-{build}").write_bytes(data.getvalue())
        monkeypatch.setitem(module.FINGERPRINTS, build, hashlib.sha256(data.getvalue()).hexdigest())
    return module


@pytest.mark.parametrize(
    ("system", "machine", "name", "content"),
    [
        ("win32", "AMD64", "sing-box.exe", b"windows program"),
        ("darwin", "arm64", "sing-box", b"program"),
        ("linux", "x86_64", "sing-box", b"program"),
    ],
)
def test_each_system_gets_its_engine_and_its_licence(
    engine, tmp_path, system, machine, name, content
):
    program, licence = engine.fetch(engine.build_for(system, machine), tmp_path)
    assert program.name == name and program.read_bytes() == content
    assert os.access(program, os.X_OK) and licence.read_bytes() == b"licence"


def test_another_file_than_the_checked_one_is_refused(engine, tmp_path):
    build = engine.build_for("linux", "x86_64")
    archive = tmp_path / f"sing-box-{engine.VERSION}-{build}"
    archive.write_bytes(archive.read_bytes() + b"x")
    with pytest.raises(SystemExit, match="not the file that was checked"):
        engine.fetch(build, tmp_path)
    assert not archive.exists() and not (tmp_path / "linux-amd64/sing-box").exists()


def test_a_system_without_a_checked_engine_stops_the_build(engine):
    with pytest.raises(SystemExit, match="No checked sing-box"):
        engine.build_for("linux", "riscv64")


def test_the_installers_and_the_docker_image_carry_the_same_version():
    source = (ROOT / "packaging/engine.py").read_text()
    docker = (ROOT / "Dockerfile").read_text()
    version = re.search(r'^VERSION = "(.+)"', source, re.M)[1]
    assert set(re.findall(r"sing-box/releases/download/v([\d.]+)/", docker)) == {version}
    assert re.search(r'"linux-amd64.tar.gz": "(\w+)"', source)[1] in docker
    assert f"## sing-box {version}" in (ROOT / "docs/third-party.md").read_text()


def test_the_app_uses_the_engine_it_carries(tmp_path, monkeypatch):
    monkeypatch.delenv("TL_SING_BOX", raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    own = tmp_path / ("sing-box.exe" if sys.platform == "win32" else "sing-box")
    own.write_bytes(b"program")
    own.chmod(0o755)
    assert network.engine_path() == str(own)
