"""L13: only films watched by everyone graduate from the grace period to the Corbeille."""

import json
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.release_members import local_service
from tests.test_release_file_guards_live import seed_movie
from tests.test_release_live import ENV, LIVE, digest, sandbox, torrents
from tests.test_release_sandbox import load
from tests.test_release_upgrade_live import app_boot

pytestmark = pytest.mark.skipif(not LIVE, reason="requires the isolated release sandbox")
CLEAN = "/api/media/cleanup"


@pytest.mark.parametrize("kind", ["jellyfin", "plex"])
def test_watched_movies_wait_for_grace_and_seeding(tmp_path, kind):
    base = Path(ENV["TL_REL_DATA"]).resolve()
    case = base / "scenarios" / (tmp_path.parent.name + "-" + kind)
    case.mkdir()
    proof = Path(ENV["TL_REL_EVIDENCE"]) / "cleanup" / case.name
    proof.mkdir(parents=True)
    spec = json.loads(sandbox.run("docker", "network", "inspect", sandbox.NETWORK))[0]
    assert spec["Internal"] and spec["Labels"]["tl.throwaway"] == "release-beta52"
    sandbox.prepare(case)
    sandbox.make_pki(case / "pki")
    movies = case / "data/Movies"
    movies.mkdir()
    watch = load("release_watch_server")
    titles = ["Lighthouse (2020).mkv", "Breakwater (2021).mkv", "Beacon (2022).mkv"]
    with ExitStack() as stack:
        stack.enter_context(local_service(case, "tracker", prefix="l13"))
        native = stack.enter_context(local_service(case, "transmission", prefix="l13"))
        film = [movies / title for title in titles]
        sandbox.release_media.video(film[0], seconds=8, hue=10)
        tor, source = seed_movie(
            SimpleNamespace(
                case=case, native=native, announce="http://tlrel-l13-tracker:6969/announce"
            ),
            "Breakwater.2021.L13",
            13,
        )
        film[1].hardlink_to(source)
        sandbox.release_media.video(film[2], seconds=7, hue=18)
        before = [digest(p) for p in film]
        api, server_url = stack.enter_context(watch.server(case, kind))
        if kind == "jellyfin":
            key, expected_users = watch.jellyfin_watch(api, titles)
        else:
            key, expected_users = watch.plex_watch(api, movies, titles)
            if key == watch.TRUSTED_NETWORK_TOKEN:
                (proof / "watch-prerequisite.json").write_text(
                    json.dumps(
                        {
                            "server": kind,
                            "verified_watched": titles[:2],
                            "verified_unwatched": titles[2],
                            "users": expected_users,
                            "credential": "placeholder accepted from the trusted sandbox subnet",
                            "missing": "A second Plex profile needs a plex.tv account",
                        }
                    )
                )
        owner, url, image = stack.enter_context(app_boot(case, sandbox.IMAGE, role="l13-tl"))
        owner.post(
            "/api/setup/client",
            {"client": "transmission", "host": "http://tlrel-l13-transmission:9091"},
        )
        # The downloader sees /downloads while the app sees /data.
        mapped = owner.post(
            "/api/setup/folder",
            {
                "purpose": "download",
                "local": "/data/complete",
                "client_path": "/downloads/complete",
            },
        )
        assert mapped["verification"] == "existing-file"
        owner.post(
            "/api/setup/folder",
            {"purpose": "library", "local": "/data/Movies", "kind": "movie", "depth": 2},
        )
        for feat in ("files", "organisation"):
            owner.post("/api/settings/features/" + feat, {"enabled": True})
        owner.post(
            "/api/files/organisation/role", {"path": "/data/Movies", "role": "lib", "kind": "films"}
        )
        assert (
            owner.job(owner.post("/api/media/scan", {"client_id": "default"})["id"])["status"]
            == "completed"
        )
        connected = owner.post(
            "/api/media-servers/" + kind + "/connect",
            {
                "url": server_url,
                "api_key": key,
                "path_mappings": [{"server": "/media", "local": "/data/Movies"}],
            },
        )
        assert set(expected_users) <= set(connected["users"])
        rule = {
            "client_id": "default",
            "folder": "/data/Movies",
            "scope": "films",
            "watched_by": "everyone",
            "basis": "added",
            "older_days": 0,
            "grace_days": 1,
            "fin": {"use_time": False, "use_ratio": True, "ratio": 1},
        }
        rid = owner.post(CLEAN + "/rules", rule)["id"]
        owner.post(CLEAN + "/evaluate")
        initial = owner.get(CLEAN)
        assert {Path(p).name for r in initial["candidates"] for p in r["paths"]} == set(
            titles[:2]
        ), initial
        assert all(
            r["state"] == "listed" and r["trash_at"] > r["matched"] for r in initial["candidates"]
        )
        assert [digest(p) for p in film] == before
        change = CLEAN + "/rules/" + str(rid)
        rule["grace_days"] = 0
        owner.call("PUT", change, json=rule).raise_for_status()
        owner.post(CLEAN + "/evaluate")
        state = owner.get(CLEAN)
        [held] = state["candidates"]
        assert held["state"] == "waiting-share" and film[1].samefile(source)
        assert not film[0].exists() and digest(film[2]) == before[2]
        assert tor in {t["hashString"] for t in torrents(native)}
        # Shortened time threshold is now genuinely met by this Transmission transfer.
        rule["fin"] = {"use_time": True, "hours": 0.0001, "use_ratio": False}
        owner.call("PUT", change, json=rule).raise_for_status()
        if kind == "plex":
            # Lighthouse just left the library: let the offline server settle (see plex_settle).
            watch.plex_settle(api)
        owner.post(CLEAN + "/evaluate")
        end = owner.get(CLEAN)
        assert not film[1].exists() and digest(source) == before[1] and digest(film[2]) == before[2]
        assert {Path(p).name for r in end["trashed"] for p in r["paths"]} == set(titles[:2])
        trash = owner.get("/api/files/trash")
        entries = [item for disk in trash["disks"] for item in disk["items"]]
        assert {item["from"] for item in entries} == {"/data/Movies/" + t for t in titles[:2]}
        assert all(item["by"] == "cleanup" for item in entries)
        for i, title in enumerate(titles[:2]):
            [retained] = [p for p in (case / "data").rglob(title) if ".corbeille" in p.parts]
            assert digest(retained) == before[i]
        assert tor not in {t["hashString"] for t in torrents(native)}
        (proof / "watch-cleanup.json").write_text(
            json.dumps(
                {
                    "image": image,
                    "server": kind,
                    "users": connected["users"],
                    "matching": titles[:2],
                    "retained": titles[2],
                    "shared_hash": tor,
                    "sha256": before,
                    "waiting_state": held["state"],
                },
                indent=2,
            )
        )


CLAIMED = ENV.get("TL_REL_PLEX_CLAIMED", "")
CLAIMED_MEDIA = ENV.get("TL_REL_PLEX_CLAIMED_MEDIA", "")


@pytest.mark.skipif(
    not (CLAIMED and CLAIMED_MEDIA),
    reason="needs a Plex test server claimed by a plex.tv account with a second profile (#30)",
)
def test_watched_by_two_plex_profiles_waits_for_both(tmp_path):
    """#30: with two Plex profiles, "watched by everyone" waits for the second profile too."""
    import time

    import httpx

    base = Path(ENV["TL_REL_DATA"]).resolve()
    case = base / "scenarios" / (tmp_path.parent.name + "-plex2")
    case.mkdir()
    proof = Path(ENV["TL_REL_EVIDENCE"]) / "cleanup" / case.name
    proof.mkdir(parents=True)
    sandbox.prepare(case)
    sandbox.make_pki(case / "pki")
    movies = case / "data/Movies"
    movies.mkdir()
    shared = Path(CLAIMED_MEDIA)
    titles = ["Harbour (2019).mkv", "Jetty (2020).mkv", "Pier (2021).mkv"]
    for i, title in enumerate(titles):
        if (shared / title).exists():  # keep the server's items, and the plays they hold
            (movies / title).hardlink_to(shared / title)
        else:
            sandbox.release_media.video(movies / title, seconds=6 + i, hue=30 + 9 * i)
            (shared / title).hardlink_to(movies / title)  # what the server sees, same files
    before = [digest(p) for p in (movies / t for t in titles)]
    owner_token = sandbox.run(
        "docker", "exec", "tlrel-plex", "sh", "-c",
        "grep -o 'PlexOnlineToken=\"[^\"]*\"' '/config/Library/Application Support/"
        "Plex Media Server/Preferences.xml' | cut -d'\"' -f2",
    ).strip()  # fmt: skip
    with httpx.Client(base_url=CLAIMED, timeout=60, trust_env=False) as api:
        api.headers.update({"Accept": "application/json", "X-Plex-Client-Identifier": "tlrel-l13"})
        [section] = [
            s
            for s in api.get("/library/sections", params={"X-Plex-Token": owner_token})
            .raise_for_status()
            .json()["MediaContainer"]["Directory"]
            if s["title"] == "Films"
        ]
        api.get(
            f"/library/sections/{section['key']}/refresh", params={"X-Plex-Token": owner_token}
        ).raise_for_status()
        rows: dict = {}
        for _ in range(120):
            listed = (
                api.get(
                    f"/library/sections/{section['key']}/all",
                    params={"X-Plex-Token": owner_token},
                )
                .json()["MediaContainer"]
                .get("Metadata", [])
            )
            rows = {Path(r["Media"][0]["Part"][0]["file"]).name: r for r in listed}
            if set(titles) <= rows.keys():
                break
            time.sleep(1)
        assert set(titles) <= rows.keys(), "Plex did not scan the films"
        # Played beforehand in a Plex player: the owner all three films, the second profile
        # (a Plex Home profile) the first two. Plex keeps each profile's flags apart, and its
        # history may list none of those plays: the app reads each profile's own flags.
        accounts = {
            a["name"]
            for a in api.get("/accounts", params={"X-Plex-Token": owner_token}).json()[
                "MediaContainer"
            ]["Account"]
            if a.get("name")
        }
    assert len(accounts) >= 2, accounts
    with ExitStack() as stack:
        stack.enter_context(local_service(case, "tracker", prefix="l13"))
        stack.enter_context(local_service(case, "transmission", prefix="l13"))
        owner, url, image = stack.enter_context(app_boot(case, sandbox.IMAGE, role="l13-tl"))
        owner.post(
            "/api/setup/client",
            {"client": "transmission", "host": "http://tlrel-l13-transmission:9091"},
        )
        owner.post(
            "/api/setup/folder",
            {"purpose": "library", "local": "/data/Movies", "kind": "movie", "depth": 2},
        )
        for feat in ("files", "organisation"):
            owner.post("/api/settings/features/" + feat, {"enabled": True})
        owner.post(
            "/api/files/organisation/role", {"path": "/data/Movies", "role": "lib", "kind": "films"}
        )
        assert (
            owner.job(owner.post("/api/media/scan", {"client_id": "default"})["id"])["status"]
            == "completed"
        )
        # plex.tv opens each Plex Home profile; the sandbox reaches it through its proxy only.
        current = owner.get("/api/settings")["connections"]
        owner.post(
            "/api/settings/connections",
            {
                "value": {
                    "client": {
                        k: current["client"][k] for k in ("client", "name", "host", "username")
                    },
                    "indexer": {"url": current["indexer"]["url"]},
                    "proxy": {
                        "address": ENV["TL_REL_PROXY_FOR_TL"],
                        "username": "",
                        "torrent_client": False,
                    },
                }
            },
        )
        connected = owner.post(
            "/api/media-servers/plex/connect",
            {
                "url": CLAIMED,
                "api_key": owner_token,
                "path_mappings": [{"server": "/media/Movies", "local": "/data/Movies"}],
            },
        )
        assert accounts <= set(connected["users"]), connected
        rule = {
            "client_id": "default",
            "folder": "/data/Movies",
            "scope": "films",
            "watched_by": "everyone",
            "basis": "added",
            "older_days": 0,
            "grace_days": 0,
            "fin": {"use_time": False, "use_ratio": True, "ratio": 1},
        }
        owner.post(CLEAN + "/rules", rule)
        owner.post(CLEAN + "/evaluate")
        end = owner.get(CLEAN)
        trashed = {Path(p).name for r in end["trashed"] for p in r["paths"]}
        assert trashed == set(titles[:2]), end
        assert (movies / titles[2]).exists() and digest(movies / titles[2]) == before[2]
        (proof / "watch-cleanup-two-profiles.json").write_text(
            json.dumps(
                {
                    "image": image,
                    "server": "plex, claimed, two profiles",
                    "users": connected["users"],
                    "watched_by_both": titles[:2],
                    "watched_by_owner_only": titles[2],
                    "trashed": sorted(trashed),
                    "sha256": before,
                },
                indent=2,
            )
        )
