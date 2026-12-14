"""Publish completed episodes beside the originals and verify each torrent's coverage."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

from guessit import guessit

from torrentlinker.domain import Torrent
from torrentlinker.file_storage import FileStorage, StorageError
from torrentlinker.library_items import is_pack_extra, season_layout_episode
from torrentlinker.library_replace_links import publish_link
from torrentlinker.media import VIDEO
from torrentlinker.media_tracker import plain
from torrentlinker.reseed_links import plain_path, relative_path, source_identity


@lru_cache(maxsize=2048)
def _episode_fields(name: str) -> dict:
    return dict(guessit(name, {"type": "episode"}))


def episode_numbers(path: Path, titles: set[str], season: int) -> list[int]:
    # Only use directories supplied by the torrent or relative to the assigned TV library.
    parent_title = False
    parent_season = None
    for part in path.parts[:-1]:
        fields = _episode_fields(part)
        if title := fields.get("title"):
            if plain(title) not in titles:
                return []
            parent_title = True
        if (n := fields.get("season")) is not None:
            if season not in (n if isinstance(n, list) else [n]):
                return []
            parent_season = season
    numbered = season_layout_episode(path)
    if numbered is not None and parent_title:
        return [numbered[1]] if numbered[0] == season else []
    parsed = _episode_fields(path.name)
    title = parsed.get("title")
    if (title and plain(title) not in titles) or (not title and not parent_title):
        return []
    if parsed.get("season", parent_season) != season:
        return []
    value = parsed.get("episode")
    numbers = value if isinstance(value, list) else [value]
    return [n for n in numbers if isinstance(n, int) and n > 0]


def verify_old_numbers(
    storage: FileStorage, library: Path, titles: set[str], season: int, numbers: list[int]
) -> None:
    aliases = storage.partners(library)
    if len(aliases) > 1:
        raise StorageError("An original episode has a library name outside this replacement.")
    for path in (library, *aliases):
        parsed = _episode_fields(path.name)
        actual = parsed.get("episode")
        if actual is not None and parsed.get("season") is not None:
            if (
                parsed["season"] != season
                or set(actual if isinstance(actual, list) else [actual]) != set(numbers)
                or (parsed.get("title") and plain(parsed["title"]) not in titles)
            ):
                raise StorageError("The original file and Library record disagree on its episodes.")


def _publish_episode(
    storage: FileStorage,
    path: Path,
    size: int,
    numbers: list[int],
    season: int,
    titles: set[str],
    root: Path,
    old_library: Path,
    old_paths: set[Path],
    infohash: str,
    previous: dict,
) -> dict:
    source = plain_path(path)
    stamp = source_identity(source)
    if size <= 0 or stamp[2] != size:
        raise StorageError("A replacement episode differs from its Torrent Client size.")
    if previous and (previous["identity"] != stamp or previous["episodes"] != numbers):
        raise StorageError("A completed episode changed after its publication.")
    aliases = storage.partners(source)
    if len(aliases) > 1:
        raise StorageError("The replacement episode has multiple library names.")
    target = previous.get("library", "")
    if aliases:
        alias = plain_path(aliases[0])
        if (
            not alias.is_relative_to(root)
            or episode_numbers(alias.relative_to(root), titles, season) != numbers
            or (target and Path(target) != alias)
        ):
            raise StorageError(
                "A replacement episode is linked to a different TV library or series."
            )
        target = str(alias)
        # Ranger may already have published a canonical series/season folder.
        old_library = alias.parent / old_library.name
    if aliases and source.stat().st_nlink > len(aliases) + 1:
        raise StorageError("The replacement episode has additional unregistered names.")
    if (
        not target
        and episode_numbers((old_library.parent / source.name).relative_to(root), titles, season)
        != numbers
    ):
        # A terse pack basename such as S01E02 loses its identity in a flat library.
        # A canonical name stays attributable even when the parent is just the TV root.
        code = f"S{season:02d}" + "".join(f"E{n:02d}" for n in numbers)
        title = sorted(titles)[0]
        target = str(old_library.parent / f"{title} {code} [{infohash[:12]}]{source.suffix}")
    if not aliases and source.stat().st_nlink > 1:
        # A crash can land after link(2) and before saving the pair. Recover only the
        # exact prospective link, with no additional unaccounted names.
        recoverable = [
            old_library.parent / source.name,
            old_library.parent / f"{source.stem} [{infohash[:12]}]{source.suffix}",
        ]
        if target:
            recoverable = [Path(target)]
        matched = [
            p for p in recoverable if p.is_file() and not p.is_symlink() and source.samefile(p)
        ]
        if source.stat().st_nlink != 2 or len(matched) != 1:
            raise StorageError("The replacement episode has an unregistered library name.")
        target = str(matched[0])
    link = publish_link(storage, source, old_library, infohash, old_paths, target, override=False)
    if source_identity(link) != stamp:
        raise StorageError("The published episode's identity differs from its download.")
    return {"library": str(link), "identity": stamp, "episodes": numbers}


def publish_episodes(
    storage: FileStorage, new: Torrent, base: Path, run: dict[str, Any]
) -> dict[str, dict]:
    plan = run["series_plan"]
    root = plain_path(Path(plan["root"]))
    storage.under_roots(root)
    storage.refuse_owned(root)
    if not root.is_dir():
        raise StorageError("The assigned TV library is missing.")
    if new.progress < 1 or any(w in new.state.lower() for w in ("checking", "missing", "error")):
        raise StorageError("The replacement season download is incomplete.")
    titles = {plain(t) for t in plan["titles"]}
    season = plan["season"]
    old_paths = {Path(p) for p in run["old_paths"]}
    needed: dict[int, Path] = {}
    for name, old in plan["episodes"].items():
        library = plain_path(Path(name))
        if library not in old_paths or not library.is_relative_to(root) or not old["numbers"]:
            raise StorageError("The original episode is outside its assigned TV library.")
        verify_old_numbers(storage, library, titles, season, old["numbers"])
        for n in old["numbers"]:
            needed[n] = library
    if not needed:
        raise StorageError("Cannot verify the original torrent's episode numbers.")
    files: dict[Path, tuple[int, list[int]]] = {}
    by_number: dict[int, list[Path]] = {}
    for name, size in new.files.items():
        relative = relative_path(name)
        if relative.suffix.lower() not in VIDEO or is_pack_extra(relative):
            continue
        numbers = episode_numbers(relative, titles, season)
        if numbers:
            path = base / relative
            files[path] = size, numbers
            for n in numbers:
                by_number.setdefault(n, []).append(path)
    if any(len(by_number.get(n, [])) != 1 for n in needed):
        raise StorageError("The completed pack does not uniquely cover every original episode.")

    saved = run["series_links"]
    published = {}
    default = next(iter(needed.values()))
    for path, (size, numbers) in files.items():
        required = any(n in needed for n in numbers)
        try:
            if any(len(by_number[n]) != 1 for n in numbers):
                raise StorageError("The completed pack has ambiguous episode numbers.")
            old_library = next((needed[n] for n in numbers if n in needed), default)
            published[str(path)] = _publish_episode(
                storage,
                path,
                size,
                numbers,
                season,
                titles,
                root,
                old_library,
                old_paths,
                new.hash,
                saved.get(str(path), {}),
            )
        except (OSError, ValueError, StorageError):
            if required:
                raise
            # A different retiring torrent verifies its own episodes. In particular a missing
            # extra episode must never authorize cleanup of the torrent that contains it.
    if any(
        saved_path not in published
        for saved_path, link in saved.items()
        if set(link["episodes"]).intersection(needed)
    ):
        raise StorageError("The recorded season pack files have changed since publication.")
    return {**saved, **published}
