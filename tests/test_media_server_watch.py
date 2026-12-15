"""Played state read from Jellyfin and Plex, read-only, with stub servers only (#284)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from tests.test_cleanup_rules import DAY, NOW, Client, Media
from tests.test_web_jobs import login
from torrentlinker import net
from torrentlinker.cleanup_rules import CleanupRules, Rule, Unit
from torrentlinker.file_storage import FileStorage
from torrentlinker.media_server_watch import (
    Jellyfin,
    MediaServersWatch,
    ReadOnly,
    ServerConnection,
    hint,
    local_path,
)
from torrentlinker.web.app import create_app

KEY = "stub-server-key-1234567890"


class Stub:
    """A media server that only answers GETs: anything else is recorded and fails the test."""

    def __init__(self, routes: dict) -> None:
        self.routes = routes
        self.writes: list[tuple[str, str]] = []
        self.seen: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.method != "GET":
            self.writes.append((request.method, str(request.url)))
            raise AssertionError(f"write to the media server: {request.method} {request.url}")
        self.seen.append(request)
        handler = self.routes.get(request.url.path)
        if handler is None:
            return httpx.Response(404, json={})
        result = handler(request) if callable(handler) else handler
        if isinstance(result, httpx.Response):
            return result
        return httpx.Response(200, json=result)


@pytest.fixture
def serve(monkeypatch):
    def install(stub: Stub) -> Stub:
        monkeypatch.setattr(
            net, "client", lambda **kw: httpx.Client(transport=httpx.MockTransport(stub))
        )
        return stub

    return install


def film_unit(path="/library/Films/Dune.mkv", tmdb="438631") -> Unit:
    return Unit("film:1", "film", "Dune", ("i",), (path,), 1, 0.0, 0.0, tmdb_id=tmdb)


def jellyfin_routes(played_by: dict[str, list[dict]], users=("u1", "u2")):
    def items(request):
        params = request.url.params
        if params.get("IncludeItemTypes") == "Series":
            return {"Items": [{"Id": "s1", "ProviderIds": {"Tmdb": "55"}}], "TotalRecordCount": 1}
        rows = played_by.get(params.get("UserId"), [])
        return {"Items": rows, "TotalRecordCount": len(rows)}

    return {
        "/Users": [{"Id": u, "Name": u.upper()} for u in users],
        "/Items": items,
    }


def movie(path, tmdb="438631", when="2026-01-01T10:00:00.0000000Z"):
    return {"Type": "Movie", "Path": path, "ProviderIds": {"Tmdb": tmdb},
            "UserData": {"Played": True, "LastPlayedDate": when}}  # fmt: skip


def test_the_transport_refuses_anything_but_a_read_before_connecting(monkeypatch):
    monkeypatch.setattr(net, "client", lambda **kw: pytest.fail("opened a connection"))
    for kind in ("jellyfin", "plex"):
        server = ReadOnly(kind, "http://media:8096", KEY)
        for method, resource in (("POST", "Items"), ("DELETE", "Users"), ("PUT", "Items"),
                                 ("GET", "Sessions/Playing"), ("GET", "Items/../Users"),
                                 ("GET", "library/sections/1/refresh")):  # fmt: skip
            with pytest.raises(ValueError, match="read-only"):
                server.request(method, resource)


def test_a_film_played_by_every_jellyfin_user_is_watched_by_everyone(serve):
    stub = serve(Stub(jellyfin_routes({
        "u1": [movie("/data/Films/Dune.mkv")], "u2": [movie("/data/Films/Dune.mkv")],
    })))  # fmt: skip
    servers = SimpleNamespace(
        sources=lambda: [(Jellyfin("jellyfin", "http://jf:8096", KEY),
                          [{"server": "/data", "local": "/library"}])]
    )  # fmt: skip
    found = MediaServersWatch(servers).evidence("default", [film_unit()])  # type: ignore[arg-type]
    evidence = found["film:1"]
    assert evidence.everyone and evidence.anyone and evidence.last is not None
    assert stub.writes == [] and {r.method for r in stub.seen} == {"GET"}
    for request in stub.seen:
        auth = request.headers.get("Authorization", "")
        assert auth.startswith("MediaBrowser ") and f'Token="{KEY}"' in auth
        assert KEY not in str(request.url)


def test_a_film_played_by_one_user_is_watched_by_anyone_only(serve):
    serve(Stub(jellyfin_routes({"u1": [movie("/data/Films/Dune.mkv")], "u2": []})))
    servers = SimpleNamespace(
        sources=lambda: [(Jellyfin("jellyfin", "http://jf:8096", KEY),
                          [{"server": "/data", "local": "/library"}])]
    )  # fmt: skip
    evidence = MediaServersWatch(servers).evidence("default", [film_unit()])["film:1"]  # type: ignore[arg-type]
    assert evidence.anyone and not evidence.everyone


def test_a_film_is_found_by_its_tmdb_id_when_the_path_is_not_the_same(serve):
    serve(Stub(jellyfin_routes({"u1": [movie("/elsewhere/x.mkv")], "u2": [movie("/y/z.mkv")]})))
    servers = SimpleNamespace(
        sources=lambda: [(Jellyfin("jellyfin", "http://jf:8096", KEY), [])]
    )  # fmt: skip
    evidence = MediaServersWatch(servers).evidence("default", [film_unit()])["film:1"]  # type: ignore[arg-type]
    assert evidence.everyone


def test_a_season_needs_every_episode_played_by_the_user(serve):
    def episode(number):
        return {"Type": "Episode", "SeriesId": "s1", "ParentIndexNumber": 1,
                "IndexNumber": number, "Path": f"/gone/{number}.mkv",
                "UserData": {"Played": True}}  # fmt: skip

    serve(Stub(jellyfin_routes({"u1": [episode(1), episode(2)], "u2": [episode(1)]})))
    unit = Unit(
        "season:55:1", "season", "Show, saison 1", ("a", "b"), ("/l/1.mkv", "/l/2.mkv"), 2, 0.0,
        0.0, tmdb_id="55", season=1, episodes=((1, 1, "/l/1.mkv"), (1, 2, "/l/2.mkv")),
    )  # fmt: skip
    servers = SimpleNamespace(sources=lambda: [(Jellyfin("jellyfin", "http://jf:8096", KEY), [])])
    evidence = MediaServersWatch(servers).evidence("default", [unit])[unit.key]  # type: ignore[arg-type]
    assert evidence.anyone and not evidence.everyone


def plex_routes(history: dict[str, list[dict]], accounts=True):
    def history_of(request):
        return {
            "MediaContainer": {"Metadata": history.get(request.url.params.get("accountID", ""), [])}
        }

    def metadata(request):
        keys = request.url.path.rsplit("/", 1)[1].split(",")
        rows = [
            {"ratingKey": k, "type": "movie", "Guid": [{"id": "tmdb://438631"}],
             "Media": [{"Part": [{"file": "/data/Films/Dune.mkv"}]}]}
            for k in keys
        ]  # fmt: skip
        return {"MediaContainer": {"Metadata": rows}}

    routes: dict = {
        "/status/sessions/history/all": history_of,
        "/library/sections": {"MediaContainer": {"Directory": []}},
    }
    routes["/accounts"] = (
        {"MediaContainer": {"Account": [{"id": 0, "name": ""}, {"id": 1, "name": "alex"},
                                        {"id": 2, "name": "anna"}]}}
        if accounts
        else httpx.Response(401, json={})
    )  # fmt: skip
    return routes, metadata


def with_metadata(routes, metadata):
    class Many(dict):
        def get(self, path, default=None):
            if path.startswith("/library/metadata/"):
                return metadata
            return super().get(path, default)

    return Many(routes)


def test_a_plex_played_state_is_read_the_same_way_per_account(serve):
    routes, metadata = plex_routes(
        {"1": [{"ratingKey": "10", "type": "movie", "viewedAt": 1_700_000_000}],
         "2": [{"ratingKey": "10", "type": "movie", "viewedAt": 1_700_100_000}]}
    )  # fmt: skip
    routes["/library/sections"] = {"MediaContainer": {"Directory": [{"key": "1", "type": "movie"}]}}
    routes["/library/sections/1/all"] = {  # the owner's own flags agree with the history
        "MediaContainer": {"Metadata": [{"ratingKey": "10", "type": "movie", "viewCount": 1,
                                         "lastViewedAt": 1_700_000_000}]}
    }  # fmt: skip
    stub = serve(Stub(with_metadata(routes, metadata)))
    from torrentlinker.media_server_watch import Plex

    servers = SimpleNamespace(
        sources=lambda: [(Plex("plex", "http://plex:32400", KEY),
                          [{"server": "/data", "local": "/library"}])]
    )  # fmt: skip
    evidence = MediaServersWatch(servers).evidence("default", [film_unit()])["film:1"]  # type: ignore[arg-type]
    assert evidence.everyone and evidence.last == 1_700_100_000
    assert stub.writes == [] and all(r.headers["X-Plex-Token"] == KEY for r in stub.seen)


@pytest.mark.parametrize("accounts, watched", [([1], True), ([1, 2], False)])
def test_plex_manual_watched_flags_are_the_owners_own(serve, accounts, watched):
    """The key's flags are the owner's (account 1, the one that may list accounts); another
    account's come from its history, or its own token (#30)."""
    from torrentlinker.media_server_watch import Plex

    history = (
        {"1": [{"ratingKey": "11", "type": "movie", "viewedAt": 1600000000}]} if watched else {}
    )
    routes, metadata = plex_routes(history)
    routes["/accounts"] = {
        "MediaContainer": {"Account": [{"id": uid, "name": f"Viewer {uid}"} for uid in accounts]}
    }
    routes["/library/sections"] = {"MediaContainer": {"Directory": [{"key": "1", "type": "movie"}]}}
    routes["/library/sections/1/all"] = {
        "MediaContainer": {
            "Metadata": [
                {"ratingKey": "10", "type": "movie", "lastViewedAt": 1700000000, "viewCount": 1},
                {"ratingKey": "11", "type": "movie", "viewCount": 0},
            ]
        }
    }
    stub = serve(Stub(with_metadata(routes, metadata)))
    server = Plex("plex", "http://plex:32400", KEY)
    users, _ = server.users()
    assert [len(server.played(u["id"])) for u in users] == ([1] if watched else [1, 0])
    assert any(r.url.path == "/library/sections/1/all" for r in stub.seen)
    if watched:
        assert [r.url.path for r in stub.seen if r.url.path.startswith("/library/metadata/")] == [
            "/library/metadata/10"
        ]
    with pytest.raises(ValueError, match="read-only"):
        server.request("GET", "library/sections/1/refresh")


def test_a_plex_token_that_sees_only_its_own_account_says_so_and_uses_it(serve):
    from torrentlinker.media_server_watch import Plex

    routes, metadata = plex_routes(
        {"": [{"ratingKey": "10", "type": "movie", "viewedAt": 1_700_000_000}]}, accounts=False
    )
    serve(Stub(with_metadata(routes, metadata)))
    users, scope = Plex("plex", "http://plex:32400", KEY).users()
    assert scope == "token-account-only" and len(users) == 1


def test_the_connection_keeps_the_key_with_the_credentials_and_never_shows_it(tmp_path, serve):
    stub = serve(Stub(jellyfin_routes({})))
    with TestClient(create_app(tmp_path, password="test-password-long")) as web:
        web.headers["X-TorrentLinker"] = "1"
        assert web.get("/api/media-servers").status_code == 401
        login(web)
        entry = {"url": "http://jf.local:8096", "api_key": KEY,
                 "path_mappings": [{"server": "/data", "local": "/library"}]}  # fmt: skip
        tested = web.post("/api/media-servers/jellyfin/test", json=entry)
        assert tested.status_code == 200, tested.text
        assert tested.json()["users"] == ["U1", "U2"] and tested.json()["scope"] == "all-users"
        assert web.get("/api/media-servers").json() == {}
        saved = web.post("/api/media-servers/jellyfin/connect", json=entry).json()
        assert KEY not in json.dumps(saved)
        shown = web.get("/api/media-servers").json()["jellyfin"]
        assert shown["key_hint"] == hint(KEY) and KEY not in json.dumps(shown)
        assert KEY not in (tmp_path / "media-servers.json").read_text()
        again = web.post(
            "/api/media-servers/jellyfin/connect", json={"url": "http://jf.local:8096"}
        )
        assert again.status_code == 200  # the saved key is reused
        assert web.post("/api/media-servers/jellyfin/disconnect").json() == {}
    assert stub.writes == []


def test_a_cleanup_rule_lists_a_film_every_jellyfin_user_played(tmp_path, serve):
    later = movie("/data/Films/Dune.mkv", when="2026-01-02T10:00:00Z")
    serve(Stub(jellyfin_routes({"u1": [movie("/data/Films/Dune.mkv")], "u2": [later]})))
    root = tmp_path / "library"
    films = root / "Films"
    films.mkdir(parents=True)
    data = tmp_path / "data"
    data.mkdir()
    media = Media()
    media.item(films, "Dune.mkv", added=NOW - 90 * DAY, title="Dune")  # unwatched in Médias
    storage = FileStorage(data, (root,))
    rules = CleanupRules(data, storage, media, lambda: ["owner"], now=lambda: NOW + 100 * DAY)
    server = Jellyfin("jellyfin", "http://jf:8096", KEY)
    mapping = [{"server": "/data", "local": str(root)}]
    servers = SimpleNamespace(sources=lambda: [(server, mapping)])
    rules.sources = [MediaServersWatch(servers)]  # type: ignore[arg-type]
    rules.add(Rule(client="default", folder=str(films), watched_by="everyone", older_days=60))
    rules.evaluate(Client([]))
    assert [c["label"] for c in rules.candidates()] == ["Dune"]
    rules.close()


def test_helpers():
    assert hint(KEY) == "…7890" and hint("short") == "…"
    assert local_path("/data/a/b.mkv", [{"server": "/data", "local": "/lib"}]) == "/lib/a/b.mkv"
    assert local_path("/other/b.mkv", [{"server": "/data", "local": "/lib"}]) == "/other/b.mkv"
    assert Path(local_path("/data", [{"server": "/data", "local": "/lib"}])) == Path("/lib")
    assert ServerConnection(url="http://x", api_key=None).path_mappings == []


def plex_home(owner_marks, profile_marks, *, home=True, switch=True):
    """A claimed Plex server and plex.tv: the owner's token, and a Plex Home profile whose
    own token plex.tv gives the owner's account. Each token sees its own watched flags (#30)."""
    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        token = request.headers.get("X-Plex-Token", "")
        calls.append((request.method, request.url.host + request.url.path))
        path = request.url.path
        if request.url.host == "plex.tv":
            if path == "/api/v2/home/users" and token == KEY:
                if not home:
                    return httpx.Response(401, json={})
                return httpx.Response(200, json={"users": [
                    {"id": 5000, "title": "alex", "admin": True},
                    {"id": 916, "title": "anna", "admin": False, "protected": False},
                ]})  # fmt: skip
            if path == "/api/home/users/916/switch" and request.method == "POST" and token == KEY:
                if not switch:
                    return httpx.Response(403, text="")
                return httpx.Response(200, text='<user authenticationToken="anna-account"/>')
            if path == "/api/v2/resources" and token == "anna-account":
                return httpx.Response(200, json=[
                    {"clientIdentifier": "other", "provides": "server", "accessToken": "x"},
                    {"clientIdentifier": "MID", "provides": "server", "accessToken": "anna-srv"},
                ])  # fmt: skip
            return httpx.Response(404, json={})
        assert request.method == "GET", f"write to the media server: {request.url}"
        if path == "/identity":
            return httpx.Response(200, json={"MediaContainer": {"machineIdentifier": "MID"}})
        if path == "/accounts" and token == KEY:
            return httpx.Response(200, json={"MediaContainer": {"Account": [
                {"id": 1, "name": "alex"}, {"id": 916, "name": "anna"}]}})  # fmt: skip
        if path == "/status/sessions/history/all":
            return httpx.Response(200, json={"MediaContainer": {}})
        if path == "/library/sections":
            return httpx.Response(
                200, json={"MediaContainer": {"Directory": [{"key": "1", "type": "movie"}]}}
            )
        if path == "/library/sections/1/all":
            marks = {KEY: owner_marks, "anna-srv": profile_marks}.get(token)
            if marks is None:
                return httpx.Response(401, json={})
            rows = [{"ratingKey": k, "type": "movie", "viewCount": 1, "lastViewedAt": 1_700_000_000}
                    for k in marks]  # fmt: skip
            return httpx.Response(200, json={"MediaContainer": {"Metadata": rows}})
        if path.startswith("/library/metadata/"):
            keys = path.rsplit("/", 1)[1].split(",")
            rows = [
                {"ratingKey": k, "type": "movie", "Guid": [{"id": f"tmdb://{k}"}],
                 "Media": [{"Part": [{"file": f"/data/Films/{k}.mkv"}]}]}
                for k in keys
            ]  # fmt: skip
            return httpx.Response(200, json={"MediaContainer": {"Metadata": rows}})
        return httpx.Response(404, json={})

    return handler, calls


def plex_evidence(monkeypatch, handler):
    from torrentlinker.media_server_watch import Plex

    monkeypatch.setattr(
        net, "client", lambda **kw: httpx.Client(transport=httpx.MockTransport(handler))
    )
    servers = SimpleNamespace(
        sources=lambda: [(Plex("plex", "http://plex:32400", KEY),
                          [{"server": "/data", "local": "/library"}])]
    )  # fmt: skip
    from dataclasses import replace

    units = [
        film_unit("/library/Films/10.mkv", "10"),
        replace(film_unit("/library/Films/11.mkv", "11"), key="film:2"),
    ]
    return MediaServersWatch(servers).evidence("default", units)  # type: ignore[arg-type]


def test_each_plex_home_profile_counts_with_its_own_watched_flags(monkeypatch):
    """Plex keeps a profile's watched flags per profile, and its history may list none of them."""
    handler, calls = plex_home(["10", "11"], ["10"])
    evidence = plex_evidence(monkeypatch, handler)
    assert evidence["film:1"].everyone and not evidence["film:2"].everyone
    assert evidence["film:2"].anyone
    # Only plex.tv's profile switch is a POST: the media server itself is only read.
    assert [c for c in calls if c[0] != "GET"] == [("POST", "plex.tv/api/home/users/916/switch")]


def test_a_profile_plex_tv_will_not_open_is_read_from_the_history_only(monkeypatch):
    handler, _ = plex_home(["10", "11"], ["10"], switch=False)
    evidence = plex_evidence(monkeypatch, handler)
    assert not any(e.everyone for e in evidence.values())


def test_a_server_without_plex_home_keeps_the_history_reading(monkeypatch):
    handler, _ = plex_home(["10", "11"], ["10"], home=False)
    evidence = plex_evidence(monkeypatch, handler)
    assert not any(e.everyone for e in evidence.values())
