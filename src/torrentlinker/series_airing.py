"""Is a series on air, and what does one of its seasons hold? (Demandes, one ask at a time.)

The Owner may have no TMDb key, so "airing" is read from the Tracker when TMDb is silent: the
series' last known season has no full pack and episode releases published in the last 21 days.
Publication dates come from the Catalogue (`catalogue.published_at`, joined by infohash);
`series_release` has none. A TMDb status, when there is one, decides instead.

A season asked for is then one of:
- `pack`: a season pack or an Intégrale covers it;
- `airing`: no pack, but episodes are out and the series is on air (the last season);
- `unaired`: the season right after the last one, on an airing series: nothing yet;
- `impossible`: more than one above the last known season, with nothing on it;
- `none`: nothing to download (an old series, or a gap).

An ask also has a key shared by the season rows one Member's ask made (`ask_id`). Rows made before
the column existed get one from their Member, series and creation time (within two seconds).
"""

from __future__ import annotations

import time
from collections import defaultdict
from collections.abc import Iterable
from typing import Any

RECENT = 21 * 86400  # an episode published this recently means the series is on air
AIRING = ("Returning Series", "In Production")  # TMDb's statuses for a series still on air
SAME_ASK = 2.0  # seconds: season rows of one ask are made together


def known_seasons(releases: Iterable[dict[str, Any]]) -> set[int]:
    """The seasons the releases name: season packs and episodes (specials, season 0, aside)."""
    found: set[int] = set()
    for r in releases:
        if r["pack"] == "season":
            found.update(n for n in r["seasons"] if n > 0)
        elif r["pack"] == "episode" and r["season"] > 0:
            found.add(r["season"])
    return found


def has_pack(releases: Iterable[dict[str, Any]], season: int) -> bool:
    return any(
        (r["pack"] == "season" and season in r["seasons"])
        or (r["pack"] == "complete" and (not r["seasons"] or season in r["seasons"]))
        for r in releases
    )


def episodes_of(
    releases: Iterable[dict[str, Any]], season: int, published: dict[str, float]
) -> dict[int, dict[str, Any]]:
    """The episodes of a season on the Trackers, each with its best seeded release."""
    best: dict[int, dict[str, Any]] = {}
    for r in releases:
        if r["pack"] != "episode" or r["season"] != season:
            continue
        if r["episode"] not in best or r["seeders"] > best[r["episode"]]["seeders"]:
            best[r["episode"]] = r
    return {
        n: {
            "size": int(r["size"] or 0),
            "published": published.get(str(r["infohash"]).lower(), 0.0),
        }
        for n, r in best.items()
    }


def is_airing(
    releases: list[dict[str, Any]],
    published: dict[str, float],
    *,
    now: float | None = None,
    status: str = "",
) -> bool:
    """TMDb's status when it gave one, else the Tracker rule above."""
    if status:
        return status in AIRING
    now = time.time() if now is None else now
    last = max(known_seasons(releases), default=0)
    if not last or has_pack(releases, last):
        return False
    episodes = episodes_of(releases, last, published)
    return bool(episodes) and max(e["published"] for e in episodes.values()) > now - RECENT


def season_states(
    releases: list[dict[str, Any]],
    seasons: Iterable[int],
    published: dict[str, float],
    *,
    now: float | None = None,
    status: str = "",
) -> dict[int, dict[str, Any]]:
    """Each asked season's kind (see the module) and, for an airing one, its episodes out:
    `{"count", "size", "last"}` (last: when the latest was published, 0 when unknown)."""
    now = time.time() if now is None else now
    last = max(known_seasons(releases), default=0)
    airing = is_airing(releases, published, now=now, status=status)
    out: dict[int, dict[str, Any]] = {}
    for n in seasons:
        episodes = episodes_of(releases, n, published)
        info = (
            {
                "count": len(episodes),
                "size": sum(e["size"] for e in episodes.values()),
                "last": max(e["published"] for e in episodes.values()),
            }
            if episodes
            else None
        )
        if has_pack(releases, n):
            kind = "pack"
        elif episodes:
            kind = "airing" if n == last and airing else "none"
        elif n > last + 1:
            kind = "impossible"
        elif airing and n == last + 1:
            kind = "unaired"
        else:
            kind = "none"
        out[n] = {"kind": kind, "episodes": info if kind == "airing" else None}
    return out


def episode_hashes(
    releases: Iterable[dict[str, Any]], seasons: Iterable[int]
) -> dict[str, list[str]]:
    """The infohashes whose publication date matters (these seasons and the last), by Tracker."""
    releases = list(releases)
    wanted = {*seasons, max(known_seasons(releases), default=0)}
    by_tracker: dict[str, list[str]] = defaultdict(list)
    for r in releases:
        if r["pack"] == "episode" and r["season"] in wanted:
            by_tracker[r["tracker"]].append(str(r["infohash"]))
    return by_tracker


def published_dates(
    media: Any, client_id: str, by_tracker: dict[str, list[str]]
) -> dict[str, float]:
    """When the Catalogues say these torrents were published, by lower-case infohash."""
    found: dict[str, float] = {}
    if not by_tracker:
        return found
    setup = media.setup(client_id)
    for tracker, hashes in by_tracker.items():
        found.update(media._site_store(setup, tracker).catalogue_published(hashes))
    return found


def entry_states(
    media: Any,
    client_id: str,
    entry: dict[str, Any],
    seasons: Iterable[int],
    *,
    now: float | None = None,
) -> dict[int, dict[str, Any]]:
    """`season_states` for a Tracker Series entry, reading the dates from the Catalogues."""
    seasons = list(seasons)
    releases = entry["releases"]
    published = published_dates(media, client_id, episode_hashes(releases, seasons))
    status = str((entry.get("meta") or {}).get("status") or "")
    return season_states(releases, seasons, published, now=now, status=status)


def entry_airing(
    media: Any, client_id: str, entry: dict[str, Any], *, now: float | None = None
) -> bool:
    releases = entry["releases"]
    published = published_dates(media, client_id, episode_hashes(releases, ()))
    status = str((entry.get("meta") or {}).get("status") or "")
    return is_airing(releases, published, now=now, status=status)


def infer_scope(asked: Iterable[int], known: Iterable[int]) -> str:
    """The scope of an ask made before it was stored: the whole series when every known season
    (at least two) is in it, impossible numbers aside; otherwise some seasons."""
    wanted, every = set(asked), set(known)
    return "series" if len(every) >= 2 and every <= wanted else "seasons"


def ask_keys(rows: list[dict[str, Any]], series_of: Any) -> dict[str, str]:
    """Each season row's ask key: the stored one, else Member + series + creation time within
    two seconds. `series_of(row)` gives the row's series id, or None for a row that is no season."""
    keys: dict[str, str] = {}
    legacy: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        series = series_of(row)
        if series is None:
            continue
        if row.get("ask_id"):
            keys[row["id"]] = row["ask_id"]
        else:
            legacy[(row["account"], series)].append(row)
    for group in legacy.values():
        group.sort(key=lambda r: (r["created"], r["id"]))
        head, previous = group[0], group[0]["created"]
        for row in group:
            if row["created"] - previous > SAME_ASK:
                head = row
            keys[row["id"]] = "legacy-" + head["id"]
            previous = row["created"]
    return keys
