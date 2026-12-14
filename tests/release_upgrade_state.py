"""Read the migration receipts and schema of a stopped upgrade fixture."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any


def media_receipts(config: Path) -> dict[str, list[Any]]:
    uri = (config / "media.sqlite").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        return {
            key: [row_id, body]
            for row_id, key, body in db.execute(
                "SELECT rowid, key, body FROM media_options"
                " WHERE key GLOB 'migration-*' ORDER BY key"
            )
        }


def snapshot(config: Path) -> dict[str, Any]:
    schemas = {}
    for path in sorted(config.rglob("*")):
        if path.suffix not in {".sqlite", ".sqlite3", ".db"} or not path.is_file():
            continue
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            integrity = db.execute("PRAGMA integrity_check").fetchall()
            assert integrity == [("ok",)], (path.name, integrity)
            ddl = db.execute(
                "SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name"
            ).fetchall()
            schemas[str(path.relative_to(config))] = {
                "schema_version": db.execute("PRAGMA schema_version").fetchone()[0],
                "user_version": db.execute("PRAGMA user_version").fetchone()[0],
                "ddl_sha256": hashlib.sha256(json.dumps(ddl).encode()).hexdigest(),
            }
    return {"schemas": schemas, "receipts": media_receipts(config)}
