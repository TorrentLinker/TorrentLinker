"""Cleanup rule routes (Owner only, as every route without a declared permission is)."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from torrentlinker.cleanup_rules import CleanupRules, Rule
from torrentlinker.library_replace import FinRule
from torrentlinker.web.replace import Rule as FinBody


class CleanupRule(BaseModel):
    client_id: str = Field(default="default", max_length=100)
    folder: str = Field(default="", max_length=4096)
    name: str = Field(default="", max_length=200)
    scope: str = Field(default="both", pattern="^(films|series|both)$")
    watched_by: str = Field(default="everyone", pattern="^(everyone|any)$")
    older_days: int = Field(default=60, ge=0, le=36500)
    basis: str = Field(default="added", pattern="^(added|watched)$")
    min_size: int = Field(default=0, ge=0)
    min_rating: float = Field(default=0.0, ge=0, le=10)
    max_rating: float = Field(default=0.0, ge=0, le=10)
    grace_days: int = Field(default=7, ge=0, le=3650)
    fin: FinBody = FinBody()
    enabled: bool = True

    def rule(self) -> Rule:
        values = self.model_dump(exclude={"client_id", "fin"})
        return Rule(client=self.client_id, fin=FinRule.parse(self.fin.model_dump()), **values)


def cleanup_routes(app: FastAPI, rules: CleanupRules, clients) -> None:
    app.state.cleanup = rules

    def state() -> dict[str, Any]:
        return {
            "rules": rules.rules(),
            "candidates": rules.candidates(),
            "kept": rules.kept(),
            "trashed": rules.candidates(("trashed",)),
            "unreadable": rules.unreadable,  # media servers the last pass could not read
        }

    @app.get("/api/media/cleanup")
    def listing() -> dict[str, Any]:
        return state()

    @app.post("/api/media/cleanup/rules", status_code=201)
    def add(body: CleanupRule) -> dict[str, Any]:
        try:
            return rules.add(body.rule())
        except ValueError as error:
            raise HTTPException(400, str(error)) from error

    @app.put("/api/media/cleanup/rules/{identifier}")
    def change(identifier: int, body: CleanupRule) -> dict[str, Any]:
        try:
            return rules.update(identifier, body.rule())
        except KeyError as error:
            raise HTTPException(404, "This rule does not exist.") from error
        except ValueError as error:
            raise HTTPException(400, str(error)) from error

    @app.delete("/api/media/cleanup/rules/{identifier}")
    def remove(identifier: int) -> dict[str, Any]:
        rules.remove(identifier)
        return state()

    @app.post("/api/media/cleanup/candidates/{identifier}/keep")
    def keep(identifier: int) -> dict[str, Any]:
        try:
            rules.keep(identifier)
        except KeyError as error:
            raise HTTPException(404, "This item is no longer listed.") from error
        return state()

    @app.delete("/api/media/cleanup/kept/{identifier}")
    def unkeep(identifier: int) -> dict[str, Any]:
        rules.unkeep(identifier)
        return state()

    @app.post("/api/media/cleanup/evaluate")
    def evaluate() -> dict[str, int]:
        return {"trashed": len(rules.evaluate(clients))}
