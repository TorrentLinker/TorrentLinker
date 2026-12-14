"""Private-network tracker profile for the household approval scenarios."""

from __future__ import annotations

import json
from contextlib import contextmanager
from pathlib import Path

from tests.test_release_completion_live import remove
from tests.test_release_live import sandbox
from tests.test_release_sandbox import load

GIB = 1024**3
UPLOADED = 16 * GIB
DOWNLOADED = 12 * GIB


def set_profile(
    case: Path, *, uploaded=UPLOADED, downloaded=DOWNLOADED, silver=False, free=False, mode=None
):
    if mode not in (None, 401, 404, 429, "slow"):
        raise ValueError("Unsupported profile fixture mode")
    path = case / "profile-service/c411/account-profile.json"
    payload = {
        "mode": mode,
        "profile": {
            "id": "42040",
            "username": "household-fixture",
            "zen": {"balance": 0},
            "class": {"slug": "fixture"},
            "download": {"allowed": True},
            "transfer": {
                "uploaded": {"total": uploaded, "actual": uploaded, "credit": 0},
                "downloaded": {"total": downloaded, "actual": downloaded, "credit": 0},
            },
            "freeleech": {"active": free},
            "silverLeech": silver,
        },
    }
    pending = path.with_suffix(".next")
    pending.write_text(json.dumps(payload))
    pending.replace(path)


def profile_reads(case: Path):
    log = case / "profile-service/c411/log/http.jsonl"
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


@contextmanager
def profile_service(case: Path):
    root = case / "profile-service"
    fixture = root / "c411"
    (fixture / "log").mkdir(parents=True)
    (fixture / "account").write_text("42040")
    set_profile(case)
    sandbox.make_pki(root / "pki", c411=True)
    mounts = sandbox.runtime_mounts(root, "c411")
    for path in mounts.values():
        path.mkdir(parents=True)
        path.chmod(0o1777)
    role = "l6-profile"
    cmd = sandbox.command("c411", root, instance=role)
    alias = cmd.index("--network-alias")
    assert cmd[alias + 1] == "c411.org"
    del cmd[alias : alias + 2]
    cmd.insert(2, "--pull=never")
    identifier = sandbox.run(*cmd)
    checks = load("release_completion_client")
    mounts.update({"/fixture": fixture, "/log": fixture / "log", "/pki": root / "pki"})
    try:
        spec = checks.checked(identifier, role, mounts)
        network = spec["NetworkSettings"]["Networks"][sandbox.NETWORK]
        assert "c411.org" not in (network.get("Aliases") or [])
        sandbox.wait(["c411"], seconds=40, instances={"c411": role})
        yield network["IPAddress"]
        assert not [
            r
            for r in profile_reads(case)
            if r["path"] == "/unknown" or (r["path"] == "/api/torznab" and r["status"] == 404)
        ]
    finally:
        remove(identifier, role, mounts, checks)
