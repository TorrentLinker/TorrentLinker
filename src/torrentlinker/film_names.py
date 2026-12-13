"""Film title components that GuessIt returns separately from the base title."""

import re
from collections.abc import Mapping
from typing import Any

VOLUME = re.compile(r"(?<![a-z0-9])(vol(?:ume)?)[ ._-]*(\d+)\b", re.I)


def volume_title(guess: Mapping[str, Any], name: str) -> str:
    title = str(guess.get("title") or "").strip()
    volume = guess.get("volume")
    if title and isinstance(volume, int):
        for match in VOLUME.finditer(name):
            if int(match[2]) == volume:
                return f"{title} {match[1].capitalize()} {volume}"
    return title
