"""Import users and pending requests from Seerr and Ombi (#272), at the web API seam.

A fake Seerr (and a fake Ombi) answers at the network edge and fails the test on any request that
is not a GET. TMDb is a fake too: nothing here reaches a real Seerr, tracker or TMDb."""

from __future__ import annotations

import json

import httpx
import pytest
from fastapi.testclient import TestClient

from tests.test_follows import DUNE
from tests.test_members_signin import PASSWORD, sign_in
from tests.test_title_requests import SHOW, Tmdb
from tests.test_web_jobs import login
from torrentlinker import net
from torrentlinker.accounts import OWNER, Permission
from torrentlinker.web.app import create_app

URL = "http://seerr.test"
KEY = "disposable-seerr-key"
FURIOSA = "786892"
SECRETS = ("PRIVATE-HASH", "PRIVATE-TOKEN", "PRIVATE-PLEX")


class Seerr:
    """GETs answer; any other method is recorded as a violation."""

    def __init__(self) -> None:
        self.violations: list[str] = []
        self.calls: list[str] = []
        self.users = [
            {"id": 1, "email": "owner@x.test", "displayName": "Admin", "username": "admin",
             "password": SECRETS[0], "plexToken": SECRETS[2], "apiKey": SECRETS[1]},
            {"id": 2, "email": "lea@x.test", "displayName": "Léa", "plexToken": SECRETS[2],
             "jellyfinAuthToken": SECRETS[1]},
            {"id": 3, "email": "hugo@x.test", "username": "hugo"},
        ]  # fmt: skip
        self.quotas = {
            1: {},
            2: {"movie": {"limit": 2, "days": 7}, "tv": {"limit": 0, "days": 7}},
            3: {"movie": {"limit": 10, "days": 30}, "tv": {"limit": 3, "days": 14}},
        }
        pending = {"status": 1, "type": "movie", "media": {"tmdbId": int(DUNE)}}
        self.requests = [
            {"id": 10, **pending, "requestedBy": {"id": 2}},
            {"id": 11, **pending, "media": {"tmdbId": int(FURIOSA)}, "requestedBy": {"id": 2}},
            {"id": 12, "status": 1, "type": "tv", "media": {"tmdbId": int(SHOW)},
             "requestedBy": {"id": 3}, "seasons": [{"seasonNumber": 1}]},
            {"id": 13, **pending, "requestedBy": {"id": 3}},
            {"id": 14, **{**pending, "status": 2}, "requestedBy": {"id": 3}},
            {"id": 15, **pending, "media": {"tmdbId": 999}, "requestedBy": {"id": 2}},
        ]  # fmt: skip

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.method != "GET":
            self.violations.append(f"{request.method} {request.url.path}")
            return httpx.Response(405)
        assert request.headers["X-Api-Key"] == KEY
        path = request.url.path.removeprefix("/api/v1/")
        self.calls.append(path)
        if path == "status":
            return httpx.Response(200, json={"version": "3.5.2"})
        skip = int(request.url.params.get("skip", 0))
        if path == "user":
            return httpx.Response(
                200, json={"pageInfo": {}, "results": self.users[skip : skip + 100]}
            )
        if path.startswith("user/") and path.endswith("/quota"):
            return httpx.Response(200, json=self.quotas[int(path.split("/")[1])])
        if path == "request":
            return httpx.Response(
                200, json={"pageInfo": {}, "results": self.requests[skip : skip + 100]}
            )
        return httpx.Response(404)


class Films(Tmdb):
    def details(self, tmdb_id, media_type):
        if str(tmdb_id) == "999":
            raise KeyError("unknown")
        return super().details(tmdb_id, media_type)


@pytest.fixture
def house(tmp_path, monkeypatch):
    seerr = Seerr()
    monkeypatch.setattr(
        net, "client", lambda **kw: httpx.Client(transport=httpx.MockTransport(seerr.handler))
    )
    root = tmp_path / "media"
    root.mkdir()
    app = create_app(
        tmp_path / "config",
        members_enabled=True,
        password="test-password-long",
        roots=(root,),
        monitor_verifications=False,
    )
    with TestClient(app) as browser:
        login(browser)
        service = app.state.agent_service
        service.setup.secrets.update({"tmdb-api-key": "tmdb"})
        service.media.tmdb_client = lambda key: Films()
        yield app, browser, seerr


BODY = {"kind": "seerr", "url": URL, "api_key": KEY}


def test_a_preview_proposes_members_and_reads_nothing_it_may_not(house):
    app, browser, seerr = house
    found = browser.post("/api/seerr/preview", json=BODY)
    assert found.status_code == 200, found.text
    body = found.json()
    by_name = {u["name"]: u for u in body["users"]}
    assert set(by_name) == {"Admin", "Léa", "hugo"}
    assert by_name["Léa"]["requests_per_week"] == 2  # 2 films per 7 days, no series limit
    assert by_name["hugo"]["requests_per_week"] == 3 + 2  # 10 per 30 days (3) + 3 per 14 days (2)
    assert by_name["Admin"]["requests_per_week"] is None
    assert body["requests"] == {"pending": 5, "other": 1, "imported": 0}
    assert not any(secret in found.text for secret in SECRETS)
    assert not seerr.violations
    assert app.state.accounts.members() == []  # a preview creates nothing


def test_an_import_invites_members_with_links_and_asks_their_pending_requests(house):
    app, browser, seerr = house
    run = browser.post(
        "/api/seerr/import",
        json={**BODY, "users": ["2", "3"], "base": "http://tl.test"},
    )
    assert run.status_code == 200, run.text
    body = run.json()
    assert [i["name"] for i in body["invited"]] == ["Léa", "hugo"]
    assert all(i["link"].startswith("http://tl.test/join#") for i in body["invited"])
    assert not any(secret in run.text for secret in SECRETS)
    accounts = app.state.accounts
    members = {m["name"]: m for m in accounts.members()}
    assert set(members) == {"Léa", "hugo"} and all(m["invited"] for m in members.values())
    lea = accounts.actor(members["Léa"]["id"])
    assert lea and lea.holds(Permission.REQUEST) and not lea.holds(Permission.MANAGE_MEMBERS)
    assert accounts.caps(members["Léa"]["id"]).requests_per_week == 2
    # No password was imported: an invited Member cannot sign in until they choose one.
    rows = accounts.db.execute("SELECT password FROM accounts WHERE id<>?", (OWNER,)).fetchall()
    assert all(not r["password"] for r in rows)
    results = {r["request"]: r["result"] for r in body["requests"]}
    # TMDb does not know title 999: it is reported, never made a Request.
    assert results == {
        "10": "request", "11": "request", "12": "request", "13": "request", "15": "unknown_title",
    }  # fmt: skip
    mine = app.state.requests.mine(members["hugo"]["id"])
    assert {r["film"] for r in mine} == {f"tv-{SHOW}:1", f"tmdb-{DUNE}"}
    assert {r["film"] for r in app.state.requests.mine(members["Léa"]["id"])} == {
        f"tmdb-{DUNE}",
        f"tmdb-{FURIOSA}",
    }
    assert not seerr.violations and not any(c.startswith("user") and "?" in c for c in seerr.calls)


def test_a_second_import_adds_only_what_is_new_and_a_user_not_chosen_asks_nothing(house):
    app, browser, seerr = house
    first = browser.post("/api/seerr/import", json={**BODY, "users": ["2"], "base": "http://tl"})
    assert first.status_code == 200
    skipped = {r["request"]: r["result"] for r in first.json()["requests"]}
    assert skipped["12"] == "no_member" and skipped["13"] == "no_member"
    again = browser.post("/api/seerr/import", json={**BODY, "base": "http://tl"}).json()
    assert [i["name"] for i in again["invited"]] == ["Admin", "hugo"]
    assert {r["request"] for r in again["requests"]} == {"12", "13"}  # Léa's are not asked twice
    assert {s["reason"] for s in again["skipped"]} == {"already_imported"}
    assert len(app.state.accounts.members()) == 3
    assert not seerr.violations


def test_the_routes_are_for_the_owner_and_a_bad_address_is_refused(house):
    app, browser, seerr = house
    assert browser.post("/api/seerr/import", json={**BODY, "base": "tl"}).status_code == 400
    assert app.state.accounts.members() == []  # refused before anything was created
    bad = browser.post("/api/seerr/preview", json={**BODY, "url": "http://user:pw@seerr.test"})
    assert bad.status_code == 400
    account = app.state.accounts.create("Lea", "lea", {Permission.REQUEST}, password=PASSWORD)
    assert account
    sign_in(browser, "lea")
    assert browser.post("/api/seerr/preview", json=BODY).status_code == 403
    assert browser.post("/api/seerr/import", json=BODY).status_code == 403


class Ombi:
    def __init__(self) -> None:
        self.violations: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.method != "GET":
            self.violations.append(request.method)
            return httpx.Response(405)
        assert request.headers["ApiKey"] == KEY
        path = request.url.path.removeprefix("/api/v1/")
        if path == "Identity/Users":
            return httpx.Response(
                200,
                json=[{"id": "u1", "userName": "lea", "alias": "Léa", "emailAddress": "l@x.test",
                       "password": SECRETS[0]}],
            )  # fmt: skip
        if path == "Request/movie":
            return httpx.Response(
                200,
                json=[
                    {"id": 1, "theMovieDbId": DUNE, "requestedUserId": "u1", "approved": False},
                    {"id": 2, "theMovieDbId": FURIOSA, "requestedUserId": "u1", "approved": True},
                ],
            )
        return httpx.Response(404)


def test_ombi_users_and_pending_films_are_read_the_same_way(house, monkeypatch):
    app, browser, _ = house
    ombi = Ombi()
    monkeypatch.setattr(
        net, "client", lambda **kw: httpx.Client(transport=httpx.MockTransport(ombi.handler))
    )
    body = {"kind": "ombi", "url": "http://ombi.test", "api_key": KEY}
    run = browser.post("/api/seerr/import", json={**body, "base": "http://tl.test"})
    assert run.status_code == 200, run.text
    assert [i["name"] for i in run.json()["invited"]] == ["Léa"]
    assert [r["result"] for r in run.json()["requests"]] == ["request"]
    assert SECRETS[0] not in run.text and not ombi.violations
    assert browser.post("/api/seerr/preview", json=body).json()["users"][0]["imported"]


def test_jellyfin_imported_member_signs_in_with_the_same_server_and_id(house, monkeypatch):
    app, owner, seerr = house
    server = "9fcad10fe4004f1790963173148ea15c"
    user = "13bc57313c2644558779e86f35fa09df"
    seerr.users[1]["jellyfinUserId"] = user
    saved_id = server
    posts = []

    def answer(request):
        path = request.url.path
        if request.url.host == "seerr.test":
            if path == "/api/v1/settings/jellyfin":
                return httpx.Response(200, json={"serverId": server, "apiKey": SECRETS[1]})
            return seerr.handler(request)
        assert request.url.host == "jellyfin.invalid"
        if path == "/Users":
            return httpx.Response(200, json=[{"Id": user, "Name": "Léa"}])
        if path == "/System/Info/Public":
            return httpx.Response(200, json={"Id": server})
        if path == "/Users/AuthenticateByName":
            assert request.method == "POST"
            assert json.loads(request.content) == {"Username": "lea", "Pw": "example"}
            posts.append(path)
            return httpx.Response(
                200,
                json={
                    "ServerId": saved_id,
                    "User": {"Id": user, "Name": "lea"},
                    "AccessToken": SECRETS[1],
                },
            )
        assert path == "/Sessions/Logout"
        assert request.headers["X-Emby-Token"] == SECRETS[1]
        return httpx.Response(204)

    monkeypatch.setattr(
        net, "client", lambda **kw: httpx.Client(transport=httpx.MockTransport(answer))
    )
    assert owner.post(
        "/api/media-servers/jellyfin/connect",
        json={"url": "http://jellyfin.invalid", "api_key": "test-key"},
    ).is_success
    assert owner.post("/api/members/jellyfin/settings", json={"enabled": True}).is_success
    imported = owner.post(
        "/api/seerr/import",
        json={**BODY, "users": ["2"], "base": "http://tl.test", "requests": False},
    ).json()["invited"][0]
    member = TestClient(app, headers={"X-TorrentLinker": "1"})
    login_body = {"provider": "jellyfin", "login": "lea", "password": "example"}
    saved_id = "95664bd4211c46d29192b40313fe723b"
    assert member.post("/api/login", json=login_body).status_code == 401
    saved_id = server
    assert member.post("/api/login", json=login_body).json() == {"ok": True}
    assert app.state.accounts.session(member.cookies["tl_session"])[0] == imported["account"]
    assert (
        owner.post("/api/links/inspect", json={"token": imported["link"].split("#")[1]}).status_code
        == 404
    )
    assert len(posts) == 2


def test_overlapping_imports_create_one_member_and_one_set_of_requests(house):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    app, owner, _ = house
    barrier = Barrier(2)

    def send():
        browser = TestClient(app, headers={"X-TorrentLinker": "1"}, cookies=owner.cookies)
        try:
            barrier.wait(timeout=10)
            response = browser.post(
                "/api/seerr/import", json={**BODY, "users": ["2"], "base": "http://tl"}
            )
            assert response.is_success, response.text
            return response.json()
        finally:
            browser.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: send(), range(2)))
    assert sum(len(run["invited"]) for run in results) == 1
    [member] = app.state.accounts.members()
    assert len(app.state.requests.mine(member["id"])) == 2


def test_a_failed_import_resumes_after_completed_member_and_request_writes(house, monkeypatch):
    app, owner, _ = house
    body = {**BODY, "users": ["2"], "base": "http://tl"}
    titles = app.state.title_requests
    ask = titles.ask

    def interrupted(*args, **kwargs):
        [made] = ask(*args, **kwargs)
        # Even if the Member cancels this Request before the Import resumes, the same
        # Source record must not recreate it.
        app.state.requests.move(made["id"], "cancelled", OWNER, "Cancelled")
        raise RuntimeError("interrupted after the Request was stored")

    monkeypatch.setattr(titles, "ask", interrupted)
    interrupted_response = owner.post("/api/seerr/import", json=body)
    assert interrupted_response.status_code == 502, interrupted_response.text
    [first] = app.state.accounts.members()
    monkeypatch.setattr(titles, "ask", ask)
    again = owner.post("/api/seerr/import", json=body)
    assert again.is_success, again.text
    assert again.json()["invited"] == []
    assert [m["id"] for m in app.state.accounts.members()] == [first["id"]]
    dune = [r for r in app.state.requests.mine(first["id"]) if r["film"] == f"tmdb-{DUNE}"]
    assert len(dune) == 1 and dune[0]["state"] == "cancelled"


def test_reimport_preserves_a_manual_link_when_the_imported_identity_is_pending(house, monkeypatch):
    app, owner, seerr = house
    server, old, new = "1" * 32, "2" * 32, "3" * 32
    store = app.state.jellyfin_members
    monkeypatch.setattr(store, "address", lambda: "http://jellyfin.invalid")
    monkeypatch.setattr(store, "server_id", lambda _: server)
    monkeypatch.setattr(store, "choices", lambda: [{"id": old, "name": "Manual"}])
    monkeypatch.setattr(store, "authenticate", lambda *args: (server, new, "Pending"))
    store.configure(True)
    body = {**BODY, "users": ["2"], "requests": False, "base": "http://tl"}
    [invite] = owner.post("/api/seerr/import", json=body).json()["invited"]
    store.link(invite["account"], old)
    assert store.sign_in("pending", "test") is None
    seerr.users[1]["jellyfinUserId"] = new

    def handler(request):
        if request.url.path.endswith("/settings/jellyfin"):
            return httpx.Response(200, json={"serverId": server})
        return seerr.handler(request)

    monkeypatch.setattr(
        net, "client", lambda **kw: httpx.Client(transport=httpx.MockTransport(handler))
    )
    preview = owner.post("/api/seerr/preview", json=BODY).json()
    assert next(u for u in preview["users"] if u["id"] == "2")["needs_jellyfin_link"]
    response = owner.post("/api/seerr/import", json=body)
    assert response.is_success, response.text
    assert response.json()["skipped"] == [{"user": "2", "reason": "jellyfin_conflict"}]
    assert store.state()["linked"][invite["account"]]["id"] == old
    assert store.state()["pending"] == [{"id": new, "name": "Pending"}]


def test_existing_json_import_is_migrated_and_can_link_without_another_invitation(
    house, monkeypatch
):
    app, _, seerr = house
    member_id = app.state.accounts.create("Migrated", "migrated", {Permission.REQUEST})
    config = app.state.agent_service.setup.path.parent
    source = "seerr@" + URL
    (config / "seerr-import.json").write_text(
        json.dumps(
            {
                source: {
                    "users": {"2": member_id},
                    "requests": ["10"],
                    "jellyfin_checked": [],
                }
            }
        )
    )
    server, uid = "1" * 32, "2" * 32
    seerr.users[1]["jellyfinUserId"] = uid

    def answer(request):
        if request.url.path.endswith("/settings/jellyfin"):
            return httpx.Response(200, json={"serverId": server})
        return seerr.handler(request)

    monkeypatch.setattr(
        net, "client", lambda **kw: httpx.Client(transport=httpx.MockTransport(answer))
    )
    reopened = create_app(
        config, members_enabled=True, password="test-password-long", monitor_verifications=False
    )
    store = reopened.state.jellyfin_members
    monkeypatch.setattr(store, "address", lambda: "http://jellyfin.invalid")
    monkeypatch.setattr(store, "server_id", lambda _: server)
    store.configure(True)
    with TestClient(reopened) as owner:
        login(owner)
        preview = owner.post("/api/seerr/preview", json=BODY).json()
        row = next(u for u in preview["users"] if u["id"] == "2")
        assert row["imported"] and row["needs_jellyfin_link"]
        assert preview["requests"]["imported"] == 1
        body = {**BODY, "users": ["2"], "base": "http://tl", "requests": False}
        result = owner.post("/api/seerr/import", json=body).json()
        assert result["invited"] == []
        assert result["skipped"] == [{"user": "2", "reason": "jellyfin_linked"}]
        assert [m["id"] for m in reopened.state.accounts.members()] == [member_id]
        assert store.state()["linked"][member_id]["id"] == uid
        store.link(member_id, "")
        owner.post("/api/seerr/import", json=body)
        assert not store.state()["linked"]  # a later manual unlink survives re-import


def test_unreadable_previous_import_blocks_only_imports_and_recovers_when_restored(house):
    app, owner, _ = house
    journal = app.state.agent_service.setup.path.parent / "seerr-import.json"
    journal.write_text("{")
    assert owner.get("/api/members").is_success
    response = owner.post("/api/seerr/import", json={**BODY, "base": "http://tl"})
    assert response.status_code == 400
    assert "journal" in response.json()["detail"]
    assert app.state.accounts.members() == []
    journal.write_text("{}")
    assert owner.post("/api/seerr/preview", json=BODY).is_success
