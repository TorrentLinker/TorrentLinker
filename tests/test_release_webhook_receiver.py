import json
import os
from pathlib import Path
from threading import Thread

import httpx
import pytest

from tests.test_release_sandbox import load
from torrentlinker.webhooks import Webhooks

fixture = load("release_webhook")
sandbox = load("release_sandbox")


def test_app_posts_real_generic_json_and_keeps_each_delivery(tmp_path):
    log = tmp_path / "webhook"
    log.mkdir()
    with fixture.server("127.0.0.1", 0, log) as receiver:
        thread = Thread(target=receiver.serve_forever)
        thread.start()
        url = f"http://127.0.0.1:{receiver.server_port}/notice"
        hooks = Webhooks(tmp_path, {})
        try:
            hooks.add("Local receiver", url, "json", ["downloads"])
            assert hooks.notify("failures", "Ignore") == 0
            assert hooks.notify("downloads", "Test", "arrivé") == 1
            hooks.deliver()
            records = fixture.receipts(tmp_path)
            assert len(records) == 1
            assert records[0] == {
                "category": "downloads",
                "title": "Test",
                "message": "arrivé",
                "time": records[0]["time"],
            }
            assert records[0]["time"] > 0
            with httpx.Client(trust_env=False) as http:
                assert http.post(url, json=records[0]).status_code == 204
                assert http.post(url + "?private=unused", json=records[0]).status_code == 404
                assert http.post(url, json={"private": "unused"}).status_code == 400
                assert http.post(url, content=b"invalid").status_code == 415
            assert fixture.receipts(tmp_path) == records * 2
        finally:
            hooks.close()
            receiver.shutdown()
            thread.join()


def test_case_owned_receiver_records_native_loopback_delivery(tmp_path):
    from tests.test_release_live import LIVE

    if not LIVE:
        pytest.skip("requires the isolated Docker release network")
    check = load("release_completion_client").checked
    case = Path(os.environ["TL_REL_DATA"]) / "scenarios" / (tmp_path.parent.name + "-webhook")
    case.mkdir()
    sandbox.prepare(case)
    role = "l20-proof-webhook"
    network = json.loads(sandbox.run("docker", "network", "inspect", sandbox.NETWORK))[0]
    assert network["Internal"] and network["Labels"]["tl.throwaway"] == "release-beta52"
    cmd = sandbox.command("webhook", case, instance=role)
    cmd.insert(2, "--pull=never")
    cid = sandbox.run(*cmd)
    mounts = {"/log": case / "webhook", **sandbox.runtime_mounts(case, "webhook")}
    try:
        spec = check(cid, role, mounts)
        assert spec["Id"] == cid and spec["HostConfig"]["ReadonlyRootfs"]
        assert not spec["HostConfig"]["PortBindings"]
        sandbox.wait(["webhook"], seconds=15, instances={"webhook": role})
        ip = spec["NetworkSettings"]["Networks"][sandbox.NETWORK]["IPAddress"]
        assert fixture.receipts(case) == []
        from torrentlinker.store import Store

        store = Store(tmp_path / "synthetic.sqlite")
        hooks = Webhooks(tmp_path, {}, replacement_store=store)
        prior = {"id": "prior", "infohash": "1" * 40, "type": "torrent_deleted"}
        batch = [{"id": "fresh", "infohash": "2" * 40, "type": "slot_seeder_superseded"}]
        try:
            store.save_c411_notifications("synthetic-owner", 1, [prior])
            hooks.add(
                "Synthetic receiver",
                f"http://{ip}:{fixture.PORT}/notice",
                "json",
                ["c411-replacements"],
            )
            assert hooks.deliver() == 0 and not fixture.receipts(case)
            store.save_c411_notifications("synthetic-owner", 2, batch)
            assert hooks.deliver() == 1
            store.save_c411_notifications("synthetic-owner", 3, batch)
            assert hooks.deliver() == 0
        finally:
            hooks.close()
            store._db.close()
        (record,) = fixture.receipts(case)
        assert (
            record["category"] == "c411-replacements" and "1 nouvelle version" in record["message"]
        )
        assert "synthetic-owner" not in str(record) and batch[0]["infohash"] not in str(record)

    finally:
        if check(cid, role, mounts)["Id"] == cid:
            sandbox.run("docker", "rm", "-f", cid)
