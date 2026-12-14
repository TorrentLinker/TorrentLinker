"""L10 synthetic IRC fixture conformance, including the native Ergo server."""

import os
import time
from pathlib import Path

import pytest

from tests.test_release_sandbox import load

irc_fixture = load("release_irc")


def test_case_mounts_and_immutable_image(tmp_path):
    cmd = irc_fixture.sandbox.command("irc", tmp_path, instance="l10-irc")
    assert "--pull=never" in cmd and "--read-only" in cmd
    assert "-p" not in cmd and cmd[cmd.index("--network") + 1] == "tl-release-net"
    assert cmd[-1].endswith(
        "@sha256:72db5b93b437ea0512fb79d9d4d035f0916ccba07ed736dec19e8d5b5a73f972"
    )
    assert f"tl.scenario={tmp_path.name}" in cmd
    assert set(cmd[i + 1] for i, v in enumerate(cmd) if v == "-v") == {
        f"{tmp_path}/irc:/ircd",
        f"{tmp_path}/runtime/irc/tmp:/tmp",
        f"{tmp_path}/runtime/irc/shm:/dev/shm",
    }


def test_native_listener_observes_bot_reconnect_burst_and_server_restart(tmp_path):
    from tests.test_release_live import LIVE

    if not LIVE:
        pytest.skip("requires the isolated release network")
    case = Path(os.environ["TL_REL_DATA"]) / "scenarios" / (tmp_path.parent.name + "-irc-native")
    case.mkdir()
    with irc_fixture.fixture(case, instance="l10-irc-probe") as irc:
        with irc.listener("tl-probe") as peer:
            irc.wait_member("tl-probe")
            first = irc.send("fixture before reconnect")
            assert peer.receive() == (irc.nick, "fixture before reconnect")
            irc.disconnect()
            irc.connect()
            lines = [f"fixture after reconnect {i}" for i in range(6)]
            receipts = irc.burst(lines)
            assert first <= receipts[0] <= receipts[-1] <= time.monotonic()
            assert [peer.receive() for _ in lines] == [(irc.nick, line) for line in lines]
            for bad in (["bad\r\nJOIN #other"], ["x"] * 13, ["é" * 251]):
                with pytest.raises(ValueError):
                    irc.burst(bad)
        irc.restart()
        assert irc.generation == 2
        with irc.listener("tl-probe") as peer:
            irc.wait_member("tl-probe")
            irc.send("fixture after restart")
            assert peer.receive() == (irc.nick, "fixture after restart")
    assert not irc_fixture.sandbox.run("docker", "ps", "-aq", "--filter", f"id={irc.cid}")
