import os
from pathlib import Path

import pytest

from tests.test_release_sandbox import load
from torrentlinker.webhooks import Webhooks

fixture = load("release_receivers")


def test_optional_native_receivers_use_pinned_images_and_only_case_storage(tmp_path):
    for role, image in (("gotify", fixture.sandbox.GOTIFY), ("ntfy", fixture.sandbox.NTFY)):
        cmd = fixture.sandbox.command(role, tmp_path, instance="l14-" + role)
        assert image in cmd and "@sha256:" in image and "--pull=never" in cmd
        assert "-p" not in cmd and "--read-only" in cmd and "--dns=127.0.0.1" in cmd
        mounts = [cmd[i + 1] for i, t in enumerate(cmd) if t == "-v"]
        assert len(mounts) == 3 and all(m.startswith(str(tmp_path) + "/") for m in mounts)
        assert f"{tmp_path}/runtime/{role}/tmp:/tmp" in mounts
        assert f"{tmp_path}/runtime/{role}/shm:/dev/shm" in mounts


def test_native_http_formats_and_gotify_storage_survive_restart(tmp_path):
    from tests.test_release_live import LIVE

    if not LIVE:
        pytest.skip("requires the isolated release network")
    case = Path(os.environ["TL_REL_DATA"]) / "scenarios" / (tmp_path.parent.name + "-l14")
    case.mkdir()
    with fixture.receivers(case) as receivers:
        hooks = Webhooks(tmp_path, {})
        try:
            for fmt in fixture.ROLES:
                assert receivers.snapshot(fmt) == []
                hooks.add(fmt, receivers.url(fmt, native=True), fmt, ["downloads"])
            assert hooks.notify("requests", "Excluded") == 0
            assert hooks.notify("downloads", "Été à la mer", "Réception réussie") == 3
            assert hooks.deliver() == 3
            receipts = {fmt: receivers.snapshot(fmt) for fmt in fixture.ROLES}
            assert all(len(messages) == 1 for messages in receipts.values())
            for messages in receipts.values():
                assert (
                    messages[0]["title"] == "Été à la mer"
                    and messages[0]["message"] == "Réception réussie"
                )
            assert receipts["ntfy"][0]["tags"] == ["downloads"]
            assert receipts["gotify"][0]["priority"] == 5
            assert receipts["json"][0]["category"] == "downloads"
            stopped = receivers.stop_gotify()
            assert receivers.start_gotify() == stopped
            assert receivers.snapshot("gotify") == receipts["gotify"]
            assert hooks.deliver() == 0
        finally:
            hooks.close()
