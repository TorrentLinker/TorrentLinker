"""« Sur le tracker »: films, series and albums on one page, from the local indexes alone."""

import re
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

import torrentlinker.web as web
from tests.browse_support import film, seed
from tests.test_members_signin import member, sign_in
from tests.test_web_jobs import login
from torrentlinker.accounts import Permission
from torrentlinker.tracker_browse import Filters, Title, release_facets
from torrentlinker.web.app import create_app


@pytest.fixture
def server(tmp_path):
    app = create_app(
        tmp_path, members_enabled=True, password="test-password-long", monitor_verifications=False
    )
    seed(app)
    with TestClient(app) as browser:
        browser.headers["X-TorrentLinker"] = "1"
        yield app, browser


def titles(response):
    assert response.status_code == 200, response.text
    return [row["title"] for row in response.json()["rows"]]


def grid(browser, kind, **filters):
    return browser.get("/api/media/explore/titles", params={"kind": kind, **filters})


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Film.2020.MULTi.VFF.1080p.WEB-T", ("fr", "1080p")),
        ("Film.2020.MULTi.VFQ.2160p.WEB-T", ("fr", "2160p")),
        ("Film.2020.VFQ.720p.WEB-T", ("vfq", "720p")),
        ("Film.2020.FRENCH.4K.WEB-T", ("fr", "2160p")),
        ("Film.2020.VOSTFR.1080p.WEB-T", ("vostfr", "1080p")),
        ("Film_2020_DVDRip-T", ("vo", "")),
    ],
)
def test_the_language_and_quality_a_release_name_announces(name, expected):
    assert release_facets(name) == expected


def test_language_and_quality_must_be_those_of_one_release():
    title = Title(
        "x", "X", "x", 2020, (), 1, 1, facets=frozenset({("fr", "1080p"), ("vo", "2160p")})
    )
    assert Filters(language="fr", quality="1080p").keep(title)
    assert not Filters(language="fr", quality="2160p").keep(title)


def test_one_film_listed_under_two_names_is_one_film(server):
    app, browser = server
    login(browser)
    page = grid(browser, "films", sort="title").json()
    assert [r["title"] for r in page["rows"]] == ["Alien", "Dune"]
    dune = page["rows"][1]
    assert dune["release_count"] == 3
    media = app.state.agent_service.media
    ids = next(f["ids"] for f in media._film_index() if f["title"] == "Dune")
    assert len(ids) == 2  # a Request made on either name still finds the film
    for identifier in ids:
        found = browser.get(f"/api/media/tracker-films/{identifier}").json()
        assert found["title"] == "Dune" and len(found["releases"]) == 3


def test_filters_and_sorts(server):
    _, browser = server
    login(browser)
    assert titles(grid(browser, "films", genre="Drame")) == ["Dune"]  # c411 says "Drama"
    assert titles(grid(browser, "films", year_from=1970, year_to=1979)) == ["Alien"]
    assert titles(grid(browser, "films", quality="2160p")) == ["Dune"]
    assert titles(grid(browser, "films", quality="2160p", language="fr")) == []
    assert titles(grid(browser, "films", rating=8)) == ["Alien"]
    assert titles(grid(browser, "films", person="denis villeneuve")) == ["Dune"]
    assert titles(grid(browser, "films", sort="shared")) == ["Alien", "Dune"]
    assert titles(grid(browser, "films", sort="year")) == ["Dune", "Alien"]
    page = grid(browser, "films", sort="title", limit=1).json()
    assert page["total"] == 2 and page["has_more"] and page["next_offset"] == 1
    assert page["genres"] == ["Drame", "Horreur", "Science-Fiction"]
    assert grid(browser, "films", sort="random").status_code == 422


def test_albums_group_their_releases_and_know_the_library(server):
    _, browser = server
    login(browser)
    page = grid(browser, "albums", sort="title").json()
    assert [r["title"] for r in page["rows"]] == ["Alive 2007", "Hebron Gate", "Young Tree"]
    hebron, young = page["rows"][1:]
    # The lossless release first, though the other is more shared.
    assert [r["quality"] for r in hebron["releases"]] == ["FLAC", "MP3 320"]
    assert hebron["artwork"] and not hebron["in_library"] and young["in_library"]
    assert "download_url" not in hebron["releases"][0]
    assert titles(grid(browser, "albums", format="FLAC", sort="title")) == [
        "Alive 2007",
        "Hebron Gate",
    ]
    assert titles(grid(browser, "albums", type="live")) == ["Alive 2007"]
    assert titles(grid(browser, "albums", genre="Électro")) == ["Alive 2007"]
    assert titles(grid(browser, "albums", absent=True, sort="title")) == [
        "Alive 2007",
        "Hebron Gate",
    ]


def test_the_landing_shows_each_kind_and_music_by_the_owners_artists(server):
    _, browser = server
    login(browser)
    page = browser.get("/api/media/explore").json()
    assert page["kinds"] == ["films", "series", "albums"] and page["loading"] == []
    rows = {(r["key"], r["kind"]): [t["title"] for t in r["rows"]] for r in page["rows"]}
    assert rows["new", "films"] == ["Alien", "Dune"]
    assert rows["new", "series"] == ["Dune : Prophecy"]
    assert rows["yours", "albums"] == ["Hebron Gate"]  # Young Tree is already owned
    assert rows["new", "albums"] == ["Alive 2007", "Young Tree"]  # one album per artist
    assert {"genre": "Science-Fiction", "kind": "films"}.items() <= next(
        t for t in page["tiles"] if t["picture"]
    ).items()
    films = browser.get("/api/media/explore", params={"scope": "films"}).json()
    assert ["new", "shared", "rated"] == [r["key"] for r in films["rows"]]


def test_search_finds_titles_originals_artists_and_people(server):
    _, browser = server
    login(browser)

    def search(q, **values):
        answer = browser.get("/api/media/explore/search", params={"q": q, **values})
        assert answer.status_code == 200, answer.text
        return answer.json()

    found = search("dune")
    assert [(r["kind"], [t["title"] for t in r["rows"]]) for r in found["results"]] == [
        ("films", ["Dune"]),
        ("series", ["Dune : Prophecy"]),
    ]
    assert [r["kind"] for r in search("part one")["results"]] == ["films"]
    assert [r["kind"] for r in search("groundation")["results"]] == ["albums"]
    assert search("groundation", scope="albums", limit=1)["results"][0]["has_more"]
    assert search("chala")["people"] == [{"name": "Timothée Chalamet", "count": 1}]
    assert [r["rows"][0]["title"] for r in search("dune 2021")["results"]] == ["Dune"]
    assert search("dune 1950")["results"] == [] and search("2021")["results"] == []
    assert search("une")["results"] == []  # the start of a word, not its middle
    assert search("!!!") == {"people": [], "results": [], "loading": []}


def test_a_member_browses_their_kinds_without_releases_or_albums(server):
    app, browser = server
    member(app, "lea", Permission.FILMS, Permission.REQUEST)
    assert sign_in(browser, "lea").status_code == 200
    page = browser.get("/api/media/explore").json()
    assert page["kinds"] == ["films"] and {r["kind"] for r in page["rows"]} == {"films"}
    dune = grid(browser, "films", sort="title").json()["rows"][1]
    assert dune["title"] == "Dune" and "tracker" not in dune and "releases" not in dune
    assert dune["quote"]
    assert grid(browser, "albums").status_code == 404
    assert grid(browser, "series").status_code == 404
    found = browser.get("/api/media/explore/search", params={"q": "dune"}).json()
    assert [r["kind"] for r in found["results"]] == ["films"]
    assert browser.get("/api/media/explore/artist", params={"name": "Daft Punk"}).status_code == 403
    albums = app.state.agent_service.media.browse.albums()
    assert browser.get(f"/api/media/items/album-{albums[0].id}/artwork").status_code == 404

    member(app, "tom", Permission.MUSIC)
    sign_in(browser, "tom")
    assert browser.get("/api/media/explore").status_code in (403, 404)


def test_a_new_film_shows_at_once(server):
    app, browser = server
    login(browser)
    assert len(titles(grid(browser, "films"))) == 2
    film(
        app.state.agent_service.media, "heat", "Heat", "Heat", "1995", ["Crime"],
        ("Al Pacino", "Michael Mann", 8), [("9", "Heat.1995.MULTi.1080p-TEAM", 9, 1)],
    )  # fmt: skip
    assert "Heat" in titles(grid(browser, "films"))


def test_an_artists_albums_and_an_album_cover(server, monkeypatch):
    app, browser = server
    login(browser)
    rows = browser.get("/api/media/explore/artist", params={"name": "GROUNDATION"}).json()["rows"]
    assert [(r["title"], r["in_library"]) for r in rows] == [
        ("Hebron Gate", False),
        ("Young Tree", True),
    ]
    from io import BytesIO

    from PIL import Image

    asked = []
    picture = BytesIO()
    Image.new("RGB", (30, 30), "red").save(picture, "PNG")

    def fetch(url):
        asked.append(url)
        return picture.getvalue(), "image/png"

    monkeypatch.setattr("torrentlinker.assistant.images.fetch_image", fetch)
    for _ in range(2):
        answer = browser.get(f"/api/media/items/{rows[0]['id']}/artwork")
        assert answer.status_code == 200 and answer.headers["content-type"].startswith("image/")
    # Downloaded once, from Deezer's image host.
    assert asked == [
        f"https://cdn-images.dzcdn.net/images/cover/{'c' * 32}/300x300-000000-80-0-0.jpg"
    ]
    assert browser.get(f"/api/media/items/{rows[1]['id']}/artwork").status_code == 404


def test_an_album_is_downloaded_like_any_tracker_release(server, monkeypatch):
    app, browser = server
    login(browser)
    media = app.state.agent_service.media
    entry = media.tracker_entry("default", "1" * 40)
    assert entry["release"]["category"] == 3010 and entry["title"] == "Hebron Gate"
    sent = []
    monkeypatch.setattr(
        media, "tracker_download", lambda *a: sent.append(a[2]) or {"ok": True}, raising=False
    )
    answer = browser.post(f"/api/media/tracker/{'1' * 40}/download", json={"client_id": ""})
    assert answer.status_code == 200, answer.text
    assert sent == ["1" * 40]


def test_words_no_title_has_are_asked_to_c411_s_own_search(server, monkeypatch):
    """Its search forgives spelling and knows English titles; only titles of the page come back."""
    app, browser = server
    login(browser)
    asked = []

    class C411:
        is_c411 = True
        answer = [
            {"title": "Dune", "year": 2021, "tmdbId": 1, "tmdbType": "movie"},
            {"title": "Dune", "year": 1984, "tmdbId": 2, "tmdbType": "movie"},  # not held here
            {"title": "Unknown", "year": 2020, "tmdbId": 3, "tmdbType": "movie"},
            {"title": None, "infoHash": "a" * 40},
        ]

        def catalogue_json(self, params):
            asked.append(params["name"])
            assert params["category"] == "1" and params["viewMode"] == "grouped"
            if self.answer is None:
                raise httpx.ConnectError("down")
            return {"data": self.answer}

    c411 = C411()
    media = app.state.agent_service.media
    real = media.setup
    monkeypatch.setattr(media, "setup", lambda chosen: with_indexer(real(chosen), c411))

    def near(q, **values):
        found = browser.get("/api/media/explore/near", params={"q": q, **values})
        assert found.status_code == 200, found.text
        return [(r["kind"], [row["title"] for row in r["rows"]]) for r in found.json()["results"]]

    assert near("dunne") == [("films", ["Dune"])]
    assert near("  Dunne ") == [("films", ["Dune"])] and asked == ["dunne"]  # kept a while
    assert near("dunne", scope="series") == []
    c411.answer = None
    assert near("alienn") == []  # c411 away: nothing, and no error
    c411.answer = [{"title": "Alien", "year": 1979, "tmdbId": 9, "tmdbType": "movie"}]
    assert near("alienn") == [("films", ["Alien"])]
    assert browser.get("/api/media/explore/near", params={"q": "du"}).status_code == 422


def with_indexer(setup, indexer):
    class Seen:
        def __getattr__(self, name):
            return getattr(setup, name)

        def indexer(self):
            return indexer

    return Seen()


def test_the_page_may_send_every_request_it_makes():
    """The Media frame passes only the requests its panel lists."""
    static = Path(web.__file__).parent / "static"
    panel = (static / "media_panel.js").read_text()
    page = (static / "media" / "explore.js").read_text()
    listed = re.search(r"\\/explore\(\?:\\\?\|\\/\(\?:([a-z|]+)\)", panel)
    asked = set(re.findall(r"media/explore/([a-z]+)\?", page))
    assert listed and "near" in asked and asked <= set(listed[1].split("|"))
