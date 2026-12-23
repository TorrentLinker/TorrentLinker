"""Authenticated media adapters. Playback bytes remain under existing storage roots.

A Member sees only what is visible to them (ADR-0022): every route naming an item answers
404 for a hidden one, as for a missing one, and their `client_id` is ignored: the server
reads the client that holds the item. Progress, playlists and sessions are the actor's.
"""

from __future__ import annotations

import hashlib
import mimetypes
from typing import Annotated, Any, Literal

from fastapi import HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from torrentlinker.accounts import OWNER_ACTOR, WATCH, Actor, Permission
from torrentlinker.media import VIDEO
from torrentlinker.media_browser import films_revision, start_films_index, start_series_index
from torrentlinker.web.permissions import needs

mimetypes.add_type("audio/mp4", ".m4b")  # an audiobook plays in the audio player (#271)

NOT_FOUND = "Media item not found."


class MediaClient(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_id: str = ""


class VideoProcessing(MediaClient):
    enabled: list[str] = Field(max_length=32)


class FinRuleBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    use_time: bool = True
    hours: float = Field(default=168.0, gt=0, le=24 * 3650)
    use_ratio: bool = True
    ratio: float = Field(default=1.0, gt=0, le=1000)
    combine: Literal["any", "all"] = "any"


class TrackerDownload(MediaClient):
    """Télécharger on a better version: replace the library film, optionally after the
    "Fin du partage" rule (Owner only, ignored for a Member)."""

    replace: bool = False
    wait: bool = False
    rule: FinRuleBody = FinRuleBody()


class SessionOpen(MediaClient):
    platform: Literal["web", "desktop"] = "web"


class SessionUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(max_length=100)
    report: dict[str, Any] | None = None
    action: str = Field(default="", max_length=30)
    media_ids: list[str] | None = Field(default=None, max_length=1000)
    index: int | None = Field(default=None, ge=0, le=1000)
    position: float | None = Field(default=None, ge=0, le=8640000)
    volume: float | None = Field(default=None, ge=0, le=1)
    shuffle: bool | None = None
    repeat: Literal["off", "one", "all"] | None = None
    context: dict[str, Any] | None = None
    command_ack: int | None = Field(default=None, ge=0)
    kind: Literal["audio", "subtitle"] | None = None
    track_id: str | None = Field(default=None, max_length=128)
    source_token: str | None = Field(default=None, max_length=128)


class PlaylistRules(BaseModel):
    """What makes a playlist automatic; music_shelf.checked_rules reads each rule."""

    match: Literal["all", "any"] = "all"
    limit: int = Field(default=0, ge=0, le=1000)
    rules: list[dict[str, str]] = Field(min_length=1, max_length=20)


class PlaylistMatch(MediaClient):
    rules: PlaylistRules


class PlaylistExport(MediaClient):
    media_ids: list[str] = Field(max_length=1000)


class PlaylistImport(MediaClient):
    text: str = Field(max_length=2_000_000)


class Favourite(MediaClient):
    kind: Literal["track", "album"]
    id: str = Field(min_length=1, max_length=64)
    on: bool


class PlaylistSave(MediaClient):
    id: str = ""
    name: str = Field(min_length=1, max_length=100)
    media_ids: list[str] = Field(max_length=1000)
    description: str | None = Field(default=None, max_length=1000)
    rules: PlaylistRules | None = None
    sort: str | None = Field(default=None, max_length=20)


class Watched(MediaClient):
    watched: bool


class SeasonWatched(Watched):
    season: int = Field(ge=0, le=99)


class AgeRating(MediaClient):
    rating: Literal["TP", "10", "12", "16", "18"]


class FilmRematch(MediaClient):
    tmdb: str = Field(pattern=r"^\d{1,9}$")


class SeriesSeasons(MediaClient):
    seasons: list[int] = Field(max_length=100)


class FilmFocus(MediaClient):
    films: list[Annotated[str, Field(max_length=80)]] = Field(max_length=200)


class MediaChat(BaseModel):
    token: str = Field(max_length=100)
    conversation_id: str = Field(default="", max_length=64)
    new: bool = False


def media_routes(app, agent, assistant):
    from torrentlinker.media_conversion import Conversions

    media = agent.media
    conversions = app.state.media_conversions = Conversions(devices=media.video_devices)

    def transcoding(account: str, viewer: str, item: str) -> float | None:
        """The bitrate of the conversion this player is fed from, None when it gets the file."""
        for key, job in list(conversions.jobs.items()):
            if key[0] == account and key[1] == viewer and key[3] == item:
                return job.bitrate
        return None

    media.transcoding = transcoding  # type: ignore[method-assign]

    @app.get("/api/media/video-processing")
    def video_processing():
        return media.video_processing()

    @app.post("/api/media/video-processing")
    def set_video_processing(body: VideoProcessing):
        try:
            return media.video_processing(body.enabled)
        except ValueError as error:
            raise HTTPException(422, str(error)) from None

    def client(value):
        return value or agent.setup.settings.default_client_id

    def actor(request: Request) -> Actor:
        return getattr(request.state, "actor", OWNER_ACTOR)

    def who(request: Request) -> dict:
        found = actor(request)
        return {"account": found.account, "viewer": found.viewer}

    def target(request: Request, value: str, identifier: str = "") -> str:
        """The Owner's chosen client; for a Member, the one holding the item, else the
        default one."""
        if actor(request).owner:
            return client(value)
        held = media.holder(identifier) if identifier else None
        return held or agent.setup.settings.default_client_id

    def item(request: Request, value: str, identifier: str) -> str:
        """The client of an item the actor sees. A hidden item is missing to them."""
        found, chosen = actor(request), target(request, value, identifier)
        if not found.owner:
            try:
                media.visible(chosen, identifier, found)
            except KeyError:
                raise HTTPException(404, NOT_FOUND) from None
        return chosen

    def preview(request: Request, value: str, preview_id: str) -> str:
        """The client of a preview: a Member reaches only their own, of an item they see."""
        found = actor(request)
        if found.owner:
            return client(value)
        opened = media.preview_owner(preview_id)
        if opened is None or opened[2] != found.account:
            raise HTTPException(404, "Preview expired. Select Preview downloaded portion again.")
        return item(request, opened[0], opened[1])

    def limit(request: Request) -> int | None:
        """The tallest playback this actor may watch; None for no limit."""
        return actor(request).max_quality

    def too_tall() -> HTTPException:
        return HTTPException(403, "Your account limits playback quality. Choose a lower quality.")

    def watchable(request: Request, media_ids) -> None:
        identifiers = [str(identifier) for identifier in media_ids or ()]
        found = actor(request)
        if found.owner:
            for identifier in identifiers:
                item(request, "", identifier)
            return
        try:
            media.visible_all(identifiers, found)
        except KeyError:
            raise HTTPException(404, NOT_FOUND) from None

    def edits_ratings(request: Request) -> bool:
        actor = getattr(request.state, "actor", None)
        return actor is not None and actor.holds(Permission.EDIT_RATINGS)

    def setter(request: Request) -> dict:
        actor = request.state.actor
        return {
            "setter": actor.account,
            "name": request.app.state.accounts.display_name(actor.account),
        }

    @app.get("/api/prerolls")
    def preroll_state():
        from torrentlinker.preroll_workspace import PrerollWorkspace

        state = PrerollWorkspace(agent.setup, media=media).request("state")
        accounts = app.state.accounts
        state["accounts"] = [{"id": "owner", "name": "Owner"}] + [
            {"id": row["id"], "name": row["name"]} for row in accounts.members()
        ]
        state["viewers"] = [
            {"id": row["id"], "name": row["name"]}
            for account in state["accounts"]
            for row in accounts.profiles(account["id"])
            if row["id"]
        ]
        return state

    @app.post("/api/prerolls/{operation}")
    def preroll_operation(operation: str, body: dict):
        from torrentlinker.preroll_workspace import PrerollWorkspace

        return PrerollWorkspace(agent.setup, media=media).request(operation, body)

    @app.get("/api/studio/exports/{filename}")
    def studio_export(filename: str):
        from pathlib import Path

        from torrentlinker.studio import studio

        suffix = Path(filename).suffix
        if suffix not in {".mp4", ".tlstudio"}:
            raise HTTPException(404, "Export unavailable.")
        path = studio(agent.setup).path("exports", Path(filename).stem, suffix)
        if not path.is_file():
            raise HTTPException(404, "Export unavailable.")
        return FileResponse(
            path,
            filename=filename,
            media_type="video/mp4" if suffix == ".mp4" else "application/zip",
        )

    @app.get("/api/prerolls/clips/{identifier}")
    def preview_preroll(identifier: str):
        from torrentlinker.prerolls import prerolls

        return FileResponse(prerolls(agent.setup).file(identifier), media_type="video/mp4")

    @app.get("/api/media/items/{identifier}/prerolls")
    @needs(*WATCH)
    def preroll_plan(identifier: str, request: Request, client_id: str = ""):
        from urllib.parse import quote

        from torrentlinker.prerolls import prerolls

        chosen = item(request, client_id, identifier)
        feature = media.detail(chosen, identifier, actor=actor(request))
        plan = prerolls(agent.setup).plan(feature, actor(request))
        for step in plan["steps"]:
            if step["kind"] == "clip":
                step["url"] = (
                    f"api/media/items/{quote(identifier, safe='')}/prerolls/"
                    f"{step['clip']}/stream?client_id={quote(chosen, safe='')}"
                )
        return plan

    @app.get("/api/media/items/{identifier}/prerolls/{clip_id}/stream")
    @needs(*WATCH)
    def preroll_stream(identifier: str, clip_id: str, request: Request, client_id: str = ""):
        from torrentlinker.prerolls import prerolls

        chosen = item(request, client_id, identifier)
        library = prerolls(agent.setup)
        clip = library.clip(clip_id)
        if not library.allowed(
            clip, media.detail(chosen, identifier, actor=actor(request)), actor(request)
        ):
            raise HTTPException(404, "Pre-roll unavailable.")
        return FileResponse(library.file(clip_id), media_type="video/mp4")

    @app.post("/api/media/items/{identifier}/rating")
    @needs(Permission.EDIT_RATINGS)
    def rate(identifier: str, body: AgeRating, request: Request):
        try:
            return media.rate(client(body.client_id), identifier, body.rating, **setter(request))
        except KeyError:
            raise HTTPException(404, "Media item not found.") from None
        except ValueError as error:
            raise HTTPException(400, str(error)) from error

    @app.get("/api/media/ratings")
    @needs(Permission.EDIT_RATINGS)
    def unrated(client_id: str = ""):
        """The "Sans classification" page: every unrated film and series."""
        rows = media.unrated(client(client_id))
        return {"rows": rows, "suggestions": sum(1 for r in rows if r["suggestion"])}

    @app.post("/api/media/ratings/confirm")
    @needs(Permission.EDIT_RATINGS)
    def confirm_ratings(body: MediaClient, request: Request):
        return {"confirmed": media.confirm_suggestions(client(body.client_id), **setter(request))}

    @app.get("/api/media")
    @needs(*WATCH)
    def listing(
        request: Request,
        client_id: str = "",
        kind: str = "",
        q: str = "",
        view: str = "all",
        genre: str = "",
        year: str = "",
        language: str = "",
        availability: str = "",
        album_id: str = "",
        artist: str = "",
        offset: int = Query(0, ge=0),
        limit: int = Query(100, ge=1, le=200),
        adult: bool = False,
        anime: bool | None = None,
        oav: bool | None = None,
        indexed: bool = False,
        resume_shelf: bool = False,
        incomplete: bool = False,
    ):
        client_id = target(request, client_id)
        result = media.listing(
            client_id,
            kind=kind,
            q=q,
            view=view,
            genre=genre,
            year=year,
            language=language,
            availability=availability,
            offset=offset,
            limit=limit,
            album_id=album_id,
            artist=artist,
            adult=adult,
            anime=anime,
            oav=oav,
            indexed=indexed,
            resume_shelf=resume_shelf,
            incomplete=incomplete,
            actor=actor(request),
        )
        if edits_ratings(request) and kind != "music" and offset == 0 and view != "continue":
            # The "Sans classification (n)" entry of the Media menu, for editors only.
            result = {
                **result,
                "edit_ratings": True,
                "unrated": media.unrated_count(client_id),
            }
        return result

    @app.get("/api/media/home")
    @needs(*WATCH)
    def home(
        request: Request,
        client_id: str = "",
        limit: int = Query(20, ge=1, le=50),
        scope: str = Query("home", pattern="^(home|films|series|adult)$"),
        include: str = Query("all", pattern="^(all|library|tracker|opening)$"),
        anime: bool | None = None,
        oav: bool | None = None,
    ):
        if include in {"all", "tracker"} and scope in {"home", "films"}:
            start_films_index(agent, target(request, client_id))
        return media.home_rows(
            target(request, client_id),
            kind="video",
            limit=limit,
            scope=scope,
            actor=actor(request),
            include=include,
            anime=anime,
            oav=oav,
        )

    # Tracker Films: the films the Trackers hold, one per film (decisions 7 and 20). The
    # Films Permission browses them; a Member never gets a release, the Owner every one.
    def films(work, request: Request, client_id: str):
        try:
            chosen = target(request, client_id)
            return work(chosen, media.setup(chosen), actor(request))
        except KeyError:
            raise HTTPException(404, "This film is not on the tracker.") from None
        except ValueError as error:
            raise HTTPException(400, str(error)) from error

    @app.get("/api/media/tracker-films/revision")
    @needs(Permission.FILMS)
    def film_revision(request: Request, client_id: str = ""):
        return films_revision(agent, target(request, client_id), actor(request).owner)

    @app.post("/api/media/tracker-films/focus")
    @needs(Permission.FILMS)
    def film_focus(body: FilmFocus, request: Request):
        media.films_focus(target(request, body.client_id), body.films)
        return {"ok": True}

    @app.get("/api/media/tracker-films/landing")
    @needs(Permission.FILMS)
    def film_landing(request: Request, client_id: str = ""):
        start_films_index(agent, target(request, client_id))
        return films(media.tracker_films_landing, request, client_id)

    @app.get("/api/media/tracker-films")
    @needs(Permission.FILMS)
    def film_grid(
        request: Request,
        client_id: str = "",
        genre: list[str] = Query([], max_length=2),
        sort: str = Query("new", pattern="^(new|shared|year|title)$"),
        q: str = Query("", max_length=200),
        offset: int = Query(0, ge=0),
        limit: int = Query(60, ge=1, le=100),
    ):
        start_films_index(agent, target(request, client_id))
        return films(
            lambda chosen, setup, who: media.tracker_films_listing(
                chosen, setup, who, genres=tuple(genre), sort=sort, q=q, offset=offset, limit=limit
            ),
            request,
            client_id,
        )

    @app.get("/api/media/tracker-films/{identifier}")
    @needs(Permission.FILMS)
    def film_detail(identifier: str, request: Request, client_id: str = ""):
        return films(
            lambda chosen, setup, who: media.tracker_film_detail(chosen, setup, who, identifier),
            request,
            client_id,
        )

    @app.post("/api/media/tracker-films/{identifier}/rematch")
    def film_rematch(identifier: str, body: FilmRematch):
        target_client = client(body.client_id)
        try:
            media.film_rematch(target_client, media.setup(target_client), identifier, body.tmdb)
        except KeyError:
            raise HTTPException(404, "This film is not on the tracker.") from None
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        return {"ok": True}

    @app.post("/api/media/tracker-films/releases/{site}/{infohash}/rematch")
    def release_rematch(site: str, infohash: str, body: FilmRematch):
        from torrentlinker.media_browser import tracker_hash
        from torrentlinker.trackers import TRACKERS

        target_client = client(body.client_id)
        try:
            if site not in TRACKERS:
                raise ValueError("Unknown tracker.")
            media.release_rematch(
                site, tracker_hash(infohash), media.setup(target_client), body.tmdb
            )
        except KeyError:
            raise HTTPException(404, "This release is not on the tracker.") from None
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        return {"ok": True}

    @app.post("/api/media/tracker-films/{identifier}/rating")
    def film_rating(identifier: str, body: AgeRating):
        target_client = client(body.client_id)
        try:
            media.film_rating(identifier, body.rating, target_client, media.setup(target_client))
        except KeyError:
            raise HTTPException(404, "This film is not on the tracker.") from None
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        return {"ok": True}

    @app.get("/api/media/tracker/{infohash}/replace")
    def tracker_replace(infohash: str, request: Request, client_id: str = ""):
        """What a better release would replace: the Owner's alone (#203)."""
        from torrentlinker.media_browser import tracker_hash
        from torrentlinker.media_replace import replace_context

        if not actor(request).owner:
            return {"available": False}
        target = client(client_id)
        return replace_context(
            media,
            target,
            media.setup(target),
            tracker_hash(infohash),
            app.state.replacements.storage,
        )

    # Tracker Series: what the Trackers hold of series and anime series (#215, #218). The Séries
    # Permission browses the series, the Anime Permission the anime; a Member never gets a release.
    def series_scope(request: Request, kind: str = "series") -> None:
        """The Anime Permission opens anime series, the Series Permission the others: the
        two tabs are one list, the Permission filters its content."""
        if kind not in {"series", "anime", "documentary"}:
            raise HTTPException(400, "Unknown series kind.")
        found = actor(request)
        needed = Permission.ANIME if kind == "anime" else Permission.SERIES
        if not found.owner and needed not in found.permissions:
            raise HTTPException(403, "This is not allowed for your account.")

    def series_scorer(chosen: str):
        return media.series_score(chosen)

    @app.get("/api/media/tracker-series/revision")
    @needs(Permission.SERIES, Permission.ANIME)
    def series_revision(request: Request, client_id: str = ""):
        running = agent.jobs.running("series-index", target(request, client_id))
        return media.series_revision_info(running, actor(request).owner)

    @app.post("/api/media/tracker-series/focus")
    @needs(Permission.SERIES, Permission.ANIME)
    def series_focus(body: FilmFocus, request: Request):
        media.series_focus(target(request, body.client_id), body.films)
        return {"ok": True}

    @app.get("/api/media/tracker-series/landing")
    @needs(Permission.SERIES, Permission.ANIME)
    def series_landing(
        request: Request,
        client_id: str = "",
        anime: bool | None = None,
        oav: bool | None = None,
    ):
        from torrentlinker import tracker_series_view as view

        chosen = target(request, client_id)
        start_series_index(agent, chosen)
        return view.landing(view.catalogue(media, chosen, actor(request), anime, oav))

    @app.get("/api/media/tracker-series")
    @needs(Permission.SERIES, Permission.ANIME)
    def series_grid(
        request: Request,
        client_id: str = "",
        anime: bool | None = None,
        oav: bool | None = None,
        genre: list[str] = Query([], max_length=2),
        sort: str = Query("new", pattern="^(new|shared|year|title)$"),
        q: str = Query("", max_length=200),
        offset: int = Query(0, ge=0),
        limit: int = Query(60, ge=1, le=100),
    ):
        from torrentlinker import tracker_series_view as view

        chosen = target(request, client_id)
        start_series_index(agent, chosen)
        cards = view.catalogue(media, chosen, actor(request), anime, oav)
        return view.grid(cards, genre, sort, q, offset, limit)

    @app.post("/api/media/tracker-series/{identifier}/quote")
    @needs(Permission.SERIES, Permission.ANIME)
    def series_quote(identifier: str, body: SeriesSeasons, request: Request):
        """What asking for these seasons counts against a Member's quota: the size of what the
        Approver would have pre-selected, never its releases."""
        from torrentlinker import tracker_series_view as view

        chosen = target(request, body.client_id)
        try:
            return view.quote(media, chosen, identifier, body.seasons, actor(request))
        except KeyError:
            raise HTTPException(404, "This series is not on the tracker.") from None

    @app.get("/api/media/tracker-series/{identifier}")
    @needs(Permission.SERIES, Permission.ANIME)
    def series_panel(identifier: str, request: Request, client_id: str = ""):
        from torrentlinker import tracker_series_view as view

        chosen = target(request, client_id)
        try:
            found = view.detail(media, chosen, identifier, actor(request), series_scorer(chosen))
        except KeyError:
            raise HTTPException(404, "This series is not on the tracker.") from None
        series_scope(request, found["series_kind"])
        return found

    from torrentlinker.web.tracker_browse import tracker_browse_routes

    tracker_browse_routes(app, agent, target)

    @app.post("/api/media/tracker/{infohash}/download")
    def tracker_download(infohash: str, body: TrackerDownload, request: Request):
        from torrentlinker.library_replace import FinRule
        from torrentlinker.media_browser import tracker_hash
        from torrentlinker.media_replace import download_replacing

        target = client(body.client_id)
        infohash = tracker_hash(infohash)
        who = actor(request)
        try:
            from contextlib import nullcontext

            with (
                app.state.feature_activities["files"].operation()
                if body.replace
                else nullcontext(True) as allowed
            ):
                if not allowed:
                    raise HTTPException(404, "Not found.")
                return download_replacing(
                    media,
                    app.state.replacements,
                    target,
                    media.setup(target),
                    infohash,
                    replace=body.replace,
                    wait=body.wait,
                    rule=FinRule.parse(body.rule.model_dump()),
                    actor=who.viewer or who.account,
                    owner=who.owner,
                )
        except ValueError as error:
            raise HTTPException(400, str(error)) from error

    @app.post("/api/media/scan", status_code=202)
    def scan(body: MediaClient):
        target = client(body.client_id)
        media.setup(target)
        return {
            "id": agent.jobs.submit(
                "media-scan",
                lambda stop, progress: media.scan(target, stop, progress),
                client_id=target,
            )
        }

    @app.get("/api/media/items/{identifier}")
    @needs(*WATCH)
    def detail(
        identifier: str,
        request: Request,
        client_id: str = "",
        indexed: bool = False,
        episodes_offset: int = Query(0, ge=0),
        releases_offset: int = Query(0, ge=0),
        limit: int = Query(200, ge=1, le=200),
    ):
        return media.detail(
            item(request, client_id, identifier),
            identifier,
            indexed=indexed,
            episodes_offset=episodes_offset,
            releases_offset=releases_offset,
            limit=limit,
            actor=actor(request),
        )

    @app.api_route("/api/media/items/{identifier}/stream", methods=["GET", "HEAD"])
    @needs(*WATCH)
    def stream(identifier: str, request: Request, client_id: str = ""):
        chosen = item(request, client_id, identifier)
        try:
            path = media.resolve(chosen, identifier)
        except (ValueError, OSError) as error:
            raise HTTPException(
                409, "Media is unavailable or unfinished. Refresh its details."
            ) from error
        cap = limit(request)
        if cap is not None and path.suffix.lower() in VIDEO:
            from torrentlinker.media_conversion import original_height

            height = original_height(path)
            if height is None or height > cap:
                raise too_tall()
        # Starlette validates Range and serves 206/416 without loading the file into memory.
        import mimetypes

        return FileResponse(
            path,
            media_type=mimetypes.guess_type(path.name)[0] or "application/octet-stream",
            headers={"Accept-Ranges": "bytes"},
        )

    @app.get("/api/media/items/{identifier}/playback")
    @needs(*WATCH)
    def playback_info(identifier: str, request: Request, client_id: str = ""):
        from torrentlinker.media_conversion import playback_facts, within

        chosen = item(request, client_id, identifier)
        return within(playback_facts(media.resolve(chosen, identifier)), limit(request))

    @app.get("/api/media/items/{identifier}/playback/stream")
    @needs(*WATCH)
    async def compatible_stream(
        identifier: str,
        request: Request,
        client_id: str = "",
        quality: Literal["source", "sound", "360", "480", "720", "1080"] = "720",
        start: float = Query(0, ge=0, le=86400),
        audio: int = Query(0, ge=0, le=99),
        playback_id: str = Query(..., pattern=r"^[a-zA-Z0-9_-]{8,80}$"),
        wait: Literal["poll", "hold"] | None = None,
    ):
        import asyncio

        from anyio import CancelScope

        from torrentlinker.media_conversion import ConversionBusy, PlaybackChoice, playback_facts

        chosen = item(request, client_id, identifier)
        cap = limit(request)
        if cap is not None and quality not in ("source", "sound") and int(quality) > cap:
            raise too_tall()
        path = await asyncio.to_thread(media.resolve, chosen, identifier)
        facts = await asyncio.to_thread(playback_facts, path)
        found = actor(request)
        key = (found.account, found.viewer, chosen, identifier, playback_id)
        # A copied picture starts at a keyframe; X-Stream-Start says where the stream begins.
        choice = await asyncio.to_thread(
            PlaybackChoice(quality, start, audio, cap).aligned, path, facts.get("duration")
        )
        renew = asyncio.get_running_loop().time() + 15
        while True:
            try:
                job = await asyncio.to_thread(
                    conversions.open, key, path, choice, facts, queue=bool(wait)
                )
                break
            except ConversionBusy as error:
                if not wait:
                    raise HTTPException(409, str(error)) from None
                if wait == "poll":
                    raise HTTPException(429, str(error), headers={"Retry-After": "1"}) from None
                if await request.is_disconnected():
                    await asyncio.to_thread(conversions.cancel, key)
                    return Response(status_code=204)
                if asyncio.get_running_loop().time() >= renew:
                    # Reauthorize waiting native media elements and keep reverse
                    # proxies from timing out before a conversion slot opens.
                    return Response(
                        status_code=307,
                        headers={"Location": "?" + request.url.query, "Cache-Control": "no-store"},
                    )
                await asyncio.sleep(0.5)
            except ValueError as error:
                raise HTTPException(409, str(error)) from None

        async def content():
            try:
                while data := await asyncio.to_thread(job.read):
                    yield data
            finally:
                # A disconnected player still needs its encoder reaped and slot released.
                with CancelScope(shield=True):
                    await asyncio.to_thread(job.close)

        return StreamingResponse(
            content(),
            media_type="video/mp4",
            headers={
                "Cache-Control": "no-store",
                "X-Video-Processor": job.backend,
                "X-Stream-Start": f"{choice.start:.3f}",
            },
        )

    @app.delete("/api/media/items/{identifier}/playback/{playback_id}")
    @needs(*WATCH)
    def cancel_playback(identifier: str, playback_id: str, request: Request, client_id: str = ""):
        found = actor(request)
        chosen = target(request, client_id, identifier)
        conversions.cancel((found.account, found.viewer, chosen, identifier, playback_id))
        return {"ok": True}

    @app.post("/api/media/items/{identifier}/preview")
    @needs(*WATCH)
    def create_preview(identifier: str, body: MediaClient, request: Request):
        chosen = item(request, body.client_id, identifier)
        if limit(request) is not None:
            raise too_tall()  # a preview plays the original file
        return media.create_preview(
            chosen,
            identifier,
            account=actor(request).account,
        )

    @app.delete("/api/media/previews/{preview_id}")
    @needs(*WATCH)
    def close_preview(preview_id: str, request: Request, client_id: str = ""):
        return media.close_preview(preview(request, client_id, preview_id), preview_id)

    @app.api_route("/api/media/previews/{preview_id}/stream", methods=["GET", "HEAD"])
    @needs(*WATCH)
    def preview_stream(preview_id: str, request: Request, client_id: str = ""):
        import mimetypes
        import re

        if limit(request) is not None:
            raise too_tall()
        chosen = preview(request, client_id, preview_id)
        try:
            path, size = media.preview_source(chosen, preview_id)
        except (ValueError, OSError) as error:
            raise HTTPException(
                409, str(error) if isinstance(error, ValueError) else "Preview source unavailable."
            ) from error
        start, end, status = 0, size - 1, 200
        requested = request.headers.get("range", "")
        if requested:
            match = re.fullmatch(r"bytes=(\d*)-(\d*)", requested)
            if not match or not any(match.groups()):
                return Response(status_code=416, headers={"Content-Range": f"bytes */{size}"})
            if match[1]:
                start = int(match[1])
                end = min(int(match[2]), size - 1) if match[2] else size - 1
            else:
                start = max(0, size - int(match[2]))
            if start > end or start >= size:
                return Response(status_code=416, headers={"Content-Range": f"bytes */{size}"})
            status = 206
        headers = {
            "Accept-Ranges": "bytes",
            "Content-Length": str(end - start + 1),
            "X-Media-Preview": "verified-fixed-prefix",
        }
        if status == 206:
            headers["Content-Range"] = f"bytes {start}-{end}/{size}"
        if request.method == "HEAD":
            return Response(
                status_code=status,
                headers=headers,
                media_type=mimetypes.guess_type(
                    path.stem if path.suffix.lower() == ".!qb" else path.name
                )[0]
                or "application/octet-stream",
            )

        def content():
            with path.open("rb") as source:
                source.seek(start)
                remaining = end - start + 1
                while remaining:
                    block = source.read(min(65536, remaining))
                    if not block:
                        break
                    remaining -= len(block)
                    yield block

        return StreamingResponse(
            content(),
            status_code=status,
            headers=headers,
            media_type=mimetypes.guess_type(
                path.stem if path.suffix.lower() == ".!qb" else path.name
            )[0]
            or "application/octet-stream",
        )

    @app.get("/api/media/items/{identifier}/artwork")
    @needs(*WATCH)
    def artwork(
        identifier: str,
        request: Request,
        client_id: str = "",
        size: Literal["grid", "hero"] | None = None,
        v: str = "",
    ):
        if not identifier.startswith(("tracker-", "film-", "tseries-", "album-")):
            client_id = item(request, client_id, identifier)
        elif (
            not (
                media.sees_tracker(actor(request))
                or identifier.startswith("tseries-")
                and (
                    actor(request).holds(Permission.SERIES)
                    or actor(request).holds(Permission.ANIME)
                )
            )
            or (identifier.startswith("album-") and not actor(request).owner)
            or (
                identifier.startswith("film-")
                and not media.film_visible(
                    target(request, client_id), identifier[5:], actor(request)
                )
            )
            or (
                identifier.startswith("tseries-")
                and not media.series_visible(
                    target(request, client_id), identifier[8:], actor(request)
                )
            )
        ):
            raise HTTPException(404, "Artwork unavailable.")
        else:
            client_id = target(request, client_id)
        try:
            path = (
                media.artwork_variant(client_id, identifier, size)
                if size
                else media.artwork(client_id, identifier)
            )
            if path is None:
                raise ValueError("Artwork unavailable.")
            info = path.stat()
        except (OSError, ValueError) as error:
            raise HTTPException(404, "Artwork unavailable.") from error
        etag = (
            '"'
            + hashlib.sha256(f"{path}|{info.st_mtime_ns}|{info.st_size}".encode()).hexdigest()[:32]
            + '"'
        )
        # The row's URL carries a version (`v`) that changes with the poster: a browser keeps it;
        # a bare URL is revalidated by its ETag every time.
        headers = {
            "ETag": etag,
            "Cache-Control": "private, max-age=31536000, immutable" if v else "private, no-cache",
        }
        known = {
            tag.strip().removeprefix("W/")
            for tag in request.headers.get("if-none-match", "").split(",")
        }
        if etag in known or "*" in known:
            return Response(status_code=304, headers=headers)
        return FileResponse(path, headers=headers, media_type="image/webp" if size else None)

    @app.get("/api/media/items/{identifier}/subtitles/{subtitle_id}")
    @needs(*WATCH)
    def subtitles(identifier: str, subtitle_id: str, request: Request, client_id: str = ""):
        chosen = item(request, client_id, identifier)
        try:
            data, mime = media.subtitle(chosen, identifier, subtitle_id)
            return Response(data, media_type=mime)
        except (OSError, ValueError) as error:
            raise HTTPException(404, "Subtitle unavailable.") from error

    @app.get(
        "/api/media/items/{identifier}/embedded-subtitles"
    )  # no declaration: the Owner's alone
    def embedded_subtitles(identifier: str, request: Request, client_id: str = ""):
        chosen = item(request, client_id, identifier)
        try:
            return {"tracks": media.embedded_tracks(chosen, identifier)}
        except (OSError, ValueError) as error:
            raise HTTPException(404, NOT_FOUND) from error

    @app.post(
        "/api/media/items/{identifier}/embedded-subtitles/{number}/extract"
    )  # no declaration: the Owner's alone
    def extract_subtitle(identifier: str, number: int, body: MediaClient, request: Request):
        """Write an embedded text track as a sidecar .srt beside the video."""
        chosen = item(request, body.client_id, identifier)
        try:
            return media.extract_subtitle(chosen, identifier, number)
        except (OSError, ValueError) as error:
            raise HTTPException(409, str(error)) from error

    @app.post("/api/media/items/{identifier}/forget-progress")
    @needs(*WATCH)
    def forget_progress(identifier: str, body: MediaClient, request: Request):
        chosen = item(request, body.client_id, identifier)
        media.forget_progress(chosen, identifier, **who(request))
        return {"ok": True}

    @app.post("/api/media/items/{identifier}/watched")
    @needs(*WATCH)
    def watched(identifier: str, body: Watched, request: Request):
        chosen = item(request, body.client_id, identifier)
        return media.watched(chosen, identifier, body.watched, **who(request))

    @app.post("/api/media/items/{identifier}/season-watched")
    @needs(*WATCH)
    def season_watched(identifier: str, body: SeasonWatched, request: Request):
        """Mark every episode of one season of the item's series, for the caller only. The same
        Permission as marking one item; a Member or Viewer marks their own."""
        chosen = item(request, body.client_id, identifier)
        try:
            return media.mark_season(
                chosen, identifier, body.season, body.watched, actor=actor(request), **who(request)
            )
        except KeyError:
            raise HTTPException(404, NOT_FOUND) from None

    @app.get("/api/media/playlists")
    @needs(*WATCH)
    def playlists(request: Request, client_id: str = ""):
        chosen, found = target(request, client_id), actor(request)
        rows = media.playlists(chosen, **who(request), actor=found)
        if found.owner:
            return rows
        # What became hidden since it was added leaves the Member's playlist.
        kept = media.visible_ids(chosen, found)
        return [{**r, "media_ids": [i for i in r["media_ids"] if i in kept]} for r in rows]

    @app.post("/api/media/playlists")
    @needs(*WATCH)
    def save_playlist(body: PlaylistSave, request: Request):
        chosen = target(request, body.client_id)
        tracks = media.playlist_left(chosen, body.id, body.media_ids, **who(request))
        watchable(request, tracks)
        try:
            return media.save_playlist(
                chosen,
                body.name,
                tracks,
                body.id,
                **who(request),
                description=body.description,
                rules=body.rules.model_dump() if body.rules else None,
                sort=body.sort,
                actor=actor(request),
            )
        except ValueError as error:
            raise HTTPException(400, str(error)) from error

    @app.post("/api/media/playlists/match")
    @needs(Permission.MUSIC)
    def playlist_match(body: PlaylistMatch, request: Request):
        """What an automatic playlist would hold, while its rules are being written."""
        chosen = target(request, body.client_id)
        try:
            found = media.shelf.matching(chosen, actor(request), body.rules.model_dump())
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        return {"media_ids": found}

    @app.post("/api/media/playlists/export")
    @needs(Permission.MUSIC)
    def playlist_export(body: PlaylistExport, request: Request):
        chosen = target(request, body.client_id)
        return {"text": media.shelf.export(chosen, actor(request), body.media_ids)}

    @app.post("/api/media/playlists/import")
    @needs(Permission.MUSIC)
    def playlist_import(body: PlaylistImport, request: Request):
        """The tracks a playlist file names; nothing is saved."""
        return media.shelf.imported(target(request, body.client_id), actor(request), body.text)

    @app.get("/api/media/music")
    @needs(Permission.MUSIC)
    def music(request: Request, client_id: str = "", revision: str = Query("", max_length=16)):
        return media.shelf.library(target(request, client_id), actor(request), revision)

    @app.post("/api/media/music/favourites")
    @needs(Permission.MUSIC)
    def favourite(body: Favourite, request: Request):
        chosen = target(request, body.client_id)
        if body.kind == "track":
            watchable(request, [body.id])
        return media.shelf.favourite(chosen, body.kind, body.id, body.on, **who(request))

    @app.delete("/api/media/playlists/{identifier}")
    @needs(*WATCH)
    def delete_playlist(identifier: str, request: Request, client_id: str = ""):
        return media.delete_playlist(target(request, client_id), identifier, **who(request))

    @app.get("/api/media/screen-resume")
    @needs(*WATCH)
    def screen_resume(request: Request):
        found = actor(request)
        playback = None
        if found.screen and found.holds(Permission.MEDIA_CENTER):
            bound = app.state.accounts.screen_player(found.screen, found.account, found.viewer)
            if bound:
                playback = media.screen_resume(found, bound)
        return {"playback": playback}

    @app.post("/api/media/sessions")
    @needs(*WATCH)
    def open_session(body: SessionOpen, request: Request):
        found = actor(request)
        opened = media.open_session(
            target(request, body.client_id), body.platform, screen=found.screen, **who(request)
        )
        if found.screen:
            app.state.accounts.bind_screen_player(
                found.screen, found.account, found.viewer, opened["id"]
            )
        return opened

    @app.post("/api/media/sessions/{identifier}")
    @needs(*WATCH)
    def session(identifier: str, body: SessionUpdate, request: Request):
        found = actor(request)
        try:
            opened = media.session_record(identifier, body.token)
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        if opened["screen"] or found.screen:
            bound = app.state.accounts.screen_player(found.screen, found.account, found.viewer)
            if (opened["screen"], opened["account"], opened["viewer"], identifier) != (
                found.screen,
                found.account,
                found.viewer,
                bound,
            ):
                raise HTTPException(400, "Player session unavailable for this instance.")
        if not found.owner:
            if (opened["account"], opened["viewer"]) != (found.account, found.viewer):
                raise HTTPException(400, "Player session unavailable for this instance.")
            report = body.report or {}
            watchable(request, [*(body.media_ids or ()), *(report.get("queue") or ())])
            if report.get("current_id"):
                watchable(request, [report["current_id"]])
        return media.session(identifier, **body.model_dump(exclude_none=True))

    @app.post("/api/media/sessions/{identifier}/chat")
    def chat(identifier: str, body: MediaChat):
        return assistant.media_chat(identifier, body.token, body.conversation_id, new=body.new)
