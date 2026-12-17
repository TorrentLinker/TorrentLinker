"""TMDb's original_language: stored on every fetch, read back at scoring so the MULTI criterion
skips a French original, and backfilled lazily (queued, never asked inline). TMDb is fake."""

import threading

from tests.test_media_tracker import library  # noqa: F401  (the library fixture)
from tests.test_tracker_films import CATALOGUE, FakeTmdb, build
from tests.test_tracker_series import FakeTmdb as SeriesTmdb

LANGUAGES = {"1": "en", "2": "ja", "3": "fr", "9": "fr"}
PREFERENCES = {"active": "HDLight 1080p MULTI"}
NAME = "Film.2020.FRENCH.1080p.x265.EAC3.5.1"


class LanguageTmdb(FakeTmdb):
    def details(self, tmdb_id, media_type):
        info = super().details(tmdb_id, media_type)
        if info is not None:
            info.raw["original_language"] = LANGUAGES[tmdb_id]
        return info


class SeriesLanguageTmdb(SeriesTmdb):
    def details(self, tmdb_id, media_type):
        info = super().details(tmdb_id, media_type)
        info.raw["original_language"] = "fr"
        return info


def films(library, tmp_path):  # noqa: F811
    library.tmdb = LanguageTmdb()
    library.tmdb_client = lambda key: library.tmdb
    library.setup_for_test = build(tmp_path, CATALOGUE)
    return library


def language(library, tmdb):  # noqa: F811
    with library.lock:
        row = library.db.execute(
            "SELECT original_language FROM film_meta WHERE tmdb=?", (tmdb,)
        ).fetchone()
    return row[0]


def multi(result):
    return next((c for c in result["criteria"] if c["key"] == "multi"), None)


def test_migration_adds_the_column_to_older_tables(library):  # noqa: F811
    for table in ("film_meta", "series_meta"):
        library.db.execute(f"ALTER TABLE {table} DROP COLUMN original_language")
    library.create_films()
    library.create_series()
    for table in ("film_meta", "series_meta"):
        columns = {r[1] for r in library.db.execute(f"PRAGMA table_info({table})")}
        assert "original_language" in columns


def test_a_fetch_stores_the_original_language(library, tmp_path):  # noqa: F811
    media = films(library, tmp_path)
    assert media._fetch_meta(media.tmdb, "1") and media._fetch_meta(media.tmdb, "3")
    assert language(media, "1") == "en" and language(media, "3") == "fr"
    series = SeriesLanguageTmdb()
    assert media._series_fetch_meta(series, "10")
    assert media.original_language("tv", "10") == "fr"


def test_a_french_original_has_no_multi_criterion_but_an_english_one_does(
    library,  # noqa: F811
    tmp_path,
):
    media = films(library, tmp_path)
    media._fetch_meta(media.tmdb, "1")
    media._fetch_meta(media.tmdb, "3")
    facts = {"kind": "movie", "runtime": 120}
    english = media._score(PREFERENCES, NAME, 4_000_000_000, {**facts, "tmdb": "1"})
    french = media._score(PREFERENCES, NAME, 4_000_000_000, {**facts, "tmdb": "3"})
    assert multi(english) is not None and not multi(english)["ok"]
    assert multi(french) is None
    # Found by title and year when the facts carry no TMDb id.
    media.db.execute("INSERT INTO film_title VALUES (?,?,0,0)", (_key("Alien", "1979"), "3"))
    assert media.original_language("movie", "", "Alien", "1979") == "fr"


def _key(title, year):
    from torrentlinker.media_tracker import film_key

    return film_key(title, year)


def test_a_row_without_the_language_is_queued_not_asked(library, tmp_path):  # noqa: F811
    media = films(library, tmp_path)
    media._fetch_meta(media.tmdb, "1")
    media.db.execute("UPDATE film_meta SET original_language=NULL WHERE tmdb='1'")
    media.tmdb.detailed.clear()
    result = media._score(
        PREFERENCES, NAME, 4_000_000_000, {"kind": "movie", "runtime": 120, "tmdb": "1"}
    )
    assert multi(result) is not None  # unknown for now: scored as before
    assert media.tmdb.detailed == [] and media.tmdb.lookups == []
    assert media.language_due("movie") == ["1"]
    assert media.language_due("movie") == []  # taken off the queue once handed over


def test_the_refresh_reads_the_queued_ids_at_its_own_pace(library, tmp_path):  # noqa: F811
    media = films(library, tmp_path)
    media._fetch_meta(media.tmdb, "1")
    media.db.execute("UPDATE film_meta SET original_language=NULL WHERE tmdb='1'")
    media.original_language("movie", "1")  # scoring queues it
    media.tmdb.detailed.clear()
    setup = media.setup_for_test
    media.films_sync("default", setup)
    status = media.films_identify("default", setup, threading.Event(), pause=0)
    assert status == "complete"
    assert language(media, "1") == "en"
    assert media.tmdb.detailed.count("1") == 1  # asked once, by the refresh
