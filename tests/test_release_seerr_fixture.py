import os
from pathlib import Path

import pytest

from tests.test_release_sandbox import load

fixture = load("release_seerr")


def test_fixture_commands_only_mount_its_own_config_and_runtime(tmp_path):
    for app, config in (("ombi", "/config"), ("jellyseerr", "/app/config")):
        cmd = fixture.sandbox.command(app, tmp_path, instance="l8-" + app)
        assert "--pull=never" in cmd and "--network" in cmd and "-p" not in cmd
        assert "--dns=127.0.0.1" in cmd
        assert ("api.github.com:127.0.0.1" in cmd) == (app == "jellyseerr")
        assert set(cmd[i + 1] for i, v in enumerate(cmd) if v == "-v") == {
            f"{tmp_path}/config/{app}:{config}",
            f"{tmp_path}/runtime/{app}/tmp:/tmp",
            f"{tmp_path}/runtime/{app}/shm:/dev/shm",
        }


@pytest.mark.parametrize("kind", ["seerr", "ombi"])
def test_two_rounds_are_visible_in_native_api(tmp_path, kind):
    from tests.test_release_live import LIVE

    if not LIVE:
        pytest.skip("requires the isolated release network")
    case = Path(os.environ["TL_REL_DATA"]) / "scenarios" / (tmp_path.parent.name + "-l8-" + kind)
    case.mkdir()
    with fixture.source(case, kind) as native:
        original = native.snapshot()
        users = {u["name"].lower(): u for u in original["users"]}
        requests = {r["tmdb"]: r for r in original["requests"]}
        assert {"admin", "alice", "bob"} <= users.keys()
        assert (
            requests["603"]["state"] == "pending"
            and requests["603"]["user"] == users["alice"]["id"]
        )
        assert requests["27205"]["state"] == "other"
        if kind == "seerr":
            assert users["alice"]["requests_per_week"] == 5
            assert requests["1396"]["seasons"] == [1]
        result = native.stage2()
        edited = {u["name"].lower(): u for u in result["users"]}
        after = {r["tmdb"]: r for r in result["requests"]}
        assert len(edited) == len(users) + 1 and len(after) == len(requests) + 1
        assert edited["alice upstream"]["id"] == users["alice"]["id"]
        assert edited["alice upstream"]["requests_per_week"] == (9 if kind == "seerr" else None)
        assert after["603"] == {**requests["603"], "state": "other"}
        assert after["680"]["user"] == edited["dana"]["id"] and after["680"]["state"] == "pending"
        assert native.snapshot() == result
