"""Look up a name, then follow the selected identifier through the Owner API."""

import json

from tests.test_follows import world  # noqa: F401
from tests.test_follows_music import ARTIST, GROUP
from torrentlinker.edition_catalogue import import_editions
from torrentlinker.musicbrainz import MusicBrainz
from torrentlinker.openlibrary_books import OpenLibrary


def test_music_lookup_returns_the_release_group_and_artist_credit(world, monkeypatch):  # noqa: F811
    def answer(self, path, **params):
        assert path == "release-group" and params["query"] == '"Discovery"'
        return {
            "release-groups": [
                {
                    "id": GROUP,
                    "title": "Discovery",
                    "first-release-date": "2001",
                    "artist-credit": [{"artist": {"id": ARTIST, "name": "Daft Punk"}}],
                }
            ]
        }

    monkeypatch.setattr(MusicBrainz, "_get", answer)
    response = world.browser.get(
        "/api/follows/music-search", params={"q": "Discovery", "type": "album"}
    )
    assert response.status_code == 200
    assert response.json()["results"] == [
        {"mbid": GROUP, "name": "Discovery", "artist": "Daft Punk", "detail": "2001"}
    ]


def test_book_name_lookup_and_author_lookup_can_start_follows(world, tmp_path):  # noqa: F811
    records = [
        ("author", {"key": "/authors/OL2A", "name": "Frank Herbert"}),
        ("work", {"key": "/works/OL1W", "authors": [{"author": {"key": "/authors/OL2A"}}]}),
        ("edition", {"key": "/books/OL1M", "title": "Dune", "works": [{"key": "/works/OL1W"}]}),
    ]
    dump = tmp_path / "openlibrary.txt"
    dump.write_text(
        "".join(
            "\t".join(["/type/" + kind, item["key"], "1", "2026", json.dumps(item)]) + "\n"
            for kind, item in records
        )
    )
    db = tmp_path / "editions.sqlite"
    import_editions(db, "openlibrary", dump)
    world.follows.books.client = lambda: OpenLibrary(db)
    for kind, query, key, value in [
        ("book", "Dun", "work", "OL1W"),
        ("author", "Herbert", "author_key", "OL2A"),
    ]:
        result = world.browser.get("/api/follows/book-search", params={"q": query, "type": kind})
        assert result.status_code == 200
        (pick,) = result.json()["results"]
        assert pick["ref"] == {key: value}
        made = world.browser.post("/api/follows/books", json=pick["ref"])
        assert made.status_code == 200
        assert made.json()["kind"] == kind
