"""Verify a Discogs album identity without inferring the pressing of a digital copy."""

from __future__ import annotations

import re
from collections import defaultdict

from torrentlinker.music_tracklists import (
    album_title_keys,
    audio_positions,
    compare_album_tracks,
    filename_album,
    words,
)


def artist_name(name: str) -> str:
    name = re.sub(r" \(\d+\)$", "", name)
    return "The " + name[:-5] if name.endswith(", The") else name


def credits(node) -> set[str]:
    credited = node.findall("artists/artist")
    if not credited:
        return set()
    names = set()
    for use_anv in (True, False):
        parts = []
        for i, artist in enumerate(credited):
            name = artist.findtext("anv") if use_anv else None
            parts.append(artist_name(name or artist.findtext("name") or ""))
            if i + 1 < len(credited):
                parts.append(artist.findtext("join") or ",")
        names.add(" ".join(parts))
    if len(credited) == 1 and credited[0].findtext("id") == "194":
        names.update({"VA", "V.A.", "Various Artists", "Various"})
    return names


def _media(record):
    media = defaultdict(list)
    positions = set()
    for track in record.findall("tracklist/track"):
        pos = (track.findtext("position") or "").strip().upper()
        if track.find("sub_tracks") is not None:
            return []
        if not pos:
            # The XML dump cannot always distinguish a heading from an unnumbered track.
            return []
        if pos in positions:
            return []
        positions.add(pos)
        number = re.fullmatch(r"(?:(?:CD)?(\d{1,2})[-.])?(\d{1,3})", pos)
        side = re.fullmatch(r"([A-H])([1-9]\d?)?", pos)
        if number:
            disc = int(number[1] or "1")
            index = int(number[2])
        elif side:
            disc = (ord(side[1]) - ord("A")) // 2 + 1
            index = len(media[disc]) + 1
        else:
            return []
        if index != len(media[disc]) + 1:
            return []
        media[disc].append(
            {
                "position": index,
                "number": pos,
                "title": track.findtext("title") or "",
                "artists": list(credits(track)),
            }
        )
    return [{"position": disc, "track-count": len(ts), "tracks": ts} for disc, ts in media.items()]


def album_identity(item, release, master_title=""):
    artists = credits(release)
    artist_key = item["music"].get("artistKey") or ""
    if artist_key.startswith("dg:") and artist_key[3:] not in {
        a.text for a in release.findall("artists/artist/id")
    }:
        return False
    if words(item["music"]["artist"]) not in {words(a) for a in artists}:
        return False
    formats = {
        s.text.casefold()
        for s in release.findall("formats/format/descriptions/description")
        if s.text
    }
    group = {"primary-type": "ep" if "ep" in formats else "", "secondary-types": []}
    declared = (item["music"].get("type") or "").casefold()
    known = formats & {"album", "single", "ep"}
    if declared in {"album", "single", "ep"} and known and declared not in known:
        return False
    titles = {
        k
        for t in (release.findtext("title") or "", master_title)
        for k in album_title_keys(words(t), group)
    }
    for name in {item["listing"], item.get("torrent_name") or item["listing"]}:
        if not any(album_title_keys(filename_album(name, a), group) & titles for a in artists):
            return False
    return True


def assess(item, releases, masters):
    """IDs locate candidates; the files and complete release credit decide the result."""
    files = audio_positions(item["files"])
    if len(files) < 3:
        return "insufficient numbered files", None
    groups = set()
    confirmed = {}
    for release in releases:
        rid = int(release.get("id"))
        mid = int(release.findtext("master_id") or 0)
        master = masters.get(mid)
        master_title = master.findtext("title") if master is not None else ""
        if not album_identity(item, release, master_title or ""):
            continue
        identity = ("master", mid) if mid else ("release", rid)
        groups.add(identity)
        if mid and (
            master is None
            or [e.text for e in master.findall("artists/artist/id")]
            != [e.text for e in release.findall("artists/artist/id")]
        ):
            continue
        if compare_album_tracks(item["listing"], files, _media(release), credits(release), []):
            match = confirmed.setdefault(
                identity,
                {
                    "title": master_title or release.findtext("title"),
                    "master_id": mid or None,
                    "track_count": len(files),
                    "reference_release_id": rid,
                    "reference_formats": [],
                    "matching_references": 0,
                    "side_numbered_files": all(isinstance(n, str) for _, n in files),
                    "artist_ids": [int(e.text) for e in release.findall("artists/artist/id")],
                },
            )
            match["matching_references"] += 1
            match["reference_formats"] = sorted(
                set(match["reference_formats"])
                | {e.get("name") for e in release.findall("formats/format") if e.get("name")}
            )
    if not confirmed:
        return (
            "ordered tracks differ or are incomplete"
            if groups
            else "no corroborated artist and album"
        ), None
    if len(confirmed) != 1 or len(groups) != 1:
        return "competing Discogs albums", None
    identity, match = next(iter(confirmed.items()))
    if set(item.get("discogs_master_ids", [])) - {match["master_id"]}:
        return "conflicting Discogs master", None
    expected = set(item.get("discogs_release_ids", []))
    if expected:
        # All supplied release identifiers must resolve to the corroborated master or
        # the same standalone release. Unknown or contradictory identifiers leave it open.
        related = {
            int(r.get("id"))
            for r in releases
            if (
                identity == ("release", int(r.get("id")))
                or match["master_id"]
                and r.findtext("master_id") == str(match["master_id"])
            )
        }
        if expected - related:
            return "conflicting Discogs release", None
    return "verified album", match


def candidate_ids(item, releases, masters, artists):
    from torrentlinker.discogs_catalogue import search_key

    artist = item["music"]["artist"]
    names = {artist}
    if artist.startswith("The "):
        names.add(artist[4:] + ", The")
    if words(artist) in {"va", "v a", "various", "various artists"}:
        names.update({"VA", "V.A.", "Various", "Various Artists"})
    artist_ids = {i for a in names for i in artists.ids("name", a)}
    provided = item["music"].get("artistKey") or ""
    if provided.startswith("dg:") and provided[3:].isdigit():
        artist_ids = {int(provided[3:])}
    direct = set(item.get("discogs_release_ids", []))
    for barcode in item.get("barcodes", []):
        direct.update(releases.ids("barcode", barcode))
    master_ids = set(item.get("discogs_master_ids", []))
    titles = {item["music"].get("title", "")}
    for a in names:
        titles.add(filename_album(item["listing"], a))
    titles.discard("")
    # Look up the complete credited artist's discography as well as exact album titles.
    # This finds alternate punctuation and explicit EP/volume labels across editions.
    projection = {"primary-type": "ep", "secondary-types": ["Soundtrack"]}
    keys = {v for t in titles for v in album_title_keys(words(t), projection)}
    catalog_titles = {search_key(t) for t in titles}
    for catalog, ids in ((masters, master_ids), (releases, direct)):
        for t in catalog_titles - {""}:
            rows = catalog.db.execute("SELECT id,artist FROM record WHERE name=?", (t,))
            for rid, aid in rows:
                if not artist_ids or aid in artist_ids:
                    ids.add(rid)
        for aid in artist_ids - {194}:
            for rid, name in catalog.db.execute(
                "SELECT id,name FROM record WHERE artist=?", (aid,)
            ):
                if album_title_keys(name, projection) & keys:
                    ids.add(rid)
    for rid in direct.copy():
        row = releases.db.execute("SELECT master FROM record WHERE id=?", (rid,)).fetchone()
        if row and row[0]:
            master_ids.add(row[0])
    for mid in master_ids:
        direct.update(releases.ids("master", mid))
    return direct, master_ids


def listing_key(music, listing):
    import json

    from torrentlinker.music_tracklists import evidence_key

    return json.dumps(
        [evidence_key(music, listing), music.get("discogsMasterId"), music.get("discogsReleaseId")]
    )


def match_catalogue(root, source, report, database=None):
    import json
    import sqlite3
    from collections import Counter
    from contextlib import ExitStack, closing

    from torrentlinker.discogs_catalogue import Catalogue

    counts: Counter[str] = Counter()
    seen = set()
    with ExitStack() as stack:
        releases, masters, artists = [
            stack.enter_context(closing(Catalogue(root, k)))
            for k in ("release", "master", "artist")
        ]
        lines = stack.enter_context(source.open(encoding="utf-8"))
        out = stack.enter_context(report.open("x", encoding="utf-8"))
        db = None
        if database is not None:
            from torrentlinker.edition_catalogue import SCHEMA

            db = stack.enter_context(closing(sqlite3.connect(database)))
            stack.enter_context(db)
            db.executescript(SCHEMA)
            db.execute(
                "CREATE TABLE IF NOT EXISTS verified_discogs_album "
                "(tracker TEXT,infohash TEXT,evidence_key TEXT NOT NULL,body TEXT NOT NULL,"
                "PRIMARY KEY(tracker,infohash))"
            )
        for line in lines:
            item = json.loads(line)
            key = (item["tracker"], item["hash"])
            if key in seen:
                raise ValueError(f"Duplicate listing {key}")
            seen.add(key)
            ids, mids = candidate_ids(item, releases, masters, artists)
            candidates = [r for rid in sorted(ids) if (r := releases.get(rid)) is not None]
            master_records = {mid: m for mid in mids if (m := masters.get(mid)) is not None}
            status, match = assess(item, candidates, master_records)
            if match:
                for code in item.get("barcodes", []):
                    barcode_ids = releases.ids("barcode", code)
                    if not barcode_ids:
                        continue
                    compatible = any(
                        (
                            int(r.get("id")) == match["reference_release_id"]
                            or match["master_id"]
                            and r.findtext("master_id") == str(match["master_id"])
                        )
                        for r in candidates
                        if int(r.get("id")) in barcode_ids
                    )
                    if not compatible:
                        status, match = "conflicting barcode and album", None
                        break
            if match:
                key_value = item["music"].get("artistKey") or ""
                if key_value.startswith(("mb:", "dz:")):
                    links = set()
                    pattern = (
                        r"musicbrainz\.org/artist/([a-f0-9-]{36})"
                        if key_value.startswith("mb:")
                        else r"deezer\.com/(?:[a-z]{2}/)?artist/(\d+)"
                    )
                    for artist_id in match["artist_ids"]:
                        node = artists.get(artist_id)
                        if node is not None:
                            for url in node.findall("urls/url"):
                                if link := re.search(pattern, url.text or "", re.I):
                                    links.add(link[1].casefold())
                    if links and key_value[3:].casefold() not in links:
                        status, match = "conflicting artist identifier", None
            if not candidates:
                status = "no candidate found in snapshot"
            result = {k: item[k] for k in ("tracker", "hash", "listing")}
            result.update(
                status=status, discogs_album=match, pressing_id=None, candidates=len(candidates)
            )
            out.write(json.dumps(result, ensure_ascii=False) + "\n")
            if db is not None:
                db.execute("DELETE FROM verified_discogs_album WHERE tracker=? AND infohash=?", key)
                if match:
                    db.execute(
                        "INSERT INTO verified_discogs_album VALUES(?,?,?,?)",
                        (
                            *key,
                            listing_key(item["music"], item["listing"]),
                            json.dumps(match, ensure_ascii=False),
                        ),
                    )
            counts[status] += 1
    return dict(counts)
