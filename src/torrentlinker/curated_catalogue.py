"""Portable C411 release matches and public editorial facts for the Media Centre."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import lzma
import re
import sqlite3
from pathlib import Path

from torrentlinker.bundled_catalogue import HEADER, MAGIC, NONCE_BYTES, bundled_key, seal
from torrentlinker.catalogue_sync import download_url

ASSET = Path(__file__).parent / "assets" / "media.tlcat"
# Only public catalogue columns travel. Download URLs, local artwork cache keys,
# client inventories, personal ratings and viewing history belong to the instance.
TABLES = {
    "film_release": (
        "tracker infohash name size seeders category published position tkey title year manual"
    ),
    "series_release": (
        "tracker infohash name size seeders category kind position "
        "tkey title year pack seasons season episode manual"
    ),
    "film_title": "tkey tmdb manual checked",
    "series_title": "tkey tmdb manual checked",
    "film_c411": "tkey title original_title year overview genres runtime poster fetched source",
    "series_c411": "tkey title original_title year overview genres poster fetched source",
    "catalogue_credits": "kind tkey source body",
}


def snapshot(path: Path) -> bytes:
    """Take a consistent read-only snapshot, streaming one table row at a time."""

    output = io.BytesIO()
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        db.execute("BEGIN")
        with lzma.open(output, "wb", preset=3) as stream:
            for table, names in TABLES.items():
                fields = names.split()
                predicate = " WHERE tracker='c411'" if table.endswith("_release") else ""
                for row in db.execute(f"SELECT {','.join(fields)} FROM {table}{predicate}"):
                    values = list(row)
                    if "poster" in fields:
                        i = fields.index("poster")
                        if not re.fullmatch(
                            r"https://image\.tmdb\.org/t/p/[\w./-]+", values[i] or ""
                        ):
                            values[i] = ""
                    if table == "catalogue_credits":
                        credits = json.loads(values[-1])
                        values[-1] = json.dumps(
                            {
                                k: credits[k]
                                for k in ("director", "actors", "audience_score")
                                if k in credits
                            }
                        )
                    stream.write((json.dumps([table, values], ensure_ascii=False) + "\n").encode())
    finally:
        db.close()
    return output.getvalue()


def import_media(db: sqlite3.Connection, path: Path = ASSET, key: bytes | None = None) -> None:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if not path.is_file() or not (key := key or bundled_key()):
        return
    with path.open("rb") as stream:
        header = stream.read(HEADER.size)
        nonce = stream.read(NONCE_BYTES)
        marker = hashlib.sha256(header + nonce).hexdigest()
        if db.execute(
            "SELECT 1 FROM media_options WHERE key='bundled-media' AND body=?", (marker,)
        ).fetchone():
            return
        magic, _, _ = HEADER.unpack(header)
        if magic != MAGIC:
            raise ValueError("Invalid media catalogue")
        compressed = AESGCM(key).decrypt(nonce, stream.read(), header)

    with db, lzma.open(io.BytesIO(compressed), "rt", encoding="utf-8") as rows:
        for line in rows:
            table, values = json.loads(line)
            fields = TABLES[table].split()
            if table.endswith("_release"):
                fields.append("download_url")
                values.append(download_url(values[fields.index("infohash")]))
            marks = ",".join("?" for _ in fields)
            db.execute(
                f"INSERT OR IGNORE INTO {table} ({','.join(fields)}) VALUES ({marks})", values
            )
        db.execute("INSERT OR REPLACE INTO media_options VALUES ('bundled-media',?)", (marker,))


def seal_snapshot(encoded: str, dest: Path, key: bytes, created_at: float) -> None:
    dest.write_bytes(seal(base64.b64decode(encoded, validate=True), key, created_at, 0))
