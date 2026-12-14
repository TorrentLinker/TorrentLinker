"""L3: Sonarr relinquishes two series sharing one Transmission download folder."""

from __future__ import annotations

import base64
import json
import shutil
import sqlite3
import time
from pathlib import Path

import httpx
import pytest

from tests.release_episode_files import episode_links
from tests.release_evidence import release_screen
from tests.test_release_live import ENV, LIVE, Owner, digest, listing, sandbox, torrents, until
from tests.test_release_sandbox import load

pytestmark = pytest.mark.skipif(not LIVE, reason="requires the isolated release sandbox")
INSTANCES = {role: f"l3-{role}" for role in ("seeder", "transmission", "indexer", "sonarr", "tl")}
MAIN = "90001"
KIDS = "90003"
BOARD = "/api/files/organisation"
SERIES = "/api/follows/series"


def publish(case, rows):
    path = case / "indexer/releases.json"
    incoming = path.with_suffix(".new")
    incoming.write_text(json.dumps(rows))
    incoming.replace(path)


def add_release(case, host, release):
    metainfo = (case / "indexer/torrents" / (release["infohash"] + ".torrent")).read_bytes()
    response = sandbox.rpc(
        host,
        "torrent-add",
        metainfo=base64.b64encode(metainfo).decode(),
        **{"download-dir": "/downloads/complete", "paused": False},
    )
    assert response["result"] == "success", response


def complete_hashes(host):
    return {
        t["hashString"]
        for t in torrents(host, "status", "percentDone")
        if t["status"] == 6 and t["percentDone"] == 1
    }


@pytest.fixture
def scenario(tmp_path):
    base = Path(ENV["TL_REL_DATA"]).resolve()
    network = json.loads(sandbox.run("docker", "network", "inspect", sandbox.NETWORK))[0]
    assert network["Internal"] and network["Labels"]["tl.throwaway"] == "release-beta52"
    case = base / "scenarios" / tmp_path.parent.name
    case.mkdir(parents=True, exist_ok=False)
    sandbox.prepare(case)
    shutil.copyfile(base / "pki/bundle.pem", case / "pki/bundle.pem")
    releases = load("release_series_media").build(case)
    publish(case, [])
    created = []
    try:
        for role, name in INSTANCES.items():
            created.append(sandbox.run(*sandbox.command(role, case, instance=name)))
        sandbox.wait(list(INSTANCES), instances=INSTANCES)
        seed = sandbox.ip(INSTANCES["seeder"])
        for release in releases.values():
            add_release(case, seed, release)
        hashes = {r["infohash"] for r in releases.values()}
        until(lambda: complete_hashes(seed) == hashes, "the seeder did not load each real release")
        # Announce the airing episode and the pack before their seeder comes online.
        pending = [releases[key]["infohash"] for key in ("new_episode", "pack")]
        assert sandbox.rpc(seed, "torrent-stop", ids=pending)["result"] == "success"
        sonarr = load("release_sonarr")
        sonarr.seed_sonarr(case, role=INSTANCES["sonarr"], downloader=INSTANCES["transmission"])
        yield case, releases
    finally:
        for container in reversed(created):
            sandbox.run("docker", "rm", "-f", container)


def configure(owner):
    owner.post(
        "/api/setup/client", {"client": "transmission", "host": "http://tlrel-l3-transmission:9091"}
    )
    owner.post(
        "/api/setup/folder",
        {"purpose": "download", "local": "/data/complete", "client_path": "/downloads/complete"},
    )
    for root in ("TV", "Kids TV"):
        owner.post(
            "/api/setup/folder",
            {"purpose": "library", "local": f"/data/{root}", "kind": "series", "depth": None},
        )
    current = owner.get("/api/settings")
    client = current["connections"]["client"]
    owner.post(
        "/api/settings/connections",
        {
            "value": {
                "client": {k: client[k] for k in ("client", "name", "host", "username")},
                "indexer": {
                    "url": "http://tlrel-l3-indexer:9117/api",
                    "api_key": sandbox.INDEXER_KEY,
                },
                "proxy": {"address": "", "username": "", "torrent_client": False},
                "tmdb_api_key": "sandbox-tmdb-key",
            }
        },
    )
    owner.post(
        "/api/settings/release_score", {"value": {**current["release_score"], "threshold": 0}}
    )
    for feature in ("files", "organisation", "ranger"):
        owner.post(f"/api/settings/features/{feature}", {"enabled": True})
    for root in ("TV", "Kids TV"):
        owner.post(BOARD + "/role", {"path": f"/data/{root}", "role": "lib", "kind": "series"})
    owner.post(BOARD + "/role", {"path": "/data/complete", "role": "prov"})
    feed = {
        "name": "L3 series releases",
        "categories": [5000],
        "mode": "review_only",
        "include_current": True,
    }
    owner.post("/api/feeds/preview", feed)
    return owner.post("/api/feeds", {"subscription": feed})["id"]


def metainfo_reads(case, infohash):
    log = case / "indexer/http.jsonl"
    return sum(
        1
        for line in log.read_text().splitlines()
        if (r := json.loads(line))["status"] == 200
        and (
            r["path"].split("?")[0] == f"/dl/{infohash}.torrent"
            or ("t=get" in r["path"] and f"id={infohash}" in r["path"])
        )
    )


def meet_ratio(case, release):
    seed = sandbox.ip(INSTANCES["seeder"])
    infohash = release["infohash"]
    sandbox.rpc(seed, "torrent-stop", ids=[infohash])
    try:
        role = f"l3-ratio-{infohash[:12]}"
        peer = case / role
        sandbox.prepare(peer)
        container = sandbox.run(*sandbox.command("transmission", peer, instance=role))
        try:
            sandbox.wait(["transmission"], instances={"transmission": role})
            host = sandbox.ip(role)
            add_release(case, host, release)
            sandbox.rpc(sandbox.ip(INSTANCES["transmission"]), "torrent-reannounce", ids=[infohash])
            until(
                lambda: infohash in complete_hashes(host),
                "ratio peer did not acquire the episode",
                300,
            )
            for name in release["files"]:
                assert digest(peer / "data/complete" / release["name"] / name) == digest(
                    case / "seeder/complete" / release["name"] / name
                )
        finally:
            sandbox.run("docker", "rm", "-f", container)
    finally:
        sandbox.rpc(seed, "torrent-start", ids=[infohash])


def test_sonarr_series_follows_and_season_upgrade(scenario):
    case, releases = scenario
    proof = Path(ENV["TL_REL_EVIDENCE"]) / "sonarr" / case.name
    proof.mkdir(parents=True)
    data = case / "data"
    main, kids = data / "TV", data / "Kids TV"
    roots = (main, kids)
    host = sandbox.ip(INSTANCES["transmission"])
    url = f"http://{sandbox.ip(INSTANCES['tl'])}:8787"
    owner = Owner(url)
    api = load("arr_sandbox")
    native = httpx.Client(
        base_url=f"http://{sandbox.ip(INSTANCES['sonarr'])}:8989/api/v3/",
        headers={"X-Api-Key": api.api_key(case, "sonarr")},
        trust_env=False,
    )

    def follows():
        return {r["tmdb"]: r for r in owner.get(SERIES)["follows"]}

    def captures(step, *, screen="feeds", **extra):
        folder = proof / step
        folder.mkdir(exist_ok=True)
        state = {
            "follows": follows(),
            "client": torrents(host, "percentDone", "status", "uploadRatio", "downloadDir"),
            "files": listing(data),
            "owner_http": owner.calls,
            "threshold": owner.get("/api/settings")["release_score"]["threshold"],
            "replacements": owner.get("/api/media/replacements"),
            "trash": owner.get("/api/files/trash"),
            "auto": owner.get(BOARD + "/auto-results"),
            **extra,
        }
        (folder / "state.json").write_text(json.dumps(state, indent=2))
        shutil.copyfile(case / "indexer/http.jsonl", folder / "indexer-http.jsonl")
        if screen == "feeds":

            def ready(page):
                rss = page.frame_locator("#feeds-frame")
                rss.get_by_role("tab", name="Suivis", exact=True).click()
                for title in ("The Lighthouse Keepers", "Harbour Lights"):
                    row = rss.locator("#follows-body tbody tr").filter(has_text=title)
                    row.wait_for()
                    if step == "01-import":
                        row.get_by_text("Démarre quand Sonarr s’arrête", exact=True).wait_for()
        elif screen == "torrents":

            def ready(page):
                frame = page.frame_locator("#torrents-frame")
                rows = frame.locator("tbody tr")
                rows.filter(has_text=releases["pack"]["name"]).wait_for()
                if step == "05-pack-sharing":
                    for key in ("old", "new_episode"):
                        rows.filter(has_text=releases[key]["name"]).locator(
                            ".ending-badge"
                        ).wait_for()
                elif step == "06-first-episode-retired":
                    rows.filter(has_text=releases["old"]["name"]).wait_for(state="hidden")
                    rows.filter(has_text=releases["new_episode"]["name"]).locator(
                        ".ending-badge"
                    ).wait_for()
        else:
            return
        release_screen(url, ENV["TL_REL_PASSWORD"], folder / f"{screen}.png", screen, ready)

    try:
        feed = configure(owner)
        owner.post(
            "/api/arr/sonarr/connect",
            {"url": "http://tlrel-l3-sonarr:8989", "api_key": api.api_key(case, "sonarr")},
        )
        assert owner.post("/api/arr/sonarr/import")["status"] == "waiting"
        imported = follows()
        assert set(imported) == {MAIN, KIDS}
        assert (
            imported[MAIN]["library"] == "/data/TV" and imported[KIDS]["library"] == "/data/Kids TV"
        )
        assert all(
            r["held_until_takeover"] and r["seasons"] == [1] and not r["specials"]
            for r in imported.values()
        )
        assert [c["enable"] for c in native.get("downloadclient").raise_for_status().json()] == [
            True
        ]
        assert not torrents(host)
        captures("01-import")
        assert (
            owner.post("/api/arr/sonarr/import", {"confirm_disable_clients": True})["takeover"][
                "how"
            ]
            == "confirmed"
        )
        assert [c["enable"] for c in native.get("downloadclient").raise_for_status().json()] == [
            False
        ]
        imported = follows()
        assert all(
            r["auto"] and r["episodes"] and r["keep_library"] and not r["held_until_takeover"]
            for r in imported.values()
        ), imported
        route = f"{SERIES}/{imported[MAIN]['id']}"
        owner.call("PATCH", route, json={"upgrade": False}).raise_for_status()
        assert owner.get(BOARD)["link_into_library"]
        captures("02-takeover")

        def stage(keys):
            publish(case, [releases[k] for k in keys])
            fresh = owner.post(f"/api/feeds/{feed}/refresh")
            assert fresh["status"] == "refreshed", fresh
            assert {r["infohash"] for r in fresh["rows"]} == {releases[k]["infohash"] for k in keys}

        def seed_pending(keys):
            pending = {releases[k]["infohash"] for k in keys}
            database = case / "tl/config/auto-tidy.sqlite"

            def seen():
                with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True) as db:
                    return pending <= {
                        h
                        for (h,) in db.execute("SELECT hash FROM seen WHERE client=?", ("default",))
                    }

            until(seen, "Auto did not observe the pending episodes on its normal poll", 180)
            src = sandbox.ip(INSTANCES["seeder"])
            assert sandbox.rpc(src, "torrent-start", ids=sorted(pending))["result"] == "success"
            for peer in (src, host):
                sandbox.rpc(peer, "torrent-reannounce", ids=sorted(pending))

        def linked(keys):
            expected = {key: kids if key == "kids" else main for key in keys}
            return episode_links(data, releases, expected, roots)

        def seeded(keys):
            return {releases[k]["infohash"] for k in keys} <= complete_hashes(host)

        initial = ("old", "special", "kids")
        # Miss both initial completion events deliberately. Re-enabling Auto must let
        # backlog reconciliation recover fast or previously downloaded episodes.
        owner.post(BOARD + "/auto", {"path": "/data/complete", "on": False})
        stage(initial)
        until(
            lambda: seeded(("old", "kids")),
            "initial shared-folder episode downloads did not finish",
            240,
        )
        assert not linked(("old", "kids"))
        owner.post(BOARD + "/auto", {"path": "/data/complete", "on": True})
        owner.post(BOARD + "/scan")
        until(
            lambda: linked(("old", "kids")),
            "initial series did not reach their separate imported libraries",
            200,
        )
        assert not metainfo_reads(case, releases["special"]["infohash"])
        with sqlite3.connect(
            (case / "tl/config/ranger.sqlite").as_uri() + "?mode=ro", uri=True
        ) as db:
            routed = list(
                db.execute(
                    "SELECT j.actor, i.top, i.keep, i.state FROM items i JOIN jobs j ON i.job=j.id"
                )
            )
        assert all(
            any(
                actor == "Rangement automatique (rattrapage)"
                and Path(top).name == releases[key]["name"]
                and state == "done"
                for actor, top, keep, state in routed
            )
            for key in ("old", "kids")
        ), routed
        captures("03-imported-roots", ranger_jobs=routed)
        series_rows = (*initial, "new_episode")
        stage(series_rows)
        seed_pending(("new_episode",))
        episodes = ("old", "new_episode", "kids")
        until(lambda: seeded(episodes), "the airing episode was never obtained", 240)
        old_links = until(
            lambda: linked(episodes), "airing episode did not hardlink to the main library", 200
        )
        new_hash = releases["new_episode"]["infohash"]
        before = metainfo_reads(case, new_hash)
        assert before == 1, "the airing episode was fetched more or less than once"
        # Run real feed reads and follow evaluations after the automatic grab.
        for _ in range(2):
            stage(series_rows)
            owner.post(route + "/search")
        assert metainfo_reads(case, new_hash) == before
        assert [t["hashString"] for t in torrents(host)].count(new_hash) == 1
        assert [r["hash"] for r in follows()[MAIN]["sent"]].count(new_hash) == 1
        assert not metainfo_reads(case, releases["special"]["infohash"])
        captures("04-episode-once", metainfo_gets=before)
        assert owner.job(owner.post("/api/media/scan")["id"])["status"] == "completed"
        held = next(s for s in follows()[MAIN]["season_states"] if s["season"] == 1)
        assert {1, 2} <= set(held["held_episodes"]), held
        stage((*series_rows, "pack"))
        # Follows keeps a 20-second snapshot of RSS releases shared across its tick.
        time.sleep(21)
        owner.call("PATCH", route, json={"upgrade": True, "upgrade_to": "1080p"}).raise_for_status()
        pack_hash = releases["pack"]["infohash"]

        def runs():
            return [
                r
                for r in owner.get("/api/media/replacements")["replacements"]
                if r["new_hash"] == pack_hash
            ]

        until(runs, "the season pack was never selected to upgrade the old episodes", 180)
        old_hashes = {releases[k]["infohash"] for k in ("old", "new_episode")}
        assert {r["old_hash"] for r in runs()} == old_hashes, runs()
        assert all(r["wait"] and r["actor"] == "follow" for r in runs())
        seed_pending(("pack",))

        def tick():
            owner.post("/api/media/replacements/tick?client_id=default")
            return runs()

        until(
            lambda: seeded(("pack",)) and all(r["state"] == "seeding-out" for r in tick()),
            "old singles did not keep seeding after the season pack completed",
            240,
        )
        assert seeded(episodes) and all(f.exists() for files in old_links.values() for f in files)
        assert not any(
            t["hashString"] in old_hashes and t["uploadRatio"] >= 1
            for t in torrents(host, "uploadRatio")
        )
        assert not any(d["items"] for d in owner.get("/api/files/trash")["disks"])
        pack_links = until(
            lambda: linked(("pack", "kids")),
            "complete pack is absent from the correct library while the old singles seed",
            200,
        )
        assert len(pack_links["pack"]) == 3
        captures("05-pack-sharing", screen="torrents")

        def is_retired(key):
            return any(
                r["old_hash"] == releases[key]["infohash"] and r["state"] == "done" for r in tick()
            )

        meet_ratio(case, releases["old"])
        until(
            lambda: is_retired("old"),
            "the first episode did not retire after fulfilling its ratio",
            180,
        )
        assert not any(f.exists() for f in old_links["old"])
        assert releases["old"]["infohash"] not in {t["hashString"] for t in torrents(host)}
        assert any(r["old_hash"] == new_hash and r["state"] == "seeding-out" for r in runs())
        assert seeded(("new_episode", "pack", "kids"))
        assert linked(("new_episode",))["new_episode"] == old_links["new_episode"]
        assert linked(("pack", "kids")) == pack_links
        captures("06-first-episode-retired", screen="torrents")
        meet_ratio(case, releases["new_episode"])
        until(
            lambda: is_retired("new_episode"),
            "the second episode did not retire after fulfilling its own ratio",
            180,
        )
        assert {r["hashString"] for r in torrents(host)} == {
            pack_hash,
            releases["kids"]["infohash"],
        }
        for key in ("old", "new_episode"):
            assert all(not f.exists() for f in old_links[key])
            assert not (
                data / "complete" / releases[key]["name"] / releases[key]["files"][0]
            ).exists()
        assert linked(("pack", "kids")) == pack_links
        assert all(
            len(list(root.rglob("*.mkv"))) == count for root, count in ((kids, 1), (main, 3))
        )
        final = owner.get("/api/files/trash")
        items = [i for d in final["disks"] for i in d["items"]]
        for key in ("old", "new_episode"):
            r = releases[key]
            movie = next(f for f in r["files"] if f.endswith(".mkv"))
            source = case / "seeder/complete" / r["name"] / movie
            original = data / "complete" / r["name"] / movie
            for path in [original, *old_links[key]]:
                expected = str(Path("/data") / path.relative_to(data))
                retired = [item for item in items if item["from"] == expected]
                assert len(retired) == 1 and retired[0]["by"] == "follow", (expected, retired)
                payload = data / ".corbeille" / retired[0]["id"] / retired[0]["name"]
                assert digest(payload) == digest(source)
        captures("07-retired", screen="torrents")
    except Exception:
        try:
            captures("failure", screen="")
        except Exception as diagnostic:
            (proof / "diagnostic-error.txt").write_text(str(diagnostic))
        raise
    finally:
        native.close()
        owner.http.close()
