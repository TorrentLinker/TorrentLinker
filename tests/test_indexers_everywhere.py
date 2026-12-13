"""ADR-0032: Search, RSS and the download queue accept every configured Indexer. A second fake
Torznab stands for an Indexer imported from Prowlarr; c411 is its fake native API. Nothing here
reaches a real Indexer or client."""

import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from tests.fake_qbit import FakeQbit
from tests.test_send import release
from tests.test_torrent_search import FACETS, TREE
from tests.test_web_jobs import finished, login
from tests.test_web_search import HASHES, c411_listing
from torrentlinker import net
from torrentlinker.config import IndexerSettings
from torrentlinker.domain import Torrent
from torrentlinker.torrent_meta import read_torrent
from torrentlinker.web.app import create_app

KEY = "NEBULA-SECRET"


class Nebula:
    """An imported Torznab Indexer: a few results, one torrent file, a switchable refusal."""

    def __init__(self, data: bytes, infohash: str):
        self.data, self.infohash = data, infohash
        self.requests: list[httpx.Request] = []
        self.refuse: httpx.Response | None = None
        self.magnet_only = False

    def item(self, title: str, infohash: str, url: str, category: int = 2000) -> str:
        return (
            f"<item><title>{title}</title><size>5001</size><link>https://nebula.example/t/1</link>"
            f'<enclosure url="{url}"/>'
            f'<torznab:attr name="infohash" value="{infohash}"/>'
            f'<torznab:attr name="category" value="{category}"/>'
            '<torznab:attr name="seeders" value="9"/></item>'
        )

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path == "/file":
            return httpx.Response(200, content=self.data)
        if self.refuse is not None:
            return self.refuse
        if request.url.params.get("t") == "caps":
            return httpx.Response(200, text="<caps><categories/></caps>")
        url = (
            f"magnet:?xt=urn:btih:{self.infohash}"
            if self.magnet_only
            else f"https://nebula.example/file?apikey={KEY}"
        )
        body = self.item("Film.2020.1080p.Nebula", self.infohash, url)
        return httpx.Response(
            200,
            text='<rss xmlns:torznab="http://torznab.com/schemas/2015/feed"><channel>'
            + body
            + "</channel></rss>",
        )


def route(monkeypatch, nebula: Nebula, seen: list):
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.host == "nebula.example":
            return nebula.handler(request)
        path = request.url.path
        if path == "/api/categories":
            return httpx.Response(
                200, json={"data": [{**r, "color": "#3B82F6"} for r in TREE["data"]]}
            )
        if path.endswith("filter-options"):
            return httpx.Response(200, json=FACETS)
        if path == "/api/torrents":
            return httpx.Response(200, json=c411_listing(request))
        return httpx.Response(200, text="<caps><categories/></caps>")

    monkeypatch.setattr(
        net, "client", lambda **kwargs: httpx.Client(transport=httpx.MockTransport(handler))
    )


class DownloadingClient(FakeQbit):
    def check(self):
        return "fake"

    def folder_settings(self):
        return []


@pytest.fixture
def world(tmp_path, monkeypatch):
    data = release(tmp_path)
    infohash = read_torrent(data).infohash
    nebula, seen = Nebula(data, infohash), []
    route(monkeypatch, nebula, seen)
    root = tmp_path / "media"
    root.mkdir()
    (root / "existing.epub").write_bytes(b"book")
    client = DownloadingClient()
    client.by_hash["a" * 40] = Torrent(
        "a" * 40, "Existing", Path("/downloads"), files={"existing.epub": 4}
    )
    app = create_app(
        tmp_path / "config",
        password="test-password-long",
        roots=(root,),
        connector=lambda *args: client,
        monitor_verifications=False,
    )
    with TestClient(app) as browser:
        login(browser)
        browser.post(
            "/api/setup/client", json={"client": "qbittorrent", "host": "https://b.example"}
        )
        saved = browser.post(
            "/api/setup/indexer", json={"url": "https://c411.org/api", "api_key": "c411-key"}
        )
        assert saved.status_code == 200, saved.text
        browser.post(
            "/api/setup/folder",
            json={"local": str(root), "client_path": "/downloads", "purpose": "download"},
        )
        setup = app.state.agent_service.setup
        setup.settings.indexers.append(
            IndexerSettings(
                url="https://nebula.example/api", id="nebula", name="Nebula", source="prowlarr"
            )
        )
        setup.secrets.update({"indexer-key-nebula": KEY})
        yield app, browser, nebula, client, infohash, seen


def job(browser, body: dict, *, ok: bool = True) -> dict:
    created = browser.post("/api/jobs", json=body)
    assert created.status_code == 202, created.text
    done = finished(browser, created.json()["id"])
    assert (done["status"] == "completed") is ok, done
    return done["result"] if ok else done


def test_search_options_list_every_indexer_with_a_key(world):
    app, browser, *_ = world
    options = job(browser, {"kind": "search-options"})
    assert options["trackers"] == ["c411", "nebula"]
    assert [(i["id"], i["label"], i["source"], i["feed"]) for i in options["indexers"]] == [
        ("c411", "c411", "Tracker", True),
        ("nebula", "Nebula", "Prowlarr", False),
    ]
    setup = app.state.agent_service.setup
    setup.secrets.update({"indexer-key-nebula": ""})  # an Indexer without a key is not offered
    assert job(browser, {"kind": "search-options"})["trackers"] == ["c411"]


def test_search_lists_an_imported_indexer_beside_c411_and_sends_one_to_the_client(world):
    app, browser, nebula, client, infohash, seen = world
    result = job(browser, {"kind": "search", "query": "film", "trackers": ["c411", "nebula"]})
    by_tracker = {}
    for row in result["rows"]:
        by_tracker.setdefault(row["tracker"], []).append(row)
    assert [r["hash"] for r in by_tracker["c411"]] == HASHES
    [row] = by_tracker["nebula"]
    assert row["hash"] == infohash and row["title"] == "Film.2020.1080p.Nebula"
    assert KEY not in json.dumps(result)
    assert result["indexers"]["nebula"]["kept"] == 1
    assert any(r.url.host == "nebula.example" and r.url.params.get("q") == "film" for r in seen)

    receipt = job(browser, {"kind": "enqueue", "hashes": [infohash]})
    assert receipt["queued"] == 1
    [queued] = browser.get("/api/queue").json()
    assert queued["tracker"] == "nebula" and KEY not in json.dumps(queued)

    sent = job(browser, {"kind": "send-queue"})
    assert sent["added"] == 1 and sent["rows"][0]["outcome"] == "sent"
    assert client.downloads == [infohash]
    fetch = [r for r in nebula.requests if r.url.path == "/file"]
    assert len(fetch) == 1 and fetch[0].url.params["apikey"] == KEY  # through its own key
    assert browser.get("/api/queue").json() == []


def test_downloads_and_searches_share_the_indexers_own_pacer(world):
    app, browser, nebula, *_ = world
    setup = app.state.agent_service.setup
    held = setup.indexer_for("nebula")
    assert setup.indexer_for("nebula") is held  # one pacer for its searches and its downloads
    assert held.pacer is setup.indexer_for("nebula").pacer
    job(browser, {"kind": "search", "query": "film", "trackers": ["nebula"]})
    assert setup.indexer_for("nebula") is held


def test_an_indexer_that_does_not_answer_never_hides_c411s_rows(world):
    app, browser, nebula, *_ = world
    nebula.refuse = httpx.Response(401)
    result = job(browser, {"kind": "search", "query": "film", "trackers": ["c411", "nebula"]})
    assert [r["hash"] for r in result["rows"]] == HASHES
    assert "refused the API key" in result["indexers"]["nebula"]["error"]
    assert KEY not in json.dumps(result)


def test_c411_can_be_switched_off_for_a_search(world):
    app, browser, nebula, client, infohash, seen = world
    before = len(seen)
    result = job(browser, {"kind": "search", "query": "film", "trackers": ["nebula"]})
    assert [r["tracker"] for r in result["rows"]] == ["nebula"]
    assert not [r for r in seen[before:] if r.url.host != "nebula.example"]  # c411 not asked


def test_a_magnet_only_result_is_refused_with_a_clear_message(world):
    app, browser, nebula, client, infohash, seen = world
    nebula.magnet_only = True
    result = job(browser, {"kind": "search", "query": "film", "trackers": ["nebula"]})
    assert [r["hash"] for r in result["rows"]] == [infohash]
    failed = job(browser, {"kind": "enqueue", "hashes": [infohash]}, ok=False)
    assert "Nebula provided only a magnet link" in failed["error"]
    assert ".torrent file is required" in failed["error"]
    assert browser.get("/api/queue").json() == [] and client.downloads == []


def test_an_unknown_indexer_is_refused_by_the_request(world):
    _, browser, *_ = world
    created = browser.post("/api/jobs", json={"kind": "search", "trackers": ["bad id!"]})
    assert created.status_code == 422


def test_an_rss_subscription_polls_an_imported_indexer_by_query(world):
    app, browser, nebula, client, infohash, seen = world
    options = browser.get("/api/feed-options").json()
    assert [i["id"] for i in options["indexers"]] == ["c411", "nebula"]
    # An Indexer without a feed needs a title to search for.
    bare = browser.post("/api/feeds/preview", json={"name": "N", "tracker": "nebula"})
    assert bare.status_code == 422
    from torrentlinker.feeds import Subscription

    with pytest.raises(ValueError, match="has no feed"):
        Subscription(name="N", tracker="nebula")
    assert Subscription(name="N", tracker="c411").query == ""  # c411 has its feed
    definition = {
        "name": "Nebula films",
        "tracker": "nebula",
        "query": "film",
        "categories": [2000],
        "mode": "review_only",
    }
    preview = browser.post("/api/feeds/preview", json=definition).json()
    [row] = preview["rows"]
    assert row["infohash"] == infohash and row["tracker"] == "nebula"
    assert row["metadata"]["tracker"] == "nebula" and KEY not in json.dumps(preview)
    saved = browser.post("/api/feeds", json={"subscription": definition}).json()
    refreshed = browser.post(f"/api/feeds/{saved['id']}/refresh").json()
    assert refreshed["status"] == "refreshed"
    assert [f["tracker"] for f in browser.get("/api/feeds").json()] == ["nebula"]
    assert any(r.url.host == "nebula.example" and r.url.params.get("cat") == "2000" for r in seen)

    folder = Path(app.state.agent_service.setup.roots[0])
    selection = browser.post(
        "/api/feed-selections", json={"name": "pick", "hashes": [infohash]}
    ).json()
    queued = browser.post(
        f"/api/feed-selections/{selection['id']}/enqueue",
        json={"client_id": "default", "folder": str(folder)},
    )
    assert queued.status_code == 200, queued.text
    [entry] = browser.get("/api/queue").json()
    assert entry["tracker"] == "nebula" and KEY not in json.dumps(entry)
    sent = job(browser, {"kind": "send-queue"})
    assert sent["added"] == 1 and client.downloads == [infohash]
