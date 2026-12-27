"""L17: inspect a locally built Linux AppImage and run its real desktop smoke checks."""

from __future__ import annotations

import base64
import csv
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

import pytest

APPIMAGE = os.environ.get("TL_REL_LINUX_APPIMAGE")
pytestmark = pytest.mark.skipif(
    not APPIMAGE, reason="requires the local release candidate AppImage"
)


def test_packaged_desktop_starts_and_identifies_its_crash_frame(tmp_path):
    assert APPIMAGE
    image = Path(APPIMAGE).resolve(strict=True)
    with image.open("rb") as stream:
        header = stream.read(20)
        assert header[:5] == b"\x7fELF\x02" and header[8:11] == b"AI\x02"
        assert int.from_bytes(header[18:20], "little") == 62  # x86-64
        stream.seek(0)
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    offset = subprocess.check_output([image, "--appimage-offset"], text=True, timeout=30).strip()
    assert offset.isdecimal()
    listing = subprocess.check_output(
        ["unsquashfs", "-o", offset, "-ls", image], text=True, timeout=30
    )
    paths = {p.removeprefix("squashfs-root/") for p in listing.splitlines()}
    (record,) = [
        p
        for p in paths
        if re.fullmatch(r"usr/bin/_internal/torrentlinker-[^/]+\.dist-info/RECORD", p)
    ]
    assert {"AppRun", "usr/bin/torrentlinker", "torrentlinker.desktop"} <= paths
    assert any(p.endswith("/libpulse.so.0") for p in paths)
    assert not any(Path(p).name.startswith(("libstdc++.so", "libgcc_s.so")) for p in paths)
    content = subprocess.check_output(
        ["unsquashfs", "-o", offset, "-cat", image, record], text=True, timeout=30
    )
    records = list(csv.reader(content.splitlines()))
    source = Path(__file__).parents[1] / "src"
    digests = {}
    for module in (
        "torrentlinker/app.py",
        "torrentlinker/agent/desktop.py",
        "torrentlinker/member_requests.py",
        "torrentlinker/gui/settings_view.py",
    ):
        body = (source / module).read_bytes()
        checksum = hashlib.sha256(body)
        encoded = base64.urlsafe_b64encode(checksum.digest()).decode().rstrip("=")
        assert [module, "sha256=" + encoded, str(len(body))] in records, module
        digests[module] = checksum.hexdigest()
    app = (source / "torrentlinker/app.py").read_bytes()

    env = {
        k: os.environ[k]
        for k in (
            "DISPLAY",
            "XAUTHORITY",
            "LANG",
            "LC_ALL",
            "QT_QPA_PLATFORM",
            "QTWEBENGINE_CHROMIUM_FLAGS",
        )
        if k in os.environ
    }
    for key in (
        "HOME",
        "XDG_DATA_HOME",
        "XDG_CONFIG_HOME",
        "XDG_CACHE_HOME",
        "XDG_RUNTIME_DIR",
        "TMPDIR",
    ):
        directory = tmp_path / key.lower()
        directory.mkdir(mode=0o700)
        env[key] = str(directory)
    env.update(PATH=os.defpath, APPIMAGE_EXTRACT_AND_RUN="1")
    result = subprocess.run(
        [image, "--smoke-test"],
        cwd=tmp_path,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=240,
    )
    (tmp_path / "packaged-smoke.log").write_text(result.stdout)
    assert result.returncode == 0, result.stdout[-8000:]
    passed = re.findall(r"Smoke check passed: (.+?) in [\d.]+s", result.stdout)
    assert passed == ["assets", "crash draft", "WebView", "window", "media", "Library", "MCP"]
    assert "smoke test OK" in result.stdout.splitlines()
    frame = re.search(r"^Sanitized crash frame: app\.py:(\d+)$", result.stdout, re.MULTILINE)
    assert (
        frame
        and b'raise RuntimeError("private-smoke-marker")' in app.splitlines()[int(frame[1]) - 1]
    )
    assert "private-smoke-marker" not in result.stdout
    proof = (
        Path(os.environ.get("TL_REL_EVIDENCE", str(tmp_path)))
        / "linux-package"
        / tmp_path.parent.name
    )
    proof.mkdir(parents=True)
    (proof / "appimage.json").write_text(
        json.dumps(
            {
                "sha256": digest,
                "size": image.stat().st_size,
                "platform": "linux-x86_64",
                "record": record,
                "sources_sha256": digests,
                "frame": f"app.py:{frame[1]}",
                "smoke": passed,
            },
            indent=2,
        )
    )
