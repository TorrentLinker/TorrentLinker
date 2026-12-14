"""Import Sonarr in one click (#259, ADR-0036), at the web API seam.

A fake Sonarr answers at the network edge, as the fake Radarr of test_arr_import does, and fails
the test on any write it was not told to accept. #236's topology is modelled with three TV root
folders (kids, adult, anime) that share one download folder. qBittorrent, TMDb and the Indexers are
the fakes of the follows tests: nothing here reaches a real client, Sonarr, Radarr or tracker."""

# ruff: noqa: F811
from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from tests.file_features import FILES_ON
from tests.test_arr_import import (  # noqa: F401
    DUNE,
    FURIOSA,
    SIZE,
    radarr,
)
from tests.test_arr_import import run as run_radarr
from tests.test_follows import world  # noqa: F401
from torrentlinker import net
from torrentlinker.arr_import import PROBE_EVERY, STOPPED_AFTER
from torrentlinker.domain import Torrent

URL = "http://sonarr.test"
KEY = "disposable-sonarr-key"
SEVERANCE, BLUEY, MONSTER, WAITING, UNWATCHED = "95396", "82728", "225634", "99001", "99002"
PENDING = "4" * 40
KIDS, ADULT, ANIME = "tv-kids", "tv-adult", "tv-anime"
EPISODE = "{Series Title} - S{season:00}E{episode:00} - {Episode Title}"
HASHES = {KIDS: "1" * 40, ADULT: "2" * 40, ANIME: "3" * 40}


class Sonarr:
    """The instance: GETs answer, one PUT is accepted when the Owner allowed it."""

    def __init__(self):
        self.up, self.allow_write = True, False
        self.unexpected: list[str] = []
        self.writes: list[tuple[str, dict]] = []
        self.requests: list[tuple[str, str]] = []
        self.clients = [
            {
                "id": 1, "name": "qBittorrent", "enable": True, "protocol": "torrent",
                "implementation": "QBittorrent",
                "fields": [{"name": "tvCategory", "value": "sonarr"}],
            },
        ]  # fmt: skip
        self.resources: dict = {
            "system/status": {
                "appName": "Sonarr", "version": "4.0.9.2244", "instanceName": "Sonarr",
                "isDocker": True, "appData": "/config", "osName": "debian",
            },
            "rootfolder": [
                {"id": i, "path": f"/data/{n}"} for i, n in enumerate((KIDS, ADULT, ANIME), 1)
            ],
            "series": [], "episode": [], "episodefile": [], "history": [], "queue": [],
            "downloadclient": self.clients,
            "qualityprofile": [{"id": 1, "name": "HD", "upgradeAllowed": True, "cutoff": 7}],
            "customformat": [],
            "importlistexclusion": [
                {"id": 1, "tvdbId": 111, "title": "Rejected show"},
                {"id": 2, "tvdbId": 222, "title": "Unknown show"},
            ],
            "config/mediamanagement": {"copyUsingHardlinks": True},
            "config/naming": {
                "renameEpisodes": True,
                "seriesFolderFormat": "{Series Title}",
                "seasonFolderFormat": "Season {season:00}",
                "standardEpisodeFormat": EPISODE,
            },
        }  # fmt: skip

    def handler(self, request: httpx.Request) -> httpx.Response:
        if not self.up:
            raise httpx.ConnectError("refused")
        resource = request.url.path.removeprefix("/api/v3/")
        self.requests.append((request.method, resource))
        if request.method == "PUT" and resource == "downloadclient/1" and self.allow_write:
            body = json.loads(request.content)
            assert body == {**self.clients[0], "enable": False}
            self.clients[0]["enable"] = False
            self.writes.append((resource, body))
            return httpx.Response(202, json=body)
        if request.method != "GET" or resource not in self.resources:
            self.unexpected.append(f"{request.method} {resource}")
            return httpx.Response(500)
        data = self.resources[resource]
        if resource in {"history", "queue"}:
            return httpx.Response(200, json={"totalRecords": len(data), "records": data})
        if resource in {"episode", "episodefile"}:
            data = [r for r in data if str(r["seriesId"]) == request.url.params.get("seriesId")]
        return httpx.Response(200, json=data)


def show(number, title, root, tmdb, seasons, *, tvdb=None, new="none", **more):
    return {
        "id": number, "title": title, "tmdbId": int(tmdb) if tmdb else 0,
        "tvdbId": tvdb or 700 + number, "year": 2022, "path": f"/data/{root}/{title}",
        "monitored": True, "qualityProfileId": 1, "monitorNewItems": new, "seriesType": "standard",
        "seasons": [{"seasonNumber": n, "monitored": m} for n, m in seasons], **more,
    }  # fmt: skip


@pytest.fixture
def sonarr(request, monkeypatch):
    w = request.getfixturevalue("world")
    w.setup.settings.feature_choices.update(FILES_ON)  # adoption ranges what it adopts
    fake = Sonarr()
    inner = net.client  # the transport of whatever the other fakes already answer

    def route(request):
        if request.url.host == "sonarr.test":
            return fake.handler(request)
        if request.url.host == "api.themoviedb.org":  # find by TVDB id: only 111 is known
            known = [{"id": 31111}] if request.url.path.endswith("/111") else []
            return httpx.Response(200, json={"tv_results": known, "movie_results": []})
        return inner(torrent_client=True)._transport.handle_request(request)

    monkeypatch.setattr(
        net, "client", lambda **kw: httpx.Client(transport=httpx.MockTransport(route))
    )
    shows = {
        KIDS: [
            show(1, "Bluey", KIDS, BLUEY, [(0, True), (1, True)]),
            show(4, "Not yet", KIDS, WAITING, [(1, True)]),
            show(5, "Unwatched", KIDS, UNWATCHED, [(1, False)], monitored=False),
        ],
        ADULT: [
            show(2, "Severance", ADULT, SEVERANCE, [(0, False), (1, True), (2, True), (3, False)],
                 tvdb=371980, new="all"),
        ],
        ANIME: [show(3, "Monster", ANIME, MONSTER, [(1, True)])],
    }  # fmt: skip
    files, episodes, history = [], [], []
    for root, listed in shows.items():
        for entry in listed:
            (w.films / root).mkdir(exist_ok=True)
            if entry["id"] in (4, 5):
                continue
            path = f"{entry['path']}/Season 01/{entry['title']} - S01E01.mkv"
            local = w.films / root / entry["title"] / "Season 01" / Path(path).name
            local.parent.mkdir(parents=True)
            local.write_bytes(b"e" * SIZE)
            number = entry["id"]
            files.append({"id": 50 + number, "seriesId": number, "path": path, "size": SIZE})
            episodes.append(
                {"id": 100 + number, "seriesId": number, "seasonNumber": 1, "episodeNumber": 1,
                 "episodeFileId": 50 + number, "monitored": True}
            )  # fmt: skip
            history.append(
                {"id": number, "seriesId": number, "episodeId": 100 + number,
                 "eventType": "downloadFolderImported", "downloadId": HASHES[root].upper(),
                 "data": {"importedPath": path}}
            )  # fmt: skip
            w.client.by_hash[HASHES[root]] = Torrent(
                HASHES[root], entry["title"], Path("/downloads"),
                files={f"{root}/{entry['title']}/Season 01/{Path(path).name}": SIZE},
            )  # fmt: skip
    episodes.append(
        {"id": 402, "seriesId": 4, "seasonNumber": 1, "episodeNumber": 2, "monitored": True}
    )
    fake.resources.update(
        series=[e for listed in shows.values() for e in listed]
        + [{**show(6, "Daily show", KIDS, "5", [(1, True)]), "seriesType": "daily"}],
        episode=episodes, episodefile=files, history=history,
    )  # fmt: skip
    libraries = [{"path": str(w.films / n), "kind": "series"} for n in (KIDS, ADULT, ANIME)]
    w.follows.libraries = lambda: [*libraries, *films(w)]
    w.setup.secrets.update({"tmdb-api-key": "tmdb"})
    entry = {"url": URL, "api_key": KEY}
    assert w.browser.post("/api/arr/sonarr/connect", json=entry).status_code == 200
    w.sonarr, w.shows = fake, shows
    w.importer = w.app.state.arr_import
    w.clock_now = [1_000.0]
    w.importer.clock = lambda: w.clock_now[0]
    w.storage = w.importer.storage
    yield w
    assert fake.unexpected == [], "Sonarr received a write nothing allowed"


def films(w):
    """The films library, when the Radarr fixture of the same test made one."""
    return [{"path": str(w.films), "kind": "films"}] if hasattr(w, "radarr") else []


def run(w, **body):
    answer = w.browser.post("/api/arr/sonarr/import", json=body)
    assert answer.status_code == 200, answer.text
    return answer.json()


def records(w, kind="series"):
    with w.follows.lock:
        return {
            r["source_id"]: dict(r)
            for r in w.follows.db.execute(
                "SELECT * FROM arr_record WHERE source='sonarr' AND kind=?", (kind,)
            )
        }


def series_follows(w):
    answer = w.browser.get("/api/follows/series")
    assert answer.status_code == 200, answer.text
    return {f["tmdb"]: f for f in answer.json()["follows"]}


def library(w, name):
    return str(w.films / name)


def owner(w, root=ADULT, title="Severance"):
    return w.storage.owner_of(w.films / root / title)


def take_over(w):
    w.sonarr.allow_write = True
    done = run(w, confirm_disable_clients=True)
    assert done["status"] == "taken_over"
    return done


def stop(w):
    w.sonarr.up = False
    for _ in range(STOPPED_AFTER):
        w.clock_now[0] += PROBE_EVERY
        w.importer.watch()


# -- Import ----------------------------------------------------------------------------------


def test_the_three_tv_libraries_keep_their_series_after_import(sonarr):
    result = run(sonarr)
    assert result["status"] == "waiting" and result["source"] == "sonarr"
    assert sonarr.sonarr.writes == []
    found = records(sonarr)
    # Held and wanted series are records; the unmonitored one with no file, the untranslated
    # daily show and the unidentified ones are not.
    assert set(found) == {"1", "2", "3", "4"}
    assert {i: r["library"] for i, r in found.items()} == {
        "1": library(sonarr, KIDS), "4": library(sonarr, KIDS),
        "2": library(sonarr, ADULT), "3": library(sonarr, ANIME),
    }  # fmt: skip
    assert result["reasons"]["unsupported"] == {"daily_series": 1}
    assert result["reasons"]["skipped"] == {"no_file_unmonitored": 1}
    ids = json.loads(found["2"]["evidence"])["ids"]
    assert ids == {"tmdb": SEVERANCE, "tvdb": "371980"}  # TVDB kept beside TMDb
    proof = json.loads(found["2"]["evidence"])["proof"]
    assert proof["relationship"] == "docker_path_alias" and proof["download_id"] == HASHES[ADULT]
    followed = series_follows(sonarr)
    assert set(followed) == {SEVERANCE, BLUEY, MONSTER, WAITING}
    assert {f["library"] for f in followed.values()} == {
        library(sonarr, n) for n in (KIDS, ADULT, ANIME)
    }
    assert followed[SEVERANCE]["library"] == library(sonarr, ADULT)
    assert followed[BLUEY]["library"] == followed[WAITING]["library"] == library(sonarr, KIDS)
    # A completed release keeps its series' library, whichever of the three it is.
    for tmdb, name in ((SEVERANCE, ADULT), (BLUEY, KIDS), (MONSTER, ANIME)):
        assert sonarr.follows.kept_library("f" * 40, {"tmdbId": tmdb, "tmdbType": "tv"}) == library(
            sonarr, name
        )


def test_monitored_seasons_and_specials_become_per_season_follows(sonarr):
    run(sonarr)
    followed = series_follows(sonarr)
    severance, bluey = followed[SEVERANCE], followed[BLUEY]
    assert severance["seasons"] == [1, 2] and severance["specials"] is False
    assert severance["new_seasons"] is True  # monitorNewItems "all"
    api = sonarr.follows.series
    wants = lambda tmdb, n: api.followed(api._row(followed[tmdb]["id"]), n)  # noqa: E731
    assert [n for n in range(5) if wants(SEVERANCE, n)] == [1, 2, 4]  # 3 is unmonitored in Sonarr
    assert bluey["seasons"] == [1] and bluey["specials"] is True  # season 0 is monitored
    assert bluey["new_seasons"] is False
    assert [n for n in range(5) if wants(BLUEY, n)] == [0, 1]
    assert followed[SEVERANCE]["tvdb"] == "371980"
    assert severance["profile"] == "Sonarr · HD" and severance["upgrade"] is True
    assert "Sonarr · HD" in sonarr.setup.settings.release_score["profiles"]
    assert severance["baseline"] == 3  # Sonarr lists seasons up to 3: only later ones are new
    assert all(f["held_until_takeover"] and f["held_source"] == "sonarr" for f in followed.values())


def test_the_switches_follow_sonarrs_settings_and_episodes_on_air_is_ticked(sonarr):
    assert sonarr.follows.settings()["episodes"] is False
    run(sonarr)
    settings = sonarr.follows.settings()
    assert settings["episodes"] is True and settings["auto"] and settings["retry"]
    assert settings["keep_library"] and settings["upgrade"]
    assert settings["daily_gb"] >= 1_000_000 and settings["reserve_gb"] == 10
    assert sonarr.storage.link_into_library() is True
    template = f"{{Series Title}}/Season {{season:00}}/{EPISODE}"
    templates = sonarr.storage.templates()
    assert all(templates[library(sonarr, n)]["series"] == template for n in (KIDS, ADULT, ANIME))
    # Exclusions are marks, by TMDb id; one TMDb cannot translate stays conflicted.
    assert sonarr.importer.never_proposed("31111", series=True)
    assert not sonarr.importer.never_proposed("31111")  # a film of that number is another title


@pytest.mark.parametrize("available", ["at import", "after import", "unknown"])
def test_imported_season_can_score_a_pack_seen_only_in_rss(sonarr, available):
    from tests.test_follows import GB, item
    from tests.test_follows_series import SeriesTmdb

    has_counts = available == "at import"

    class SeasonFacts(SeriesTmdb):
        def details(self, tmdb_id, media_type):
            info = super().details(tmdb_id, media_type)
            info.raw["seasons"] = [
                {
                    "season_number": n,
                    "name": f"Season {n}",
                    **({"episode_count": 3} if has_counts else {}),
                }
                for n in (1, 2)
            ]
            return info

    sonarr.service.media.tmdb_client = lambda key: SeasonFacts()
    run(sonarr)
    take_over(sonarr)
    series = series_follows(sonarr)[SEVERANCE]
    identifier = series["id"]
    sonarr.browser.patch(
        f"/api/follows/series/{identifier}", json={"auto": False}
    ).raise_for_status()
    name = "Severance.S02.MULTi.1080p.WEB-DL.H265-GRP"
    infohash = "d" * 40
    sonarr.indexers.items["c411.org"] = [
        item(
            name,
            infohash,
            f"https://c411.org/file?h={infohash}",
            size=6 * GB,
            tmdb=SEVERANCE,
            category=5000,
        )
    ]
    feed = {"name": "TV", "categories": [5000], "mode": "review_only", "include_current": True}
    preview = sonarr.browser.post("/api/feeds/preview", json=feed)
    assert preview.status_code == 200, preview.text
    created = sonarr.browser.post("/api/feeds", json={"subscription": feed})
    assert created.status_code == 200, created.text
    sonarr.browser.post(f"/api/feeds/{created.json()['id']}/refresh").raise_for_status()
    has_counts = available == "after import"
    sonarr.clock.advance(7 * 3600)  # allow the follow to recheck a previously unknown count
    sonarr.follows.series.search_now(identifier)
    row = series_follows(sonarr)[SEVERANCE]
    assert any(t["release"]["hash"] == infohash for t in row["targets"]), row
    [target] = [t["release"] for t in row["targets"] if t["release"]["hash"] == infohash]
    assert target["source"] == "rss" and target["kind"] == "season"
    if available == "unknown":
        assert target.get("score") is None
    else:
        assert isinstance(target.get("score"), (int, float)), target


def test_a_series_tmdb_cannot_identify_is_never_followed_by_its_title(sonarr):
    sonarr.sonarr.resources["series"].append(show(7, "No match", KIDS, "", [(1, True)], tvdb=4242))
    result = run(sonarr)
    assert "No match" not in {r["title"] for r in records(sonarr).values()}
    assert result["reasons"]["conflicted"] == {"untranslated_tvdb_id": 2}  # it and an exclusion


def test_rerunning_updates_series_and_never_duplicates(sonarr):
    first = run(sonarr)
    follows = series_follows(sonarr)
    again = run(sonarr)
    assert again["run_id"] != first["run_id"]
    assert again["records"] == {"created": 0, "updated": 0, "unchanged": 4}
    assert series_follows(sonarr) == follows
    sonarr.sonarr.resources["series"][0]["seasons"][0]["monitored"] = False  # Bluey: no specials
    third = run(sonarr)
    assert third["records"] == {"created": 0, "updated": 1, "unchanged": 3}
    assert series_follows(sonarr)[BLUEY]["specials"] is False


# -- Takeover --------------------------------------------------------------------------------


def searches(w):
    return len(w.indexers.searched("nebula.example"))


def test_nothing_acts_on_sonarrs_files_until_it_stops_answering(sonarr):
    run(sonarr)
    assert "Sonarr" in (owner(sonarr) or "")  # Ranger, Auto and Replace share this refusal
    assert "Sonarr" in (owner(sonarr, KIDS, "Bluey") or "")
    assert "Sonarr" in (owner(sonarr, ANIME, "Monster") or "")
    followed = series_follows(sonarr)
    assert all(f["held_until_takeover"] for f in followed.values())
    assert sonarr.follows.series.tick() == 0 and searches(sonarr) == 0
    for action in (sonarr.follows.series.search_now,):
        action(followed[WAITING]["id"])  # a search of a held follow does nothing
    assert searches(sonarr) == 0 and sonarr.client.downloads == []
    with pytest.raises(ValueError, match="Sonarr"):
        sonarr.follows.series.validate(followed[WAITING]["id"], "s1")
    clock = sonarr.clock_now
    sonarr.sonarr.up = False
    for _ in range(STOPPED_AFTER - 1):
        clock[0] += PROBE_EVERY
        sonarr.importer.watch()
        assert "Sonarr" in (owner(sonarr) or "")  # a hiccup is not a stop
    clock[0] += PROBE_EVERY
    sonarr.importer.watch()
    assert owner(sonarr) is None
    status = sonarr.browser.get("/api/arr/sonarr/import").json()
    assert status["status"] == "taken_over" and status["takeover"]["how"] == "stopped"
    after = series_follows(sonarr)
    assert not any(f["held_until_takeover"] for f in after.values())
    assert sonarr.follows.series.tick() == 4  # every series follow is read again


def test_the_confirmed_takeover_disables_sonarrs_clients_and_releases_the_holds(sonarr):
    run(sonarr)
    assert [w for w in sonarr.sonarr.writes] == []
    done = take_over(sonarr)
    assert [w[0] for w in sonarr.sonarr.writes] == ["downloadclient/1"]
    assert [m for m, _ in sonarr.sonarr.requests if m != "GET"] == ["PUT"]
    assert done["takeover"]["how"] == "confirmed" and owner(sonarr) is None
    assert done["stop_hint"] == "docker stop sonarr" or done["stop_hint"].startswith(
        "Arrêtez Sonarr"
    )
    assert not any(f["held_until_takeover"] for f in series_follows(sonarr).values())
    listed = sonarr.browser.get("/api/arr/sonarr/download-clients").json()
    assert listed == [
        {"id": 1, "name": "qBittorrent", "implementation": "QBittorrent", "enabled": False}
    ]


# -- Adoption --------------------------------------------------------------------------------


def queue_episode(w, *, progress=0.5):
    """Not yet's second episode is downloading in Sonarr's category folder."""
    name = "Not.Yet.S01E02.1080p.WEB-GRP"
    w.client.by_hash[PENDING] = Torrent(
        PENDING, name, Path("/downloads/sonarr"), files={f"{name}.mkv": SIZE},
        progress=progress, state="downloading", category="sonarr",
    )  # fmt: skip
    w.sonarr.resources["queue"].append(
        {"id": 7, "seriesId": 4, "episodeId": 402, "seasonNumber": 1, "title": name,
         "protocol": "torrent", "downloadId": PENDING.upper()}
    )  # fmt: skip
    return name


def test_a_pending_episode_is_adopted_and_lands_in_its_series_library(sonarr):
    name = queue_episode(sonarr)
    sonarr.client.by_hash["e" * 40] = Torrent(  # the Owner's own download, in the same folder
        "e" * 40, "Other.S02E01", Path("/downloads/sonarr"), files={"Other.S02E01.mkv": SIZE},
        progress=1.0, state="uploading",
    )  # fmt: skip
    waiting = run(sonarr)
    [adopted] = waiting["adopted"]
    assert adopted["release"] == name and adopted["follow"] is True and adopted["range"] is True
    assert adopted["folder"] == str(sonarr.films / "sonarr") and adopted["reason"] == "adopted"
    assert sonarr.storage.board()["roles"] == {}  # no folder got a role
    follow = series_follows(sonarr)[WAITING]
    assert [(s["hash"], s["covers"], s["adopted"]) for s in follow["sent"]] == [
        (PENDING, [[1, 2]], True)
    ]  # S01E02 counts as sent: it is not searched again, nor taken as a pack
    ranged: list[list[dict]] = []
    sonarr.app.state.auto_tidy.enqueue = lambda label, actor, rows: ranged.append(rows)
    done = Torrent(
        PENDING, name, Path("/downloads/sonarr"), files={f"{name}.mkv": SIZE},
        progress=1.0, state="uploading", category="sonarr",
    )  # fmt: skip
    sonarr.client.by_hash[PENDING] = done  # it completes before the takeover
    sonarr.clock_now[0] += 120
    sonarr.importer.watch()
    assert ranged == []  # Sonarr still owns it
    take_over(sonarr)
    sonarr.clock_now[0] += 120
    sonarr.importer.watch()
    [[row]] = ranged  # that torrent only, not the other one in the same folder
    assert row["top"] == str(sonarr.films / "sonarr" / f"{name}.mkv")
    assert row["keep"] == library(sonarr, KIDS)  # the series' library, as Sonarr would have chosen
    sonarr.clock_now[0] += 120
    sonarr.importer.watch()
    assert len(ranged) == 1  # once per torrent


def test_a_season_pack_in_the_queue_is_one_adoption_covering_the_season(sonarr):
    queue_episode(sonarr)
    sonarr.sonarr.resources["episode"].append(
        {"id": 403, "seriesId": 4, "seasonNumber": 1, "episodeNumber": 3, "monitored": True}
    )
    sonarr.sonarr.resources["queue"].append(
        {**sonarr.sonarr.resources["queue"][0], "id": 8, "episodeId": 403}
    )
    [adopted] = run(sonarr)["adopted"]
    assert adopted["range"] is True
    follow = series_follows(sonarr)[WAITING]
    assert [s["covers"] for s in follow["sent"]] == [[[1, 0]]]


# -- Rollback --------------------------------------------------------------------------------


def rollback(w, run_id):
    answer = w.browser.post(f"/api/arr/sonarr/import/{run_id}/rollback")
    assert answer.status_code == 200, answer.text
    return answer.json()


def test_a_rollback_before_takeover_removes_series_follows_and_switches(sonarr):
    queue_episode(sonarr)
    before = sonarr.follows.settings()
    done = run(sonarr)
    result = rollback(sonarr, done["run_id"])
    assert not result["taken_over"] and result["kept"] == []
    assert {r["kind"] for r in result["removed"]} >= {"series", "adoption", "profile"}
    assert series_follows(sonarr) == {} and records(sonarr) == {}
    assert sonarr.follows.settings() == before
    assert sonarr.storage.templates() == {} or all(
        "series" not in t for t in sonarr.storage.templates().values()
    )
    assert "Sonarr · HD" not in sonarr.setup.settings.release_score.get("profiles", {})
    assert sonarr.follows.kept_library("f" * 40, {"tmdbId": BLUEY, "tmdbType": "tv"}) == ""
    assert sonarr.browser.get("/api/arr/sonarr/import").json()["status"] == "rolled_back"


def test_a_rollback_after_takeover_keeps_a_series_follow_the_owner_changed(sonarr):
    done = run(sonarr)
    take_over(sonarr)
    followed = series_follows(sonarr)
    changed = sonarr.browser.patch(
        f"/api/follows/series/{followed[SEVERANCE]['id']}", json={"delay": 360}
    )
    assert changed.status_code == 200, changed.text
    result = rollback(sonarr, done["run_id"])
    assert result["taken_over"] is True
    [kept] = [k for k in result["kept"] if k["kind"] == "series"]
    assert kept["title"] == "Severance" and kept["reason"] == "changed_since"
    assert kept["fields"] == ["delay"]
    assert set(series_follows(sonarr)) == {SEVERANCE}  # the others were left as imported
    assert "Severance" in {r["title"] for r in records(sonarr).values()} or records(sonarr) == {}
    removed = {r["title"] for r in result["removed"] if r["kind"] == "series"}
    assert removed == {"Bluey", "Monster", "Not yet"}
    assert any(
        k["kind"] == "profile" and k["reason"] == "used_by_kept_follow" for k in result["kept"]
    )
    assert "Sonarr · HD" in sonarr.setup.settings.release_score["profiles"]


# -- Radarr and Sonarr, one after the other --------------------------------------------------


def test_a_radarr_and_a_sonarr_import_in_sequence_do_not_clobber_each_other(radarr, sonarr):
    w = sonarr
    before = w.follows.settings()
    films_run = run_radarr(w)
    after_radarr = w.follows.settings()
    assert after_radarr["episodes"] is False and after_radarr["auto"] is True
    series_run = run(w)
    after_both = w.follows.settings()
    assert after_both["episodes"] is True and after_both["auto"] is True  # Radarr's stay ticked
    assert films_run["source"] == "radarr" and series_run["source"] == "sonarr"
    assert films_run["run_id"] != series_run["run_id"]
    assert w.browser.get("/api/arr/radarr/import").json()["run_id"] == films_run["run_id"]
    assert w.browser.get("/api/arr/sonarr/import").json()["run_id"] == series_run["run_id"]
    # Each run keeps its own records, follows and holds.
    assert {f["held_source"] for f in w.browser.get("/api/follows").json()["follows"]} == {"radarr"}
    assert {f["held_source"] for f in series_follows(w).values()} == {"sonarr"}
    films_follows = {f["tmdb"] for f in w.browser.get("/api/follows").json()["follows"]}
    assert films_follows == {DUNE, FURIOSA}
    templates = w.storage.templates()
    assert "film" in templates[str(w.films)] and "series" not in templates[str(w.films)]
    assert all("series" in templates[library(w, n)] for n in (KIDS, ADULT, ANIME))
    # Sonarr's run ticked what Radarr's had not; Radarr's ticked its own.
    ticked = lambda journal: {c["switch"] for c in journal["switch_changes"]}  # noqa: E731
    journals = {j["run_id"]: j for app in ("radarr", "sonarr") for j in w.importer._journals(app)}
    assert "follows.episodes" in ticked(journals[series_run["run_id"]])
    assert "follows.auto" not in ticked(journals[series_run["run_id"]])
    assert "follows.episodes" not in ticked(journals[films_run["run_id"]])
    # Rolling Sonarr back unticks its switch and leaves Radarr's.
    rollback(w, series_run["run_id"])
    left = w.follows.settings()
    assert left["episodes"] is False and left["auto"] is True and left["retry"] is True
    assert {f["tmdb"] for f in w.browser.get("/api/follows").json()["follows"]} == films_follows
    assert w.browser.get("/api/arr/radarr/import").json()["status"] == "waiting"
    assert before["episodes"] is False
