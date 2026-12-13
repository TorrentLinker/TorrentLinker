import hashlib
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from tests.test_media_release_details import C411, DEBORAH, body, library, setup
from torrentlinker.domain import Torrent

BASE = "https://image.tmdb.org/t/p/"
HASH = "b" * 40


@pytest.mark.parametrize("source", ["tmdb", "c411"])
def test_series_rechecks_poster_when_download_and_metadata_update_overlap(
    tmp_path, monkeypatch, source
):
    media = library(tmp_path, [])
    if source == "tmdb":
        table, column, key, cache_key = "series_meta", "tmdb", "19", "19"
    else:
        table, column, key, cache_key = "series_c411", "tkey", "show", "c411:show"
    old, new = BASE + "w342/old.jpg", BASE + "original/new.jpg"
    entry = {
        "id": "show",
        "tmdb": key if source == "tmdb" else "",
        "c411": key if source == "c411" else "",
        "meta": {"poster": old},
    }
    monkeypatch.setattr(media, "series_index", lambda: [entry])
    with media.db:
        media.db.execute("DROP TABLE series_artwork")
        media.db.execute("CREATE TABLE series_artwork(tmdb TEXT PRIMARY KEY, artwork TEXT)")
        media.db.execute(f"INSERT INTO {table}({column},poster) VALUES (?,?)", (key, old))
        # An old-format entry cannot establish which URL supplied its bytes.
        media.db.execute(
            "INSERT INTO series_artwork(tmdb,artwork) VALUES (?,?)",
            (cache_key, "asset:" + "0" * 64 + ".png"),
        )
    media.create_series()
    called, resume = threading.Event(), threading.Event()
    urls = []

    def fetch(url):
        urls.append(url)
        if url == old:
            called.set()
            assert resume.wait(5)
        return url.encode(), "image/jpeg"

    def asset(data):
        return "asset:" + hashlib.sha256(data).hexdigest() + ".webp"

    monkeypatch.setattr("torrentlinker.assistant.images.fetch_image", fetch)
    monkeypatch.setattr(media, "cache_artwork", asset)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(media.series_artwork, "default", "show")
        try:
            assert called.wait(5)
            second = pool.submit(media.series_artwork, "default", "show")
            with media.lock, media.db:
                media.db.execute(f"UPDATE {table} SET poster=? WHERE {column}=?", (new, key))
        finally:
            resume.set()
        assert first.result().name == second.result().name == asset(new.encode())[6:]
    assert urls == [old, new]
    replacement = BASE + "w780/replacement.jpg"
    with media.db:
        media.db.execute(f"UPDATE {table} SET poster=? WHERE {column}=?", (replacement, key))
    assert media.series_artwork("default", "show").name == asset(replacement.encode())[6:]
    assert media.series_artwork("default", "show").name == asset(replacement.encode())[6:]
    with media.db:
        media.db.execute(
            f"UPDATE {table} SET poster=? WHERE {column}=?",
            ("https://other.example/t/p/w500/new.jpg", key),
        )
    assert media.series_artwork("default", "show") is None
    assert urls == [old, new, replacement]


def test_exact_download_hash_reuses_backfilled_facts_before_title_match(tmp_path):
    media = library(tmp_path, [("The Taking of Deborah Logan", "2014")])
    ix = C411()
    app = setup(ix)
    requested = []

    def metadata(hashes):
        requested.extend(hashes)
        return {
            HASH: {
                "media": {
                    "kind": "movie",
                    "title": "Exact release",
                    "cast": ["Alice"],
                    "overview": "Exact synopsis",
                    "tmdbId": 7,
                    "tmdbType": "movie",
                },
                "posterUrl": BASE + "w342/p.jpg",
            }
        }

    app.store.catalogue_metadata = metadata
    with media.db:
        row = body(media, "0")
        row["artwork"] = "/films/cover.jpg"
        media.db.execute("UPDATE media_items SET body=? WHERE id='0'", (json.dumps(row),))
    downloaded = Torrent(HASH, "rip", Path("/films"), {"0.mkv": 1}, progress=1.0)
    media.enrich("default", app, threading.Event(), print, [downloaded])
    film = body(media, "0")
    assert requested == [HASH] and ix.calls == []
    assert (film["release_details"], film["tmdb_id"], film["actors"]) == (HASH, "7", "Alice")
    assert film["description"] == "Exact synopsis" and film["artwork"] == "/films/cover.jpg"


@pytest.mark.parametrize("kind", ["tv", "movie"])
def test_wrong_kind_exact_and_sparse_catalogue_records_fall_back(tmp_path, kind):
    media = library(tmp_path, [("The Taking of Deborah Logan", "2014")])
    ix = C411()
    app = setup(ix)
    app.store.catalogue_metadata = lambda hashes: {
        HASH: {
            "media": {
                "kind": kind,
                "title": "Other",
                "overview": "Other",
                "cast": ["X"] if kind == "tv" else [],
            }
        }
    }
    downloaded = Torrent(HASH, "rip", Path("/films"), {"0.mkv": 1}, progress=1.0)
    media.enrich("default", app, threading.Event(), print, [downloaded])
    assert ix.calls == ([DEBORAH] if kind == "tv" else [HASH])
    assert body(media, "0").get("actors") != "X"


def test_library_series_uses_persisted_c411_row_and_only_a_typed_provider_id(tmp_path):
    from torrentlinker.store import CatalogueRow, Store

    media = library(tmp_path, [("Episode 1", "")])
    ix = C411()
    app = setup(ix)
    app.store = Store(tmp_path / "catalogue.sqlite")
    app.store.save_catalogue([CatalogueRow(HASH, "Example.S01E01", 1, 1, 5000, "", "", 0)])
    facts = {
        "media": {
            "kind": "tv",
            "title": "Example",
            "overview": "Series synopsis",
            "directors": ["Director"],
            "tmdbId": 42,
            "tmdbType": "movie",
        }
    }
    with app.store._db:
        app.store._db.execute(
            "UPDATE catalogue SET metadata=? WHERE tracker='c411' AND infohash=?",
            (json.dumps(facts), HASH),
        )
    with media.db:
        row = body(media, "0")
        row["series"] = "Example"
        media.db.execute("UPDATE media_items SET body=? WHERE id='0'", (json.dumps(row),))
    downloaded = Torrent(HASH, "Example.S01E01", Path("/films"), {"0.mkv": 1}, progress=1.0)
    media.enrich("default", app, threading.Event(), print, [downloaded])
    result = body(media, "0")
    assert ix.calls == [] and result["release_details"] == HASH
    assert result["description"] == "Series synopsis" and "tmdb_id" not in result
