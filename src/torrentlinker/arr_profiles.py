"""Radarr's quality profiles and custom formats, translated (#257, ADR-0036).

A quality profile becomes a ReleaseScore profile named after it and the rules of a follow:
its allowed qualities are required (by resolution, the only grain a release name reliably
carries), its cutoff quality is preferred first and is the upgrade target. A custom format
translates only when every one of its specifications tests a resolution, a source, a language,
a release group or a size; anything else is listed as dropped with its name and the reason.
Pure: nothing is read or written here.
"""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import ValidationError

from torrentlinker.feeds import Preferences as Rules
from torrentlinker.release_score.preferences import Profile

PREFIX = "Radarr · "
RESOLUTIONS = (2160, 1080, 720, 576, 480)  # what a release name can say
SOURCES = {1: "CAM", 2: "TS", 3: "TS", 5: "DVD", 6: "HDTV", 7: "WEB-DL", 8: "WEBRip", 9: "BluRay"}
LANGUAGES = {1: "en", 2: "fr"}  # the languages a release name can say (release_names._AUDIO)
GROUP = re.compile(r"\^?([A-Za-z0-9]+)\$?")
BYTES_PER_GB = 1024**3
SD = {480, 576}


def _tag(resolution: Any) -> str:
    return f"{resolution}p" if resolution in RESOLUTIONS else ""


def _fields(spec: dict[str, Any]) -> dict[str, Any]:
    raw = spec.get("fields") or []
    if isinstance(raw, dict):
        return raw
    return {str(f.get("name")): f.get("value") for f in raw if isinstance(f, dict)}


def _spec(spec: dict[str, Any]) -> tuple[str, list[str]] | str:
    """(rule field, values) when one specification translates, else the reason it does not."""
    kind = str(spec.get("implementation") or "")
    if spec.get("negate"):
        return "a negated condition"
    fields = _fields(spec)
    value = fields.get("value")
    if kind == "ResolutionSpecification":
        return ("quality", [_tag(value)]) if _tag(value) else f"resolution {value} is unreadable"
    if kind == "SourceSpecification":
        return ("quality", [SOURCES[value]]) if value in SOURCES else f"source {value} unknown"
    if kind == "LanguageSpecification":
        return ("audio", [LANGUAGES[value]]) if value in LANGUAGES else f"language {value} unread"
    if kind == "ReleaseGroupSpecification":
        match = GROUP.fullmatch(str(value or ""))
        return ("group", [match.group(1)]) if match else "the release group is a pattern"
    if kind == "SizeSpecification":
        return "size"
    return f"{kind or 'unknown'} is not a resolution, source, language, group or size"


def _size(spec: dict[str, Any], score: int) -> tuple[str, int] | str:
    fields = _fields(spec)
    low, high = float(fields.get("min") or 0), float(fields.get("max") or 0)
    if score >= 0:
        return "a size range that earns points cannot be a limit"
    if low and high:
        return "a two-sided size range cannot be a limit"
    if low:  # penalised from `low` up: nothing above it
        return "max_size", int(low * BYTES_PER_GB)
    if high:
        return "min_size", int(high * BYTES_PER_GB)
    return "the size range is empty"


def _qualities(profile: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The allowed qualities, and the qualities the cutoff names (a group names several)."""
    allowed: list[dict[str, Any]] = []
    cutoff: list[dict[str, Any]] = []
    for item in profile.get("items") or []:
        if "quality" in item:
            members, ident = [item["quality"]], item["quality"].get("id")
        else:
            members, ident = [i["quality"] for i in item.get("items") or []], item.get("id")
        if ident == profile.get("cutoff"):
            cutoff = members
        if item.get("allowed"):
            allowed += members
    return allowed, cutoff


def _ordered(tags: set[str], first: str) -> list[str]:
    rest = sorted((t for t in tags if t != first), key=lambda t: -int(t[:-1]))
    return ([first] if first in tags else []) + rest


def _add(target: dict[str, list[str]], field: str, values: list[str]) -> None:
    for value in values:
        if value not in target.setdefault(field, []):
            target[field].append(value)


FRENCH_KINDS = {
    "ReleaseTitleSpecification": "Expression régulière sur le titre : non reprise",
    "IndexerFlagSpecification": "Drapeau d’indexeur : non repris",
    "EditionSpecification": "Édition : non reprise",
    "YearSpecification": "Année : non reprise",
    "QualityModifierSpecification": "Modificateur de qualité : non repris",
}


def _french(why: str, specs: list[dict[str, Any]], reads: list[Any]) -> str:
    """The reason a format is dropped, as the Owner reads it (the English `why` stays for logs)."""
    if why == "not found":
        return "Format introuvable dans Radarr : non repris"
    if why == "no condition":
        return "Aucune condition : non repris"
    bad = next((s for s, r in zip(specs, reads, strict=False) if r == why), None)
    kind = str((bad or {}).get("implementation") or "")
    if kind in FRENCH_KINDS and not (bad or {}).get("negate"):
        return FRENCH_KINDS[kind]
    if "negated" in why:
        return "Condition négative : non reprise"
    if "pattern" in why:
        return "Expression régulière sur le groupe de release : non reprise"
    if "size" in why or "limit" in why:
        return "Plage de taille inutilisable comme limite : non reprise"
    if "several criteria" in why or "mixes" in why:
        return "Plusieurs critères combinés : non repris"
    if "unreadable" in why or "unknown" in why or "unread" in why:
        return "Valeur illisible dans un nom de release : non reprise"
    return "Critère non pris en charge : non repris"


def _formats(
    profile: dict[str, Any], formats: dict[Any, dict[str, Any]], rules: dict[str, Any]
) -> dict[str, list[dict[str, Any]]]:
    required, excluded, preferred = rules["required"], rules["excluded"], rules["preferred"]
    minimum = int(profile.get("minFormatScore") or 0)
    done: list[dict[str, Any]] = []
    dropped: list[dict[str, Any]] = []
    for entry in sorted(profile.get("formatItems") or [], key=lambda e: -int(e.get("score") or 0)):
        score = int(entry.get("score") or 0)
        found = formats.get(entry.get("format"))
        name = str((found or {}).get("name") or entry.get("name") or entry.get("format"))
        if score == 0:
            continue  # no points: the format changes nothing
        if found is None:
            dropped.append(
                {
                    "id": entry.get("format"),
                    "name": name,
                    "reason": "not found",
                    "reason_fr": _french("not found", [], []),
                }
            )
            continue
        reads = [_spec(s) for s in found.get("specifications") or []]
        why = next((r for r in reads if isinstance(r, str) and r != "size"), "")
        tests = {r[0] for r in reads if not isinstance(r, str)}
        specs = found.get("specifications") or []
        sizes = [s for s, r in zip(specs, reads, strict=True) if r == "size"]
        if not reads:
            why = "no condition"
        elif not why and sizes and (tests or len(sizes) > 1):
            why = "it mixes a size with other conditions"
        elif not why and len(tests) > 1:
            why = "it combines several criteria"
        if why:
            dropped.append(
                {
                    "id": found.get("id"),
                    "name": name,
                    "reason": why,
                    "reason_fr": _french(why, specs, reads),
                }
            )
            continue
        if sizes:
            limit = _size(sizes[0], score)
            if isinstance(limit, str):
                dropped.append(
                    {
                        "id": found.get("id"),
                        "name": name,
                        "reason": limit,
                        "reason_fr": _french(limit, specs, reads),
                    }
                )
                continue
            key, value = limit
            current = rules.get(key)
            rules[key] = (
                value
                if current in (None, 0)
                else (min if key == "max_size" else max)(current, value)
            )
            done.append({"id": found.get("id"), "name": name, "score": score, "field": "size"})
            continue
        (field,) = tests
        values = [v for r in reads if not isinstance(r, str) for v in r[1]]
        if score < 0:
            _add(excluded, field, values)
        elif minimum > 0 and score >= minimum and field != "quality":
            _add(required, field, values)  # alone it reaches the minimum score Radarr asks
        else:
            _add(preferred, field, values)
        done.append(
            {"id": found.get("id"), "name": name, "score": score, "field": field, "values": values}
        )
    return {"translated": done, "dropped": dropped}


def _one(profile: dict[str, Any], formats: dict[Any, dict[str, Any]]) -> dict[str, Any]:
    name = str(profile.get("name") or profile.get("id"))
    allowed, cutoff = _qualities(profile)
    tags = {_tag(q.get("resolution")) for q in allowed} - {""}
    cutoff_tags = {_tag(q.get("resolution")) for q in cutoff} - {""}
    target = max(cutoff_tags, key=lambda t: int(t[:-1])) if cutoff_tags else ""
    ordered = _ordered(tags, target if target in tags else "")
    rules: dict[str, Any] = {"required": {}, "excluded": {}, "preferred": {}}
    notes: list[str] = []
    if ordered:
        rules["required"]["quality"] = list(ordered)
        rules["preferred"]["quality"] = list(ordered)
    translated = _formats(profile, formats, rules)
    minimum = int(profile.get("minFormatScore") or 0)
    if minimum > 0 and not any(
        t["field"] != "quality" and t["score"] >= minimum for t in translated["translated"]
    ):
        notes.append(f"Minimum format score {minimum} is not applied.")
    try:
        checked = Rules.model_validate({k: v for k, v in rules.items() if v}).model_dump(
            mode="json", exclude_defaults=True
        )
    except ValidationError:
        checked = Rules(required=rules["required"]).model_dump(mode="json", exclude_defaults=True)
        notes.append("The size limits contradict each other and are not applied.")
    resolutions = {q.get("resolution") for q in allowed}
    wanted = {int(t[:-1]) for t in ordered}
    language: Literal["vff", "vo", "indiff"] = {1: "vo", 2: "vff"}.get(  # type: ignore[assignment]
        (profile.get("language") or {}).get("id", 0), "indiff"
    )
    release = Profile(
        res="2160" if target and int(target[:-1]) >= 2160 else "1080",
        basse="ok" if resolutions & SD or wanted & SD else "penal",
        langue=language,
    )
    return {
        "id": profile.get("id"),
        "name": name,
        "release_score": {"name": f"{PREFIX}{name}", "profile": release.model_dump()},
        "rules": checked,
        "upgrade_allowed": bool(profile.get("upgradeAllowed")),
        "upgrade_to": target if profile.get("upgradeAllowed") and target in tags else "",
        "custom_formats": translated,
        "notes": notes,
    }


LOSSLESS_QUALITY = re.compile(r"^(FLAC|ALAC|WAV|APE|WavPack|WV|DSD)", re.IGNORECASE)
FORMATS = {"lossless": ["FLAC", "ALAC", "WAV", "APE", "WV", "AIFF", "DSD"],
           "lossy": ["MP3", "AAC", "OGG", "OPUS", "WMA", "M4A"]}  # fmt: skip


METADATA_TYPES = {
    "album": "album", "ep": "ep", "single": "single", "broadcast": "other", "other": "other",
    "live": "live", "compilation": "compilation",
}  # fmt: skip


def metadata_types(profile: dict[str, Any]) -> list[str]:
    """The release types a music follow takes for a Lidarr metadata profile: its allowed primary
    types (Album, EP, Single, ...) and its allowed secondary Live and Compilation. A profile
    that allows nothing we know falls back to albums."""
    found: set[str] = set()
    for group in ("primaryAlbumTypes", "secondaryAlbumTypes"):
        for entry in profile.get(group) or []:
            name = str((entry.get("albumType") or {}).get("name") or "").casefold()
            if entry.get("allowed") and name in METADATA_TYPES:
                found.add(METADATA_TYPES[name])
    order = ("album", "ep", "single", "live", "compilation", "other")
    return [t for t in order if t in found] or ["album"]


def _music(profile: dict[str, Any]) -> dict[str, Any]:
    """A Lidarr quality profile: lossless and lossy are the one grain a release name carries.
    A profile that allows only one of them requires it; one that allows both prefers the
    cutoff's. No ReleaseScore profile is made: music has no rating."""
    name = str(profile.get("name") or profile.get("id"))
    allowed, cutoff = _qualities(profile)
    kinds = {"lossless" if LOSSLESS_QUALITY.match(str(q.get("name") or "")) else "lossy"
             for q in allowed}  # fmt: skip
    rules: dict[str, Any] = {}
    if len(kinds) == 1:
        rules["required"] = {"format": list(FORMATS[next(iter(kinds))])}
        rules["preferred"] = {"format": list(FORMATS[next(iter(kinds))])}
    elif cutoff:
        first = "lossless" if LOSSLESS_QUALITY.match(str(cutoff[0].get("name") or "")) else "lossy"
        rules["preferred"] = {"format": list(FORMATS[first])}
    checked = Rules.model_validate(rules).model_dump(mode="json", exclude_defaults=True)
    return {
        "id": profile.get("id"),
        "name": name,
        "release_score": {"name": f"Lidarr · {name}", "profile": None},
        "rules": checked,
        "upgrade_allowed": False,
        "upgrade_to": "",
        "custom_formats": {"translated": [], "dropped": []},
        "notes": [],
    }


def translate(
    profiles: list[dict[str, Any]], formats: list[dict[str, Any]], app: str = "radarr"
) -> list[dict[str, Any]]:
    """Every quality profile of the Source, translated: see the module docstring. A Sonarr
    profile is named after Sonarr, and so are the reasons its formats are dropped."""
    if app == "lidarr":
        return [_music(p) for p in profiles]
    by_id = {f.get("id"): f for f in formats}
    found = [_one(p, by_id) for p in profiles]
    if app != "radarr":
        name = app.title()
        for entry in found:
            made = entry["release_score"]
            made["name"] = made["name"].replace(PREFIX, f"{name} · ", 1)
            for dropped in entry["custom_formats"]["dropped"]:
                dropped["reason_fr"] = dropped["reason_fr"].replace("dans Radarr", f"dans {name}")
    return found
