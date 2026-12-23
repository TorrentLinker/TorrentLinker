"""The music lookup (#46): its settings, the albums to check, an album's full tracklist.

Settings, choices and searches are the Owner's alone (no declaration): they send requests to
MusicBrainz and Discogs. A Member sees the tracklist of an album they may see."""

from __future__ import annotations

from fastapi import FastAPI, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from torrentlinker.accounts import OWNER_ACTOR, WATCH
from torrentlinker.music_lookup import MusicLookup
from torrentlinker.musicbrainz import Busy
from torrentlinker.web.permissions import needs

GONE = "This album is no longer in the library."


class LookupSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    on: bool | None = None
    ignored: list[str] | None = Field(default=None, max_length=100)
    discogs_token: str | None = Field(default=None, max_length=200)


class LookupPause(BaseModel):
    model_config = ConfigDict(extra="forbid")
    paused: bool


class LookupItem(BaseModel):
    """`client_id` comes with every request of the Médias page; an album is the same for all."""

    model_config = ConfigDict(extra="forbid")
    id: str = Field(max_length=40)
    client_id: str = ""


class LookupChoice(LookupItem):
    choice: str | None = Field(default=None, max_length=40)


class LookupSearch(LookupItem):
    query: str = Field(min_length=1, max_length=200)


def music_routes(app: FastAPI, media) -> MusicLookup:
    lookup = MusicLookup(media)
    media.album_totals = lookup.totals

    def answered(work):
        try:
            return work()
        except KeyError:
            raise HTTPException(404, GONE) from None
        except Busy as error:
            raise HTTPException(503, f"{error} Try again in a moment.") from error
        except ValueError as error:
            raise HTTPException(422, str(error)) from error

    @app.get("/api/music/lookup")  # no declaration: the Owner's alone
    def status() -> dict:
        return lookup.status()

    @app.post("/api/music/lookup")  # no declaration: the Owner's alone
    def save(body: LookupSettings) -> dict:
        def work() -> dict:
            if body.discogs_token is not None:
                lookup.save_token(body.discogs_token)
            changes = body.model_dump(exclude_none=True, exclude={"discogs_token"})
            if changes:
                lookup.save_config(**changes)
            return lookup.status()

        return answered(work)

    @app.post("/api/music/lookup/pause")  # no declaration: the Owner's alone
    def pause(body: LookupPause) -> dict:
        lookup.save_config(paused=body.paused)
        return lookup.status()

    @app.get("/api/music/lookup/check")  # no declaration: the Owner's alone
    def to_check() -> dict:
        return {"albums": lookup.to_check()}

    @app.get("/api/music/lookup/check/{identifier}")  # no declaration: the Owner's alone
    def possible(identifier: str) -> dict:
        return answered(lambda: lookup.possible(identifier))

    @app.post("/api/music/lookup/choose")  # no declaration: the Owner's alone
    def choose(body: LookupChoice) -> dict:
        def work() -> dict:
            lookup.choose(body.id, body.choice)
            return lookup.status()

        return answered(work)

    @app.post("/api/music/lookup/search")  # no declaration: the Owner's alone
    def search(body: LookupSearch) -> dict:
        return {"candidates": answered(lambda: lookup.find(body.id, body.query))}

    @app.post("/api/music/lookup/reopen")  # no declaration: the Owner's alone
    def reopen(body: LookupItem) -> dict:
        return {"id": answered(lambda: lookup.reopen(body.id))}

    @app.get("/api/music/lookup/picture/{key}")  # no declaration: the Owner's alone
    def picture(key: str) -> Response:
        try:
            data = lookup.picture(key)
        except KeyError:
            raise HTTPException(404, "No picture.") from None
        return Response(data, media_type="image/jpeg", headers={"Cache-Control": "max-age=3600"})

    @app.get("/api/music/albums/{item}")
    @needs(*WATCH)
    def tracklist(item: str, request: Request) -> dict:
        try:
            media.visible_all([item], getattr(request.state, "actor", None) or OWNER_ACTOR)
        except (KeyError, ValueError):
            raise HTTPException(404, GONE) from None
        return lookup.tracklist(item)

    return lookup
