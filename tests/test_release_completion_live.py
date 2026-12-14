"""L11: verify Cross-seed and archive completion through each native Torrent Client."""

from __future__ import annotations

import base64
import json
import shutil
import sqlite3
import time
from contextlib import ExitStack
from pathlib import Path

import pytest

from tests.release_evidence import release_screen
from tests.test_release_indexers_live import job, record
from tests.test_release_live import ENV, LIVE, Owner, digest, sandbox, torrents, until
from tests.test_release_sandbox import load
from tests.test_release_sonarr_live import complete_hashes

pytestmark = pytest.mark.skipif(not LIVE, reason="requires the isolated release sandbox")

INSTANCES = {role: "l11-" + role for role in ("seeder", "indexer", "tl")}
BOARD = "/api/files/organisation"


def sql(case, database, statement, params=()):
    path = case / "tl/config" / database
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as db:
        return db.execute(statement, params).fetchall()


def remove(identifier, role, mounts, checks):
    if checks.checked(identifier, role, mounts)["Id"] != identifier:
        raise ValueError("The L11 role changed before cleanup")
    sandbox.run("docker", "rm", "-f", identifier)


@pytest.fixture
def scenario(request, tmp_path):
    kind = request.param
    client_fixture = load("release_completion_client")
    base = Path(ENV["TL_REL_DATA"]).resolve()
    net = json.loads(sandbox.run("docker", "network", "inspect", sandbox.NETWORK))[0]
    assert net["Internal"] and net["Labels"]["tl.throwaway"] == "release-beta52"
    case = base / "scenarios" / (tmp_path.parent.name + "-" + kind)
    case.mkdir(parents=True, exist_ok=False)
    proof = Path(ENV["TL_REL_EVIDENCE"]) / "completion" / case.name
    proof.mkdir(parents=True, exist_ok=False)
    sandbox.prepare(case)
    shutil.copyfile(base / "pki/bundle.pem", case / "pki/bundle.pem")
    (case / "indexer/releases.json").write_text("[]")
    rows = sandbox.release_media.write_completion_sources(case)
    with ExitStack() as stack:
        for role, name in INSTANCES.items():
            cmd = sandbox.command(role, case, instance=name)
            binds = {}
            for i, token in enumerate(cmd):
                if token == "-v":
                    src, dst, *_ = cmd[i + 1].split(":")
                    if Path(src).resolve().is_relative_to(case):
                        binds[dst] = Path(src).resolve()
            assert "/tmp" in binds and "/dev/shm" in binds
            identifier = sandbox.run(*cmd)
            stack.callback(remove, identifier, name, binds, client_fixture)
        sandbox.wait(list(INSTANCES), instances=INSTANCES)
        seed = sandbox.ip(INSTANCES["seeder"])
        payloads = {k: rows[k] for k in ("original", "zip", "7z")}
        if kind == "transmission":
            payloads["fast_zip"] = rows["fast_zip"]
        for row in payloads.values():
            descriptor = (
                case / "indexer" / row["source"] / "torrents" / (row["infohash"] + ".torrent")
            )
            added = sandbox.rpc(
                seed,
                "torrent-add",
                metainfo=base64.b64encode(descriptor.read_bytes()).decode(),
                **{"download-dir": "/downloads/complete", "paused": False},
            )
            assert added["result"] == "success"
        wanted = {r["infohash"] for r in payloads.values()}
        until(
            lambda: complete_hashes(seed) == wanted,
            "the native seeder did not finish checking its originals",
        )
        held = [rows[k]["infohash"] for k in ("original", "zip", "7z")]
        assert sandbox.rpc(seed, "torrent-stop", ids=held)["result"] == "success"
        until(
            lambda: all(
                r["status"] == 0 for r in torrents(seed, "status") if r["hashString"] in held
            ),
            "the fixture peers were not stopped",
        )
        assert rows["twin"]["infohash"] not in {r["hashString"] for r in torrents(seed)}
        native = stack.enter_context(client_fixture.client(case, kind))
        url = f"http://{sandbox.ip(INSTANCES['tl'])}:8787"
        owner = Owner(url)
        stack.callback(owner.http.close)
        try:
            yield kind, case, proof, rows, seed, native, owner, url
        finally:
            for label, probe in (
                ("last-native-state", native.snapshot),
                ("last-cross-seed", lambda: owner.get("/api/cross-seed")),
                ("last-auto-results", lambda: owner.get(BOARD + "/auto-results")),
            ):
                try:
                    record(proof, label, probe())
                except Exception as error:  # no failed diagnostic masks the original test result
                    record(proof, label, {"unavailable": type(error).__name__})
            record(proof, "owner-requests", owner.calls)
            if (case / "indexer/http.jsonl").exists():
                shutil.copyfile(case / "indexer/http.jsonl", proof / "indexer-requests.jsonl")


def configure(owner, native):
    native.configure(owner)
    assert owner.get("/api/setup")["download_folder"] == "/data/complete"
    # Even a Search targeting only an added Indexer initializes the primary adapter.
    # Its dedicated local endpoint exposes an empty catalogue for this scenario.
    owner.post(
        "/api/setup/indexer",
        {"url": "http://tlrel-l11-indexer:9117/api", "api_key": sandbox.INDEXER_KEY},
    )
    for feature in ("files", "organisation", "ranger"):
        owner.post(f"/api/settings/features/{feature}", {"enabled": True})
    for route, body in (
        ("/role", {"path": "/data/complete", "role": "prov"}),
        ("/auto", {"path": "/data/complete", "on": True}),
        ("/unpack-on-completion", {"on": True}),
    ):
        owner.post(BOARD + route, body)
    assert owner.get(BOARD)["unpack_on_completion"]
    ids = {}
    for source in ("harbour", "tr4ker"):
        saved = owner.post(
            "/api/indexers",
            {
                "name": source.title(),
                "url": f"http://tlrel-l11-indexer:9117/{source}/api",
                "api_key": sandbox.INDEXER_KEY,
            },
        )
        ids[source] = saved["id"]
    configured = owner.post(
        "/api/cross-seed/settings",
        {
            "enabled": True,
            "on_completion": True,
            "include_library": False,
            "threshold": 1.0,
            "auto_add": True,
        },
    )
    assert configured["enabled"] and configured["on_completion"] and configured["auto_add"]
    return ids


def enqueue(owner, source_id, rows):
    # All selected hashes come from the original release's Indexer, never the twin's.
    for title in ("Nosferatu", "The General"):
        group = [r for r in rows if r["name"].startswith(title.replace(" ", "."))]
        if not group:
            continue
        found = job(owner, kind="search", query=title, trackers=[source_id])
        candidates = {(r["tracker"], r["hash"]) for r in found["rows"]}
        assert all((source_id, r["infohash"]) in candidates for r in group), candidates
        assert job(owner, kind="enqueue", hashes=[r["infohash"] for r in group])["queued"] == len(
            group
        )
    sent = job(owner, kind="send-queue")
    assert sent["added"] == len(rows), [(r.get("outcome"), r.get("reason")) for r in sent["rows"]]


def native_files(case, entry, row):
    assert set(entry["files"]) == {f"{row['name']}/{name}" for name in row["payload_sha256"]}
    paths = {}
    for relative, expected in row["payload_sha256"].items():
        name = f"{row['name']}/{relative}"
        assert entry["files"][name] > 0
        save = Path(entry["save_path"]).relative_to("/downloads")
        path = (case / "data" / save / name).resolve(strict=True)
        assert path.is_relative_to(case / "data")
        info = path.stat()
        assert info.st_size == entry["files"][name]
        checksum = digest(path)
        assert checksum == expected
        paths[relative] = {
            "dev": info.st_dev,
            "ino": info.st_ino,
            "size": info.st_size,
            "sha256": checksum,
        }
    return paths


def start_seeding(host, ids):
    assert sandbox.rpc(host, "torrent-start", ids=ids)["result"] == "success"
    assert sandbox.rpc(host, "torrent-reannounce", ids=ids)["result"] == "success"


def completed(native, infohash):
    state = native.snapshot()
    torrent = state["torrents"].get(infohash)
    if torrent and torrent["seeding"] and torrent["pieces_have"] == torrent["pieces_total"] > 0:
        return state
    return None


def observed_downloads(case, hashes):
    seen = {h for (h,) in sql(case, "auto-tidy.sqlite", "SELECT hash FROM seen")}
    pending = sql(case, "catalogue.sqlite", "SELECT sources FROM crossseed_downloading")
    cross = {k for (encoded,) in pending for k in json.loads(encoded)}
    if hashes <= seen and {"torrent:" + h for h in hashes} <= cross:
        return {
            "auto_seen": sorted(seen),
            "cross_seed_downloading": sorted(cross),
            "at": time.time(),
        }
    return None


def extracted(case, owner, native, rows):
    observed = owner.get(BOARD + "/auto-results")["results"]
    by_hash = {row["hash"]: row for row in observed}
    if not all(row["infohash"] in by_hash for row in rows):
        return None
    data = {}
    snapshot = native.snapshot()
    for row in rows:
        result = by_hash[row["infohash"]]
        assert result["state"] == "queued", result
        archive = case / "data/complete" / row["name"] / row["files"][0]
        siblings = archive.with_suffix("")
        assert result["detail"].endswith(str(Path("/data/complete") / row["name"] / siblings.name))
        assert {
            p.relative_to(siblings).as_posix() for p in siblings.rglob("*") if p.is_file()
        } == set(row["members_sha256"])
        checks = {name: digest(siblings / name) for name in row["members_sha256"]}
        assert checks == row["members_sha256"]
        tracked = snapshot["torrents"][row["infohash"]]
        assert tracked["seeding"] and tracked["pieces_have"] == tracked["pieces_total"] > 0
        data[row["infohash"]] = {
            "auto": result,
            "members_sha256": checks,
            "native": tracked,
            "archive": native_files(case, tracked, row),
            "extracted_folder": str(siblings.relative_to(case)),
        }
    return data


@pytest.mark.parametrize("scenario", ["transmission", "qbittorrent", "deluge"], indirect=True)
def test_cross_seed_and_unpack_when_native_downloads_finish(scenario):
    kind, case, proof, rows, seed, native, owner, url = scenario
    sources = configure(owner, native)
    original, twin = rows["original"], rows["twin"]
    a, b = original["infohash"], twin["infohash"]
    assert (
        a != b
        and original["files"] == twin["files"]
        and original["payload_sha256"] == twin["payload_sha256"]
    )
    initial = native.snapshot()
    assert not initial["torrents"]
    controlled = [original, rows["zip"]]
    if kind != "qbittorrent":
        controlled.append(rows["7z"])
    enqueue(owner, sources["harbour"], controlled)
    hashes = {r["infohash"] for r in controlled}
    watching = until(
        lambda: observed_downloads(case, hashes),
        "both normal completion workers did not see the downloads in progress",
        155,
    )
    zero = native.snapshot()
    assert set(zero["torrents"]) == hashes and all(
        t["downloaded"] == t["pieces_have"] == 0 for t in zero["torrents"].values()
    )
    record(
        proof,
        "01-pending",
        {
            "client": kind,
            "workers": watching,
            "native": zero,
            "seeder": torrents(seed, "status", "percentDone"),
        },
    )
    start_seeding(seed, [a])

    def original_received():
        state = completed(native, a)
        if state and state["torrents"][a]["downloaded"] >= original["size"] > 0:
            if state["session_downloaded"] - zero["session_downloaded"] >= original["size"]:
                return state
        return None

    first = until(
        original_received, "the native piece and payload counters did not confirm the original", 240
    )
    files = native_files(case, first["torrents"][a], original)
    record(proof, "02-original", {"native": first, "files": files})
    until(lambda: completed(native, b), "the cross-seed twin did not verify and reach seeding", 180)
    accepted = until(
        lambda: next(
            (
                r
                for r in owner.get("/api/cross-seed")["rows"]
                if r["hash"] == b and r["state"] == "added"
            ),
            None,
        ),
        "the application did not acknowledge the twin as added",
        100,
    )
    checked = native.snapshot()
    for infohash in (a, b):
        torrent = checked["torrents"][infohash]
        assert torrent["seeding"] and torrent["pieces_have"] == torrent["pieces_total"] > 0
    assert accepted["full"] and all(step["done"] for step in accepted["steps"])
    assert accepted["indexer_id"] == sources["tr4ker"]
    assert checked["torrents"][b]["downloaded"] == 0 and checked["torrents"][a]["seeding"]
    assert checked["session_downloaded"] == first["session_downloaded"]
    assert (
        native_files(case, checked["torrents"][b], twin)
        == files
        == native_files(case, checked["torrents"][a], original)
    )
    assert b not in {r["hashString"] for r in torrents(seed)}
    record(
        proof,
        "03-verified-twin",
        {
            "native": checked,
            "files": files,
            "activity": accepted,
            "session_delta_after_original": checked["session_downloaded"]
            - first["session_downloaded"],
        },
    )

    def twin_ready(page):
        panel = page.frame_locator("#reseed-frame")
        panel.get_by_role("button", name="Cross-seed", exact=True).click()
        panel.locator('[data-cross-filter="added"]').click()
        panel.locator("[data-cross]").filter(has_text=original["name"]).first.wait_for()

    release_screen(
        url, ENV["TL_REL_PASSWORD"], proof / "03-verified-twin.png", "library", twin_ready
    )
    archives = [rows["zip"], rows["7z"]]
    preloaded = None
    if kind == "qbittorrent":
        sample = rows["fast_zip"]
        fhash = sample["infohash"]
        assert fhash not in {r["hashString"] for r in torrents(seed)}
        stopped = native.stage_stopped_archive(sample)
        assert not stopped["seeding"] and stopped["pieces_have"] == stopped["downloaded"] == 0
        # The distinct, pending 7z is first registered after the negative control. Its new
        # durable observation proves Auto performed an inventory with that control stopped.
        enqueue(owner, sources["harbour"], [rows["7z"]])
        witnessed = until(
            lambda: observed_downloads(case, {rows["7z"]["infohash"]}),
            "Auto did not observe the neighboring 7z with the local archive stopped",
            155,
        )
        before_check = native.snapshot()
        held = before_check["torrents"][fhash]
        assert not held["seeding"] and held["downloaded"] == held["pieces_have"] == 0
        assert held["state"] == "stoppedDL" and held["progress"] == 0
        verified = native.verify_staged_archive(sample)
        checked_at = time.time()
        assert verified["seeding"] and verified["pieces_have"] == verified["pieces_total"] > 0
        assert verified["downloaded"] == 0
        assert native.snapshot()["session_downloaded"] == before_check["session_downloaded"]
        preloaded = {
            "stopped": stopped,
            "native_before_check": held,
            "poll_witness": witnessed,
            "native_after_recheck": verified,
            "verified_at": checked_at,
            "native_file": native_files(case, verified, sample),
            "session_delta": 0,
            "local_staging": "Local bytes attached before the native recheck.",
        }
        record(proof, "04-local-recheck", preloaded)
    start_seeding(seed, [r["infohash"] for r in archives])
    actual = until(
        lambda: extracted(case, owner, native, archives),
        "ZIP and 7z did not extract beside their seeded downloads",
        220,
    )
    record(proof, "04-archives", actual)

    if preloaded:
        sample = rows["fast_zip"]
        fhash = sample["infohash"]
        after_poll = min(row["auto"]["at"] for row in actual.values())
        assert after_poll > preloaded["verified_at"]
        handled = owner.get(BOARD + "/auto-results")["results"]
        assert fhash not in {r["hash"] for r in handled}
        row = native.snapshot()["torrents"][fhash]
        assert (
            row["seeding"]
            and row["downloaded"] == 0
            and row["pieces_have"] == row["pieces_total"] > 0
        )
        archive = case / "data/complete" / sample["name"] / sample["files"][0]
        assert not archive.with_suffix("").exists()
        assert native_files(case, row, sample) == preloaded["native_file"]
        record(
            proof,
            "05-local-archive-left-seeding",
            {
                **preloaded,
                "later_auto_result_at": after_poll,
                "handled_hashes": [r["hash"] for r in handled],
                "has_extracted_sibling": False,
                "final_native": row,
            },
        )

    def archives_ready(page):
        panel = page.frame_locator("#files-frame")
        panel.locator('[data-tab="organisation"]').click()
        for row in archives:
            panel.locator("#og-auto-results tbody tr").filter(has_text=row["name"]).first.wait_for()

    release_screen(url, ENV["TL_REL_PASSWORD"], proof / "04-archives.png", "files", archives_ready)

    if kind == "transmission":
        previous = max(row["auto"]["at"] for row in actual.values())
        fast = rows["fast_zip"]
        fhash = fast["infohash"]
        assert fhash in complete_hashes(seed) and fhash not in native.snapshot()["torrents"]
        enqueue(owner, sources["harbour"], [fast])
        quick = until(lambda: completed(native, fhash), "the fast ZIP did not complete", 90)
        received = quick["torrents"][fhash]
        # Transmission's native timestamps have whole-second precision.
        assert previous - 1 < received["added_at"] <= received["completed_at"] < previous + 60
        assert received["downloaded"] >= fast["size"]
        assert not sql(case, "auto-tidy.sqlite", "SELECT 1 FROM seen WHERE hash=?", (fhash,))
        result = until(
            lambda: extracted(case, owner, native, [fast]),
            "Auto missed the archive that finished between two polls",
            150,
        )
        assert result[fhash]["auto"]["at"] > received["completed_at"]
        assert sql(case, "auto-tidy.sqlite", "SELECT 1 FROM seen WHERE hash=?", (fhash,))
        record(
            proof,
            "05-fast-archive",
            {
                "last_auto_result_at": previous,
                "initial_native": received,
                "auto_saw_incomplete": False,
                "extracted": result[fhash],
            },
        )
