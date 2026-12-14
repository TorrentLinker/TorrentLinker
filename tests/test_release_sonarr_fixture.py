"""L3 uses a private Sonarr instance with two monitored series in separate libraries."""

from __future__ import annotations

import json
import sqlite3

from tests.test_release_sandbox import load, sandbox


def test_sonarr_has_private_storage_and_no_host_ports(tmp_path):
    cmd = sandbox.command("sonarr", tmp_path, instance="series-takeover")
    assert cmd[cmd.index("--name") + 1] == "tlrel-series-takeover"
    assert cmd[cmd.index("--network") + 1] == sandbox.NETWORK
    assert sandbox.LABEL in cmd and "-p" not in cmd and "--publish" not in cmd
    assert f"{tmp_path}/config/sonarr:/config" in cmd
    assert f"{tmp_path}/data:/data" in cmd
    assert f"{tmp_path}/runtime/sonarr/tmp:/tmp" in cmd
    assert f"{tmp_path}/runtime/sonarr/shm:/dev/shm" in cmd
    assert sandbox.PROBES["sonarr"] == ("/ping", 8989)


def test_reseeding_retains_one_copy_of_each_series_and_monitors_only_season_one(tmp_path):
    fixture = load("release_sonarr")
    db = tmp_path / "sonarr.db"
    with sqlite3.connect(db) as conn:
        conn.executescript(
            "CREATE TABLE Series(Id INTEGER PRIMARY KEY, TvdbId INTEGER UNIQUE, TmdbId INTEGER,"
            " Title TEXT, Year INTEGER, Path TEXT, Seasons TEXT, Monitored INTEGER,"
            " QualityProfileId INTEGER);"
            "CREATE TABLE Episodes(Id INTEGER PRIMARY KEY, SeriesId INTEGER, SeasonNumber INTEGER,"
            " EpisodeNumber INTEGER, Title TEXT, Monitored INTEGER, EpisodeFileId INTEGER,"
            " UNIQUE(SeriesId, SeasonNumber, EpisodeNumber));"
        )
    fixture.seed_series(db, 3)
    fixture.seed_series(db, 3)
    with sqlite3.connect(db) as conn:
        shows = conn.execute(
            "SELECT TvdbId,TmdbId,Title,Year,Path,Monitored,QualityProfileId,Seasons"
            " FROM Series ORDER BY TvdbId"
        ).fetchall()
        assert [row[:-1] for row in shows] == [
            (
                7000001,
                90001,
                "The Lighthouse Keepers",
                2020,
                "/data/TV/The Lighthouse Keepers",
                1,
                3,
            ),
            (7000003, 90003, "Harbour Lights", 2019, "/data/Kids TV/Harbour Lights", 1, 3),
        ]
        for row in shows:
            assert [s["seasonNumber"] for s in json.loads(row[-1]) if s["monitored"]] == [1]
        assert conn.execute(
            "SELECT Series.TvdbId,SeasonNumber,SUM(Episodes.Monitored),COUNT(*),"
            " SUM(EpisodeFileId) FROM Episodes JOIN Series ON Series.Id=SeriesId"
            " GROUP BY Series.TvdbId,SeasonNumber ORDER BY Series.TvdbId,SeasonNumber"
        ).fetchall() == [
            (7000001, 0, 0, 1, 0),
            (7000001, 1, 3, 3, 0),
            (7000003, 1, 3, 3, 0),
            (7000003, 2, 0, 3, 0),
        ]


def test_sonarr_api_reuses_both_roots_and_one_enabled_shared_downloader():
    import httpx

    arr = load("release_arr")
    roots = []
    clients = []
    schema = {
        "implementation": "Transmission",
        "fields": [{"name": "host"}, {"name": "tvCategory"}],
    }

    def respond(request):
        route = request.url.path.removeprefix("/api/v3/")
        if request.method == "GET":
            value = {
                "rootfolder": roots,
                "downloadclient": clients,
                "downloadclient/schema": [schema],
                "qualityprofile": [{"name": "Any", "id": 3}],
            }[route]
        else:
            if request.method == "PUT":
                assert route == "downloadclient/1"
                clients[0] = json.loads(request.content)
                return httpx.Response(200, json=clients[0])
            assert request.method == "POST"
            value = {**json.loads(request.content), "id": len(clients) + 1}
            {"rootfolder": roots, "downloadclient": clients}[route].append(value)
        return httpx.Response(200, json=value)

    with httpx.Client(
        base_url="http://test/api/v3/", transport=httpx.MockTransport(respond)
    ) as api:
        for _ in range(2):
            assert (
                arr.configure_api(
                    api,
                    ("/data/TV", "/data/Kids TV"),
                    "tvCategory",
                    "release-series",
                    "series-client",
                )
                == 3
            )
        clients[0]["enable"] = False
        for field in clients[0]["fields"]:
            if field["name"] == "host":
                field["value"] = "previous-sandbox-client"
        arr.configure_api(
            api, ("/data/TV", "/data/Kids TV"), "tvCategory", "release-series", "series-client"
        )
    assert [r["path"] for r in roots] == ["/data/TV", "/data/Kids TV"]
    assert len(clients) == 1
    assert clients[0]["enable"] and clients[0]["name"] == "Release Transmission"
    assert {f["name"]: f["value"] for f in clients[0]["fields"]} == {
        "host": "tlrel-series-client",
        "tvCategory": "release-series",
    }
