"""Synthetic beta.51 records used to check data retention in the local L1 upgrade."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

import release_media

TITLE = "The Copper Observatory"
MOVIE = Path("Movies") / f"{TITLE} (2021)" / f"{TITLE} (2021).mkv"
LIBRARY_PATH = str(Path("/data") / MOVIE)
ITEM = hashlib.sha256(LIBRARY_PATH.encode()).hexdigest()[:32]
MEMBER = "member-l1"
SERIES = "the-lighthouse-keepers"
DRAFT = "draft-l1"
CLIENT = "default"
CREATED = 1700000000


@contextmanager
def database(directory: Path, name: str, *, writable: bool = False):
    # Both modes refuse to create a database: beta.51 must have initialized these tables.
    mode = "rw" if writable else "ro"
    uri = (directory / name).as_uri() + f"?mode={mode}"
    with closing(sqlite3.connect(uri, uri=True)) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        yield db


def seed(directory: Path, data: Path) -> None:
    """Populate only the test's stopped beta.51 config and its fresh, dedicated data mount."""
    film = data / MOVIE
    film.parent.mkdir(parents=True, exist_ok=False)
    release_media.video(film, seconds=4)
    st = film.stat()
    with database(directory, "accounts.sqlite", writable=True) as db:
        db.execute(
            "INSERT INTO accounts (id,name,login,created) VALUES (?,?,?,?)",
            (MEMBER, "L1 Reader", "l1-reader", CREATED),
        )
        db.executemany(
            "INSERT INTO permissions VALUES (?,?)", [(MEMBER, "films"), (MEMBER, "request")]
        )
        db.execute(
            "INSERT INTO series_follow (account,series,since,known) VALUES (?,?,?,?)",
            (MEMBER, SERIES, CREATED, "[1]"),
        )
    with database(directory, "media.sqlite", writable=True) as db:
        body = {"kind": "video", "title": TITLE, "year": "2021", "duration": 4}
        db.execute(
            "INSERT INTO media_items (id,client,path,folder,size,modified,added,body)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (
                ITEM,
                CLIENT,
                LIBRARY_PATH,
                "/data/Movies",
                st.st_size,
                st.st_mtime_ns,
                CREATED,
                json.dumps(body),
            ),
        )
        db.execute(
            "INSERT INTO media_progress (client,item,position,duration,watched,account,viewer)"
            " VALUES (?,?,?,?,?,?,?)",
            (CLIENT, ITEM, 1.5, 4, 0, MEMBER, ""),
        )
    payload = {
        "path": LIBRARY_PATH,
        "form": {"title": TITLE, "reviewed": False},
        "history": [{"at": CREATED, "revision": 1, "action": "saved"}],
        "files": [{"path": MOVIE.name, "size": st.st_size, "mtime": st.st_mtime_ns}],
        "review": {},
        "extra": {},
    }
    with database(directory, "catalogue.sqlite", writable=True) as db:
        db.execute(
            "INSERT INTO local_draft (id,client_id,revision,status,payload,updated)"
            " VALUES (?,?,?,?,?,?)",
            (DRAFT, CLIENT, 1, "queued", json.dumps(payload), CREATED),
        )


def verify(directory: Path, data: Path) -> dict:
    """Read the same five landmarks on either version, including bytes on the data volume."""
    with database(directory, "accounts.sqlite") as db:
        member = db.execute(
            "SELECT id,name,login,disabled FROM accounts WHERE id=?", (MEMBER,)
        ).fetchone()
        assert member == (MEMBER, "L1 Reader", "l1-reader", 0), member
        permissions = [
            r[0]
            for r in db.execute(
                "SELECT permission FROM permissions WHERE account=? ORDER BY permission", (MEMBER,)
            )
        ]
        assert permissions == ["films", "request"], permissions
        follow = db.execute(
            "SELECT series,known FROM series_follow WHERE account=? AND series=?", (MEMBER, SERIES)
        ).fetchone()
        assert follow and json.loads(follow[1]) == [1], follow
    film = data / MOVIE
    with database(directory, "media.sqlite") as db:
        item = db.execute(
            "SELECT path,folder,size,body FROM media_items WHERE client=? AND id=?", (CLIENT, ITEM)
        ).fetchone()
        assert item and item[:3] == (LIBRARY_PATH, "/data/Movies", film.stat().st_size), item
        assert json.loads(item[3])["title"] == TITLE, item
        progress = db.execute(
            "SELECT account,item,position,duration,watched FROM media_progress"
            " WHERE client=? AND item=? AND account=? AND viewer=''",
            (CLIENT, ITEM, MEMBER),
        ).fetchone()
        assert progress == (MEMBER, ITEM, 1.5, 4, 0), progress
    with database(directory, "catalogue.sqlite") as db:
        draft = db.execute(
            "SELECT revision,status,payload FROM local_draft WHERE id=? AND client_id=?",
            (DRAFT, CLIENT),
        ).fetchone()
        assert draft and draft[:2] == (1, "queued"), draft
        payload = json.loads(draft[2])
        assert payload["path"] == LIBRARY_PATH and payload["form"]["title"] == TITLE, payload
    with film.open("rb") as stream:
        checksum = hashlib.file_digest(stream, "sha256").hexdigest()
    return {
        "member": list(member),
        "permissions": permissions,
        "follow": [MEMBER, SERIES, json.loads(follow[1])],
        "library": {"path": item[0], "size": item[2], "sha256": checksum},
        "media_progress": list(progress),
        "draft": {"revision": draft[0], "status": draft[1], "payload": payload},
    }
