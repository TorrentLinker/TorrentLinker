"""Compare the files of an album with the tracklist of an edition (#46).

Pure functions: no file, no network. An edition is what `musicbrainz` and `discogs` return, a
dict with its tracks. The rules come from a real library: rips named after the vinyl side
("a1_-_title"), untitled records, albums split into one folder per disc, reissues with bonus
tracks, and the same album listed once per pressing.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from rapidfuzz.fuzz import ratio

NEAR = 72  # two spellings of one title
CLOSE = 85  # near enough to accept without asking
_LEAD = re.compile(r"^\s*(?:\d{1,2}|[a-h]\d{0,2})\s*[-._ ]+\s*", re.IGNORECASE)
_BRACKETS = re.compile(r"[(\[].*?[)\]]")
_GUEST = re.compile(r"\s+(?:feat|ft|featuring)\b.*", re.IGNORECASE)
_GENERIC = re.compile(
    r"(?:piste|track|titre|untitled|sans titre|audiotrack|unknown)?(?: ?\d{1,2})?"
)
_DISC = re.compile(r"[\s_\-–(\[]*\b(?:cd|dis[ck]|disque)[\s._-]*(\d{1,2})\s*[)\]]?\s*$", re.I)
_VARIOUS = {"", "various", "various artists", "va", "v a", "artistes divers", "divers", "unknown"}
_VARIOUS |= {"artiste inconnu", "unknown artist", "multi interpretes"}


@dataclass(frozen=True)
class Track:
    """One file of the library."""

    item: str
    title: str
    number: int = 0
    disc: int = 1
    seconds: int = 0
    blank: bool = False  # the title only counts: "Live - 01", "Live - 02"

    @property
    def untitled(self) -> bool:
        return self.blank or generic(self.title)


@lru_cache(maxsize=65536)
def words(text: str) -> str:
    """The words of a name: case, accents and punctuation do not count, in any script."""
    plain = "".join(
        c for c in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(c)
    )
    return " ".join(re.findall(r"[^\W_]+", plain.replace("'", "").replace("’", "")))


@lru_cache(maxsize=65536)
def title_key(title: str) -> str:
    """A track title without the number or vinyl side a file name puts before it."""
    return words(_LEAD.sub("", title, count=1)) or words(title)


def _keys(title: str) -> tuple[str, ...]:
    """The title, and what follows "Artist - " when it holds one."""
    last = re.split(r"\s[-–]\s", title)[-1]
    return tuple(dict.fromkeys((title_key(title), title_key(last))))


def generic(title: str) -> bool:
    """A title that names nothing: "", "Track 03", "Untitled"."""
    return _GENERIC.fullmatch(title_key(title or "")) is not None


def counted(titles: list[str]) -> list[int]:
    """The numbers of titles that differ by a final number only, [] when they are real names."""
    found = [re.fullmatch(r"(.*?)[\s_-]*(\d{1,2})", t.strip()) for t in titles]
    if len(titles) < 3 or not all(found):
        return []
    names = {words(m[1]) for m in found if m}
    numbers = [int(m[2]) for m in found if m]
    return numbers if len(names) == 1 and len(set(numbers)) == len(numbers) else []


def disc_of(name: str) -> tuple[str, int]:
    """An album or folder name without its disc mark, and that disc (0 without one)."""
    found = _DISC.search(name)
    if not found or not name[: found.start()].strip():
        return name.strip(), 0
    return name[: found.start()].strip(), int(found[1])


def various(artist: str) -> bool:
    return words(artist) in _VARIOUS


def same_artist(mine: str, theirs: str) -> bool:
    a, b = words(re.sub(r"\s*\(\d+\)", "", mine)), words(re.sub(r"\s*\(\d+\)", "", theirs))
    if not a or not b:
        return False
    shorter, longer = sorted((a, b), key=len)
    return ratio(a, b) >= 80 or f" {shorter} " in f" {longer} "


def _number(value: Any) -> str:
    return str(value or "").strip().lstrip("0").casefold()


def compare(mine: Iterable[Track], theirs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One row for each track of the edition, then one for each file it does not have.

    A row is `same`, `near` (another spelling), `number` (untitled on one side, so only the
    position agrees), `missing` or `extra`. Sure matches are taken first, so a title never
    loses its file to a remix that merely resembles it.
    """
    left = list(mine)
    pairs: dict[int, tuple[str, Track]] = {}

    def bare(title: str) -> str:
        return title_key(_GUEST.sub("", _BRACKETS.sub(" ", title)))

    def agrees(step: str, file: Track, track: dict[str, Any]) -> bool:
        title = track["title"]
        if step == "number":
            placed = _number(file.number) == _number(track["number"]) and file.number > 0
            return placed and (file.untitled or generic(title))
        if generic(file.title) or generic(title) or (file.blank and step != "same"):
            return False
        ours, wanted = _keys(file.title), _keys(title)
        if step == "same":
            return any(a == b for a in ours for b in wanted)
        if step == "bare":
            return bool(bare(title)) and bare(file.title) == bare(title)
        limit = CLOSE if step == "close" else NEAR
        return any(ratio(a, b) >= limit for a in ours for b in wanted)

    for step in ("same", "close", "bare", "near", "number"):
        for index, track in enumerate(theirs):
            if index in pairs:
                continue
            found = [f for f in left if agrees(step, f, track)]
            if not found:
                continue
            # The same title twice (an intro on each disc): the one at this position.
            at = (track["disc"], _number(track["number"]))
            found.sort(key=lambda f: (f.disc != at[0], _number(f.number) != at[1]))
            state = {"close": "same", "bare": "near"}.get(step, step)
            pairs[index] = (state, found[0])
            left.remove(found[0])
    rows = []
    for index, track in enumerate(theirs):
        state, file = pairs.get(index, ("missing", None))
        rows.append({
            "state": state, "disc": track["disc"], "number": track["number"],
            "title": track["title"], "seconds": track["seconds"],
            "mine": file.title if file else None, "mine_seconds": file.seconds if file else 0,
            "item": file.item if file else None,
        })  # fmt: skip
    rows += [{
        "state": "extra", "disc": f.disc, "number": str(f.number or ""), "title": None,
        "seconds": 0, "mine": f.title, "mine_seconds": f.seconds, "item": f.item,
    } for f in left]  # fmt: skip
    return rows


def counts(rows: list[dict[str, Any]]) -> dict[str, int]:
    missing = sum(r["state"] == "missing" for r in rows)
    extra = sum(r["state"] == "extra" for r in rows)
    total = len(rows) - extra
    return {"total": total, "matched": total - missing, "missing": missing, "extra": extra}


def _signature(edition: dict[str, Any]) -> tuple[str, ...]:
    titles = tuple(title_key(t["title"]) for t in edition["tracks"])
    # Untitled tracks prove nothing: such an edition is like itself only.
    if any(generic(t["title"]) for t in edition["tracks"]):
        return (*titles, str(edition["id"]))
    return titles


def _alike(a: tuple[str, ...], b: tuple[str, ...]) -> bool:
    return len(a) == len(b) and all(
        x == y or ratio(x, y) >= NEAR for x, y in zip(a, b, strict=True)
    )


def candidates(
    mine: list[Track], editions: Iterable[dict[str, Any]], text: str = "", images: str = ""
) -> list[dict[str, Any]]:
    """The editions compared with the files, best first, one line for each tracklist: the
    pressings of an album differ by their label and country, not by what is on them.

    `text` is the album's folder name and tags, `images` its image names: a catalogue number
    in the first, or a Discogs number in the second, designates the record."""
    grouped: list[tuple[tuple[str, ...], list[dict[str, Any]]]] = []
    for edition in editions:
        if not edition["tracks"]:
            continue
        signature = _signature(edition)
        home = next((g for s, g in grouped if _alike(s, signature)), None)
        if home is None:
            grouped.append((signature, [edition]))
        elif all(edition["id"] != e["id"] for e in home):
            home.append(edition)
    found = []
    written = f" {words(text)} "
    for _, pool in grouped:

        def named(e: dict[str, Any]) -> bool:
            number = words(e["catno"])
            return (
                len(number) >= 4
                and any(c.isdigit() for c in number)
                and (
                    f" {number} " in written or number.replace(" ", "") in written.replace(" ", "")
                )
            )

        def pictured(e: dict[str, Any]) -> bool:
            return e["source"] == "Discogs" and str(e["id"]) in images.split()

        pool.sort(key=lambda e: (not pictured(e), not named(e), e["year"] or "9999"))
        best = pool[0]
        rows = compare(mine, best["tracks"])
        found.append({
            **best, **counts(rows), "rows": rows, "pressings": len(pool),
            "sources": sorted({e["source"] for e in pool}),
            "in_folder": named(best), "in_image": pictured(best),
        })  # fmt: skip
    found.sort(key=lambda c: (
        not c["in_image"], not c["in_folder"], c["missing"] + c["extra"], -c["matched"],
        c["year"] or "9999"))  # fmt: skip
    return found


def verdict(
    mine: list[Track], artist: str, album: str, found: list[dict[str, Any]]
) -> tuple[str, str]:
    """("found", ""), ("unsure", why) or ("unknown", "") for the first candidate.

    An album is accepted only when every file is on it under its own title; anything less
    waits for the owner."""
    if not found:
        return "unknown", ""
    best = found[0]
    untitled = sum(t.untitled for t in mine) * 2 > len(mine)
    if best["in_image"] and not best["extra"] and not best["missing"]:
        return "found", ""  # the picture was saved from this very record
    # Its number, or its artist and title, say it is this record, whatever the tracks do.
    named = same_artist(artist, best["artist"]) and any(
        ratio(words(album), words(c["title"])) >= CLOSE for c in found[:3]
    )
    designated = named or best["in_image"] or best["in_folder"]
    if untitled:
        if designated or best["matched"] == len(mine) == best["total"]:
            return "unsure", "untitled"
        return "unknown", ""
    titled = sum(r["state"] in ("same", "near") for r in best["rows"])
    if titled * 2 < len(mine):
        return ("unsure", "numbers") if designated else ("unknown", "")
    if best["extra"] or any(r["state"] == "number" for r in best["rows"]):
        return "unsure", "numbers"
    if best["matched"] * 2 < best["total"]:
        return "unsure", "numbers"  # ten files of a thirty-track box: probably another album
    if best["missing"] and best["source"] == "Discogs" and _unbroken(mine):
        return "unsure", "numbers"  # perhaps the edition without the bonus tracks
    if any(r["state"] == "near" for r in best["rows"]) and not _spelled_alike(best["rows"]):
        return "unsure", "titles"
    if not words(album):
        return "unsure", "name"
    if not same_artist(artist, best["artist"]) and not (
        various(artist) and various(best["artist"])
    ):
        # Six titles in agreement are the album, whoever it is credited to.
        if best["matched"] < 6 or best["missing"]:
            return "unsure", "artist"
    return "found", ""


def _spelled_alike(rows: list[dict[str, Any]]) -> bool:
    """Most titles agree exactly: one odd spelling does not call for a question."""
    near = sum(r["state"] == "near" for r in rows)
    return near * 4 <= sum(r["state"] in ("same", "near") for r in rows)


def _unbroken(mine: list[Track]) -> bool:
    """The files are numbered 1 to n: nothing in the folder says a track is missing. Discogs
    shows a few pressings only, where MusicBrainz lists every edition of an album."""
    return sorted(t.number for t in mine) == list(range(1, len(mine) + 1))
