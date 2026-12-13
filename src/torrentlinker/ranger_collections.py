"""Plan independently dated films in a release without splitting its torrent registration."""

from __future__ import annotations

import os
import re
from pathlib import Path

from guessit import guessit

from torrentlinker.library_items import SERIES_MARK, is_pack_extra, part_number, readable
from torrentlinker.organisation import SIDECARS, clean, facts_of, fill
from torrentlinker.reseed_links import plain_path

DATE_FIRST = re.compile(r"^((?:19|20)\d{2})(?:-(?:0[1-9]|1[0-2]))?\s+[-–]\s+(.+)$")
EDITION = " - Edition "


def _dated_identity(video: Path):
    # A collection may list release dates, titles in two languages, director and audio.
    dated = DATE_FIRST.match(video.stem)
    if dated:
        title = re.split(r"\s+[-–]\s+", dated[2], maxsplit=1)[0].strip()
        # A parenthesised original title, release year or audio label follows the main title.
        title = re.sub(
            r"(?:\s+\((?:[^)]*[^\x00-\x7f][^)]*|(?:19|20)\d{2}|JAP|VOST\w*)\))+$",
            "",
            title,
            flags=re.I,
        )
        if title and readable(title, {"title": title, "year": dated[1]}):
            return title, dated[1]
        return None


def filed_identity(path: Path, release: str):
    """Use the date and title when the original name and the filed layout agree."""
    identity = _dated_identity(Path(release))
    if identity:
        title, year = identity
        folder = re.sub(r" \[tmdbid-\d+\]$", "", path.parent.name)
        if folder == clean(f"{title} ({year})") and (
            path.stem == path.parent.name or path.stem.startswith(path.parent.name + EDITION)
        ):
            return identity
    # Some film titles are also technical terms (e.g. an audio channel layout).
    # A release spelling "Title (Director, Year)" independently confirms a filed
    # Title (Year)/Title (Year). Do not use a dissimilar folder or conflicting year.
    if path.stem == path.parent.name:
        filed = re.fullmatch(r"(.+?) \(((?:19|20)\d{2})\)", path.stem)
        credit = re.match(r"^(.+?)\s+\([^()]*?,\s*((?:19|20)\d{2})\)", Path(release).stem)
        if (
            filed
            and credit
            and filed[1].casefold() == credit[1].casefold()
            and filed[2] == credit[2]
        ):
            return filed[1], filed[2]
    return None


def _identity(video: Path):
    if dated := _dated_identity(video):
        return dated
    guessed = guessit(video.name)
    if (
        guessed.get("type") == "movie"
        and isinstance(guessed.get("year"), int)
        and readable(video.name, guessed)
    ):
        facts = facts_of({}, video.name)
        return facts["titre"], facts["année"]
    return None


def edition_layout(top, lib, main):
    """The canonical film and its separately seeded edition are already organised."""
    return (
        top.parent == lib
        and any(v.stem.startswith(top.name + EDITION) for v in main)
        and all(
            v.parent == top and (v.stem == top.name or v.stem.startswith(top.name + EDITION))
            for v in main
        )
    )


def plan_collection(top, lib, files, main, template):
    if len(main) < 2 or not top.is_dir():
        return None
    features = [v for v in main if not is_pack_extra(v.relative_to(top))]
    if len(features) < 2 or any(
        SERIES_MARK.search(v.stem) or part_number(v.name) for v in features
    ):
        return None
    identities = [_identity(v) for v in features]
    if not all(identities) or len(set(identities)) != len(identities):
        return None
    targets = {}
    folders = set()
    for video, identity in zip(features, identities, strict=True):
        title, year = identity
        facts = facts_of({"title": title, "year": year}, video.name)
        segments = fill(template, facts)
        if len(segments) < 2 or any(
            not part or part in {".", ".."} or "/" in part for part in segments
        ):
            return {"error": "A film collection needs a separate folder for each title."}
        target = lib.joinpath(*segments).with_name(segments[-1] + video.suffix.lower())
        if target.parent in folders:
            return {"error": "Two films in the collection resolve to the same folder."}
        folders.add(target.parent)
        # Keep an already seeded edition intact. The alternate filename still begins
        # with its own film title, so media servers can group the versions.
        if target != video and os.path.lexists(target):
            target = target.with_name(target.stem + EDITION + clean(top.name) + target.suffix)
        targets[video] = target
    for other in files:
        if other in targets:
            continue
        owner = next(
            (
                v
                for v in sorted(features, key=lambda p: -len(p.stem))
                if v.parent == other.parent and other.name.startswith(v.stem + ".")
            ),
            None,
        )
        if owner and other.suffix.lower() in SIDECARS:
            target = targets[owner]
            targets[other] = target.with_name(target.stem + other.name[len(owner.stem) :])
        else:
            # Release-wide notes and bonuses keep their original relative names.
            targets[other] = lib / top.name / other.relative_to(top)
    if len(set(targets.values())) != len(targets):
        return {"error": "Two collection files resolve to the same filename."}
    staging = lib / top.name
    if lib != top.parent and os.path.lexists(staging):
        return {"error": f"The collection landing folder already exists: {staging}"}
    renames = []
    for source, target in targets.items():
        try:
            plain_path(target)
            if any(len(os.fsencode(s)) > 255 for s in target.relative_to(lib).parts):
                raise ValueError(f"The collection filename is too long: {target.name}")
        except (ValueError, OSError) as exc:
            return {"error": str(exc)}
        original = lib / source.relative_to(top.parent)
        if original == target:
            continue
        if os.path.lexists(target) or target.is_relative_to(staging):
            return {"error": f"The collection destination is already occupied: {target}"}
        renames.append({"from": str(source), "to": str(top.parent / target.relative_to(lib))})
    first = targets[features[0]].relative_to(lib).parts[0]
    return {
        "renames": renames,
        "dest": str(lib),
        "new_top": str(top.parent / first),
        "move_first": True,
        "film_collection": True,
        "merge": False,
        "error": "",
    }
