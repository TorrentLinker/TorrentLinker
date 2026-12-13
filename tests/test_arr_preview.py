import os
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

from torrentlinker.arr_preview import preview
from torrentlinker.domain import Torrent
from torrentlinker.paths import PathMapping


class Inventory:
    def __init__(self, resources):
        self.resources = resources
        self.calls = []

    def status(self, app):
        return {"app": app, "version": "7.0.1", "instance_name": "Disposable"}

    def request(self, method, resource, **params):
        self.calls.append((method, resource, params))
        assert method == "GET"
        records = self.resources[resource]
        if resource in {"history", "queue"}:
            size, page = params["pageSize"], params["page"]
            return {
                "totalRecords": len(records),
                "records": records[(page - 1) * size : page * size],
            }
        return [r for r in records if all(r.get(k) == v for k, v in params.items())]


class Client:
    def __init__(self, torrents):
        self.inventory = torrents

    def torrents(self, *, with_files):
        assert not with_files
        return self.inventory

    def files(self, h):
        return next(t.files for t in self.inventory if t.hash == h)


def test_radarr_two_disks_with_hardlink_copy_alias_and_unmapped_root(tmp_path):
    disk1, disk2 = tmp_path / "extdrivemovies", tmp_path / "extdrive"
    disks = [disk1, disk2]
    remote = [
        "/data/extdrivemovies/Movies",
        "/data/extdrive/Kids",
        "/data/extdrive/Alias",
        "/unmounted/Missing",
    ]
    roots = [{"id": i + 1, "path": r} for i, r in enumerate(remote)]
    resources = {
        "movie": [],
        "moviefile": [],
        "rootfolder": roots,
        "history": [],
        "qualityprofile": [],
        "customformat": [],
        "exclusions": [],
        "queue": [{"id": x, "protocol": "usenet"} for x in range(1, 23)],
        "downloadclient": [{"id": 1, "name": "Transmission", "fields": [{"value": "PRIVATE"}]}],
    }
    torrents = []
    for i, folder in enumerate(["Movies", "Kids", "Alias", "Missing"], 1):
        disk = disk1 if i == 1 else disk2
        src = remote[i - 1] + f"/Film {i}/Film.mkv"
        resources["movie"].append(dict(id=i, path=src.rsplit("/", 1)[0], title=folder, tmdbId=i))
        resources["moviefile"].append(dict(id=i + 20, movieId=i, path=src, size=32))
        h = f"{i:038d}ab"
        resources["history"].append(
            dict(
                id=i,
                movieId=i,
                eventType="downloadFolderImported",
                downloadId=h.upper(),
                data={"importedPath": src},
            )
        )
        if i == 4:
            continue
        library = disk / folder / f"Film {i}" / "Film.mkv"
        library.parent.mkdir(parents=True)
        library.write_bytes(bytes([i]) * 32)
        target = library if i == 3 else disk / "complete" / "radarr" / f"{i}.mkv"
        target.parent.mkdir(parents=True, exist_ok=True)
        if i == 1:
            os.link(library, target)
        if i == 2:
            target.write_bytes(library.read_bytes())
        torrents.append(
            Torrent(h, folder, Path("/client") / disk.name, {str(target.relative_to(disk)): 32})
        )

    # Snapshot files, both on-disk representations, and every simulated client registration.
    def snapshot():
        return [
            (p, p.stat().st_ino, p.read_bytes()) for p in sorted(tmp_path.rglob("*.mkv"))
        ], repr(torrents)

    def validate(value, directory=False):
        result = Path(value).resolve(strict=True)
        assert any(result.is_relative_to(d) for d in disks)
        return result

    client = Client(torrents)
    profile = SimpleNamespace(id="transmission")
    settings = SimpleNamespace(
        library_folders=[],
        client_profiles=[profile],
        path_mappings=[PathMapping(str(d), "/client/" + d.name) for d in disks],
    )
    setup = SimpleNamespace(
        roots=disks,
        settings=settings,
        for_client=lambda _: SimpleNamespace(settings=settings, client=lambda: client),
        path_under_root=validate,
    )
    before = snapshot()
    arr = Inventory(resources)
    result = preview(setup, arr, "radarr")
    assert result == preview(setup, arr, "radarr")
    assert snapshot() == before and "PRIVATE" not in repr(result)
    assert {r["proof"]["relationship"] for r in result["roots"] if r["proof"]} == {
        "hardlink",
        "independent_copy",
        "docker_path_alias",
    }
    assert [r["reason"] for r in result["records"]["skipped"]] == ["unmapped_root"] * 2
    assert result["counts"] == {
        "imported": 29,
        "skipped": 2,
        "conflicted": 0,
        "unsupported": 0,
    }  # 22 Usenet queue rows read
    assert Counter(row[1] for row in arr.calls)["moviefile"] == 8


def test_paging_and_mapping_do_not_guess_between_disks(tmp_path):
    from torrentlinker.arr_preview import pages, source_mapping

    first, second = tmp_path / "a" / "Movies", tmp_path / "b" / "Movies"
    first.mkdir(parents=True)
    second.mkdir(parents=True)
    assert source_mapping(Path("/data/Movies"), [first, second]) is None
    (first / "foreign").symlink_to(second)
    assert source_mapping(Path("/data/foreign"), [first]) is None
    assert source_mapping(Path("/data/../Movies"), [first]) is None
    source = Inventory({"history": [{"id": number} for number in range(1, 252)]})
    assert len(pages(source, "history")) == 251
    assert [params["page"] for _, _, params in source.calls] == [1, 2]


def test_sonarr_series_episode_and_file_identity(tmp_path, monkeypatch):
    import httpx

    from torrentlinker import net

    disk = tmp_path / "TV"
    source_path = "/data/TV/Anime/Special.mkv"
    local = disk / "Anime" / "Special.mkv"
    local.parent.mkdir(parents=True)
    local.write_bytes(b"fixture")
    show = {
        "id": 1,
        "path": "/data/TV/Anime",
        "tvdbId": 44,
        "seriesType": "anime",
        "title": "Anime",
        "monitored": True,
        "seasons": [{"seasonNumber": 0, "monitored": False}],
    }
    episode = {
        "id": 101,
        "seriesId": 1,
        "episodeFileId": 51,
        "episodeNumber": 2,
        "seasonNumber": 0,
        "absoluteEpisodeNumber": 14,
        "monitored": False,
    }
    remote = Inventory(
        {
            "series": [
                show,
                {**show, "id": 2, "tvdbId": 88, "title": "Same name"},
                {**show, "id": 3, "tvdbId": 55, "seriesType": "daily"},
            ],
            "episode": [episode],
            "episodefile": [{"id": 51, "seriesId": 1, "path": source_path, "size": 7}],
            "history": [
                {
                    "id": 1,
                    "seriesId": 1,
                    "episodeId": 101,
                    "eventType": "downloadFolderImported",
                    "downloadId": "AA",
                }
            ],
            "queue": [],
            "rootfolder": [{"id": 1, "path": "/data/TV"}],
            "downloadclient": [],
            "qualityprofile": [],
            "customformat": [],
            "importlistexclusion": [],
        }
    )
    lookups = []

    def tmdb(request):
        assert request.method == "GET" and request.url.params["external_source"] == "tvdb_id"
        lookups.append(request.url.path)
        results = [{"id": 711}] if request.url.path.endswith("/44") else [{"id": 12}, {"id": 13}]
        return httpx.Response(200, json={"tv_results": results, "movie_results": [{"id": 25}]})

    monkeypatch.setattr(
        net, "client", lambda **kw: httpx.Client(transport=httpx.MockTransport(tmdb))
    )
    settings = SimpleNamespace(
        client_profiles=[SimpleNamespace(id="disk")], library_folders=[], path_mappings=[]
    )
    client = Client([Torrent("aa", "Anime", disk, {"Anime/Special.mkv": 7})])
    setup = SimpleNamespace(
        roots=[disk],
        settings=settings,
        secrets={"tmdb-api-key": "demo"},
        for_client=lambda _: SimpleNamespace(settings=settings, client=lambda: client),
        path_under_root=lambda value, directory=False: Path(value).resolve(strict=True),
    )
    report = preview(setup, remote, "sonarr")
    assert lookups == ["/3/find/44", "/3/find/88"]
    imported = report["records"]["imported"]
    assert next(r for r in imported if r["kind"] == "series")["tmdb_id"] == 711
    assert next(r for r in imported if r["kind"] == "episodefile")["local_path"] == str(local)
    ep = next(r for r in imported if r["kind"] == "episode")
    assert (ep["season"], ep["absolute_number"], ep["monitored"], ep["local_path"]) == (
        0,
        14,
        False,
        str(local),
    )
    assert next(r for r in imported if r["kind"] == "season")["monitored"] is False
    assert ("series", "untranslated_tvdb_id") in {
        (r["kind"], r["reason"]) for r in report["records"]["conflicted"]
    }
    assert ("series", "daily_series") in {
        (r["kind"], r["reason"]) for r in report["records"]["unsupported"]
    }
