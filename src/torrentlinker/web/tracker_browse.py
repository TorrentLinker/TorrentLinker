"""« Sur le tracker » (tracker_browse): the page's rows, its filtered grid and its search.

A Member sees the kinds their Permissions name, under the same rules as the Tracker Films and
Tracker Series pages; albums are the Owner's alone."""

from __future__ import annotations

from typing import Literal

from fastapi import FastAPI, HTTPException, Query, Request

from torrentlinker.accounts import OWNER_ACTOR, Permission
from torrentlinker.media_browser import start_films_index, start_series_index
from torrentlinker.tracker_browse import Filters
from torrentlinker.web.permissions import needs

Scope = Literal["all", "films", "series", "albums"]
Kind = Literal["films", "series", "albums"]
BROWSE = (Permission.FILMS, Permission.SERIES, Permission.ANIME)


def tracker_browse_routes(app: FastAPI, agent, target) -> None:
    media = agent.media

    def answered(work, request: Request, client_id: str, scope: str):
        """Run `work` for this visitor; the indexes that are behind catch up beside it."""
        chosen = target(request, client_id)
        who = getattr(request.state, "actor", None) or OWNER_ACTOR
        kinds = media.browse.kinds(who)
        if scope != "all" and scope not in kinds:
            raise HTTPException(404, "Not found.")
        if scope in ("all", "films") and "films" in kinds:
            start_films_index(agent, chosen)
        if scope in ("all", "series") and "series" in kinds:
            start_series_index(agent, chosen)
        return work(chosen, media.setup(chosen), who)

    @app.get("/api/media/explore")
    @needs(*BROWSE)
    def explore(request: Request, client_id: str = "", scope: Scope = "all") -> dict:
        return answered(
            lambda chosen, setup, who: media.browse.landing(chosen, setup, who, scope),
            request,
            client_id,
            scope,
        )

    @app.get("/api/media/explore/titles")
    @needs(*BROWSE)
    def titles(
        request: Request,
        kind: Kind,
        client_id: str = "",
        genre: str = Query("", max_length=60),
        year_from: int = Query(0, ge=0, le=3000),
        year_to: int = Query(0, ge=0, le=3000),
        language: Literal["", "fr", "vfq", "vostfr", "vo"] = "",
        quality: Literal["", "2160p", "1080p", "720p"] = "",
        rating: float = Query(0, ge=0, le=10),
        type: Literal["", "album", "ep", "single", "live", "compilation"] = "",
        format: Literal["", "FLAC", "MP3"] = "",
        person: str = Query("", max_length=120),
        absent: bool = False,
        sort: Literal["new", "shared", "rated", "year", "title"] = "shared",
        offset: int = Query(0, ge=0),
        limit: int = Query(60, ge=1, le=100),
    ) -> dict:
        filters = Filters(
            genre=genre,
            year_from=year_from,
            year_to=year_to,
            language=language,
            quality=quality,
            rating=rating,
            kind=type,
            format=format,
            person=person,
            absent=absent,
        )
        return answered(
            lambda chosen, setup, who: media.browse.grid(
                chosen, setup, who, kind, filters, sort, offset, limit
            ),
            request,
            client_id,
            kind,
        )

    @app.get("/api/media/explore/search")
    @needs(*BROWSE)
    def search(
        request: Request,
        client_id: str = "",
        q: str = Query(min_length=1, max_length=200),
        scope: Scope = "all",
        offset: int = Query(0, ge=0),
        limit: int = Query(24, ge=1, le=100),
    ) -> dict:
        return answered(
            lambda chosen, setup, who: media.browse.search(
                chosen, setup, who, scope, q, offset, limit
            ),
            request,
            client_id,
            scope,
        )

    @app.get("/api/media/explore/near")
    @needs(*BROWSE)
    def near(
        request: Request,
        client_id: str = "",
        q: str = Query(min_length=3, max_length=200),
        scope: Literal["all", "films", "series"] = "all",
    ) -> dict:
        return answered(
            lambda chosen, setup, who: media.browse.near(chosen, setup, who, scope, q),
            request,
            client_id,
            scope,
        )

    @app.get("/api/media/explore/artist")  # no declaration: the Owner's alone
    def artist(
        request: Request, name: str = Query(min_length=1, max_length=200), client_id: str = ""
    ) -> dict:
        chosen = target(request, client_id)
        return {
            "rows": media.browse.artist_albums(chosen, name),
            "loading": media.browse.albums() is None,
        }
