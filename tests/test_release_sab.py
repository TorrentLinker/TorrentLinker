"""The real L5 Usenet receiver records the descriptor and keeps its native queue paused."""

import os
from pathlib import Path

import pytest

from tests.test_release_sandbox import load, sandbox
from torrentlinker.usenet import SabnzbdApi


def test_sab_uses_internal_network_and_case_storage(tmp_path):
    command = sandbox.command("sabnzbd", tmp_path, instance="l5-sab")
    assert command[command.index("--network") + 1] == sandbox.NETWORK
    assert command[command.index("--label") + 1] == sandbox.LABEL
    assert "-p" not in command and "--publish" not in command
    mounts = {
        arg.split(":")[1]: Path(arg.split(":")[0])
        for i, arg in enumerate(command)
        if i and command[i - 1] == "-v"
    }
    assert {"/config", "/downloads", "/tmp", "/dev/shm", "/run"} <= mounts.keys()
    assert all(path.is_relative_to(tmp_path) for path in mounts.values())


@pytest.mark.skipif(
    not os.environ.get("TL_REL_DATA"), reason="requires the isolated release sandbox"
)
def test_paused_sab_accepts_and_keeps_the_exact_generated_nzb(tmp_path):
    fixture = load("release_sab")
    case = Path(os.environ["TL_REL_DATA"]) / "scenarios" / tmp_path.parent.name
    case.mkdir(parents=True, exist_ok=False)
    nzb = b"""<?xml version="1.0" encoding="UTF-8"?>
<nzb xmlns="http://www.newzbin.com/DTD/2003/nzb">
<file poster="fixture" date="1700000000" subject='"harbour.mkv" yEnc (1/1)'>
<groups><group>alt.test</group></groups>
<segments><segment bytes="16384" number="1">harbour@example.invalid</segment></segments>
</file></nzb>"""
    with fixture.paused_sab(case) as sab:
        api = SabnzbdApi(sab.native_url, api_key=sab.key)
        assert sab.jobs() == []
        identifier = api.add("Harbour test", nzb)
        assert [job["nzo_id"] for job in sab.jobs()] == [identifier]
        assert sab.backup_matches(nzb)
