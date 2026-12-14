"""L2, migration of a real Radarr. Run only with the seeded release sandbox.

The candidate, Radarr, Transmission and Torznab each get a fresh configuration
and share only the internal release network. A private seeder supplies videos
with a measurable runtime. The first search and the upgrade use threshold 0
because the files are small. Evidence records the threshold at each milestone.
"""

from __future__ import annotations

import base64
import json
import shutil
import sqlite3
import time
from pathlib import Path

import httpx
import pytest

from tests.release_evidence import release_screen
from tests.test_release_live import ENV, FILM, LIVE, Owner, digest, listing, sandbox, torrents
from tests.test_release_sandbox import load
from torrentlinker.media import identity

radarr = load("release_radarr")
pytestmark = pytest.mark.skipif(not LIVE, reason="requires the seeded release sandbox")
INSTANCES = {
    "transmission": "l2-transmission",
    "seeder": "l2-seeder",
    "radarr": "l2-radarr",
    "indexer": "l2-indexer",
    "tl": "radarr-candidate",
}


def until(read, message: str, seconds: int = 90):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if result := read():
            return result
        time.sleep(1)
    raise AssertionError(message)


@pytest.fixture
def scenario(tmp_path):
    base = Path(ENV["TL_REL_DATA"])
    check = json.loads(sandbox.run("docker", "network", "inspect", sandbox.NETWORK))[0]
    assert check["Internal"] and check["Labels"]["tl.throwaway"] == "release-beta52"
    # Fresh files also give each run unique infohashes on the shared tracker.
    sandbox.prepare(tmp_path)
    shutil.copyfile(base / "pki/bundle.pem", tmp_path / "pki/bundle.pem")
    index = tmp_path / "indexer"
    (index / "torrents").mkdir()
    rows = []
    for quality, hue in (("720p.BluRay.x264", 1), ("MULTi.1080p.BluRay.x264", 2)):
        name = f"Nosferatu.1922.{quality}-L2"
        folder = tmp_path / "seeder/complete" / name
        file = sandbox.release_media.video(folder / (name + ".mkv"), hue=hue, seconds=65)
        # A harmless per-run sidecar distinguishes otherwise deterministic generated videos.
        (folder / "fixture.nfo").write_text(tmp_path.parent.name)
        torrent, infohash = sandbox.release_media.make_torrent(folder)
        (index / "torrents" / (infohash + ".torrent")).write_bytes(torrent)
        rows.append(
            {
                "name": name,
                "tmdb": FILM["tmdb"],
                "category": 2040,
                "seeders": 1,
                "size": sum(p.stat().st_size for p in folder.iterdir()),
                "infohash": infohash,
                "files": [file.name, "fixture.nfo"],
            }
        )
    old, better = rows
    (index / "releases.json").write_text(json.dumps([old]))
    created = []
    try:
        for role, instance in INSTANCES.items():
            created.append(sandbox.run(*sandbox.command(role, tmp_path, instance=instance)))
        sandbox.wait(list(INSTANCES), instances=INSTANCES)
        host = sandbox.ip(INSTANCES["seeder"])
        for row in rows:
            metainfo = (index / "torrents" / (row["infohash"] + ".torrent")).read_bytes()
            assert (
                sandbox.rpc(
                    host,
                    "torrent-add",
                    metainfo=base64.b64encode(metainfo).decode(),
                    **{"download-dir": "/downloads/complete", "paused": False},
                )["result"]
                == "success"
            )
        until(
            lambda: len([t for t in torrents(host, "status") if t["status"] == 6]) == 2,
            "seeder did not verify both generated films",
        )

        radarr.seed_radarr(tmp_path, role=INSTANCES["radarr"], downloader=INSTANCES["transmission"])
        yield tmp_path, old, better
    finally:
        for identifier in reversed(created):
            # Docker returned these IDs for the labeled containers created above.
            sandbox.run("docker", "rm", "-f", identifier)


def test_radarr_import_takeover_download_hardlink_and_upgrade(scenario):
    case, old, better = scenario
    proof = Path(ENV["TL_REL_EVIDENCE"]) / "radarr" / case.parent.name
    proof.mkdir(parents=True, exist_ok=True)
    data = case / "data"
    source = case / "seeder/complete" / old["name"] / old["files"][0]
    downloaded = data / "complete" / old["name"] / old["files"][0]
    app = f"http://{sandbox.ip(INSTANCES['tl'])}:8787"
    host = sandbox.ip(INSTANCES["transmission"])
    owner = Owner(app)
    local_radarr = f"http://{sandbox.ip(INSTANCES['radarr'])}:7878/api/v3/"
    radarr_key = radarr.arr_sandbox.api_key(case, "radarr")
    release_settings = owner.get("/api/settings")["release_score"]
    threshold = 0

    def capture(step, label, **state):
        rows = torrents(host, "percentDone", "status", "uploadRatio", "downloadDir")
        folder = proof / step
        folder.mkdir(exist_ok=True)
        (folder / "state.json").write_text(
            json.dumps(
                {
                    **state,
                    "client": rows,
                    "files": listing(data),
                    "owner_http": owner.calls,
                    "threshold": owner.get("/api/settings")["release_score"]["threshold"],
                },
                indent=2,
            )
        )
        reqs = case / "indexer/http.jsonl"
        if reqs.is_file():
            shutil.copyfile(reqs, folder / "indexer-http.jsonl")

        show_library = step in {"03-linked", "07-finished"}
        show_torrents = step in {"05-sharing", "06-upgraded-library"}

        def ready(page):
            if show_library:
                library = page.frame_locator("#reseed-frame")
                row = library.locator(f".torrent[data-item={json.dumps(label)}]")
                row.get_by_text("En partage · lien physique", exact=True).wait_for()
            elif show_torrents:
                client = page.frame_locator("#torrents-frame")
                row = client.locator("tbody tr").filter(has_text=label)
                row.wait_for()
                if step == "05-sharing":
                    row.locator(".ending-badge").wait_for()
            else:
                rss = page.frame_locator("#feeds-frame")
                rss.get_by_role("tab", name="Suivis", exact=True).click()
                film = rss.locator("#follows-body tbody tr").filter(has_text=FILM["title"])
                film.wait_for()
                if label:
                    film.get_by_text(label, exact=True).wait_for()

        view = "library" if show_library else "torrents" if show_torrents else "feeds"
        release_screen(app, ENV["TL_REL_PASSWORD"], folder / f"{view}.png", view, ready)

    try:
        owner.post(
            "/api/setup/client",
            {"client": "transmission", "host": "http://tlrel-l2-transmission:9091"},
        )
        owner.post(
            "/api/setup/folder",
            {
                "local": "/data/complete",
                "client_path": "/downloads/complete",
                "purpose": "download",
            },
        )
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
        current = owner.get("/api/settings")["connections"]
        owner.post(
            "/api/settings/connections",
            {
                "value": {
                    "client": {
                        k: current["client"][k] for k in ("client", "name", "host", "username")
                    },
                    "indexer": {
                        "url": "http://tlrel-l2-indexer:9117/api",
                        "api_key": sandbox.INDEXER_KEY,
                    },
                    "proxy": {"address": "", "username": "", "torrent_client": False},
                    "tmdb_api_key": "sandbox-tmdb-key",
                }
            },
        )
        owner.post(
            "/api/settings/release_score", {"value": {**release_settings, "threshold": threshold}}
        )
        for feature in ("files", "organisation", "ranger"):
            owner.post(f"/api/settings/features/{feature}", {"enabled": True})
        prefix = "/api/files/organisation"
        owner.post(prefix + "/role", {"path": "/data/Movies", "role": "lib", "kind": "films"})
        owner.post(prefix + "/role", {"path": "/data/complete", "role": "prov"})
        owner.post(prefix + "/link", {"path": "/data/complete", "to": "/data/Movies"})
        owner.post(
            "/api/arr/radarr/connect", {"url": "http://tlrel-l2-radarr:7878", "api_key": radarr_key}
        )
        result = owner.post("/api/arr/radarr/import")
        assert result["status"] == "waiting", result

        def film():
            return next(
                f for f in owner.get("/api/follows")["follows"] if f["tmdb"] == FILM["tmdb"]
            )

        f = film()
        route = f"/api/follows/{f['id']}"
        assert f["held_until_takeover"] and f["held_source"] == "radarr"
        assert owner.call("POST", route + "/search", json={}).is_client_error
        assert not torrents(host)
        with httpx.Client(
            base_url=local_radarr, headers={"X-Api-Key": radarr_key}, trust_env=False
        ) as api:
            clients = api.get("downloadclient").raise_for_status().json()
            assert [c["enable"] for c in clients] == [True]
            capture(
                "01-held", "Démarre quand Radarr s’arrête", follow=f, radarr_client_enabled=True
            )
            result = owner.post("/api/arr/radarr/import", {"confirm_disable_clients": True})
            assert result["takeover"]["how"] == "confirmed", result
            assert [c["enable"] for c in api.get("downloadclient").raise_for_status().json()] == [
                False
            ]
        assert not film()["held_until_takeover"] and film()["auto"]
        # Enable upgrades only after the new release appears, so the first upgrade check sees it.
        owner.call("PATCH", route, json={"upgrade": False}).raise_for_status()

        def automatically_sent():
            current = film()
            return current if current["sent"] else None

        found = until(automatically_sent, "the released follow did not find and send the movie")
        assert found["sent"] and found["sent"]["hash"] == old["infohash"], found
        assert found["sent"]["auto"] and found["sent"]["verified"]
        capture("02-takeover", "Envoyé", follow=found, radarr_client_enabled=False)

        def seeding():
            return next(
                (
                    t
                    for t in torrents(host, "percentDone", "status")
                    if t["hashString"] == old["infohash"]
                    and t["percentDone"] == 1
                    and t["status"] == 6
                ),
                None,
            )

        until(seeding, "the local Transmission never finished seeding the original film", 240)
        assert not downloaded.samefile(source) and digest(downloaded) == digest(source)
        assert owner.get(prefix)["link_into_library"]

        def linked():
            return next(
                (p for p in (data / "Movies").rglob("*.mkv") if downloaded.samefile(p)), None
            )

        if not linked():
            owner.post(prefix + "/scan")
            until(
                lambda: any(
                    p["path"] == "/data/complete" and p["films"]
                    for p in owner.get(prefix)["provenances"]
                ),
                "no recognised film to organise",
            )
            owner.post(prefix + "/ranger", {"paths": ["/data/complete"]})
        target = until(linked, "the organised film never shared its inode with the torrent")
        scan = owner.post("/api/jobs", {"kind": "scan"})
        assert owner.job(scan["id"])["status"] == "completed"
        library = owner.get("/api/library", params={"q": FILM["title"]})["rows"]
        assert any(
            r["state"] == "seeded" and r["path"].startswith("/data/Movies/") for r in library
        ), library
        assert seeding()
        capture(
            "03-linked",
            "/data/" + str(target.relative_to(data)),
            library=library,
            target=str(target.relative_to(data)),
        )
        path = case / "indexer/releases.json"
        incoming = path.with_suffix(".new")
        incoming.write_text(json.dumps([old, better]))
        incoming.replace(path)
        catalogue = owner.job(
            owner.post("/api/jobs", {"kind": "catalogue", "catalogue_root": 1})["id"]
        )
        assert catalogue["status"] == "completed", catalogue
        # The job can complete successfully with no categories configured on a fresh install.
        # Read the actual stored rows before allowing the follow to rank its next release.
        database = case / "tl/config/catalogue.sqlite"
        with sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True) as db:
            indexed = dict(
                db.execute("SELECT infohash, title FROM catalogue WHERE category = 2040")
            )
        assert indexed == {r["infohash"]: r["name"] for r in (old, better)}, indexed
        # Re-read library metadata through the application just as the Owner can.
        assert owner.job(owner.post("/api/media/scan")["id"])["status"] == "completed"
        owner.call("PATCH", route, json={"upgrade": True, "upgrade_to": "1080p"}).raise_for_status()

        def replacement():
            return next(
                (
                    r
                    for r in owner.get("/api/media/replacements")["replacements"]
                    if r["new_hash"] == better["infohash"]
                ),
                None,
            )

        try:
            run = until(
                replacement,
                "the follow never started an automatic upgrade from the local indexer",
                150,
            )
        finally:
            capture(
                "04-upgrade",
                "",
                follow=film(),
                replacements=owner.get("/api/media/replacements"),
            )
        assert run["old_hash"] == old["infohash"] and run["actor"] == "follow" and run["wait"]

        def replaced():
            owner.post(f"/api/media/replacements/tick?client_id={run['client']}")
            return replacement()

        until(
            lambda: replaced()["state"] == "seeding-out",
            "upgrade did not finish and wait for the old share",
            240,
        )
        better_source = case / "seeder/complete" / better["name"] / better["files"][0]
        better_download = data / "complete" / better["name"] / better["files"][0]

        def upgraded_library_file():
            return next(
                (p for p in (data / "Movies").rglob("*.mkv") if better_download.samefile(p)),
                None,
            )

        until(
            lambda: any(
                t["hashString"] == better["infohash"] and t["status"] == 6 and t["percentDone"] == 1
                for t in torrents(host, "status", "percentDone")
            ),
            "the upgraded torrent is not seeding",
        )
        assert seeding() and downloaded.exists()
        assert old["infohash"] not in [
            r["hashString"] for r in torrents(host, "uploadRatio") if r["uploadRatio"] >= 1
        ]
        assert not any(d["items"] for d in owner.get("/api/files/trash")["disks"])
        # No peer has earned the ratio yet. Both releases must already have
        # their own verified film in the library before the old one may be retired.
        published = upgraded_library_file()
        assert published is not None, (
            "the replacement began ending the old share before publication"
        )
        sharing = replacement()
        assert sharing["library_file"] == "/data/" + str(target.relative_to(data)), sharing
        assert sharing["new_library_file"] == "/data/" + str(published.relative_to(data)), sharing
        assert published != target and target.samefile(downloaded)
        assert not published.samefile(target) and digest(published) == digest(better_source)
        film_files = {}
        for file in (target, downloaded, published, better_download):
            stat = file.stat()
            film_files[str(file.relative_to(data))] = {
                "device": stat.st_dev,
                "inode": stat.st_ino,
                "size": stat.st_size,
            }
        capture("05-sharing", old["name"], replacement=sharing, film_files=film_files)
        # Only the original generated seed and this downloader have the old payload.
        # Pause that one seed, so the new peer must earn this client's share ratio.
        seeder = sandbox.ip(INSTANCES["seeder"])
        sandbox.rpc(seeder, "torrent-stop", ids=[old["infohash"]])
        try:
            peer_base = case / "ratio-peer"
            sandbox.prepare(peer_base)
            peer_role = "l2-ratio-peer"
            peer_id = sandbox.run(*sandbox.command("transmission", peer_base, instance=peer_role))
            try:
                sandbox.wait(["transmission"], instances={"transmission": peer_role})
                metainfo = (case / "indexer/torrents" / (old["infohash"] + ".torrent")).read_bytes()
                peer = sandbox.ip(peer_role)
                result = sandbox.rpc(
                    peer, "torrent-add", metainfo=base64.b64encode(metainfo).decode(), paused=False
                )
                assert result["result"] == "success"
                sandbox.rpc(host, "torrent-reannounce", ids=[old["infohash"]])
                until(
                    lambda: any(
                        t["hashString"] == old["infohash"] and t["percentDone"] == 1
                        for t in torrents(peer, "percentDone")
                    ),
                    "the peer never completed the old release",
                    240,
                )
                assert digest(
                    peer_base / "data/complete" / old["name"] / old["files"][0]
                ) == digest(source)
                until(
                    lambda: replaced()["state"] == "done",
                    "share rule did not release the old file to the trash",
                )
            finally:
                sandbox.run("docker", "rm", "-f", peer_id)
        finally:
            sandbox.rpc(seeder, "torrent-start", ids=[old["infohash"]])
        assert old["infohash"] not in [r["hashString"] for r in torrents(host)]
        final = owner.get("/api/files/trash")
        old_name = "/data/" + str(downloaded.relative_to(data))
        retired = [
            item for disk in final["disks"] for item in disk["items"] if item["from"] == old_name
        ]
        assert len(retired) == 1, final
        trashed = data / ".corbeille" / retired[0]["id"] / retired[0]["name"]
        assert digest(trashed) == digest(source)
        assert any(
            t["hashString"] == better["infohash"] and t["percentDone"] == 1
            for t in torrents(host, "percentDone")
        )
        assert not downloaded.exists() and digest(better_download) == digest(better_source)
        assert not better_download.samefile(better_source)
        assert digest(better_download) != digest(source)

        try:
            new_library = until(
                upgraded_library_file, "the upgraded MKV is absent from the library", 200
            )
        finally:
            capture(
                "06-upgraded-library",
                better["name"],
                replacement=replacement(),
                auto=owner.get(prefix + "/auto-results"),
                upgraded_library=str(found.relative_to(data))
                if (found := upgraded_library_file())
                else "",
            )
        assert new_library.samefile(published)
        scan = owner.job(owner.post("/api/jobs", {"kind": "scan"})["id"])
        assert scan["status"] == "completed", scan
        library = owner.get("/api/library", params={"q": FILM["title"]})["rows"]
        library_path = "/data/" + str(new_library.relative_to(data))
        assert any(
            row["path"] == library_path and row["state"] == "seeded" and row["hardlinked"]
            for row in library
        ), library
        media_scan = owner.job(owner.post("/api/media/scan")["id"])
        assert media_scan["status"] == "completed", media_scan
        media = owner.get("/api/media", params={"kind": "video", "q": FILM["title"]})["rows"]
        assert any(row["id"] == identity(library_path) and row["available"] for row in media), media
        sandbox.run("docker", "stop", sandbox.name(INSTANCES["radarr"]))
        assert (
            sandbox.run(
                "docker", "inspect", "-f", "{{.State.Running}}", sandbox.name(INSTANCES["radarr"])
            )
            == "false"
        )
        capture(
            "07-finished",
            library_path,
            library=library,
            media=media,
            old_sha256=digest(trashed),
            upgraded_sha256=digest(new_library),
            trash=final,
            replacement=replacement(),
            radarr_running=False,
        )
    finally:
        owner.http.close()
