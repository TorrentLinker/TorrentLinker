"""L20 serves a synthetic website session and real replacement bytes on the internal origin."""

import json
from urllib.parse import urlencode

from tests.test_release_sandbox import load


def releases(tmp_path):
    media = load("release_media")
    rows = []
    for name in ("Original", "Replacement"):
        payload = tmp_path / "seeder/complete" / name
        payload.mkdir(parents=True)
        (payload / "video.mkv").write_bytes(name.encode() * 400)
        data, h = media.make_torrent(payload, private=True)
        descriptors = tmp_path / "indexer/torrents"
        descriptors.mkdir(parents=True, exist_ok=True)
        (descriptors / (h + ".torrent")).write_bytes(data)
        rows.append({"name": name, "infohash": h})
    old, new = rows
    return old, new, data


def test_local_catalogue_reads_without_marking_anything_and_returns_the_exact_replacement(tmp_path):
    c411 = load("release_c411")
    old, new, data = releases(tmp_path)
    records = c411.prepare(tmp_path, old, new)
    fixture = c411.Catalogue(tmp_path / "c411")

    def request(method, path, cookie="", host="c411.org"):
        return fixture.answer(method, host, path, cookie)

    notifications = (
        "/api/notifications?offset=0&perPage=50&types=torrent_deleted,slot_seeder_superseded"
    )
    assert request("GET", notifications).status == 401
    page = request("GET", "/")
    cookie = page.headers["Set-Cookie"].split(";", 1)[0]
    assert json.loads(request("GET", "/api/user/profile", cookie).body)["id"] == c411.ACCOUNT
    before = json.loads(request("GET", notifications, cookie).body)
    assert [str(e["id"]) for e in before["data"]] == [
        c411.SUPERSEDED_ID,
        c411.DELETED_REPLACED_ID,
        c411.DELETED_ID,
    ]
    assert before["meta"]["unreadCount"] == 3 and all(not e["read"] for e in before["data"])
    event = records[c411.SUPERSEDED_ID]["data"]
    assert (
        event["supersededTorrent"]["infoHash"] == old["infohash"]
        and event["alternativeTorrent"]["infoHash"] == new["infohash"]
    )
    assert request("PATCH", "/api/notifications/" + c411.SUPERSEDED_ID, cookie).status == 405
    assert json.loads(request("GET", notifications, cookie).body) == before
    prefs = json.loads(request("GET", "/api/profile/notification-preferences", cookie).body)
    assert prefs["slotSeeder"] is True
    c411.set_account(tmp_path, c411.WRONG_ACCOUNT)
    assert json.loads(request("GET", "/api/user/profile", cookie).body)["id"] == c411.WRONG_ACCOUNT
    assert json.loads(request("GET", notifications, cookie).body)["data"] == []
    c411.set_account(tmp_path, c411.ACCOUNT)
    c411.publish_next(tmp_path)
    assert json.loads(request("GET", notifications, cookie).body)["meta"]["unreadCount"] == 4
    args = {"t": "get", "apikey": c411.API_KEY, "id": new["infohash"]}
    path = "/api/torznab?" + urlencode(args)
    assert request("GET", path).body == data
    assert request("GET", path.replace(c411.API_KEY, "wrong")).status == 401
    assert request("GET", path, host="other.invalid").status == 421


def test_paginated_history_reads_two_pages_then_stops_at_the_last_delivered_id(tmp_path):
    from torrentlinker import c411_replacements

    c411 = load("release_c411")
    old, new, _ = releases(tmp_path)
    c411.prepare(tmp_path, old, new, paged_history=True)
    site = c411.Catalogue(tmp_path / "c411")
    seen = []

    class Session:
        def read_json(self, route):
            seen.append(route)
            return json.loads(site.answer("GET", "c411.org", route, c411.COOKIE).body)

    first = c411_replacements.read_new(Session(), set())
    assert len(first) == 51 and [r["id"] for r in first[:3]] == [
        c411.SUPERSEDED_ID,
        c411.DELETED_REPLACED_ID,
        c411.DELETED_ID,
    ]
    assert seen == [c411_replacements.ROUTE.format(offset=o) for o in (0, 50)]
    c411.publish_next(tmp_path)
    seen.clear()
    more = c411_replacements.read_new(Session(), {r["id"] for r in first})
    assert [r["id"] for r in more] == [c411.NEXT_ID] and seen == [
        c411_replacements.ROUTE.format(offset=0)
    ]


def test_real_catalogue_tls_and_request_receipts_on_the_internal_network(tmp_path):
    import http.client
    import os
    import socket
    import ssl
    from contextlib import closing
    from pathlib import Path

    import pytest

    from tests.test_release_live import LIVE

    if not LIVE:
        pytest.skip("requires the isolated release sandbox")
    sandbox = load("release_sandbox")
    c411 = load("release_c411")
    case = Path(os.environ["TL_REL_DATA"]) / "scenarios" / tmp_path.parent.name
    case.mkdir()
    sandbox.prepare(case)
    old, new, descriptor = releases(case)
    c411.prepare(case, old, new)
    role = "l20-catalogue-proof-c411"
    cmd = sandbox.command("c411", case, instance=role)
    cmd.insert(2, "--pull=never")
    cid = sandbox.run(*cmd)
    try:
        sandbox.wait(["c411"], instances={"c411": role})
        spec = json.loads(sandbox.run("docker", "inspect", cid))[0]
        network = spec["NetworkSettings"]["Networks"][sandbox.NETWORK]
        assert (
            set(spec["NetworkSettings"]["Networks"]) == {sandbox.NETWORK}
            and "c411.org" in network["Aliases"]
        )
        assert not spec["HostConfig"]["PortBindings"]
        context = ssl.create_default_context(cafile=str(case / "pki/ca.pem"))

        def call(method, path, **headers):
            with socket.create_connection((network["IPAddress"], 443), timeout=10) as sock:
                with closing(
                    http.client.HTTPSConnection("c411.org", context=context, timeout=10)
                ) as conn:
                    conn.sock = context.wrap_socket(sock, server_hostname="c411.org")
                    conn.request(method, path, headers={"Host": "c411.org", **headers})
                    reply = conn.getresponse()
                    return reply.status, reply.read(), reply.headers

        status, _, headers = call("GET", "/")
        assert status == 200
        cookie = headers["Set-Cookie"].split(";", 1)[0]
        path = "/api/notifications?offset=0&perPage=50&types=torrent_deleted,slot_seeder_superseded"
        assert json.loads(call("GET", path, Cookie=cookie)[1])["meta"]["unreadCount"] == 3
        assert call("PATCH", "/api/notifications/43001", Cookie=cookie)[0] == 405
        assert json.loads(call("GET", path, Cookie=cookie)[1])["meta"]["unreadCount"] == 3
        signed = "/api/torznab?" + urlencode(
            {"t": "get", "id": new["infohash"], "apikey": c411.API_KEY}
        )
        status, body, headers = call("GET", signed)
        assert (
            status == 200
            and body == descriptor
            and headers["Content-Type"] == "application/x-bittorrent"
        )
        evidence = (case / "c411/log/http.jsonl").read_text()
        assert c411.API_KEY not in evidence and cookie not in evidence
        receipts = [json.loads(line) for line in evidence.splitlines()]
        assert [r["unread"] for r in receipts if r.get("types") == list(c411.TYPES)] == [3, 3]
        assert [
            (r["method"], r["status"]) for r in receipts if r["path"] == "/api/notifications/:id"
        ] == [("PATCH", 405)]
        assert receipts[-1]["hash"] == new["infohash"]
    finally:
        spec = json.loads(sandbox.run("docker", "inspect", cid))[0]
        assert spec["Id"] == cid and spec["Name"] == "/" + sandbox.name(role)
        assert spec["Config"]["Labels"]["tl.throwaway"] == "release-beta52"
        sandbox.run("docker", "rm", "-f", cid)


def test_native_key_reads_only_its_profile_and_keeps_browser_account_separate(tmp_path):
    from torrentlinker.profile import parse_profile

    c411 = load("release_c411")
    old, new, _ = releases(tmp_path)
    c411.prepare(tmp_path, old, new)
    fixture = c411.Catalogue(tmp_path / "c411")
    c411.set_account(tmp_path, c411.WRONG_ACCOUNT)

    def get(path, bearer):
        return fixture.answer("GET", "c411.org", path, "", authorization="Bearer " + bearer)

    result = get(c411.PROFILE, c411.API_KEY)
    assert result.status == 200
    user = parse_profile(json.loads(result.body))
    assert user.account_id == c411.ACCOUNT and user.username == "fixture-reader"
    assert get(c411.PROFILE, "wrong").status == 401
    assert get(c411.NOTIFICATIONS, c411.API_KEY).status == 401


def test_l20_native_fixture_adds_and_controls_only_its_registered_original(tmp_path):
    import os
    import shutil
    from pathlib import Path

    import pytest

    from tests.test_release_live import LIVE, until

    if not LIVE:
        pytest.skip("requires the isolated release sandbox")
    sandbox = load("release_sandbox")
    c411 = load("release_c411")
    fixture = load("release_completion_client")
    case = Path(os.environ["TL_REL_DATA"]) / "scenarios" / (tmp_path.parent.name + "-native")
    case.mkdir()
    sandbox.prepare(case)
    old, new, _ = releases(case)
    c411.prepare(case, old, new)
    shutil.copytree(case / "seeder/complete" / old["name"], case / "data/complete" / old["name"])
    with fixture.client(case, "transmission", role="l20-catalogue-proof-transmission") as client:
        h = client.add_original(old)

        def row():
            return client.snapshot()["torrents"][h]

        until(lambda: row()["seeding"], "L20 original did not verify", 30)
        client.pause_hash(h)
        until(lambda: row()["paused"], "L20 original did not stop", 30)
        with pytest.raises(ValueError, match="not registered"):
            client.resume_hash(new["infohash"])
        client.resume_hash(h)
        until(lambda: row()["seeding"] and not row()["paused"], "L20 original did not resume", 30)
        assert isinstance(row()["ratio"], (float, int))


def test_l20_tracker_pin_requires_the_case_mounts_running_alias_ip_and_exact_hosts(
    tmp_path, monkeypatch
):
    import pytest

    fixture = load("release_completion_client")
    ip = "172.28.0.4"
    net = {"IPAddress": ip, "Aliases": [fixture.L20_TRACKER]}
    tracker = {
        "State": {"Running": True},
        "NetworkSettings": {"Networks": {fixture.sandbox.NETWORK: net}},
    }

    def checked(container, role, mounts):
        assert container == "tlrel-l20-tracker" and role == "l20-tracker"
        assert mounts == fixture.sandbox.runtime_mounts(tmp_path, "tracker")
        return tracker

    monkeypatch.setattr(fixture, "checked", checked)
    hosts = [f"{ip} {fixture.L20_TRACKER}"]

    def read(*args):
        assert args == ("docker", "exec", "testcid", "cat", "/etc/hosts")
        return "\n".join(hosts)

    monkeypatch.setattr(fixture.sandbox, "run", read)
    fixture.checked_tracker(tmp_path, ip, downloader="testcid")
    hosts.append(f"127.0.0.1 {fixture.L20_TRACKER}")
    with pytest.raises(ValueError, match="pin"):
        fixture.checked_tracker(tmp_path, ip, downloader="testcid")
    with pytest.raises(ValueError, match="tracker"):
        fixture.checked_tracker(tmp_path, "172.28.0.5")
    net["Aliases"] = []
    with pytest.raises(ValueError, match="tracker"):
        fixture.checked_tracker(tmp_path, ip)


def test_household_profile_reports_measured_totals_and_serves_empty_torznab_searches(tmp_path):
    import xml.etree.ElementTree as ET

    from tests.release_request_profile import DOWNLOADED, UPLOADED, set_profile

    service = load("release_c411")
    root = tmp_path / "profile-service/c411"
    root.mkdir(parents=True)
    set_profile(tmp_path)
    tracker = service.Catalogue(root)

    def profile():
        return tracker.answer(
            "GET", "c411.org", service.PROFILE, "", authorization="Bearer " + service.API_KEY
        )

    body = json.loads(profile().body)
    assert body["transfer"]["uploaded"]["total"] == UPLOADED
    assert body["transfer"]["downloaded"]["total"] == DOWNLOADED
    for status in (401, 404, 429):
        set_profile(tmp_path, mode=status)
        result = profile()
        assert result.status == status
        assert ("Retry-After" in result.headers) == (status == 429)
    for action in ("search", "movie", "tvsearch"):
        result = tracker.answer(
            "GET", "c411.org", f"{service.TORZNAB}?t={action}&apikey={service.API_KEY}", ""
        )
        assert result.status == 200 and ET.fromstring(result.body).find("channel") is not None
        assert ET.fromstring(result.body).findall("./channel/item") == []
    answer = tracker.answer("GET", "wrong.example", service.PROFILE, "")
    assert answer.status == 421
    assert tracker.answer("GET", "c411.org", service.PROFILE, "").status == 401
    assert tracker.answer("POST", "c411.org", service.PROFILE, "").status == 405
