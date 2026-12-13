"""Film title components that GuessIt returns separately from the base title."""

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

VOLUME = re.compile(r"(?<![a-z0-9])(vol(?:ume)?)[ ._-]*(\d+)\b", re.I)


def volume_title(guess: Mapping[str, Any], name: str) -> str:
    title = str(guess.get("title") or "").strip()
    if numbered := split_film_title(name):
        return numbered
    volume = guess.get("volume")
    if title and isinstance(volume, int):
        for match in VOLUME.finditer(name):
            if int(match[2]) == volume:
                return f"{title} {match[1].capitalize()} {volume}"
    return title


# A numbered film in a saga. A disc or a "part1" suffix appended by Ranger
# describes a physical file and does not establish a film's identity.
FILM_PART = re.compile(r"(?<!\w)(?:part|partie)[ ._-]+(\d{1,2})\b", re.I)


def split_film_title(name: str) -> str:
    """Keep a part explicitly included in the release title before the film year."""
    name = Path(name).name
    part = FILM_PART.search(name)
    if not part or not re.match(r"[ ._(\[,-]+(?:19|20)\d{2}\b", name[part.end() :]):
        return ""
    return re.sub(r"[._]+", " ", name[: part.end()]).strip()
