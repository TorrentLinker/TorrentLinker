"""Requests name any TMDb title, with releases from every Indexer (#279; ADR-0033), at the web
API seam. TMDb is a fake, c411 and a second Indexer answer from a fake transport and qBittorrent is
the fake client: nothing reaches a real tracker, client or TMDb."""
# ruff: noqa: F811

from __future__ import annotations

import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from tests.film_support import request_storage_snapshot, seed_index
from tests.test_follows import DUNE, GB, DownloadingClient, FakeTmdb, Indexers, item
from tests.test_members_signin import member, sign_in
from tests.test_send import release
from tests.test_web_jobs import login
from torrentlinker import net
from torrentlinker.accounts import OWNER, Accounts, Caps, Permission
from torrentlinker.config import IndexerSettings
from torrentlinker.domain import Torrent
from torrentlinker.member_requests import Requests
from torrentlinker.tmdb import TmdbInfo
from torrentlinker.torrent_meta import read_torrent
from torrentlinker.web.app import create_app

SHOW = "95396"
NAME = "Dune.Part.Two.2024.MULTi.1080p.WEB.H264-GRP"
SHOW_PACK = "Severance.S01.MULTi.1080p.WEB.H264-GRP"
KEY = "NEBULA-SECRET"


class Tmdb(FakeTmdb):
    """The films of FakeTmdb and one series."""

    def details(self, tmdb_id, media_type):
        if media_type == "tv":
            raw = {"seasons": [{"season_number": n} for n in (0, 1, 2)]}
            return TmdbInfo(SHOW, "tv", "Severance", "Severance", "2022", "Une série.", raw)
        return super().details(tmdb_id, media_type)

    def search_titles(self, query, media_type):
        if media_type == "tv":
            return [{"id": int(SHOW), "name": "Severance", "first_air_date": "2022-02-18"}]
        return self.search_movies(query)


@pytest.fixture
def house(tmp_path, monkeypatch):
    data = release(tmp_path)
    infohash = read_torrent(data).infohash
    indexers = Indexers(data)
    monkeypatch.setattr(
        net, "client", lambda **kw: httpx.Client(transport=httpx.MockTransport(indexers.handler))
    )
    root = tmp_path / "media"
    root.mkdir()
    (root / "existing.epub").write_bytes(b"book")  # what the client reads to verify the folder
    client = DownloadingClient()
    client.by_hash["a" * 40] = Torrent(
        "a" * 40, "Existing", Path("/downloads"), files={"existing.epub": 4}
    )
    app = create_app(
        tmp_path / "config",
        members_enabled=True,
        password="test-password-long",
        roots=(root,),
        connector=lambda *args: client,
        monitor_verifications=False,
    )

    def snapshot(client_id, category=None, destination_id=""):
        found = request_storage_snapshot(client_id, category, destination_id)
        found["destinations"][0]["local_path"] = str(root)  # a real Download Folder
        return found

    app.state.request_storage.snapshot = snapshot
    app.state.house_root = root
    with TestClient(app) as browser:
        login(browser)
        browser.post(
            "/api/setup/client", json={"client": "qbittorrent", "host": "https://b.example"}
        )
        browser.post(
            "/api/setup/indexer", json={"url": "https://c411.org/api", "api_key": "c411-key"}
        )
        folder = browser.post(
            "/api/setup/folder",
            json={"local": str(root), "client_path": "/downloads", "purpose": "download"},
        )
        assert folder.status_code == 200, folder.text
        service = app.state.agent_service
        service.setup.settings.indexers.append(
            IndexerSettings(
                url="https://nebula.example/api", id="nebula", name="Nebula", source="prowlarr"
            )
        )
        service.setup.secrets.update({"indexer-key-nebula": KEY, "tmdb-api-key": "tmdb"})
        service.media.tmdb_client = lambda key: Tmdb()
        indexers.items["nebula.example"] = [
            item(NAME, infohash, indexers.url(), tmdb=DUNE, size=8 * GB, seeders=40)
        ]
        yield app, browser, client, infohash, indexers
        browser.cookies.clear()


def as_owner(browser):
    browser.cookies.clear()
    login(browser)


def test_a_member_asks_for_a_film_no_catalogue_holds_and_never_sees_a_release(house):
    app, browser, client, infohash, _ = house
    member(app, "lea", Permission.FILMS, Permission.REQUEST)
    sign_in(browser, "lea")
    found = browser.get("/api/requests/titles", params={"q": "dune", "type": "movie"}).json()
    assert found["titles"][0]["tmdb_id"] == DUNE and "release" not in str(found).lower()
    asked = browser.post("/api/requests/title", json={"tmdb_id": DUNE, "type": "movie"})
    assert asked.status_code == 200, asked.text
    [row] = asked.json()["requests"]
    assert row["film"] == f"tmdb-{DUNE}" and row["state"] == "pending"
    again = browser.post("/api/requests/title", json={"tmdb_id": DUNE, "type": "movie"})
    assert again.status_code == 409  # one Request per Member and title


def test_the_approver_picks_among_every_indexers_releases_and_the_member_sees_none(
    house, monkeypatch
):
    app, browser, client, infohash, _ = house
    seed_index(
        app.state.agent_service.media,
        {DUNE: ("Dune : Deuxième partie", "Dune: Part Two", "2024", ["SF"], "12", 166)},
        [("c411", "a" * 40, "Dune.Part.Two.2024.MULTi.720p.WEB.x264-TEAM", 3 * GB, 30, DUNE)],
    )
    member(app, "lea", Permission.FILMS, Permission.REQUEST)
    member(app, "hugo", Permission.FILMS, Permission.REQUEST)
    for name in ("lea", "hugo"):
        sign_in(browser, name)
        assert browser.post(
            "/api/requests/title", json={"tmdb_id": DUNE, "type": "movie"}
        ).is_success
    as_owner(browser)
    review = browser.get("/api/requests/review").json()["requests"]
    [entry] = [r for r in review if r["film"] == f"tmdb-{DUNE}"]
    sources = {r["hash"]: r["tracker"] for r in entry["releases"]}
    assert sources == {"a" * 40: "c411", infohash: "nebula"}  # the Catalogue and the Indexer
    best = max(entry["releases"], key=lambda r: r["score"] if r["score"] is not None else -1)
    assert entry["preselected"] == best["hash"]
    assert KEY not in str(review)
    sent = []
    monkeypatch.setattr(
        app.state.request_approval, "send_live", lambda found, *_: sent.append(found["hash"])
    )
    answered = browser.post(f"/api/requests/{entry['id']}/accept", json={"infohash": infohash})
    assert answered.status_code == 200, answered.text
    assert answered.json()["state"] == "sent" and sent == [infohash]
    # Both Members share the real size, and neither sees a release name, size or source.
    rows = app.state.requests.review(group=False)
    assert {r["size"] for r in rows} == {-(-read_size(app, infohash) // 2)}
    for name in ("lea", "hugo"):
        sign_in(browser, name)
        body = browser.get("/api/requests")
        text = body.text.lower()
        assert "nebula" not in text and "web.h264" not in text and infohash not in text
        mine = body.json()["requests"][0]
        assert not {"infohash", "release", "chosen_size", "quoted"} & set(mine)


def read_size(app, infohash) -> int:
    return app.state.requests.review(group=False)[0]["chosen_size"]


def test_a_member_asks_for_seasons_of_any_series_and_the_approver_finds_packs_live(house):
    app, browser, client, infohash, indexers = house
    indexers.items["nebula.example"] = [
        item(SHOW_PACK, infohash, indexers.url(), tmdb=SHOW, size=30 * GB, category=5000)
    ]
    member(app, "lea", Permission.SERIES, Permission.REQUEST)
    sign_in(browser, "lea")
    found = browser.get("/api/requests/titles", params={"q": "Severance", "type": "tv"})
    [series] = found.json()["titles"]
    assert series["seasons"] == 2
    assert series["season_numbers"] == [1, 2]
    bad = browser.post("/api/requests/title", json={"tmdb_id": SHOW, "type": "tv", "seasons": [9]})
    assert bad.status_code == 409
    asked = browser.post(
        "/api/requests/title", json={"tmdb_id": SHOW, "type": "tv", "seasons": [1]}
    )
    assert asked.status_code == 200, asked.text
    assert asked.json()["requests"][0]["film"] == f"tv-{SHOW}:1"
    as_owner(browser)
    [entry] = [r for r in browser.get("/api/requests/review").json()["requests"] if r["film"]]
    [pack] = entry["releases"]
    assert pack["hash"] == infohash and pack["tracker"] == "nebula" and pack["covers"] == [1]
    assert entry["preselected"] == infohash


def test_title_search_offers_only_known_regular_seasons(house, monkeypatch):
    app, browser, *_ = house
    member(app, "lea", Permission.SERIES, Permission.REQUEST)
    sign_in(browser, "lea")
    original = Tmdb.details

    def details(self, tmdb_id, media_type):
        info = original(self, tmdb_id, media_type)
        info.raw["seasons"] = [{"season_number": n} for n in (0, 3, 3, "1", "unknown", -1)] + [None]
        return info

    monkeypatch.setattr(Tmdb, "details", details)
    [series] = browser.get("/api/requests/titles", params={"q": "Severance", "type": "tv"}).json()[
        "titles"
    ]
    assert series["seasons"] == 2 and series["season_numbers"] == [1, 3]
    assert (
        browser.post(
            "/api/requests/title", json={"tmdb_id": SHOW, "type": "tv", "seasons": [2]}
        ).status_code
        == 409
    )


def test_a_member_without_the_series_permission_cannot_ask_for_a_series(house):
    app, browser, *_ = house
    member(app, "lea", Permission.FILMS, Permission.REQUEST)
    sign_in(browser, "lea")
    assert browser.get("/api/requests/titles", params={"q": "Severance", "type": "tv"}).json() == {
        "titles": []
    }
    refused = browser.post(
        "/api/requests/title", json={"tmdb_id": SHOW, "type": "tv", "seasons": [1]}
    )
    assert refused.status_code == 403


def test_a_title_with_no_quote_charges_the_real_size_at_acceptance(tmp_path):
    accounts = Accounts(tmp_path)
    lea = accounts.create("Lea", "lea", {Permission.REQUEST})
    accounts.set_caps(lea, Caps(bytes_per_week=GB))
    requests = Requests(accounts)
    from torrentlinker.member_requests import FilmAsk, Release

    asked = requests.ask_film(lea, FilmAsk("tmdb-9", "Rare", "1970", 0))
    assert asked["size"] == 0 and asked["quoted"] is None  # nothing to quote yet
    row = requests.answer(
        asked["id"], OWNER, release=Release("c" * 40, "Rare.1970", 4 * GB, "Rare")
    )
    assert row["size"] == 4 * GB  # the quota is charged the real size, flagged beyond quota
    assert "beyond" in requests.review()[0]["events"][-1]["note"]


def test_pending_wishes_become_requests_on_upgrade_and_share_by_title(tmp_path):
    accounts = Accounts(tmp_path)
    lea = accounts.create("Lea", "lea", {Permission.WISH})
    hugo = accounts.create("Hugo", "hugo", {Permission.WISH})
    requests = Requests(accounts)
    now = time.time()
    with requests.db:
        for who, title in ((lea, "Ponyo"), (hugo, "ponyo"), (lea, "Akira")):
            requests.db.execute(
                "INSERT INTO requests (id, account, kind, origin_kind, state, title, year, note,"
                " created, updated) VALUES (?, ?, 'wish', 'wish', 'pending', ?, '2008', '', ?, ?)",
                (f"{who}-{title}", who, title, now, now),
            )
        requests.db.execute(
            "INSERT INTO requests (id, account, kind, origin_kind, state, title, year, note,"
            " created, updated) VALUES ('old', ?, 'wish', 'wish', 'refused', 'Old', '', '', 1, 1)",
            (lea,),
        )
    upgraded = Requests(accounts)  # the upgrade: opening the store converts them
    rows = {r["id"]: r for r in upgraded.mine(lea) + upgraded.mine(hugo)}
    assert {r["kind"] for r in rows.values() if r["state"] == "pending"} == {"request"}
    assert rows[f"{lea}-Ponyo"]["film"] == rows[f"{hugo}-ponyo"]["film"] != ""
    assert rows[f"{lea}-Akira"]["film"] != rows[f"{lea}-Ponyo"]["film"]
    assert rows["old"]["kind"] == "wish"  # history stays as it was
    [shared] = [e for e in upgraded.review() if e["title"] in ("Ponyo", "ponyo")]
    assert sorted(shared["requesters"]) == ["Hugo", "Lea"]
    assert upgraded.get(f"{lea}-Ponyo")["film"] == upgraded.get(f"{hugo}-ponyo")["film"]


def test_a_release_found_live_goes_to_the_download_folder_the_approver_chose(house, monkeypatch):
    app, browser, client, infohash, _ = house
    chosen = app.state.house_root / "chosen"
    chosen.mkdir()
    original = app.state.request_storage.snapshot

    def snapshot(client_id, category=None, destination_id=""):
        found = original(client_id, category, destination_id)
        found["destinations"][0]["local_path"] = str(chosen)
        return found

    app.state.request_storage.snapshot = snapshot
    queued = []
    follows = app.state.agent_service.feed_control.follows
    enqueue = follows._enqueue

    def spy(row, found, folder=None):
        queued.append((found["hash"], folder))
        return enqueue(row, found, folder)

    monkeypatch.setattr(follows, "_enqueue", spy)
    member(app, "lea", Permission.FILMS, Permission.REQUEST)
    sign_in(browser, "lea")
    browser.post("/api/requests/title", json={"tmdb_id": DUNE, "type": "movie"})
    as_owner(browser)
    [entry] = [r for r in browser.get("/api/requests/review").json()["requests"] if r["film"]]
    browser.post(
        f"/api/requests/{entry['id']}/accept",
        json={"infohash": infohash, "destination": str(chosen)},
    )
    assert queued == [(infohash, chosen)]  # not the category's own folder


def test_an_anime_series_needs_the_anime_permission(house, monkeypatch):
    app, browser, *_ = house
    original = Tmdb.details

    def anime(self, tmdb_id, media_type):
        info = original(self, tmdb_id, media_type)
        if media_type == "tv":
            info.raw.update(genres=[{"id": 16}], origin_country=["JP"])
        return info

    monkeypatch.setattr(Tmdb, "details", anime)
    member(app, "lea", Permission.SERIES, Permission.REQUEST)
    member(app, "hugo", Permission.ANIME, Permission.REQUEST)
    body = {"tmdb_id": SHOW, "type": "tv", "seasons": [1]}
    sign_in(browser, "lea")
    assert browser.post("/api/requests/title", json=body).status_code == 403
    sign_in(browser, "hugo")
    assert browser.post("/api/requests/title", json=body).status_code == 200
