"""Owner controls in Users for linking and approving Jellyfin Members."""

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from torrentlinker.jellyfin_members import JellyfinMembers


class Switch(BaseModel):
    enabled: bool


class Review(BaseModel):
    id: str = Field(max_length=64)
    approve: bool


class Link(BaseModel):
    account: str = Field(max_length=64)
    user: str = Field(max_length=64)


def jellyfin_routes(app: FastAPI, members: JellyfinMembers) -> None:
    @app.get("/api/members/jellyfin/state")
    def state() -> dict:
        return members.state()

    @app.get("/api/members/jellyfin/choices")
    def choices() -> list:
        try:
            return members.choices()
        except ValueError as exc:
            raise HTTPException(502, str(exc)) from exc

    @app.post("/api/members/jellyfin/settings")
    def configure(body: Switch) -> dict:
        try:
            members.configure(body.enabled)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return members.state()

    @app.post("/api/members/jellyfin/review")
    def review(body: Review) -> dict:
        try:
            members.review(body.id, body.approve)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return members.state()

    @app.post("/api/members/jellyfin/link")
    def link(body: Link) -> dict:
        try:
            members.link(body.account, body.user)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return members.state()
