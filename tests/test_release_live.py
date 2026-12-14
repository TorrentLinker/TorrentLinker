"""A followed film downloads for real and lands Seeded, on the release sandbox (#300). Opt-in,
run locally before a release, never in CI.

The release candidate runs as the `tlrel-tl` container on the internal network `tl-release-net`,
beside a Transmission, a second Transmission seeding generated media, opentracker and a local
Torznab indexer (`scripts/release_sandbox.py`). This test only talks to TorrentLinker's HTTP API,
as the Owner's browser does, and reads the containers it never changes. Nothing here reaches the
owner's clients (8080, 8112, 9091), nor c411, nor any Internet service.

    export TMPDIR=build/release-beta52/tmp
    python scripts/release_sandbox.py up        # builds torrentlinker:sandbox-beta52 if missing
    python scripts/release_sandbox.py seed
    export $(python scripts/release_sandbox.py env)
    TL_TEST_TREE=beta52 "$TL_RUN_SELECTED_DOCKER" \\
        rel-live tests/test_release_live.py
    python scripts/release_sandbox.py down      # removes the tlrel-* containers; data stays

Metadata (#301): TorrentLinker's own proxy setting points at `tlrel-proxy`, a Squid that allows only
MusicBrainz, Cover Art Archive, Open Library, Podnapisi and Gestdown on the internet; TMDb is
`tlrel-catalogue`, answering `api.themoviedb.org` and `image.tmdb.org` over HTTPS under a sandbox CA
that only the TorrentLinker container trusts. The only internet access of this file is a handful of
read-only MusicBrainz and Open Library requests, through the proxy, a second apart.

Evidence per scenario lands in $TL_REL_EVIDENCE/<scenario>/: the indexer's HTTP log, the
client's state, TorrentLinker's follow, queue and library rows, and a file listing with inodes.
With the TL_REL_* variables unset every test here is skipped.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

ENV = {k: v for k, v in os.environ.items() if k.startswith("TL_REL_")}
NEEDED = (
    "TL_REL_DATA",
    "TL_REL_TL",
    "TL_REL_TRANSMISSION",
    "TL_REL_SEEDER",
    "TL_REL_PASSWORD",
    "TL_REL_CLIENT_FOR_TL",
    "TL_REL_INDEXER_FOR_TL",
    "TL_REL_INDEXER_KEY",
    "TL_REL_EVIDENCE",
    "TL_REL_PROXY",
    "TL_REL_PROXY_FOR_TL",
    "TL_REL_CATALOGUE",
    "TL_REL_CATALOGUE_LOG",
)
LIVE = all(ENV.get(name) for name in NEEDED)
pytestmark = pytest.mark.skipif(
    not LIVE, reason="bring the release sandbox up and export its env (see the docstring)"
)

SCRIPTS = Path(__file__).parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
SPEC = importlib.util.spec_from_file_location("release_sandbox", SCRIPTS / "release_sandbox.py")
assert SPEC and SPEC.loader
sandbox = importlib.util.module_from_spec(SPEC)
sys.modules["release_sandbox"] = sandbox
SPEC.loader.exec_module(sandbox)

FILM = {"tmdb": "653", "title": "Nosferatu", "year": "1922", "release_date": "1922-03-04"}
TMDB_KEY = "sandbox-tmdb-key"  # any non-empty key: the catalogue only checks it is present
WAIT = 240  # seconds a download and a scan may take: the files are a few dozen KiB


def until(read, message: str, seconds: int = 90):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if result := read():
            return result
        time.sleep(1)
    raise AssertionError(message)


class Owner:
    """The Owner's browser: signed in, every call through the HTTP API."""

    def __init__(self, base_url: str | None = None) -> None:
        self.http = httpx.Client(
            base_url=base_url or ENV["TL_REL_TL"],
            trust_env=False,
            timeout=120,
            headers={"X-TorrentLinker": "1"},
        )
        self.calls: list[dict] = []
        self.call("POST", "/api/login", json={"password": ENV["TL_REL_PASSWORD"]})

    def call(self, method: str, path: str, **kwargs) -> httpx.Response:  # type: ignore[no-untyped-def]
        answer = self.http.request(method, path, **kwargs)
        self.calls.append(
            {"time": time.time(), "method": method, "path": path, "status": answer.status_code}
        )
        return answer

    def get(self, path: str, **kwargs):  # type: ignore[no-untyped-def]
        answer = self.call("GET", path, **kwargs)
        assert answer.status_code == 200, f"GET {path}: {answer.text}"
        return answer.json()

    def post(self, path: str, body: dict | None = None, ok: bool = True) -> dict:
        answer = self.call("POST", path, json=body or {})
        assert not ok or answer.status_code < 300, (
            f"POST {path}: {answer.status_code} {answer.text}"
        )
        return answer.json() if answer.content else {}

    def job(self, identifier: str, seconds: int = WAIT) -> dict:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            job = self.get(f"/api/jobs/{identifier}")
            if job["status"] not in {"queued", "running"}:
                return job
            time.sleep(1)
        raise AssertionError(f"job {identifier} did not finish in {seconds} s")


def catalogue() -> list[dict]:
    return json.loads((Path(ENV["TL_REL_DATA"]) / "indexer" / "releases.json").read_text())


def torrents(host: str, *fields: str) -> list[dict]:
    answer = sandbox.rpc(host, "torrent-get", fields=["hashString", "name", *fields])
    return answer["arguments"]["torrents"]


STARTED = time.time()


def indexer_requests() -> list[dict]:
    """The local indexer's HTTP log since this run began."""
    log = Path(ENV["TL_REL_DATA"]) / "indexer" / "http.jsonl"
    lines = [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []
    return [x for x in lines if x["time"] >= STARTED]


def catalogue_log() -> list[dict]:
    """Every request the TMDb catalogue answered since this run began."""
    log = Path(ENV["TL_REL_CATALOGUE_LOG"])
    lines = [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []
    return [x for x in lines if x["time"] >= STARTED]


def catalogue_mode(mode: dict | None) -> None:
    """Switch the catalogue's error mode (None: normal answers)."""
    url = ENV["TL_REL_CATALOGUE"] + "/__sandbox/mode"
    answer = httpx.put(url, json=mode) if mode else httpx.delete(url)
    assert answer.status_code == 200, answer.text


@pytest.fixture(autouse=True)
def normal_catalogue():
    yield
    catalogue_mode(None)


def listing(folder: Path) -> list[str]:
    """Every file under `folder` with its inode and link count: what a hardlink would show."""
    rows = []
    for path in sorted(p for p in folder.rglob("*") if p.is_file()):
        info = path.stat()
        rows.append(f"{info.st_ino}\t{info.st_nlink}\t{info.st_size}\t{path.relative_to(folder)}")
    return rows


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture(scope="module")
def owner() -> Owner:
    return Owner()


def evidence(scenario: str, owner: Owner, **files: object) -> Path:
    """Write the scenario's evidence: HTTP logs, client state, rows, file listing."""
    folder = Path(ENV["TL_REL_EVIDENCE"]) / scenario
    folder.mkdir(parents=True, exist_ok=True)
    data = Path(ENV["TL_REL_DATA"])
    (folder / "indexer-http.jsonl").write_text(
        "".join(json.dumps(x) + "\n" for x in indexer_requests()), encoding="utf-8"
    )
    (folder / "torrentlinker-http.jsonl").write_text(
        "".join(json.dumps(call) + "\n" for call in owner.calls), encoding="utf-8"
    )
    client = torrents(
        sandbox.ip("transmission"),
        "percentDone", "downloadDir", "status", "peersConnected", "labels", "totalSize",
    )  # fmt: skip
    (folder / "client-state.json").write_text(json.dumps(client, indent=1), encoding="utf-8")
    (folder / "files.txt").write_text(
        "# inode  links  size  path (downloads, then the seeder's source)\n"
        + "\n".join(listing(data / "data" / "complete"))
        + "\n--\n"
        + "\n".join(listing(data / "seeder" / "complete"))
        + "\n",
        encoding="utf-8",
    )
    for name, value in files.items():
        (folder / f"{name}.json").write_text(json.dumps(value, indent=1), encoding="utf-8")
    return folder


def clean(owner: Owner, infohashes: set[str]) -> None:
    """Start from no follow, no queued release and no copy of the film in the client."""
    for row in owner.get("/api/follows")["follows"]:
        owner.call("DELETE", f"/api/follows/{row['id']}")
    for entry in owner.get("/api/queue"):
        owner.call("POST", "/api/queue/remove", json=[entry["key"]])
    host = sandbox.ip("transmission")
    for torrent in torrents(host):
        if torrent["hashString"] in infohashes:
            sandbox.rpc(
                host, "torrent-remove", ids=[torrent["hashString"]], **{"delete-local-data": True}
            )


def use_catalogue(owner: Owner) -> None:
    """TorrentLinker's own Settings: the proxy of the sandbox, a TMDb key, and an automatic-send
    threshold the generated releases can reach (their few KiB score low against a size target)."""
    settings = owner.get("/api/settings")
    current = settings["connections"]
    value = {
        "client": {k: current["client"][k] for k in ("client", "name", "host", "username")},
        "indexer": {"url": current["indexer"]["url"]},
        "proxy": {"address": ENV["TL_REL_PROXY_FOR_TL"], "username": "", "torrent_client": False},
        "tmdb_api_key": TMDB_KEY,
    }
    owner.post("/api/settings/connections", {"value": value})
    owner.post(
        "/api/settings/release_score", {"value": {**settings["release_score"], "threshold": 0}}
    )


def connect(owner: Owner) -> None:
    """The Owner's Settings, through the API: client, download and library folder, Indexer."""
    owner.post("/api/setup/client", {"client": "transmission", "host": ENV["TL_REL_CLIENT_FOR_TL"]})
    folder = {"local": "/data/complete", "client_path": "/downloads/complete"}
    owner.post("/api/setup/folder", {**folder, "purpose": "download"})
    owner.post("/api/setup/folder", {**folder, "purpose": "library", "kind": "movie", "depth": 1})
    rows = owner.get("/api/indexers")["indexers"]
    if not any(r["url"] == ENV["TL_REL_INDEXER_FOR_TL"] for r in rows):
        owner.post(
            "/api/indexers",
            {
                "name": "Local Torznab",
                "url": ENV["TL_REL_INDEXER_FOR_TL"],
                "api_key": ENV["TL_REL_INDEXER_KEY"],
            },
        )
    use_catalogue(owner)
    # c411 has no key and no route here: its search would only add an error to every follow.
    owner.post("/api/indexers/c411", {"enabled": False}, ok=False)


def test_the_sandbox_is_a_closed_network_of_tlrel_containers():
    found = subprocess.run(
        ["docker", "network", "inspect", "tl-release-net"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    network = json.loads(found)[0]
    assert network["Internal"] is True
    assert network["Labels"]["tl.throwaway"] == "release-beta52"
    assert network["Containers"], "no container on the sandbox network"
    assert all(c["Name"].startswith("tlrel-") for c in network["Containers"].values())
    inspected = json.loads(
        subprocess.run(
            ["docker", "inspect", *(c["Name"] for c in network["Containers"].values())],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    )
    for container in inspected:
        assert container["Config"]["Labels"]["tl.throwaway"] == "release-beta52"
        assert not any(container["NetworkSettings"]["Ports"].values()), "a published port"


def test_the_seeder_holds_every_release_the_indexer_lists():
    seeding = {t["hashString"]: t for t in torrents(sandbox.ip("seeder"), "percentDone")}
    rows = catalogue()
    assert rows and {r["infohash"] for r in rows} <= set(seeding)
    assert all(seeding[r["infohash"]]["percentDone"] == 1 for r in rows)


def test_a_followed_film_downloads_from_the_seeder_and_the_item_is_seeded(owner):
    releases = {r["infohash"]: r for r in catalogue() if r["tmdb"] == FILM["tmdb"]}
    assert len(releases) >= 5  # the film under several release names
    clean(owner, set(releases))
    connect(owner)

    # TMDb (the catalogue) supplies the film's facts: only its number is given.
    follow = owner.post("/api/follows", {"tmdb": FILM["tmdb"], "auto": True, "upgrade": False})
    assert follow["state"] == "waiting" and follow["title"] == FILM["title"]
    assert follow["year"] == FILM["year"] and follow["release_date"] == FILM["release_date"]
    # The search finds a verified release and, the follow being automatic, sends it itself.
    searched = owner.post(f"/api/follows/{follow['id']}/search")
    assert searched["state"] == "sent", searched
    found = searched["sent"]
    assert found["hash"] in releases and found["verified"] is True and found["auto"] is True
    assert found["name"] == releases[found["hash"]]["name"]
    assert searched["candidates"] == len(releases)
    assert [r["state"] for r in owner.get("/api/follows")["follows"]] == ["sent"]

    # The client downloads it peer to peer from the seeder, over the sandbox network.
    host = sandbox.ip("transmission")
    end = time.monotonic() + WAIT
    state: dict = {}
    while time.monotonic() < end:
        mine = [t for t in torrents(host, "percentDone", "peersConnected", "downloadDir")
                if t["hashString"] == found["hash"]]  # fmt: skip
        state = mine[0] if mine else {}
        if state.get("percentDone") == 1:
            break
        time.sleep(1)
    assert state.get("percentDone") == 1, f"the client never finished: {state}"
    assert state["downloadDir"] == ENV["TL_REL_DOWNLOAD_CLIENT"]

    data = Path(ENV["TL_REL_DATA"])
    release = releases[found["hash"]]
    for name in release["files"]:
        downloaded = data / "data" / "complete" / release["name"] / name
        source = data / "seeder" / "complete" / release["name"] / name
        assert downloaded.is_file() and digest(downloaded) == digest(source), name
        assert downloaded.stat().st_ino != source.stat().st_ino  # a real copy over the network

    # Peer to peer: the seeder uploaded the release's bytes, there is no other source.
    seeder = sandbox.ip("seeder")
    uploaded = {t["hashString"]: t["uploadedEver"] for t in torrents(seeder, "uploadedEver")}
    assert uploaded[found["hash"]] >= release["size"]

    # The item shows Seeded in its library.
    scan = owner.post("/api/jobs", {"kind": "scan"})
    assert owner.job(scan["id"])["status"] == "completed"
    rows = owner.get("/api/library", params={"q": FILM["title"]})["rows"]
    assert [r["state"] for r in rows] == ["seeded"], rows
    assert rows[0]["path"] == f"/data/complete/{release['name']}"

    evidence(
        "follow-film-seeded",
        owner,
        follow=owner.get("/api/follows"),
        library=rows,
        queue=owner.get("/api/queue"),
    )
    indexer = indexer_requests()
    assert any(f"tmdbid={FILM['tmdb']}" in x["path"] for x in indexer)
    fetched = [x for x in indexer if x["path"].split("?")[0] == f"/dl/{found['hash']}.torrent"]
    assert [x["status"] for x in fetched][-1:] == [200]


# -- Metadata: the catalogue and the allowlist proxy (#301) ---------------------------------


def proxy_rows() -> list[dict[str, str]]:
    return [r for r in sandbox.proxy_log() if float(r["time"]) >= STARTED]


def through_proxy(url: str, **kwargs) -> httpx.Response:  # type: ignore[no-untyped-def]
    """A request from the host, through the sandbox proxy (it accepts the sandbox's own subnet)."""
    with httpx.Client(proxy=ENV["TL_REL_PROXY"], timeout=30, **kwargs) as http:
        return http.get(url)


def allowed(host: str) -> bool:
    names = (*sandbox.PROXY_ALLOWED, *sandbox.PROXY_INTERNAL)
    return any(host == n or (n.startswith(".") and host.endswith(n)) for n in names)


def test_the_proxy_refuses_and_logs_a_host_outside_its_allowlist():
    assert through_proxy("http://example.com/").status_code == 403
    with pytest.raises(httpx.ProxyError):  # an https tunnel to it is refused too
        through_proxy("https://example.org/")
    refused = [r for r in proxy_rows() if sandbox.refused(r)]
    assert {r["host"] for r in refused} >= {"example.com", "example.org"}
    assert {r["method"] for r in refused} >= {"GET", "CONNECT"}


def test_the_proxy_never_reaches_a_sandbox_name_outside_the_sandbox():
    # `tlrel-*` and the catalogue's names are allowed only when they resolve inside the sandbox.
    conf = (Path(ENV["TL_REL_DATA"]) / "proxy" / "squid.conf").read_text()
    assert "acl sandbox_addresses dst" in conf
    assert "http_access allow sandbox_hosts sandbox_addresses web_ports" in conf
    assert "http_access allow all" not in conf.splitlines()


def test_musicbrainz_answers_through_the_proxy():
    from torrentlinker import net
    from torrentlinker.musicbrainz import MusicBrainz

    net.configure(ENV["TL_REL_PROXY"])
    try:
        artists = MusicBrainz().search("The Beatles", "artist")  # one request, paced by the client
    except httpx.ConnectError as error:
        pytest.skip(f"MusicBrainz closed the TLS handshake before any answer: {error}")
    finally:
        net.configure(None)
    assert artists and all(row["mbid"] for row in artists)
    assert "musicbrainz.org" in {r["host"] for r in proxy_rows() if not sandbox.refused(r)}


def test_open_library_answers_through_the_proxy():
    from torrentlinker import net
    from torrentlinker.musicbrainz import USER_AGENT

    net.configure(ENV["TL_REL_PROXY"])
    try:
        with net.client(timeout=30, headers={"User-Agent": USER_AGENT}) as http:
            books = http.get(
                "https://openlibrary.org/search.json",
                params={"q": "the hobbit", "limit": "1", "fields": "key,title"},
            )
    finally:
        net.configure(None)
    assert books.status_code == 200 and books.json()["docs"]
    assert "openlibrary.org" in {r["host"] for r in proxy_rows() if not sandbox.refused(r)}


def test_torrentlinker_identifies_a_film_and_a_series_through_the_catalogue_over_https(owner):
    connect(owner)
    owner.post("/api/settings/test/tmdb", {"value": {}})  # the sandbox CA is trusted: no TLS error
    for row in owner.get("/api/follows")["follows"]:
        owner.call("DELETE", f"/api/follows/{row['id']}")
    for row in owner.get("/api/follows/series")["follows"]:
        owner.call("DELETE", f"/api/follows/series/{row['id']}")
    mark = len(catalogue_log())

    film = owner.post("/api/follows", {"tmdb": "19"})  # Metropolis: only its number is given
    assert (film["title"], film["year"]) == ("Metropolis", "1927")
    # The poster comes from image.tmdb.org through the proxy, as the Search results' do. TMDb
    # serves any file name here; a new one each run, as the app keeps posters it has fetched.
    assert film["poster"].endswith("/metropolis.png")
    url = f"https://image.tmdb.org/t/p/w500/metropolis-{int(STARTED)}.png"
    poster = owner.call("GET", "/api/poster", params={"url": url})
    assert poster.status_code == 200 and poster.content[:4] == b"\x89PNG"

    series = owner.post("/api/follows/series", {"tvdb": "7000001"})  # by TVDB id, through find
    assert (series["tmdb"], series["title"]) == ("90001", "The Lighthouse Keepers")
    owner.call("DELETE", f"/api/follows/{film['id']}")
    owner.call("DELETE", f"/api/follows/series/{series['id']}")

    seen = catalogue_log()[mark:]
    routes = {x["route"] for x in seen}
    assert {"movie", "find", "tv", "image"} <= routes, routes
    assert all(x["status"] == 200 for x in seen)
    # Every one of these came from the proxy: TorrentLinker's own proxy setting is in force.
    assert {x["client"] for x in seen} == {sandbox.ip("proxy")}
    assert any(x["path"].startswith("/3/find/7000001") for x in seen)


def test_a_series_tmdb_cannot_match_is_never_followed_by_title(owner):
    connect(owner)
    mark = len(catalogue_log())
    answer = owner.call("POST", "/api/follows/series", json={"tvdb": "7000099", "title": "x"})
    assert 400 <= answer.status_code < 500 and "does not identify" in answer.text
    seen = catalogue_log()[mark:]
    assert [x["route"] for x in seen] == ["find"] and seen[0]["status"] == 200
    assert not [r for r in owner.get("/api/follows/series")["follows"] if r["tvdb"] == "7000099"]


def test_an_unknown_id_is_a_404_and_the_follow_is_refused(owner):
    connect(owner)
    mark = len(catalogue_log())
    answer = owner.call("POST", "/api/follows", json={"tmdb": "999999"})
    assert 400 <= answer.status_code < 500
    assert [(x["route"], x["status"]) for x in catalogue_log()[mark:]] == [("movie", 404)]


def test_a_rate_limit_is_met_with_one_request_and_nothing_is_sent(owner):
    connect(owner)
    before = {t["hashString"] for t in torrents(sandbox.ip("transmission"))}
    mark = len(catalogue_log())
    catalogue_mode({"mode": "rate_limit", "retry_after": 30})
    answer = owner.call("POST", "/api/follows", json={"tmdb": "10331", "auto": True})
    assert 400 <= answer.status_code < 500  # no facts: the follow is not made
    time.sleep(3)  # a retry loop would show here
    seen = catalogue_log()[mark:]
    assert [(x["route"], x["status"], x["mode"]) for x in seen] == [("movie", 429, "rate_limit")]
    assert {t["hashString"] for t in torrents(sandbox.ip("transmission"))} == before
    assert not [r for r in owner.get("/api/follows")["follows"] if r["tmdb"] == "10331"]


def test_a_wrong_key_is_refused_and_a_slow_answer_is_waited_for(owner):
    connect(owner)
    mark = len(catalogue_log())
    catalogue_mode({"mode": "unauthorized", "count": 1})
    refused = owner.call("POST", "/api/settings/test/tmdb", json={"value": {}})
    assert refused.status_code >= 400 and "refused the API key" in refused.text
    catalogue_mode({"mode": "slow", "delay": 2, "count": 1})
    started = time.monotonic()
    owner.post("/api/settings/test/tmdb", {"value": {}})
    assert time.monotonic() - started >= 2
    seen = catalogue_log()[mark:]
    assert [(x["status"], x["mode"]) for x in seen] == [(401, "unauthorized"), (200, "slow")]


def test_the_catalogue_contract_no_request_reached_a_route_it_does_not_serve():
    log = catalogue_log()
    assert log, "TorrentLinker made no TMDb request in this run"
    unserved = [x for x in log if x["route"] is None]
    assert unserved == [], (
        f"routes TorrentLinker called that the catalogue does not serve: {unserved}"
    )


def test_the_proxy_log_shows_no_other_allowed_host():
    rows = proxy_rows()
    assert rows
    permitted = {r["host"] for r in rows if not sandbox.refused(r)}
    assert permitted and all(allowed(h) for h in permitted), sorted(permitted)
    for row in rows:
        if sandbox.refused(row):
            assert not allowed(row["host"]), row  # a refusal is only ever for an unlisted host
    folder = Path(ENV["TL_REL_EVIDENCE"]) / "metadata"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "proxy-access.json").write_text(json.dumps(rows, indent=1), encoding="utf-8")
    (folder / "catalogue-http.jsonl").write_text(
        "".join(json.dumps(x) + "\n" for x in catalogue_log()), encoding="utf-8"
    )
