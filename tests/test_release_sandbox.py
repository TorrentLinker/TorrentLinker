"""The release sandbox's offline parts (#300): the media generator, the local Torznab server
(read by TorrentLinker's own Indexer client) and what `up|seed|env|down` may touch. No Docker
and no network here; the opt-in live path is tests/test_release_live.py."""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
import threading
import zipfile
from pathlib import Path

import pytest
import torf

from torrentlinker.indexer import Indexer, SearchMode, SearchQuery

SCRIPTS = Path(__file__).parents[1] / "scripts"


def load(name: str):  # type: ignore[no-untyped-def]
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    sys.path.insert(0, str(SCRIPTS))
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(SCRIPTS))
    return module


media = load("release_media")
indexer = load("release_indexer")
sandbox = load("release_sandbox")

needs_tools = pytest.mark.skipif(
    not (shutil.which("ffmpeg") and shutil.which("ffprobe") and shutil.which("7z")),
    reason="ffmpeg, ffprobe and 7z generate the test media",
)


def probe(path: Path) -> dict:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-show_chapters", "-of", "json", str(path)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return json.loads(out)


@pytest.fixture(scope="module")
def built(tmp_path_factory):  # type: ignore[no-untyped-def]
    root = tmp_path_factory.mktemp("sandbox")
    rows = media.write_catalogue(root / "media", root / "torrents", root / "releases.json")
    return root, {r["name"]: r for r in rows}


# -- The media ------------------------------------------------------------------------------


@needs_tools
def test_a_film_comes_under_several_release_names(built):
    _, rows = built
    names = [n for n, r in rows.items() if r["kind"] == "film"]
    for tag in ("720p", "1080p", "2160p", "MULTi", "VOSTFR"):
        assert any("Nosferatu.1922" in n and tag in n for n in names), tag
    assert {rows[n]["tmdb"] for n in names} == {"653"}


@needs_tools
def test_mkv_files_carry_text_subtitle_tracks(built):
    root, rows = built
    multi = next(n for n in rows if ".MULTi." in n)
    streams = probe(root / "media" / multi / rows[multi]["files"][0])["streams"]
    assert [s["codec_name"] for s in streams if s["codec_type"] == "subtitle"] == ["subrip", "ass"]


@needs_tools
def test_a_series_has_episodes_a_special_and_a_season_pack(built):
    _, rows = built
    names = list(rows)
    for episode in ("S01E01", "S01E02", "S01E03", "S00E01"):
        assert any(f"Keepers.{episode}" in n for n in names), episode
    pack = next(n for n in names if n.endswith(".S01.1080p.WEB.x264-TLREL"))
    assert len(rows[pack]["files"]) == 3


@needs_tools
def test_music_books_comics_and_audiobooks_are_real_files(built):
    root, rows = built
    flac = next(r for r in rows.values() if r["kind"] == "music")
    tags = probe(root / "media" / flac["name"] / flac["files"][0])["streams"][0]
    assert tags["codec_name"] == "flac"
    book = next(r for r in rows.values() if r["kind"] == "ebook")
    with zipfile.ZipFile(root / "media" / book["name"] / book["files"][0]) as epub:
        assert epub.namelist()[0] == "mimetype" and "content.opf" in epub.namelist()
    comic = next(r for r in rows.values() if r["kind"] == "comic")
    with zipfile.ZipFile(root / "media" / comic["name"] / comic["files"][0]) as cbz:
        assert len(cbz.namelist()) == 3
    audio = next(r for r in rows.values() if r["kind"] == "audiobook")
    info = probe(root / "media" / audio["name"] / audio["files"][0])
    assert len(info["chapters"]) == 3


@needs_tools
def test_archives_and_a_release_hiding_an_exe(built):
    root, rows = built
    zipped = next(r for n, r in rows.items() if n.endswith(".ZIP-TLREL"))
    sevenzip = next(r for n, r in rows.items() if n.endswith(".7Z-TLREL"))
    assert [Path(f).suffix for f in zipped["files"]] == [".zip"]
    assert [Path(f).suffix for f in sevenzip["files"]] == [".7z"]
    bad = next(r for r in rows.values() if r["kind"] == "bad")
    assert {Path(f).suffix for f in bad["files"]} >= {".mkv", ".exe", ".lnk"}


@needs_tools
def test_each_release_has_a_real_torrent_for_its_files(built):
    root, rows = built
    for row in rows.values():
        data = (root / "torrents" / f"{row['infohash']}.torrent").read_bytes()
        torrent = torf.Torrent.read_stream(__import__("io").BytesIO(data))
        assert str(torrent.infohash) == row["infohash"]
        assert list(torrent.trackers.flat) == [media.TRACKER]
        assert torrent.name == row["name"]
        assert sorted(str(f) for f in torrent.files) == sorted(
            f"{row['name']}/{f}" for f in row["files"]
        )
        assert row["size"] == sum(
            (root / "media" / row["name"] / f).stat().st_size for f in row["files"]
        )


@needs_tools
def test_generating_again_keeps_the_media_and_the_infohashes(built):
    root, rows = built
    again = media.write_catalogue(root / "media", root / "torrents", root / "again.json")
    assert {r["name"]: r["infohash"] for r in again} == {n: r["infohash"] for n, r in rows.items()}


# -- The local Torznab server, read by TorrentLinker's own client ---------------------------


@pytest.fixture
def served(built):
    root, rows = built
    log = root / "http.jsonl"
    log.unlink(missing_ok=True)
    server = indexer.make_server(
        root / "releases.json", root / "torrents", log, host="127.0.0.1", port=0
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_address[1]}/api"
    yield Indexer(url, indexer.API_KEY), rows, log
    server.shutdown()
    server.server_close()


@needs_tools
def test_the_indexer_answers_caps_with_movie_search_by_tmdb(served):
    client, _, _ = served
    modes = client.supported_modes()
    assert modes and "tmdbid" in modes[SearchMode.MOVIE]


@needs_tools
def test_a_tmdb_search_lists_the_films_releases_with_hash_size_and_ids(served):
    client, rows, _ = served
    found = client.search(SearchQuery(mode=SearchMode.MOVIE, tmdbid="653", limit=100), cached=False)
    assert {c.title for c in found} == {n for n, r in rows.items() if r["tmdb"] == "653"}
    first = found[0]
    assert first.infohash == rows[first.title]["infohash"]
    assert first.size == rows[first.title]["size"]
    assert first.metadata["tmdbid"] == "653" and first.seeders == 5
    assert 2040 in first.categories


@needs_tools
def test_a_text_search_needs_every_word_and_a_category_narrows_it(served):
    client, rows, _ = served
    found = client.search(SearchQuery(q="lighthouse keepers S01E02", limit=50), cached=False)
    assert [c.title for c in found] == [n for n in rows if "S01E02" in n]
    music = client.search(SearchQuery(q="sandbox quartet", categories=(3000,)), cached=False)
    assert len(music) == 1
    assert client.search(SearchQuery(q="nothing like it"), cached=False) == []


@needs_tools
def test_a_wrong_key_is_refused(served):
    client, _, _ = served
    wrong = Indexer(client.url, "wrong")
    from torrentlinker.indexer import KeyRefused

    with pytest.raises(KeyRefused):
        wrong.search(SearchQuery(q="nosferatu"), cached=False)


@needs_tools
def test_a_torrent_is_served_by_info_hash_through_torznab_get(served):
    import httpx

    client, rows, log = served
    name, row = next(iter(rows.items()))
    base = {"t": "get", "id": row["infohash"], "apikey": indexer.API_KEY}
    ok = httpx.get(client.url, params=base)
    assert ok.status_code == 200 and ok.headers["content-type"] == "application/x-bittorrent"
    assert torf.Torrent.read_stream(__import__("io").BytesIO(ok.content)).name == name
    assert httpx.get(client.url, params={**base, "id": "0" * 40}).status_code == 404
    assert httpx.get(client.url, params={**base, "apikey": "wrong"}).status_code == 401


@needs_tools
def test_the_torrent_downloads_through_the_clients_hash_check_and_every_request_is_logged(served):
    client, rows, log = served
    found = client.search(SearchQuery(mode=SearchMode.MOVIE, tmdbid="653", limit=100), cached=False)
    data = client.fetch_torrent(found[0])  # raises when the hash differs from the result's
    assert torf.Torrent.read_stream(__import__("io").BytesIO(data)).name == found[0].title
    lines = [json.loads(line) for line in log.read_text().splitlines()]
    assert [line["status"] for line in lines if line["path"].startswith("/dl/")] == [200], lines
    assert any("tmdbid=653" in line["path"] for line in lines)


@needs_tools
def test_the_catalogue_is_read_again_when_it_changes(served, built):
    client, rows, _ = served
    root, _ = built
    path = root / "releases.json"
    before = json.loads(path.read_text())
    try:
        extra = {**before[0], "name": "Nosferatu.1922.REMASTER.1080p-TLREL", "infohash": "0" * 40}
        path.write_text(json.dumps([*before, extra]))
        import os

        os.utime(path, (1, path.stat().st_mtime + 5))
        found = client.search(
            SearchQuery(mode=SearchMode.MOVIE, tmdbid="653", limit=100), cached=False
        )
        assert "Nosferatu.1922.REMASTER.1080p-TLREL" in {c.title for c in found}
    finally:
        path.write_text(json.dumps(before))


# -- What up, seed, env and down may touch --------------------------------------------------


@pytest.fixture
def docker(monkeypatch):
    """The Docker commands the script would run; none is run for real."""
    calls: list[tuple[str, ...]] = []
    answers: dict[str, str] = {}

    def run(*args: str, check: bool = True) -> str:
        calls.append(args)
        for prefix, answer in answers.items():
            if " ".join(args).startswith(prefix):
                return answer
        return ""

    monkeypatch.setattr(sandbox, "run", run)
    monkeypatch.setattr(
        sandbox.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, "log", "")
    )
    return calls, answers


@pytest.mark.parametrize("role", sandbox.ROLES)
def test_every_container_is_a_labelled_tlrel_one_on_the_internal_network(role, tmp_path):
    cmd = sandbox.command(role, tmp_path)
    assert cmd[:3] == ["docker", "run", "-d"]
    assert cmd[cmd.index("--name") + 1] == f"tlrel-{role}"
    assert cmd[cmd.index("--label") + 1] == "tl.throwaway=release-beta52"
    assert cmd[cmd.index("--network") + 1] == "tl-release-net"
    assert not {"-p", "--publish", "-P", "--network=host", "--privileged"} & set(cmd)
    for mount in (cmd[i + 1] for i, a in enumerate(cmd) if a == "-v"):
        assert mount.split(":")[0].startswith(str(tmp_path)) or mount.split(":")[0].startswith(
            str(sandbox.ROOT)
        )


def test_each_container_gets_its_own_writable_ssd_temp_and_shared_memory(docker, tmp_path):
    sandbox.prepare(tmp_path)
    for role in sandbox.ROLES:
        cmd = sandbox.command(role, tmp_path)
        mounts = [cmd[i + 1] for i, arg in enumerate(cmd) if arg == "-v"]
        for folder, target in (("tmp", "/tmp"), ("shm", "/dev/shm")):
            source = tmp_path / "runtime" / role / folder
            assert f"{source}:{target}" in mounts
            assert source.is_dir()
            assert source.stat().st_mode & 0o7777 == 0o1777


def test_up_refuses_a_preexisting_container_with_ram_backed_shared_memory(
    docker, tmp_path, monkeypatch
):
    calls, answers = docker
    monkeypatch.setattr(sandbox, "wait", lambda roles: None)
    answers["docker ps -aq"] = "previous-tracker"
    answers["docker network inspect"] = "10.9.0.0/16"
    answers["docker inspect"] = "[]"
    with pytest.raises(SystemExit, match="recreate tlrel-tracker"):
        sandbox.up(tmp_path, ["tracker"])
    assert ("docker", "start", "tlrel-tracker") not in calls


@pytest.mark.parametrize(("build", "stale"), [(False, False), (False, True), (True, True)])
def test_up_only_reuses_the_app_if_its_image_is_current(
    docker, tmp_path, monkeypatch, build, stale
):
    calls, answers = docker
    monkeypatch.setattr(sandbox, "wait", lambda roles: None)
    answers["docker ps -aq"] = "existing-app"
    answers["docker images -q"] = "short-image-id"
    answers["docker network inspect"] = "10.9.0.0/16"
    answers["docker inspect -f {{json .Mounts}}"] = json.dumps(
        [
            {"Destination": target, "Source": str(source), "Type": "bind", "RW": True}
            for target, source in sandbox.runtime_mounts(tmp_path, "tl").items()
        ]
    )
    wanted = "sha256:" + "a" * 64
    existing = "sha256:" + "b" * 64 if stale else wanted
    answers["docker inspect -f {{.Image}} tlrel-tl"] = existing
    answers["docker image inspect -f {{.Id}} " + sandbox.IMAGE] = wanted
    if stale:
        with pytest.raises(SystemExit, match="recreate tlrel-tl") as refused:
            sandbox.up(tmp_path, ["tl"], build=build)
        assert wanted in str(refused.value) and existing in str(refused.value)
    else:
        sandbox.up(tmp_path, ["tl"], build=build)
    assert (("docker", "start", "tlrel-tl") in calls) is (not stale)
    if build:
        built = next(i for i, args in enumerate(calls) if args[:2] == ("docker", "build"))
        assert built < calls.index(("docker", "image", "inspect", "-f", "{{.Id}}", sandbox.IMAGE))


def test_the_torrentlinker_container_is_the_sandbox_image_with_the_data_folder(tmp_path):
    cmd = sandbox.command("tl", tmp_path)
    assert cmd[-1] == "torrentlinker:sandbox-beta52"
    assert "TL_STORAGE_ROOTS=/data" in cmd
    assert f"{tmp_path / 'data'}:/data" in cmd


def test_up_makes_the_internal_network_labelled_and_runs_each_role_once(
    docker, tmp_path, monkeypatch
):
    calls, answers = docker
    monkeypatch.setattr(sandbox, "wait", lambda roles: None)
    answers["docker images -q"] = "image-id"  # already built
    answers["docker network inspect"] = "10.9.0.0/16"
    sandbox.up(tmp_path, [])
    network = [c for c in calls if c[:3] == ("docker", "network", "create")]
    assert network == [
        ("docker", "network", "create", "--internal", "--label", sandbox.LABEL, "tl-release-net"),
        (
            "docker",
            "network",
            "create",
            "--subnet",
            sandbox.EGRESS_SUBNET,
            "--label",
            sandbox.LABEL,
            "tl-release-egress",
        ),
    ]
    started = [c[c.index("--name") + 1] for c in calls if c[:3] == ("docker", "run", "-d")]
    assert started == [f"tlrel-{r}" for r in sandbox.ROLES]
    assert not [c for c in calls if c[:2] == ("docker", "build")]


def test_up_builds_the_image_from_this_checkout_when_missing(docker, tmp_path, monkeypatch):
    calls, answers = docker
    answers["docker network inspect"] = "10.9.0.0/16"
    monkeypatch.setattr(sandbox, "wait", lambda roles: None)
    sandbox.up(tmp_path, ["tl"])
    assert (
        "docker",
        "build",
        "--network",
        "host",
        "-t",
        "torrentlinker:sandbox-beta52",
        str(sandbox.ROOT),
    ) in calls


def test_down_removes_only_the_labelled_tlrel_containers_and_the_labelled_network(docker, tmp_path):
    calls, answers = docker
    answers["docker ps -a"] = "tlrel-tl\ntorrentlinker\ntlrel-seeder\ntlbl-radarr"
    answers["docker network ls"] = "abc123"
    sandbox.down(tmp_path)
    removed = [c[-1] for c in calls if c[:3] == ("docker", "rm", "-f")]
    assert removed == ["tlrel-tl", "tlrel-seeder"]
    assert ("docker", "network", "rm", "tl-release-net") in calls
    assert ("docker", "network", "rm", "tl-release-egress") in calls
    assert (tmp_path / "evidence" / "logs" / "tlrel-tl.log").read_text() == "log"


def test_only_the_proxy_joins_the_network_with_internet_access(docker, tmp_path, monkeypatch):
    calls, answers = docker
    monkeypatch.setattr(sandbox, "wait", lambda roles: None)
    answers["docker images -q"] = "image-id"
    answers["docker network inspect"] = "10.9.0.0/16"
    sandbox.up(tmp_path, [])
    joined = [c for c in calls if c[:3] == ("docker", "network", "connect")]
    assert [c[3:] for c in joined] == [("tl-release-egress", "tlrel-proxy")]
    for role in sandbox.ROLES:
        cmd = sandbox.command(role, tmp_path)
        assert "tl-release-egress" not in cmd  # a container starts on the internal network only
    assert (tmp_path / "proxy" / "squid.conf").read_text().startswith("http_port 3128")
    assert "acl sandbox_clients src 10.9.0.0/16" in (tmp_path / "proxy" / "squid.conf").read_text()
    assert (tmp_path / "pki" / "bundle.pem").is_file()


def test_the_catalogue_answers_the_tmdb_names_and_only_torrentlinker_trusts_its_ca(tmp_path):
    catalogue = sandbox.command("catalogue", tmp_path)
    aliases = [catalogue[i + 1] for i, a in enumerate(catalogue) if a == "--network-alias"]
    assert aliases == ["api.themoviedb.org", "image.tmdb.org"]
    assert "SSL_CERT_FILE=/pki/bundle.pem" in sandbox.command("tl", tmp_path)
    for role in sandbox.ROLES:
        if role != "tl":
            assert not [a for a in sandbox.command(role, tmp_path) if "SSL_CERT_FILE" in a]
    shipped = (sandbox.ROOT / "Dockerfile").read_text()
    assert "ca.pem" not in shipped and "release-sandbox" not in shipped  # the image is unchanged


def test_down_leaves_a_network_that_does_not_carry_the_label(docker, tmp_path):
    calls, answers = docker
    sandbox.down(tmp_path)  # the label filter finds nothing
    lookup = next(c for c in calls if c[:3] == ("docker", "network", "ls"))
    assert f"label={sandbox.LABEL}" in lookup
    assert not [c for c in calls if c[:3] == ("docker", "network", "rm")]


def test_env_names_the_addresses_the_live_test_and_torrentlinker_use(docker, tmp_path, monkeypatch):
    calls, answers = docker
    answers["docker ps -q"] = "running"
    answers["docker inspect"] = "10.9.0.2"
    values = sandbox.env(tmp_path)
    assert values["TL_REL_TL"] == "http://10.9.0.2:8787"
    assert values["TL_REL_CLIENT_FOR_TL"] == "http://tlrel-transmission:9091"
    assert values["TL_REL_INDEXER_FOR_TL"] == "http://tlrel-indexer:9117/api"
    assert values["TL_REL_DATA"] == str(tmp_path)
