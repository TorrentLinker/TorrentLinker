"""Verify an album group against the numbered audio files of one torrent."""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path, PurePosixPath

from torrentlinker.music_matching import artist_id, compatible_form, listing_type, spelling

_AUDIO = {
    ".aac",
    ".ac3",
    ".aif",
    ".aiff",
    ".alac",
    ".ape",
    ".dff",
    ".dsf",
    ".dts",
    ".flac",
    ".m4a",
    ".m4b",
    ".mp2",
    ".mp3",
    ".mpc",
    ".oga",
    ".ogg",
    ".opus",
    ".shn",
    ".tak",
    ".tta",
    ".wav",
    ".wma",
    ".wv",
}
_DISC = re.compile(r"(?:^| - )(?:cd|disc|disk|disque|d)[ ._-]*0*(\d{1,2})(?:\b|_)", re.I)
_SIDE = re.compile(r"^([A-H](?:[1-9]\d?)?)[ ._-]+(?=\S)")
_BRACKET_TRACK = re.compile(r"^\((\d{1,3})\)[ ._-]+(?=\S)")
_PAIR = re.compile(r"^(\d{1,2})[-. ](\d{2})[ ._-]+(?=\S)")
_TRACK = re.compile(r"^(\d{1,3})[ ._-]+(?=\S)")
# These describe mastering/packaging. Live locations, volume numbers and alternate mixes
# remain part of the title; removing them could change the album.
_PACKAGING = re.compile(
    r"\s*[\[(](?:(?:19|20)\d{2} )?(?:remaster(?:ed)?|full dynamic range|"
    r"original recording remastered|bonus tracks?|deluxe|expanded|uk album|us version)"
    r"(?: (?:edition|version))?(?: (?:19|20)\d{2})?[\])]\s*$",
    re.I,
)


def words(value: str) -> str:
    value = value.casefold().replace("’", "'")
    value = re.sub(r"(?<=\w)'(?=\w)", "", value)
    return " ".join(re.findall(r"[^\W_]+|\+", spelling(value), re.UNICODE))


def audio_positions(paths: list[str]) -> dict[tuple[int, int | str], str]:
    """Fail closed on unnumbered audio, duplicate positions or a packed disc image."""
    result: dict[tuple[int, int | str], str] = {}
    for entry in paths:
        path = PurePosixPath(entry)
        suffix = path.suffix.casefold()
        if suffix in {
            ".iso",
            ".rar",
            ".7z",
            ".zip",
            ".mka",
            ".dvd",
            ".vob",
            ".mp4",
            ".mkv",
            ".m2ts",
            ".avi",
            ".mov",
            ".mpg",
            ".mpeg",
        }:
            return {}
        if suffix not in _AUDIO:
            continue
        folder_disc = None
        for parent in path.parents:
            if match := _DISC.search(parent.name):
                folder_disc = int(match[1])
                break
        disc = folder_disc or 1
        stem = path.stem.strip()
        pair = _PAIR.match(stem)
        idx: int | str
        if side := _SIDE.match(stem):
            idx = side[1]
            label = stem[side.end() :]
        elif pair:
            if folder_disc is not None and disc != int(pair[1]):
                return {}
            disc, idx = int(pair[1]), int(pair[2])
            label = stem[pair.end() :]
        elif track := _TRACK.match(stem) or _BRACKET_TRACK.match(stem):
            idx = int(track[1])
            if len(track[1]) == 3 and idx // 100 == disc and folder_disc is not None:
                idx %= 100
            label = stem[track.end() :]
        else:
            return {}
        if not label or (isinstance(idx, int) and idx < 1) or disc < 1 or (disc, idx) in result:
            return {}
        result[disc, idx] = label
    # Scene names also encode disc 2, track 1 as 201 without a disc directory.
    if (
        result
        and all(d == 1 and isinstance(n, int) and n >= 101 for d, n in result)
        and (1, 101) in result
    ):
        result = {
            (n // 100, n % 100): label for (_, n), label in result.items() if isinstance(n, int)
        }
    return result


def filename_album(listing: str, artist: str) -> str:
    # Only use a year at the end of the release name, directly before audio-format tags.
    boundary = re.search(
        r"[ ._-]+((?:19|20)\d{2})[ ._-]+[\[(]?(?=(?:CD(?:[ ._-]*rip)?|FLAC|MP3|WavPack|"
        r"WAV|AIFF|OPUS|OGG|WMA|ALAC|AAC|APE|DSD|WEB|SACD|EP[ ._-]+FLAC)\b)",
        listing,
        re.I,
    )
    if not boundary:
        return ""
    text = listing[: boundary.start()].replace(".", " ").strip()
    text = _PACKAGING.sub("", text)
    credit = words(artist)
    full = words(text)
    if credit and full.startswith(credit + " "):
        return full[len(credit) + 1 :]
    return ""


def album_title_keys(title: str, group: dict) -> set[str]:
    """Normalize explicit volume numbers and type labels corroborated by the group."""
    numerals = {
        "i": 1,
        "ii": 2,
        "iii": 3,
        "iv": 4,
        "v": 5,
        "vi": 6,
        "vii": 7,
        "viii": 8,
        "ix": 9,
        "x": 10,
    }

    def volume(match: re.Match) -> str:
        value = match[1]
        return "volume " + str(int(value) if value.isdigit() else numerals[value])

    title = re.sub(r"\b(?:vol|volume) (0*[0-9]+|viii|vii|iii|ii|iv|ix|vi|i|v|x)\b", volume, title)
    labels = {title}
    if (group.get("primary-type") or "").casefold() == "ep":
        labels.add(title.removesuffix(" ep"))
    if "soundtrack" in {t.casefold() for t in (group.get("secondary-types") or [])}:
        labels.add(title.removesuffix(" original motion picture soundtrack"))
    return labels - {""}


def reference_titles(release: dict, aliases=()) -> set[str]:
    group = release.get("release-group") or {}
    return {
        t
        for v in (release.get("title"), group.get("title"), *aliases)
        if v and (t := words(_PACKAGING.sub("", v)))
    }


def _track_labels(track: dict, artists: set[str], context: str, for_live: bool) -> set[str]:
    raw = track["title"]
    labels = {words(raw)}
    if for_live and (detail := re.search(r"\s*\((live [^()]+)\)$", raw, re.I)):
        if " " + words(detail[1]) + " " in " " + context + " ":
            labels.add(words(raw[: detail.start()]))
    track_credits = track.get("artists") or [c["name"] for c in track.get("artist-credit", [])]
    # A bare "(Live)" adds no new location to a concert already identified
    # by its full name and its release-group type.
    if for_live:
        plain = re.sub(r"\s*\(live\)$", "", raw, flags=re.I)
        labels.update({words(plain), words(plain) + " live"})
    guest = re.search(r"\s*\((?:feat\.?|featuring) ([^()]+)\)$", raw, re.I)
    if guest and words(guest[1]) in {words(c) for c in track_credits}:
        labels.add(words(raw[: guest.start()]))
    # A file may append a featured performer explicitly credited on this track.
    for credit in track_credits:
        if words(credit) not in {words(a) for a in artists}:
            labels.add(words(raw) + " feat " + words(credit))
            labels.add(words(raw) + " featuring " + words(credit))
    return labels | {words(a) + " " + label for a in (*artists, *track_credits) for label in labels}


def verify_tracklist(music: dict, name: str, files: dict, release: dict, aliases=()) -> bool:
    """Require independent artist, upload-title and complete ordered file-list agreement."""
    group = release.get("release-group") or {}
    credits = release.get("artist-credit") or []
    if not group.get("id") or not credits:
        return False
    gid = music.get("musicbrainzReleaseGroupId")
    if gid and gid != group["id"]:
        return False
    artist = "".join(c["name"] + c.get("joinphrase", "") for c in credits)
    group_credit = group.get("artist-credit") or []
    credited_ids = tuple(c.get("artist", {}).get("id") for c in credits)
    group_ids = tuple(c.get("artist", {}).get("id") for c in group_credit)
    identifier = artist_id(music)
    if (
        not all(credited_ids)
        or credited_ids != group_ids
        or identifier
        and identifier not in credited_ids
    ):
        return False
    canonical = "".join(
        c.get("artist", {}).get("name", c["name"]) + c.get("joinphrase", "") for c in credits
    )
    artists = {artist, canonical}
    if credited_ids == ("89ad4ac3-39f7-470e-963a-56509c546377",):
        artists.update({"Various", "Various Artists", "VA", "V.A."})
    projection = {
        "type": group.get("primary-type"),
        "secondary_types": group.get("secondary-types"),
    }
    if not compatible_form(listing_type(music), projection):
        return False
    if words(music.get("artist", "")) not in {words(a) for a in artists}:
        if not identifier or len(credits) != 1:
            return False
        artists.add(music["artist"])
    titles = reference_titles(release, aliases)
    known_titles = {key for t in titles for key in album_title_keys(t, group)}
    if not any(album_title_keys(filename_album(name, a), group) & known_titles for a in artists):
        return False
    return compare_album_tracks(
        name, files, release.get("media") or [], artists, group.get("secondary-types") or []
    )


def compare_album_tracks(
    name: str, files: dict, media: list, artists: set[str], secondary_types: list
) -> bool:
    """Compare every disc and numbered recording after album and artist have been identified."""
    tracks = {}
    alternatives = {}
    context = words(name)
    for_live = "live" in context.split() and "live" in {str(t).lower() for t in secondary_types}

    by_side = all(isinstance(position, str) for _, position in files)
    for medium in media:
        listed = medium.get("tracks") or []
        if not listed or len(listed) != medium.get("track-count"):
            return False
        for track in listed:
            pos = (
                medium.get("position"),
                track.get("number") if by_side else track.get("position"),
            )
            if pos in tracks or not track.get("title"):
                return False
            raw = track["title"]
            tracks[pos] = words(raw)
            alternatives[pos] = _track_labels(track, artists, context, for_live)

    generic = (
        r"(?:(?:track|piste|movement|mouvement|untitled|introduction|intro|outro|interlude|"
        r"allegro|andante|adagio|presto|largo)(?: [0-9ivx]+)?|[0-9ivx]+)"
    )
    distinctive = {label for label in tracks.values() if not re.fullmatch(generic, label)}
    if files.keys() != tracks.keys() or len(distinctive) < 3:
        return False
    for pos, ref in tracks.items():
        file_label = re.sub(r"\s*(?:\[explicit\]|\(album version\))$", "", files[pos], flags=re.I)
        if not ref or (
            words(files[pos]) not in alternatives[pos]
            and words(file_label) not in alternatives[pos]
        ):
            return False
    return True


def evidence_key(music: dict, listing: str) -> str:
    return json.dumps(
        [
            listing,
            *(
                music.get(k)
                for k in (
                    "artist",
                    "title",
                    "artistKey",
                    "type",
                    "year",
                    "musicbrainzReleaseGroupId",
                )
            ),
        ],
        ensure_ascii=False,
    )


def verify_manifest(record: dict) -> tuple[str, dict | None]:
    if record.get("available") is False:
        return "torrent metadata unavailable", None
    indexed = audio_positions(record["files"])
    if len(indexed) < 3:
        return "insufficient numbered audio files", None
    references = record["references"]
    if not references:
        return "no reference tracklist", None
    matches = {}
    for ref in references:
        group = ref.get("release-group") or {}
        gid = group.get("id")
        if not gid or not all(
            verify_tracklist(
                record["music"], name, indexed, ref, record.get("aliases", {}).get(gid, [])
            )
            for name in {record["listing"], record.get("torrent_name") or record["listing"]}
        ):
            continue
        matches[gid] = {
            "id": gid,
            "title": group["title"],
            "artist": "".join(
                c["name"] + c.get("joinphrase", "")
                for c in group.get("artist-credit") or ref["artist-credit"]
            ),
            "url": "https://musicbrainz.org/release-group/" + gid,
            "track_count": len(indexed),
            "matched_by": "verified torrent tracklist",
        }
    if len(matches) != 1:
        return (
            "several matching groups" if matches else "title, credit or tracklist not confirmed"
        ), None
    group = next(iter(matches.values()))
    if record.get("reported_group") and group["id"] != record["reported_group"]:
        return "conflicting group identifier", None
    if set(record.get("competing_groups", [])) - {group["id"]}:
        return "competing album identity", None
    return "matched", group


def verify_manifests(database: Path, source: Path, report: Path) -> dict[str, int]:
    """Import offline evidence for individual hashes. A failed recheck revokes a prior match."""
    from torrentlinker.edition_catalogue import SCHEMA

    counts: dict[str, int] = {}
    seen: set[tuple[str, str]] = set()
    with (
        source.open(encoding="utf-8") as lines,
        report.open("x", encoding="utf-8") as out,
        closing(sqlite3.connect(database)) as db,
        db,
    ):
        db.executescript(SCHEMA)
        db.execute("""CREATE TABLE IF NOT EXISTS verified_music_manifest (
            tracker TEXT, infohash TEXT, evidence_key TEXT NOT NULL, body TEXT NOT NULL,
            PRIMARY KEY(tracker,infohash))""")
        for line in lines:
            record = json.loads(line)
            h = record["hash"].lower()
            if not re.fullmatch(r"[a-f0-9]{40}", h):
                raise ValueError("Invalid torrent hash")
            key = (record["tracker"], h)
            if key in seen:
                raise ValueError(f"Duplicate evidence for {h}")
            seen.add(key)
            status, group = verify_manifest(record)
            db.execute("DELETE FROM verified_music_manifest WHERE tracker=? AND infohash=?", key)
            if group:
                db.execute(
                    "INSERT INTO verified_music_manifest VALUES(?,?,?,?)",
                    (
                        *key,
                        evidence_key(record["music"], record["listing"]),
                        json.dumps(group, ensure_ascii=False),
                    ),
                )
            counts[status] = counts.get(status, 0) + 1
            out.write(
                json.dumps(
                    {
                        "tracker": key[0],
                        "hash": h,
                        "listing": record["listing"],
                        "status": status,
                        "group": group,
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
    return counts
