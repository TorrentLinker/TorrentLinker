"""L5: import real Prowlarr Indexers, receive their files and observe their own search pace."""

from __future__ import annotations

import base64
import json
import re
import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path

import pytest

from tests.release_evidence import release_screen
from tests.shell_support import settings_tab
from tests.test_release_live import ENV, LIVE, Owner, digest, sandbox, torrents, until
from tests.test_release_sandbox import load
from tests.test_release_sonarr_live import complete_hashes

pytestmark = pytest.mark.skipif(not LIVE, reason="requires the isolated release sandbox")

INSTANCES = {role: "l5-" + role for role in ("seeder", "transmission", "indexer", "tl")}
SOURCES = {"harbour": "Harbour Torznab", "tr4ker": "tr4ker", "usenet": "Harbour Newznab"}


def remove_role(identifier, name, case, mounts):
    spec = json.loads(sandbox.run("docker", "inspect", identifier))[0]
    assert re.fullmatch(r"[a-f0-9]{64}", identifier) and spec["Id"] == identifier
    assert spec["Name"] == "/tlrel-" + name and name in INSTANCES.values()
    assert spec["Config"]["Labels"]["tl.throwaway"] == "release-beta52"
    assert not spec["HostConfig"]["PortBindings"]
    assert set(spec["NetworkSettings"]["Networks"]) == {sandbox.NETWORK}
    actual = {m["Destination"]: m for m in spec["Mounts"]}
    for dest, path in mounts.items():
        assert path.is_relative_to(case) and actual[dest]["Type"] == "bind"
        assert Path(actual[dest]["Source"]).resolve() == path
    sandbox.run("docker", "rm", "-f", identifier)


@pytest.fixture
def scenario(tmp_path):
    base = Path(ENV["TL_REL_DATA"]).resolve()
    net = json.loads(sandbox.run("docker", "network", "inspect", sandbox.NETWORK))[0]
    assert net["Internal"] and net["Labels"]["tl.throwaway"] == "release-beta52"
    case = base / "scenarios" / tmp_path.parent.name
    case.mkdir(parents=True, exist_ok=False)
    proof = Path(ENV["TL_REL_EVIDENCE"]) / "prowlarr" / case.name
    proof.mkdir(parents=True, exist_ok=False)
    sandbox.prepare(case)
    shutil.copyfile(base / "pki/bundle.pem", case / "pki/bundle.pem")
    (case / "indexer/releases.json").write_text("[]")
    releases = sandbox.release_media.write_indexer_sources(case)
    with ExitStack() as stack:
        for role, name in INSTANCES.items():
            cmd = sandbox.command(role, case, instance=name)
            binds = {}
            for idx, token in enumerate(cmd):
                if token == "-v":
                    src, dst, *_ = cmd[idx + 1].split(":")
                    if Path(src).resolve().is_relative_to(case):
                        binds[dst] = Path(src).resolve()
            assert "/tmp" in binds and "/dev/shm" in binds
            identifier = sandbox.run(*cmd)
            stack.callback(remove_role, identifier, name, case, binds)
        sandbox.wait(list(INSTANCES), instances=INSTANCES)
        seed = sandbox.ip(INSTANCES["seeder"])
        hashes = set()
        for source in ("harbour", "tr4ker"):
            for row in releases[source]:
                infohash = row["infohash"]
                path = case / "indexer" / source / "torrents" / (infohash + ".torrent")
                answer = sandbox.rpc(
                    seed,
                    "torrent-add",
                    metainfo=base64.b64encode(path.read_bytes()).decode(),
                    **{"download-dir": "/downloads/complete", "paused": False},
                )
                assert answer["result"] == "success"
                hashes.add(infohash)
        until(
            lambda: complete_hashes(seed) == hashes,
            "the native seeder did not confirm the four releases",
        )
        hub = stack.enter_context(
            load("release_prowlarr").prowlarr(case, role="l5-prowlarr", indexer="l5-indexer")
        )
        app_url = f"http://{sandbox.ip(INSTANCES['tl'])}:8787"
        owner = Owner(app_url)
        stack.callback(owner.http.close)
        sab = stack.enter_context(load("release_sab").paused_sab(case))
        try:
            yield case, proof, releases, hub, sab, owner, app_url
        finally:
            record(proof, "owner-requests", owner.calls)
            source_log = case / "indexer/http.jsonl"
            if source_log.exists():
                shutil.copyfile(source_log, proof / "indexer-requests.jsonl")


def record(directory, label, value):
    (directory / (label + ".json")).write_text(json.dumps(value, indent=2))


def job(owner, **payload):
    result = owner.job(owner.post("/api/jobs", payload)["id"])
    assert result["status"] == "completed", (payload["kind"], result.get("error"))
    return result["result"]


def configure(owner):
    host = "http://tlrel-l5-transmission:9091"
    owner.post("/api/setup/client", {"client": "transmission", "host": host})
    owner.post(
        "/api/setup/folder",
        {"purpose": "download", "local": "/data/complete", "client_path": "/downloads/complete"},
    )
    settings = owner.get("/api/settings")
    client = settings["connections"]["client"]
    owner.post(
        "/api/settings/connections",
        {
            "value": {
                "client": {k: client[k] for k in ("client", "name", "host", "username")},
                # The primary connector has no public destination in this rehearsal.
                "indexer": {
                    "url": "http://tlrel-l5-indexer:9117/api",
                    "api_key": sandbox.INDEXER_KEY,
                },
                "tmdb_api_key": "sandbox-tmdb-key",
                "proxy": {"address": "", "username": "", "torrent_client": False},
            }
        },
    )
    owner.post(
        "/api/settings/release_score", {"value": {**settings["release_score"], "threshold": 0}}
    )
    assert owner.get("/api/setup")["download_folder"] == "/data/complete"


def import_sources(owner, hub, proof, app_url):
    listing = owner.post(
        "/api/indexers/hub", {"service": "prowlarr", "url": hub.url, "api_key": hub.api_key}
    )
    actual = {item["name"]: item for item in hub.indexers}
    assert set(actual) == set(SOURCES.values()) == {r["name"] for r in listing["available"]}
    source_ids = [str(r["id"]) for r in hub.indexers]
    imported = owner.post("/api/indexers/hub/import", {"ids": source_ids})
    assert sorted(imported["added"]) == sorted(SOURCES.values()) and not imported["failed"]
    assert owner.post("/api/indexers/hub/import", {"ids": source_ids})["added"] == []
    configured = {r["name"]: r for r in owner.get("/api/indexers")["indexers"]}
    result = {}
    evidence = []
    for source, name in SOURCES.items():
        row = configured[name]
        protocol = "usenet" if source == "usenet" else "torrent"
        assert row["source"] == "prowlarr" and row["enabled"] and row["has_key"]
        assert row["url"] == f"{hub.url}/{actual[name]['id']}/api"
        assert not row["c411"] and row["tracker"] == "" and row["protocol"] == protocol
        assert row["id"] != "tr4ker"
        caps = owner.post(f"/api/indexers/{row['id']}/test")
        assert caps["ok"] and "search" in caps["modes"]
        result[source] = row["id"]
        evidence.append(
            {
                "id": row["id"],
                "name": name,
                "protocol": protocol,
                "source": "prowlarr",
                "caps": caps["modes"],
            }
        )
    record(proof, "01-import-and-caps", {"imported": evidence, "native": list(hub.indexers)})

    def ready(page):
        panel = page.frame_locator("#settings-frame")
        settings_tab(panel, "Indexeurs").click()
        for name in SOURCES.values():
            panel.locator(".indexer-card").filter(has_text=name).first.wait_for()

    release_screen(app_url, ENV["TL_REL_PASSWORD"], proof / "01-indexers.png", "setup", ready)
    return result


def definition(identifier, query):
    return {
        "name": query,
        "tracker": identifier,
        "query": query,
        "categories": [2000],
        "mode": "review_only",
        "include_current": True,
    }


def subscription(owner, tracker, query, expected_hash):
    spec = definition(tracker, query)
    preview = owner.post("/api/feeds/preview", spec)
    assert any(r["infohash"] == expected_hash and r["tracker"] == tracker for r in preview["rows"])
    saved = owner.post("/api/feeds", {"subscription": spec})
    fresh = owner.post(f"/api/feeds/{saved['id']}/refresh")
    assert fresh["status"] == "refreshed"
    assert any(
        r["infohash"] == expected_hash and r["metadata"]["tracker"] == tracker
        for r in fresh["rows"]
    )
    return saved["id"]


def delivery(case, row):
    host = sandbox.ip(INSTANCES["transmission"])
    until(
        lambda: row["infohash"] in complete_hashes(host),
        f"native client never seeded {row['name']}",
        240,
    )
    check = {}
    for entry in row["files"]:
        copy = case / "data/complete" / row["name"] / entry
        original = case / "seeder/complete" / row["name"] / entry
        assert not original.samefile(copy)
        check[entry] = digest(copy)
        assert check[entry] == digest(original)
    (native,) = [
        t
        for t in torrents(host, "status", "percentDone", "downloadedEver")
        if t["hashString"] == row["infohash"]
    ]
    return {"native": native, "sha256": check}


def edition(rows, source, tmdb):
    (row,) = [r for r in rows[source] if str(r["tmdb"]) == str(tmdb)]
    return row


def prove_pacing(owner, ids, hub, case, proof):
    # A query-limited RSS preview performs a real SearchQuery on one specific Indexer.
    # Run during an otherwise quiet period; no saved subscriptions or follows exist yet.
    times = {}
    observed = {}

    def search(step, source, marker):
        query = "Nosferatu " + marker
        before = time.monotonic()
        owner.post("/api/feeds/preview", definition(ids[source], query))
        after = time.monotonic()
        times[step] = {"start": before, "end": after, "source": source, "query": query}
        observed[step] = {
            r["name"]: r["next_request_in"]
            for r in owner.get("/api/indexers")["indexers"]
            if r["id"] in (ids["harbour"], ids["tr4ker"])
        }

    search("slow-start", "harbour", "l5paceheaders slow")
    search("fast-start", "tr4ker", "l5paceheaders fast")
    sync = owner.post("/api/indexers/hub/sync")
    assert not sync["removed"] and not sync["renamed"]
    with ThreadPoolExecutor(max_workers=1) as pending:
        slower = pending.submit(search, "slow-next", "harbour", "l5pacecheck slow")
        search("fast-next", "tr4ker", "l5pacecheck fast")
        slower.result(timeout=30)
    assert times["slow-next"]["start"] < times["fast-next"]["end"] < times["slow-next"]["end"]
    log = [json.loads(line) for line in (case / "indexer/http.jsonl").read_text().splitlines()]
    searches = [e for e in log if "l5pace" in e.get("path", "").casefold()]
    receipts = {}
    for step, item in times.items():
        marker = "l5paceheaders" if step.endswith("-start") else "l5pacecheck"
        entries = [
            e
            for e in searches
            if e.get("source") == item["source"] and marker in e["path"].casefold()
        ]
        assert entries, (step, searches)
        receipts[step] = entries[0]
    front = hub.pace_receipts()
    app_receipts = {}
    for step, item in times.items():
        probe = "headers" if step.endswith("-start") else "check"
        (event,) = [r for r in front if r["source"] == item["source"] and r["probe"] == probe]
        assert event["status"] == 200
        if probe == "headers":
            assert event["reset"] == (8 if item["source"] == "harbour" else 2)
        app_receipts[step] = event
    epochs = {step: event["elapsed_ns"] / 1e9 for step, event in receipts.items()}
    slow = epochs["slow-next"] - epochs["slow-start"]
    fast = epochs["fast-next"] - epochs["fast-start"]
    record(
        proof,
        "02-per-source-pacing",
        {
            "app": times,
            "remaining_seconds": observed,
            "upstream": receipts,
            "app_facing_proxy": app_receipts,
            "window_source": "The local test proxy adds the two rate-limit headers.",
            "upstream_intervals_seconds": {"harbour": slow, "tr4ker": fast},
        },
    )
    # Both windows were armed through real responses, and the shorter one finished before
    # Harbour was eligible again. These comparisons use request arrivals on one clock.
    for prefix, window in (("slow", 8), ("fast", 2)):
        gap = (
            app_receipts[prefix + "-next"]["elapsed_ns"]
            - app_receipts[prefix + "-start"]["finished_ns"]
        ) / 1e9
        assert gap >= window - 0.02, (prefix, gap)
    assert app_receipts["fast-next"]["elapsed_ns"] < app_receipts["slow-next"]["elapsed_ns"]
    assert observed["slow-start"][SOURCES["harbour"]] > 0
    assert observed["fast-start"][SOURCES["tr4ker"]] > 0
    assert slow >= 7.8 and fast >= 1.8
    assert epochs["fast-next"] < epochs["slow-start"] + 7.8


def test_prowlarr_import_routes_search_rss_queue_and_follows(scenario):
    case, proof, rows, hub, sab, owner, app_url = scenario
    configure(owner)
    sab_client = owner.post(
        "/api/usenet-clients",
        {
            "name": "L5 SABnzbd",
            "kind": "sabnzbd",
            "host": sab.url,
            "api_key": sab.key,
            "path_mappings": [{"local": "/data", "qbit": "/downloads"}],
        },
    )
    ids = import_sources(owner, hub, proof, app_url)
    prove_pacing(owner, ids, hub, case, proof)
    result = job(owner, kind="search", query="Nosferatu", trackers=list(ids.values()))
    searched = {}
    for source in SOURCES:
        reference = edition(rows, source, "653")
        entries = [
            r
            for r in result["rows"]
            if r["tracker"] == ids[source] and r["title"] == reference["name"]
        ]
        assert len(entries) == 1, (source, [(r["tracker"], r["title"]) for r in result["rows"]])
        row = entries[0]
        if source == "usenet":
            assert row["protocol"] == "usenet"
        else:
            assert row["hash"] == reference["infohash"]
        searched[source] = {k: row[k] for k in ("title", "tracker", "hash", "protocol") if k in row}
    record(proof, "03-search", searched)

    def shown(page):
        panel = page.frame_locator("#search-frame")
        chips = panel.locator("#search-trackers")
        for identifier in ids.values():
            chip = chips.locator(f'[data-tracker="{identifier}"]')
            chip.wait_for()
            if chip.get_attribute("aria-pressed") == "false":
                chip.click()
        primary = chips.locator('[data-tracker="c411"]')
        if primary.get_attribute("aria-pressed") == "true":
            primary.click()
        panel.locator("#search-query").fill("Nosferatu")
        panel.locator("#search-form .primary").click()
        for row in searched.values():
            panel.locator("#search-table .sr-row").filter(has_text=row["title"]).first.wait_for()

    release_screen(app_url, ENV["TL_REL_PASSWORD"], proof / "03-search.png", "search", shown)

    # The Search view can show rows while another pane job is finishing. Settings changes
    # wait for the application's own job lock; film and series indexing have their own lanes.
    until(
        lambda: (
            not any(
                row["status"] in {"queued", "running"}
                and row.get("lane") not in {"films", "series"}
                for row in owner.get("/api/jobs")
            )
        ),
        "the live Search view did not finish its foreground jobs",
        120,
    )
    # Deliver the NZB with the product's separate Usenet action, while the result is active.
    nzb = edition(rows, "usenet", 653)
    nd = (case / "indexer/usenet/nzbs" / (nzb["guid"] + ".nzb")).read_bytes()
    sent = owner.post(
        "/api/search/workspace/usenet-send",
        {"hash": searched["usenet"]["hash"], "usenet_client": sab_client["id"]},
    )
    jid = sent["job_id"]
    native = until(
        lambda: next((s for s in sab.jobs() if s["nzo_id"] == jid), None),
        "SABnzbd did not accept the selected Newznab release",
    )
    assert until(
        lambda: sab.backup_matches(nd),
        "SABnzbd's received descriptor bytes differ from the selected NZB",
    )
    assert not owner.get("/api/queue")
    record(
        proof,
        "04-usenet",
        {
            "native_id": jid,
            "native_name": native["filename"],
            "status": native["status"],
            "source": SOURCES["usenet"],
            "bytes_matched": len(nd),
        },
    )
    owner.post(f"/api/usenet-clients/{sab_client['id']}/remove")

    # Queue one Search result, then the other source's saved RSS release; neither shares a hash.
    first, second = (edition(rows, source, 653) for source in ("harbour", "tr4ker"))
    enqueue = job(owner, kind="enqueue", hashes=[first["infohash"]])
    assert enqueue["queued"] == 1
    subscriptions = {}
    for source in ("harbour", "tr4ker"):
        row = edition(rows, source, 653)
        subscriptions[source] = subscription(owner, ids[source], "Nosferatu", row["infohash"])
    selection = owner.post(
        "/api/feed-selections", {"name": "L5 tr4ker edition", "hashes": [second["infohash"]]}
    )
    owner.post(
        f"/api/feed-selections/{selection['id']}/enqueue",
        {"client_id": "default", "folder": "/data/complete"},
    )
    queue = owner.get("/api/queue")
    assert {(r["tracker"], r["hash"], r["status"]) for r in queue} == {
        (ids["harbour"], first["infohash"], "queued"),
        (ids["tr4ker"], second["infohash"], "queued"),
    }
    record(
        proof,
        "05-source-queue",
        {
            "subscriptions": subscriptions,
            "queue": [{k: r[k] for k in ("hash", "title", "tracker", "status")} for r in queue],
        },
    )

    def queued(page):
        panel = page.frame_locator("#search-frame")
        panel.locator("#search-tab-queue").click()
        for row in (first, second):
            panel.locator("#queue-table tr[data-key]").filter(has_text=row["name"]).wait_for()

    release_screen(app_url, ENV["TL_REL_PASSWORD"], proof / "05-source-queue.png", "search", queued)
    sent = job(owner, kind="send-queue")
    assert sent["added"] == 2, [(r.get("outcome"), r.get("reason")) for r in sent["rows"]]
    record(
        proof,
        "06-transmission",
        {src: delivery(case, row) for src, row in (("harbour", first), ("tr4ker", second))},
    )

    # A second movie has its own user-visible Follow. Its positive RSS result comes
    # from one imported Torznab, independent of the two prior manual deliveries.
    expected = edition(rows, "tr4ker", 19)
    expected_feed = subscription(owner, ids["tr4ker"], "Metropolis", expected["infohash"])
    assert (
        owner.call("PUT", "/api/follows/settings", json={"auto": True, "reserve_gb": 0}).status_code
        == 200
    )
    made = owner.post("/api/follows", {"tmdb": "19", "auto": True, "delay": 0})

    def selected():
        result = owner.get("/api/follows")
        return next(
            (r["sent"] for r in result["follows"] if r["id"] == made["id"] and r.get("sent")), None
        )

    choice = until(selected, "the followed film was not sent by its imported Indexer", 150)
    assert choice["hash"] == expected["infohash"] and choice["indexer"] == ids["tr4ker"]
    receipt = delivery(case, expected)
    record(
        proof,
        "07-follow",
        {
            "follow": made["id"],
            "subscription": expected_feed,
            "hash": choice["hash"],
            "indexer": choice["indexer"],
            "delivery": receipt,
        },
    )

    def follow_ready(page):
        rss = page.frame_locator("#feeds-frame")
        rss.get_by_role("tab", name="Suivis", exact=True).click()
        rss.locator("#follows-body tbody tr").filter(has_text="Metropolis").wait_for()

    release_screen(app_url, ENV["TL_REL_PASSWORD"], proof / "07-follow.png", "feeds", follow_ready)
