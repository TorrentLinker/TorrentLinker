"""The Sonarr/Radarr dry run against real Sonarr, Radarr and Transmission containers on the
topology of #236. Opt-in, run locally before a release, never in CI.

The topology (`scripts/arr_sandbox.py`): two disks (two directories standing in,
`extdrivemovies` and `extdrive`), five libraries (Movies and Kids animes for Radarr; Kids TV Show,
Manga animes and TV Shows for Sonarr), three of them fed from one category folder
(`complete/tv-sonarr`), files imported by hardlink and files imported by copy by the real apps,
one film moved into place (the torrent's file IS the library file: a Docker alias), and the
titles a dry run must count apart: a wanted film, an unmonitored one, one whose root nothing
proves, an excluded series, a daily one, one TMDb cannot translate. The containers sit on an
internal Docker network with no Internet: the apps cannot fetch metadata, so the sandbox writes
their titles into their databases and lets each app import the downloads itself (a ManualImport
command, which needs no network).

    base=/storage/claude/torrentlinker/tmp/backlog-20261212/arr-live
    docker network create --internal tl-backlog-net
    python scripts/arr_sandbox.py up $base radarr sonarr transmission
    python scripts/arr_sandbox.py seed $base
    export $(python scripts/arr_sandbox.py env $base)
    pytest tests/test_arr_live_docker.py
    python scripts/arr_sandbox.py down $base

The live test uses TL_ARR_DATA, TL_ARR_RADARR(_KEY), TL_ARR_SONARR(_KEY), TL_ARR_TRANSMISSION.
With those unset, only the fake twin runs. Nothing here reaches the user's own clients (8080,
8112, 9091) and the test only reads from the containers.
"""

from __future__ import annotations

import importlib.util
import os
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest

from torrentlinker.arr_preview import preview
from torrentlinker.arr_sources import ArrSource
from torrentlinker.domain import Torrent
from torrentlinker.paths import PathMapping
from torrentlinker.transmission import TransmissionApi

SPEC = importlib.util.spec_from_file_location(
    "arr_sandbox", Path(__file__).parents[1] / "scripts" / "arr_sandbox.py"
)
assert SPEC and SPEC.loader
sandbox = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(sandbox)

ENV = {
    name: os.environ.get(name, "")
    for name in (
        "TL_ARR_DATA",
        "TL_ARR_RADARR",
        "TL_ARR_RADARR_KEY",
        "TL_ARR_SONARR",
        "TL_ARR_SONARR_KEY",
        "TL_ARR_TRANSMISSION",
    )
}
LIVE = all(ENV.values())

TOPOLOGY = [row for row in sandbox.TOPOLOGY if row[0] in ("radarr", "sonarr")]
DISKS = sandbox.DISKS
FILE_SIZE = sandbox.FILE_SIZE
# What the dry run reports per kind and bucket, for the titles and files above: the same for the
# fake twin and for the live containers. Queue, profiles and clients differ between instances.
EXPECTED = {
    "radarr": Counter(
        {
            ("movie", "imported"): 3,
            ("moviefile", "imported"): 3,
            ("movie", "skipped"): 3,  # a wanted film, an unmonitored one, one in an unproven root
            ("moviefile", "skipped"): 1,  # the file of the film in the unproven root
        }
    ),
    "sonarr": Counter(
        {
            ("series", "imported"): 3,
            ("episodefile", "imported"): 3,
            ("series", "skipped"): 2,  # a wanted series, an excluded one
            ("series", "conflicted"): 1,  # a TVDB id TMDb cannot translate
            ("series", "unsupported"): 1,  # a daily series
        }
    ),
}
RELATIONS = {
    "radarr": {"hardlink", "independent_copy", "docker_path_alias"},
    "sonarr": {"hardlink", "independent_copy"},
}
KINDS = {"movie", "moviefile", "series", "episodefile"}


def counts(result: dict) -> Counter:
    return Counter(
        (r["kind"], bucket)
        for bucket, rows in result["records"].items()
        for r in rows
        if r["kind"] in KINDS
    )


def relations(result: dict) -> set[str]:
    return {r["proof"]["relationship"] for r in result["roots"] if r["proof"]}


def the_setup(disks: list[Path], client) -> SimpleNamespace:  # type: ignore[no-untyped-def]
    profile = SimpleNamespace(id="transmission")
    settings = SimpleNamespace(
        library_folders=[],
        client_profiles=[profile],
        usenet_clients=[],
        path_mappings=[PathMapping(str(d), "/client/" + d.name) for d in disks],
    )

    def validate(value: str, directory: bool = False) -> Path:
        result = Path(value).resolve(strict=True)
        assert any(result.is_relative_to(d) for d in disks)
        return result

    return SimpleNamespace(
        roots=disks,
        settings=settings,
        secrets={},
        for_client=lambda _: SimpleNamespace(settings=settings, client=lambda: client),
        path_under_root=validate,
    )


class Inventory:
    """The fake twin of a live instance: the topology as Radarr and Sonarr report it."""

    def __init__(self, app: str, resources: dict) -> None:
        self.app, self.resources = app, resources

    def status(self, app: str) -> dict:
        return {"app": app, "version": "0", "instance_name": "Fake"}

    def request(self, method: str, resource: str, **params: int):  # type: ignore[no-untyped-def]
        assert method == "GET"
        records = self.resources[resource]
        if resource in {"history", "queue"}:
            size, page = params["pageSize"], params["page"]
            return {"totalRecords": len(records), "records": records[(page - 1) * size :][:size]}
        return [r for r in records if all(r.get(k) == v for k, v in params.items())]


class Client:
    def __init__(self, torrents: list[Torrent]) -> None:
        self.inventory = torrents

    def torrents(self, *, with_files: bool) -> list[Torrent]:
        return self.inventory

    def files(self, hash: str) -> dict[str, int]:
        return next(t.files for t in self.inventory if t.hash == hash)


def fake_instance(tmp_path: Path, app: str) -> tuple[SimpleNamespace, Inventory]:
    disks = [tmp_path / name for name in DISKS]
    movies = app == "radarr"
    resources: dict = {
        "rootfolder": [], "history": [], "queue": [], "downloadclient": [],
        "qualityprofile": [], "customformat": [], "movie": [], "moviefile": [],
        "series": [], "episode": [], "episodefile": [], "importlistexclusion": [],
        "exclusions": [],
    }  # fmt: skip
    torrents = []
    roots: set[str] = set()
    for number, (kind, disk, library, category, linked, title, ident) in enumerate(TOPOLOGY, 1):
        if kind != app:
            continue
        local = tmp_path / disk
        remote = f"/data/{disk}/{library}"
        folder = sandbox.folder(number, title)
        name = sandbox.file_name(app, title)
        season = "" if movies else "Season 01"
        file = local / library / folder / season / name
        file.parent.mkdir(parents=True)
        file.write_bytes(bytes([number]) * FILE_SIZE)
        if category is None:  # moved: the torrent's file is the library file
            save, rel = Path("/client") / disk / library, f"{folder}/{name}"
        else:
            download = local / "complete" / category / folder / name
            download.parent.mkdir(parents=True, exist_ok=True)
            if linked:
                os.link(file, download)
            else:
                download.write_bytes(file.read_bytes())
            save, rel = Path("/client") / disk / "complete" / category, f"{folder}/{name}"
        if remote not in roots:
            resources["rootfolder"].append({"id": len(roots) + 1, "path": remote})
            roots.add(remote)
        path = f"{remote}/{folder}/{season + '/' if season else ''}{name}"
        hash_ = f"{number:038d}ab"
        event = {
            "id": number, "eventType": "downloadFolderImported", "downloadId": hash_.upper(),
            "data": {"importedPath": path},
        }  # fmt: skip
        if movies:
            resources["movie"].append(
                {"id": number, "title": title, "tmdbId": ident, "monitored": True,
                 "path": f"{remote}/{folder}"}
            )  # fmt: skip
            resources["moviefile"].append(
                {"id": number + 20, "movieId": number, "path": path, "size": FILE_SIZE}
            )
            event["movieId"] = number
        else:
            resources["series"].append(
                {"id": number, "title": title, "tvdbId": ident, "tmdbId": ident + 1000,
                 "monitored": True, "path": f"{remote}/{folder}", "seasons": []}
            )  # fmt: skip
            resources["episodefile"].append(
                {"id": number + 20, "seriesId": number, "path": path, "size": FILE_SIZE}
            )
            event["seriesId"] = number
        resources["history"].append(event)
        torrents.append(Torrent(hash_, title, save, {rel: FILE_SIZE}))
    if movies:
        # A wanted film, an unmonitored one, and one in a root nothing proves (a file, no history).
        for id_, title, tmdb, monitored in (
            (10, "Dune", 438631, True),
            (11, "Part Two", 693134, False),
        ):
            resources["movie"].append(
                {"id": id_, "title": title, "tmdbId": tmdb, "monitored": monitored,
                 "path": f"/data/extdrivemovies/Movies/{title}"}
            )  # fmt: skip
        orphan = tmp_path / "extdrive" / "Orphans" / "Heat (1995)"
        orphan.mkdir(parents=True)
        (orphan / "Heat.mkv").write_bytes(b"h" * FILE_SIZE)
        resources["rootfolder"].append({"id": 99, "path": "/data/extdrive/Orphans"})
        resources["movie"].append(
            {"id": 12, "title": "Heat", "tmdbId": 949, "monitored": True,
             "path": "/data/extdrive/Orphans/Heat (1995)"}
        )  # fmt: skip
        resources["moviefile"].append(
            {"id": 40, "movieId": 12, "path": "/data/extdrive/Orphans/Heat (1995)/Heat.mkv",
             "size": FILE_SIZE}
        )  # fmt: skip
    else:
        base = {"monitored": True, "seasons": [], "seriesType": "standard"}
        resources["series"] += [
            {**base, "id": 10, "title": "Severance", "tvdbId": 371980, "tmdbId": 95396,
             "path": "/data/extdrive/TV Shows/Severance"},
            {**base, "id": 11, "title": "The Daily Show", "tvdbId": 71256, "tmdbId": 2224,
             "seriesType": "daily", "path": "/data/extdrive/TV Shows/Daily"},
            {**base, "id": 12, "title": "Obscure Show", "tvdbId": 999001, "tmdbId": 0,
             "path": "/data/extdrive/TV Shows/Obscure"},
            {**base, "id": 13, "title": "Game of Thrones", "tvdbId": 121361, "tmdbId": 1399,
             "path": "/data/extdrive/TV Shows/Game of Thrones"},
        ]  # fmt: skip
        resources["importlistexclusion"].append({"id": 1, "tvdbId": 121361, "title": "GoT"})
    return the_setup(disks, Client(torrents)), Inventory(app, resources)


@pytest.mark.parametrize("app", ["radarr", "sonarr"])
def test_the_fake_twin_reports_the_counts_the_live_containers_must_report(tmp_path, app):
    setup, source = fake_instance(tmp_path, app)
    result = preview(setup, source, app)
    assert counts(result) == EXPECTED[app]
    assert relations(result) == RELATIONS[app]


@pytest.fixture
def data() -> Path:
    if not LIVE:
        pytest.skip(
            "set TL_ARR_DATA, TL_ARR_RADARR(_KEY), TL_ARR_SONARR(_KEY), TL_ARR_TRANSMISSION"
        )
    return Path(ENV["TL_ARR_DATA"])


@pytest.mark.parametrize("app", ["radarr", "sonarr"])
def test_the_dry_run_on_live_containers_gives_the_fake_twins_counts(app, data):
    transmission = TransmissionApi(ENV["TL_ARR_TRANSMISSION"])
    # Another live test may have restored an app: its address and key are read now.
    live_env = {k: os.environ[k] for k in ENV if k in os.environ}
    disks = [data / name for name in DISKS]
    setup = the_setup(disks, transmission)
    before = sorted((p, p.stat().st_ino) for d in disks for p in d.rglob("*.mkv"))
    source = ArrSource(live_env[f"TL_ARR_{app.upper()}"], live_env[f"TL_ARR_{app.upper()}_KEY"])
    result = preview(setup, source, app)
    assert counts(result) == EXPECTED[app], result["records"]
    assert relations(result) == RELATIONS[app]
    assert sorted((p, p.stat().st_ino) for d in disks for p in d.rglob("*.mkv")) == before
