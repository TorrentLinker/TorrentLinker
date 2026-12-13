"""Import a Mylar3 or Kapowarr library (#288), at the web API seam.

A fake app answers at the network edge and fails the test on any request that is not a read: for
Mylar3 any command but getIndex, for Kapowarr any method but GET. ComicVine, qBittorrent and the
Indexers are the fakes of the follows tests: nothing here reaches a real Mylar3, Kapowarr,
ComicVine, client or tracker."""

# ruff: noqa: F811
from __future__ import annotations

import hashlib
import sqlite3

import httpx
import pytest

from tests.test_follows import world  # noqa: F401
from tests.test_follows_comics import FakeComicVine, listed
from torrentlinker import net
from torrentlinker.arr_comics import PROBE_EVERY, STOPPED_AFTER

URL = "http://comics.test"
KEY = "disposable-comics-key"


class Mylar:
    """Mylar3: `/api?apikey=...&cmd=getIndex` is the one command it may be asked."""

    app = "mylar"

    def __init__(self):
        self.up = True
        self.unexpected: list[str] = []
        self.index = [
            {"ComicID": "18216", "ComicName": "Saga", "ComicYear": "2012", "Status": "Active",
             "ComicLocation": "/comics/Saga (2012)"},
            {"ComicID": "99999", "ComicName": "Paused", "ComicYear": "2000", "Status": "Paused",
             "ComicLocation": "/comics/Paused (2000)"},
            {"ComicID": "", "ComicName": "Nothing", "ComicYear": "2001", "Status": "Active",
             "ComicLocation": "/elsewhere/Nothing (2001)"},
        ]  # fmt: skip

    def handler(self, request: httpx.Request) -> httpx.Response:
        if not self.up:
            raise httpx.ConnectError("refused")
        params = request.url.params
        if (
            request.method != "GET"
            or request.url.path != "/api"
            or params.get("apikey") != KEY
            or params.get("cmd") != "getIndex"
        ):
            self.unexpected.append(f"{request.method} {request.url.path} {params.get('cmd')}")
            return httpx.Response(500)
        return httpx.Response(200, json=self.index)


class Kapowarr:
    """Kapowarr: `/api/volumes` and `/api/rootfolder` with `api_key`, GET only."""

    app = "kapowarr"

    def __init__(self):
        self.up = True
        self.unexpected: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        if not self.up:
            raise httpx.ConnectError("refused")
        path = request.url.path
        if (
            request.method != "GET"
            or request.url.params.get("api_key") != KEY
            or path not in ("/api/volumes", "/api/rootfolder")
        ):
            self.unexpected.append(f"{request.method} {path}")
            return httpx.Response(500)
        if path == "/api/rootfolder":
            return httpx.Response(200, json={"error": None, "result": [
                {"id": 1, "folder": "/comics"}, {"id": 2, "folder": "/elsewhere"}]})  # fmt: skip
        return httpx.Response(200, json={"error": None, "result": [
            {"id": 1, "title": "Saga", "year": 2012, "comicvine_id": 18216, "monitored": True,
             "folder": "/comics/Saga"},
            {"id": 2, "title": "Off", "year": 2000, "comicvine_id": 99999, "monitored": False,
             "folder": "/comics/Off"},
            {"id": 3, "title": "NoId", "year": 2001, "comicvine_id": None, "monitored": True,
             "folder": "/comics/NoId"},
        ]})  # fmt: skip


@pytest.fixture(params=[Mylar, Kapowarr], ids=["mylar", "kapowarr"])
def comics(request, monkeypatch):
    w = request.getfixturevalue("world")
    fake = request.param()
    inner = net.client

    def route(request):
        if request.url.host == "comics.test":
            return fake.handler(request)
        return inner(torrent_client=True)._transport.handle_request(request)

    monkeypatch.setattr(
        net, "client", lambda **kw: httpx.Client(transport=httpx.MockTransport(route))
    )
    (w.films / "comics").mkdir(exist_ok=True)
    for name in ("Saga 001.cbz", "Saga 002.cbr", "notes.txt"):
        (w.films / "comics" / name).write_bytes(b"c" * 10)
    w.cv = FakeComicVine()
    w.follows.comics.client = lambda: w.cv
    w.app_name, w.fake = fake.app, fake
    yield w
    assert fake.unexpected == [], "The app received a request nothing allowed"


def connect(w):
    entry = {"url": URL, "api_key": KEY}
    answer = w.browser.post(f"/api/arr/{w.app_name}/connect", json=entry)
    assert answer.status_code == 200, answer.text


def run(w, **body):
    return w.browser.post(f"/api/arr/{w.app_name}/import", json=body)


def kinds(w):
    return {f.path: f.kind.value for f in w.setup.settings.library_folders}


def follows(w):
    return w.browser.get("/api/follows/comics").json()["follows"]


def test_a_running_app_gives_its_folders_and_its_watched_series(comics):
    connect(comics)
    answer = run(comics)
    assert answer.status_code == 200, answer.text
    result = answer.json()
    assert result["running"] and result["status"] == "imported"
    folders = {f["source"]: f for f in result["folders"]}
    local = comics.films / "comics"
    assert folders["/comics"]["local"] == str(local)
    assert folders["/comics"]["reason"] == "registered" and folders["/comics"]["books"] == 2
    assert folders["/comics"]["books"] == 2 and result["books"] == 2  # cbz and cbr, no text
    assert kinds(comics)[local] == "ebook"
    made = follows(comics)
    assert [(f["volume"], f["title"]) for f in made] == [("18216", "Saga")]
    assert made[0]["held_until_takeover"] is True and made[0]["held_source"] == comics.app_name
    skipped = result["follows"]["skipped"]
    assert sorted(skipped.values()) == ["no_comicvine_id", "unmonitored"]
    settings = comics.follows.settings()
    assert settings["auto"] and settings["retry"] and settings["keep_library"]
    again = run(comics).json()  # a second run adds nothing
    assert again["folders"][0]["reason"] == "already_registered" and len(follows(comics)) == 1
    assert comics.browser.get(f"/api/arr/{comics.app_name}/import").json()["books"] == 2
    comics.service.feed_control.follows.comics.release_holds(comics.app_name)


def test_the_series_start_when_the_app_stops_answering(comics):
    connect(comics)
    run(comics)
    imports = comics.app.state.arr_import
    now = [1_000.0]
    imports.clock = lambda: now[0]
    assert follows(comics)[0]["held_until_takeover"] is True
    comics.fake.up = False
    for _ in range(STOPPED_AFTER - 1):
        now[0] += PROBE_EVERY
        imports.watch()
        assert follows(comics)[0]["held_until_takeover"] is True  # a hiccup is not a stop
    now[0] += PROBE_EVERY
    imports.watch()
    assert follows(comics)[0]["held_until_takeover"] is False
    assert run(comics, roots=["/comics"]).json()["running"] is False


def test_without_the_app_the_folder_scan_alone_finds_the_comics(comics):
    answer = run(comics, roots=["/comics"])  # not even connected
    assert answer.status_code == 200, answer.text
    result = answer.json()
    assert result["running"] is False and result["status"] == "scanned"
    assert result["books"] == 2 and follows(comics) == []
    assert kinds(comics)[comics.films / "comics"] == "ebook"
    assert comics.follows.settings()["auto"] is False  # nothing was ticked: no follows
    connect(comics)
    comics.fake.up = False  # connected, but it no longer starts
    assert run(comics, roots=["/comics"]).json()["running"] is False


def test_nothing_to_read_asks_for_the_folders(comics):
    answer = run(comics)
    assert answer.status_code in (400, 422) and "comic folders" in answer.text


def test_the_preview_lists_the_folders_and_writes_nothing(comics):
    connect(comics)
    answer = comics.browser.post(f"/api/arr/{comics.app_name}/preview")
    assert answer.status_code == 200, answer.text
    assert "/comics" in [r["source"] for r in answer.json()["roots"]]
    assert follows(comics) == [] and comics.setup.settings.library_folders == []


def test_a_comic_import_has_no_run_to_roll_back(comics):
    answer = comics.browser.post(f"/api/arr/{comics.app_name}/import/x/rollback")
    assert answer.status_code in (400, 422)


def test_a_series_that_comicvine_cannot_answer_for_waits_for_its_first_issue_list(comics):
    comics.cv.down = True
    connect(comics)
    run(comics)
    row = listed(comics)
    assert row["title"] == "Saga" and row["issues"] == 0 and row["baseline"] == 0
    comics.cv.down = False  # its first list is its baseline: no issue already out is taken
    comics.service.feed_control.follows.comics.release_holds(comics.app_name)
    comics.clock.advance(3600)
    comics.follows.tick()
    row = listed(comics)
    assert row["issues"] == 4 and row["baseline"] == 4 and row["targets"] == []


def test_a_mylar_config_gives_its_comic_folder_and_is_never_written(comics, tmp_path):
    if comics.app_name != "mylar":
        pytest.skip("Mylar3 only")
    config = tmp_path / "mylar-config"
    config.mkdir()
    (config / "config.ini").write_text("[General]\ncomic_dir = /comics\nhttp_port = 8090\n")
    before = hashlib.sha256((config / "config.ini").read_bytes()).hexdigest()
    result = run(comics, config=str(config)).json()
    assert [f["source"] for f in result["folders"]] == ["/comics"] and result["books"] == 2
    assert hashlib.sha256((config / "config.ini").read_bytes()).hexdigest() == before
    assert run(comics, config=str(tmp_path / "absent")).status_code in (400, 422)


def test_a_kapowarr_database_gives_its_root_folders_and_is_never_written(comics, tmp_path):
    if comics.app_name != "kapowarr":
        pytest.skip("Kapowarr only")
    config = tmp_path / "kapowarr-db"
    config.mkdir()
    with sqlite3.connect(config / "kapowarr.db") as db:
        db.execute("CREATE TABLE root_folders (id INTEGER PRIMARY KEY, folder TEXT)")
        db.execute("INSERT INTO root_folders (folder) VALUES ('/comics')")
    before = hashlib.sha256((config / "kapowarr.db").read_bytes()).hexdigest()
    result = run(comics, config=str(config)).json()
    assert [f["source"] for f in result["folders"]] == ["/comics"] and result["books"] == 2
    assert hashlib.sha256((config / "kapowarr.db").read_bytes()).hexdigest() == before
    assert sorted(p.name for p in config.iterdir()) == ["kapowarr.db"]


def test_a_real_mylar_names_its_series_by_id_and_name_and_gives_no_folder(comics):
    """Mylar3's getIndex answers {"success", "data": [{id, name, year, status, ...}]}: it has no
    ComicID, ComicName or ComicLocation (seen against a real container, #275)."""
    if comics.app_name != "mylar":
        pytest.skip("Mylar3 only")
    comics.fake.index = {
        "success": True,
        "data": [
            {
                "id": "18216",
                "name": "Saga",
                "year": "2012",
                "status": "Active",
                "publisher": "Image",
            },
            {"id": "99999", "name": "Paused", "year": "2000", "status": "Paused"},
        ],
    }
    connect(comics)
    result = run(comics, roots=["/comics"]).json()
    assert [(f["volume"], f["title"]) for f in follows(comics)] == [("18216", "Saga")]
    assert result["follows"]["skipped"] == {"series:99999": "unmonitored"}
    # Mylar3 gives no folder: a running one without folders given still imports its series.
    answer = run(comics)
    assert answer.status_code == 200, answer.text
    assert answer.json()["running"] is True and answer.json()["folders"] == []


def test_a_real_kapowarr_database_is_named_with_a_capital_k(comics, tmp_path):
    """Kapowarr's own file is Kapowarr.db (seen in a real container, #275)."""
    if comics.app_name != "kapowarr":
        pytest.skip("Kapowarr only")
    config = tmp_path / "kapowarr-real"
    config.mkdir()
    with sqlite3.connect(config / "Kapowarr.db") as db:
        db.execute("CREATE TABLE root_folders (id INTEGER PRIMARY KEY, folder TEXT)")
        db.execute("INSERT INTO root_folders (folder) VALUES ('/comics')")
    result = run(comics, config=str(config)).json()
    assert [f["source"] for f in result["folders"]] == ["/comics"]
