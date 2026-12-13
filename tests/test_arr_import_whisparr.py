"""Import Whisparr in one click (#286, ADR-0036), at the web API seam, for both lines: v3
(Radarr-based, a `movie` per title) and v2 (Sonarr-based, an episode per scene).

A fake Whisparr answers at the network edge, under /api/v3, and fails the test on any write it
was not told to accept. StashDB, TPDB, qBittorrent and the Indexers are the fakes of the
follows tests: nothing here reaches a real client, Whisparr or tracker."""

# ruff: noqa: F811
from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from tests.test_arr_import import SIZE
from tests.test_follows import until, world  # noqa: F401
from tests.test_follows_adult import Adult, FakeIdentities
from torrentlinker import net
from torrentlinker.arr_import import PROBE_EVERY, STOPPED_AFTER
from torrentlinker.domain import Torrent

URL = "http://whisparr.test"
KEY = "disposable-whisparr-key"
SUMMER = "3f1c9d2e-5b7a-4c1e-9a52-0b6d7e8f1a23"
WINTER = "9a8b7c6d-1234-4abc-8def-0123456789ab"
HIDDEN = "11111111-2222-4333-8444-555555555555"
EXCLUDED = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
TPDB = "4242"
HASH = "7" * 40
PENDING = "8" * 40
XXX = "xxx"
FILE = "/data/xxx/Summer Nights (2022)/Summer.Nights.mkv"
CLIENT = {"id": 1, "name": "qBittorrent", "enable": True, "protocol": "torrent",
          "implementation": "QBittorrent", "fields": []}  # fmt: skip


class Whisparr:
    """The instance: GETs answer, one PUT is accepted when the Owner allowed it. `line` 3 serves
    movies, line 2 serves series with their episodes."""

    def __init__(self, line: int):
        self.line, self.up, self.allow_write = line, True, False
        self.unexpected: list[str] = []
        self.writes: list[tuple[str, dict]] = []
        self.requests: list[tuple[str, str]] = []
        self.clients = [dict(CLIENT)]
        scene = {"monitored": True, "qualityProfileId": 1, "year": 2022}
        status = {
            "appName": "Whisparr", "version": f"{line}.3.0.1234", "instanceName": "Whisparr",
            "isDocker": True, "appData": "/config", "osName": "debian",
        }  # fmt: skip
        self.resources: dict = {
            "system/status": status,
            "rootfolder": [{"id": 1, "path": "/data/xxx"}],
            "history": [
                {"id": 1, "movieId": 1, "episodeId": 101, "eventType": "downloadFolderImported",
                 "downloadId": HASH.upper(), "data": {"importedPath": FILE}},
            ],
            "queue": [],
            "downloadclient": self.clients,
            "qualityprofile": [{"id": 1, "name": "HD", "upgradeAllowed": True, "cutoff": 7}],
            "customformat": [],
            "config/mediamanagement": {"copyUsingHardlinks": True},
            "config/naming": {"renameMovies": True, "renameEpisodes": True},
        }  # fmt: skip
        exclusion = {"id": 1, "stashId": EXCLUDED, "movieTitle": "Gone"}
        if line == 3:
            self.resources.update({
                "movie": [
                    {**scene, "id": 1, "title": "Summer Nights", "stashId": SUMMER,
                     "path": "/data/xxx/Summer Nights (2022)", "hasFile": True},
                    {**scene, "id": 2, "title": "Winter Days", "foreignId": WINTER,
                     "tpdbId": TPDB, "path": "/data/xxx/Winter Days (2021)"},
                    {**scene, "id": 3, "title": "Quiet", "stashId": HIDDEN, "monitored": False,
                     "path": "/data/xxx/Quiet (2020)"},
                    {**scene, "id": 4, "title": "No identity", "path": "/data/xxx/No identity"},
                ],
                "moviefile": [{"id": 11, "movieId": 1, "path": FILE, "size": SIZE}],
                "exclusions": [exclusion, {"id": 2, "movieTitle": "Without id"}],
            })  # fmt: skip
        else:  # a studio is a series, a scene one of its episodes
            self.resources.update({
                "series": [
                    {**scene, "id": 1, "title": "Velvet Studio", "path": "/data/xxx"},
                ],
                "episode": [
                    {"id": 101, "seriesId": 1, "title": "Summer Nights", "stashId": SUMMER,
                     "monitored": True, "airDate": "2022-06-01", "episodeFileId": 11},
                    {"id": 102, "seriesId": 1, "title": "Winter Days", "foreignId": WINTER,
                     "tpdbId": TPDB, "monitored": True, "airDate": "2021-01-02",
                     "episodeFileId": 0},
                    {"id": 103, "seriesId": 1, "title": "Quiet", "stashId": HIDDEN,
                     "monitored": False, "airDate": "2020-05-05", "episodeFileId": 0},
                    {"id": 104, "seriesId": 1, "title": "No identity", "monitored": True,
                     "airDate": "2019-01-01", "episodeFileId": 0},
                ],
                "episodefile": [{"id": 11, "seriesId": 1, "path": FILE, "size": SIZE}],
                "importlistexclusion": [exclusion, {"id": 2, "title": "Without id"}],
            })  # fmt: skip
        self.resources["movie" if line == 3 else "series"][0]["qualityProfileId"] = 1

    def handler(self, request: httpx.Request) -> httpx.Response:
        if not self.up:
            raise httpx.ConnectError("refused")
        assert request.url.path.startswith("/api/v3/"), request.url.path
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
        params = request.url.params
        if resource in {"history", "queue"}:
            return httpx.Response(200, json={"totalRecords": len(data), "records": data})
        for name, key in (("moviefile", "movieId"), ("episodefile", "seriesId"),
                          ("episode", "seriesId")):  # fmt: skip
            if resource == name:
                data = [r for r in data if str(r[key]) == params.get(key)]
        return httpx.Response(200, json=data)


def build(request, monkeypatch, line):
    w = request.getfixturevalue("world")
    w.setup.settings.adult_content = True
    fake = Whisparr(line)
    inner = net.client

    def route(request):
        if request.url.host == "whisparr.test":
            return fake.handler(request)
        return inner(torrent_client=True)._transport.handle_request(request)

    monkeypatch.setattr(
        net, "client", lambda **kw: httpx.Client(transport=httpx.MockTransport(route))
    )
    local = w.films / XXX / "Summer Nights (2022)" / "Summer.Nights.mkv"
    local.parent.mkdir(parents=True)
    local.write_bytes(b"s" * SIZE)
    w.client.by_hash[HASH] = Torrent(
        HASH, "Summer", Path("/downloads"),
        files={f"{XXX}/Summer Nights (2022)/Summer.Nights.mkv": SIZE},
    )  # fmt: skip
    w.follows.libraries = lambda: [
        {"path": str(w.films / XXX), "kind": "other"},
        {"path": str(w.films / "films"), "kind": "films"},
    ]
    w.ids = FakeIdentities()
    w.follows.adult.client = lambda: w.ids  # the import brings the titles: never asked
    w.adult = Adult(w)
    connected = w.browser.post("/api/arr/whisparr/connect", json={"url": URL, "api_key": KEY})
    assert connected.status_code == 200, connected.text
    w.whisparr = fake
    w.importer = w.app.state.arr_import
    w.clock_now = [1_000.0]
    w.importer.clock = lambda: w.clock_now[0]
    w.storage = w.importer.storage
    return w


@pytest.fixture(params=[3, 2], ids=["v3-radarr-based", "v2-sonarr-based"])
def whisparr(request, monkeypatch):
    w = build(request, monkeypatch, request.param)
    yield w
    assert w.whisparr.unexpected == [], "Whisparr received a write nothing allowed"


def run(w, **body):
    answer = w.browser.post("/api/arr/whisparr/import", json=body)
    assert answer.status_code == 200, answer.text
    return answer.json()


def records(w):
    with w.follows.lock:
        return {
            r["source_id"]: dict(r)
            for r in w.follows.db.execute("SELECT * FROM arr_record WHERE source='whisparr'")
        }


def adult_follows(w):
    answer = w.browser.get("/api/follows/adult")
    assert answer.status_code == 200, answer.text
    return {(f["stash"] or f["tpdb"]): f for f in answer.json()["follows"]}


def stop(w):
    w.whisparr.up = False
    for _ in range(STOPPED_AFTER):
        w.clock_now[0] += PROBE_EVERY
        w.importer.watch()


def folder(w):
    return w.films / XXX / "Summer Nights (2022)"


def test_the_version_tells_the_line_and_an_unsupported_one_is_refused(whisparr):
    status = whisparr.browser.get("/api/arr").json()["whisparr"]
    assert status["app"] == "whisparr" and status["version"].startswith(
        f"{whisparr.whisparr.line}."
    )
    assert status["line"] == ("radarr" if whisparr.whisparr.line == 3 else "sonarr")
    whisparr.whisparr.resources["system/status"]["version"] = "4.0.0.1"
    refused = whisparr.browser.post("/api/arr/whisparr/test", json={"url": URL, "api_key": KEY})
    assert refused.status_code in (400, 422) and "version" in refused.text.lower()


def test_titles_and_files_become_records_with_their_library_and_identity(whisparr):
    result = run(whisparr)
    assert result["status"] == "waiting" and result["source"] == "whisparr"
    assert whisparr.whisparr.writes == []
    found = records(whisparr)
    ids = {"1": f"stash:{SUMMER}", "2": f"stash:{WINTER}"}
    if whisparr.whisparr.line == 2:
        ids = {"101": f"stash:{SUMMER}", "102": f"stash:{WINTER}"}
    assert {k: v["tmdb"] for k, v in found.items()} == ids
    held = next(iter(found.values()))
    assert held["library"] == str(whisparr.films / XXX)
    evidence = json.loads(held["evidence"])
    assert evidence["files"] == [str(folder(whisparr) / "Summer.Nights.mkv")]
    assert evidence["proof"]["relationship"] == "docker_path_alias"
    assert evidence["ids"] == {"stash": SUMMER}
    assert result["reasons"]["conflicted"]["missing_stash_or_tpdb_id"] >= 1
    assert whisparr.importer.never_proposed(f"stash:{EXCLUDED}", adult=True)
    assert not whisparr.importer.never_proposed(f"stash:{SUMMER}", adult=True)
    assert whisparr.ids.asked == []  # Whisparr brought the titles: StashDB was not asked


def test_monitored_titles_become_follows_by_their_stashdb_or_tpdb_id(whisparr):
    run(whisparr)
    follows = adult_follows(whisparr)
    assert set(follows) == {SUMMER, WINTER}  # the unmonitored one and the unidentified are not
    winter = follows[WINTER]
    assert winter["tpdb"] == TPDB and winter["title"] == "Winter Days"
    assert follows[SUMMER]["library"] == str(whisparr.films / XXX)
    assert all(
        f["held_until_takeover"] and f["held_source"] == "whisparr" for f in follows.values()
    )
    assert whisparr.browser.get("/api/follows").json()["follows"] == []  # not a film follow
    settings = whisparr.follows.settings()
    assert settings["auto"] and settings["retry"] and settings["keep_library"]
    assert settings["daily_gb"] >= 1_000_000 and settings["upgrade"] is False
    assert not whisparr.setup.settings.release_score.get("profiles", {}).get("Whisparr · HD")


def test_nothing_acts_on_whisparrs_files_until_it_stops_answering(whisparr):
    run(whisparr)
    assert "Whisparr" in (whisparr.storage.owner_of(folder(whisparr)) or "")
    sent = whisparr.adult.add("Winter.Days.2160p-GRP", stash=WINTER)
    assert whisparr.follows.adult.tick() == 0  # held: no target, no search, no download
    winter = adult_follows(whisparr)[WINTER]
    assert whisparr.follows.adult.search_now(winter["id"])["targets"] == []
    with pytest.raises(ValueError, match="Whisparr"):
        whisparr.follows.adult.validate(winter["id"])
    assert whisparr.client.downloads == []
    stop(whisparr)
    assert whisparr.storage.owner_of(folder(whisparr)) is None
    status = whisparr.browser.get("/api/arr/whisparr/import").json()
    assert status["status"] == "taken_over" and status["takeover"]["how"] == "stopped"
    whisparr.follows.tick()  # "Télécharger automatiquement" was ticked from Whisparr's behaviour
    until(lambda: whisparr.client.downloads == [sent])


def test_rerunning_updates_in_place_and_never_duplicates(whisparr):
    first = run(whisparr)
    follows = adult_follows(whisparr)
    again = run(whisparr)
    assert again["run_id"] != first["run_id"]
    assert again["records"] == {"created": 0, "updated": 0, "unchanged": 2}
    assert adult_follows(whisparr) == follows


def test_the_confirmed_takeover_is_the_only_write_and_releases_the_holds(whisparr):
    run(whisparr)
    assert whisparr.whisparr.writes == [] and whisparr.whisparr.clients[0]["enable"] is True
    whisparr.whisparr.allow_write = True
    done = run(whisparr, confirm_disable_clients=True)
    assert done["status"] == "taken_over" and done["takeover"]["how"] == "confirmed"
    assert [w[0] for w in whisparr.whisparr.writes] == ["downloadclient/1"]
    assert [m for m, _ in whisparr.whisparr.requests if m != "GET"] == ["PUT"]
    assert not any(f["held_until_takeover"] for f in adult_follows(whisparr).values())


def queue_title(w):
    name = "Winter.Days.2021.1080p-GRP"
    w.client.by_hash[PENDING] = Torrent(
        PENDING, name, Path("/downloads/whisparr"), files={f"{name}/w.mkv": SIZE},
        progress=0.5, state="downloading", category="whisparr",
    )  # fmt: skip
    w.whisparr.resources["queue"].append(
        {"id": 7, "movieId": 2, "episodeId": 102, "title": name, "protocol": "torrent",
         "downloadId": PENDING.upper()}
    )  # fmt: skip
    return name


def test_a_pending_download_is_adopted_and_not_taken_again(whisparr):
    name = queue_title(whisparr)
    [adopted] = run(whisparr)["adopted"]
    assert adopted["release"] == name and adopted["follow"] is True and adopted["range"] is True
    follow = adult_follows(whisparr)[WINTER]
    assert [(s["hash"], s["adopted"]) for s in follow["sent"]] == [(PENDING, True)]
    stop(whisparr)
    whisparr.adult.add("Winter.Days.2160p-GRP", stash=WINTER)
    whisparr.follows.adult.tick()
    assert adult_follows(whisparr)[WINTER]["targets"] == []  # it is on its way


def rollback(w, run_id):
    answer = w.browser.post(f"/api/arr/whisparr/import/{run_id}/rollback")
    assert answer.status_code == 200, answer.text
    return answer.json()


def test_a_rollback_before_takeover_removes_the_follows_records_and_switches(whisparr):
    before = whisparr.follows.settings()
    done = run(whisparr)
    result = rollback(whisparr, done["run_id"])
    assert not result["taken_over"] and result["kept"] == []
    assert adult_follows(whisparr) == {} and records(whisparr) == {}
    assert whisparr.follows.settings() == before
    assert whisparr.browser.get("/api/arr/whisparr/import").json()["status"] == "rolled_back"


def test_a_rollback_after_takeover_keeps_a_follow_the_owner_changed(whisparr):
    done = run(whisparr)
    stop(whisparr)
    winter = adult_follows(whisparr)[WINTER]
    changed = whisparr.browser.patch(f"/api/follows/adult/{winter['id']}", json={"delay": 360})
    assert changed.status_code == 200, changed.text
    result = rollback(whisparr, done["run_id"])
    assert result["taken_over"] is True
    [kept] = [k for k in result["kept"] if k["kind"] == "movie"]
    assert kept["reason"] == "changed_since" and kept["fields"] == ["delay"]
    assert set(adult_follows(whisparr)) == {WINTER}


def test_whisparr_has_a_preview_like_the_others(whisparr):
    answer = whisparr.browser.post("/api/arr/whisparr/preview")
    assert answer.status_code == 200, answer.text
    preview = answer.json()
    assert preview["source"]["app"] == "whisparr" and preview["counts"]["imported"] >= 1
    assert whisparr.whisparr.writes == []


def test_without_adult_content_whisparr_cannot_be_connected_imported_or_seen(whisparr):
    run(whisparr)
    whisparr.setup.settings.adult_content = False
    assert "whisparr" not in whisparr.browser.get("/api/arr").json()
    for call in (
        whisparr.browser.post("/api/arr/whisparr/connect", json={"url": URL, "api_key": KEY}),
        whisparr.browser.post("/api/arr/whisparr/test", json={"url": URL, "api_key": KEY}),
        whisparr.browser.post("/api/arr/whisparr/preview"),
        whisparr.browser.post("/api/arr/whisparr/import"),
    ):
        assert call.status_code in (400, 422), call.text
    assert whisparr.browser.get("/api/arr/whisparr/import").json() == {}
    assert whisparr.browser.get("/api/follows/adult").json()["follows"] == []
    requests = len(whisparr.whisparr.requests)
    whisparr.importer.watch()
    assert len(whisparr.whisparr.requests) == requests  # nothing is probed either


def test_the_connector_refuses_every_write_but_the_confirmed_client_disable(whisparr):
    from torrentlinker.arr_sources import ArrSource

    source = ArrSource(URL, KEY)
    for method, resource in (
        ("PUT", "downloadclient/1"), ("PUT", "movie/1"), ("DELETE", "movie/1"),
        ("POST", "command"), ("PUT", "series/1"),
    ):  # fmt: skip
        with pytest.raises(ValueError, match="read-only"):
            source.request(method, resource)
    assert whisparr.whisparr.writes == [] and whisparr.whisparr.unexpected == []
