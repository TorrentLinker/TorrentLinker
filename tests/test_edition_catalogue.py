import gzip
import json

import pytest

from torrentlinker.edition_catalogue import enrich_rows, import_editions, isbn13, main


def ol_row(kind, **record):
    return "\t".join(["/type/" + kind, record["key"], "1", "2026-01-01", json.dumps(record)]) + "\n"


def test_book_edition_lookup_collisions_sparse_listings_and_rollback(tmp_path, capsys):
    db = tmp_path / "editions.sqlite"
    dump = tmp_path / "editions.gz"
    book = {
        "key": "/books/OL1M",
        "title": "Le livre",
        "works": [{"key": "/works/OL1W"}],
        "isbn_10": ["0-306-40615-2"],
        "isbn_13": ["9780306406157", "9780306406158"],
    }
    author = ol_row("author", key="/authors/OL2A", name="Auteur")
    work = ol_row("work", key="/works/OL1W", authors=[{"author": {"key": "/authors/OL2A"}}])

    def write(*lines):
        with gzip.open(dump, "wt") as f:
            f.writelines(lines)

    write(ol_row("edition", **book), author, work)
    for _ in range(2):
        assert import_editions(db, "openlibrary", dump) == 3
    assert main(["--database", str(db), "lookup", "openlibrary", "0306406152"]) == 0
    (edition,) = json.loads(capsys.readouterr().out)
    assert edition["isbns"] == ["9780306406157"]
    assert edition["author_names"] == {"/authors/OL2A": "Auteur"}
    assert edition["work_authors"] == ["/authors/OL2A"]
    assert edition["authors"] == []

    def result(title, metadata):
        row = {"title": title, "category": 7020, "metadata": metadata}
        enrich_rows(db, [row])
        return row["metadata"].get("edition")

    assert result("ISBN: 0-306-40615-2.epub", {}) == edition
    assert result("ISBN-13 9780306406158", {}) is None
    assert result("Le livre", {}) is None
    assert result("Le livre", {"book": {"isbn13": "9780306406157"}}) == edition
    assert result("ISBN: 9780261102217", {"book": {"isbn13": "9780306406157"}}) is None
    # Failed update rolls back the first valid line too.
    write(ol_row("edition", **{**book, "title": "Changed"}), "truncated")
    with pytest.raises(ValueError, match="record 2"):
        import_editions(db, "openlibrary", dump)
    assert result("", {"book": {"isbn10": "0306406152"}}) == edition
    translated = {**book, "key": "/books/OL2M", "title": "Another edition"}
    write(ol_row("edition", **translated))
    import_editions(db, "openlibrary", dump)
    assert result("", {"book": {"isbn13": "9780306406157"}}) is None
    # A corrected identifier removes only that edition's old alias.
    write(ol_row("edition", **{**translated, "isbn_10": [], "isbn_13": ["9780261102217"]}))
    import_editions(db, "openlibrary", dump)
    assert result("", {"book": {"isbn10": "0306406152"}}) == edition
    assert isbn13("0-8044-2957-X") == "9780804429573"
    assert not isbn13("9790060115615")  # ISMN is a different identifier namespace.


def test_music_release_and_release_group_stay_distinct(tmp_path, capsys):
    db = tmp_path / "editions.sqlite"
    dump = tmp_path / "releases.jsonl"
    group = "10000000-0000-4000-8000-000000000001"
    album = {
        "title": "Disque_1",
        "release-group": {"id": group},
        "artist-credit": [{"name": "A", "joinphrase": " & "}, {"name": "B"}],
        "media": [
            {
                "position": 1,
                "format": "CD",
                "track-count": 1,
                "tracks": [{"number": "A1", "title": "Intro", "recording": {"id": "recording-id"}}],
            }
        ],
    }
    ids = ["10000000-0000-4000-8000-000000000002", "10000000-0000-4000-8000-000000000003"]
    dump.write_text("\n".join(json.dumps({**album, "id": key, "barcode": "0012"}) for key in ids))
    assert main(["--database", str(db), "import", "musicbrainz", str(dump)]) == 0
    capsys.readouterr()
    assert main(["--database", str(db), "search", "musicbrainz", "DISQUE_"]) == 0
    records = json.loads(capsys.readouterr().out)
    assert [r["id"] for r in records] == ids
    assert records[0]["artist_credit"] == "A & B" and records[0]["barcode"] == "0012"
    assert records[0]["media"][0]["tracks"] == 1
    assert records[0]["media"][0]["tracklist"] == [
        {"number": "A1", "title": "Intro", "recording_id": "recording-id"}
    ]
    rows = [
        {"title": "Disque_1", "category": 3010, "metadata": {"music": m}}
        for m in [
            {"musicbrainzReleaseId": ids[1].upper()},
            {"musicbrainzReleaseGroupId": group},
            {"title": "Disque_1"},
        ]
    ]
    enrich_rows(db, rows)
    assert rows[0]["metadata"]["edition"]["id"] == ids[1]
    assert all("edition" not in r["metadata"] for r in rows[1:])
    assert main(["--database", str(db), "search", "musicbrainz", "%"]) == 0
    assert json.loads(capsys.readouterr().out) == []
