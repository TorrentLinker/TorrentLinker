"""Owner follows of books and authors (#269), at the web API seam. Open Library is a fake, the
c411 Catalogue is seeded by hand, qBittorrent is the fake client and the clock is ours. Nothing
reaches Open Library, a real Indexer or a client."""
# ruff: noqa: F811

from __future__ import annotations

from typing import Any

import pytest

from tests.test_follows import limits, until, world  # noqa: F401
from tests.test_send import release
from torrentlinker.store import CatalogueRow
from torrentlinker.torrent_meta import read_torrent

LIVRE = "9780306406157"  # Le livre, an edition of work OL1W by OL2A
LIVRE_BIS = "9780261102217"  # another edition of the same work
SUITE = "9780804429573"  # a new book (OL3W) by the same author
AUTRE = "9780140449136"  # another author's book (OL9W)

EDITIONS = {
    LIVRE: {"title": "Le livre", "works": ["/works/OL1W"], "authors": ["/authors/OL2A"],
            "author_names": ["Auteur"], "year": "2001"},
    LIVRE_BIS: {"title": "Le livre", "works": ["/works/OL1W"], "authors": ["/authors/OL2A"],
                "author_names": ["Auteur"], "year": "2005"},
    SUITE: {"title": "La suite", "works": ["/works/OL3W"], "authors": ["/authors/OL2A"],
            "author_names": ["Auteur"], "year": "2020"},
    AUTRE: {"title": "Ailleurs", "works": ["/works/OL9W"], "authors": ["/authors/OL9A"],
            "author_names": ["Autre"], "year": "1999"},
}  # fmt: skip


class FakeOpenLibrary:
    """The editions catalogue's answers; any other ISBN, work or author is an error."""

    def __init__(self):
        self.asked: list[str] = []

    def book(self, isbn):
        self.asked.append(isbn)
        return EDITIONS[isbn]

    def work(self, key):
        self.asked.append(key)
        found = [e for e in EDITIONS.values() if f"/works/{key}" in e["works"]]
        if not found:
            raise KeyError(key)
        return found[0]

    def author(self, key):
        self.asked.append(key)
        names = {"OL2A": "Auteur", "OL9A": "Autre"}
        if key not in names:
            raise KeyError(key)
        return {"name": names[key]}


class Books:
    """The c411 Catalogue's book listings of the world, each with a real torrent behind."""

    def __init__(self, world):
        self.world, self.n = world, 0

    def add(self, name, isbn=LIVRE, seeders=20, category=7020, **book):
        self.n += 1
        data = release(self.world.tmp, name)
        infohash = read_torrent(data).infohash
        self.world.indexers.files[infohash] = data
        row = CatalogueRow(infohash, name, 5_000_000, seeders, category,
                           f"https://c411.org/file?h={infohash}", "", 1.0)  # fmt: skip
        meta = {"book": {"isbn13": isbn, **book}} if isbn else {}
        self.world.setup.store.save_catalogue([row], metadata={infohash: meta})
        return infohash

    def epub(self, **kw):
        return self.add("Auteur.Le.livre.2001.EPUB-GRP", **kw)


@pytest.fixture
def shelf(world):
    world.ol = FakeOpenLibrary()
    world.service.feed_control.follows.books.client = lambda: world.ol
    world.books = Books(world)
    return world


def follow_book(world, **body):
    made = world.browser.post("/api/follows/books", json=body)
    assert made.status_code == 200, made.text
    return made.json()


def listed(world, identifier=None) -> dict[str, Any]:
    rows = world.browser.get("/api/follows/books").json()["follows"]
    return next(r for r in rows if identifier is None or r["id"] == identifier)


def targets(world):
    return [t["release"]["hash"] for t in listed(world)["targets"]]


def test_a_follow_is_a_book_by_isbn_or_work_or_an_author_and_made_once(shelf):
    by_isbn = follow_book(shelf, isbn="0-306-40615-2")  # an ISBN-10, read as the ISBN-13
    assert by_isbn["kind"] == "book" and by_isbn["isbn"] == LIVRE
    assert by_isbn["title"] == "Le livre" and by_isbn["work"] == "OL1W"
    assert by_isbn["author"] == "Auteur" and by_isbn["author_key"] == "OL2A"
    assert follow_book(shelf, work="/works/OL1W")["id"] == by_isbn["id"]
    by_work = follow_book(shelf, work="OL3W")
    assert by_work["kind"] == "book" and by_work["title"] == "La suite"
    author = follow_book(shelf, author_key="OL2A")
    assert author["kind"] == "author" and author["author"] == "Auteur"
    assert follow_book(shelf, author_key="/authors/OL2A")["id"] == author["id"]
    assert follow_book(shelf, isbn=LIVRE)["id"] == by_isbn["id"]
    for bad in ({}, {"isbn": "12345"}, {"work": "OL1M"}, {"author_key": "Auteur"},
                {"author_key": "OL404A"}):  # fmt: skip
        assert shelf.browser.post("/api/follows/books", json=bad).status_code in (400, 404, 422)


def test_following_a_book_finds_a_release_of_one_of_its_editions(shelf):
    made = follow_book(shelf, isbn=LIVRE)
    shelf.books.add("Auteur.Ailleurs.1999.EPUB-GRP", isbn=AUTRE)
    shelf.follows.tick()
    assert targets(shelf) == []  # another book is not this one
    other_edition = shelf.books.add("Auteur.Le.livre.2005.EPUB-GRP", isbn=LIVRE_BIS)
    shelf.follows.tick()
    found = listed(shelf)["targets"]
    assert [t["release"]["hash"] for t in found] == [other_edition]
    assert found[0]["state"] == "found" and found[0]["target"] == "OL1W"
    assert shelf.client.downloads == []  # Valider has not been pressed
    sent = shelf.browser.post(f"/api/follows/books/{made['id']}/validate",
                              json={"target": "OL1W"})  # fmt: skip
    assert sent.status_code == 200, sent.text
    until(lambda: shelf.client.downloads == [other_edition])
    row = listed(shelf)
    assert row["targets"] == [] and [s["hash"] for s in row["sent"]] == [other_edition]


def test_a_title_alone_makes_no_release_this_book(shelf):
    follow_book(shelf, isbn=LIVRE)
    shelf.books.add("Auteur.Le.livre.2001.EPUB-GRP", isbn="")
    shelf.books.add("Auteur.Le.livre.2001.M4B-GRP", isbn=LIVRE, category=3030)  # an audiobook
    shelf.follows.tick()
    assert targets(shelf) == []


def test_a_new_book_of_a_followed_author_is_found_when_it_appears(shelf):
    shelf.books.epub()  # already out when the author is followed
    follow_book(shelf, author_key="OL2A")
    shelf.follows.tick()
    assert targets(shelf) == []
    new = shelf.books.add("Auteur.La.suite.2020.EPUB-GRP", isbn=SUITE)
    shelf.books.add("Autre.Ailleurs.1999.EPUB-GRP", isbn=AUTRE)
    shelf.follows.tick()
    found = listed(shelf)["targets"]
    assert [t["release"]["hash"] for t in found] == [new] and found[0]["target"] == "OL3W"


def test_an_author_follow_may_take_the_books_already_out(shelf):
    epub = shelf.books.epub()
    follow_book(shelf, author_key="OL2A", existing=True)
    shelf.follows.tick()
    assert targets(shelf) == [epub]


def test_an_author_given_by_name_is_found_by_the_name_open_library_gives(shelf):
    follow_book(shelf, author="auteur", existing=True)
    epub = shelf.books.epub()
    shelf.books.add("Autre.Ailleurs.1999.EPUB-GRP", isbn=AUTRE)
    shelf.follows.tick()
    assert targets(shelf) == [epub]


def test_a_new_book_is_sent_when_the_follow_downloads_automatically(shelf):
    limits(shelf, auto=True)
    follow_book(shelf, isbn=LIVRE)
    epub = shelf.books.epub()
    shelf.follows.tick()
    until(lambda: shelf.client.downloads == [epub])
    shelf.follows.tick()
    shelf.clock.advance(7 * 3600)
    shelf.follows.tick()
    assert shelf.client.downloads == [epub]  # never twice


def test_the_format_preference_is_part_of_the_rules(shelf):
    epub = shelf.books.add("Auteur.Le.livre.2001.EPUB-GRP", seeders=90)
    pdf = shelf.books.add("Auteur.Le.livre.2001.PDF-GRP", seeders=3)
    cbz = shelf.books.add("Auteur.Le.livre.2001.CBZ-GRP", seeders=5)
    made = follow_book(shelf, isbn=LIVRE, formats=["PDF", "EPUB"])
    assert made["formats"] == ["PDF", "EPUB"]
    assert made["rules"]["preferred"]["format"] == ["PDF", "EPUB"]
    shelf.follows.tick()
    assert targets(shelf) == [pdf]
    changed = shelf.browser.patch(f"/api/follows/books/{made['id']}", json={"formats": ["cbz"]})
    assert changed.json()["formats"] == ["CBZ"] and targets(shelf) == [cbz]
    changed = shelf.browser.patch(f"/api/follows/books/{made['id']}", json={"formats": []})
    assert changed.json()["formats"] == [] and targets(shelf) == [epub]  # then the seeders
    bad = shelf.browser.patch(f"/api/follows/books/{made['id']}", json={"formats": ["docx"]})
    assert bad.status_code in (400, 422)


def test_ignorer_never_proposes_a_release_again(shelf):
    follow_book(shelf, isbn=LIVRE)
    epub = shelf.books.epub()
    shelf.follows.tick()
    ignored = shelf.browser.post(f"/api/follows/books/{listed(shelf)['id']}/ignore",
                                 json={"target": "OL1W"})  # fmt: skip
    assert ignored.status_code == 200 and ignored.json()["targets"] == []
    shelf.follows.tick()
    assert epub not in targets(shelf)


def test_a_held_follow_waits_for_its_source_to_stop(shelf):
    made = follow_book(shelf, isbn=LIVRE, held_by="readarr:run1")
    shelf.books.epub()
    shelf.follows.tick()
    assert listed(shelf, made["id"])["targets"] == []
    assert shelf.service.feed_control.follows.books.release_holds("readarr") == 1
    shelf.follows.tick()
    assert len(listed(shelf, made["id"])["targets"]) == 1


def test_a_download_another_app_started_is_adopted_and_not_taken_again(shelf):
    made = follow_book(shelf, isbn=LIVRE)
    books = shelf.service.feed_control.follows.books
    assert books.adopt(made["id"], "c" * 40, "Auteur.Le.livre.EPUB", ["OL1W"]) is True
    assert books.adopt(made["id"], "c" * 40, "Auteur.Le.livre.EPUB", ["OL1W"]) is False
    shelf.books.epub()
    shelf.follows.tick()
    assert targets(shelf) == []
    books.unadopt(made["id"], "c" * 40)
    shelf.follows.tick()
    assert len(listed(shelf)["targets"]) == 1


def test_a_follow_is_removed_with_its_targets(shelf):
    made = follow_book(shelf, isbn=LIVRE)
    shelf.books.epub()
    shelf.follows.tick()
    assert shelf.browser.delete(f"/api/follows/books/{made['id']}").status_code == 200
    assert shelf.browser.get("/api/follows/books").json()["follows"] == []


def test_the_default_client_reads_the_editions_catalogue_read_only(tmp_path):
    import gzip
    import json

    from torrentlinker.edition_catalogue import import_editions
    from torrentlinker.openlibrary_books import OpenLibrary

    def row(kind, **record):
        return "\t".join(["/type/" + kind, record["key"], "1", "2026", json.dumps(record)]) + "\n"

    dump, db = tmp_path / "ol.gz", tmp_path / "editions.sqlite"
    with gzip.open(dump, "wt") as f:
        f.writelines([
            row("edition", key="/books/OL1M", title="Le livre", works=[{"key": "/works/OL1W"}],
                isbn_13=[LIVRE], publish_date="March 2001"),
            row("author", key="/authors/OL2A", name="Auteur"),
            row("work", key="/works/OL1W", authors=[{"author": {"key": "/authors/OL2A"}}]),
        ])  # fmt: skip
    import_editions(db, "openlibrary", dump)
    before = db.read_bytes()
    library = OpenLibrary(db)
    book = library.book("0-306-40615-2")
    assert book["works"] == ["OL1W"] and book["authors"] == ["OL2A"] and book["year"] == "2001"
    assert book["author_names"] == ["Auteur"] and library.work("OL1W")["title"] == "Le livre"
    assert library.author("OL2A") == {"name": "Auteur"}
    for call, ref in ((library.book, "9780261102217"), (library.work, "OL7W"),
                      (library.author, "OL7A")):  # fmt: skip
        with pytest.raises(KeyError):
            call(ref)
    with pytest.raises(FileNotFoundError):
        OpenLibrary(tmp_path / "absent.sqlite").book(LIVRE)
    assert db.read_bytes() == before
