"""What Médias shows of the Tracker Series index (ADR-0030, #215, #218, #219).

The Séries tab gets a "Sur le tracker" row and a "Tout voir" page by genre; its Animés and OAV
chips narrow them to anime series and OAV. A series panel lists its seasons (a full pack,
episodes only, covered by an Intégrale, or none) and their episodes. A Member never sees a
release; the Owner sees every one.
A series fully in the Library is hidden from Members, a partly owned one stays with its owned
seasons marked, and the Age Rating rule is the films': a series without a rating stays hidden
under a limit.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Callable
from typing import Any

from torrentlinker import age_ratings
from torrentlinker.accounts import Permission
from torrentlinker.library_series import title_names
from torrentlinker.media_tracker import plain

PAGE = 60


def _library_series(media: Any, client_id: str, with_episodes: bool) -> tuple[dict, dict, dict]:
    """Read the library once per catalogue page. Members only need season ownership. The third
    answer says, per library key, whether the Library calls that series anime (only for a series
    whose anime-ness the Library has decided: c411's details, or a folder named Anime)."""
    from torrentlinker.media import is_anime

    # The reader connection, not the lock: this reads every series file of the library, and the
    # lock kept the pages' own small reads (ratings, cards) waiting behind it.
    with media.reading() as db:
        rows = db.execute(
            "SELECT body, path FROM media_items WHERE client=?"
            " AND json_extract(body, '$.series') <> ''"
            " AND json_extract(body, '$.kind')='video'",
            (client_id,),
        ).fetchall()
    seasons: dict[str, set[int]] = {}
    episodes: dict = {}
    anime: dict[str, bool] = {}
    for text, path in rows:
        item = json.loads(text)
        flag = is_anime(item, path)
        decided = item.get("anime") is not None or flag
        season = item.get("season")
        tmdb = str(item.get("tmdb_id") or "")
        title = plain(item["series"])
        for key in (f"tmdb:{tmdb}" if tmdb else "", title):
            if not key:
                continue
            seasons.setdefault(key, set()).add(int(season) if str(season).isdigit() else 1)
            if decided:
                anime[key] = anime.get(key, False) or flag
            if with_episodes:
                identity = (tmdb, str(item.get("year") or ""))
                numbers = item.get("episode_numbers") or [item.get("episode")]
                episodes.setdefault(key, {}).setdefault(identity, []).extend(
                    (season, number) for number in numbers
                )
    return seasons, episodes, anime


def library_keys(entry: dict[str, Any]) -> list[str]:
    """The Library keys a tracker entry can be found under: its TMDb id, then every name it goes
    by (title, original title, the spellings of its releases, the halves of "A : B")."""
    meta = entry.get("meta") or {}
    names = [entry["title"], meta.get("title"), meta.get("original_title")]
    names += [r.get("title") for r in entry.get("releases") or ()]
    keys = {plain(n) for n in title_names(*(n for n in names if n))} | {plain(entry["title"])}
    tmdb = str(entry.get("tmdb") or "")
    return ([f"tmdb:{tmdb}"] if tmdb else []) + sorted(k for k in keys if k)


def owned_seasons(media: Any, client_id: str) -> dict[str, set[int]]:
    return _library_series(media, client_id, False)[0]


def entry_anime(entry: dict[str, Any], library_anime: dict[str, bool]) -> bool:
    """Whether a tracker series is Japanese animation, by the rule the Library uses (Animation
    genre and Japan, c411's keyword). In order: what the Library says of the same series;
    TMDb's genres and original language (the index keeps no country, Japanese as the original
    language stands for it); c411's genres, where no Animation genre means no anime. Only when
    none of those is known does c411's category decide (5070 "Animation série" is kind anime):
    The Simpsons sit in that category and are not anime."""
    held = [library_anime[key] for key in library_keys(entry) if key in library_anime]
    if held:
        return any(held)
    meta = entry.get("meta") or {}
    genres = json.loads(meta["genres"]) if meta.get("genres") else []
    language = meta.get("original_language") if entry.get("tmdb") else None
    if genres and language:
        return "Animation" in genres and language == "ja"
    if genres and "Animation" not in genres:
        return False
    return entry["kind"] == "anime"


def entry_oav(entry: dict[str, Any]) -> bool:
    """Whether one of the series' releases is named as an OAV (OAV, OVA or OAD)."""
    from pathlib import Path

    from torrentlinker.media import anime_episode

    return any((found := anime_episode(Path(r["name"]))) and found[1] for r in entry["releases"])


def series_kind(entry: dict[str, Any], anime: bool) -> str:
    """The kind a card carries: anime by the Library's rule, not by c411's category."""
    if anime:
        return "anime"
    return "documentary" if entry["kind"] == "documentary" else "series"


def missing_episodes(
    entry: dict, library: dict, unique_title: bool, seasons: dict
) -> dict[int, list[int]]:
    tmdb = str(entry["tmdb"] or "")
    year = str((entry.get("meta") or {}).get("year") or "")
    candidates: dict = {}
    for key in library_keys(entry):
        for identity, found in library.get(key, {}).items():
            candidates.setdefault(identity, [])
            candidates[identity] += [e for e in found if e not in candidates[identity]]
    if not candidates:
        return {}
    ids = {i for i, y in candidates if i and (not year or not y or y == year)}
    years = {y for _, y in candidates if y}
    if not tmdb and len(ids) > 1:
        return {}
    held: dict[int, set] = {}
    for (local_id, local_year), episodes in candidates.items():
        if tmdb and local_id:
            if tmdb != local_id:
                continue
        elif local_year and year:
            if local_year != year:
                continue
        elif not unique_title or len(ids) > 1 or len(years) > 1:
            continue
        for season, number in episodes:
            if not str(season).isdigit():
                return {}
            held.setdefault(int(season), set()).add(int(number) if str(number).isdigit() else None)
    if not held:
        return {}
    missing: dict[int, set[int]] = {}
    packed: set[int] = set()
    for release in entry["releases"]:
        if release["seeders"] <= 0:
            continue
        if release["pack"] in {"season", "complete"}:
            if release["pack"] == "complete" and not release["seasons"]:
                packed.update(seasons)
            else:
                packed.update(release["seasons"])
            continue
        season, episode = release["season"], release["episode"]
        if (
            release["pack"] == "episode"
            and episode > 0
            and season in held
            and None not in held[season]
            and episode not in held[season]
        ):
            missing.setdefault(season, set()).add(episode)
    for n in packed & held.keys() & seasons.keys():
        if None in held[n]:
            continue
        expected = set(seasons[n]["episodes"]) or set(range(1, seasons[n]["count"] + 1))
        absent = expected - held[n]
        if absent:
            missing.setdefault(n, set()).update(absent)
    return {n: sorted(numbers) for n, numbers in missing.items()}


def _owned(entry: dict[str, Any], library: dict[str, set[int]]) -> set[int]:
    return set().union(*(library.get(key, set()) for key in library_keys(entry)))


def _seasons(media: Any, tmdb: str) -> dict[int, dict[str, Any]]:
    if not tmdb:
        return {}
    with media.lock:
        seasons = media.db.execute(
            "SELECT season, name, episodes FROM series_season WHERE tmdb=? AND season>0", (tmdb,)
        ).fetchall()
        episodes = media.db.execute(
            "SELECT season, episode, title, overview FROM series_episode WHERE tmdb=?", (tmdb,)
        ).fetchall()
    found = {
        r["season"]: {"n": r["season"], "name": r["name"], "count": r["episodes"], "episodes": {}}
        for r in seasons
    }
    for r in episodes:
        if r["season"] in found:
            found[r["season"]]["episodes"][r["episode"]] = {
                "title": r["title"],
                "overview": r["overview"],
            }
    return found


def _entry_seasons(media: Any, entry: dict[str, Any]) -> dict[int, dict[str, Any]]:
    """TMDb's seasons and episodes; for a series TMDb does not know (yet), the seasons its
    releases name, without episode titles."""
    found = _seasons(media, entry["tmdb"])
    if found:
        return found
    return {
        n: {"n": n, "name": f"Saison {n}", "count": held["episode_count"], "episodes": {}}
        for n, held in sorted(entry["coverage"].items())
    }


def _card(
    entry: dict[str, Any], owned: set[int], seasons: int, anime: bool | None = None
) -> dict[str, Any]:
    anime = entry["kind"] == "anime" if anime is None else anime
    meta = entry["meta"] or {}
    return {
        "id": "tseries-" + entry["id"], "kind": "video", "tseries": entry["id"],
        **(json.loads(meta["credits"]) if not entry["tmdb"] and meta.get("credits") else {}),
        "title": entry["title"], "year": meta.get("year") or "",
        "age_rating": {"rating": meta["rating"], "source": "tmdb", "by": "", "suggestion": None}
        if meta.get("rating") else None,
        "genre": ", ".join(json.loads(meta["genres"])) if meta.get("genres") else "",
        "description": meta.get("overview") or "", "duration": 0,
        "artwork_url": "tracker" if meta.get("poster") else "", "available": True,
        "identified": bool(entry["tmdb"] or entry["c411"]),
        "in_library": bool(seasons) and len(owned) >= seasons,
        "owned_seasons": sorted(owned), "series_kind": series_kind(entry, anime),
        "anime": anime, "oav": entry_oav(entry),
    }  # fmt: skip


def may_see(entry: dict[str, Any], owned: set[int], seasons: int, actor: Any) -> bool:
    if actor.owner:
        return True
    if not (entry["tmdb"] or entry["c411"]) or (seasons and len(owned) >= seasons):
        return False  # unidentified, or fully in the Library
    rank = age_ratings.rank((entry["meta"] or {}).get("rating"))
    return actor.age_limit is None or (rank is not None and rank <= actor.age_limit)


def catalogue(
    media: Any, client_id: str, actor: Any, anime: bool | None = None, oav: bool | None = None
) -> list[dict[str, Any]]:
    """The series cards the actor sees (documentaries included), narrowed by the Animés and OAV
    chips when set. The Anime Permission is a content filter: an anime series is hidden from a
    Member without it, and any other series from a Member without the Series Permission."""
    library, episodes, library_anime = _library_series(media, client_id, actor.owner)
    index = media.series_index()
    names = Counter(plain(e["title"]) for e in index) if actor.owner else {}
    cards = []
    for entry in index:
        is_anime = entry_anime(entry, library_anime)
        if (anime is not None and is_anime != bool(anime)) or (
            oav is not None and entry_oav(entry) != bool(oav)
        ):
            continue
        if not actor.owner and not actor.holds(Permission.ANIME if is_anime else Permission.SERIES):
            continue
        owned = _owned(entry, library)
        seasons = _entry_seasons(media, entry)
        count = len(seasons)
        if may_see(entry, owned, count, actor):
            card = _card(entry, owned, count, is_anime)
            if owned and episodes:
                missing = missing_episodes(
                    entry, episodes, names[plain(entry["title"])] == 1, seasons
                )
                if missing:
                    card.update(
                        in_library=False, missing_episode_count=sum(map(len, missing.values()))
                    )
            cards.append({**card, "_seeders": _seeders(entry), "_published": 0})
    return cards


def _seeders(entry: dict[str, Any]) -> int:
    return max((r["seeders"] for r in entry["releases"]), default=0)


SORTS: dict[str, Callable[[dict[str, Any]], Any]] = {
    "recommended": lambda c: (
        not c.get("missing_episode_count"),
        -c["_seeders"],
        plain(c["title"]),
    ),
    "new": lambda c: (-c["_published"], plain(c["title"])),
    "shared": lambda c: (-c["_seeders"], plain(c["title"])),
    "year": lambda c: (-int(c["year"] or 0), plain(c["title"])),
    "title": lambda c: plain(c["title"]),
}


def _public(card: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in card.items() if not k.startswith("_")}


def grid(
    cards: list[dict[str, Any]], genres: list[str], sort: str, q: str, offset: int, limit: int
) -> dict[str, Any]:
    wanted = {plain(g) for g in genres}
    needle = plain(q)
    found = [
        c for c in cards
        if (not wanted or wanted <= {plain(g) for g in c["genre"].split(", ")})
        and (not needle or needle in plain(c["title"]))
    ]  # fmt: skip
    found.sort(key=SORTS.get(sort, SORTS["new"]))
    more = offset + limit < len(found)
    names = sorted({g for c in cards for g in c["genre"].split(", ") if g}, key=plain)
    return {
        "rows": [_public(c) for c in found[offset : offset + limit]], "total": len(found),
        "has_more": more, "next_offset": offset + limit if more else None,
        "filters": {"genres": names},
    }  # fmt: skip


def landing(cards: list[dict[str, Any]], limit: int = 20) -> dict[str, Any]:
    """The row on the tab ("Sur le tracker") and one row per genre for the "Tout voir" page."""
    rows = []
    # The default tracker shelf prioritises series the owner can continue. Explicit
    # grid sorts and genre shelves keep their own ordering.
    first = grid(cards, [], "recommended", "", 0, limit)
    if first["rows"]:
        rows.append({**first, "key": "tracker", "title": "", "filters": {"tracker": "series"}})
    genres: dict[str, int] = {}
    for card in cards:
        for genre in filter(None, card["genre"].split(", ")):
            genres[genre] = genres.get(genre, 0) + 1
    for genre in sorted(genres, key=lambda g: (-genres[g], g)):
        page = grid(cards, [genre], "shared", "", 0, limit)
        rows.append(
            {
                "key": "genre",
                "title": genre,
                "filters": {"tracker": "series", "genre": genre},
                **page,
            }
        )
    return {"rows": rows}


def detail(
    media: Any,
    client_id: str,
    identifier: str,
    actor: Any,
    scorer: Callable[..., Any] | None = None,
    library: tuple[dict, dict, dict] | None = None,
) -> dict[str, Any]:
    """The series panel: its seasons, with what the Trackers hold and what the Library has.
    The Owner also gets the releases of each season and episode. `library` is a
    `_library_series` already read."""
    from torrentlinker.tracker_series import coverage

    index = media.series_index()
    entry = next((e for e in index if e["id"] == identifier), None)
    if entry is None:
        raise KeyError(identifier)
    held_seasons, episodes, library_anime = library or _library_series(
        media, client_id, actor.owner
    )
    owned = _owned(entry, held_seasons)
    seasons = _entry_seasons(media, entry)
    is_anime = entry_anime(entry, library_anime)
    if not may_see(entry, owned, len(seasons), actor):
        raise KeyError(identifier)
    cover = coverage(
        entry["releases"], {n: s["count"] for n, s in seasons.items()},
        {n: set(s["episodes"]) for n, s in seasons.items()},
    )  # fmt: skip
    missing = (
        missing_episodes(
            entry,
            episodes,
            sum(plain(e["title"]) == plain(entry["title"]) for e in index) == 1,
            seasons,
        )
        if actor.owner and owned
        else {}
    )
    out = []
    for n, season in sorted(seasons.items()):
        held = cover.get(n, {"state": "none", "episodes": set()})
        on_tracker = (
            set(season["episodes"]) if held["state"] in {"pack", "complete"} else held["episodes"]
        )
        row = {
            "n": n, "name": season["name"], "count": season["count"], "state": held["state"],
            "owned": n in owned,
            # A Member asks for a season with a full pack (or an Intégrale), never for episodes.
            "askable": n not in owned and held["state"] in {"pack", "complete"},
            "episodes": [
                {"n": e, "title": v["title"], "overview": v["overview"],
                 "on_tracker": e in on_tracker}
                for e, v in sorted(season["episodes"].items())
            ],
        }  # fmt: skip
        if actor.owner:
            row["releases"] = _releases(entry, n, scorer)
            if n in missing:
                row["missing_episodes"] = missing[n]
        out.append(row)
    return {
        **_card(entry, owned, len(seasons), is_anime),
        **(
            {"in_library": False, "missing_episode_count": sum(map(len, missing.values()))}
            if missing
            else {}
        ),
        "seasons": out,
        "status": (entry["meta"] or {}).get("status") or "",
        **({"tmdb": str(entry["tmdb"] or "")} if actor.owner else {}),  # the Owner follows by it
    }


def _releases(
    entry: dict[str, Any], season: int, scorer: Callable[..., Any] | None = None
) -> list[dict[str, Any]]:
    """The Owner's view of a season: its packs, the Intégrales that cover it and its episodes."""
    found = []
    for r in entry["releases"]:
        pack = r["pack"]
        if pack == "season" and season in r["seasons"]:
            kind = "season"
        elif pack == "complete" and (not r["seasons"] or season in r["seasons"]):
            kind = "integrale"
        elif pack == "episode" and r["season"] == season:
            kind = "episode"
        else:
            continue
        found.append(
            {"hash": r["infohash"], "name": r["name"], "size": r["size"], "seeders": r["seeders"],
             "tracker": r["tracker"], "kind": kind, "episode": r["episode"],
             "category": r.get("category"), "covers": r["seasons"],
             **(scorer(r) if scorer else {})}
        )  # fmt: skip
    return sorted(found, key=lambda x: (x["kind"], x["episode"], -x["seeders"]))


def _scores(
    entry: dict[str, Any], scorer: Callable[[dict[str, Any]], dict[str, Any]] | None
) -> dict:
    return {
        r["infohash"]: ((scorer(r) if scorer else {}).get("score") or 0) for r in entry["releases"]
    }


def preselect(
    entry: dict[str, Any],
    seasons: list[int],
    scorer: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    order: list[str] | None = None,
    season_count: int = 0,
    *,
    quote_only: bool = False,
) -> dict[str, Any]:
    """What the Approver gets pre-selected for these asked seasons: the best season pack of
    each (ReleaseScore, then Tracker order, then seeders: ADR-0025), or an Intégrale instead when
    it covers them all, scores better than their packs, and the asked seasons make up at least
    half of it (ADR-0030)."""
    scores, order = _scores(entry, scorer), order or []

    def best(found: list[dict[str, Any]]) -> dict[str, Any] | None:
        ranked = sorted(
            found,
            key=lambda r: (
                -scores[r["infohash"]],
                order.index(r["tracker"]) if r["tracker"] in order else len(order),
                -r["seeders"],
            ),
        )
        return ranked[0] if ranked else None

    packs = {
        n: best([r for r in entry["releases"] if r["pack"] == "season" and n in r["seasons"]])
        for n in seasons
    }
    covering = [
        r for r in entry["releases"]
        if r["pack"] == "complete" and (not r["seasons"] or set(seasons) <= set(r["seasons"]))
    ]  # fmt: skip
    integrale = best(covering)
    if integrale is not None and seasons:
        have = [scores[p["infohash"]] for p in packs.values() if p]
        average = sum(have) / len(have) if have else 0
        total = len(integrale["seasons"]) or season_count or len(seasons)
        if (None in packs.values() or scores[integrale["infohash"]] > average) and (
            len(seasons) * 2 >= total
        ):
            return {
                "integrale": True, "hashes": [integrale["infohash"]], "size": integrale["size"],
                "per_season": {n: integrale for n in seasons},
            }  # fmt: skip
    # A manual-only pack still needs a byte quote when the member asks.
    if quote_only:
        for season in seasons:
            if packs[season] is None:
                packs[season] = best(
                    [
                        r
                        for r in entry["releases"]
                        if r["pack"] == "complete" and (not r["seasons"] or season in r["seasons"])
                    ]
                )
    chosen = {p["infohash"]: p for p in packs.values() if p}
    return {
        "integrale": len(chosen) == 1 and next(iter(chosen.values()))["pack"] == "complete",
        "hashes": list(chosen),
        "size": sum(p["size"] for p in chosen.values()),
        "per_season": packs,
    }


def quote(media: Any, client_id: str, identifier: str, seasons: list[int], actor: Any) -> dict:
    """The size an ask for these seasons would count, and whether an Intégrale is behind it."""
    panel = detail(media, client_id, identifier, actor)
    entry = next(e for e in media.series_index() if e["id"] == identifier)
    askable = {s["n"] for s in panel["seasons"] if s["askable"]}
    chosen = sorted(set(seasons) & askable)
    scorer = media.series_score(client_id)
    found = preselect(
        entry, chosen, scorer, media.series_order(client_id), len(panel["seasons"]), quote_only=True
    )
    return {"seasons": chosen, "size": found["size"], "integrale": found["integrale"]}


SERIES_FILM = re.compile(r"^((?:tv|title|release)-[0-9a-f]+):(\d+)$")


def split_key(film: str | None) -> tuple[str, int] | None:
    """A season Request's key is its series and season: `tv-95396:2`."""
    found = SERIES_FILM.match(film or "")
    return (found.group(1), int(found.group(2))) if found else None


def approver_choices(
    media: Any, client_id: str, key: str, pending: list[int], scorer: Any, order: list[str]
) -> dict[str, Any] | None:
    """What the Approver sees for a season Request: the packs and Intégrales covering the
    season, and the pre-selected one, chosen for every season pending together."""
    parsed = split_key(key)
    entry = next((e for e in media.series_index() if parsed and e["id"] == parsed[0]), None)
    if entry is None or parsed is None:
        return None
    season = parsed[1]
    count = len(_entry_seasons(media, entry))
    chosen = preselect(entry, sorted({*pending, season}), scorer, order, count)
    pick = chosen["per_season"].get(season)
    found = []
    for r in _releases(entry, season, scorer):
        if r["kind"] != "episode":
            if not r["covers"]:
                r["covers"] = sorted({*pending, season})
            found.append(r)
    return {
        "catalogue": _card(entry, set(), count), "releases": found,
        "preselected": pick["infohash"] if pick else "",
        "series_id": entry["id"], "season": season,
    }  # fmt: skip
