"""Offline book editions and music releases from Open Library and MusicBrainz."""

from __future__ import annotations

import argparse
import gzip
import json
import lzma
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import UUID

from torrentlinker.discogs_matching import listing_key as discogs_listing_key
from torrentlinker.music_matching import (
    conflicting_recording,
    listing_type,
    match_catalogue,
    music_key,
    stored_music_key,
)
from torrentlinker.music_tracklists import evidence_key, verify_manifests

FILENAME = "editions.sqlite"
LABELLED_ISBN = re.compile(
    r"\bISBN(?:-1[03])?[\s.:_-]+([0-9](?:[- ]?[0-9X]){9,12})(?![- ]?[0-9X])", re.I
)
SCHEMA = """
CREATE TABLE IF NOT EXISTS edition (
    provider TEXT, id TEXT, title_key TEXT NOT NULL, body TEXT NOT NULL,
    PRIMARY KEY(provider, id)
);
CREATE INDEX IF NOT EXISTS edition_title ON edition(provider,title_key COLLATE NOCASE,id);
CREATE TABLE IF NOT EXISTS book_author (id TEXT PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS book_work (id TEXT PRIMARY KEY, authors TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS edition_isbn (
    isbn TEXT, id TEXT, PRIMARY KEY(isbn, id)
);
CREATE INDEX IF NOT EXISTS edition_isbn_id ON edition_isbn(id);
"""


def isbn13(value: str) -> str:
    """Canonical edition identifier, including the ISBN-10 check digit."""
    code = re.sub(r"[\s-]", "", value).upper()
    if re.fullmatch(r"[0-9]{9}[0-9X]", code):
        if sum((10 - i) * int(c if c != "X" else 10) for i, c in enumerate(code)) % 11:
            return ""
        prefix = "978" + code[:9]
    elif re.fullmatch(r"97[89][0-9]{10}", code) and not code.startswith("9790"):
        prefix = code[:-1]
    else:
        return ""
    digit = str(-sum(int(c) * (1 if i % 2 == 0 else 3) for i, c in enumerate(prefix)) % 10)
    return prefix + digit if len(code) == 10 or code[-1] == digit else ""


def _strings(value: object) -> list[str]:
    return [s for s in value if isinstance(s, str) and s.strip()] if isinstance(value, list) else []


def _openlibrary(data: dict) -> dict:
    match = re.fullmatch(r"/books/(OL[0-9]+M)", data["key"])
    if not match:
        raise ValueError("Expected an Open Library edition key")
    key = match[1]
    codes = _strings(data.get("isbn_10")) + _strings(data.get("isbn_13"))
    cover = next((i for i in data.get("covers", []) if type(i) is int and i > 0), None)
    return {
        "provider": "openlibrary",
        "id": key,
        "url": f"https://openlibrary.org/books/{key}",
        "cover_url": f"https://covers.openlibrary.org/b/id/{cover}-M.jpg" if cover else None,
        "title": data["title"],
        "works": [
            w["key"]
            for w in data.get("works", [])
            if isinstance(w, dict) and isinstance(w.get("key"), str)
        ],
        "authors": [
            a["key"]
            for a in data.get("authors", [])
            if isinstance(a, dict) and isinstance(a.get("key"), str)
        ],
        "publishers": _strings(data.get("publishers")),
        "date": data.get("publish_date"),
        "pages": data.get("number_of_pages"),
        "languages": [
            v["key"].removeprefix("/languages/")
            for v in data.get("languages", [])
            if isinstance(v, dict) and isinstance(v.get("key"), str)
        ],
        "isbns": sorted({isbn for code in codes if (isbn := isbn13(code))}),
    }


def _musicbrainz(data: dict) -> dict:
    if not isinstance(data.get("media"), list):
        raise ValueError("Expected a MusicBrainz release with a media list")
    key = str(UUID(data["id"]))
    return {
        "provider": "musicbrainz",
        "id": key,
        "url": f"https://musicbrainz.org/release/{key}",
        "cover_url": (
            f"https://coverartarchive.org/release/{key}/front-250"
            if (data.get("cover-art-archive") or {}).get("front") is True
            else None
        ),
        "title": data["title"],
        "artist_credit": "".join(
            a.get("name", "") + a.get("joinphrase", "")
            for a in data.get("artist-credit", [])
            if isinstance(a, dict)
        ),
        "release_group": (data.get("release-group") or {}).get("id"),
        "date": data.get("date"),
        "country": data.get("country"),
        "barcode": data.get("barcode"),
        "media": [
            {
                "position": m.get("position"),
                "format": m.get("format"),
                "tracks": m.get("track-count"),
                "tracklist": [
                    {
                        "number": t.get("number"),
                        "title": t.get("title"),
                        "recording_id": (t.get("recording") or {}).get("id"),
                    }
                    for t in m.get("tracks", [])
                    if isinstance(t, dict)
                ],
            }
            for m in data.get("media", [])
        ],
    }


def import_editions(path: Path, provider: str, source: Path) -> int:
    """Import one source transactionally. A later excerpt can update the same edition."""
    if provider not in ("openlibrary", "musicbrainz"):
        raise ValueError("Unknown metadata provider")
    if source.suffix == ".gz":
        stream = gzip.open(source, "rt", encoding="utf-8")
    elif source.suffix == ".xz":
        stream = lzma.open(source, "rt", encoding="utf-8")
    else:
        stream = source.open(encoding="utf-8")
    with stream as lines, closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript(SCHEMA)
        count = 0
        with db:
            for number, line in enumerate(lines, 1):
                try:
                    if provider == "openlibrary":
                        kind, key, _, _, raw = line.rstrip("\n").split("\t", 4)
                        if kind not in ("/type/edition", "/type/author", "/type/work"):
                            continue
                        data = json.loads(raw)
                        if key != data["key"]:
                            raise ValueError("Provider key differs from dump row")
                        if kind == "/type/work":
                            if not re.fullmatch(r"/works/OL[0-9]+W", key):
                                raise ValueError("Invalid Open Library work")
                            authors = [
                                a["author"]["key"]
                                for a in data.get("authors", [])
                                if isinstance(a, dict)
                                and isinstance(a.get("author"), dict)
                                and isinstance(a["author"].get("key"), str)
                            ]
                            db.execute(
                                "INSERT OR REPLACE INTO book_work VALUES(?,?)",
                                (key, json.dumps(authors)),
                            )
                            count += 1
                            continue
                        if kind == "/type/author":
                            if (
                                not re.fullmatch(r"/authors/OL[0-9]+A", key)
                                or not data["name"].strip()
                            ):
                                raise ValueError("Invalid Open Library author")
                            db.execute(
                                "INSERT OR REPLACE INTO book_author VALUES(?,?)",
                                (key, data["name"]),
                            )
                            count += 1
                            continue
                        edition = _openlibrary(data)
                    else:
                        edition = _musicbrainz(json.loads(line))
                    title = edition["title"].strip()
                    if not title:
                        raise ValueError("Missing edition title")
                except (KeyError, ValueError, TypeError, AttributeError) as error:
                    raise ValueError(f"{provider} record {number}: {error}") from error
                identifier = edition["id"]
                db.execute(
                    "INSERT OR REPLACE INTO edition VALUES(?,?,?,?)",
                    (
                        provider,
                        identifier,
                        title.casefold(),
                        json.dumps(edition, ensure_ascii=False),
                    ),
                )
                if provider == "openlibrary":
                    db.execute("DELETE FROM edition_isbn WHERE id=?", (identifier,))
                    db.executemany(
                        "INSERT INTO edition_isbn VALUES(?,?)",
                        [(isbn, identifier) for isbn in edition["isbns"]],
                    )
                count += 1
        return count


def _read(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def _record(db: sqlite3.Connection, body: str) -> dict:
    record = json.loads(body)
    if record["provider"] == "openlibrary":
        if not record["authors"]:
            work_authors = []
            for work in record["works"]:
                row = db.execute("SELECT authors FROM book_work WHERE id=?", (work,)).fetchone()
                if row:
                    work_authors.extend(json.loads(row[0]))
            if work_authors:
                record["work_authors"] = list(dict.fromkeys(work_authors))
        record["author_names"] = {}
        for key in record["authors"] or record.get("work_authors", []):
            row = db.execute("SELECT name FROM book_author WHERE id=?", (key,)).fetchone()
            if row:
                record["author_names"][key] = row[0]
    return record


def _identifiers(db: sqlite3.Connection, provider: str, identifier: str) -> list[dict]:
    isbn = isbn13(identifier) if provider == "openlibrary" else ""
    if isbn:
        rows = db.execute(
            "SELECT e.body FROM edition_isbn i JOIN edition e ON i.id=e.id"
            " WHERE i.isbn=? AND e.provider=? ORDER BY e.id",
            (isbn, provider),
        )
    else:
        rows = db.execute(
            "SELECT body FROM edition WHERE provider=? AND id=?",
            (
                provider,
                identifier.strip().lower()
                if provider == "musicbrainz"
                else identifier.strip().upper(),
            ),
        )
    return [_record(db, row[0]) for row in rows]


def enrich_rows(path: Path, rows: list[dict], *, tracker: str = "c411") -> None:
    if not path.is_file() or not rows:
        return
    with closing(_read(path)) as db:
        has_groups = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='music_group_match'"
        ).fetchone()
        has_discogs = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='verified_discogs_album'"
        ).fetchone()
        has_manifests = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='verified_music_manifest'"
        ).fetchone()
        for row in rows:
            facts = row.get("metadata", {})
            category = row.get("category") or 0
            if category == 3030 or 7000 <= category < 8000:
                book = facts.get("book") or {}
                if not isinstance(book, dict):
                    continue
                values = [book.get(k) for k in ("isbn", "isbn10", "isbn13")]
                # Older listings may only have a labelled ISBN in their title.
                # If it contradicts a structured ISBN, leave the match unresolved.
                values.extend(LABELLED_ISBN.findall(row["title"]))
                codes = {
                    isbn13(v)
                    for value in values
                    for v in (value if isinstance(value, list) else [value])
                    if isinstance(v, str)
                } - {""}
                if len(codes) != 1:
                    continue
                found = _identifiers(db, "openlibrary", codes.pop())
            elif 3000 <= category < 4000:
                music = facts.get("music")
                if has_discogs and isinstance(music, dict) and row.get("hash"):
                    evidence = db.execute(
                        "SELECT body FROM verified_discogs_album WHERE tracker=? "
                        "AND infohash=? AND evidence_key=?",
                        (
                            row.get("tracker", tracker),
                            row["hash"].lower(),
                            discogs_listing_key(music, row["title"]),
                        ),
                    ).fetchone()
                    if evidence:
                        facts = {**facts, "discogs_album": json.loads(evidence[0])}
                        row["metadata"] = facts
                key = music.get("musicbrainzReleaseId") if isinstance(music, dict) else None
                if not isinstance(key, str) or not key:
                    if has_manifests and isinstance(music, dict) and row.get("hash"):
                        proof = db.execute(
                            "SELECT body FROM verified_music_manifest WHERE tracker=?"
                            " AND infohash=? AND evidence_key=?",
                            (
                                row.get("tracker", tracker),
                                row["hash"].lower(),
                                evidence_key(music, row["title"]),
                            ),
                        ).fetchone()
                        if proof:
                            row["metadata"] = {
                                **facts,
                                "musicbrainz_release_group": json.loads(proof[0]),
                            }
                            continue
                    if has_groups and isinstance(music, dict):
                        group_row = db.execute(
                            "SELECT body FROM music_group_match"
                            " WHERE artist_key=? AND title_key=? AND form=?",
                            stored_music_key(music, row.get("title", "")),
                        ).fetchone()
                        # Sidecars made before artist-ID matching used a name-only key.
                        if (
                            not group_row
                            and stored_music_key(music, row.get("title", ""))[0]
                            != music_key(music)[0]
                        ):
                            group_row = db.execute(
                                "SELECT body FROM music_group_match WHERE artist_key=?"
                                " AND title_key=? AND form=?"
                                " AND json_type(body,'$.artist_ids') IS NULL",
                                (*music_key(music), listing_type(music)),
                            ).fetchone()
                        if group_row:
                            group = json.loads(group_row[0])
                            known = music.get("musicbrainzReleaseGroupId")
                            if (
                                not known or known.lower() == group["id"]
                            ) and not conflicting_recording(music, group, row.get("title", "")):
                                row["metadata"] = {**facts, "musicbrainz_release_group": group}
                    continue
                found = _identifiers(db, "musicbrainz", key)
            else:
                continue
            if len(found) == 1:
                row["metadata"] = {**facts, "edition": found[0]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    actions = parser.add_subparsers(dest="action", required=True)
    match = actions.add_parser("match-music")
    match.add_argument("catalogue", type=Path)
    match.add_argument("archive", type=Path)
    match.add_argument("--snapshot", required=True)
    match.add_argument("--report", type=Path, required=True)
    verify = actions.add_parser("verify-music-tracks")
    verify.add_argument("evidence", type=Path)
    verify.add_argument("--report", required=True, type=Path)
    for action in ("import", "lookup", "search"):
        cmd = actions.add_parser(action)
        cmd.add_argument("provider", choices=("openlibrary", "musicbrainz"))
        if action == "import":
            cmd.add_argument("file", type=Path)
        else:
            cmd.add_argument("query")
    args = parser.parse_args(argv)
    try:
        if args.action == "verify-music-tracks":
            print(json.dumps(verify_manifests(args.database, args.evidence, args.report)))
        elif args.action == "match-music":
            counts = match_catalogue(
                args.database, args.catalogue, args.archive, args.snapshot, args.report
            )
            print(json.dumps(counts))
        elif args.action == "import":
            print(f"{import_editions(args.database, args.provider, args.file)} records imported")
        else:
            with closing(_read(args.database)) as db:
                if args.action == "lookup":
                    results = _identifiers(db, args.provider, args.query)
                else:
                    query = args.query.strip().casefold()
                    if not query:
                        raise ValueError("Enter a title prefix")
                    prefix = (
                        query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
                    )
                    results = [
                        _record(db, r[0])
                        for r in db.execute(
                            "SELECT body FROM edition WHERE provider=?"
                            " AND title_key LIKE ? ESCAPE '\\'"
                            " ORDER BY title_key COLLATE NOCASE,id LIMIT 50",
                            (args.provider, prefix),
                        )
                    ]
                print(json.dumps(results, ensure_ascii=False, indent=2))
    except (ValueError, OSError, sqlite3.Error) as error:
        parser.exit(1, f"{error}\n")
    return 0
