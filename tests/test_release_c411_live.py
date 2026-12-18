"""L20: the real companion and three native clients replace a notified film."""

from __future__ import annotations

import base64
import ipaddress
import json
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from tests.test_release_completion_live import completed, remove, sql, start_seeding
from tests.test_release_indexers_live import record
from tests.test_release_live import ENV, LIVE, Owner, digest, sandbox, torrents, until
from tests.test_release_sandbox import load
from tests.test_release_sonarr_live import complete_hashes

pytestmark = pytest.mark.skipif(not LIVE, reason="requires the isolated release sandbox")

INSTANCES = {"seeder": "l20-seeder", "tl": "l20-tl", "c411": "l20-c411", "webhook": "l20-webhook"}
BOARD = "/api/files/organisation"
TRACKER_NAME = "tk.c411.tw"
ANNOUNCE = f"http://{TRACKER_NAME}:6969/announce"


def films(case):
    metainfo = case / "indexer/torrents"
    metainfo.mkdir()
    rows = []
    for quality, hue in (("720p", 11), ("1080p", 13)):
        name = f"Nosferatu.1922.{quality}.BluRay.x264-L20"
        folder = case / "seeder/complete" / name
        file = sandbox.release_media.video(folder / (name + ".mkv"), hue=hue, seconds=4)
        descriptor, infohash = sandbox.release_media.make_torrent(
            folder, ANNOUNCE, source=case.name + "-" + quality, private=True
        )
        (metainfo / (infohash + ".torrent")).write_bytes(descriptor)
        rows.append(
            {
                "name": name,
                "files": [file.name],
                "infohash": infohash,
                "size": file.stat().st_size,
                "sha256": digest(file),
            }
        )
    assert rows[0]["sha256"] != rows[1]["sha256"]
    return rows


@contextmanager
def role(case, kind, name, checks, tracker_ip=None):
    cmd = sandbox.command(kind, case, instance=name)
    mounts = {}
    for i, token in enumerate(cmd):
        if token == "-v":
            source, target, *_ = cmd[i + 1].split(":")
            if Path(source).resolve().is_relative_to(case):
                mounts[target] = Path(source)
    assert "/tmp" in mounts and "/dev/shm" in mounts
    if kind == "tracker":
        cmd[2:2] = ["--network-alias", TRACKER_NAME]
    if tracker_ip is not None:
        assert ipaddress.ip_address(tracker_ip).is_private
        cmd[2:2] = ["--add-host", f"{TRACKER_NAME}:{tracker_ip}"]
    if kind == "tl":
        cmd[2:2] = ["-e", "TL_WEB_MEMBERS=on"]
    cmd.insert(2, "--pull=never")
    cid = sandbox.run(*cmd)
    try:
        spec = checks.checked(cid, name, mounts)
        sandbox.wait([kind], instances={kind: name})
        if tracker_ip is not None:
            lines = sandbox.run("docker", "exec", cid, "cat", "/etc/hosts").splitlines()
            pins = {
                words[0] for line in lines if (words := line.split()) and TRACKER_NAME in words[1:]
            }
            assert pins == {tracker_ip}, pins
        yield spec["NetworkSettings"]["Networks"][sandbox.NETWORK]["IPAddress"]
    finally:
        remove(cid, name, mounts, checks)


def release_to_peer(case, host, row):
    data = case / "indexer/torrents" / (row["infohash"] + ".torrent")
    reply = sandbox.rpc(
        host,
        "torrent-add",
        metainfo=base64.b64encode(data.read_bytes()).decode(),
        **{"download-dir": "/downloads/complete", "paused": False},
    )
    assert reply["result"] == "success"
    assert reply["arguments"]["torrent-added"]["hashString"] == row["infohash"]


def catalogue_reads(case):
    log = case / "c411/log/http.jsonl"
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


@pytest.fixture
def scenario(request, tmp_path):
    started = time.monotonic()
    kind = request.param
    case = Path(ENV["TL_REL_DATA"]).resolve() / "scenarios" / (tmp_path.parent.name + "-" + kind)
    case.mkdir(parents=True, exist_ok=False)
    base = Path(ENV["TL_REL_EVIDENCE"]) / "c411-replacements" / case.name
    base.mkdir(parents=True, exist_ok=False)
    checks = load("release_completion_client")
    c411 = load("release_c411")
    net = json.loads(sandbox.run("docker", "network", "inspect", sandbox.NETWORK))[0]
    assert net["Internal"] and net["Labels"]["tl.throwaway"] == "release-beta52"
    sandbox.prepare(case)
    old, new = films(case)
    records = c411.prepare(case, old, new)
    (case / "data/Movies").mkdir()
    with ExitStack() as stack:
        tracker_ip = stack.enter_context(role(case, "tracker", "l20-tracker", checks))
        hosts = {
            k: stack.enter_context(role(case, k, v, checks, tracker_ip))
            for k, v in INSTANCES.items()
        }
        hosts["tracker"] = tracker_ip
        downloader = stack.enter_context(
            checks.client(case, kind, role="l20-" + kind, tracker_host=tracker_ip)
        )
        owner = Owner(f"http://{hosts['tl']}:8787")
        stack.callback(owner.http.close)
        try:
            yield kind, case, base, old, new, records, hosts, downloader, owner, started
        finally:
            record(base, "owner-requests", owner.calls)
            record(base, "catalogue-requests", catalogue_reads(case))
            for name, read in (
                ("native", downloader.snapshot),
                ("runs", lambda: owner.get("/api/media/replacements")),
                ("trash", lambda: owner.get("/api/files/trash")),
            ):
                try:
                    record(base, "last-" + name, read())
                except Exception as error:
                    record(base, "last-" + name, {"unavailable": type(error).__name__})


def path_info(path, data):
    info = path.stat()
    return {
        "path": "/data/" + str(path.relative_to(data)),
        "device": info.st_dev,
        "inode": info.st_ino,
        "size": info.st_size,
        "sha256": digest(path),
    }


def configure_library(owner):
    for name in ("files", "organisation", "ranger"):
        owner.post(f"/api/settings/features/{name}", {"enabled": True})
    owner.post(
        "/api/setup/folder",
        {
            "local": "/data/Movies",
            "client_path": "",
            "purpose": "library",
            "kind": "movie",
            "depth": 2,
        },
    )
    owner.post(BOARD + "/role", {"path": "/data/Movies", "role": "lib", "kind": "films"})
    owner.post(BOARD + "/role", {"path": "/data/complete", "role": "prov"})
    owner.post(BOARD + "/link", {"path": "/data/complete", "to": "/data/Movies"})
    owner.post(BOARD + "/link-into-library", {"on": True})


def linked_film(owner, case, download):
    movies = case / "data/Movies"
    owner.post(BOARD + "/scan")
    until(
        lambda: any(
            p["path"] == "/data/complete" and p["films"] for p in owner.get(BOARD)["provenances"]
        ),
        "Ranger did not recognize the seeded film",
    )

    owner.post(BOARD + "/ranger", {"paths": ["/data/complete"]})
    linked = until(
        lambda: next((p for p in movies.rglob("*.mkv") if download.samefile(p)), None),
        "Ranger did not hardlink the registered film into Movies",
    )
    names = sql(case, "files.sqlite", "SELECT a,b FROM name_pairs")
    expected = [
        (path_info(download, case / "data")["path"], path_info(linked, case / "data")["path"])
    ]
    expected.append(tuple(str(Path(name).parent) for name in expected[0]))
    assert all(pair in names and tuple(reversed(pair)) in names for pair in expected), names
    status = owner.job(owner.post("/api/jobs", {"kind": "scan"})["id"])
    assert status["status"] == "completed", status.get("error")
    rows = owner.get("/api/library", params={"q": "Nosferatu"})["rows"]
    record(case, "first-library-scan", [{"path": r["path"], "state": r["state"]} for r in rows])
    assert any(r["path"].startswith("/data/Movies/") and r["state"] == "seeded" for r in rows), rows
    return linked, expected


def workspace(owner, action, client, **params):
    return owner.post(
        "/api/torrents/workspace", {"action": action, "body": {"client_id": client, **params}}
    )


def app_page(browser, target, ip):
    page = browser.new_page()
    page.set_viewport_size({"width": 1440, "height": 960})
    response = page.goto(target + "/")
    assert response and response.ok and response.server_addr()["ipAddress"] == ip
    # Use Chromium's verified localhost mapping for authentication, exactly as its login page does.
    status = page.evaluate(
        """async password => {
        localStorage.setItem("tl-language","fr");
        return (await fetch("/api/login", {method:"POST",
            headers:{"Content-Type":"application/json","X-TorrentLinker":"1"},
            body:JSON.stringify({password})})).status;
    }""",
        ENV["TL_REL_PASSWORD"],
    )
    assert status == 200
    page.reload()
    page.evaluate("location.hash = '#/notifications'")
    page.locator("#view-notifications").wait_for(state="visible")
    return page


def screen(page, proof, name, title, badge, *, reopen=True):
    frame = page.frame_locator("#torrents-frame")
    if reopen:
        frame.locator("#tab-repl").click()
    else:
        assert frame.locator("#tab-repl").get_attribute("aria-selected") == "true"
    row = frame.locator("[data-repl]").filter(has_text=title)
    row.get_by_text(badge, exact=True).wait_for()
    page.screenshot(path=str(proof / (name + ".png")), animations="disabled")
    return row


@pytest.mark.parametrize("scenario", ["transmission", "qbittorrent", "deluge"], indirect=True)
def test_real_companion_c411_film_replacement(scenario):
    kind, case, proof, old, new, records, hosts, native, owner, started = scenario
    timeline = []

    def capture(stage, value):
        timeline.append(
            {"stage": stage, "since_case_start_s": round(time.monotonic() - started, 3)}
        )
        record(proof, stage, value)
        record(proof, "timeline", timeline)

    checks = load("release_completion_client")
    companion = load("release_companion")
    catalogue = load("release_c411")
    old_hash, new_hash = old["infohash"], new["infohash"]
    target = records[catalogue.SUPERSEDED_ID]["data"]
    assert target["supersededTorrent"] == {"infoHash": old_hash, "name": old["name"]}
    assert target["alternativeTorrent"] == {"infoHash": new_hash, "name": new["name"]}
    seed = hosts["seeder"]
    for row in (old, new):
        release_to_peer(case, seed, row)
    until(
        lambda: complete_hashes(seed) == {old_hash, new_hash},
        "Seeder did not verify both fixture films",
    )
    assert sandbox.rpc(seed, "torrent-stop", ids=[new_hash])["result"] == "success"
    until(
        lambda: any(
            r["hashString"] == new_hash and r["status"] == 0 for r in torrents(seed, "status")
        ),
        "The replacement swarm must remain stopped",
    )
    native.configure(owner, app_role=INSTANCES["tl"])
    client = owner.get("/api/setup")["client_id"]
    configure_library(owner)
    receiver = load("release_webhook")
    category = "c411-replacements"
    assert not receiver.receipts(case)
    hook = owner.post(
        "/api/webhooks",
        {
            "name": "Release notices",
            "url": "http://tlrel-l20-webhook:8765/notice",
            "format": "json",
            "categories": [category],
        },
    )
    assert hook["categories"] == [category]

    def inbox():
        return [r for r in owner.get("/api/notifications")["groups"] if r.get("event") == category]

    assert not inbox()
    with companion.connected(
        case, owner, app_role=INSTANCES["tl"], catalogue_role=INSTANCES["c411"]
    ) as browser:
        starting = native.snapshot()
        assert not starting["torrents"]
        assert native.add_original(old) == old_hash

        def receiving():
            snapshot = completed(native, old_hash)
            if not snapshot:
                # Populate the normal Files view while the native download is still incomplete.
                owner.get("/api/files/browse", params={"path": "/data/complete"})
            return snapshot

        original = until(receiving, "Old film did not download and seed", 240)
        data = case / "data"
        download = data / "complete" / old["name"] / old["files"][0]
        replacement = data / "complete" / new["name"] / new["files"][0]
        assert digest(download) == old["sha256"]
        library, pairs = linked_film(owner, case, download)
        other = sandbox.release_media.video(
            library.parent / "Nosferatu (1922) [Archive edition].mkv", hue=17
        )
        other_before = path_info(other, data)
        capture(
            "01-original",
            {
                "native": original,
                "file": path_info(download, data),
                "library": path_info(library, data),
                "other": other_before,
                "registered_pairs": pairs,
            },
        )

        proposal = workspace(owner, "replacement-refresh", client)
        assert proposal["count"] == 1 and proposal["unmatched"] >= 2, proposal
        record(proof, "proposal-response", proposal)
        [item] = [r for r in proposal["items"] if r["infohash"] == old_hash]
        assert (
            item["type"] == "slot_seeder_superseded"
            and item["state"] == "open"
            and item["replaceable"]
        )
        assert (
            item["library"] and item["replacement"]["infohash"] == new_hash and not item["passed"]
        )
        assert new_hash not in native.snapshot()["torrents"]
        before = catalogue_reads(case)
        assert any(r["path"] == catalogue.NOTIFICATIONS and r["status"] == 200 for r in before)
        assert not any(r.get("operation") == "get" for r in before)
        capture("02-proposed", {"proposal": item, "catalogue_reads": before})
        page = app_page(browser, companion.TARGET, hosts["tl"])
        [notice] = inbox()
        assert (notice["removed"], notice["superseded"], notice["seen"]) == (2, 1, False)
        [delivered] = until(
            lambda: receiver.receipts(case), "The subscribed webhook received no batch", 90
        )
        summary = "2 torrents retirés · 1 nouvelle version"
        assert delivered["category"] == category and delivered["title"] == "Remplacements c411"
        assert delivered["message"] == summary
        card = page.locator('#view-notifications [data-notice-kind="c411-replacements"]')
        card.get_by_text(summary, exact=True).wait_for()
        page.screenshot(path=str(proof / "02-owner-notification.png"), animations="disabled")
        card.get_by_role("button", name="Voir les propositions", exact=True).click()
        frame = page.frame_locator("#torrents-frame")
        frame.locator('#tab-repl[aria-selected="true"]').wait_for()
        row = screen(page, proof, "02-proposed", item["title"], "Nouvelle version", reopen=False)
        again = workspace(owner, "replacement-refresh", client)
        assert any(r["key"] == item["key"] for r in again["items"])
        assert inbox() == [notice]
        capture("02-owner-and-webhook", {"notice": notice, "delivery": delivered})
        item_key = item["key"]
        button = row.get_by_role("button", name="Remplacer", exact=True)
        button.click()
        frame = page.frame_locator("#torrents-frame")
        frame.locator("#repl-cancel").click()
        assert new_hash not in native.snapshot()["torrents"]
        button.click()

        def confirming(response):
            req = response.request
            return (
                req.method == "POST"
                and urlsplit(response.url).path == "/api/torrents/workspace"
                and req.post_data_json.get("action") == "replacement-replace"
            )

        with page.expect_response(confirming) as sent:
            frame.locator("#repl-ok").click()
        assert sent.value.ok
        accepted = sent.value.json()
        assert accepted["result"]["outcome"] == "replacing", accepted["result"]

        def run():
            return next(
                r
                for r in owner.get("/api/media/replacements")["replacements"]
                if r["old_hash"] == old_hash and r["new_hash"] == new_hash
            )

        def tick():
            owner.post("/api/media/replacements/tick?client_id=" + client)
            return run()

        staged = until(
            lambda: native.snapshot()["torrents"].get(new_hash), "New hash not registered"
        )
        assert (
            staged["downloaded"] == staged["pieces_have"] == 0 and tick()["state"] == "downloading"
        )
        assert native.snapshot()["torrents"][old_hash]["seeding"] and library.samefile(download)
        assert digest(library) == old["sha256"] and path_info(other, data) == other_before
        assert not any(d["items"] for d in owner.get("/api/files/trash")["disks"])
        reads = catalogue_reads(case)
        assert any(
            r.get("operation") == "get" and r.get("hash") == new_hash and r["status"] == 200
            for r in reads
        )
        capture(
            "03-incomplete",
            {
                "native": native.snapshot(),
                "run": run(),
                "catalogue_reads": reads,
                "old_file": path_info(download, data),
                "old_library": path_info(library, data),
                "other": other_before,
            },
        )
        # The ratio peer can now receive the original only from the downloader under test.
        assert sandbox.rpc(seed, "torrent-stop", ids=[old_hash])["result"] == "success"
        start_seeding(seed, [new_hash])
        until(lambda: completed(native, new_hash), "Replacement never completed and seeded", 240)
        until(
            lambda: tick()["state"] == "seeding-out", "Completed film did not enter Fin du partage"
        )
        share = run()
        new_library = next(p for p in library.parent.glob("*.mkv") if p.samefile(replacement))

        def received_both():
            observed = native.snapshot()
            if all(
                observed["torrents"][r["infohash"]]["downloaded"] >= r["size"] for r in (old, new)
            ) and observed["session_downloaded"] - starting["session_downloaded"] >= (
                old["size"] + new["size"]
            ):
                return observed
            return None

        # Native piece/seed state can precede Deluge's cumulative payload counters.
        held = until(
            received_both, "Native payload counters did not record both received films", 120
        )
        assert held["torrents"][old_hash]["seeding"] and held["torrents"][old_hash]["ratio"] < 1
        assert held["torrents"][new_hash]["seeding"]
        for release in (old, new):
            tracked = held["torrents"][release["infohash"]]
            assert tracked["save_path"] == "/downloads/complete"
            assert tracked["files"] == {
                release["name"] + "/" + release["files"][0]: release["size"]
            }
            assert tracked["pieces_have"] == tracked["pieces_total"] > 0
        assert library.samefile(download) and digest(download) == old["sha256"]
        assert digest(new_library) == new["sha256"] and new_library != library
        assert share["new_library_file"] == path_info(new_library, data)["path"]
        assert path_info(other, data) == other_before and not any(
            d["items"] for d in owner.get("/api/files/trash")["disks"]
        )
        capture(
            "04-published-before-retirement",
            {
                "native": held,
                "run": share,
                "old": path_info(library, data),
                "new": path_info(new_library, data),
                "download": path_info(replacement, data),
                "other": other_before,
            },
        )
        peer_case = case / "ratio-peer"
        sandbox.prepare(peer_case)
        with role(peer_case, "transmission", "l20-ratio-peer", checks, hosts["tracker"]) as peer:
            release_to_peer(case, peer, old)
            until(
                lambda: old_hash in complete_hashes(peer),
                "The ratio peer did not receive the old film",
                240,
            )
            assert (
                digest(peer_case / "data/complete" / old["name"] / old["files"][0]) == old["sha256"]
            )
            received = next(
                r
                for r in torrents(peer, "downloadedEver", "percentDone")
                if r["hashString"] == old_hash
            )
            assert received["downloadedEver"] >= old["size"] and received["percentDone"] == 1

            def ready_to_retire():
                row = native.snapshot()["torrents"].get(old_hash)
                if row and row["ratio"] >= 1:
                    return {"old_ratio": row["ratio"]}
                if row is None and run()["state"] == "done":
                    return {"retired_by_worker": True}
                return None

            receipt = until(ready_to_retire, "Sole remaining old seed did not earn its share", 90)
            capture("04-ratio-peer", {"peer": received, "native": receipt})
            until(
                lambda: tick()["state"] == "done",
                "The old torrent did not finish its share and retire",
                180,
            )
        final = native.snapshot()
        assert set(final["torrents"]) == {new_hash} and final["torrents"][new_hash]["seeding"]
        assert new_library.samefile(replacement) and digest(new_library) == new["sha256"]
        assert (
            path_info(other, data) == other_before
            and not library.exists()
            and not download.exists()
        )
        assert set(library.parent.glob("*.mkv")) == {new_library, other}
        trash = owner.get("/api/files/trash")
        retired = {}
        for disk in trash["disks"]:
            for item in disk["items"]:
                stored = data / ".corbeille" / item["id"] / item["name"]
                assert stored.is_file() and digest(stored) == old["sha256"]
                retired[item["from"]] = path_info(stored, data)
        assert set(retired) == {
            "/data/" + str(path.relative_to(data)) for path in (library, download)
        }, retired
        complete = workspace(owner, "replacements", client)
        finished = next(r for r in complete["items"] if r["key"] == item_key)
        assert finished["state"] == "swapped"
        assert inbox() == [notice] and receiver.receipts(case) == [delivered]
        log = catalogue_reads(case)
        assert all(r["method"] == "GET" for r in log)
        assert {r["unread"] for r in log if "unread" in r} == {3}
        capture(
            "05-swapped",
            {
                "native": final,
                "proposal": finished,
                "trash": retired,
                "new_library": path_info(new_library, data),
                "other": other_before,
                "catalogue_reads": log,
            },
        )
        screen(page, proof, "05-swapped", finished["title"], "Fichiers échangés")
