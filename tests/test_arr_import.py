"""Import Radarr in one click (#256, ADR-0036), at the web API seam.

A fake Radarr answers at the network edge and fails the test on any write it was not told to
accept; qBittorrent, TMDb and the Indexers are the fakes of the follows tests. Nothing here
reaches a real client, Radarr or tracker."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from tests.file_features import FILES_ON
from tests.test_follows import DUNE, world  # noqa: F401
from torrentlinker import net
from torrentlinker.arr_import import PROBE_EVERY, STOPPED_AFTER
from torrentlinker.domain import Torrent

URL = "http://radarr.test"
KEY = "disposable-radarr-key"
FURIOSA, MICKEY, ANATOMIE = "786892", "696506", "915935"
HASH = "c" * 40
SIZE = 100


class Radarr:
    """The instance: GETs answer, one PUT is accepted when the Owner allowed it."""

    def __init__(self, root: str):
        self.up, self.allow_write = True, False
        self.unexpected: list[str] = []
        self.writes: list[tuple[str, dict]] = []
        self.requests: list[tuple[str, str]] = []
        file = f"{root}/Dune (2024)/Dune.mkv"
        self.clients = [
            {
                "id": 1, "name": "qBittorrent", "enable": True, "protocol": "torrent",
                "implementation": "QBittorrent",
                "fields": [{"name": "password", "value": "PRIVATE"},
                           {"name": "movieCategory", "value": "radarr"}],
            },
            {"id": 2, "name": "Usenet", "enable": False, "protocol": "usenet", "fields": []},
        ]  # fmt: skip
        film = {"monitored": True, "qualityProfileId": 1, "year": 2024}
        self.resources = {
            "system/status": {
                "appName": "Radarr", "version": "5.2.6.8376", "instanceName": "Radarr 4K",
                "isDocker": True, "appData": "/config", "osName": "debian",
            },
            "rootfolder": [{"id": 1, "path": root}],
            "movie": [
                {**film, "id": 1, "title": "Dune", "tmdbId": int(DUNE),
                 "path": f"{root}/Dune (2024)", "imdbId": "tt15239678", "hasFile": True},
                {**film, "id": 2, "title": "Furiosa", "tmdbId": int(FURIOSA),
                 "path": f"{root}/Furiosa (2024)"},
                {**film, "id": 3, "title": "Mickey 17", "tmdbId": int(MICKEY), "monitored": False,
                 "path": f"{root}/Mickey 17 (2025)"},
                {**film, "id": 4, "title": "No identity", "path": f"{root}/No identity"},
            ],
            "moviefile": [{"id": 11, "movieId": 1, "path": file, "size": SIZE}],
            "history": [
                {"id": 1, "movieId": 1, "eventType": "downloadFolderImported",
                 "downloadId": HASH.upper(), "data": {"importedPath": file}},
            ],
            "queue": [],
            "downloadclient": self.clients,
            "qualityprofile": [{"id": 1, "name": "HD", "upgradeAllowed": True, "cutoff": 7}],
            "customformat": [],
            "exclusions": [
                {"id": 1, "tmdbId": int(ANATOMIE), "movieTitle": "Anatomie d'une chute",
                 "movieYear": 2023},
                {"id": 2, "movieTitle": "Without id"},
            ],
            "config/mediamanagement": {"copyUsingHardlinks": True},
            "config/naming": {
                "renameMovies": True,
                "movieFolderFormat": "{Movie Title} ({Release Year})",
                "standardMovieFormat": "{Movie Title} ({Release Year}) {Quality Full}",
            },
        }  # fmt: skip

    def handler(self, request: httpx.Request) -> httpx.Response:
        if not self.up:
            raise httpx.ConnectError("refused")
        resource = request.url.path.removeprefix("/api/v3/")
        self.requests.append((request.method, resource))
        if request.method == "PUT" and resource == "downloadclient/1" and self.allow_write:
            body = json.loads(request.content)
            assert body == {**self.clients[0], "enable": False}  # only `enable` changes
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
        if resource == "moviefile":
            data = [r for r in data if str(r["movieId"]) == params.get("movieId")]
        return httpx.Response(200, json=data)


@pytest.fixture
def radarr(request, monkeypatch):
    w = request.getfixturevalue("world")
    w.setup.settings.feature_choices.update(FILES_ON)  # adoption ranges what it adopts
    root = "/data/" + w.films.name
    fake = Radarr(root)
    previous = net.client(torrent_client=True)  # the follows w's transport for other hosts

    def route(request):
        if request.url.host == "radarr.test":
            return fake.handler(request)
        return previous._transport.handle_request(request)

    monkeypatch.setattr(
        net, "client", lambda **kw: httpx.Client(transport=httpx.MockTransport(route))
    )
    film = w.films / "Dune (2024)" / "Dune.mkv"
    film.parent.mkdir()
    film.write_bytes(b"d" * SIZE)
    (w.films / "Furiosa (2024)").mkdir()
    w.client.by_hash[HASH] = Torrent(
        HASH, "Dune", Path("/downloads"), files={"Dune (2024)/Dune.mkv": SIZE}
    )
    w.follows.libraries = lambda: [{"path": str(w.films), "kind": "films"}]
    w.setup.secrets.update({"tmdb-api-key": "tmdb"})
    entry = {"url": URL, "api_key": KEY}
    assert w.browser.post("/api/arr/radarr/connect", json=entry).status_code == 200
    w.radarr = fake
    w.importer = w.app.state.arr_import
    w.clock_now = [1_000.0]
    w.importer.clock = lambda: w.clock_now[0]
    w.storage = w.importer.storage
    yield w
    assert fake.unexpected == [], "Radarr received a write nothing allowed"


def run(w, **body):
    answer = w.browser.post("/api/arr/radarr/import", json=body)
    assert answer.status_code == 200, answer.text
    return answer.json()


def records(w):
    with w.follows.lock:
        return [dict(r) for r in w.follows.db.execute("SELECT * FROM arr_record ORDER BY 3")]


def test_a_clean_setup_needs_one_click_and_asks_nothing(radarr):
    result = run(radarr)  # no body at all would do as well
    assert radarr.browser.post("/api/arr/radarr/import").status_code == 200
    assert result["status"] == "waiting"  # the default waits for Radarr to stop
    assert result["counts"] == {"imported": 7, "skipped": 1, "conflicted": 2, "unsupported": 0}
    assert result["reasons"]["conflicted"] == {"missing_tmdb_id": 2}  # the film and the exclusion
    assert result["reasons"]["skipped"] == {"no_file_unmonitored": 1}
    assert radarr.radarr.writes == []
    # Films: Dune is held and followed, Furiosa is wanted, never guessed from a name.
    films = {r["source_id"]: r for r in records(radarr) if r["kind"] == "movie"}
    assert set(films) == {"1", "2"}
    assert films["1"]["library"] == str(radarr.films) and films["1"]["tmdb"] == DUNE
    proof = json.loads(films["1"]["evidence"])["proof"]
    assert proof["relationship"] == "docker_path_alias" and proof["download_id"] == HASH
    followed = {f["tmdb"]: f for f in radarr.browser.get("/api/follows").json()["follows"]}
    assert set(followed) == {DUNE, FURIOSA}
    assert followed[DUNE]["library"] == str(radarr.films)
    assert radarr.follows.kept_library(HASH, {"tmdbId": FURIOSA, "tmdbType": "movie"}) == str(
        radarr.films
    )
    # Exclusions are marks, and the switches follow Radarr's settings.
    assert radarr.importer.never_proposed(ANATOMIE) and not radarr.importer.never_proposed(DUNE)
    settings = radarr.follows.settings()
    assert settings["auto"] and settings["retry"] and settings["keep_library"]
    assert settings["upgrade"] and settings["daily_gb"] >= 1_000_000
    assert settings["daily_torrents"] == 1000 and settings["reserve_gb"] == 10
    assert radarr.setup.settings.release_score["trust_names"] is True
    assert radarr.storage.link_into_library() is True
    assert radarr.setup.settings.cross_seed.on_completion is True  # replaces the webhook (#260)
    assert radarr.storage.unpack_on_completion() is True  # replaces Unpackerr (#261)
    assert radarr.storage.templates()[str(radarr.films)]["film"] == (
        "{Movie Title} ({Release Year})/{Movie Title} ({Release Year}) {Quality Full}"
    )
    # A snapshot of what was read, without the client's secrets.
    snapshot = radarr.importer.dir / result["run_id"] / "snapshot.json"
    assert snapshot.exists() and "PRIVATE" not in snapshot.read_text()
    assert json.loads(snapshot.read_text())["system"]["isDocker"] is True


def test_rerunning_updates_records_and_never_duplicates(radarr):
    first = run(radarr)
    before = records(radarr)
    follows = radarr.browser.get("/api/follows").json()["follows"]
    again = run(radarr)
    after = records(radarr)
    assert again["run_id"] != first["run_id"]
    assert again["records"] == {"created": 0, "updated": 0, "unchanged": 2}
    assert [(r["source_id"], r["follow"], r["created_run"]) for r in after] == [
        (r["source_id"], r["follow"], r["created_run"]) for r in before
    ]
    assert {r["run"] for r in after} == {again["run_id"]}  # keyed by run id, for #258
    assert radarr.browser.get("/api/follows").json()["follows"] == follows
    # A changed film is updated in place.
    radarr.radarr.resources["movie"][1]["title"] = "Furiosa: A Mad Max Saga"
    third = run(radarr)
    assert third["records"] == {"created": 0, "updated": 1, "unchanged": 1}
    assert (
        len(records(radarr)) == 2 and len(radarr.browser.get("/api/follows").json()["follows"]) == 2
    )
    status = radarr.browser.get("/api/arr/radarr/import").json()
    assert status["run_id"] == third["run_id"]
    assert (
        radarr.browser.get(f"/api/arr/radarr/import/{first['run_id']}").json()["run_id"]
        == (first["run_id"])
    )


def test_an_interrupted_run_resumes_from_its_journal(radarr, monkeypatch):
    original = radarr.importer._record
    seen = []

    def failing(*args):
        seen.append(args[2]["id"])
        if len(seen) == 2:
            raise RuntimeError("power cut")
        return original(*args)

    monkeypatch.setattr(radarr.importer, "_record", failing)
    assert radarr.browser.post("/api/arr/radarr/import").status_code >= 400
    interrupted = radarr.browser.get("/api/arr/radarr/import").json()
    assert interrupted["status"] == "interrupted" and len(records(radarr)) == 1
    monkeypatch.setattr(radarr.importer, "_record", original)
    radarr.radarr.requests.clear()
    done = run(radarr)
    assert done["run_id"] == interrupted["run_id"] and done["status"] == "waiting"
    assert len(records(radarr)) == 2
    assert radarr.radarr.requests == []  # the snapshot is not read again


def owner(w):
    return w.storage.owner_of(w.films / "Dune (2024)")


def test_nothing_acts_on_radarrs_files_until_it_stops_answering(radarr):
    run(radarr)
    assert "Radarr" in (owner(radarr) or "")  # Ranger, Auto and Replace share this refusal
    clock = radarr.clock_now
    assert radarr.browser.get("/api/arr/radarr/import").json()["last_probe"] is None
    radarr.radarr.up = False
    for _ in range(STOPPED_AFTER - 1):
        clock[0] += PROBE_EVERY
        radarr.importer.watch()
        assert radarr.browser.get("/api/arr/radarr/import").json()["last_probe"] == clock[0]
        assert "Radarr" in (owner(radarr) or "")  # a hiccup is not a stop
    clock[0] += PROBE_EVERY / 2
    radarr.importer.watch()  # too soon to count as a new probe
    assert "Radarr" in (owner(radarr) or "")
    clock[0] += PROBE_EVERY
    radarr.importer.watch()
    assert owner(radarr) is None
    status = radarr.browser.get("/api/arr/radarr/import").json()
    assert status["status"] == "taken_over" and status["takeover"]["how"] == "stopped"
    assert status["takeover"]["at"] == clock[0]


def test_one_answer_resets_the_count_of_missed_probes(radarr):
    run(radarr)
    assert owner(radarr)  # the guard has read Radarr's folders while it answered
    clock = radarr.clock_now
    for up in (False, False, True, False, False):
        radarr.radarr.up = up
        clock[0] += PROBE_EVERY
        radarr.importer.watch()
    assert "Radarr" in (owner(radarr) or "")


def test_the_last_screen_lists_the_container_its_volume_and_prowlarrs_entry(radarr):
    waiting = run(radarr)
    assert waiting["deletable"] == []  # nothing is deletable while Radarr still runs
    radarr.radarr.allow_write = True
    done = run(radarr, confirm_disable_clients=True)
    kinds = {d["kind"]: d for d in done["deletable"]}
    assert kinds["container"]["label"] == "The Radarr 4K Docker container"
    assert kinds["volume"]["detail"] == "/config"
    assert URL in kinds["prowlarr_app"]["detail"] and "Prowlarr" in kinds["prowlarr_app"]["label"]
    assert "container" in {
        d["kind"] for d in radarr.browser.get("/api/arr/radarr/import").json()["deletable"]
    }


def test_without_docker_the_app_itself_is_named(radarr):
    radarr.radarr.resources["system/status"]["isDocker"] = False
    radarr.radarr.allow_write = True
    done = run(radarr, confirm_disable_clients=True)
    assert done["deletable"][0] == {"kind": "app", "label": "the Radarr app", "detail": ""}


def test_nothing_is_written_to_radarr_unless_the_owner_confirms(radarr):
    run(radarr)
    run(radarr)
    assert radarr.radarr.writes == [] and radarr.radarr.clients[0]["enable"] is True
    assert owner(radarr)
    radarr.radarr.allow_write = True
    done = run(radarr, confirm_disable_clients=True)
    # Exactly the download-client disable: the one that was enabled, nothing else.
    assert [w[0] for w in radarr.radarr.writes] == ["downloadclient/1"]
    assert [m for m, _ in radarr.radarr.requests if m != "GET"] == ["PUT"]
    assert done["status"] == "taken_over" and done["takeover"]["how"] == "confirmed"
    assert owner(radarr) is None
    assert run(radarr, confirm_disable_clients=True)["status"] == "taken_over"
    assert len(radarr.radarr.writes) == 1  # a disabled client is not written again


def test_a_confirmation_cannot_widen_what_the_connector_writes(radarr):
    from torrentlinker.arr_sources import ArrSource

    source = ArrSource(URL, KEY)
    for method, resource in (
        ("PUT", "downloadclient/1"),
        ("PUT", "movie/1"),
        ("DELETE", "movie/1"),
    ):
        with pytest.raises(ValueError, match="read-only"):
            source.request(method, resource)
    with pytest.raises(ValueError):
        source.disable_download_client({"id": "1/../../movie/1"})
    assert radarr.radarr.writes == []


def searches(w):
    return len(w.indexers.searched("nebula.example"))


def test_imported_follows_stay_inactive_until_takeover(radarr):
    run(radarr)
    followed = {f["tmdb"]: f for f in radarr.browser.get("/api/follows").json()["follows"]}
    assert all(f["held_until_takeover"] and f["held_source"] == "radarr" for f in followed.values())
    assert radarr.follows.tick() == 0 and searches(radarr) == 0
    for action in (radarr.follows.search_now, radarr.follows.validate):
        with pytest.raises(ValueError, match="Radarr"):
            action(followed[FURIOSA]["id"])
    assert radarr.client.downloads == []
    radarr.radarr.up = False  # Radarr stops answering: the hold ends
    for _ in range(STOPPED_AFTER):
        radarr.clock_now[0] += PROBE_EVERY
        radarr.importer.watch()
    after = {f["tmdb"]: f for f in radarr.browser.get("/api/follows").json()["follows"]}
    assert not any(f["held_until_takeover"] for f in after.values())
    assert radarr.follows.tick() >= 1 and searches(radarr) >= 1


def test_the_confirmed_takeover_releases_the_holds_too(radarr):
    run(radarr)
    radarr.radarr.allow_write = True
    run(radarr, confirm_disable_clients=True)
    follows = radarr.browser.get("/api/follows").json()["follows"]
    assert follows and not any(f["held_until_takeover"] for f in follows)


def test_a_follow_the_owner_made_before_the_import_is_not_held(radarr):
    mine = radarr.browser.post("/api/follows", json={"tmdb": FURIOSA}).json()
    run(radarr)
    follows = {f["tmdb"]: f for f in radarr.browser.get("/api/follows").json()["follows"]}
    assert follows[FURIOSA]["id"] == mine["id"] and not follows[FURIOSA]["held_until_takeover"]
    assert follows[DUNE]["held_until_takeover"]


def test_the_confirm_dialog_lists_the_download_clients_and_the_stop_hint(radarr):
    listed = radarr.browser.get("/api/arr/radarr/download-clients").json()
    assert listed == [
        {"id": 1, "name": "qBittorrent", "implementation": "QBittorrent", "enabled": True},
        {"id": 2, "name": "Usenet", "implementation": "", "enabled": False},
    ]
    assert "PRIVATE" not in json.dumps(listed) and radarr.radarr.writes == []
    assert run(radarr)["stop_hint"] == "Arrêtez Radarr depuis son service ou son application."
    from torrentlinker.arr_import import ArrImport

    docker = {"system": {"isDocker": True}, "status": {"url": "http://radarr:7878"}}
    assert ArrImport._stop_hint("radarr", docker) == "docker stop radarr"
    docker["status"]["url"] = "http://192.168.1.4:7878"
    assert ArrImport._stop_hint("radarr", docker).startswith("Arrêtez Radarr")
