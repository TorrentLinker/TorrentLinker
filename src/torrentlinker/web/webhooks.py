"""Webhook routes (#265): the Owner's outgoing notice channels. Owner only; the URL is never
sent back in full."""

from __future__ import annotations

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from torrentlinker.webhooks import CATEGORIES, DEFAULT_CATEGORIES, FORMATS, Webhooks


class Hook(BaseModel):
    name: str = Field(default="", max_length=80)
    url: str = Field(default="", max_length=1000)  # empty on an edit: the stored one stays
    format: str = "json"
    categories: list[str] = Field(default_factory=lambda: list(DEFAULT_CATEGORIES))


def webhook_routes(app: FastAPI, hooks: Webhooks) -> None:
    app.state.webhooks = hooks

    @app.get("/api/webhooks")
    def listing() -> dict:
        return {"webhooks": hooks.listing(), "formats": list(FORMATS), "categories": CATEGORIES}

    @app.post("/api/webhooks", status_code=201)
    def add(body: Hook) -> dict:
        try:
            return hooks.add(body.name, body.url, body.format, body.categories)
        except ValueError as error:
            raise HTTPException(400, str(error)) from error

    @app.put("/api/webhooks/{identifier}")
    def change(identifier: str, body: Hook) -> dict:
        try:
            return hooks.update(identifier, body.name, body.url, body.format, body.categories)
        except KeyError:
            raise HTTPException(404, "Unknown webhook.") from None
        except ValueError as error:
            raise HTTPException(400, str(error)) from error

    @app.delete("/api/webhooks/{identifier}")
    def remove(identifier: str) -> dict:
        try:
            hooks.remove(identifier)
        except KeyError:
            raise HTTPException(404, "Unknown webhook.") from None
        return {"ok": True}

    @app.post("/api/webhooks/{identifier}/test")
    def test(identifier: str) -> dict:
        try:
            return hooks.test(identifier)
        except KeyError:
            raise HTTPException(404, "Unknown webhook.") from None

    @app.get("/api/webhooks/failures")
    def failures() -> dict:
        return {"failures": hooks.failures()}

    @app.delete("/api/webhooks/failures/{identifier}")
    def dismiss(identifier: int) -> dict:
        hooks.dismiss(identifier)
        return {"ok": True}
