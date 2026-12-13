"""Organisation's naming: the Jellyfin layout, from a template per organised library (ADR-0029).

A template per library and kind (film, series) names where each video goes:
`Titre (Année) [tmdbid-N]/Titre (Année) [tmdbid-N].ext` for a film, and
`Série (Année)/Saison 01/Série S01E01.ext` for a series. The board (`ranger.py`) uses it to
move and rename each item in one pass.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from guessit import guessit

from torrentlinker.film_names import volume_title

TOKENS = (
    "{titre}", "{année}", "{tmdbid}", "{résolution}", "{codec}", "{source}", "{langue}",
    "{saison}", "{épisode}", "{groupe}",
)  # fmt: skip
DEFAULTS = {
    "film": "{titre} ({année}) [tmdbid-{tmdbid}]/{titre} ({année}) [tmdbid-{tmdbid}]",
    "series": "{titre} ({année})/Saison {saison}/{titre} S{saison}E{épisode}",
}
SIDECARS = {".srt", ".nfo", ".jpg", ".png", ".vtt", ".ass", ".sub"}
SAMPLE = {
    "film": {"titre": "Dune", "année": "2021", "tmdbid": "438631", "résolution": "1080p",
             "codec": "x265", "source": "BluRay", "langue": "MULTI", "groupe": "GRP",
             "saison": "01", "épisode": "01"},
    "series": {"titre": "Severance", "année": "2022", "tmdbid": "95396", "résolution": "1080p",
               "codec": "x265", "source": "WEB-DL", "langue": "MULTI", "groupe": "GRP",
               "saison": "01", "épisode": "03"},
}  # fmt: skip


def template_error(template: str) -> str:
    unknown = [t for t in re.findall(r"\{[^}]*\}", template) if t not in TOKENS]
    if unknown:
        return f"Unknown token: {', '.join(unknown)}"
    if "{titre}" not in template:
        return "The template must contain {titre}."
    if ".." in template or template.startswith("/") or template.endswith("/"):
        return "Invalid path: no “..”, and no slash at the start or the end."
    if len(template.split("/")) > 3:
        return "Three levels at most."
    return ""


def clean(segment: str) -> str:
    segment = re.sub(r"\s*:\s*", " - ", segment)
    return re.sub(r"\s+", " ", re.sub(r'[<>"\\|?*]', "", segment)).strip(" .")


def fill(template: str, facts: dict[str, str]) -> list[str]:
    """The template's path segments. A bracket group whose token is empty (a film with no
    TMDb id) disappears with it."""
    for token in TOKENS:
        if not facts.get(token[1:-1]):
            template = re.sub(r"\s*\[[^\]]*" + re.escape(token) + r"[^\]]*\]", "", template)
            template = re.sub(r"\s*\([^)]*" + re.escape(token) + r"[^)]*\)", "", template)
    template = re.sub(r"\{[^}]*\}", lambda m: str(facts.get(m.group(0)[1:-1], "")), template)
    return [clean(part) for part in template.split("/")]


def facts_of(body: dict[str, Any], filename: str) -> dict[str, str]:
    """What the tokens say about a video: Médias' own facts, then the file's name."""
    guessed = guessit(filename)
    languages = guessed.get("language") or []
    languages = languages if isinstance(languages, list) else [languages]
    series = bool(body.get("series"))
    from torrentlinker.library_items import EPISODE

    def first(*values: Any) -> Any:  # season 0 (the specials) is a season, not a gap
        return next((v for v in values if v is not None and v != ""), None)

    # "S00E01" spelled out in the name wins over a fact Médias read under an older name.
    spelled = re.search(
        r"(?:^|[^a-z0-9])S(\d{1,2})[ ._-]?E(\d{1,3})((?:E\d{1,3})*)(?:v\d+)?(?=$|[^a-z0-9])",
        Path(filename).stem,
        re.I,
    )
    # Some single-season packs use "01 - Episode title" for every video.
    # A year in the episode title is not the year of the series.
    prefix = re.match(r"^(\d{1,3})\s+[-–]\s+", Path(filename).stem)
    named_season = re.search(
        r"(?:^|[^a-z0-9])(?:s|season[ ._-]*|saison[ ._-]*)(\d{1,2})(?=$|[^a-z0-9])",
        Path(filename).parent.name,
        re.I,
    )
    numbered_pack = series and prefix and named_season
    if spelled:
        season, episode = int(spelled.group(1)), int(spelled.group(2))
    elif series and named_season and prefix:
        season, episode = int(named_season[1]), int(prefix[1])
    else:
        season = first(body.get("season"), guessed.get("season"), 1)
        episode = first(body.get("episode"), guessed.get("episode"))
    found = EPISODE.search(Path(filename).stem)
    if not episode:  # "tenjo.tenge.e01m", "oav02": a number guessit misses
        episode = int(found.group(1)) if found else 1
    if found and re.search(r"o[av]{2}", found.group(0), re.I):
        # An OAV is a special: season 0, as Jellyfin files them, even when Médias or guessit
        # numbered it as an episode of the first season.
        season, episode = 0, int(found.group(1))
    episode_token = f"{int(episode):02d}" if str(episode).isdigit() else "01"
    if spelled:
        episode_token += "".join(f"E{int(n):02d}" for n in re.findall(r"\d+", spelled[3]))
    year = body.get("year") or (
        guessit(Path(filename).parent.name).get("year") if numbered_pack else guessed.get("year")
    )
    return {
        "titre": str(
            (body.get("series") or guessed.get("title") or "")
            if series
            else body.get("title") or volume_title(guessed, filename)
        ),
        "année": str(year or ""),
        "tmdbid": str(body.get("tmdb_id") or ""),
        "résolution": str(guessed.get("screen_size") or ""),
        "codec": str(guessed.get("video_codec") or ""),
        "source": str(guessed.get("source") or ""),
        "langue": "MULTI" if any(getattr(x, "alpha3", "") == "mul" for x in languages)
        else "".join(str(x) for x in languages[:1]),
        "saison": f"{int(season):02d}" if str(season).isdigit() else "01",
        "épisode": episode_token,
        "groupe": str(guessed.get("release_group") or ""),
    }  # fmt: skip


def example(template: str, kind: str) -> str:
    if template_error(template):
        return ""
    return " / ".join(fill(template, SAMPLE[kind])) + ".mkv"


class Organisation:
    """The naming templates, one per organised library and kind."""

    def __init__(self, storage) -> None:
        self.storage = storage

    def template(self, folder: Path, kind: str) -> str:
        return self.storage.templates().get(str(folder), {}).get(kind) or DEFAULTS[kind]
