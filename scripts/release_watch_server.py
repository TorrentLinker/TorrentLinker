"""Case-local Jellyfin and unclaimed Plex instances for the cleanup acceptance checks."""

import os
import time
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from pathlib import Path

import httpx
import release_sandbox as sandbox
from release_completion_client import checked

IMAGES = {
    "jellyfin": "jellyfin/jellyfin@sha256:"
    "fea863d0cd9ec445985d9c75fc6ed64e38a1d2766cf0c250a33d553f4fc1b771",
    "plex": "plexinc/pms-docker@sha256:"
    "78be67b5a53da4ca21c9c78614486b9e54a39715f2c4eb558b451c7ff49e02ff",
}
PORTS = {"jellyfin": 8096, "plex": 32400}
# An unclaimed Plex cannot issue tokens; it trusts the sandbox subnet instead.
TRUSTED_NETWORK_TOKEN = "trusted-sandbox-subnet"
JF_AUTH = (
    'MediaBrowser Client="Release fixture", Device="Browser", DeviceId="release-l13", Version="1"'
)


def poll(read, message, seconds=100):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            if value := read():
                return value
        except httpx.TransportError:
            pass
        time.sleep(1)
    raise RuntimeError(message)


@contextmanager
def server(case: Path, kind: str):
    if case.parent != Path(os.environ["TL_REL_DATA"]).resolve() / "scenarios" or kind not in PORTS:
        raise ValueError("Expected an isolated watch-state test case")
    role = "l13-" + kind
    config = case / kind / "config"
    config.mkdir(parents=True)
    mounts = {
        "/config": config,
        "/media": case / "data/Movies",
        **sandbox.runtime_mounts(case, role),
    }
    cache = "/cache" if kind == "jellyfin" else "/transcode"
    mounts[cache] = case / kind / "cache"
    mounts[cache].mkdir()
    for dest in ("/tmp", "/dev/shm"):
        mounts[dest].mkdir(parents=True)
        mounts[dest].chmod(0o1777)
    cmd = [
        "docker",
        "run",
        "-d",
        "--pull=never",
        "--network",
        sandbox.NETWORK,
        "--name",
        sandbox.name(role),
        "--label",
        sandbox.LABEL,
    ]
    if kind == "plex":
        import json

        net = json.loads(sandbox.run("docker", "network", "inspect", sandbox.NETWORK))[0]
        assert net["Internal"] and net["Labels"].get("tl.throwaway") == "release-beta52"
        subnet = net["IPAM"]["Config"][0]["Subnet"]
        prefs = config / "Library/Application Support/Plex Media Server/Preferences.xml"
        prefs.parent.mkdir(parents=True)
        ET.ElementTree(
            ET.Element(
                "Preferences",
                allowedNetworks=subnet,
                enableRemoteSecurity="0",
                PublishServerOnPlexOnlineKey="0",
                PlexOnlineHome="0",
                AcceptedEULA="1",
            )
        ).write(prefs)
        cmd += ["-e", f"PLEX_UID={os.getuid()}", "-e", f"PLEX_GID={os.getgid()}"]
    else:
        cmd += ["--user", f"{os.getuid()}:{os.getgid()}"]
    for target, source in mounts.items():
        cmd += ["-v", f"{source}:{target}" + (":ro" if target == "/media" else "")]
    cid = sandbox.run(*cmd, IMAGES[kind])
    try:
        checked(cid, role, mounts)
        with httpx.Client(
            base_url=f"http://{sandbox.ip(role)}:{PORTS[kind]}", timeout=15, trust_env=False
        ) as api:
            path = "/System/Info/Public" if kind == "jellyfin" else "/identity"
            poll(lambda: api.get(path).is_success, f"{kind} did not start")
            # Plex only trusts its subnet when the Host header is an address, not a name.
            host = sandbox.ip(role) if kind == "plex" else sandbox.name(role)
            yield api, f"http://{host}:{PORTS[kind]}"
    finally:
        checked(cid, role, mounts)
        sandbox.run("docker", "rm", "-f", cid)


def jellyfin_watch(api, titles):
    """Two normal local accounts mark a film from their own library histories."""
    api.headers["Authorization"] = JF_AUTH
    poll(lambda: api.get("/Startup/User").is_success, "Jellyfin did not initialize the first user")
    api.post(
        "/Startup/User", json={"Name": "Harbour", "Password": "local-film-fixture"}
    ).raise_for_status()
    api.post(
        "/Startup/RemoteAccess",
        json={"EnableRemoteAccess": False, "EnableAutomaticPortMapping": False},
    ).raise_for_status()
    api.post("/Startup/Complete").raise_for_status()
    account = (
        api.post(
            "/Users/AuthenticateByName", json={"Username": "Harbour", "Pw": "local-film-fixture"}
        )
        .raise_for_status()
        .json()
    )
    token = account["AccessToken"]
    api.headers["Authorization"] = f'{JF_AUTH}, Token="{token}"'
    other = (
        api.post("/Users/New", json={"Name": "Marin", "Password": "local-cinema-fixture"})
        .raise_for_status()
        .json()
    )
    api.post(
        "/Library/VirtualFolders",
        params={"name": "Films", "collectionType": "movies", "refreshLibrary": "true"},
        json={
            "LibraryOptions": {"PathInfos": [{"Path": "/media"}], "EnableRealtimeMonitor": False}
        },
    ).raise_for_status()

    def items():
        rows = (
            api.get(
                "/Items",
                params={"Recursive": "true", "IncludeItemTypes": "Movie", "Fields": "Path"},
            )
            .raise_for_status()
            .json()["Items"]
        )
        found = {Path(r["Path"]).name: r["Id"] for r in rows}
        return found if set(titles) <= found.keys() else None

    ids = poll(items, "Jellyfin did not scan all case movies", 180)
    second = (
        api.post(
            "/Users/AuthenticateByName",
            headers={"Authorization": JF_AUTH},
            json={"Username": "Marin", "Pw": "local-cinema-fixture"},
        )
        .raise_for_status()
        .json()
    )
    assert second["User"]["Id"] == other["Id"] and second["AccessToken"] != token
    for session, seen in [(account, titles), (second, titles[:2])]:
        headers = {"Authorization": f'{JF_AUTH}, Token="{session["AccessToken"]}"'}
        for title in seen:
            api.post(f"/UserPlayedItems/{ids[title]}", headers=headers).raise_for_status()
        native = (
            api.get(
                "/Items",
                headers=headers,
                params={
                    "UserId": session["User"]["Id"],
                    "Recursive": "true",
                    "IncludeItemTypes": "Movie",
                    "Filters": "IsPlayed",
                    "Fields": "Path",
                },
            )
            .raise_for_status()
            .json()
        )
        assert {Path(r["Path"]).name for r in native["Items"]} == set(seen)
    app = "TorrentLinker cleanup"
    api.post("/Auth/Keys", params={"app": app}).raise_for_status()
    keys = api.get("/Auth/Keys").raise_for_status().json()["Items"]
    [token] = [row["AccessToken"] for row in keys if row["AppName"] == app]
    return token, ["Harbour", "Marin"]


def plex_settle(api):
    """Offline, Plex's first metadata read after a library change waits about a minute on its
    unreachable online services; later reads answer at once. Make that read here, with a long
    timeout, so the app's own 30-second reads meet a settled server."""
    for section in (
        api.get("/library/sections", timeout=180).json()["MediaContainer"].get("Directory", [])
    ):
        rows = (
            api.get(f"/library/sections/{section['key']}/all", timeout=180)
            .raise_for_status()
            .json()["MediaContainer"]
            .get("Metadata", [])
        )
        if rows:
            keys = ",".join(str(row["ratingKey"]) for row in rows)
            api.get("/library/metadata/" + keys, timeout=180).raise_for_status()


def plex_watch(api, movies, titles):
    """Record actual library playback and verify that the server exposes the view history."""
    api.headers.update(
        {
            "Accept": "application/json",
            "X-Plex-Client-Identifier": "tlrel-l13-local",
            "X-Plex-Product": "Release fixture",
            "X-Plex-Version": "1",
        }
    )
    api.post(
        "/library/sections",
        params={
            "name": "Films",
            "type": "movie",
            "agent": "tv.plex.agents.movie",
            "scanner": "Plex Movie",
            "language": "en-US",
            "location": "/media",
        },
    ).raise_for_status()
    [section] = (
        api.get("/library/sections").raise_for_status().json()["MediaContainer"]["Directory"]
    )
    section_key = section["key"]
    api.get(f"/library/sections/{section_key}/refresh").raise_for_status()

    def items():
        rows = (
            api.get(f"/library/sections/{section_key}/all")
            .raise_for_status()
            .json()["MediaContainer"]
            .get("Metadata", [])
        )
        found = {Path(r["Media"][0]["Part"][0]["file"]).name: r for r in rows}
        return found if set(titles) <= found.keys() else None

    rows = poll(items, "Plex did not scan the case library", 180)
    for title in titles[:2]:
        row = rows[title]
        key = row["ratingKey"]
        # A newly scanned item can already be playable before Plex has analyzed its duration.
        seconds = sandbox.run(
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(movies / title),
        )
        duration_ms = round(float(seconds) * 1000)
        assert duration_ms > 0
        params = {
            "ratingKey": key,
            "key": row["key"],
            "duration": duration_ms,
            "identifier": "com.plexapp.plugins.library",
            "hasMDE": "1",
            "playbackTime": duration_ms,
        }
        for state, at in [
            ("playing", 0),
            ("playing", duration_ms - 1),
            ("stopped", duration_ms),
        ]:
            api.get("/:/timeline", params={**params, "state": state, "time": at}).raise_for_status()
        api.get(
            "/:/scrobble", params={"key": key, "identifier": "com.plexapp.plugins.library"}
        ).raise_for_status()

    def watched():
        films = items()
        return films and {
            title for title, row in films.items() if row.get("viewCount", 0) > 0
        } == set(titles[:2])

    poll(watched, "Plex did not persist the two watch marks", 30)
    plex_settle(api)
    accounts = api.get("/accounts").raise_for_status().json()["MediaContainer"]["Account"]
    assert [(a["id"], a["name"]) for a in accounts] == [(1, "Administrator")]
    response = api.get("/security/token", params={"type": "delegation", "scope": "all"})
    if response.status_code in {400, 401, 403}:
        identity = api.get("/identity").raise_for_status().json()["MediaContainer"]
        # The offline, unclaimed server trusts the subnet but has no signed-in token to delegate.
        # It answers any token from that subnet, so the app connects with a placeholder.
        assert str(identity["claimed"]).lower() in {"0", "false"}
        trusted = api.get("/accounts", headers={"X-Plex-Token": TRUSTED_NETWORK_TOKEN})
        assert trusted.raise_for_status().json()["MediaContainer"]["Account"] == accounts
        return TRUSTED_NETWORK_TOKEN, ["Administrator"]
    response.raise_for_status()
    token = response.json()["MediaContainer"].get("token")
    assert token, "Plex returned a successful delegation response without a token"
    access = api.get("/accounts", headers={"X-Plex-Token": token})
    access.raise_for_status()
    assert access.json()["MediaContainer"]["Account"] == accounts
    return token, ["Administrator"]
