"""Notification channels are Owner-configured; preferences and notices are account-private."""

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, Field

from torrentlinker.member_notifications import (
    RETENTION_DAYS,
    NoticeSettings,
    Notifications,
    Preferences,
    address,
)
from torrentlinker.web.permissions import Audience, needs


class Settings(NoticeSettings):
    password: str = Field(default="", max_length=1024)


class Seen(BaseModel):
    ids: list[int | str] | None = Field(default=None, max_length=1000)


class Recipient(BaseModel):
    email: str = Field(max_length=254)


class Subscription(BaseModel):
    endpoint: str = Field(max_length=2000)
    keys: dict[str, str] = Field(default_factory=dict)


def notification_routes(app: FastAPI, accounts, secrets, requests, approval) -> None:
    notices = Notifications(accounts, secrets, requests, approval)
    app.state.notifications = notices

    def answer(work):
        try:
            return work()
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        except Exception:
            raise HTTPException(
                502, "Notification delivery failed. Check the channel configuration."
            ) from None

    @app.get("/api/notifications")
    @needs(Audience.ACCOUNT_HOLDER)
    def listing(request: Request):
        notices.collect()
        actor = request.state.actor
        result = notices.grouped(actor.account)
        if actor.owner:
            replacements = app.state.agent_service.torrents_workspace.replacements()
            for batch in replacements.store.c411_notice_inbox(replacements.account())["notices"]:
                result["groups"].append(
                    {
                        "id": batch["id"],
                        "kind": "replacements",
                        "category": "torrents",
                        "event": "c411-replacements",
                        "who": "",
                        "removed": batch["removed"],
                        "superseded": batch["superseded"],
                        "count": 1,
                        "state": "",
                        "created": batch["created"],
                        "new": not batch["seen"],
                        "ids": [batch["id"]],
                        "target": {"page": "torrents", "replacements": True},
                        "items": [],
                    }
                )
            result["groups"].sort(key=lambda line: line["created"], reverse=True)
        result["unread"] = sum(1 for line in result["groups"] if line["new"])
        result["retention_days"] = RETENTION_DAYS
        return result

    @app.post("/api/notifications/seen")
    @needs(Audience.ACCOUNT_HOLDER)
    def seen(request: Request, body: Seen | None = None):
        """The lines shown (their notice ids) are read; no body marks everything."""
        actor = request.state.actor
        ids = None if body is None else body.ids
        numbers = None if ids is None else [i for i in ids if isinstance(i, int)]
        notices.seen(actor.account, numbers)
        if actor.owner and (ids is None or any(isinstance(i, str) for i in ids)):
            replacements = app.state.agent_service.torrents_workspace.replacements()
            replacements.store.see_c411_notice_batches(replacements.account())
        return {"ok": True}

    @app.get("/api/notifications/preferences")
    @needs(Audience.ACCOUNT_HOLDER)
    def preferences(request: Request):
        actor = request.state.actor
        config = notices.settings()
        public = (
            config.model_dump()
            if actor.owner
            else {
                key: getattr(config, key)
                for key in ("email_enabled", "browser_enabled", "defaults")
            }
        )
        return {
            "owner": actor.owner,
            "config": public,
            "preferences": notices.preferences(actor.account).model_dump(),
            "events": notices.event_names(actor.account),
        }

    @app.post("/api/notifications/preferences")
    @needs(Audience.ACCOUNT_HOLDER)
    def save_preferences(body: Preferences, request: Request):
        answer(lambda: notices.save_preferences(request.state.actor.account, body))
        return preferences(request)

    @app.post("/api/notifications/settings")
    def settings(body: Settings):
        answer(
            lambda: notices.save_settings(
                NoticeSettings.model_validate(body.model_dump()), body.password
            )
        )
        return {"ok": True}

    @app.post("/api/notifications/test-email")
    def test_email(body: Recipient):
        recipient = answer(lambda: address(body.email))
        answer(
            lambda: notices.send_email(
                recipient, "TorrentLinker", "Test notification", notices.settings().app_url
            )
        )
        return {"ok": True}

    @app.get("/api/notifications/push-key")
    @needs(Audience.ACCOUNT_HOLDER)
    def push_key():
        if not notices.settings().browser_enabled:
            raise HTTPException(400, "Browser notifications are disabled.")
        return {"key": notices.public_key()}

    @app.post("/api/notifications/subscription")
    @needs(Audience.ACCOUNT_HOLDER)
    def subscribe(body: Subscription, request: Request):
        answer(lambda: notices.subscribe(request.state.actor.account, body.model_dump()))
        return {"ok": True}

    @app.delete("/api/notifications/subscription")
    @needs(Audience.ACCOUNT_HOLDER)
    def unsubscribe(body: Subscription, request: Request):
        notices.unsubscribe(request.state.actor.account, body.endpoint)
        return {"ok": True}
