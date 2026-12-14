"""L4 phase recovery never touches a stale or unrelated container."""

import json

import pytest

from tests.test_release_failure_live import ENV, Case, sandbox


def test_a_stale_resume_manifest_cannot_cleanup_other_containers(tmp_path, monkeypatch):
    monkeypatch.setitem(ENV, "TL_REL_EVIDENCE", str(tmp_path))
    case = Case(tmp_path, "stall")
    ids = {role: f"{i:064x}" for i, role in enumerate(case.instances, 1)}
    images = dict.fromkeys(ids, "sha256:" + "1" * 64)
    case.manifest.write_text(json.dumps({"ids": ids, "images": images, "rows": {}}))
    calls = []
    stale = "name"

    def docker(*args):
        calls.append(args)
        assert args[:2] == ("docker", "inspect")
        identifier = args[2]
        role = next(k for k, v in ids.items() if v == identifier)
        command = sandbox.command(role, tmp_path, instance=case.instances[role])
        mounts = []
        for i, arg in enumerate(command):
            if arg == "-v":
                source, target, *_ = command[i + 1].split(":")
                mounts.append({"Source": source, "Destination": target, "Type": "bind"})
        if role == "tl" and stale == "mount":
            mounts[0]["Source"] = "/another-case"
        name = case.instances[role] if role != "tl" or stale != "name" else "unrelated"
        return json.dumps(
            [
                {
                    "Id": identifier,
                    "Image": images[role],
                    "Name": "/tlrel-" + name,
                    "HostConfig": {"PortBindings": {}},
                    "Mounts": mounts,
                    "Config": {"Labels": {"tl.throwaway": "release-beta52"}},
                    "NetworkSettings": {"Networks": {"tl-release-net": {}}},
                }
            ]
        )

    monkeypatch.setattr(sandbox, "run", docker)
    with pytest.raises(ValueError):
        case.resume()
    case.close()
    assert case.ids == {}
    stale = ""
    case.resume()
    stale = "mount"
    with pytest.raises(ValueError):
        case.lifecycle("tl", "stop")
    assert all(call[:2] == ("docker", "inspect") for call in calls)
