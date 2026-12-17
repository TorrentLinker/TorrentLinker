"""The Journal's routes (the Owner's alone) and a Member's report to the Owner (ADR-0038)."""

from __future__ import annotations

import time

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, Field

from torrentlinker.journal import Journal
from torrentlinker.member_reports import MAX_TEXT, MemberReports
from torrentlinker.web.permissions import Audience, needs


class Verbose(BaseModel):
    on: bool


class ReportAsk(BaseModel):
    what: str = Field(default="", max_length=MAX_TEXT)
    expected: str = Field(default="", max_length=MAX_TEXT)
    when: float = 0
    language: str = Field(default="fr", max_length=5)


def journal_routes(app: FastAPI, journal: Journal) -> None:
    """No route here is declared: a route without a declaration is the Owner's alone."""

    @app.get("/api/journal")
    def listing(kind: str = "", q: str = "", lang: str = "fr") -> dict:
        return journal.listing(
            kind if kind in ("error", "slow", "job", "report") else "", q[:200], lang
        )

    @app.post("/api/journal/verbose")
    def verbose(body: Verbose) -> dict:
        return {"verbose_until": journal.set_verbose(body.on)}

    @app.post("/api/journal/clear")
    def clear() -> dict:
        journal.clear()
        return {"ok": True}

    @app.get("/api/journal/download")
    def download() -> dict:
        return journal.download()

    @app.post("/api/journal/report")
    def report(body: ReportAsk) -> dict:
        if not body.what.strip():
            raise HTTPException(400, "Say what happened.")
        return journal.report(body.what, body.expected, body.when, body.language)

    @app.post("/api/journal/reports/{identifier}/done")
    def done(identifier: str) -> dict:
        if journal.reports is None or not journal.reports.handled(identifier):
            raise HTTPException(404, "This report is unknown or already handled.")
        return {"ok": True}


def member_report_routes(
    app: FastAPI,
    reports: MemberReports,
    recent_for,  # (account) -> list[dict]
) -> None:
    @app.get("/api/reports/recent-actions")
    @needs(Audience.ACCOUNT_HOLDER)
    def recent(request: Request) -> dict:
        return {"actions": recent_for(request.state.actor.account)}

    @app.post("/api/reports")
    @needs(Audience.ACCOUNT_HOLDER)
    def create(body: ReportAsk, request: Request) -> dict:
        """A Member's own report; the account is the signed-in one, never a field."""
        actor = request.state.actor
        try:
            identifier = reports.create(
                actor.account,
                body.what,
                body.expected,
                body.when or time.time(),
                recent_for(actor.account),
                body.language,
            )
        except PermissionError as error:
            raise HTTPException(403, str(error)) from error
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        return {"id": identifier}
