"""Import a Readarr library (#270, ADR-0036), at the web API seam.

A fake Readarr answers at the network edge, under /api/v1, and fails the test on any request that
is not a GET. Open Library, qBittorrent and the Indexers are the fakes of the follows tests:
nothing here reaches a real Readarr, client, Open Library or tracker."""

# ruff: noqa: F811
from __future__ import annotations

import hashlib
import sqlite3

import httpx
import pytest

from tests.test_follows import world  # noqa: F401
from tests.test_follows_books import AUTRE, LIVRE, SUITE, FakeOpenLibrary
from torrentlinker import net

URL = "http://readarr.test"
KEY = "disposable-readarr-key"


class Readarr:
    """The instance: only GETs are answered. Any other request is a write nothing allows."""

    def __init__(self):
        self.up = True
        self.unexpected: list[str] = []
        book = {"monitored": True, "statistics": {"bookFileCount": 0}}
        self.resources: dict = {
            "system/status": {"appName": "Readarr", "version": "0.4.18.2805",
                              "instanceName": "Readarr"},
            "rootfolder": [{"id": 1, "path": "/books"}, {"id": 2, "path": "/elsewhere"}],
            "author": [
                {"id": 1, "authorName": "Auteur", "monitored": True},
                {"id": 2, "authorName": "Retired", "monitored": False},
            ],
            # A real Readarr lists books without their editions: they are at /edition?bookId=
            # (seen against a real container, #275).
            "book": [
                {**book, "id": 11, "authorId": 1, "title": "La suite", "releaseDate": "2020-01-01"},
                {**book, "id": 12, "authorId": 1, "title": "Le livre",
                 "statistics": {"bookFileCount": 1}},
                {**book, "id": 13, "authorId": 1, "title": "Ailleurs", "monitored": False},
                {**book, "id": 14, "authorId": 1, "title": "No ISBN"},
            ],
            "edition": [
                {"id": 1, "bookId": 11, "isbn13": SUITE, "monitored": True},
                {"id": 2, "bookId": 12, "isbn13": LIVRE, "monitored": True},
                {"id": 3, "bookId": 13, "isbn13": AUTRE, "monitored": True},
            ],
        }  # fmt: skip

    def handler(self, request: httpx.Request) -> httpx.Response:
        if not self.up:
            raise httpx.ConnectError("refused")
        assert request.url.path.startswith("/api/v1/"), request.url.path
        resource = request.url.path.removeprefix("/api/v1/")
        if request.method != "GET" or resource not in self.resources:
            self.unexpected.append(f"{request.method} {resource}")
            return httpx.Response(500)
        data = self.resources[resource]
        if resource == "book":
            data = [b for b in data if str(b["authorId"]) == request.url.params.get("authorId")]
        if resource == "edition":
            data = [e for e in data if str(e["bookId"]) == request.url.params.get("bookId")]
        return httpx.Response(200, json=data)


@pytest.fixture
def readarr(request, monkeypatch):
    w = request.getfixturevalue("world")
    fake = Readarr()
    inner = net.client

    def route(request):
        if request.url.host == "readarr.test":
            return fake.handler(request)
        return inner(torrent_client=True)._transport.handle_request(request)

    monkeypatch.setattr(
        net, "client", lambda **kw: httpx.Client(transport=httpx.MockTransport(route))
    )
    for name in ("Le livre.epub", "La suite.pdf", "Comic 01.cbz", "notes.txt"):
        (w.films / "books").mkdir(exist_ok=True)
        (w.films / "books" / name).write_bytes(b"b" * 10)
    w.ol = FakeOpenLibrary()
    w.follows.books.client = lambda: w.ol
    w.readarr = fake
    yield w
    assert fake.unexpected == [], "Readarr received a request nothing allowed"


def connect(w):
    entry = {"url": URL, "api_key": KEY}
    assert w.browser.post("/api/arr/readarr/connect", json=entry).status_code == 200


def run(w, **body):
    return w.browser.post("/api/arr/readarr/import", json=body)


def kinds(w):
    return {f.path: f.kind.value for f in w.setup.settings.library_folders}


def books(w):
    return {
        (f["kind"], f["isbn"] or f["author"]): f
        for f in w.browser.get("/api/follows/books").json()["follows"]
    }


def test_a_running_readarr_gives_its_folders_and_its_monitored_books_and_authors(readarr):
    connect(readarr)
    answer = run(readarr)
    assert answer.status_code == 200, answer.text
    result = answer.json()
    assert result["running"] and result["status"] == "imported"
    folders = {f["source"]: f for f in result["folders"]}
    local = readarr.films / "books"
    assert folders["/books"]["local"] == str(local) and folders["/books"]["reason"] == "registered"
    assert folders["/books"]["books"] == 3  # epub, pdf and cbz: not the text file
    assert folders["/elsewhere"]["reason"] == "unmapped_root" and result["books"] == 3
    assert kinds(readarr)[local] == "ebook"
    # Monitored and without a file: followed. Held, unmonitored and ISBN-less are not.
    assert set(books(readarr)) == {("book", SUITE), ("author", "Auteur")}
    assert books(readarr)[("book", SUITE)]["title"] == "La suite"
    skipped = result["follows"]["skipped"]
    assert skipped == {"author:2": "unmonitored", "book:12": "held", "book:13": "unmonitored",
                       "book:14": "no_isbn"}  # fmt: skip
    settings = readarr.follows.settings()
    assert settings["auto"] and settings["retry"] and settings["keep_library"]
    again = run(readarr).json()  # a second run adds nothing
    assert again["folders"][0]["reason"] == "already_registered"
    assert len(books(readarr)) == 2
    assert readarr.browser.get("/api/arr/readarr/import").json()["books"] == 3


def test_without_readarr_the_folder_scan_alone_finds_the_books(readarr):
    answer = run(readarr, roots=["/books"])  # Readarr is not even connected
    assert answer.status_code == 200, answer.text
    result = answer.json()
    assert result["running"] is False and result["status"] == "scanned"
    assert result["books"] == 3 and books(readarr) == {}
    assert kinds(readarr)[readarr.films / "books"] == "ebook"
    assert readarr.follows.settings()["auto"] is False  # nothing was ticked: no follows
    connect(readarr)
    readarr.readarr.up = False  # connected, but it no longer starts
    assert run(readarr, roots=["/books"]).json()["running"] is False


def test_its_database_gives_the_root_folders_and_is_never_written(readarr, tmp_path):
    config = tmp_path / "readarr-config"
    config.mkdir()
    (config / "config.xml").write_text("<Config><Port>8787</Port></Config>")
    with sqlite3.connect(config / "readarr.db") as db:
        db.execute("CREATE TABLE RootFolders (Id INTEGER PRIMARY KEY, Path TEXT)")
        db.execute("INSERT INTO RootFolders (Path) VALUES ('/books')")
    before = hashlib.sha256((config / "readarr.db").read_bytes()).hexdigest()
    result = run(readarr, config=str(config)).json()
    assert [f["source"] for f in result["folders"]] == ["/books"] and result["books"] == 3
    assert hashlib.sha256((config / "readarr.db").read_bytes()).hexdigest() == before
    assert sorted(p.name for p in config.iterdir()) == ["config.xml", "readarr.db"]
    result = run(readarr, config=str(config / "config.xml")).json()
    assert result["folders"][0]["reason"] == "already_registered"
    for bad in (str(tmp_path / "absent"), str(tmp_path)):
        assert run(readarr, config=bad).status_code in (400, 422)


def test_nothing_to_read_asks_for_the_folders(readarr):
    answer = run(readarr)
    assert answer.status_code in (400, 422) and "root folders" in answer.text


def test_a_readarr_import_has_no_run_to_roll_back(readarr):
    answer = readarr.browser.post("/api/arr/readarr/import/x/rollback")
    assert answer.status_code in (400, 422)
