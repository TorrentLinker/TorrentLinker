import sqlite3
from pathlib import Path

import pytest

from torrentlinker.store import Store


def test_edited_query_is_remembered_per_local_item(tmp_path: Path) -> None:
    item = Path("/storage/E-Book/Le joueur d'echecs - Stefan Zweig.epub")
    Store(tmp_path / "s.db").set_item_query(item, "joueur echecs zweig")

    reopened = Store(tmp_path / "s.db")

    assert reopened.item_query(item) == "joueur echecs zweig"
    assert reopened.item_query(Path("/other")) is None


def test_old_completed_crawls_are_rechecked_without_losing_torrents(tmp_path: Path) -> None:
    from torrentlinker.store import CatalogueRow, CrawlState

    path = tmp_path / "s.db"
    store = Store(path)
    row = CatalogueRow("aa" * 20, "Book", 1, 1, 7000, "u", "d", 0)
    store.save_catalogue([row])
    with sqlite3.connect(path) as db:
        db.execute("DROP TABLE catalogue_crawl")
        db.execute(
            "CREATE TABLE catalogue_crawl (category INTEGER PRIMARY KEY, next_offset INTEGER,"
            " complete INTEGER, updated_at REAL)"
        )
        db.execute("INSERT INTO catalogue_crawl VALUES (7000, 0, 1, 123)")

    reopened = Store(path)

    assert reopened.crawl_state(7000) == CrawlState(7000, updated_at=123)
    assert reopened.catalogue() == [row]
    reopened.save_crawl_state(CrawlState(7000, complete=True, updated_at=124))
    assert Store(path).crawl_state(7000).complete  # migration runs only once


def test_interrupted_catalogue_copy_leaves_legacy_schema_and_retries(tmp_path, monkeypatch):
    path = tmp_path / "catalogue.sqlite"
    titles = ["First title", "Long title " * 1200]
    with sqlite3.connect(path) as db:
        db.execute(
            "CREATE TABLE catalogue (infohash TEXT PRIMARY KEY, title TEXT NOT NULL,"
            " size INTEGER, seeders INTEGER, category INTEGER, download_url TEXT,"
            " details_url TEXT, seen_at REAL)"
        )
        db.executemany(
            "INSERT INTO catalogue VALUES (?, ?, 123, 1, 7000, '', '', 1)",
            [(str(index), title) for index, title in enumerate(titles)],
        )
        old_columns = db.execute("PRAGMA table_info(catalogue)").fetchall()

    connect = sqlite3.connect

    def limited_connection(*args, **kwargs):
        db = connect(*args, **kwargs)
        # SQLite can copy the first row; the second exceeds this connection's row limit.
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 6000)
        return db

    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", limited_connection)
        with pytest.raises(sqlite3.DataError):
            Store(path)

    with sqlite3.connect(path) as db:
        assert db.execute("PRAGMA table_info(catalogue)").fetchall() == old_columns
        assert db.execute("SELECT title FROM catalogue ORDER BY infohash").fetchall() == [
            (title,) for title in titles
        ]
        assert not db.execute(
            "SELECT name FROM sqlite_schema WHERE name='catalogue_before_trackers'"
        ).fetchall()
    assert sorted(row.title for row in Store(path).catalogue()) == titles


def test_startup_recovers_legacy_tables_and_preserves_newer_live_rows(tmp_path):
    path = tmp_path / "catalogue.sqlite"
    current = Store(path)
    current.save_profile_day("owner", "2026-01-02", {"score": 20})
    current.save_profile_day("owner", "2026-01-03", {"score": 30})
    with sqlite3.connect(path) as db:
        # Simulate interruption after the Catalogue was renamed but before its replacement existed.
        db.execute("DROP TABLE catalogue")
        db.execute(
            "CREATE TABLE catalogue_before_trackers (infohash TEXT PRIMARY KEY, title TEXT,"
            " size INTEGER, seeders INTEGER, category INTEGER, download_url TEXT,"
            " details_url TEXT, seen_at REAL)"
        )
        db.execute("CREATE INDEX catalogue_by_size ON catalogue_before_trackers(size)")
        db.execute(
            "INSERT INTO catalogue_before_trackers VALUES ('aa', 'Local book', 12, 3, 7000,"
            " '', '', 1)"
        )
        # The affected app has already written two days to the replacement history.
        db.execute(
            "CREATE TABLE profile_history_before_trackers"
            " (account TEXT, day TEXT, payload TEXT, PRIMARY KEY (account, day))"
        )
        db.executemany(
            "INSERT INTO profile_history_before_trackers VALUES ('owner', ?, ?)",
            [("2026-01-01", '{"score": 1}'), ("2026-01-02", '{"score": 2}')],
        )

    for _ in range(2):
        recovered = Store(path)
        assert [row.title for row in recovered.catalogue()] == ["Local book"]
        assert recovered.profile_day("owner", "2026-01-01") == {"score": 1}
        assert recovered.profile_day("owner", "2026-01-02") == {"score": 20}
        assert recovered.profile_day("owner", "2026-01-03") == {"score": 30}
    with sqlite3.connect(path) as db:
        assert not db.execute(
            "SELECT name FROM sqlite_schema WHERE name GLOB '*_before_trackers'"
        ).fetchall()
        assert db.execute(
            "SELECT tbl_name FROM sqlite_schema WHERE name='catalogue_by_size'"
        ).fetchone() == ("catalogue",)


def test_existing_feed_states_accept_persistent_sync_checkpoints(tmp_path: Path) -> None:
    from dataclasses import replace

    from torrentlinker.store import FeedState

    path = tmp_path / "s.db"
    with sqlite3.connect(path) as db:
        db.execute(
            "CREATE TABLE catalogue_feed (name TEXT PRIMARY KEY, next_page INTEGER,"
            " updated_at REAL, count INTEGER, limited INTEGER)"
        )
        db.execute("INSERT INTO catalogue_feed VALUES ('live', 2, 123, 500, 1)")

    store = Store(path)
    state = store.feed_state("live")
    assert state == FeedState("live", 2, 123, 500, True)
    checkpoint = replace(state, head_hashes=("a" * 40, "b" * 40))
    store.save_feed_state(checkpoint)
    assert Store(path).feed_state("live") == checkpoint


def test_the_plan_and_what_was_sent_survive_a_restart(tmp_path: Path) -> None:
    from torrentlinker.store import SavedPlanItem

    items = [
        SavedPlanItem(f"{c * 40}", f"Book {c}", 1000, 2, 7020, "/dl", 0.1, 3.5) for c in "abcd"
    ]
    store = Store(tmp_path / "s.db")
    store.save_plan(items, made_at=1000.0)
    store.set_plan_sending(True)
    store.mark_plan_item("a" * 40, "added")
    store.mark_plan_item("b" * 40, "refused", "already in qBittorrent")
    store.mark_plan_item("c" * 40, "failed", "HTTP 500")

    saved = Store(tmp_path / "s.db").saved_plan()

    assert saved is not None and saved.sending and saved.made_at == 1000.0
    assert [i.title for i in saved.pending] == ["Book c", "Book d"]  # failed ones are retried
    assert saved.items[1].reason == "already in qBittorrent"


def test_clearing_the_plan_leaves_nothing_saved(tmp_path: Path) -> None:
    from torrentlinker.store import SavedPlanItem

    store = Store(tmp_path / "s.db")
    store.save_plan([SavedPlanItem("a" * 40, "Book", 1, 1, None, "/dl", 0.1, None)])

    store.clear_plan()

    assert store.saved_plan() is None


def test_a_plan_saved_by_0_2_3_gets_room_for_its_zen(tmp_path: Path) -> None:
    db = sqlite3.connect(tmp_path / "s.db")
    db.execute(
        "CREATE TABLE plan_state (id INTEGER PRIMARY KEY CHECK (id = 1),"
        " made_at REAL NOT NULL, sending INTEGER NOT NULL DEFAULT 0)"
    )
    db.execute("INSERT INTO plan_state VALUES (1, 5.0, 1)")
    db.commit()
    db.close()

    saved = Store(tmp_path / "s.db").saved_plan()

    assert saved is not None and saved.sending and saved.zen_added is None


def test_uploads_are_remembered_newest_first(tmp_path: Path) -> None:
    from torrentlinker.store import SavedUpload

    store = Store(tmp_path / "s.db")
    store.save_upload(SavedUpload(Path("/l/a"), "A.NOTAG.STL", "aa" * 20, 1, 10.0))
    store.save_upload(SavedUpload(Path("/l/b"), "B.NOTAG.STL", "bb" * 20, None, 20.0))

    assert [u.title for u in Store(tmp_path / "s.db").uploads()] == ["B.NOTAG.STL", "A.NOTAG.STL"]


def test_a_catalogue_without_tracker_demand_or_dates_gains_them_from_stored_metadata(tmp_path):
    path = tmp_path / "catalogue.sqlite"
    with sqlite3.connect(path) as db:
        db.execute(
            "CREATE TABLE catalogue (infohash TEXT PRIMARY KEY, title TEXT NOT NULL,"
            " size INTEGER, seeders INTEGER, category INTEGER, download_url TEXT,"
            " details_url TEXT, seen_at REAL, metadata TEXT)"
        )
        db.executemany(
            "INSERT INTO catalogue VALUES (?, ?, 1, 1, 7000, '', '', 1, ?)",
            [
                ("aa", "Dated", '{"createdAt":"2026-01-01T00:00:00.000Z"}'),
                ("bb", "Undated", '{"other":1}'),
                ("cc", "No metadata", None),
            ],
        )
    store = Store(path)
    rows = {row.title: row for row in store.catalogue()}
    assert rows["Dated"].published_at == 1767225600
    assert rows["Undated"].published_at is None and rows["No metadata"].published_at is None
    assert all(row.leechers is None for row in rows.values())

    # A detail read can supply a creation date after the upgrade. A replay of the
    # historical date backfill would silently replace this row's missing list date.
    store.merge_catalogue_metadata("bb", {"createdAt": "2026-03-01T00:00:00Z"})
    reopened = Store(path)
    assert reopened.catalogue_metadata(["bb"])["bb"]["createdAt"] == "2026-03-01T00:00:00Z"
    assert {row.title: row for row in reopened.catalogue()} == rows


def test_an_interrupted_rebuild_is_recovered_with_dates_from_its_metadata(tmp_path):
    path = tmp_path / "catalogue.sqlite"
    Store(path)
    with sqlite3.connect(path) as db:
        db.execute("DROP TABLE catalogue")
        db.execute(
            "CREATE TABLE catalogue_before_trackers (infohash TEXT PRIMARY KEY, title TEXT,"
            " size INTEGER, seeders INTEGER, category INTEGER, download_url TEXT,"
            " details_url TEXT, seen_at REAL, metadata TEXT)"
        )
        db.execute(
            "INSERT INTO catalogue_before_trackers VALUES ('aa', 'Dated', 1, 1, 7000, '', '', 1,"
            ' \'{"createdAt":"2026-01-01T00:00:00Z"}\')'
        )
    (row,) = Store(path).catalogue()
    assert (row.title, row.published_at, row.leechers) == ("Dated", 1767225600, None)
