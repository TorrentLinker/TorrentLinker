"""What the desktop window does for the page it shows: folders, films, sound and native questions.

These routes exist only in the desktop app, on this computer's own address, and none declares a
Permission: they are the Owner's alone. A page names a library item, never a path to open.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Literal, Protocol
from urllib.parse import parse_qs, unquote, urlsplit

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from torrentlinker.c411_window import Accept, Logins, LoginWindow
    from torrentlinker.disk_rename import DiskRenamePlan


class Host(Protocol):
    """The window. Every call comes from a server thread and may wait for the person."""

    def choose(self, start: str, file: bool) -> str: ...
    def play(self, client: str, ids: list[str], index: int) -> None: ...
    def preview(self, client: str, identifier: str) -> None: ...
    def sound(self, command: dict[str, Any]) -> None: ...
    def approve_renames(self, plan: DiskRenamePlan) -> bool: ...
    def tray(self) -> bool: ...  # answered at once
    def login_window(self, accept: Accept, logins: Callable[[], Logins]) -> LoginWindow: ...


class Choice(BaseModel):
    path: str = Field(default="", max_length=4096)
    file: bool = False


class Playing(BaseModel):
    client_id: str = Field(max_length=100)
    media_ids: list[str] = Field(min_length=1, max_length=20000)
    index: int = Field(default=0, ge=0)
    preview: bool = False


class Sound(BaseModel):
    token: int
    action: Literal["load", "play", "pause", "seek", "volume", "rate", "stop"]
    value: float = Field(default=0, ge=0, le=1e7)
    url: str = Field(default="", max_length=4096)


def desktop_routes(app: FastAPI, setup: Any, media: Any, host: Host) -> None:
    @app.post("/api/desktop/choose")
    def choose(body: Choice) -> dict[str, str]:
        path = host.choose(body.path, body.file)
        if path:
            setup.owner_chose(path)
        return {"selected": path}

    @app.post("/api/desktop/play")
    def play(body: Playing) -> dict[str, bool]:
        """Films go to the window's own player, which reads the formats a page cannot."""
        if body.index >= len(body.media_ids):
            raise HTTPException(400, "Choose an item of this list.")
        identifier = body.media_ids[body.index]
        if body.preview:
            host.preview(body.client_id, identifier)
            return {"native": True}
        if media.detail(body.client_id, identifier)["kind"] != "video":
            return {"native": False}
        host.play(body.client_id, body.media_ids, body.index)
        return {"native": True}

    @app.post("/api/desktop/sound")
    def sound(body: Sound) -> dict[str, bool]:
        command: dict[str, Any] = {"token": body.token, "action": body.action, "value": body.value}
        if body.action == "load":
            parts = urlsplit(body.url)
            before, _, rest = parts.path.partition("/api/media/items/")
            identifier, _, end = rest.partition("/")
            client = parse_qs(parts.query).get("client_id", [""])[0]
            if end != "stream" or not identifier or not client:
                raise HTTPException(400, "Unknown sound.")
            try:
                command["path"] = str(media.resolve(client, unquote(identifier)))
            except (OSError, ValueError) as error:
                raise HTTPException(404, setup.secrets.redact(str(error))) from error
        host.sound(command)
        return {"ok": True}
