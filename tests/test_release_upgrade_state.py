"""A second identical-looking schema or migration receipt can hide a replay."""

import sqlite3

from tests.release_upgrade_state import snapshot


def test_snapshot_detects_recreated_schema_or_reinserted_receipts(tmp_path):
    with sqlite3.connect(tmp_path / "media.sqlite") as db:
        db.execute("CREATE TABLE media_options (key TEXT PRIMARY KEY, body TEXT)")
        db.execute("INSERT INTO media_options VALUES ('migration-test', 'true')")
        db.execute("CREATE TABLE preserved (payload TEXT)")
        db.commit()
        first = snapshot(tmp_path)
        assert snapshot(tmp_path) == first
        db.execute("INSERT OR REPLACE INTO media_options VALUES ('migration-test', 'true')")
        db.execute("DROP TABLE preserved")
        db.execute("CREATE TABLE preserved (payload TEXT)")
        db.commit()
    replayed = snapshot(tmp_path)
    assert first["receipts"] != replayed["receipts"]
    assert (
        first["schemas"]["media.sqlite"]["schema_version"]
        < replayed["schemas"]["media.sqlite"]["schema_version"]
    )
    assert (
        first["schemas"]["media.sqlite"]["ddl_sha256"]
        == replayed["schemas"]["media.sqlite"]["ddl_sha256"]
    )
