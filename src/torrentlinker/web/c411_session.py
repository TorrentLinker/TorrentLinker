"""The Owner's c411 session in the Web UI: its state, its settings and the sign-in window.

None of these routes declares a Permission, so they are the Owner's alone. The window's picture is
an ordinary image the settings page loads from here; what the person types passes through and is
neither logged nor kept. The window's own browser may save the login, when the person tells it to.
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field

from torrentlinker.c411_session import C411Session
from torrentlinker.c411_window import LoginWindow, missing
from torrentlinker.web.desktop import Host
from torrentlinker.web.setup import Setup


class Opening(BaseModel):
    width: int = Field(ge=1, le=10000)
    height: int = Field(ge=1, le=10000)
    scale: float = Field(default=1.0, ge=0.1, le=10)
    language: Literal["en", "fr"] = "en"


class Inputs(BaseModel):
    events: list[dict[str, Any]] = Field(max_length=200)


class Switch(BaseModel):
    enabled: bool


def c411_session_routes(app: FastAPI, setup: Setup, host: Host | None = None) -> LoginWindow:
    def held() -> C411Session:
        session = setup.profile_workspace().session
        if session is None:
            raise HTTPException(404, "No c411 session here.")
        return session

    def accept(*found: Any) -> None:
        held().sign_in(*found)

    window = LoginWindow(accept, logins=held) if host is None else host.login_window(accept, held)

    def state() -> dict[str, Any]:
        workspace, lacking = setup.profile_workspace(), "" if host else missing()
        with workspace.lock:
            on, extension = workspace.own_session, workspace.extension_paired
            downloads = workspace.session_downloads
        return {
            **held().state(),
            **window.state(),
            "missing": lacking,
            "own_window": host is not None,  # it opens beside the app, not inside its page
            "downloads": downloads,
            "extension": extension,
            # The extension's own tab stays only while it does the work, or has to.
            "extension_tab": not on and (extension or bool(lacking)),
        }

    @app.get("/api/c411-session")
    def session_state() -> dict[str, Any]:
        return state()

    @app.post("/api/c411-session/open")
    def session_open(body: Opening) -> dict[str, Any]:
        try:
            setup.profile_workspace().community_account()  # the API key says whose session it is
            window.open(body.width, body.height, body.scale, body.language)
        except ValueError as error:
            raise HTTPException(409, str(error)) from error
        return state()

    @app.get("/api/c411-session/frame")
    def session_frame() -> Response:
        frame = window.frame()
        if frame is None:
            raise HTTPException(410, "The window is closed.")
        return Response(frame, media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    @app.post("/api/c411-session/input")
    def session_input(body: Inputs) -> dict[str, Any]:
        try:
            for event in body.events:
                window.input(event)
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        return window.state()

    @app.post("/api/c411-session/close")
    def session_close() -> dict[str, Any]:
        window.close()
        return state()

    @app.post("/api/c411-session/done")
    def session_done() -> dict[str, Any]:
        window.finish()
        return state()

    @app.post("/api/c411-session/forget")
    def session_forget() -> dict[str, Any]:
        held().forget_login()
        return state()

    @app.post("/api/c411-session/warn")
    def session_warn(body: Switch) -> dict[str, Any]:
        held().set_warn(body.enabled)
        return state()

    @app.post("/api/c411-session/downloads")
    def session_downloads(body: Switch) -> dict[str, Any]:
        try:
            setup.profile_workspace().set_session_downloads(body.enabled)
        except ValueError as error:
            raise HTTPException(409, str(error)) from error
        return state()

    @app.post("/api/c411-session/unpair")
    def session_unpair() -> dict[str, Any]:
        setup.profile_workspace().disconnect()  # the extension only: the session goes on
        return state()

    @app.post("/api/c411-session/sign-out")
    def session_sign_out() -> dict[str, Any]:
        window.close()
        held().sign_out()
        return state()

    return window
