"""Owner-only routes of the Seerr and Ombi import (#272). Nothing is saved but the mapping of what
was imported, and the instance's key is never stored: it is sent with each call."""

from __future__ import annotations

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field, SecretStr

from torrentlinker.seerr_import import Kind, SeerrImport, Source
from torrentlinker.web.members import shared_link


class Instance(BaseModel):
    kind: Kind = "seerr"
    url: str = Field(max_length=2048)
    api_key: SecretStr


class Run(Instance):
    users: list[str] | None = Field(default=None, max_length=5000)
    requests: bool = True
    days: int = Field(default=7, ge=1, le=7)
    base: str = Field(default="", max_length=2048)


def seerr_routes(app: FastAPI, directory, accounts, titles) -> None:  # type: ignore[no-untyped-def]
    importer = app.state.seerr_import = SeerrImport(
        directory, accounts, titles, getattr(app.state, "jellyfin_members", None)
    )

    def source(body: Instance) -> Source:
        try:
            return Source(body.kind, body.url, body.api_key.get_secret_value())
        except ValueError as error:
            raise HTTPException(400, str(error)) from error

    @app.post("/api/seerr/preview")
    def preview(body: Instance) -> dict:
        try:
            return importer.preview(source(body))
        except ValueError as error:
            raise HTTPException(400, str(error)) from error

    @app.post("/api/seerr/import")
    def run(body: Run) -> dict:
        shared_link(body.base, "check", {})  # a refused address stops the Import before it starts
        try:
            return importer.run(
                source(body),
                users=body.users,
                with_requests=body.requests,
                days=body.days,
                link=lambda token: shared_link(body.base, token, {})["url"],
            )
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
