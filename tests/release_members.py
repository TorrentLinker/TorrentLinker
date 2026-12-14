"""L6 release-sandbox household, with two episodes published independently through RSS."""

from __future__ import annotations

import json
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.test_release_completion_live import remove
from tests.test_release_live import ENV, LIVE, Owner, sandbox, until
from tests.test_release_sandbox import load
from tests.test_release_sonarr_live import add_release, complete_hashes, publish
from tests.test_release_upgrade_live import app_boot

SERIES = {"id": "90001", "title": "The Lighthouse Keepers"}


@dataclass
class MemberCase:
    case: Path
    proof: Path
    owner: Owner
    url: str
    native: str
    seeder: str
    announce: str
    episodes: list[dict]
    feed: str
    client: str = "default"

    @property
    def series(self):
        return SERIES

    def stage(self, rows):
        publish(self.case, rows)
        result = self.owner.post(f"/api/feeds/{self.feed}/refresh")
        assert result["status"] == "refreshed", result
        assert {r["infohash"] for r in result["rows"]} == {r["infohash"] for r in rows}


def generate_episodes(case, announce):
    rows = []
    for episode in (1, 2):
        name = f"The.Lighthouse.Keepers.S01E{episode:02d}.720p.WEB.x264-L6"
        folder = case / "seeder/complete" / name
        video = sandbox.release_media.video(folder / (name + ".mkv"), hue=episode, seconds=8)
        descriptor, infohash = sandbox.release_media.make_torrent(
            folder, announce, private=True, source=case.name
        )
        (case / "indexer/torrents" / (infohash + ".torrent")).write_bytes(descriptor)
        rows.append(
            {
                "name": name,
                "tmdb": SERIES["id"],
                "tvdb": "7000001",
                "category": 5040,
                "seeders": 1,
                "files": [video.name],
                "infohash": infohash,
                "size": video.stat().st_size,
                "season": 1,
                "episode": episode,
            }
        )
    return rows


@contextmanager
def local_service(case, kind, *, prefix="l6", other_apps=False, subtitles=False):
    checks = load("release_completion_client")
    role = f"{prefix}-{kind}"
    cmd = sandbox.command(kind, case, instance=role)
    if subtitles:
        assert kind == "catalogue" and not other_apps
        cmd.append("--subtitles")
    if other_apps:
        assert kind == "catalogue"
        cmd.append("--other-apps")
    if kind == "catalogue":
        # The app pins both TMDb names. Avoid adding aliases to the shared sandbox DNS.
        for host in sandbox.CATALOGUE_HOSTS:
            idx = cmd.index("--network-alias")
            assert cmd[idx + 1] == host
            del cmd[idx : idx + 2]
    cmd.insert(2, "--pull=never")
    mounts = {}
    for flag, value in zip(cmd, cmd[1:], strict=False):
        if flag == "-v":
            source, target, *_ = value.split(":")
            if Path(source).is_relative_to(case):
                mounts[target] = Path(source)
    assert "/tmp" in mounts and "/dev/shm" in mounts
    cid = sandbox.run(*cmd)
    try:
        inspection = checks.checked(cid, role, mounts)
        sandbox.wait([kind], instances={kind: role})
        yield inspection["NetworkSettings"]["Networks"][sandbox.NETWORK]["IPAddress"]
    finally:
        remove(cid, role, mounts, checks)


def configure(owner, case):
    owner.post(
        "/api/setup/client", {"client": "transmission", "host": "http://tlrel-l6-transmission:9091"}
    )
    with load("release_failure_client").folder_sample(case, downloader="l6-transmission") as sample:
        checked = owner.post(
            "/api/setup/folder",
            {
                "purpose": "download",
                "local": "/data/complete",
                "client_path": "/downloads/complete",
            },
        )
        assert checked["verification"] == "existing-file" and checked["sample"]["local"] == sample
    for name, kind in (("Movies", "movie"), ("TV", "series")):
        owner.post(
            "/api/setup/folder", {"purpose": "library", "local": f"/data/{name}", "kind": kind}
        )
    settings = owner.get("/api/settings")
    client = settings["connections"]["client"]
    owner.post(
        "/api/settings/connections",
        {
            "value": {
                "client": {k: client[k] for k in ("client", "name", "host", "username")},
                "indexer": {
                    "url": "https://c411.org/api/torznab",
                    "api_key": load("release_c411").API_KEY,
                },
                "tmdb_api_key": "sandbox-tmdb-key",
                "proxy": {"address": "", "username": "", "torrent_client": False},
            }
        },
    )
    added = owner.post(
        "/api/indexers",
        {
            "name": "Harbour",
            "url": "http://tlrel-l6-indexer:9117/api",
            "api_key": sandbox.INDEXER_KEY,
        },
    )
    owner.post(
        "/api/settings/release_score", {"value": {**settings["release_score"], "threshold": 0}}
    )
    subscription = {
        "name": "Harbour releases",
        "query": "L6",
        "tracker": added["id"],
        "categories": [2000, 5000],
        "mode": "review_only",
        "include_current": True,
    }
    owner.post("/api/feeds/preview", subscription)
    return owner.post("/api/feeds", {"subscription": subscription})["id"]


@pytest.fixture
def member_case(request, tmp_path):
    if not LIVE:
        pytest.skip("requires the isolated release sandbox")
    from tests.release_request_profile import profile_service

    base = Path(ENV["TL_REL_DATA"]).resolve()
    case = base / "scenarios" / (tmp_path.parent.name + "-" + tmp_path.name)
    case.mkdir()
    proof = Path(ENV["TL_REL_EVIDENCE"]) / "requests" / case.name
    proof.mkdir(parents=True)
    net = json.loads(sandbox.run("docker", "network", "inspect", sandbox.NETWORK))[0]
    assert net["Internal"] and net["Labels"]["tl.throwaway"] == "release-beta52"
    sandbox.prepare(case)
    sandbox.make_pki(case / "pki")
    for folder in ("Movies", "TV", "complete"):
        (case / "data" / folder).mkdir(exist_ok=True)
    (case / "indexer/torrents").mkdir(exist_ok=True)
    announce = "http://tlrel-l6-tracker:6969/announce"
    episodes = generate_episodes(case, announce)
    publish(case, [])
    if prepare := getattr(request, "param", None):
        prepare(case, announce)
    with ExitStack() as stack:
        stack.enter_context(local_service(case, "tracker"))
        seed = stack.enter_context(local_service(case, "seeder"))
        native = stack.enter_context(local_service(case, "transmission"))
        stack.enter_context(local_service(case, "indexer"))
        catalogue = stack.enter_context(local_service(case, "catalogue"))
        profile = stack.enter_context(profile_service(case))
        with (case / "pki/bundle.pem").open("ab") as bundle:
            bundle.write((case / "profile-service/pki/ca.pem").read_bytes())
        hosts = {name: catalogue for name in sandbox.CATALOGUE_HOSTS}
        hosts["c411.org"] = profile
        owner, url, image = stack.enter_context(
            app_boot(case, sandbox.IMAGE, role="l6-tl", hosts=hosts)
        )
        for episode in episodes:
            add_release(case, seed, episode)
        until(
            lambda: complete_hashes(seed) == {ep["infohash"] for ep in episodes},
            "Case seeder did not finish verifying the episodes",
        )
        feed = configure(owner, case)
        (proof / "candidate.json").write_text(
            json.dumps({"image": image, "threshold": 0, "series": SERIES})
        )
        yield MemberCase(case, proof, owner, url, native, seed, announce, episodes, feed)
