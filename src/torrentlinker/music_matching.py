"""Match a tracker artist and album to a MusicBrainz release group, across pressings."""

from __future__ import annotations

import json
import re
import sqlite3
import tarfile
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterable
from contextlib import closing
from functools import lru_cache
from pathlib import Path


def name_key(text: object) -> str:
    # Preserve meaningful symbols, including +, &, and standalone punctuation-only titles.
    if not isinstance(text, str):
        return ""
    text = unicodedata.normalize("NFKC", text).casefold().strip()
    return re.sub(r"[\s\-‐‑–—.,:'’“”\"()/]+", " ", text).strip() or text


def music_key(music: dict) -> tuple[str, str]:
    return name_key(music.get("artist") or ""), name_key(music.get("title") or "")


# Only strip an explicit trailing edition note. "Live", "Remixes", volume numbers,
# and subtitles can identify different groups and remain part of the title.
_EDITION_TERM = (
    r"(?:(?:19|20)[0-9]{2} )?(?:re-?master(?:ed)?(?: version| edition)?"
    r"|(?:(?:[0-9]{1,3}(?:th|st|nd|rd) )?anniversary |super )?"
    r"(?:deluxe|expanded)(?: edition| version)?"
    r"|(?:bonus tracks?|[0-9]{1,3}(?:th|st|nd|rd) anniversary|"
    r"special|anniversary|collector['’]s) (?:edition|version)"
    r"|(?:original recording|digitally) remastered|(?:[eé]dition|version) deluxe)"
    r"(?: (?:19|20)[0-9]{2})?"
)
_EDITION_SUFFIX = re.compile(
    r"\s*[\[(]" + _EDITION_TERM + r"(?:\s*[/;,]\s*" + _EDITION_TERM + r")*[\])]\s*$",
    re.IGNORECASE,
)


def base_music_key(music: dict) -> tuple[str, str]:
    title = music.get("title")
    base = _EDITION_SUFFIX.sub("", title) if isinstance(title, str) else ""
    return name_key(music.get("artist")), name_key(base)


@lru_cache(maxsize=16384)
def spelling(text: str) -> str:
    # Fold diacritics on Latin letters only. Preserve other scripts and meaningful symbols.
    chars = []
    latin = False
    for char in unicodedata.normalize("NFD", text):
        if unicodedata.combining(char):
            if not latin:
                chars.append(char)
        else:
            latin = "LATIN" in unicodedata.name(char, "")
            chars.append(char)
    text = "".join(chars).replace("&", " and ").replace("‘", "’").replace("!", " ")
    text = re.sub(r"\s*\+\s*", "+", text)
    return name_key(text) or name_key("".join(chars))


def artist_id(music: dict) -> str:
    value = music.get("artistKey")
    if isinstance(value, str) and re.fullmatch(
        r"mb:[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", value, re.I
    ):
        return value[3:].lower()
    return ""


def filename_credit(music: dict, listing: str) -> str:
    """A complete extra credit immediately before the album in the release filename."""
    if not listing:
        return ""
    artist, title = base_music_key(music)
    artist, title = spelling(artist), spelling(title)
    if not artist or not title:
        return ""
    text = " " + spelling(name_key(listing)) + " "
    prefix, found, _ = text.partition(" " + title + " ")
    prefix = prefix.strip()
    if (
        found
        and prefix != artist
        and len(prefix) <= 250
        and " " + artist + " " in " " + prefix + " "
    ):
        return prefix
    return ""


def stored_music_key(music: dict, listing: str = "") -> tuple[str, str, str]:
    artist, title = music_key(music)
    identifier = artist_id(music)
    if identifier:
        artist += "|" + identifier
    credit = filename_credit(music, listing)
    if credit:
        artist += "|credit:" + credit
    return artist, title, listing_type(music)


_ALBUM_QUALIFIER = re.compile(
    r"(?:\s*[(\[]|\s*:\s*|\s+[-–—]\s+)"
    r"(original (?:motion picture |film )?(?:soundtrack|score)|bande originale du film|live|ep)"
    r"[)\]]?$",
    re.I,
)


def qualified_title(title: str) -> tuple[str, str]:
    match = _ALBUM_QUALIFIER.search(title)
    if match:
        label = match[1].casefold()
        return (
            label if label in ("live", "ep") else "soundtrack",
            spelling(name_key(title[: match.start()])),
        )
    return "", spelling(name_key(title))


def search_keys(music: dict, listing: str = ""):
    artist, title = music_key(music)
    yield "artist and title", (artist, title)
    base = base_music_key(music)[1]
    if base != title and base:
        yield "edition label", (artist, base)
    identifier = artist_id(music)
    # A sole artist ID cannot stand in for a multi-artist credit.
    solo = not re.search(r"(?:[&,;/]|\b(?:feat|featuring|with|and)\b)", artist)
    for value in dict.fromkeys((title, base)):
        if not value:
            continue
        corrected = spelling(value)
        if identifier and solo:
            yield "artist ID and title", ("@id:" + identifier, corrected)
        yield "spelling or full credit", ("@name:" + spelling(artist), corrected)
        if artist in {"va", "v a", "various"} and music.get("type") == "compilation":
            yield "compilation credit", ("@id:89ad4ac3-39f7-470e-963a-56509c546377", corrected)
    credit = filename_credit(music, listing)
    if credit:
        yield "full filename credit", ("@listed:" + credit, spelling(base))
    raw_title = music.get("title")
    form, short = qualified_title(raw_title if isinstance(raw_title, str) else "")
    if not form:
        form = listing_type(music)
    if short and form in ("soundtrack", "live", "ep"):
        yield "qualified title", ("@" + form + ":" + spelling(artist), short)


def candidate_evidence(music: dict, hits: dict, listing: str = "") -> tuple[str, dict]:
    for method, key in search_keys(music, listing):
        if key in hits:
            return method, hits[key]
    return "", {}


def listing_type(music: dict) -> str:
    value = str(music.get("type") or "").casefold()
    if value == "mixtape":
        return "mixtape/street"
    return (
        value
        if value in ("album", "ep", "single", "live", "compilation", "soundtrack", "remix")
        else ""
    )


def compatible_form(form: str, group: dict) -> bool:
    if form in ("album", "ep", "single"):
        return not group["type"] or group["type"].casefold() == form
    secondary = group.get("secondary_types") or []
    return not form or not secondary or form in {t.casefold() for t in secondary}


def _titles(group: dict) -> set[str]:
    return {
        name_key(name)
        for name in [group["title"], *(a.get("name") for a in group.get("aliases", []))]
        if name
    }


def _credits(group: dict) -> set[str]:
    credits = group["artist-credit"]
    result = {name_key("".join(c["artist"]["name"] + c.get("joinphrase", "") for c in credits))}
    result.add(name_key("".join(c["name"] + c.get("joinphrase", "") for c in credits)))
    if len(credits) == 1:
        result.update(
            name_key(alias["name"])
            for alias in credits[0]["artist"].get("aliases", [])
            if alias.get("name") and alias.get("type") == "Artist name"
        )
    return result


def group_candidates(
    wanted: set[tuple[str, str]], lines: Iterable[bytes]
) -> dict[tuple[str, str], dict[str, dict]]:
    """Read the entire snapshot so homonymous groups remain visible regardless of dump order."""
    titles = {title for artist, title in wanted if artist and title}
    hits: dict[tuple[str, str], dict[str, dict]] = defaultdict(dict)
    for line in lines:
        group = json.loads(line)
        names = _titles(group)
        exact = names & titles
        alternatives = {spelling(t) for t in names} & titles
        supported_forms = {f.casefold() for f in (group.get("secondary-types") or [])} & {
            "live",
            "soundtrack",
        }
        if group.get("primary-type") == "EP":
            supported_forms.add("ep")
        short_titles = set()
        if supported_forms:
            for t in (
                group["title"],
                *(a["name"] for a in group.get("aliases", []) if a.get("name")),
            ):
                label, short = qualified_title(t)
                if short in titles and (not label or label in supported_forms):
                    short_titles.add(short)
        if not exact and not alternatives and not short_titles:
            continue
        credits = group["artist-credit"]
        artists = _credits(group)
        keys = {(a, t) for t in exact for a in artists}
        variants = {"@name:" + spelling(a) for a in artists}
        variants.update("@listed:" + spelling(a) for a in artists)
        if len(credits) > 1:
            variants.add("@listed:" + spelling(" ".join(c["name"] for c in credits)))
        if len(credits) == 1 and credits[0]["artist"].get("id"):
            variants.add("@id:" + credits[0]["artist"]["id"])
        elif len(credits) > 1:
            # Separator conventions differ. Retain every credited name, in order.
            variants.add("@name:" + spelling(" & ".join(c["name"] for c in credits)))
        keys.update((a, t) for t in alternatives for a in variants)
        keys.update(
            ("@" + form + ":" + spelling(a), t)
            for a in artists
            for t in short_titles
            for form in supported_forms
        )
        for pair in wanted.intersection(keys):
            hits[pair][group["id"]] = {
                "id": group["id"],
                "title": group["title"],
                "artist": "".join(c["name"] + c.get("joinphrase", "") for c in credits),
                "artist_ids": [c["artist"]["id"] for c in credits if c["artist"].get("id")],
                "first_release_date": group.get("first-release-date"),
                "type": group.get("primary-type"),
                "secondary_types": group.get("secondary-types") or [],
                "url": "https://musicbrainz.org/release-group/" + group["id"],
            }
    return hits


def vinyl_evidence(listing: str) -> str | None:
    if re.search(
        r"(?<!\w)(?:vinyl(?:e)?[ ._-]*rip|rip[ ._-]*vinyl(?:e)?|needle[ ._-]*drop)(?!\w)",
        listing,
        re.I,
    ):
        return "vinyl rip"
    if re.search(r"[(\[]\s*[1-9](?:\s*[x×])?\s*LPs?\s*[)\]]", listing, re.I):
        return "LP count in format label"
    return None


def conflicting_recording(music: dict, group: dict, listing: str) -> bool:
    # A dated studio/reissue filename can contradict a later, specifically named live recording.
    if not listing or not re.search(r"\blive (?:in|at|from)\b", group.get("title", ""), re.I):
        return False
    if re.search(r"\blive\b", name_key(listing)):
        return False
    year = (group.get("first_release_date") or "")[:4]
    years = re.findall(r"(?<!\d)(?:19|20)\d{2}(?!\d)", listing)
    if not year.isdigit() or not years or max(map(int, years)) >= int(year):
        return False
    base = re.split(r"\s*[(\[]live (?:in|at|from)\b", group["title"], flags=re.I)
    if len(base) != 2:
        return False
    lead = " ".join((name_key(music.get("artist")), name_key(base[0])))
    return name_key(listing).startswith(lead + " ")


def catalogue_listings(catalogue: Path) -> list[dict]:
    with closing(sqlite3.connect(catalogue.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        return [
            {"tracker": tracker, "hash": h, "listing": title, "music": json.loads(music)}
            for tracker, h, title, music in db.execute(
                """SELECT tracker,infohash,title,json_extract(metadata,'$.music') FROM catalogue
                WHERE category BETWEEN 3000 AND 3999 AND category != 3030
                AND nullif(trim(json_extract(metadata,'$.music.title')),'') IS NOT NULL"""
            )
        ]


def record_matches(
    path: Path, listings: list[dict], hits: dict, snapshot: str, report: Path
) -> dict:
    from torrentlinker.edition_catalogue import SCHEMA

    counts: Counter[str] = Counter()
    seen = set()
    with closing(sqlite3.connect(path)) as db, db, report.open("x", encoding="utf-8") as output:
        db.executescript(SCHEMA)
        db.execute("""CREATE TABLE IF NOT EXISTS music_group_match (
            artist_key TEXT, title_key TEXT, form TEXT, body TEXT NOT NULL,
            PRIMARY KEY(artist_key,title_key,form)
        )""")
        for listing in listings:
            music = listing["music"]
            form = listing_type(music)
            listing_title = listing.get("listing", "")
            key = stored_music_key(music, listing_title)
            method, candidates = candidate_evidence(music, hits, listing_title)
            identifier = artist_id(music)
            consistent = [
                g
                for g in candidates.values()
                if not identifier or identifier in g.get("artist_ids", [])
            ]
            eligible = [group for group in consistent if compatible_form(form, group)]
            group = eligible[0] if len(eligible) == 1 else None
            if key not in seen:
                previous_key = (*music_key(music), form)
                if previous_key != key:
                    db.execute(
                        "DELETE FROM music_group_match WHERE artist_key=? AND title_key=?"
                        " AND form=? AND json_type(body,'$.artist_ids') IS NULL",
                        previous_key,
                    )
                db.execute(
                    "DELETE FROM music_group_match WHERE artist_key=? AND title_key=? AND form=?",
                    key,
                )
                if group:
                    db.execute(
                        "INSERT INTO music_group_match VALUES(?,?,?,?)",
                        (*key, json.dumps({**group, "snapshot": snapshot}, ensure_ascii=False)),
                    )
                seen.add(key)
            if group:
                state = "matched"
            elif eligible:
                state = "ambiguous"
            elif candidates and not consistent:
                state = "conflicting_artist_id"
            else:
                state = "conflicting_type" if candidates else "unmatched"
            known = music.get("musicbrainzReleaseGroupId")
            if group and known and known.lower() != group["id"]:
                state = "conflicting_id"
            if group and conflicting_recording(music, group, listing_title):
                state = "conflicting_recording"
            counts[state] += 1
            output.write(
                json.dumps(
                    {
                        "tracker": listing["tracker"],
                        "hash": listing["hash"],
                        "artist": music.get("artist"),
                        "album": music["title"],
                        "status": state,
                        "match_method": method or None,
                        "vinyl_evidence": vinyl_evidence(listing_title),
                        "candidate_groups": sorted(candidates),
                        "release_group_id": group["id"] if group and state == "matched" else None,
                        "release_id": music.get("musicbrainzReleaseId"),
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
    return dict(counts)


def match_catalogue(
    database: Path, catalogue: Path, archive: Path, snapshot: str, report: Path
) -> dict:
    if database.resolve() == catalogue.resolve():
        raise ValueError("Choose a separate edition database for the results")
    if report.exists():
        raise ValueError("Choose a new report filename")
    rows = catalogue_listings(catalogue)
    wanted = {key for row in rows for _, key in search_keys(row["music"], row.get("listing", ""))}
    with tarfile.open(archive, "r|xz") as dump:
        for member in dump:
            if member.name == "mbdump/release-group" and member.isfile():
                lines = dump.extractfile(member)
                if lines is not None:
                    hits = group_candidates(wanted, lines)
                    return record_matches(database, rows, hits, snapshot, report)
    raise ValueError("Missing mbdump/release-group in MusicBrainz archive")
