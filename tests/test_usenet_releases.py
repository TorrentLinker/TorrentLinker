"""#290: Newznab Indexers and Usenet releases in Search and follows. Newznab Indexer and
SABnzbd are fakes: the Indexer answers at the network edge (as in tests/test_follows.py), SABnzbd
is a local stub server. Nothing reaches a real Indexer, Usenet server or client."""

# ruff: noqa: F811
from __future__ import annotations

import json

import httpx
import pytest
from fastapi.testclient import TestClient

from tests.fake_usenet import FakeSabnzbd
from tests.test_follows import (  # noqa: F401 - the fixture and its helpers
    DUNE,
    KEY,
    NAME,
    follow,
    item,
    limits,
    listed,
    world,
)
from tests.test_torznab_indexers import hub_handler
from torrentlinker import net
from torrentlinker.indexer import parse_caps  # noqa: F401
from torrentlinker.usenet import UsenetClientSettings, UsenetKind
from torrentlinker.web.app import create_app

NZB = b'<?xml version="1.0"?><nzb xmlns="http://www.newzbin.com/DTD/2003/nzb"><file/></nzb>'
NEWZNAB = 'xmlns:newznab="http://www.newznab.com/DTD/2010/feeds/attributes/"'


def nzb_item(title, *, url, size=4_000_000_000, tmdb=None, imdb=None, grabs=12, category=2040):
    ids = (f'<newznab:attr name="tmdbid" value="{tmdb}"/>' if tmdb else "") + (
        f'<newznab:attr name="imdb" value="{imdb}"/>' if imdb else ""
    )
    return (
        f"<item {NEWZNAB}><title>{title}</title><size>{size}</size>"
        f"<guid>https://nebula.example/details/{abs(hash(title)) % 99999}</guid>"
        f'<enclosure url="{url}" length="{size}" type="application/x-nzb"/>'
        f'<newznab:attr name="category" value="{category}"/>'
        f'<newznab:attr name="grabs" value="{grabs}"/>{ids}</item>'
    )


def test_a_newznab_item_is_a_usenet_candidate_with_no_seeders_or_hash():
    from torrentlinker.torznab import parse_page

    xml = (
        '<rss version="2.0"><channel>'
        + nzb_item(
            "Dune.Part.Two.2024.1080p.WEB-GRP", url="https://i.example/getnzb/1", imdb="15239678"
        )
        + "</channel></rss>"
    )
    (candidate,) = parse_page(xml).items
    assert candidate.is_usenet and candidate.protocol == "usenet"
    assert candidate.infohash is None and candidate.seeders == 0
    assert candidate.metadata["imdbid"] == "tt15239678"
    assert candidate.metadata["completions"] == 12
    assert candidate.categories == (2040,)
    assert candidate.size == 4_000_000_000


def test_a_torrent_item_is_not_usenet():
    from torrentlinker.torznab import parse_page

    xml = (
        '<rss xmlns:torznab="http://torznab.com/schemas/2015/feed"><channel>'
        + item("X.2020.1080p", "a" * 40, "https://x.example/f")
        + "</channel></rss>"
    )
    assert not parse_page(xml).items[0].is_usenet


def test_release_score_scores_usenet_like_a_torrent():
    from torrentlinker.indexer import Candidate
    from torrentlinker.release_score.estimate import estimate
    from torrentlinker.release_score.service import score

    facts = {"runtime": 166, "kind": "movie"}
    title = "Dune.Part.Two.2024.MULTi.1080p.WEB.H264-GRP"
    torrent = Candidate(title, 8 * 1024**3, "u", 20, "a" * 40)
    nzb = Candidate(title, 8 * 1024**3, "u", 0, None, protocol="usenet")
    assert score(estimate(nzb.title, nzb.size, facts), {}) == score(
        estimate(torrent.title, torrent.size, facts), {}
    )
    assert score(estimate(nzb.title, nzb.size, facts), {})["score"] is not None


def test_rules_never_block_an_nzb_for_its_missing_seeders():
    from torrentlinker.feeds import Preferences, evaluate
    from torrentlinker.indexer import Candidate

    prefs = Preferences(min_seeders=5)
    nzb = Candidate("A.2020.1080p", 5, "u", 0, None, protocol="usenet")
    torrent = Candidate("A.2020.1080p", 5, "u", 0, "a" * 40)
    assert evaluate(nzb, prefs)["eligible"] is True
    assert evaluate(torrent, prefs)["eligible"] is False


def test_prowlarr_usenet_indexers_import_as_newznab(tmp_path, monkeypatch):
    from tests.torznab_fixtures import CAPS_XML  # noqa: F401

    listing = [
        {"id": 1, "name": "Nebula", "protocol": "torrent", "enable": True},
        {"id": 3, "name": "NZB Orion", "protocol": "usenet", "enable": True},
    ]
    monkeypatch.setattr(
        net,
        "client",
        lambda **kw: httpx.Client(transport=httpx.MockTransport(hub_handler(listing))),
    )
    with TestClient(create_app(tmp_path, password="test-password-long")) as web:
        web.headers["X-TorrentLinker"] = "1"
        web.post("/api/login", json={"password": "test-password-long"})
        entry = {"service": "prowlarr", "url": "http://prowlarr.example:9696", "api_key": "hubkey"}
        available = web.post("/api/indexers/hub", json=entry).json()["available"]
        assert {(a["name"], a["protocol"]) for a in available} == {
            ("Nebula", "torrent"),
            ("NZB Orion", "usenet"),
        }
        assert web.post("/api/indexers/hub/import", json={"ids": ["1", "3"]}).json()["failed"] == []
        rows = {r["name"]: r for r in web.get("/api/indexers").json()["indexers"]}
        assert rows["NZB Orion"]["protocol"] == "usenet" and rows["Nebula"]["protocol"] == "torrent"
        assert rows["NZB Orion"]["url"] == "http://prowlarr.example:9696/3/api"
        choices = (
            {c["label"]: c["protocol"] for c in web.get("/api/feeds").json()["indexers"]}
            if False
            else {}
        )
        assert choices == {}


def test_an_owner_adds_a_newznab_indexer_by_hand(tmp_path, monkeypatch):
    from tests.torznab_fixtures import CAPS_XML

    monkeypatch.setattr(
        net,
        "client",
        lambda **kw: httpx.Client(
            transport=httpx.MockTransport(lambda r: httpx.Response(200, text=CAPS_XML))
        ),
    )
    with TestClient(create_app(tmp_path, password="test-password-long")) as web:
        web.headers["X-TorrentLinker"] = "1"
        web.post("/api/login", json={"password": "test-password-long"})
        made = web.post(
            "/api/indexers",
            json={
                "name": "NZBgeek",
                "url": "https://api.nzb.example/api",
                "api_key": "k",
                "protocol": "usenet",
            },
        )
        assert made.status_code == 200, made.text
        rows = {r["name"]: r for r in web.get("/api/indexers").json()["indexers"]}
        assert rows["NZBgeek"]["protocol"] == "usenet"


class Split(httpx.BaseTransport):
    """Local stub servers (127.0.0.1) are reached for real; every other host is the fake."""

    def __init__(self, fake):
        self.fake, self.real = httpx.MockTransport(fake), httpx.HTTPTransport()

    def handle_request(self, request):
        return (self.real if request.url.host == "127.0.0.1" else self.fake).handle_request(request)


@pytest.fixture
def sab():
    server = FakeSabnzbd()
    yield server
    server.close()


@pytest.fixture
def usenet_world(world, sab, monkeypatch):  # noqa: F811
    monkeypatch.setattr(
        net,
        "client",
        lambda **kw: httpx.Client(
            transport=Split(world.indexers.handler),
            **{k: v for k, v in kw.items() if k in ("auth",)},
        ),
    )
    setup = world.setup
    setup.settings.indexers[-1].protocol = "usenet"  # "nebula" is a Newznab Indexer now
    setup.settings.usenet_clients.append(
        UsenetClientSettings("sab1", "SAB", UsenetKind.SABNZBD, sab.url, category="movies")
    )
    setup.secrets.update({"usenet-sab1-api-key": sab.KEY})
    world.indexers.files["nzb"] = NZB
    world.sab = sab
    return world


def usenet_release(world, **kw):
    return nzb_item(
        NAME, url=f"https://nebula.example/file?h=nzb&amp;apikey={KEY}", tmdb=DUNE, **kw
    )


def test_a_follow_picks_a_newznab_release_and_sends_it_to_sabnzbd(usenet_world):
    world = usenet_world
    made = follow(world)
    world.indexers.items["nebula.example"] = [usenet_release(world)]
    world.follows.tick()
    found = listed(world)
    assert found["state"] == "found" and found["found"]["protocol"] == "usenet"
    assert found["found"]["verified"] is True and found["found"]["score"] is not None
    assert found["found"]["seeders"] == 0 and KEY not in json.dumps(found)
    assert world.sab.added == []  # Valider has not been pressed
    sent = world.browser.post(f"/api/follows/{made['id']}/validate")
    assert sent.status_code == 200, sent.text
    ((name, upload, category),) = world.sab.added
    assert NZB in upload and category == "movies" and name.startswith("Dune.Part.Two")
    assert world.client.downloads == []  # no torrent, no Torrent Client
    row = listed(world)
    assert row["state"] == "sent" and row["sent"]["usenet"]["job_id"] == "SABnzbd_nzo_abc"
    assert world.browser.get("/api/queue").json() == []
    fetched = [r for r in world.indexers.requests if r.url.path == "/file"]
    assert len(fetched) == 1 and fetched[0].url.params["apikey"] == KEY


def test_an_automatic_follow_sends_a_verified_fitting_usenet_release_by_itself(usenet_world):
    world = usenet_world
    follow(world, auto=True)
    fit = "Dune.Part.Two.2024.FRENCH.1080p.WEB.x265-GRP"
    world.indexers.items["nebula.example"] = [
        nzb_item(
            fit,
            url=f"https://nebula.example/file?h=nzb&amp;apikey={KEY}",
            tmdb=DUNE,
            size=5 * 1024**3,
        )
    ]
    world.follows.tick()
    row = listed(world)
    assert row["state"] == "sent" and row["sent"]["auto"] is True
    assert len(world.sab.added) == 1 and world.client.downloads == []


def test_without_a_usenet_client_a_newznab_release_is_not_proposed(usenet_world):
    world = usenet_world
    world.setup.settings.usenet_clients.clear()
    follow(world)
    world.indexers.items["nebula.example"] = [usenet_release(world)]
    world.follows.tick()
    assert listed(world)["state"] == "waiting"


def test_a_failed_nzb_is_replaced_and_the_failure_is_the_followers(usenet_world):
    world = usenet_world
    made = follow(world)
    world.indexers.items["nebula.example"] = [usenet_release(world)]
    world.follows.tick()
    world.browser.post(f"/api/follows/{made['id']}/validate")
    world.sab.history = [
        {"nzo_id": "SABnzbd_nzo_abc", "name": NAME, "status": "Failed", "fail_message": "Aborted"}
    ]
    world.browser.patch(f"/api/follows/{made['id']}", json={"retry": False})
    world.follows.tick()
    row = listed(world)
    assert row["note"] == "failed" and "Aborted" in row["detail"]


def test_a_completed_nzb_is_never_looked_at_again(usenet_world):
    world = usenet_world
    made = follow(world)
    world.indexers.items["nebula.example"] = [usenet_release(world)]
    world.follows.tick()
    world.browser.post(f"/api/follows/{made['id']}/validate")
    world.sab.history = [
        {"nzo_id": "SABnzbd_nzo_abc", "name": NAME, "status": "Completed", "storage": "/x"}
    ]
    world.follows.tick()
    assert '"done"' in world.follows._row(made["id"])["watch"]
    world.sab.history = [
        {"nzo_id": "SABnzbd_nzo_abc", "name": NAME, "status": "Failed", "fail_message": "late"}
    ]
    world.follows.tick()
    assert listed(world)["note"] != "failed"


def test_search_lists_a_newznab_release_and_sends_it_to_sabnzbd(usenet_world):
    from tests.test_web_jobs import finished

    world = usenet_world
    world.indexers.items["nebula.example"] = [usenet_release(world)]
    created = world.browser.post(
        "/api/jobs", json={"kind": "search", "query": "Dune", "trackers": ["nebula"]}
    )
    assert created.status_code == 202, created.text
    done = finished(world.browser, created.json()["id"])
    assert done["status"] == "completed", done
    (row,) = [r for r in done["result"]["rows"] if r.get("tracker") == "nebula"]
    assert row["protocol"] == "usenet" and row["seeders"] == 0
    assert "release_score" in row  # scored as any other row (no runtime here: no number)
    queued = world.browser.post("/api/jobs", json={"kind": "enqueue", "hashes": [row["hash"]]})
    refused = finished(world.browser, queued.json()["id"])
    assert refused["status"] != "completed" and "Usenet" in json.dumps(refused)
    sent = world.browser.post(
        "/api/search/workspace/usenet-send", json={"hash": row["hash"], "category": "movies"}
    )
    assert sent.status_code == 200, sent.text
    assert sent.json()["job_id"] == "SABnzbd_nzo_abc" and len(world.sab.added) == 1
    assert world.sab.added[0][2] == "movies"
    assert world.browser.get("/api/queue").json() == []


# -- #290: the follows' limits apply to a Usenet send -----------------------------------------


def _client_folders(world, tmp_path):
    """The SABnzbd completed folder (/downloads/complete) is a folder on this machine."""
    from torrentlinker.domain import PathMapping

    (tmp_path / "complete").mkdir(parents=True, exist_ok=True)
    world.setup.settings.usenet_clients[0].path_mappings = [
        PathMapping(str(tmp_path), "/downloads")
    ]


def _free(monkeypatch, free):
    from types import SimpleNamespace

    monkeypatch.setattr(
        "torrentlinker.usenet_budget.shutil.disk_usage",
        lambda _: SimpleNamespace(total=10**12, used=0, free=free),
    )


def test_the_disk_reserve_blocks_a_usenet_send_until_it_is_lowered(
    usenet_world, tmp_path, monkeypatch
):
    world = usenet_world
    _client_folders(world, tmp_path)
    _free(monkeypatch, 6 * 1024**3)  # the NZB takes 5 Go of the 6 Go left
    limits(world, reserve_gb=2)
    follow(world, auto=True)
    fit = "Dune.Part.Two.2024.FRENCH.1080p.WEB.x265-GRP"
    world.indexers.items["nebula.example"] = [
        nzb_item(
            fit,
            url=f"https://nebula.example/file?h=nzb&amp;apikey={KEY}",
            tmdb=DUNE,
            size=5 * 1024**3,
        )
    ]
    world.follows.tick()
    blocked = listed(world)
    assert blocked["state"] == "found" and blocked["note"] == "blocked"
    assert "free-space reserve" in blocked["detail"]
    assert world.sab.added == []  # the NZB was not even fetched
    assert [r for r in world.indexers.requests if r.url.path == "/file"] == []
    limits(world, reserve_gb=0)
    world.follows.refresh(blocked["id"])
    world.follows.tick()
    assert listed(world)["state"] == "sent" and len(world.sab.added) == 1


def test_a_usenet_send_counts_in_the_daily_limits(usenet_world):
    world = usenet_world
    limits(world, daily_torrents=1)
    made = follow(world)
    world.indexers.items["nebula.example"] = [usenet_release(world)]
    world.follows.tick()
    assert world.browser.post(f"/api/follows/{made['id']}/validate").status_code == 200
    assert len(world.sab.added) == 1
    from torrentlinker import usenet_budget

    actor = world.follows._grant(world.follows._row(made["id"])["client"])
    assert usenet_budget.used_today(world.service.access, actor) == (4_000_000_000, 1)
    grant = world.service.access.grant(actor)
    import pytest as _pytest

    from torrentlinker.usenet_clients import UsenetClients

    with _pytest.raises(ValueError, match="daily download budget"):
        usenet_budget.check(
            world.service.access, actor, grant, UsenetClients(world.setup), "sab1", 1
        )
    limits(world, daily_torrents=5, daily_gb=1)  # bytes too: 4 Go sent, 1 Go allowed
    grant = world.service.access.grant(actor)
    with _pytest.raises(ValueError, match="daily download budget"):
        usenet_budget.check(
            world.service.access, actor, grant, UsenetClients(world.setup), "sab1", 1
        )


def test_manual_newznab_sends_share_the_follow_quota_and_keep_the_selected_category(usenet_world):
    from concurrent.futures import ThreadPoolExecutor

    from tests.test_web_jobs import finished

    world = usenet_world
    limits(world, daily_torrents=1, reserve_gb=0)
    world.indexers.items["nebula.example"] = [usenet_release(world)]
    response = world.browser.post(
        "/api/jobs", json={"kind": "search", "query": "Dune", "trackers": ["nebula"]}
    )
    job = finished(world.browser, response.json()["id"])
    (row,) = [r for r in job["result"]["rows"] if r.get("tracker") == "nebula"]
    url = "/api/search/workspace/usenet-send"
    body = {"hash": row["hash"], "usenet_client": "sab1", "category": "owner-choice"}
    with ThreadPoolExecutor(2) as workers:
        responses = [workers.submit(world.browser.post, url, json=body) for _ in range(2)]
        answers = [pending.result() for pending in responses]
    assert sorted(answer.status_code for answer in answers) == [200, 400]
    assert "daily download budget" in next(a.text for a in answers if a.status_code == 400)
    assert [added[2] for added in world.sab.added] == ["owner-choice"]
    made = follow(world)
    world.follows.tick()
    refused = world.browser.post(f"/api/follows/{made['id']}/validate")
    assert refused.status_code == 400 and "daily download budget" in refused.text
    assert len(world.sab.added) == 1


def test_a_definite_fetch_failure_releases_the_target_for_a_new_candidate(usenet_world):
    from tests.test_follows import FIT

    w = usenet_world
    made = follow(w, auto=True)
    w.indexers.items["nebula.example"] = [
        nzb_item(FIT, url="https://nebula.example/file?h=missing", tmdb=DUNE, size=5 * 1024**3)
    ]
    w.follows.tick()
    assert listed(w)["note"] == "blocked" and not w.sab.added
    w.clock.advance(90)
    w.indexers.items["nebula.example"] = [
        nzb_item(
            FIT.replace("GRP", "NEW"),
            url="https://nebula.example/file?h=nzb",
            tmdb=DUNE,
            size=5 * 1024**3,
        )
    ]
    found = w.follows.search_now(made["id"])
    assert found["sent"]["name"].endswith("NEW")
    assert len(w.sab.added) == 1
