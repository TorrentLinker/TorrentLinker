"""Subtitle providers: the Owner's settings and keys, a search for one video (#282, #283).

The settings are the Owner's alone (no declaration). A key is saved with the credentials and
never read back whole: the answer carries the last four characters."""

from __future__ import annotations

import threading

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from torrentlinker.subtitle_search import SubtitleSearch


class SubtitleSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    languages: list[str] | None = Field(default=None, max_length=10)
    providers: list[str] | None = Field(default=None, max_length=10)
    disabled: list[str] | None = Field(default=None, max_length=10)
    urls: dict[str, str] | None = None
    automatic: bool | None = None
    opensubtitles_api_key: str | None = Field(default=None, max_length=200)
    opensubtitles_username: str | None = Field(default=None, max_length=200)
    opensubtitles_password: str | None = Field(default=None, max_length=200)
    subdl_api_key: str | None = Field(default=None, max_length=200)


class SearchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_id: str = ""


SECRETS = {
    "opensubtitles_api_key": "opensubtitles-api-key",
    "opensubtitles_username": "opensubtitles-username",
    "opensubtitles_password": "opensubtitles-password",
    "subdl_api_key": "subdl-api-key",
}


def subtitle_routes(app: FastAPI, media) -> SubtitleSearch:
    search = SubtitleSearch(media)

    def arrived(client_id: str, identifiers: list[str]) -> None:
        threading.Thread(
            target=search.search_new, args=(client_id, identifiers), daemon=True
        ).start()

    media.arrived = arrived

    @app.get("/api/subtitles/settings")  # no declaration: the Owner's alone
    def settings() -> dict:
        return search.status()

    @app.post("/api/subtitles/settings")  # no declaration: the Owner's alone
    def save(body: SubtitleSettings) -> dict:
        changes = body.model_dump(exclude_none=True, exclude=set(SECRETS))
        try:
            if changes:
                search.save_config(**changes)
            secrets = {
                name: getattr(body, field)
                for field, name in SECRETS.items()
                if getattr(body, field) is not None
            }
            if secrets:
                search.media.agent.setup.secrets.update(secrets)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        return search.status()

    @app.post("/api/media/items/{identifier}/subtitles/search")  # no declaration: the Owner's alone
    def find(identifier: str, body: SearchBody) -> dict:
        """Look for the preferred languages the video lacks, on the providers in the Owner's
        order; the answer names what was written, what is missing and each provider's quota."""
        client = body.client_id or media.agent.setup.settings.default_client_id
        try:
            return search.search_item(client, identifier)
        except (OSError, ValueError) as error:
            raise HTTPException(409, str(error)) from error

    return search
