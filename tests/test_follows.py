"""Owner film follows (#245, #246, #247; ADR-0034), at the web API seam. A fake c411 and a
second fake Indexer answer Torznab searches, a fake TMDb knows the films, a fake qBittorrent
takes the sends and the clock is ours. Nothing reaches a real Indexer, client or TMDb."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from tests.fake_qbit import FakeQbit
from tests.test_send import release
from tests.test_web_jobs import finished, login
from torrentlinker import net
from torrentlinker.config import IndexerSettings
from torrentlinker.domain import Torrent
from torrentlinker.tmdb import TmdbInfo
from torrentlinker.torrent_meta import read_torrent
from torrentlinker.web.app import create_app

KEY = "NEBULA-SECRET"
DUNE = "693134"
SECRET = "999001"
HOUR = 3600
DAY = 86400
GB = 1024**3


class FakeTmdb:
    """TMDb's answers for two films; a request for another is an error."""

    FILMS = {
        DUNE: ("Dune : Deuxième partie", "Dune: Part Two", "2024-02-28", "tt15239678", 166),
        SECRET: ("Le Film à venir", "The Film To Come", "2999-12-18", "tt9990001", 120),
        "786892": ("Furiosa : Une saga Mad Max", "Furiosa", "2024-05-22", "tt12037194", 148),
        "696506": ("Mickey 17", "Mickey 17", "2025-03-05", "tt12299608", 137),
        "915935": ("Anatomie d’une chute", "Anatomy of a Fall", "2023-08-23", "tt17009710", 151),
        "1003596": ("Avengers : Doomsday", "Avengers: Doomsday", "2999-12-18", "tt9362722", 150),
        "1003598": (
            "Avengers : Secret Wars",
            "Avengers: Secret Wars",
            "2999-12-17",
            "tt9362723",
            150,
        ),
        "969681": (
            "Spider-Man : Brand New Day",
            "Spider-Man: Brand New Day",
            "2025-07-31",
            "tt1",
            120,
        ),
    }

    def details(self, tmdb_id, media_type):
        title, original, date, imdb, runtime = self.FILMS[str(tmdb_id)]
        raw = {"release_date": date, "imdb_id": imdb, "runtime": runtime,
               "poster_path": f"/p{tmdb_id}abcdefgh.jpg", "genres": []}  # fmt: skip
        return TmdbInfo(str(tmdb_id), "movie", title, original, date[:4], "Un film.", raw)

    def certifications(self, tmdb_id, media_type):
        return []

    def genre_list(self, media_type, language):
        return [{"id": 878, "name": "Science-fiction"}]

    def search_movies(self, query):
        words = query.lower().split()
        return [
            {"id": int(k), "title": v[0], "original_title": v[1], "release_date": v[2],
             "poster_path": f"/p{k}abcdefgh.jpg", "overview": "Un film.", "genre_ids": [878]}
            for k, v in self.FILMS.items()
            if all(w in (v[0] + " " + v[1]).lower() for w in words)
        ]  # fmt: skip


def item(title, infohash, url, *, size=8 * GB, seeders=20, tmdb=None, imdb=None, category=2000):
    ids = (f'<torznab:attr name="tmdbid" value="{tmdb}"/>' if tmdb else "") + (
        f'<torznab:attr name="imdbid" value="{imdb}"/>' if imdb else ""
    )
    return (
        f"<item><title>{title}</title><size>{size}</size><link>https://x.example/t</link>"
        f'<enclosure url="{url}"/><torznab:attr name="infohash" value="{infohash}"/>'
        f'<torznab:attr name="category" value="{category}"/>'
        f'<torznab:attr name="seeders" value="{seeders}"/>{ids}</item>'
    )


class Indexers:
    """c411 and a second Indexer ("nebula"), both answering Torznab, plus the torrent file."""

    def __init__(self, data: bytes):
        self.data = data
        self.items: dict[str, list[str]] = {"c411.org": [], "nebula.example": []}
        self.movie_ids: dict[str, bool] = {"c411.org": False, "nebula.example": True}
        self.requests: list[httpx.Request] = []
        self.files: dict[str, bytes] = {}  # other torrent files, by `?h=<infohash>`

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        host, params = request.url.host, request.url.params
        if request.url.path == "/file":
            return httpx.Response(200, content=self.files.get(params.get("h", ""), self.data))
        if host not in self.items:
            return httpx.Response(200, text="<caps><categories/></caps>")
        if params.get("t") == "caps":
            movie = (
                '<searching><movie-search available="yes" supportedParams="q,imdbid,tmdbid"/>'
                "</searching>"
                if self.movie_ids[host]
                else ""
            )
            return httpx.Response(200, text=f"<caps>{movie}<categories/></caps>")
        return httpx.Response(
            200,
            text='<rss xmlns:torznab="http://torznab.com/schemas/2015/feed"><channel>'
            + "".join(self.items[host])
            + "</channel></rss>",
        )

    def url(self, host="nebula.example") -> str:
        return f"https://{host}/file?apikey={KEY}"

    def searched(self, host: str) -> list[httpx.Request]:
        return [r for r in self.requests if r.url.host == host and r.url.params.get("t") != "caps"]


class Clock:
    def __init__(self):
        self.now = 1_900_000_000.0  # 2030-03-17: after Dune, before the film to come

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class DownloadingClient(FakeQbit):
    def check(self):
        return "fake"

    def folder_settings(self):
        return []


class World:
    pass


@pytest.fixture
def world(tmp_path, monkeypatch):
    data = release(tmp_path)
    infohash = read_torrent(data).infohash
    indexers = Indexers(data)
    monkeypatch.setattr(
        net,
        "client",
        lambda **kwargs: httpx.Client(transport=httpx.MockTransport(indexers.handler)),
    )
    root = tmp_path / "media"
    films = root
    films.mkdir(parents=True)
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
            json={"local": str(films), "client_path": "/downloads", "purpose": "download"},
        )
        service = app.state.agent_service
        setup = service.setup
        setup.settings.indexers.append(
            IndexerSettings(
                url="https://nebula.example/api", id="nebula", name="Nebula", source="prowlarr"
            )
        )
        setup.secrets.update({"indexer-key-nebula": KEY, "tmdb-api-key": "tmdb"})
        service.media.tmdb_client = lambda key: FakeTmdb()
        follows = service.feed_control.follows
        clock = follows.clock = Clock()
        w = World()
        w.app, w.browser, w.indexers, w.client, w.hash = app, browser, indexers, client, infohash
        w.follows, w.clock, w.service, w.setup, w.tmp = follows, clock, service, setup, tmp_path
        w.films = films
        yield w


def follow(world, tmdb=DUNE, **body):
    made = world.browser.post("/api/follows", json={"tmdb": tmdb, **body})
    assert made.status_code == 200, made.text
    return made.json()


def listed(world, tmdb=DUNE):
    rows = world.browser.get("/api/follows").json()["follows"]
    return next(row for row in rows if row["tmdb"] == tmdb)


def settle(world, job_id):
    done = finished(world.browser, job_id)
    assert done["status"] == "completed", done
    return done


NAME = "Dune.Part.Two.2024.MULTi.1080p.WEB.H264-GRP"


def test_a_follow_finds_a_verified_release_and_waits_for_review(world):
    made = follow(world)
    assert made["state"] == "waiting" and made["note"] == "none"
    assert made["title"] == "Dune : Deuxième partie" and made["library"] == "auto"
    world.indexers.items["nebula.example"] = [
        item(NAME, world.hash, world.indexers.url(), tmdb=DUNE)
    ]
    assert world.follows.tick() == 1
    found = listed(world)
    assert found["state"] == "found" and found["found"]["indexer"] == "nebula"
    assert found["found"]["verified"] is True and found["found"]["score"] is not None
    assert KEY not in str(found)
    assert world.client.downloads == []  # Valider has not been pressed


def a_fresher(world, *releases, host="nebula.example"):
    world.indexers.items[host] = list(releases)


def test_a_film_is_followed_once_and_a_film_not_out_yet_waits_with_its_date(world):
    first, again = follow(world), follow(world)
    assert first["id"] == again["id"]
    assert len(world.browser.get("/api/follows").json()["follows"]) == 1
    wait = follow(world, SECRET)
    assert wait["state"] == "waiting" and wait["note"] == "unreleased"
    assert wait["release_date"] == "2999-12-18" and wait["last_search"] is None
    before = len(world.indexers.searched("nebula.example"))
    world.follows.tick()
    assert len(world.indexers.searched("nebula.example")) == before + 1  # Dune only


def test_a_film_the_library_holds_is_in_the_library_and_is_not_searched(world):
    import json

    world.service.media.db.execute(
        "INSERT INTO media_items VALUES (?,?,?,?,?,?,?,?)",
        (
            "lib1", "default", "/lib/Dune/dune.mkv", "/lib", 1, 0, 0,
            json.dumps(
                {"kind": "video", "title": "Dune: Part Two", "year": "2024", "tmdb_id": DUNE}
            ),
        ),
    )  # fmt: skip
    made = follow(world)
    assert made["state"] == "library"
    assert world.follows.tick() == 0 and not world.indexers.searched("nebula.example")


def test_a_search_is_paced_once_per_indexer_and_repeated_only_after_its_interval(world):
    follow(world)
    assert world.follows.tick() == 1
    searched = {h: len(world.indexers.searched(h)) for h in ("c411.org", "nebula.example")}
    assert searched == {"c411.org": 1, "nebula.example": 1}
    world.clock.advance(HOUR)
    assert world.follows.tick() == 0
    world.clock.advance(6 * HOUR)
    assert world.follows.tick() == 1
    # The caps accept a TMDb id on Nebula: searched by id there, by title and year on c411.
    last = {h: world.indexers.searched(h)[-1].url.params for h in searched}
    assert last["nebula.example"]["tmdbid"] == DUNE and last["nebula.example"]["t"] == "movie"
    assert last["c411.org"]["q"] == "Dune : Deuxième partie 2024"


def test_chercher_maintenant_runs_one_search_and_finds_the_release(world):
    made = follow(world)
    a_fresher(world, item(NAME, world.hash, world.indexers.url(), tmdb=DUNE))
    searched = world.browser.post(f"/api/follows/{made['id']}/search")
    assert searched.status_code == 200 and searched.json()["state"] == "found"
    assert len(world.indexers.searched("nebula.example")) == 1


def test_a_title_and_year_match_is_shown_for_review_and_is_never_verified(world):
    follow(world)
    a_fresher(world, item(NAME, world.hash, world.indexers.url()))  # no id on the result
    world.follows.tick()
    found = listed(world)
    assert found["state"] == "found" and found["note"] == "unverified"
    assert found["found"]["verified"] is False
    other = item("Dune.Part.Two.2021.1080p.WEB-GRP", "b" * 40, world.indexers.url(), tmdb="1")
    a_fresher(world, other)  # another film's id, and another year: never this film
    world.follows.refresh(found["id"], live=True, force=True)
    assert [c for c in world.follows._row(found["id"])["candidates"] if c["hash"] == "b" * 40] == []


def test_a_verified_release_wins_over_a_better_scored_title_only_one(world):
    follow(world)
    a_fresher(
        world,
        item(NAME, world.hash, world.indexers.url(), tmdb=DUNE, size=3 * GB, seeders=2),
        item(NAME.replace("1080p", "2160p"), "c" * 40, world.indexers.url(), size=40 * GB),
    )
    world.follows.tick()
    assert listed(world)["found"]["hash"] == world.hash


def test_ignorer_remembers_the_release_and_never_proposes_it_again(world):
    made = follow(world)
    a_fresher(
        world,
        item(NAME, world.hash, world.indexers.url(), tmdb=DUNE, seeders=50),
        item(NAME + "-B", "b" * 40, world.indexers.url(), tmdb=DUNE, size=2 * GB, seeders=1),
    )
    world.follows.tick()
    best = listed(world)["found"]["hash"]
    ignored = world.browser.post(f"/api/follows/{made['id']}/ignore").json()
    assert ignored["found"]["hash"] != best  # the next one is proposed
    second = world.browser.post(f"/api/follows/{made['id']}/ignore").json()
    assert second["found"] is None and second["state"] == "waiting" and second["note"] == "ignored"
    world.clock.advance(7 * HOUR)
    world.follows.tick()  # both come back from the Indexer: neither is proposed again
    assert listed(world)["found"] is None
    assert world.browser.post(f"/api/follows/{made['id']}/ignore").status_code == 400


def test_the_delay_picks_the_better_release_that_arrives_within_it(world):
    made = follow(world, delay=360)
    a_fresher(world, item(NAME + "-A", "a1" * 20, world.indexers.url(), tmdb=DUNE, size=1 * GB))
    world.follows.tick()
    waiting = listed(world)
    assert waiting["state"] == "waiting" and waiting["note"] == "delay" and waiting["found"] is None
    world.clock.advance(2 * HOUR)
    a_fresher(
        world,
        item(NAME + "-A", "a1" * 20, world.indexers.url(), tmdb=DUNE, size=1 * GB),
        item(NAME, world.hash, world.indexers.url(), tmdb=DUNE),
    )
    world.follows.refresh(made["id"], live=True, force=True)
    assert listed(world)["found"] is None  # still within the delay
    world.clock.advance(5 * HOUR)
    world.follows.tick()
    found = listed(world)
    assert found["state"] == "found" and found["found"]["hash"] == world.hash


def test_valider_sends_the_release_through_the_queue_into_the_download_folder(world):
    made = follow(world)
    a_fresher(world, item(NAME, world.hash, world.indexers.url(), tmdb=DUNE))
    world.follows.tick()
    sent = world.browser.post(f"/api/follows/{made['id']}/validate")
    assert sent.status_code == 200, sent.text
    settle(world, sent.json()["job"])
    assert world.client.downloads == [world.hash]
    assert world.client.by_hash[world.hash].save_path == Path("/downloads")
    row = listed(world)
    assert row["state"] == "sent" and row["sent"]["hash"] == world.hash and row["found"] is None
    assert world.browser.get("/api/queue").json() == []
    fetch = [r for r in world.indexers.requests if r.url.path == "/file"]
    assert len(fetch) == 1 and fetch[0].url.params["apikey"] == KEY


def test_valider_sends_another_indexers_release_with_no_c411_key_at_all(world):
    """An Owner with Torznab Indexers only (no c411 account) sends what a follow found."""
    world.setup.secrets.update({"indexer-api-key": ""})
    world.setup._indexer = None
    made = follow(world)
    a_fresher(world, item(NAME, world.hash, world.indexers.url(), tmdb=DUNE))
    world.follows.tick()
    sent = world.browser.post(f"/api/follows/{made['id']}/validate")
    assert sent.status_code == 200, sent.text
    done = finished(world.browser, sent.json()["job"])
    assert done["status"] == "completed", done.get("error")
    assert world.client.downloads == [world.hash]
    assert listed(world)["state"] == "sent"


def test_the_catalogue_index_gives_a_verified_release_without_any_search(world):
    import json

    follow(world)
    films = world.service.media
    with films.db:
        films.db.execute(
            "INSERT INTO film_meta VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (DUNE, "Dune : Deuxième partie", "Dune: Part Two", "2024", "", json.dumps([]), 166,
             None, "", None, "", None, 0, None),
        )  # fmt: skip
        films.db.execute(
            "INSERT INTO film_release (tracker, infohash, name, size, seeders, category,"
            " published, position, tkey, title, year, manual, download_url)"
            " VALUES ('c411', ?, ?, ?, 30, 2030, 5, 1, 'k', 'Dune', '2024', ?, '')",
            ("d" * 40, NAME, 9 * GB, DUNE),
        )
    films._films_changed()
    world.follows.refresh(listed(world)["id"])
    found = listed(world)
    assert found["state"] == "found" and found["found"]["hash"] == "d" * 40
    assert found["found"]["indexer"] == "c411" and found["found"]["verified"] is True


def test_the_tmdb_row_under_a_search_lists_films_no_indexer_holds(world):
    rows = world.browser.get("/api/follows/tmdb-search", params={"q": "film"}).json()["rows"]
    assert [r["tmdb"] for r in rows] == [SECRET]
    assert rows[0]["released"] is False and rows[0]["release_date"] == "2999-12-18"
    assert rows[0]["artwork_url"].startswith("api/follows/poster?path=")
    follow(world, SECRET)
    again = world.browser.get("/api/follows/tmdb-search", params={"q": "film"}).json()["rows"]
    assert again[0]["followed"] is True
    assert (
        world.browser.get("/api/follows/tmdb-search", params={"q": "dune"}).json()["rows"][0][
            "tmdb"
        ]
        == DUNE
    )


def test_the_follows_belong_to_the_owner_alone(world):
    anonymous = TestClient(world.app)
    anonymous.headers["X-TorrentLinker"] = "1"
    assert anonymous.get("/api/follows").status_code == 401


# -- Download automatically (#246) -----------------------------------------------------------

# A release the active profile accepts (ReleaseScore 98 at 5 GiB), against NAME's 69.
FIT = "Dune.Part.Two.2024.FRENCH.1080p.WEB.x265-GRP"


def until(condition, timeout=10.0):
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(0.02)
    raise AssertionError("The send did not happen in time.")


def fitting(world, *, tmdb=DUNE, name=FIT):
    a_fresher(world, item(name, world.hash, world.indexers.url(), tmdb=tmdb, size=5 * GB))


def limits(world, **settings):
    saved = world.browser.put("/api/follows/settings", json=settings)
    assert saved.status_code == 200, saved.text
    return saved.json()


def test_with_download_automatically_off_a_fitting_release_waits_for_review(world):
    follow(world)
    fitting(world)
    world.follows.tick()
    found = listed(world)
    assert found["state"] == "found" and found["auto"] is False and found["found"]["score"] >= 90
    assert world.browser.get("/api/queue").json() == [] and world.client.downloads == []


def test_the_default_comes_from_the_header_and_each_follow_keeps_its_own_switch(world):
    assert limits(world, auto=True)["auto"] is True
    assert follow(world)["auto"] is True
    off = world.browser.patch(f"/api/follows/{listed(world)['id']}", json={"auto": False}).json()
    assert off["auto"] is False
    assert world.browser.get("/api/follows/settings").json()["auto"] is True  # the default stays


def test_a_verified_fitting_release_is_queued_and_sent_within_the_limits(world):
    follow(world, auto=True)
    fitting(world)
    world.follows.tick()
    until(lambda: world.client.downloads == [world.hash])
    row = listed(world)
    assert row["state"] == "sent" and row["sent"]["auto"] is True and row["found"] is None
    assert world.client.by_hash[world.hash].save_path == Path("/downloads")
    assert world.browser.get("/api/queue").json() == []  # sent, so out of the queue


def test_the_daily_limits_hold_the_release_until_they_are_raised(world):
    limits(world, daily_torrents=0)
    follow(world, auto=True)
    fitting(world)
    world.follows.tick()
    held = listed(world)
    assert held["state"] == "found" and held["note"] == "blocked"
    assert "daily download budget" in held["detail"]
    assert world.client.downloads == []
    [queued] = world.browser.get("/api/queue").json()  # it waits in the queue, not lost
    assert queued["hash"] == world.hash and queued["status"] == "queued"
    limits(world, daily_torrents=5, daily_gb=0)
    world.follows.refresh(held["id"])
    assert listed(world)["note"] == "blocked" and world.client.downloads == []  # bytes too
    limits(world, daily_gb=50)
    world.follows.refresh(held["id"])
    until(lambda: world.client.downloads == [world.hash])
    assert listed(world)["state"] == "sent"


def test_the_disk_reserve_still_blocks_a_send(world):
    limits(world, reserve_gb=10**9)  # a billion Go kept free: no disk has them
    follow(world, auto=True)
    fitting(world)
    world.follows.tick()
    blocked = listed(world)
    assert blocked["state"] == "found" and blocked["note"] == "blocked"
    assert "free-space reserve" in blocked["detail"] or "disk space" in blocked["detail"]
    assert world.client.downloads == []
    limits(world, reserve_gb=0)
    world.follows.refresh(blocked["id"])
    until(lambda: world.client.downloads == [world.hash])


def test_a_title_and_year_match_never_downloads_on_its_own(world):
    follow(world, auto=True)
    fitting(world, tmdb=None)  # nothing in the result says which film it is
    world.follows.tick()
    found = listed(world)
    assert found["state"] == "found" and found["note"] == "unverified"
    assert found["found"]["verified"] is False and found["found"]["score"] >= 90
    assert world.browser.get("/api/queue").json() == [] and world.client.downloads == []
    world.clock.advance(7 * HOUR)
    world.follows.tick()
    assert world.client.downloads == []


def test_a_release_below_the_profile_threshold_is_not_sent_on_its_own(world):
    follow(world, auto=True)
    a_fresher(world, item(NAME, world.hash, world.indexers.url(), tmdb=DUNE, size=3 * GB))
    world.follows.tick()
    held = listed(world)
    assert held["state"] == "found" and held["found"]["score"] < 90
    assert world.client.downloads == [] and world.browser.get("/api/queue").json() == []


def test_an_uncertain_send_is_never_tried_again(world):
    from torrentlinker.send import UncertainSend

    sends = []

    def lost(data, save_path, tags, **kwargs):
        sends.append(save_path)
        raise UncertainSend("The client may have taken it.")

    world.client.download = lost
    follow(world, auto=True)
    fitting(world)
    world.follows.tick()
    until(lambda: len(sends) == 1)
    until(lambda: listed(world)["sent"]["queue_status"] == "uncertain")
    for _ in range(3):
        world.clock.advance(7 * HOUR)
        world.follows.tick()
    assert len(sends) == 1  # the Owner checks the client; nothing is sent again
    assert listed(world)["state"] == "sent"


def test_ignorer_takes_a_held_release_out_of_the_queue(world):
    limits(world, daily_torrents=0)
    made = follow(world, auto=True)
    fitting(world)
    world.follows.tick()
    assert len(world.browser.get("/api/queue").json()) == 1
    world.browser.post(f"/api/follows/{made['id']}/ignore")
    assert world.browser.get("/api/queue").json() == []
    limits(world, daily_torrents=5)
    world.follows.tick()
    assert world.client.downloads == []  # ignored for good
