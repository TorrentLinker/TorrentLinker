"""A Member's Request names a TMDb title (ADR-0033): any film, or any series and its seasons.

A film's key is `tmdb-<id>`, as the Tracker Film index names it, so a Request for a film a
Catalogue holds is the same Request the film grid makes. A season's key is `tv-<id>:<season>`,
as a Tracker Series season is. A title no Catalogue holds is still a Request: it waits for the
Approver, who finds a release on any Indexer. The Member names a title, never a release.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Any
from uuid import uuid4

import httpx

from torrentlinker import age_ratings
from torrentlinker.accounts import Actor, Permission
from torrentlinker.member_requests import FilmAsk, Requests

TYPES = ("movie", "tv")
MAX_SEASONS = 50


def is_anime(raw: dict[str, Any]) -> bool:
    """A TMDb series that is animation made in Japan: the Anime Permission governs it, as it
    governs a Tracker Series c411 files under Anime (ADR-0030)."""
    animation = any(g.get("id") == 16 for g in raw.get("genres") or [] if isinstance(g, dict))
    japan = "JP" in (raw.get("origin_country") or []) or raw.get("original_language") == "ja"
    return animation and japan


class TitleRequests:
    def __init__(self, requests: Requests, media: Any) -> None:
        self.requests, self.media = requests, media

    def _tmdb(self) -> Any:
        key = self.media.agent.setup.secrets.get("tmdb-api-key") or ""
        if not key:
            raise ValueError("TMDb is not set up: ask the Owner to add a TMDb key.")
        return self.media.tmdb_client(key)

    def search(self, actor: Actor, query: str, media_type: str) -> list[dict[str, Any]]:
        """Search permitted titles. TMDb lists season numbers only in the series details."""
        if media_type not in TYPES:
            raise ValueError("Ask for a film or a series.")
        if not query.strip():
            return []
        tv = media_type == "tv"
        permitted = (Permission.SERIES, Permission.ANIME) if tv else (Permission.FILMS,)
        if not any(actor.holds(permission) for permission in permitted):
            return []
        client = self._tmdb()
        found = client.search_titles(query.strip()[:200], media_type)[:20]

        def result(row: dict[str, Any]) -> dict[str, Any] | None:
            tmdb_id = str(row["id"])
            if not self._may_see(actor, tmdb_id, media_type, client):
                return None
            title = {
                "tmdb_id": tmdb_id,
                "type": media_type,
                "title": str(row.get("name" if tv else "title") or ""),
                "year": str(row.get("first_air_date" if tv else "release_date") or "")[:4],
                "overview": str(row.get("overview") or ""),
                "poster": str(row.get("poster_path") or ""),
            }
            if not tv:
                return title
            try:
                info = client.details(tmdb_id, "tv")
            except httpx.HTTPStatusError as error:
                if error.response.status_code == 404:
                    return None  # TMDb search can still list a removed title
                raise
            if not info or not actor.holds(
                Permission.ANIME if is_anime(info.raw) else Permission.SERIES
            ):
                return None
            seasons = sorted(self._season_numbers(info.raw))
            return {**title, "seasons": len(seasons), "season_numbers": seasons}

        if not tv and actor.age_limit is None:
            return [title for row in found if (title := result(row)) is not None]
        with ThreadPoolExecutor(max_workers=4) as pool:
            return [title for title in pool.map(result, found) if title is not None]

    @staticmethod
    def _season_numbers(raw: dict[str, Any]) -> set[int]:
        return {
            int(number)
            for season in raw.get("seasons") or []
            if isinstance(season, dict)
            and (number := str(season.get("season_number", ""))).isascii()
            and number.isdigit()
            and int(number) > 0
        }

    def _info(self, tmdb_id: str, media_type: str):
        if not tmdb_id.isdigit() or media_type not in TYPES:
            raise ValueError("Give a TMDb number and say if it is a film or a series.")
        try:
            info = self._tmdb().details(tmdb_id, media_type)
        except ValueError:
            raise
        except Exception:  # noqa: BLE001 - TMDb not answering, or not knowing the number
            info = None
        if info is None or not info.title:
            raise KeyError(tmdb_id)
        return info

    def series_permission(self, tmdb_id: str) -> Permission:
        """The Permission a Member needs for a series: Anime for a Japanese animation, else
        Series. KeyError when TMDb does not know it."""
        info = self._info(tmdb_id, "tv")
        return Permission.ANIME if is_anime(info.raw) else Permission.SERIES

    def _may_see(self, actor: Actor, tmdb_id: str, media_type: str, client: Any = None) -> bool:
        """Under an Age Rating limit a title without a known rating stays hidden (ADR-0028)."""
        if actor.age_limit is None:
            return True
        try:
            tmdb = client or self._tmdb()
            found = age_ratings.from_tmdb(tmdb.certifications(tmdb_id, media_type))
        except Exception:  # noqa: BLE001
            return False
        rank = age_ratings.rank(found.rating) if found else None
        return rank is not None and rank <= actor.age_limit

    def ask(
        self,
        actor: Actor,
        tmdb_id: str,
        media_type: str,
        seasons: list[int] | None = None,
        *,
        source_record: tuple[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        """One Request for a film, or one per chosen season of a series. KeyError when TMDb
        does not know the title or the Member may not see it; CapReached or ValueError when a
        cap or an earlier Request refuses."""
        if not actor.holds(Permission.REQUEST):
            raise PermissionError("Your account does not have the Permission for this.")
        info = self._info(tmdb_id, media_type)
        need = (
            (Permission.ANIME if is_anime(info.raw) else Permission.SERIES)
            if media_type == "tv"
            else Permission.FILMS
        )
        if not actor.holds(need):
            raise PermissionError("Your account does not have the Permission for this.")
        if not self._may_see(actor, tmdb_id, media_type):
            raise KeyError(tmdb_id)
        if media_type == "movie":
            return [
                self.requests.ask_film(
                    actor.account,
                    FilmAsk(f"tmdb-{info.id}", info.title, info.year, 0),
                    source_record=source_record,
                )
            ]
        known = self._season_numbers(info.raw)
        chosen = sorted(set(seasons or ()))
        if not chosen or len(chosen) > MAX_SEASONS or not set(chosen) <= known:
            raise ValueError("Choose seasons of this series.")
        made: list[dict[str, Any]] = []
        ask_id, scope = uuid4().hex, "series" if known <= set(chosen) else "seasons"
        for n in chosen:
            try:
                made.append(
                    self.requests.ask_film(
                        actor.account,
                        FilmAsk(
                            f"tv-{info.id}:{n}",
                            f"{info.title} · saison {n}",
                            info.year,
                            0,
                            ask_id,
                            scope,
                        ),
                        source_record=source_record,
                    )
                )
            except ValueError:  # a cap, or an earlier Request for this season
                if not made:
                    raise
                break  # the seasons asked so far stand
        return made
