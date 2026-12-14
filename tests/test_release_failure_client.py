"""L4 loses confirmation only after the real scenario Transmission accepts its exact add."""

import base64
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from tests.test_release_sandbox import load


def test_gate_holds_one_accepted_add_and_counts_subsequent_attempts(tmp_path):
    fixture = load("release_failure_client")
    digest = hashlib.sha256(b"generated metainfo").hexdigest()
    infohash = "a" * 40
    calls = []

    def rpc(data, session):
        calls.append(json.loads(data)["method"])
        if not session:
            return 409, "native-session", b""
        return (
            200,
            "",
            json.dumps(
                {"result": "success", "arguments": {"torrent-added": {"hashString": infohash}}}
            ).encode(),
        )

    gate = fixture.AddGate(tmp_path, digest, infohash, rpc)
    add = json.dumps(
        {
            "method": "torrent-add",
            "arguments": {
                "metainfo": base64.b64encode(b"generated metainfo").decode(),
                "paused": False,
            },
        }
    ).encode()
    assert gate.dispatch(add, "")[0] == 409
    assert fixture.count(tmp_path / "attempt-count") == 0
    with ThreadPoolExecutor() as pool:
        first = pool.submit(gate.dispatch, add, "native-session")
        try:
            fixture.wait_file(tmp_path / "accepted", 3)
            assert not first.done() and fixture.count(tmp_path / "attempt-count") == 1
        finally:
            (tmp_path / "disconnect").touch()
        assert first.result(timeout=3) is None
    assert gate.dispatch(add, "native-session")[0] == 200
    assert fixture.count(tmp_path / "attempt-count") == 2
    assert calls == ["torrent-add"] * 3


@pytest.mark.parametrize(
    "body",
    [
        {"method": "torrent-add", "arguments": {"filename": "https://outside.invalid/file"}},
        {"method": "torrent-add", "arguments": {"metainfo": "b3RoZXI="}},
        {"method": "torrent-remove", "arguments": {"delete-local-data": True}},
        {"method": "session-set", "arguments": {"download-dir": "/other"}},
    ],
)
def test_controlled_rpc_refuses_unrelated_operations(tmp_path, body):
    fixture = load("release_failure_client")
    gate = fixture.AddGate(tmp_path, "0" * 64, "a" * 40, lambda *_: pytest.fail("forwarded"))
    assert gate.dispatch(json.dumps(body).encode(), "")[0] == 403
    expected = 1 if body["method"] == "torrent-add" else 0
    assert fixture.count(tmp_path / "rejected-count") == expected


def test_fixture_checks_both_container_mounts_before_it_can_stop_a_client(tmp_path):
    fixture = load("release_failure_client")
    spec = {
        "Name": "/tlrel-l4-transmission",
        "Id": "a" * 64,
        "Image": "sha256:test",
        "Config": {"Labels": {"tl.throwaway": "release-beta52"}},
        "HostConfig": {"PortBindings": {}},
        "NetworkSettings": {"Networks": {"tl-release-net": {}}},
        "Mounts": [
            {"Type": "bind", "Destination": "/config", "Source": str(tmp_path / "conf")},
            {"Type": "bind", "Destination": "/downloads", "Source": str(tmp_path / "data")},
        ],
    }
    mounts = {"/config": tmp_path / "conf", "/downloads": tmp_path / "data"}
    assert fixture.checked_id(spec, "l4-transmission", "sha256:test", mounts) == "a" * 64
    spec["Mounts"][0]["Source"] = str(tmp_path / "elsewhere")
    with pytest.raises(ValueError):
        fixture.checked_id(spec, "l4-transmission", "sha256:test", mounts)


def test_real_transmission_loses_an_accepted_reply_and_recovers(tmp_path):
    import os
    import shutil
    from pathlib import Path

    from tests.test_release_live import LIVE

    if not LIVE:
        pytest.skip("requires the isolated release sandbox")
    fixture = load("release_failure_client")
    sandbox = load("release_sandbox")
    base = Path(os.environ["TL_REL_DATA"]).resolve()
    case = base / "scenarios" / (tmp_path.parent.name + "-confirmation")
    case.mkdir(parents=True, exist_ok=False)
    sandbox.prepare(case)
    shutil.copyfile(base / "pki/bundle.pem", case / "pki/bundle.pem")
    payload = case / "fixture-source"
    payload.mkdir()
    (payload / "episode.txt").write_text("Local release fixture " + case.name)
    torrent, infohash = sandbox.release_media.make_torrent(payload)
    (case / "data/probe.torrent").write_bytes(torrent)
    roles = {"tl": "l4-rpc-probe-tl", "transmission": "l4-rpc-probe-transmission"}
    created = []
    try:
        for role, name in roles.items():
            cmd = sandbox.command(role, case, instance=name)
            cmd.insert(2, "--pull=never")
            created.append(sandbox.run(*cmd))
        sandbox.wait(list(roles), instances=roles)
        with fixture.held_add(
            case,
            app=roles["tl"],
            downloader=roles["transmission"],
            torrent=torrent,
            infohash=infohash,
        ) as fault:
            from tests.test_release_live import Owner

            owner = Owner(f"http://{sandbox.ip(roles['tl'])}:8787")
            try:
                owner.post("/api/setup/client", {"client": "transmission", "host": fault.url})
                with fixture.folder_sample(case, downloader=roles["transmission"]) as sample:
                    assert fault.attempts() == fault.rejected_attempts() == 0
                    folder = owner.post(
                        "/api/setup/folder",
                        {
                            "purpose": "download",
                            "local": "/data/complete",
                            "client_path": "/downloads/complete",
                        },
                    )
                    assert (
                        folder["verification"] == "existing-file"
                        and folder["sample"]["local"] == sample
                    )
                    assert folder["sample"]["client"] == sample.replace("/data/", "/downloads/", 1)
                    assert owner.get("/api/setup")["download_folder"] == "/data/complete"
                assert not (case / "data/complete" / Path(sample).name).exists()
                registrations = sandbox.rpc(
                    sandbox.ip(roles["transmission"]), "torrent-get", fields=["hashString"]
                )
                assert not registrations["arguments"]["torrents"]
                assert fault.attempts() == fault.rejected_attempts() == 0
            finally:
                owner.http.close()
            probe = """
from pathlib import Path
from torrentlinker.transmission import TransmissionApi
import sys
try:
    result = TransmissionApi(sys.argv[1]).add(Path("/data/probe.torrent").read_bytes(),
                                               "/downloads/complete", [])
except Exception as error:
    print(type(error).__name__)
else:
    print(result)
"""

            def send():
                return sandbox.run("docker", "exec", created[0], "python", "-Bc", probe, fault.url)

            with ThreadPoolExecutor() as pool:
                sender = pool.submit(send)
                try:
                    fixture.wait_file(fault.control / "accepted", 20)
                    response = sandbox.rpc(
                        sandbox.ip(roles["transmission"]),
                        "torrent-get",
                        ids=[infohash],
                        fields=["hashString"],
                    )
                    assert [r["hashString"] for r in response["arguments"]["torrents"]] == [
                        infohash
                    ]
                    assert not sender.done() and fault.attempts() == 1
                    fault.interrupt()
                    assert (
                        sandbox.run("docker", "inspect", "-f", "{{.State.Status}}", created[1])
                        == "exited"
                    )
                    assert sender.result(timeout=10) == "RemoteProtocolError"
                finally:
                    (fault.control / "disconnect").touch()
            fault.restore()
            # A deliberate probe retry is still counted, whether the abrupt kill preserved the
            # original session entry or the daemon accepts it again.
            assert send() in ("AlreadyInClient", infohash)
            assert fault.attempts() == 2 and fault.rejected_attempts() == 0
        # The observe-only gate returns the actual new hash immediately.
        (payload / "episode.txt").write_text("Second safe release " + case.name)
        second, next_hash = sandbox.release_media.make_torrent(payload)
        with fixture.held_add(
            case,
            app=roles["tl"],
            downloader=roles["transmission"],
            torrent=second,
            infohash=next_hash,
            hold=False,
        ) as observation:
            assert send() == "HTTPStatusError"
            assert observation.rejected_attempts() == 1 and not observation.accepted()
            (case / "data/probe.torrent").write_bytes(second)
            assert send() == next_hash
            assert observation.accepted() and observation.attempts() == 1
            with pytest.raises(ValueError, match="observe-only"):
                observation.interrupt()
    finally:
        for cid in reversed(created):
            assert (
                sandbox.run(
                    "docker", "inspect", "-f", '{{index .Config.Labels "tl.throwaway"}}', cid
                )
                == "release-beta52"
            )
            sandbox.run("docker", "rm", "-f", cid)


def test_observation_forwards_the_confirmed_fallback_and_counts_the_blocked_alternative(tmp_path):
    fixture = load("release_failure_client")
    digest = hashlib.sha256(b"fallback").hexdigest()
    infohash = "b" * 40
    ok = (
        200,
        "",
        json.dumps(
            {"result": "success", "arguments": {"torrent-added": {"hashString": infohash}}}
        ).encode(),
    )
    calls = []

    def rpc(data, session):
        calls.append(data)
        return ok

    gate = fixture.AddGate(tmp_path, digest, infohash, rpc, hold=False)
    for payload, expected in ((b"blocked", 403), (b"fallback", 200)):
        body = json.dumps(
            {
                "method": "torrent-add",
                "arguments": {
                    "metainfo": base64.b64encode(payload).decode(),
                },
            }
        ).encode()
        assert gate.dispatch(body, "real-session")[0] == expected
    assert len(calls) == 1
    assert (tmp_path / "accepted").is_file()
    assert (
        fixture.count(tmp_path / "attempt-count") == fixture.count(tmp_path / "rejected-count") == 1
    )


@pytest.mark.parametrize(
    "role",
    [
        "l6-transmission",
        "l7-transmission",
        "l9-transmission",
        "l10-transmission",
        "l12-transmission",
        "l14-transmission",
        "l19-transmission",
    ],
)
def test_only_the_folder_sample_accepts_the_case_owned_transmission(tmp_path, monkeypatch, role):
    sandbox = load("release_sandbox")
    fixture = load("release_failure_client")
    monkeypatch.setenv("TL_REL_DATA", str(tmp_path))
    case = tmp_path / "scenarios" / "fresh"
    folders = sandbox.folders(case)
    spec = {
        "Name": "/tlrel-" + role,
        "Id": "a" * 64,
        "Image": "sha256:native",
        "State": {"Running": True},
        "Config": {"Labels": {"tl.throwaway": "release-beta52"}},
        "HostConfig": {"PortBindings": {}},
        "NetworkSettings": {"Networks": {sandbox.NETWORK: {}}},
        "Mounts": [
            {"Type": "bind", "Destination": "/config", "Source": str(folders["transmission"])},
            {"Type": "bind", "Destination": "/downloads", "Source": str(folders["data"])},
        ],
    }

    def inspect(*args):
        if args == ("docker", "network", "inspect", sandbox.NETWORK):
            return json.dumps([{"Internal": True, "Labels": {"tl.throwaway": "release-beta52"}}])
        if args == ("docker", "image", "inspect", "-f", "{{.Id}}", sandbox.TRANSMISSION):
            return spec["Image"]
        assert args == ("docker", "inspect", "tlrel-" + role)
        return json.dumps([spec])

    monkeypatch.setattr(sandbox, "run", inspect)
    with pytest.raises(ValueError):
        fixture.scenario_client(case, role)  # Only L4 clients can be interrupted.
    assert fixture.scenario_client(case, role, mapping=True)[0]["Id"] == spec["Id"]
    with pytest.raises(ValueError):
        fixture.scenario_client(case, role.replace("-", "-another-"), mapping=True)
    spec["Mounts"][0]["Source"] = str(tmp_path / "scenarios" / "other" / "config")
    with pytest.raises(ValueError):
        fixture.scenario_client(case, role, mapping=True)
