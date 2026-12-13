"""Facts read from a release name, for the "Trust release names" switch.

These are what Sonarr and Radarr read. They never prove which work a release is.
"""

from __future__ import annotations

import re

_RESOLUTION = re.compile(r"(?<![0-9])(2160|1080|720|576|480)[pi]\b|\b(4K|UHD)\b", re.I)
_SOURCES = (
    (r"\bBLU[ ._-]?RAY\b|\bBD(?:RIP|REMUX)?\b|\bREMUX\b", "BluRay"),
    (r"\bWEB[ ._-]?DL\b", "WEB-DL"),
    (r"\bWEB[ ._-]?RIP\b", "WEBRip"),
    (r"\bHDTV\b", "HDTV"),
    (r"\bDVD(?:RIP)?\b", "DVD"),
    (r"\bCAM(?:RIP)?\b", "CAM"),
    (r"\bTELESYNC\b|\bTS\b", "TS"),
)
_CODECS = (
    (r"\bAV1\b", "AV1"),
    (r"\bHEVC\b|\b[HX][ ._-]?265\b", "HEVC"),
    (r"\bAVC\b|\b[HX][ ._-]?264\b", "H264"),
)
_AUDIO = (
    (r"\bMULTI\b|\bVFF\b|\bVFQ\b|\bVF2\b|\bTRUEFRENCH\b|\bFRENCH\b", "fr"),
    (r"\bMULTI\b|\bENGLISH\b|\bVOSTFR\b|\bVO\b", "en"),
)
_GROUP = re.compile(r"-([A-Za-z0-9]+)(?:\.[A-Za-z0-9]{2,4})?\s*$")


def facts_from_name(title: str) -> dict:
    """Resolution, source, codec, audio and subtitle languages and group, when the name has them."""
    facts: dict = {}
    quality = []
    if match := _RESOLUTION.search(title):
        digits = match.group(1)
        quality.append(f"{digits}p" if digits else "2160p")
    quality += [label for pattern, label in _SOURCES if re.search(pattern, title, re.I)][:1]
    if quality:
        facts["quality"] = quality
    if codec := next((c for p, c in _CODECS if re.search(p, title, re.I)), None):
        facts["codec"] = codec
    audio = [lang for pattern, lang in _AUDIO if re.search(pattern, title, re.I)]
    if audio:
        facts["audio"] = audio
    if re.search(r"\bVOSTFR\b", title, re.I):
        facts["subtitles"] = ["fr"]
    if group := _GROUP.search(title.strip()):
        facts["group"] = group.group(1)
    return facts
