"""Approvers claim answers once; failed sends remain retryable without leaking secrets."""

from concurrent.futures import ThreadPoolExecutor

import pytest

from tests.film_support import request_storage_snapshot
from tests.test_members_requests import server as requests_server
from tests.test_members_signin import PASSWORD, member
from tests.test_web_jobs import login
from torrentlinker.accounts import OWNER, Caps, Permission
from torrentlinker.member_requests import Release, Requests


@pytest.fixture
def server(tmp_path):
    yield from requests_server.__wrapped__(tmp_path)


RELEASE = Release("a" * 40, "Example.2025.1080p", 100, "Example", "2025")


def test_first_approver_wins_and_own_answers_are_unread(tmp_path):
    from torrentlinker.accounts import Accounts

    accounts = Accounts(tmp_path)
    requests = Requests(accounts)
    row = requests.ask(OWNER, RELEASE)

    def answer(actor):
        try:
            return requests.answer(row["id"], actor)
        except ValueError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        answers = list(pool.map(answer, [OWNER, "another"]))
    assert sum(a is not None for a in answers) == 1
    assert requests.get(row["id"])["state"] == "accepted"
    assert requests.get(row["id"])["unread"]
    with pytest.raises(ValueError):
        requests.cancel(OWNER, row["id"])
    accounts.close()


def test_wish_resolution_records_over_quota(tmp_path):
    from torrentlinker.accounts import Accounts

    accounts = Accounts(tmp_path)
    person = accounts.create("Lea", "lea", {Permission.WISH})
    accounts.set_caps(person, Caps(bytes_per_week=10))
    requests = Requests(accounts)
    row = requests.wish(person, "Example")
    result = requests.answer(row["id"], OWNER, release=RELEASE)
    assert result["infohash"] == RELEASE.infohash
    assert "weekly quota" in result["answer"]
    assert requests.review()[0]["events"][-1]["state"] == "accepted"
    accounts.close()


def test_approval_permissions_failure_and_retry(server, monkeypatch):
    app, browser = server
    requests = app.state.requests
    requester = member(app, "lea", Permission.REQUEST)
    row = requests.ask(requester, RELEASE)
    browser.post("/api/login", json={"login": "lea", "password": PASSWORD})
    path = f"/api/requests/{row['id']}"
    assert browser.post(path + "/accept", json={}).status_code == 403
    assert browser.get("/api/requests/review").status_code == 403
    browser.cookies.clear()
    login(browser)
    sent = []

    app.state.request_storage.snapshot = request_storage_snapshot
    monkeypatch.setattr(app.state.request_approval, "receipt", lambda *_: False)

    def fail(infohash, *_):
        sent.append(infohash)
        raise ValueError("https://secret:password@tracker/private")

    monkeypatch.setattr(app.state.request_approval, "send", fail)
    result = browser.post(path + "/accept", json={})
    assert result.status_code == 200
    assert result.json()["state"] == "send_failed"
    assert "secret" not in result.text
    assert browser.post(path + "/accept", json={}).status_code == 409
    monkeypatch.setattr(
        app.state.request_approval, "send", lambda infohash, *_: sent.append(infohash)
    )
    result = browser.post(path + "/retry", json={})
    assert result.json()["state"] == "sent"
    assert sent == [RELEASE.infohash, RELEASE.infohash]
    assert browser.post(path + "/retry", json={}).status_code == 409


@pytest.mark.parametrize("confirmed", [True, False])
def test_client_handoff_requires_receipt(monkeypatch, confirmed):
    from types import SimpleNamespace

    import torrentlinker.request_approval as module
    from torrentlinker.request_approval import RequestApproval

    sent = []
    client = SimpleNamespace(torrents=lambda **kwargs: [])
    setup = SimpleNamespace(
        client=lambda: client, store=object(), settings=SimpleNamespace(path_mappings=[])
    )
    operations = SimpleNamespace(
        run=lambda request, stop, progress: {
            "rows": [{"hash": RELEASE.infohash, "outcome": "sent" if confirmed else "failed"}]
        }
    )
    media = SimpleNamespace(
        setup=lambda _client: setup,
        tracker_enqueue=lambda client, setup, infohash: (
            sent.append(infohash) or {"tracker": "c411"}
        ),
        agent=SimpleNamespace(
            setup=SimpleNamespace(settings=SimpleNamespace(default_client_id="default")),
            for_client=lambda _client: operations,
        ),
    )
    monkeypatch.setattr(module, "entries", lambda _store: [])
    approval = RequestApproval(media)
    if confirmed:
        approval.send(RELEASE.infohash)
    else:
        with pytest.raises(ValueError, match="did not confirm"):
            approval.send(RELEASE.infohash)
    assert sent == [RELEASE.infohash]
    client.torrents = lambda **kwargs: [SimpleNamespace(hash=RELEASE.infohash, save_path="/films")]
    approval.send(RELEASE.infohash)
    assert sent == [RELEASE.infohash]  # Retry detects a previous successful send.


@pytest.mark.parametrize("query", ["Example", "director name"])
def test_wish_search_caches_authoritative_releases(monkeypatch, query):
    from dataclasses import dataclass
    from types import SimpleNamespace

    import torrentlinker.torrent_search as search
    from torrentlinker.request_approval import RequestApproval
    from torrentlinker.zen import ZenProfile

    @dataclass
    class Facts:
        title: str = "Example"
        kind: str = "movie"
        year: int = 2025

    candidate = SimpleNamespace(
        infohash=RELEASE.infohash,
        title=RELEASE.name,
        size=100,
        seeders=4,
        categories=(1,),
        published_at=0,
    )
    seen = []

    def find(indexer, params):
        seen.append(params)
        return SimpleNamespace(rows=[candidate], details={RELEASE.infohash: Facts()})

    monkeypatch.setattr(search, "native_search", find)
    cache = {}
    setup = SimpleNamespace(
        indexer=lambda: object(),
        settings=SimpleNamespace(default_client_id="default", release_score={}, zen=ZenProfile()),
    )
    media = SimpleNamespace(
        setup=lambda client: setup,
        agent=SimpleNamespace(setup=setup),
        _tracker_cache=lambda client, kind: cache if kind == "tracker-new" else {},
        tracker_films=lambda *args, **kwargs: {"rows": []},
        _tracker_save=lambda client, kind, key, entry: cache.update({key: entry}),
        _score=lambda *args: {"score": 87},
    )
    choices = RequestApproval(media).choices(query)
    assert seen == [{"name": query, "category": "1"}]
    [choice] = choices
    assert (choice["hash"], choice["name"], choice["size"], choice["score"]) == (
        RELEASE.infohash,
        RELEASE.name,
        100,
        87,
    )
    assert choice["torrent_note"] is not None and choice["estimated_zen_per_day"] is not None
    assert choice["catalogue"]["title"] == "Example"
    assert next(iter(cache.values()))["releases"][0]["category"] == 1


def test_restart_requires_retry_and_completed_media_becomes_available(tmp_path):
    from types import SimpleNamespace

    from torrentlinker.accounts import Accounts
    from torrentlinker.media_tracker import film_key
    from torrentlinker.request_approval import RequestApproval

    accounts = Accounts(tmp_path)
    requests = Requests(accounts)
    row = requests.ask(OWNER, RELEASE)
    requests.answer(row["id"], OWNER)
    requests.recover_sends()
    assert requests.get(row["id"])["state"] == "send_failed"
    requests.answer(row["id"], OWNER, retry=True)
    requests.move(row["id"], "sent", "")
    torrent = SimpleNamespace(hash=RELEASE.infohash, progress=0.5)
    setup = SimpleNamespace(
        client=lambda: SimpleNamespace(torrents=lambda **kwargs: [torrent]),
        settings=SimpleNamespace(default_client_id="default"),
    )
    films = {}
    media = SimpleNamespace(
        setup=lambda _client: setup,
        agent=SimpleNamespace(setup=setup),
        _library_films=lambda _client: films,
        film_of_release=lambda infohash: "",
    )
    approval = RequestApproval(media)
    approval.refresh(requests)
    assert requests.get(row["id"])["state"] == "downloading"
    torrent.progress = 1
    approval.refresh(requests)
    assert requests.get(row["id"])["state"] == "downloading"
    films[film_key(RELEASE.title, RELEASE.year)] = {}
    approval.refresh(requests)
    assert requests.get(row["id"])["state"] == "available"
    accounts.close()


def test_a_season_becomes_available_when_its_torrent_completes_and_the_library_is_left_alone(
    tmp_path,
):
    # Every 15 s: a season pack never matched a library film by its name, so it stayed
    # "downloading" and the whole library was read again each time.
    from types import SimpleNamespace

    from torrentlinker.accounts import Accounts
    from torrentlinker.member_requests import FilmAsk
    from torrentlinker.request_approval import RequestApproval

    accounts = Accounts(tmp_path)
    requests = Requests(accounts)
    season = requests.ask_film(OWNER, FilmAsk("tv-1:1", "Show · saison 1", "2020", 100))
    film = requests.ask(OWNER, RELEASE)
    for row, infohash in ((season, "b" * 40), (film, RELEASE.infohash)):
        requests.answer(row["id"], OWNER, release=Release(infohash, "x", 100, "x", ""))
        requests.move(row["id"], "sent", "")
    torrents = {h: SimpleNamespace(hash=h, progress=0.5) for h in ("b" * 40, RELEASE.infohash)}
    setup = SimpleNamespace(
        client=lambda: SimpleNamespace(torrents=lambda **kwargs: list(torrents.values())),
        settings=SimpleNamespace(default_client_id="default"),
    )
    reads = []
    media = SimpleNamespace(
        setup=lambda _client: setup,
        agent=SimpleNamespace(setup=setup),
        _library_films=lambda client: reads.append(client) or {},
        film_of_release=lambda infohash: "",
    )
    approval = RequestApproval(media)
    approval.refresh(requests)
    assert reads == []  # nothing complete: no reason to look at the library
    torrents["b" * 40].progress = 1
    approval.refresh(requests)
    assert requests.get(season["id"])["state"] == "available"
    assert reads == []
    torrents[RELEASE.infohash].progress = 1
    approval.refresh(requests)
    assert reads == ["default"]
    accounts.close()


def test_c411_margin_across_clients_distinguishes_unknown_and_zero():
    from types import SimpleNamespace

    from torrentlinker.request_approval import RequestApproval

    settings = SimpleNamespace(
        default_client_id="a",
        client_profiles=[SimpleNamespace(id=k, enabled=True) for k in ("a", "b")],
    )
    account = {"uploaded_actual": 80, "uploaded_total": 80, "downloaded_total": 100}
    setup = SimpleNamespace(
        settings=settings,
        profile_workspace=lambda: SimpleNamespace(
            state=lambda: {
                "api": account,
                "api_stale": True,
                "api_updated_at": 123,
            }
        ),
    )

    def torrent(site):
        return SimpleNamespace(
            hash="a" * 40, size=100, name="Example", progress=0.5, tracker=site, trackers=()
        )

    rows = {
        "a": [torrent("https://other.example/announce")],
        "b": [torrent("https://tk.c411.tw/announce")],
    }
    media = SimpleNamespace(
        agent=SimpleNamespace(setup=setup),
        setup=lambda k: SimpleNamespace(
            client=lambda: SimpleNamespace(torrents=lambda **_: rows[k])
        ),
    )
    approval = RequestApproval(media)
    margin = approval.margin(0)
    assert margin["capacity"] == 0 and margin["stale"] and margin["updated_at"] == 123
    assert margin["downloading"] == 50 and [r["client_id"] for r in margin["transfers"]] == ["b"]
    account.update(uploaded_total=880, uploaded_credit=800)
    assert approval.margin(0)["capacity"] == 1000
    del account["uploaded_total"]
    assert approval.margin(0)["capacity"] is None
    rows["a"] = [torrent("")]
    assert approval.margin(0)["unattributed_bytes"] == 50
    assert approval.margin(0)["downloading"] is None
    del rows["a"]
    assert approval.margin(0)["unavailable_clients"] == ["a"]


def test_client_receipt_requires_same_mapped_folder():
    from types import SimpleNamespace

    from torrentlinker.domain import PathMapping
    from torrentlinker.request_approval import RequestApproval

    torrent = SimpleNamespace(hash=RELEASE.infohash, save_path="/remote/films")
    setup = SimpleNamespace(
        settings=SimpleNamespace(path_mappings=[PathMapping("/mnt", "/remote")]),
        client=lambda: SimpleNamespace(torrents=lambda **_: [torrent]),
    )
    approval = RequestApproval(SimpleNamespace(setup=lambda _: setup))
    assert approval.receipt("a", RELEASE.infohash, "/mnt/films")
    with pytest.raises(ValueError, match="different Download Folder"):
        approval.receipt("a", RELEASE.infohash, "/mnt/new")


def test_legacy_failed_send_recovers_its_client_receipt_before_measuring_disk(server, monkeypatch):
    app, browser = server
    login(browser)
    requests = app.state.requests
    row = requests.ask("owner", RELEASE)
    requests.answer(row["id"], "owner", release=RELEASE)
    requests.recover_sends()
    assert requests.send_target(row["id"]) == ("", "")
    monkeypatch.setattr(app.state.request_approval, "received_folder", lambda *_: "/old")
    monkeypatch.setattr(
        app.state.request_approval, "send", lambda *_: pytest.fail("duplicate send")
    )
    monkeypatch.setattr(
        app.state.request_storage, "snapshot", lambda *_: pytest.fail("already present")
    )
    retry = browser.post(f"/api/requests/{row['id']}/retry", json={})
    assert retry.status_code == 200 and retry.json()["state"] == "sent"
    assert requests.send_target(row["id"]) == ("default", "/old")
