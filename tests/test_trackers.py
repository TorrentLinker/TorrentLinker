"""Trackers (ADR-0025, ADR-0031): per-Tracker storage, recognition by announce host, order."""

import json
import sqlite3
from pathlib import Path

import pytest

from torrentlinker.config import Settings
from torrentlinker.domain import Torrent
from torrentlinker.reseed import TAG
from torrentlinker.seeding import indexer_torrents
from torrentlinker.store import CatalogueRow, CrawlState, Store
from torrentlinker.trackers import TRACKERS, tracker, tracker_of_url, valid_order
from torrentlinker.zen import is_indexer_torrent

C411_URL = "https://c411.org/api/torznab"
HASH = "ab" * 20

OLD_SCHEMA = """
CREATE TABLE catalogue (infohash TEXT PRIMARY KEY, title TEXT NOT NULL, size INTEGER NOT NULL,
  seeders INTEGER NOT NULL, category INTEGER, download_url TEXT NOT NULL,
  details_url TEXT NOT NULL, seen_at REAL NOT NULL, source TEXT NOT NULL DEFAULT 'indexer',
  root INTEGER);
CREATE INDEX catalogue_by_size ON catalogue(size);
CREATE TABLE catalogue_crawl (category INTEGER PRIMARY KEY, next_offset INTEGER NOT NULL DEFAULT 0,
  complete INTEGER NOT NULL DEFAULT 0, updated_at REAL, limited INTEGER NOT NULL DEFAULT 0);
CREATE TABLE unavailable_torrent (infohash TEXT PRIMARY KEY, seen_at REAL NOT NULL);
CREATE TABLE catalogue_feed (name TEXT PRIMARY KEY, next_page INTEGER NOT NULL DEFAULT 1,
  updated_at REAL, count INTEGER NOT NULL DEFAULT 0, limited INTEGER NOT NULL DEFAULT 0,
  head_hashes TEXT NOT NULL DEFAULT '[]', started_at REAL);
CREATE TABLE category_options (subcategory INTEGER PRIMARY KEY, body TEXT NOT NULL,
  fetched_at REAL NOT NULL);
CREATE TABLE profile_history (account TEXT NOT NULL, day TEXT NOT NULL, payload TEXT NOT NULL,
  PRIMARY KEY (account, day));
CREATE TABLE download_queue (id TEXT PRIMARY KEY, payload TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'queued', reason TEXT NOT NULL DEFAULT '',
  added_at REAL NOT NULL, priority INTEGER NOT NULL DEFAULT 0,
  retry_safe INTEGER NOT NULL DEFAULT 0);
"""


def row(title="Film", category=2000, seeders=3) -> CatalogueRow:
    return CatalogueRow(HASH, title, 100, seeders, category, "u", "d", 1.0, "indexer", 1)


def test_a_database_from_before_trackers_ends_up_entirely_under_c411(tmp_path: Path) -> None:
    path = tmp_path / "s.db"
    with sqlite3.connect(path) as db:
        db.executescript(OLD_SCHEMA)
        db.execute(
            "INSERT INTO catalogue VALUES (?,?,?,?,?,?,?,?,?,?)",
            (HASH, "Film", 100, 3, 2000, "u", "d", 1.0, "indexer", 1),
        )
        db.execute("INSERT INTO catalogue_crawl VALUES (2000, 300, 0, 5.0, 1)")
        db.execute("INSERT INTO unavailable_torrent VALUES ('cd', 7.0)")
        db.execute("INSERT INTO catalogue_feed (name, next_page) VALUES ('c411-latest:x', 4)")
        db.execute("INSERT INTO category_options VALUES (5, '{}', 9.0)")
        db.execute("INSERT INTO profile_history VALUES ('acc', '2026-11-01', '{\"up\": 1}')")
        db.execute("INSERT INTO download_queue (id, payload, added_at) VALUES ('k', '{}', 1.0)")

    store = Store(path)

    assert store.catalogue() == [row()]
    assert store.crawl_state(2000) == CrawlState(2000, 300, False, 5.0, True)
    assert store.known_hashes(["cd"]) == {"cd"}
    assert store.feed_state("c411-latest:x").next_page == 4
    assert store.cached_options(5) == ("{}", 9.0)
    assert store.profile_day("acc", "2026-11-01") == {"up": 1}
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT tracker FROM download_queue").fetchall() == [("c411",)]
        assert db.execute("SELECT DISTINCT tracker FROM catalogue").fetchall() == [("c411",)]
    # The migration runs once.
    assert Store(path).catalogue() == [row()]
    with sqlite3.connect(path) as db:  # the size index survived the rebuild
        names = {r[1] for r in db.execute("PRAGMA index_list(catalogue)")}
    assert "catalogue_by_size" in names


def test_a_database_that_held_tr4ker_drops_its_rows_and_keeps_c411s(tmp_path: Path) -> None:
    """ADR-0031: tr4ker's Catalogue, crawl state, snapshots, payouts, queued downloads and
    Cross-seed history go on upgrade; c411's stay."""
    path = tmp_path / "s.db"
    c411 = Store(path)
    c411.save_catalogue([row("c411 title", 2000, seeders=5)])
    c411.save_profile_day("acc", "d", {"v": 1})
    c411.enqueue_download("a", {"title": "A"})
    with sqlite3.connect(path) as db:
        db.execute(
            "INSERT INTO catalogue (infohash, title, size, seeders, category, download_url,"
            " details_url, seen_at, source, root, tracker)"
            " VALUES (?, 'tr4ker title', 1, 9, 2000, 'u', 'd', 1.0, 'indexer', 1, 'tr4ker')",
            (HASH,),
        )
        db.execute("INSERT INTO profile_history VALUES ('acc', 'd', '{}', 'tr4ker')")
        db.execute("INSERT INTO catalogue_crawl (category, tracker) VALUES (2000, 'tr4ker')")
        db.execute(
            "INSERT INTO download_queue (id, payload, added_at, tracker)"
            " VALUES ('b', '{}', 1.0, 'tr4ker')"
        )
        db.execute("CREATE TABLE tr4ker_payout (account TEXT, key TEXT, amount REAL, seen_at REAL)")
    reopened = Store(path)
    assert [r.title for r in reopened.catalogue()] == ["c411 title"]
    assert reopened.profile_day("acc", "d") == {"v": 1}
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT DISTINCT tracker FROM catalogue").fetchall() == [("c411",)]
        assert db.execute("SELECT DISTINCT tracker FROM catalogue_crawl").fetchall() == []
        assert db.execute("SELECT id, tracker FROM download_queue").fetchall() == [("a", "c411")]
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "tr4ker_payout" not in tables


def test_an_unavailable_torrent_is_unavailable_on_c411(tmp_path: Path) -> None:
    c411 = Store(tmp_path / "s.db")
    c411.save_catalogue([row()])
    c411.drop_unavailable_torrent(HASH)
    assert c411.catalogue() == []
    c411.save_catalogue([row()])
    assert c411.catalogue() == []  # a refresh does not restore it on c411


def test_queued_downloads_remember_their_tracker(tmp_path: Path) -> None:
    store = Store(tmp_path / "s.db")
    store.enqueue_download("a", {"title": "A"})
    with sqlite3.connect(tmp_path / "s.db") as db:
        assert dict(db.execute("SELECT id, tracker FROM download_queue")) == {"a": "c411"}


def test_an_unknown_tracker_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        Store(tmp_path / "s.db").for_tracker("nope")


def torrent(hash_: str, announce: str, *more: str, tags=frozenset()) -> Torrent:
    from dataclasses import replace

    base = Torrent(hash_, hash_, Path("/d"), tracker=announce, tags=tags)
    return replace(base, trackers=tuple(more)) if more else base


C411_ANNOUNCE = "https://tracker.c411.org/announce/secret-not-stored"
C411_ALT = "https://tk.c411.tw/announce/x"


def test_a_torrent_is_recognised_by_its_own_announce_hosts() -> None:
    assert is_indexer_torrent(C411_ANNOUNCE, C411_URL) and is_indexer_torrent(C411_ALT, C411_URL)
    assert not is_indexer_torrent("https://evil-c411.org/announce", C411_URL)
    assert not is_indexer_torrent("https://c411.org.evil.test/announce", C411_URL)


def test_indexer_torrents_keep_c411_apart_even_with_a_tag_or_known_hash() -> None:
    mine = torrent("c1", C411_ANNOUNCE)
    untracked = torrent("u1", "", tags=frozenset({TAG}))
    everything = [mine, untracked]
    assert indexer_torrents(everything, C411_URL, known=set()) == [mine, untracked]


def test_c411_is_the_only_tracker_with_its_hosts_tags_and_secret_names() -> None:
    assert list(TRACKERS) == ["c411"]
    assert tracker_of_url(C411_ALT) is TRACKERS["c411"]
    assert tracker_of_url("https://tr4ker.net/announce/x") is None
    assert tracker_of_url("https://example.org/announce") is None
    assert tracker("c411").source == "C411"
    assert tracker("c411").api_key_secret == "indexer-api-key"  # unchanged
    assert tracker("c411").announce_secret == "announce-url"
    with pytest.raises(ValueError):
        tracker("tr4ker")


def test_tracker_order_holds_c411_and_heals_bad_values() -> None:
    assert Settings().tracker_order == ["c411"]
    assert valid_order(["tr4ker"]) == ["c411"]
    assert valid_order(["tr4ker", "x", 3, "c411"]) == ["c411"]
    assert valid_order("nonsense") == ["c411"]


def test_the_tracker_order_survives_a_save_and_never_holds_a_secret(tmp_path: Path) -> None:
    settings = Settings()
    path = tmp_path / "settings.json"
    settings.save(path)
    assert Settings.load(path).tracker_order == ["c411"]
    text = path.read_text()
    assert json.loads(text)["tracker_order"] == ["c411"]
    for name in ("indexer-key-tr4ker", "indexer-passkey-tr4ker", "announce-url", "apikey"):
        assert name not in text
    old = json.loads(text)
    old["tracker_order"] = ["tr4ker", "c411"]  # a file that still held tr4ker
    path.write_text(json.dumps(old))
    assert Settings.load(path).tracker_order == ["c411"]


def test_a_configuration_with_a_tr4ker_indexer_loads_without_it(tmp_path: Path) -> None:
    """ADR-0031: the account's Indexer, added by hand or imported, leaves on upgrade."""
    path = tmp_path / "settings.json"
    Settings().save(path)
    saved = json.loads(path.read_text())
    saved["indexers"] += [
        {"url": "https://tr4ker.net/api", "id": "tr4ker", "name": "tr4ker", "enabled": True},
        {"url": "https://tr4ker.net/api/torznab/all", "id": "abc", "name": "T4K", "source": "x"},
        {"url": "https://other.example/api", "id": "other", "name": "Other", "enabled": True},
    ]
    path.write_text(json.dumps(saved))
    loaded = Settings.load(path)
    assert [i.id for i in loaded.indexers] == ["c411", "other"]


def test_c411_stays_the_default_tracker_indexer() -> None:
    settings = Settings()
    assert settings.tracker_indexer("c411") is settings.indexer
    with pytest.raises(ValueError):
        settings.tracker_indexer("nope")
