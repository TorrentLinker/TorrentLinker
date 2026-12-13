"""ADR-0031: an upgrade drops everything tr4ker and starts without errors."""

import json
import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from tests.test_web_jobs import login
from torrentlinker.config import Settings
from torrentlinker.feeds import FeedService, Subscription
from torrentlinker.store import Store
from torrentlinker.web.app import create_app
from torrentlinker.web.security import ServerSecrets


def old_configuration(directory: Path) -> None:
    """A directory as a version with the tr4ker account left it."""
    directory.mkdir(parents=True)
    Settings().save(directory / "settings.json")
    saved = json.loads((directory / "settings.json").read_text())
    saved["indexers"].append(
        {"url": "https://tr4ker.net/api", "id": "tr4ker", "name": "tr4ker", "enabled": True}
    )
    saved["tracker_order"] = ["tr4ker", "c411"]
    (directory / "settings.json").write_text(json.dumps(saved))
    ServerSecrets(directory).update(
        {
            "indexer-key-tr4ker": "KEY-T4K",
            "indexer-passkey-tr4ker": "PASS-T4K",
            "announce-url-tr4ker": "https://tk.tr4ker.net/announce/PASS-T4K",
            "indexer-api-key": "C411-KEY",
        }
    )
    (directory / "tr4ker-companion.json").write_text("{}")
    feeds = FeedService(directory / "feeds.sqlite", lambda: None)
    mine = feeds.save(Subscription(name="Mine", categories=[2030]))
    feeds.db.executemany(
        "INSERT INTO subscriptions(id, payload) VALUES(?, ?)",
        [
            ("old-feed", json.dumps({"name": "T4K feed", "tracker": "tr4ker", "freeleech": True})),
            (
                "old-query",
                json.dumps({"name": "T4K query", "tracker": "tr4ker", "query": "dune"}),
            ),
            (
                "old-keys",
                json.dumps({"name": "Odd", "tracker": "c411", "feed_category": "films"}),
            ),
        ],
    )
    feeds.db.execute("INSERT INTO memberships(feed, infohash) VALUES('old-feed', 'a')")
    feeds.db.commit()
    assert mine.id
    with sqlite3.connect(directory / "catalogue.sqlite") as db:
        Store(directory / "catalogue.sqlite")
        db.execute(
            "INSERT INTO catalogue (infohash, title, size, seeders, category, download_url,"
            " details_url, seen_at, source, root, tracker)"
            " VALUES ('x', 'T', 1, 1, 2000, '', '', 1.0, 'indexer', 1, 'tr4ker')"
        )


def test_an_upgraded_configuration_starts_and_forgets_tr4ker(tmp_path):
    directory = tmp_path / "config"
    old_configuration(directory)

    app = create_app(directory, password="test-password-long", monitor_verifications=False)
    with TestClient(app) as browser:
        login(browser)
        snapshot = browser.get("/api/settings").json()
        assert "adoptable" not in snapshot
        assert list(snapshot["tracker_registry"]) == ["c411"]
        assert [i["id"] for i in browser.get("/api/indexers").json()["indexers"]] == ["c411"]
        names = {f["name"]: f for f in browser.get("/api/feeds").json()}
    assert "T4K feed" not in names and "T4K query" not in names
    secrets = ServerSecrets(directory)
    for gone in ("indexer-key-tr4ker", "indexer-passkey-tr4ker", "announce-url-tr4ker"):
        assert secrets.get(gone) == ""
    assert secrets.get("indexer-api-key") == "C411-KEY"  # c411's key stays
    assert not (directory / "tr4ker-companion.json").exists()
    assert [i.id for i in Settings.load(directory / "settings.json").indexers] == ["c411"]
    with sqlite3.connect(directory / "catalogue.sqlite") as db:
        assert (
            db.execute("SELECT COUNT(*) FROM catalogue WHERE tracker='tr4ker'").fetchone()[0] == 0
        )
    with sqlite3.connect(directory / "feeds.sqlite") as db:
        saved = db.execute("SELECT id, payload FROM subscriptions")
        rows = {r[0]: json.loads(r[1]) for r in saved}
        assert "old-feed" not in rows and "old-query" not in rows
        assert "feed_category" not in rows["old-keys"] and rows["old-keys"]["tracker"] == "c411"
        assert (
            db.execute("SELECT COUNT(*) FROM memberships WHERE feed='old-feed'").fetchone()[0] == 0
        )
