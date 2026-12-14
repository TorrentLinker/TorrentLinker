"""L10: announces on real Ergo drive an indexed download and respect that source's pace."""

from __future__ import annotations

import base64
import json
import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from email.utils import formatdate
from itertools import pairwise
from pathlib import Path

import pytest

from tests.release_evidence import release_screen
from tests.shell_support import settings_tab
from tests.test_release_completion_live import remove
from tests.test_release_indexers_live import definition, record
from tests.test_release_live import ENV, LIVE, Owner, digest, sandbox, torrents, until
from tests.test_release_sandbox import load
from tests.test_release_sonarr_live import complete_hashes

pytestmark = pytest.mark.skipif(not LIVE, reason="requires the isolated release sandbox")

INSTANCES = {kind: "l10-" + kind for kind in ("seeder", "transmission", "indexer", "tl")}
RELEASE_BOT = "TorrentLinker"
SOURCE = "tr4ker"
PACE_QUERY = "l5paceheaders"
BURST = 8


def publish(case, source, rows):
    destination = case / "indexer" / source / "releases.json"
    temp = destination.with_suffix(".new")
    temp.write_text(json.dumps(rows))
    temp.replace(destination)


def releases(case):
    media = sandbox.release_media
    rows = []
    for idx, film in enumerate((media.FILM, media.BAD_FILM, media.ARCHIVE_FILM)):
        title = film["title"].replace(" ", ".")
        marker = "." + PACE_QUERY if idx == 2 else ""
        name = f"{title}.{film['year']}.MULTi.1080p.WEB-DL.H264{marker}-L10"
        root = case / "seeder/complete" / name
        file = media.video(root / (name + ".mkv"), size="1920x1080", hue=idx + 4)
        blob, infohash = media.make_torrent(root, source=f"{case.name}-{idx}", private=True)
        (case / "indexer" / SOURCE / "torrents" / (infohash + ".torrent")).write_bytes(blob)
        rows.append(
            dict(
                name=name,
                infohash=infohash,
                category=2000,
                size=file.stat().st_size,
                pubdate=formatdate(usegmt=True),
                seeders=1,
                files=[file.name],
                tmdb=film["tmdb"],
                imdb=film["imdb"],
            )
        )
    return rows


def requests(case):
    path = case / "indexer/http.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


@pytest.fixture
def scenario(tmp_path):
    base = Path(ENV["TL_REL_DATA"]).resolve()
    case = base / "scenarios" / tmp_path.parent.name
    case.mkdir(parents=True, exist_ok=False)
    proof = Path(ENV["TL_REL_EVIDENCE"]) / "irc" / case.name
    proof.mkdir(parents=True, exist_ok=False)
    net = json.loads(sandbox.run("docker", "network", "inspect", sandbox.NETWORK))[0]
    assert net["Internal"] and net["Labels"]["tl.throwaway"] == "release-beta52"
    sandbox.prepare(case)
    shutil.copyfile(base / "pki/bundle.pem", case / "pki/bundle.pem")
    (case / "indexer/releases.json").write_text("[]")
    for source in (SOURCE, "harbour"):
        (case / "indexer" / source / "torrents").mkdir(parents=True)
        publish(case, source, [])
    rows = releases(case)
    checks = load("release_completion_client")
    with ExitStack() as stack:
        for kind, name in INSTANCES.items():
            cmd = sandbox.command(kind, case, instance=name)
            cmd.insert(2, "--pull=never")
            mounts = {}
            for i, flag in enumerate(cmd):
                if flag == "-v":
                    src, dst, *_ = cmd[i + 1].split(":")
                    if Path(src).resolve().is_relative_to(case):
                        mounts[dst] = Path(src).resolve()
            assert "/tmp" in mounts and "/dev/shm" in mounts
            cid = sandbox.run(*cmd)
            stack.callback(remove, cid, name, mounts, checks)
            checks.checked(cid, name, mounts)
        sandbox.wait(list(INSTANCES), instances=INSTANCES)
        seed = sandbox.ip(INSTANCES["seeder"])
        for row in rows[:2]:
            descriptor = case / "indexer" / SOURCE / "torrents" / (row["infohash"] + ".torrent")
            reply = sandbox.rpc(
                seed,
                "torrent-add",
                metainfo=base64.b64encode(descriptor.read_bytes()).decode(),
                **{"paused": False, "download-dir": "/downloads/complete"},
            )
            assert reply["arguments"]["torrent-added"]["hashString"] == row["infohash"]
        until(
            lambda: complete_hashes(seed) == {r["infohash"] for r in rows[:2]},
            "Fixture originals did not verify",
        )
        app = f"http://{sandbox.ip(INSTANCES['tl'])}:8787"
        owner = Owner(app)
        stack.callback(owner.http.close)
        irc = stack.enter_context(load("release_irc").fixture(case, instance="l10-irc"))
        sample = stack.enter_context(
            load("release_failure_client").folder_sample(case, downloader=INSTANCES["transmission"])
        )
        try:
            yield case, proof, rows, irc, owner, app, sample
        finally:
            native = sandbox.ip(INSTANCES["transmission"])
            record(
                proof,
                "last-native",
                {
                    "rows": native_rows(native),
                    "stats": sandbox.rpc(native, "session-stats")["arguments"],
                },
            )
            record(proof, "local-indexer-requests", requests(case))
            record(proof, "owner-requests", owner.calls)


def configure(owner, sample):
    native = "http://tlrel-l10-transmission:9091"
    owner.post("/api/setup/client", {"client": "transmission", "host": native})
    checked = owner.post(
        "/api/setup/folder",
        {"purpose": "download", "local": "/data/complete", "client_path": "/downloads/complete"},
    )
    assert checked["verification"] == "existing-file" and checked["sample"]["local"] == sample
    settings = owner.get("/api/settings")
    client = settings["connections"]["client"]
    base = "http://tlrel-l10-indexer:9117"
    owner.post(
        "/api/settings/connections",
        {
            "value": {
                "client": {k: client[k] for k in ("client", "name", "host", "username")},
                "indexer": {"url": base + "/api", "api_key": sandbox.INDEXER_KEY},
                "tmdb_api_key": "sandbox-tmdb-key",
                "proxy": {"address": "", "username": "", "torrent_client": False},
            }
        },
    )
    owner.post(
        "/api/settings/release_score", {"value": {**settings["release_score"], "threshold": 0}}
    )
    owner.call(
        "PUT", "/api/follows/settings", json={"auto": True, "reserve_gb": 0}
    ).raise_for_status()
    return {
        source: owner.post(
            "/api/indexers",
            {"name": source.title(), "url": f"{base}/{source}/api", "api_key": sandbox.INDEXER_KEY},
        )["id"]
        for source in (SOURCE, "harbour")
    }


def line(row):
    return f"New Torrent: {row['name']} :: Cat: Movies :: Size: {row['size'] / 1024:.1f} KiB"


def native_rows(host):
    return torrents(host, "id", "status", "addedDate", "percentDone", "downloadedEver")


def grab(irc, row, owner, target, source, host):
    started = irc.send(line(row))

    def observed():
        return next((r for r in native_rows(host) if r["hashString"] == row["infohash"]), None)

    observed_row = until(
        observed, "IRC announce did not reach the native client within ten seconds", 10
    )
    elapsed = time.monotonic() - started
    assert elapsed <= 10
    follow = until(
        lambda: next(
            (
                f
                for f in owner.get("/api/follows")["follows"]
                if f["id"] == target and f.get("sent")
            ),
            None,
        ),
        "Follow missed its native receipt",
    )
    sent = follow["sent"]
    assert sent["auto"] and sent["hash"] == row["infohash"] and sent["indexer"] == source
    return {"elapsed_seconds": elapsed, "native": observed_row, "follow_sent_at": sent["at"]}


def test_irc_grabs_reconnects_and_paces_bursts(scenario):
    case, proof, rows, irc, owner, app, sample = scenario
    first, second, pace = rows
    ids = configure(owner, sample)
    host = sandbox.ip(INSTANCES["transmission"])
    endpoint = f"/api/indexers/{ids[SOURCE]}/irc"

    def status():
        return owner.get(endpoint)["status"]

    owner.post(
        endpoint,
        {
            "enabled": True,
            "server": irc.host,
            "port": irc.port,
            "tls": False,
            "nick": RELEASE_BOT,
            "channel": irc.channel,
            "announcers": [irc.nick],
        },
    )
    until(lambda: status()["state"] == "joined", "Application did not join the announce channel")
    irc.wait_member(RELEASE_BOT)
    follows = {}
    for row in (first, second):
        follow = owner.post("/api/follows", {"tmdb": row["tmdb"], "auto": True, "delay": 0})
        # The regular all-source search sees nothing; both schedules now point hours ahead.
        follow = owner.post("/api/follows/" + follow["id"] + "/search")
        assert follow["state"] == "waiting" and follow["next_search"] > time.time() + 300
        follows[row["infohash"]] = follow["id"]

    def added():
        stats = sandbox.rpc(host, "session-stats")["arguments"]
        return {
            "registered": stats["torrentCount"],
            "session_files_added": stats["current-stats"]["filesAdded"],
            "cumulative_files_added": stats["cumulative-stats"]["filesAdded"],
        }

    (mapping,) = native_rows(host)
    assert mapping["name"] == Path(sample).name and mapping["status"] == 0
    starting_counts = added()
    record(proof, "01-joined", status())
    publish(case, SOURCE, [first])
    baseline = len(requests(case))
    receipt1 = grab(irc, first, owner, follows[first["infohash"]], ids[SOURCE], host)
    initial = requests(case)[baseline:]
    assert [(r["source"], r["operation"]) for r in initial if r["operation"] == "movie"] == [
        (SOURCE, "movie")
    ]
    record(proof, "02-first-grab", {"receipt": receipt1, "indexer": initial, "listener": status()})

    original_counts = added()
    record(
        proof, "02-add-counts", {"baseline": starting_counts, "initial_release": original_counts}
    )
    assert original_counts["registered"] - starting_counts["registered"] == 1
    original_downloads = [r for r in initial if r["operation"] == "download"]
    assert len(original_downloads) == 1 and first["infohash"] in original_downloads[0]["path"]
    irc.disconnect()
    irc.connect()
    irc.wait_member(RELEASE_BOT)
    irc.send(line(first))
    until(lambda: status()["announces"] >= 2, "The reconnected bot was not heard")
    before = status()
    generation = irc.generation
    with ThreadPoolExecutor(max_workers=1) as pool:
        restarted = pool.submit(irc.restart)
        loss = until(
            lambda: s if (s := status())["state"] == "disconnected" else None,
            "Listener never reported the lost IRC socket",
            30,
        )
        restarted.result(timeout=40)
    assert (
        irc.generation == generation + 1
        and loss["reconnects"] > before["reconnects"]
        and loss["retry_in"] >= 5
    )
    joined = until(
        lambda: s if (s := status())["state"] == "joined" else None,
        "Application did not rejoin after server restart",
        50,
    )
    irc.wait_member(RELEASE_BOT)
    irc.send(line(first))
    until(
        lambda: status()["announces"] >= before["announces"] + 1,
        "Duplicate replay was not received",
    )
    assert added()["registered"] == original_counts["registered"]
    assert [
        r for r in requests(case)[baseline:] if r["operation"] == "download"
    ] == original_downloads
    (unchanged,) = [r for r in native_rows(host) if r["hashString"] != mapping["hashString"]]
    assert (unchanged["id"], unchanged["addedDate"]) == (
        receipt1["native"]["id"],
        receipt1["native"]["addedDate"],
    )
    publish(case, SOURCE, [first, second])
    receipt2 = grab(irc, second, owner, follows[second["infohash"]], ids[SOURCE], host)
    record(
        proof,
        "03-reconnected",
        {"loss": loss, "joined": joined, "generation": irc.generation, "second_grab": receipt2},
    )
    publish(case, SOURCE, rows)

    spec = {**definition(ids[SOURCE], "The General " + PACE_QUERY), "interval_minutes": 1440}
    assert [r["infohash"] for r in owner.post("/api/feeds/preview", spec)["rows"]] == [
        pace["infohash"]
    ]
    feed = owner.post("/api/feeds", {"subscription": spec})
    owner.post("/api/feeds/" + feed["id"] + "/refresh")
    before = status()
    offset = len(requests(case))

    def paced():
        return [
            r for r in requests(case)[offset:] if r["source"] == SOURCE and PACE_QUERY in r["path"]
        ]

    submit = irc.burst([line(pace)] * BURST)
    assert len(submit) == BURST and submit[-1] - submit[0] < 2
    until(lambda: bool(paced()), "Flood never reached the source")
    preview = owner.post("/api/feeds/preview", definition(ids["harbour"], "independentirc"))
    assert not preview["rows"]
    until(lambda: len(paced()) >= BURST, "Did not observe all distinct paced source reads", 45)
    until(
        lambda: status()["matched"] >= before["matched"] + BURST,
        "Listener failed to process the entire flood",
    )
    reads = paced()
    assert len(reads) == BURST and all(
        r["operation"] == "search" and r["status"] == 200 for r in reads
    )
    gaps = [(b["elapsed_ns"] - a["elapsed_ns"]) / 1e9 for a, b in pairwise(reads)]
    assert all(seconds >= 2 for seconds in gaps), gaps
    (other,) = [
        r
        for r in requests(case)[offset:]
        if r["source"] == "harbour" and "independentirc" in r["path"]
    ]
    assert reads[0]["elapsed_ns"] < other["elapsed_ns"] < reads[-1]["elapsed_ns"]
    assert status()["announces"] == before["announces"] + BURST
    record(
        proof,
        "04-burst",
        {
            "sent_monotonic": submit,
            "source_requests": reads,
            "intervals_seconds": gaps,
            "independent_lookup": other,
            "listener": status(),
        },
    )

    def channel(page):
        panel = page.frame_locator("#settings-frame")
        settings_tab(panel, "Indexeurs").click()
        card = panel.locator(".indexer-card").filter(has_text=SOURCE.title())
        card.get_by_text("IRC · Dans le canal", exact=True).wait_for()
        card.locator(".indexer-irc").filter(has_text=pace["name"]).wait_for()

    release_screen(
        app, ENV["TL_REL_PASSWORD"], proof / "04-announces-and-channel.png", "setup", channel
    )
    until(
        lambda: complete_hashes(host) == {first["infohash"], second["infohash"]},
        "Both native payloads did not seed",
        240,
    )
    copies = {}
    for row, receipt in ((first, receipt1), (second, receipt2)):
        native = next(r for r in native_rows(host) if r["hashString"] == row["infohash"])
        assert (
            native["id"] == receipt["native"]["id"]
            and native["addedDate"] == receipt["native"]["addedDate"]
        )
        assert native["percentDone"] == 1 and native["downloadedEver"] >= row["size"]
        file = Path(row["name"]) / row["files"][0]
        downloaded = case / "data/complete" / file
        original = case / "seeder/complete" / file
        assert not downloaded.samefile(original) and digest(downloaded) == digest(original)
        (descriptor,) = [
            r
            for r in requests(case)
            if r["operation"] == "download" and row["infohash"] in r["path"]
        ]
        follow = next(
            f for f in owner.get("/api/follows")["follows"] if f["id"] == follows[row["infohash"]]
        )
        assert follow["sent"]["at"] == receipt["follow_sent_at"] and descriptor["status"] == 200
        copies[row["infohash"]] = {
            "native": native,
            "sha256": digest(downloaded),
            "descriptor": descriptor,
        }
    assert {r["hashString"] for r in native_rows(host)} == {
        first["infohash"],
        second["infohash"],
        mapping["hashString"],
    }

    final_counts = added()
    assert final_counts["registered"] - starting_counts["registered"] == 2
    record(
        proof,
        "05-native-payloads",
        {
            "payloads": copies,
            "session_before": starting_counts,
            "after_initial_and_replay": original_counts,
            "session_after": final_counts,
        },
    )

    def followed(page):
        frame = page.frame_locator("#feeds-frame")
        frame.get_by_role("tab", name="Suivis", exact=True).click()
        for title in ("Nosferatu", "Metropolis"):
            frame.locator("#follows-body tbody tr").filter(has_text=title).wait_for()

    release_screen(app, ENV["TL_REL_PASSWORD"], proof / "05-followed-films.png", "feeds", followed)
