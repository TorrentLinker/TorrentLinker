"""Account holders' remote controls for reporting Media players (#295)."""

import json
import time
from typing import Literal

from fastapi import HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator

from torrentlinker.web.permissions import Audience, needs

# Both normal players report every second. Allow for slow responses and scheduling delays.
LIVE_SECONDS = 15


class RemoteCommand(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    action: Literal["play", "pause", "back", "forward", "seek", "volume", "next", "stop"]
    position: float | None = Field(default=None, ge=0, le=8640000)
    volume: float | None = Field(default=None, ge=0, le=1)

    @model_validator(mode="after")
    def check_arguments(self):
        for action, field in (("seek", "position"), ("volume", "volume")):
            if (self.action == action) != (field in self.model_fields_set):
                raise ValueError(f"Only {action} takes {field}, and it needs that value.")
            if self.action == action and getattr(self, field) is None:
                raise ValueError(f"Supply a value for {field}.")
        return self

    def player_command(self, state, pending):
        if self.action == "stop":
            # Both player hosts already stop and clear the source for an empty queue.
            return {"action": "queue", "media_ids": []}
        if self.action in {"back", "forward"}:
            last = next(
                (c["position"] for c in reversed(pending) if c["action"] == "seek"),
                state["position"],
            )
            position = max(0, last + (10 if self.action == "forward" else -10))
            if state["duration"] > 0:
                position = min(position, state["duration"])
            return {"action": "seek", "position": position}
        if self.action == "seek" and (not state["duration"] or self.position > state["duration"]):
            raise HTTPException(422, "Choose a position within the current title.")
        return self.model_dump(exclude_none=True)


def describe_player(app, media, row, state):
    """One live player as the cards and Activité show it; None when it plays nothing a
    person could see (ended, finished, or a screen another player replaced)."""
    current = state.get("current_id")
    finished = state["duration"] > 0 and state["position"] >= state["duration"]
    if not current or state.get("ended") or finished:
        return None
    accounts = app.state.accounts
    screen = row["screen"]
    account, viewer = row["account"], row["viewer"]
    if screen and accounts.screen_player(screen, account, viewer) != row["id"]:
        return None
    watching = accounts.viewer_actor(account, viewer)
    if watching is None:
        return None
    try:
        item = media.visible(row["client"], current, watching)
    except (KeyError, ValueError):
        return None
    return {
        "id": row["id"],
        "account": account,
        "platform": row["platform"],
        "screen": accounts.screen_name(screen) if screen else "",
        "viewer": accounts.viewer(account, viewer)["name"]
        if viewer
        else accounts.display_name(account),
        "title": json.loads(item["body"]).get("title", ""),
        "position": state["position"],
        "duration": state["duration"],
        "paused": state["paused"],
        "volume": state["volume"],
        "bitrate": state.get("bitrate") or 0,
        "transcoding": bool(state.get("transcoding")),
        "has_next": state["index"] + 1 < len(state["queue"])
        or state["repeat"] == "all"
        or (len(state["queue"]) > 1 and state["shuffle"]),
    }


def live_players(app, media, account: str | None = None) -> list[dict]:
    """The players reporting now: one account's, or everyone's when `account` is None."""
    with media.lock:
        rows = media.db.execute(
            "SELECT * FROM media_sessions WHERE reported>=? "
            + ("AND account=? " if account is not None else "")
            + "ORDER BY reported DESC",
            (time.time() - LIVE_SECONDS, *(() if account is None else (account,))),
        ).fetchall()
        return [
            player
            for row in rows
            if (player := describe_player(app, media, row, json.loads(row["body"])))
        ]


def remote_player_routes(app, media):
    def describe(row, state):
        return describe_player(app, media, row, state)

    @app.get("/api/media/players")
    @needs(Audience.ACCOUNT_HOLDER)
    def listing(request: Request):
        return {"players": live_players(app, media, request.state.actor.account)}

    @app.post("/api/media/players/{identifier}/command")
    @needs(Audience.ACCOUNT_HOLDER)
    def control(identifier: str, body: RemoteCommand, request: Request):
        with media.session_write():
            row = media.db.execute(
                "SELECT * FROM media_sessions WHERE id=? AND account=? AND reported>=?",
                (identifier, request.state.actor.account, time.time() - LIVE_SECONDS),
            ).fetchone()
            if row is None:
                raise HTTPException(404, "Player unavailable.")
            state = json.loads(row["body"])
            player = describe(row, state)
            if player is None:
                raise HTTPException(404, "Player unavailable.")
            if body.action == "next" and not player["has_next"]:
                raise HTTPException(409, "No next item in this queue.")
            pending = media.cancel_track_request(state, json.loads(row["commands"]))
            command = body.player_command(state, pending)
            try:
                pending = media.append_command(state, pending, command)
            except ValueError as error:
                raise HTTPException(409, str(error)) from error
            media.db.execute(
                "UPDATE media_sessions SET body=?, commands=? WHERE id=?",
                (json.dumps(state), json.dumps(pending), identifier),
            )
            return {"sequence": command["sequence"]}
