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
    "{saison}", "{épisode}", "{groupe}", "{artiste}", "{album}", "{disque}", "{piste}",
    "{auteur}", "{chapitre}",
)  # fmt: skip
AUDIO_TEMPLATE_TOKENS = {
    "music": (
        "{artiste}",
        "{album}",
        "{année}",
        "{disque}",
        "{piste}",
        "{titre}",
        "{Artist Name}",
        "{Album Title}",
        "{Release Year}",
        "{Track Title}",
        "{track:00}",
        "{medium:00}",
    ),
    "audiobook": ("{auteur}", "{titre}", "{année}", "{disque}", "{piste}", "{chapitre}"),
}
DEFAULTS = {
    "film": "{titre} ({année}) [tmdbid-{tmdbid}]/{titre} ({année}) [tmdbid-{tmdbid}]",
    "series": "{titre} ({année})/Saison {saison}/{titre} S{saison}E{épisode}",
    "music": "{artiste}/{album} ({année})/{piste} - {titre}",
    # An audiobook: the author, then the book. A chapter is numbered; an m4b is the book.
    "audiobook": "{auteur}/{titre} ({année})/{piste} - {chapitre}",
}
SIDECARS = {".srt", ".nfo", ".jpg", ".png", ".vtt", ".ass", ".sub"}
SAMPLE = {
    "film": {"titre": "Dune", "année": "2021", "tmdbid": "438631", "résolution": "1080p",
             "codec": "x265", "source": "BluRay", "langue": "MULTI", "groupe": "GRP",
             "saison": "01", "épisode": "01", "qualité": "Bluray-1080p",
             "qualité_complète": "Bluray-1080p", "imdbid": "tt1160419", "tvdbid": "",
             "édition": "", "titre_épisode": ""},
    "series": {"titre": "Severance", "année": "2022", "tmdbid": "95396", "résolution": "1080p",
               "codec": "x265", "source": "WEB-DL", "langue": "MULTI", "groupe": "GRP",
               "saison": "01", "épisode": "03", "qualité": "WEBDL-1080p",
               "qualité_complète": "WEBDL-1080p", "imdbid": "tt11280740", "tvdbid": "371980",
               "édition": "", "titre_épisode": "Hello, Ms. Cobel"},
    "music": {"titre": "One More Time", "année": "2001", "artiste": "Daft Punk",
              "album": "Discovery", "disque": "1", "piste": "01", "extension": ".flac"},
    "audiobook": {"titre": "Le Petit Prince", "année": "1943", "auteur": "Antoine de Saint-Exupéry",
                  "chapitre": "Chapitre 1", "piste": "01", "disque": "1", "extension": ".mp3"},
}  # fmt: skip


def template_tokens(kind: str) -> tuple[str, ...]:
    """Token buttons for a naming template; imported templates may use further aliases."""
    if kind in AUDIO_TEMPLATE_TOKENS:
        return AUDIO_TEMPLATE_TOKENS[kind]
    return tuple(token for token in TOKENS if token[1:-1] in SAMPLE[kind])


def _clean_title(title: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"""['!?:;*"<>|\\/]""", "", title)).strip()


def _the_last(title: str) -> str:
    found = re.match(r"^(The|A|An) (.+)$", title, re.I)
    return f"{found[2]}, {found[1]}" if found else title


def _padded(value: str, spec: str) -> str:
    """`{season:00}` and `{episode:000}`: the number padded to the spec's digits."""
    found = re.match(r"(\d+)(.*)$", value)
    if not found:
        return value
    return f"{int(found[1]):0{max(len(spec), 1)}d}{found[2]}"


def _same(value: str) -> str:
    return value


# The Sonarr and Radarr naming tokens, by lower-case name: the fact they read and how they
# shape it. `{Series Title}` and `{Movie Title}` are both the library's title, and so on.
_ALIASES: dict[str, tuple[str, Any]] = {
    "movie title": ("titre", _same), "series title": ("titre", _same),
    "series titlewithoutyear": ("titre", _same),
    "movie cleantitle": ("titre", _clean_title), "series cleantitle": ("titre", _clean_title),
    "movie titlethe": ("titre", _the_last), "series titlethe": ("titre", _the_last),
    "movie cleantitlethe": ("titre", lambda v: _the_last(_clean_title(v))),
    "series cleantitlethe": ("titre", lambda v: _the_last(_clean_title(v))),
    "release year": ("année", _same), "movie year": ("année", _same),
    "series year": ("année", _same),
    "episode title": ("titre_épisode", _same),
    "episode cleantitle": ("titre_épisode", _clean_title),
    "quality full": ("qualité_complète", _same), "quality title": ("qualité", _same),
    "tmdb-id": ("tmdbid", _same), "tmdbid": ("tmdbid", _same),
    "imdb-id": ("imdbid", _same), "imdbid": ("imdbid", _same),
    "tvdb-id": ("tvdbid", _same), "tvdbid": ("tvdbid", _same),
    "edition tags": ("édition", _same),
    "release group": ("groupe", _same),
    "artist name": ("artiste", _same), "artist cleanname": ("artiste", _clean_title),
    "artist namethe": ("artiste", _the_last),
    "album title": ("album", _same), "album cleantitle": ("album", _clean_title),
    "album titlethe": ("album", _the_last),
    "track title": ("titre", _same), "track cleantitle": ("titre", _clean_title),
}  # fmt: skip
_TITLE_NAMES = {name for name, (key, _) in _ALIASES.items() if key == "titre"} | {
    "series titleyear", "movie titleyear",
}  # fmt: skip
_SEASON_EPISODE = {
    "season": "saison", "episode": "épisode", "track": "piste", "medium": "disque",
}  # fmt: skip


def _name(token: str) -> str:
    return re.sub(r"\s+", " ", token[1:-1].strip()).lower()


def resolve(token: str, facts: dict[str, str]) -> str | None:
    """What a `{token}` says about a video; None when TorrentLinker does not know the token."""
    if token in TOKENS:
        return str(facts.get(token[1:-1], ""))
    name, _, spec = _name(token).partition(":")
    if name == "absolute" and re.fullmatch(r"0+", spec):
        value = str(facts.get("absolu", ""))
        return _padded(value, spec) if value else ""
    if name in _SEASON_EPISODE and (not spec or re.fullmatch(r"0+", spec)):
        value = str(facts.get(_SEASON_EPISODE[name], ""))
        return _padded(value, spec) if value else ""
    if name in ("series titleyear", "movie titleyear") and not spec:
        title, year = str(facts.get("titre", "")), str(facts.get("année", ""))
        return f"{title} ({year})" if title and year else title
    if name in _ALIASES and not spec:
        key, shape = _ALIASES[name]
        value = str(facts.get(key, ""))
        return shape(value) if value else ""
    return None


def template_error(template: str, kind: str = "") -> str:
    tokens = re.findall(r"\{[^}]*\}", template)
    unknown = [t for t in tokens if resolve(t, {}) is None]
    if kind in AUDIO_TEMPLATE_TOKENS:
        unknown = [t for t in tokens if not resolve(t, SAMPLE[kind])]
    if unknown:
        return f"Unknown token: {', '.join(unknown)}"
    if "{titre}" not in tokens and not any(_name(t) in _TITLE_NAMES for t in tokens):
        return "The template must contain {titre}."
    if ".." in template or template.startswith("/") or template.endswith("/"):
        return "Invalid path: no “..”, and no slash at the start or the end."
    if len(template.split("/")) > 3:
        return "Three levels at most."
    return ""


def clean(segment: str) -> str:
    segment = re.sub(r"\s*:\s*", " - ", segment)
    segment = re.sub(r"\s+", " ", re.sub(r'[<>"\\|?*]', "", segment))
    segment = re.sub(r"(?: -)+(?= -(?: |$))", "", segment)  # an empty token between two dashes
    return segment.strip(" .-")


def fill(template: str, facts: dict[str, str]) -> list[str]:
    """The template's path segments. A bracket group whose token is empty (a film with no
    TMDb id) disappears with it."""
    for token in set(re.findall(r"\{[^}]*\}", template)):
        if not resolve(token, facts):
            template = re.sub(r"\s*\[[^\]]*" + re.escape(token) + r"[^\]]*\]", "", template)
            template = re.sub(r"\s*\([^)]*" + re.escape(token) + r"[^)]*\)", "", template)
    template = re.sub(r"\{[^}]*\}", lambda m: resolve(m.group(0), facts) or "", template)
    return [clean(part) for part in template.split("/")]


def _listed(value: Any) -> list[str]:
    return [str(v) for v in value] if isinstance(value, list) else [str(value)] if value else []


def _quality(guessed: Any) -> str:
    """Sonarr's and Radarr's quality name: `Bluray-1080p`, `WEBDL-1080p`, `Remux-2160p`."""
    source = str(guessed.get("source") or "")
    other = _listed(guessed.get("other"))
    resolution = str(guessed.get("screen_size") or "")
    if source == "Blu-ray":
        name = "Remux" if "Remux" in other else "Bluray"
    elif source == "Web":
        name = "WEBRip" if "Rip" in other else "WEBDL"
    else:
        name = source.replace("Ultra HD Blu-ray", "Bluray")
    return "-".join(part for part in (name, resolution) if part)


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
    cross = (
        re.search(r"(?<![a-z0-9])(\d{1,2})x(\d{1,3})(?![a-z0-9])", Path(filename).stem, re.I)
        if series
        else None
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
    elif cross:
        season, episode = int(cross[1]), int(cross[2])
    elif series and named_season and prefix:
        season, episode = int(named_season[1]), int(prefix[1])
    else:
        season = first(body.get("season"), guessed.get("season"), 1)
        episode = first(body.get("episode"), guessed.get("episode"))
    found = EPISODE.search(Path(filename).stem)
    if episode is None:  # "tenjo.tenge.e01m", "oav02": a number guessit misses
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
    if isinstance(year, (list, tuple)):
        year = next((y for y in year if re.fullmatch(r"\d{4}", str(y))), "")
    title = str(
        (body.get("series") or guessed.get("title") or "")
        if series
        else body.get("title") or volume_title(guessed, filename)
    )
    legacy = re.search(r"(?: \(\[(\d{4}), \d{4}\]\))+$", title)
    if legacy:
        year = legacy[1]
        title = title[: legacy.start()]
    season_token = f"{int(season):02d}" if str(season).isdigit() and int(season) < 100 else "01"
    quality = _quality(guessed)
    edition = guessed.get("edition") or []
    return {
        "titre_épisode": str(guessed.get("episode_title") or "") if series else "",
        "qualité": quality,
        "qualité_complète": " ".join(
            [quality, *(m for m in ("Proper", "Repack") if m in _listed(guessed.get("other")))]
        ).strip(),
        "absolu": str(
            first(body.get("absolute_episode"), guessed.get("absolute_episode")) or ""
        ) if series else "",
        "imdbid": str(body.get("imdb_id") or ""),
        "tvdbid": str(body.get("tvdb_id") or ""),
        "édition": " ".join(_listed(edition)),
        "titre": title,
        "année": str(year or ""),
        "tmdbid": str(body.get("tmdb_id") or ""),
        "résolution": str(guessed.get("screen_size") or ""),
        "codec": str(guessed.get("video_codec") or ""),
        "source": str(guessed.get("source") or ""),
        "langue": "MULTI" if any(getattr(x, "alpha3", "") == "mul" for x in languages)
        else "".join(str(x) for x in languages[:1]),
        "saison": season_token,
        "épisode": episode_token,
        "groupe": str(guessed.get("release_group") or ""),
    }  # fmt: skip


def example(template: str, kind: str) -> str:
    if template_error(template):
        return ""
    return " / ".join(fill(template, SAMPLE[kind])) + SAMPLE[kind].get("extension", ".mkv")


class Organisation:
    """The naming templates, one per organised library and kind."""

    def __init__(self, storage) -> None:
        self.storage = storage

    def template(self, folder: Path, kind: str) -> str:
        return self.storage.templates().get(str(folder), {}).get(kind) or DEFAULTS[kind]
