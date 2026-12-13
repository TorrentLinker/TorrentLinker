"""Members' follows with automatic download, the web side (#280; ADR-0034).

A Member never sees a release, a size or a source here: only their follows and whether a
download is waiting for the Approver. The Approver answers a follow once and releases a download
a Member's quota held back."""

from __future__ import annotations

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, Field

from torrentlinker.accounts import Actor, Permission
from torrentlinker.member_follows import MemberFollows
from torrentlinker.web.permissions import needs


class FollowAsk(BaseModel):
    tmdb_id: str = Field(pattern=r"^[0-9]{1,9}$")
    episodes: bool = False
    seasons: list[int] = Field(default_factory=list, max_length=100)


class Note(BaseModel):
    note: str = Field(default="", max_length=500)


class Send(BaseModel):
    target: str = Field(max_length=20)


def member_follow_routes(app: FastAPI, follows: MemberFollows) -> None:
    def actor(request: Request) -> Actor:
        return request.state.actor

    @app.get("/api/member-follows")
    @needs(Permission.REQUEST)
    def mine(request: Request) -> dict:
        return {"follows": follows.mine(actor(request).account)}

    @app.post("/api/member-follows")
    @needs(Permission.REQUEST)
    def follow(body: FollowAsk, request: Request) -> dict:
        """Follow an airing series with automatic download; the Approver approves it once."""
        found = actor(request)
        try:
            need = app.state.title_requests.series_permission(body.tmdb_id)
        except KeyError:
            raise HTTPException(404, "TMDb does not know this series.") from None
        except ValueError as error:
            raise HTTPException(409, str(error)) from error
        if not found.holds(need):  # an anime series needs the Anime Permission, as a Request
            raise HTTPException(403, "This is not allowed for your account.")
        try:
            return follows.follow(
                found.account, body.tmdb_id, episodes=body.episodes, seasons=body.seasons
            )
        except KeyError:
            raise HTTPException(404, "TMDb does not know this series.") from None
        except ValueError as error:
            raise HTTPException(409, str(error)) from error

    @app.post("/api/member-follows/{identifier}/stop")
    @needs(Permission.REQUEST)
    def stop(identifier: str, request: Request) -> dict:
        try:
            return follows.stop(actor(request).account, identifier)
        except KeyError:
            raise HTTPException(404, "This follow no longer exists.") from None
        except ValueError as error:
            raise HTTPException(409, str(error)) from error

    @app.get("/api/member-follows/review")
    @needs(Permission.APPROVE)
    def review() -> dict:
        return follows.review()

    def answer(identifier: str, body: Note, request: Request, approve: bool) -> dict:
        try:
            work = follows.approve if approve else follows.refuse
            return work(identifier, actor(request).account, body.note)
        except KeyError:
            raise HTTPException(404, "This follow no longer exists.") from None
        except ValueError as error:
            raise HTTPException(409, str(error)) from error

    @app.post("/api/member-follows/{identifier}/approve")
    @needs(Permission.APPROVE)
    def approve(identifier: str, body: Note, request: Request) -> dict:
        return answer(identifier, body, request, True)

    @app.post("/api/member-follows/{identifier}/refuse")
    @needs(Permission.APPROVE)
    def refuse(identifier: str, body: Note, request: Request) -> dict:
        return answer(identifier, body, request, False)

    @app.post("/api/member-follows/series/{series_id}/send")
    @needs(Permission.APPROVE)
    def send(series_id: str, body: Send) -> dict:
        """The Approver sends a release a Member's quota held back; it is still charged."""
        try:
            sent = follows.send_held(series_id, body.target)
        except ValueError as error:
            raise HTTPException(409, str(error)) from error
        return {"sent": True, "target": body.target, "job": sent.get("job")}
