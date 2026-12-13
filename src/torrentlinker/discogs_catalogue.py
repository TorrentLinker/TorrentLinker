"""Search and retrieve the original records from a monthly Discogs XML snapshot."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import html
import json
import re
import sqlite3
import tempfile
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from functools import lru_cache
from pathlib import Path
from xml.etree import ElementTree as ET

KINDS = ("release", "master", "artist", "label")
_ID = re.compile(rb'<(?:master|release) id="(\d+)"|<(?:artist|label)><id>(\d+)</id>')
_MASTER = re.compile(rb"<master_id(?: [^>]*)?>(\d+)</master_id>")
_ARTIST = re.compile(rb"<artists><artist><id>(\d+)</id>")
_NAME = re.compile(rb"<name>([^<]*)</name>")
_TITLE = re.compile(rb"<title>([^<]*)</title>")
_NONWORD = re.compile(r"[\W_]+")


@lru_cache(maxsize=16384)
def search_key(name: str) -> str:
    value = unicodedata.normalize("NFKD", name.casefold().replace("&", " and "))
    value = (
        "".join(c for c in value if not unicodedata.combining(c)) if not value.isascii() else value
    )
    return _NONWORD.sub(" ", value).strip()


def records(stream, kind):
    """Frame the dump's top-level records and preserve exact uncompressed byte offsets."""
    prefix = b"<" + kind.encode()
    opening = prefix + b"s>"
    closing_root = b"</" + kind.encode() + b"s>"
    end = b"</" + kind.encode() + b">"
    marker = b"\n" + prefix + (b' id="' if kind in ("master", "release") else b"><id>")
    header = stream.readline()
    if header.rstrip() != opening:
        raise ValueError(f"Unexpected {kind} dump header")
    offset = len(header)
    tail = b""
    while chunk := stream.read(4 * 1024 * 1024):
        parts = (tail + chunk).split(marker)
        for i, part in enumerate(parts[:-1]):
            raw = part if i == 0 else marker[1:] + part
            if not raw.startswith(prefix) or not raw.endswith(end):
                raise ValueError(f"Unexpected {kind} record at {offset}")
            yield offset, raw
            offset += len(raw) + 1
        tail = (marker[1:] if len(parts) > 1 else b"") + parts[-1]
    tail = tail.rstrip()
    if not tail.endswith(closing_root):
        raise ValueError(f"Incomplete {kind} dump")
    raw = tail[: -len(closing_root)].rstrip()
    if raw:
        if not raw.startswith(prefix) or not raw.endswith(end):
            raise ValueError(f"Incomplete final {kind} record")
        yield offset, raw


def _index_rows(stream, kind):
    with_artists = kind in ("release", "master")
    field = _TITLE if with_artists else _NAME
    for offset, raw in records(stream, kind):
        identifier = _ID.match(raw)
        if not identifier:
            raise ValueError(f"Missing {kind} ID at {offset}")
        name = field.search(raw)
        # In official releases the album title precedes any track or video title.
        # Fall back to the XML tree when a record lacks the normal header.
        if name and (
            not with_artists
            or name.start()
            < min(
                (
                    j
                    for tag in (b"<tracklist>", b"<videos>")
                    if (j := raw.find(tag, 0, name.start())) >= 0
                ),
                default=len(raw),
            )
        ):
            title = name[1].decode()
            if "&" in title:
                title = html.unescape(title)
        else:
            title = ET.fromstring(raw).findtext("title" if with_artists else "name") or ""
        if kind == "artist":
            title = re.sub(r" \(\d+\)$", "", title)
        master = _MASTER.search(raw) if kind == "release" else None
        artist = _ARTIST.search(raw) if with_artists else None
        yield (
            int(identifier[1] or identifier[2]),
            offset,
            len(raw),
            search_key(title),
            int(master[1]) if master else None,
            int(artist[1]) if artist else None,
        )


def source(root: Path, kind: str) -> Path:
    checksum = root / "SHA256SUMS"
    entries = [line.split() for line in checksum.read_text().splitlines() if line.strip()]
    names = [
        name
        for digest, name in entries
        if re.fullmatch(r"[a-fA-F0-9]{64}", digest)
        and re.fullmatch(r"discogs_\d{8}_" + kind + r"s\.xml\.gz", name)
    ]
    if len(names) != 1:
        raise ValueError(f"Expected one official {kind} archive in SHA256SUMS")
    return root / names[0]


def _seek_index(archive: Path, dest: Path):
    from indexed_gzip import IndexedGzipFile

    with IndexedGzipFile(filename=str(archive), spacing=4 * 1024 * 1024) as gz:
        gz.build_full_index()
        gz.export_index(str(dest))


def build(root: Path, kind: str) -> int:
    archive = source(root, kind)
    expected = next(
        line.split()[0].lower()
        for line in (root / "SHA256SUMS").read_text().splitlines()
        if line.split()[-1] == archive.name
    )
    with archive.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != expected:
            raise ValueError(f"Checksum mismatch for {archive.name}")
    final = root / (archive.name + ".index")
    if final.exists():
        info = json.loads((final / "manifest.json").read_text())
        if info["sha256"] != expected:
            raise ValueError("Existing index belongs to a different snapshot")
        return int(info["count"])
    with tempfile.TemporaryDirectory(dir=root, prefix=f".build-{kind}-") as tmp:
        stage = Path(tmp) / "index"
        stage.mkdir()
        with ThreadPoolExecutor(max_workers=1) as pool:
            seek = pool.submit(_seek_index, archive, stage / "seek.gzidx")
            with closing(sqlite3.connect(stage / "records.sqlite")) as db, gzip.open(archive) as gz:
                # The destination becomes visible only after the checksum, indexes and counts pass.
                db.execute("PRAGMA journal_mode=OFF")
                db.execute("PRAGMA synchronous=OFF")
                db.execute(
                    "CREATE TABLE record (id INTEGER PRIMARY KEY, start INTEGER, size INTEGER,"
                    " name TEXT, master INTEGER, artist INTEGER)"
                )
                db.executemany("INSERT INTO record VALUES (?,?,?,?,?,?)", _index_rows(gz, kind))
                db.execute("CREATE INDEX record_name ON record(name)")
                if kind == "release":
                    db.execute(
                        "CREATE INDEX record_master ON record(master) WHERE master IS NOT NULL"
                    )
                if kind in ("master", "release"):
                    db.execute(
                        "CREATE INDEX record_artist ON record(artist) WHERE artist IS NOT NULL"
                    )
                count = db.execute("SELECT COUNT(*) FROM record").fetchone()[0]
                if not count:
                    raise ValueError(f"Empty {kind} dump")
                db.commit()
            seek.result()
        (stage / "manifest.json").write_text(
            json.dumps({"archive": archive.name, "sha256": expected, "count": count})
        )
        stage.rename(final)
    return count


_BARCODE = re.compile(rb'<identifier\b(?=[^>]*\btype="Barcode")[^>]*\bvalue="([^"]*)"')


def barcode_key(value: str) -> int | None:
    digits = value.replace(" ", "").replace("-", "")
    if len(digits) not in (8, 12, 13, 14) or not digits.isascii() or not digits.isdigit():
        return None
    if sum(int(c) * (1 if i % 2 == 0 else 3) for i, c in enumerate(reversed(digits))) % 10:
        return None
    return int(digits) or None


def build_barcodes(root: Path) -> int:
    archive = source(root, "release")
    directory = root / (archive.name + ".index")
    # Store this optional lookup alongside the immutable release index for the same snapshot.
    info = json.loads((directory / "manifest.json").read_text())
    target = directory / "barcodes.sqlite"
    if target.exists():
        with closing(sqlite3.connect(target.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            return db.execute(
                "SELECT entries FROM snapshot WHERE sha256=?", (info["sha256"],)
            ).fetchone()[0]
    with archive.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != info["sha256"]:
            raise ValueError("Discogs release checksum changed")

    def pairs(stream):
        for _, raw in records(stream, "release"):
            if b'type="Barcode"' not in raw:
                continue
            rid = int(_ID.match(raw)[1])
            keys = {barcode_key(v.decode()) for v in _BARCODE.findall(raw)}
            for code in keys - {None}:
                yield code, rid

    with tempfile.TemporaryDirectory(dir=root, prefix=".build-barcodes-") as tmp:
        staged = Path(tmp) / "barcodes.sqlite"
        with closing(sqlite3.connect(staged)) as db, gzip.open(archive) as stream:
            db.execute("PRAGMA journal_mode=OFF")
            db.execute("PRAGMA synchronous=OFF")
            db.execute("CREATE TABLE barcode(code INTEGER,release INTEGER)")
            db.executemany("INSERT INTO barcode VALUES(?,?)", pairs(stream))
            db.execute("CREATE INDEX barcode_lookup ON barcode(code)")
            count = db.execute("SELECT COUNT(*) FROM barcode").fetchone()[0]
            db.execute("CREATE TABLE snapshot(sha256 TEXT,entries INTEGER)")
            db.execute("INSERT INTO snapshot VALUES(?,?)", (info["sha256"], count))
            db.commit()
        staged.replace(target)
    return count


class Catalogue:
    def __init__(self, root: Path, kind: str):
        from indexed_gzip import IndexedGzipFile

        archive = source(root, kind)
        directory = root / (archive.name + ".index")
        self.barcodes = None
        if kind == "release" and (directory / "barcodes.sqlite").exists():
            self.barcodes = sqlite3.connect(
                (directory / "barcodes.sqlite").resolve().as_uri() + "?mode=ro", uri=True
            )
        self.kind = kind
        self.gz = IndexedGzipFile(filename=str(archive), index_file=str(directory / "seek.gzidx"))
        self.db = sqlite3.connect(
            (directory / "records.sqlite").resolve().as_uri() + "?mode=ro", uri=True
        )

    def close(self):
        if self.barcodes is not None:
            self.barcodes.close()
        self.gz.close()
        self.db.close()

    def ids(self, field: str, value: str | int):
        if field == "barcode" and self.kind == "release":
            if self.barcodes is None:
                raise ValueError("Build the Discogs barcode index before searching barcodes")
            return [
                r[0]
                for r in self.barcodes.execute(
                    "SELECT release FROM barcode WHERE code=? ORDER BY release",
                    (barcode_key(str(value)),),
                )
            ]
        if field not in ("name", "artist", "master"):
            raise ValueError("Unknown Discogs search field")
        exact_artist = (
            field == "name" and self.kind == "artist" and re.search(r" \(\d+\)$", str(value))
        )
        query = str(value)
        if field == "name":
            value = search_key(re.sub(r" \(\d+\)$", "", query) if exact_artist else query)
        ids = [
            r[0]
            for r in self.db.execute(f"SELECT id FROM record WHERE {field}=? ORDER BY id", (value,))
        ]
        if exact_artist:
            return [
                identifier
                for identifier in ids
                if (entry := self.get(identifier)) is not None
                and (entry.findtext("name") or "").casefold() == query.casefold()
            ]
        return ids

    def get(self, identifier: int):
        row = self.db.execute("SELECT start,size FROM record WHERE id=?", (identifier,)).fetchone()
        if not row:
            return None
        start, size = row
        self.gz.seek(start)
        entry = ET.fromstring(self.gz.read(size))
        if int(entry.get("id") or entry.findtext("id") or 0) != identifier:
            raise ValueError(f"Discogs index mismatch at {identifier}")
        return entry


def main(argv=None):
    cmd = argparse.ArgumentParser(description=__doc__)
    cmd.add_argument("--snapshot", type=Path, required=True)
    actions = cmd.add_subparsers(dest="action", required=True)
    actions.add_parser("index-barcodes")
    b = actions.add_parser("build")
    b.add_argument("kind", nargs="?", choices=KINDS)
    match = actions.add_parser("match")
    match.add_argument("listings", type=Path)
    match.add_argument("--database", type=Path)
    match.add_argument("--report", required=True, type=Path)
    for action in ("lookup", "search"):
        q = actions.add_parser(action)
        q.add_argument("kind", choices=KINDS)
        q.add_argument("query")
    args = cmd.parse_args(argv)
    if args.action == "index-barcodes":
        print("barcodes", build_barcodes(args.snapshot), flush=True)
    elif args.action == "match":
        from torrentlinker.discogs_matching import match_catalogue

        print(json.dumps(match_catalogue(args.snapshot, args.listings, args.report, args.database)))
    elif args.action == "build":
        kinds = (args.kind,) if args.kind else KINDS
        for kind in kinds:
            print(kind, build(args.snapshot, kind), flush=True)
        if "release" in kinds:
            print("barcodes", build_barcodes(args.snapshot), flush=True)
    else:
        with closing(Catalogue(args.snapshot, args.kind)) as catalog:
            if args.action == "search":
                print(json.dumps(catalog.ids("name", args.query)))
            else:
                record = catalog.get(int(args.query))
                if record is None:
                    return 1
                print(ET.tostring(record, encoding="unicode"))
    return 0
