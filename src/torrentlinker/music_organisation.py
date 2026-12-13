"""Organisation of music (#266): `Artist/Album (Year)/01 - Title.flac` from a file's tags.

The tags say the artist, the album, its year, the disc, the track number and the title. A
multi-disc album (a disc tag "2/2", or tracks on several discs) gets a disc level, "Disc 1",
unless the template names the disc itself. Albums stay editions as in Médias: an album is the
files of one folder with one artist and one album tag, so the same album in two folders is two
editions, and two editions never share a destination folder.
"""

from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Callable, Iterable
from dataclasses import replace
from pathlib import Path
from typing import Any

from torrentlinker.audio_tags import AudioTags
from torrentlinker.library_items import Item
from torrentlinker.organisation import clean, fill

AUDIO = frozenset(
    ".flac .mp3 .m4a .aac .ogg .opus .wav .wv .ape .aiff .aif .wma .alac".split()
)  # fmt: skip
AUDIOBOOK = AUDIO | {".m4b"}
DISC_FOLDER = re.compile(r"(?i)(?:cd|dis[ck]|disque)[ ._-]*(\d{1,2})")


def _flat(value: str) -> str:
    return value.replace("/", "-")  # a slash in a tag is not a folder level


def music_facts(tags: AudioTags, extension: str = "") -> dict[str, str]:
    """What the tokens say about one track: the tags, the track and the disc as numbers."""
    return {
        "artiste": _flat(tags.artist),
        "album": _flat(tags.album),
        "titre": _flat(tags.title),
        "année": tags.year,
        "disque": str(tags.disc),
        "piste": f"{tags.track:02d}" if tags.track else "",
        "extension": extension,
    }


def audiobook_facts(tags: AudioTags, extension: str = "") -> dict[str, str]:
    """What the tokens say about one audiobook file (#271): the artist tag is the author, the
    album tag the book and the title tag the chapter. A single m4b is the book itself: it has no
    track number, and its title tag (or, failing that, the book's title) names the file."""
    return {
        "auteur": _flat(tags.artist),
        "titre": _flat(tags.album),
        "chapitre": _flat(tags.title or tags.album),
        "année": tags.year,
        "disque": str(tags.disc),
        "piste": f"{tags.track:02d}" if tags.track else "",
        "extension": extension,
    }


def disc_folder(path: Path) -> int | None:
    """The disc a folder named CD1, Disc 2 or Disque 3 stands for."""
    found = DISC_FOLDER.fullmatch(path.parent.name)
    return int(found[1]) if found else None


def album_folder(path: Path) -> Path:
    """The folder an album is kept in: the disc folders of a release belong to their parent."""
    return path.parent.parent if disc_folder(path) is not None else path.parent


def album_id(folder: Path, tags: AudioTags) -> str:
    """The edition's identity, as Médias gives it: the folder, the artist and the album."""
    key = f"{folder}|{tags.artist}|{tags.album}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def plan_music(
    files: Iterable[tuple[Path, AudioTags]],
    template: str,
    facts: Callable[[AudioTags, str], dict[str, str]] = music_facts,
    discs: bool = True,
) -> list[dict[str, Any]]:
    """The editions found in these tagged files, each with where its tracks go: the template's
    segments, the filename last. Disc level and distinct editions as the module says; an
    audiobook (`discs` False) numbers its chapters across its discs and has no disc level."""
    editions: dict[tuple[str, str, str], list[tuple[Path, AudioTags]]] = {}
    for path, tags in files:
        if not discs:
            tags = replace(tags, disc=1, discs=1)
        elif (number := disc_folder(path)) is not None and tags.disc == 1:
            tags = replace(tags, disc=number)  # a disc the folder names and the tags do not
        editions.setdefault((str(album_folder(path)), tags.artist, tags.album), []).append(
            (path, tags)
        )
    plan: list[dict[str, Any]] = []
    taken: dict[tuple[str, ...], int] = {}
    named = "{disque}" in template or "{medium" in template.lower()
    for (folder, _artist, _album), tracks in sorted(editions.items()):
        tracks.sort(key=lambda pair: (pair[1].disc, pair[1].track, pair[0].name))
        multi = max(t.discs for _, t in tracks) > 1 or len({t.disc for _, t in tracks}) > 1
        moves: list[dict[str, Any]] = []
        for path, tags in tracks:
            segments = fill(template, facts(tags, path.suffix.lower()))
            segments[-1] = clean(segments[-1] + path.suffix.lower())
            if multi and not named:
                segments.insert(-1, f"Disc {tags.disc}")
            moves.append({"source": path, "segments": segments})
        key = tuple(moves[0]["segments"][:-1]) if moves else ()
        taken[key] = taken.get(key, 0) + 1
        if taken[key] > 1:  # another edition already lives in this folder
            for move in moves:
                level = len(move["segments"]) - 2 - (1 if multi and not named else 0)
                move["segments"][level] += f" (édition {taken[key]})"
        plan.append({
            "album_id": album_id(Path(folder), tracks[0][1]),
            "artist": tracks[0][1].artist, "album": tracks[0][1].album,
            "discs": 2 if multi else 1, "moves": moves,
            "folder": moves[0]["segments"][: -2 if multi and not named else -1],
        })  # fmt: skip
    return plan


def discover_music(
    folder: Path,
    read: Callable[[Path], AudioTags | None],
    kind: str = "music",
    suffixes: frozenset[str] | set[str] = AUDIO,
) -> list[Item]:
    """The music items of a folder: a loose audio file, or a folder holding audio and no video
    (its disc folders are part of it). It is recognised when its first track names an artist
    and an album."""
    from torrentlinker.media import VIDEO

    found: list[Item] = []
    try:
        entries = sorted(os.scandir(folder), key=lambda e: e.name.casefold())
    except OSError:
        return found
    for entry in entries:
        if entry.name.startswith("."):
            continue
        audio: list[tuple[str, int]] = []
        if entry.is_file(follow_symlinks=False):
            if Path(entry.name).suffix.lower() in suffixes:
                audio = [(entry.path, entry.stat(follow_symlinks=False).st_size)]
        elif entry.is_dir(follow_symlinks=False):
            video = False
            for where, _, names in os.walk(entry.path):
                for name in sorted(names):
                    suffix = Path(name).suffix.lower()
                    video = video or suffix in VIDEO
                    if suffix in suffixes:
                        audio.append(
                            (os.path.join(where, name), os.path.getsize(os.path.join(where, name)))
                        )
            if video:
                audio = []
        if not audio:
            continue
        tags = read(Path(sorted(audio)[0][0]))
        recognised = bool(tags and tags.artist and tags.album)
        found.append(
            Item(
                path=entry.path,
                name=entry.name,
                kind=kind,
                size=sum(s for _, s in audio),
                videos=audio,
                title=f"{tags.artist} - {tags.album}" if recognised and tags else "",
                recognised=recognised,
            )
        )
    return found
