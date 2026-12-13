"""The Owner's daily, quota-limited Plan. The claim precedes every external send."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, model_validator

from torrentlinker.sqlite_support import concurrent
from torrentlinker.web.operations import JobRequest
from torrentlinker.web.plan_session import PlanSession


class DailyPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool = False
    at: str = Field(default="08:30", pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")
    daily_limit: int = Field(default=5, ge=1, le=1_000_000, strict=True)
    options: dict = Field(default_factory=dict)

    @model_validator(mode="after")
    def check_options(self):
        allowed = {
            "client_id",
            "client_ids",
            "client_budgets",
            "categories",
            "plan_goal",
            "minimum_torrents",
            "maximum_torrents",
            "limit_torrents",
            "maximum_bytes",
            "min_seeders",
            "max_seeders",
            "min_size",
            "max_size",
            "min_leechers",
            "max_leechers",
            "max_age_hours",
        }
        if self.options.keys() - allowed:
            raise ValueError("Choose only Plan options for the daily schedule.")
        if self.enabled and not self.options.get("client_id"):
            raise ValueError("Choose a Torrent Client for the scheduled Plan.")
        self.build_request()
        return self

    def build_request(self) -> JobRequest:
        request = JobRequest(kind="plan", **self.options)
        limit = (
            min(self.daily_limit, request.maximum_torrents)
            if request.limit_torrents
            else self.daily_limit
        )
        return JobRequest(
            kind="plan", **(self.options | {"limit_torrents": True, "maximum_torrents": limit})
        )


class PlanSchedule:
    def __init__(self, directory, jobs, operations):
        self.path = directory / "daily-plan.sqlite"
        self.jobs, self.operations = jobs, operations
        self.now = lambda: datetime.now().astimezone()
        with closing(concurrent(sqlite3.connect(self.path))) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS schedule (id INTEGER PRIMARY KEY CHECK(id=1), "
                "definition TEXT NOT NULL, revision INTEGER NOT NULL, last_day TEXT NOT NULL)"
            )

    @staticmethod
    def saved(directory: Path) -> DailyPlan:
        path = directory / "daily-plan.sqlite"
        if path.exists():
            with closing(sqlite3.connect(path)) as db:
                row = db.execute("SELECT definition FROM schedule WHERE id=1").fetchone()
            if row:
                return DailyPlan.model_validate_json(row[0])
        return DailyPlan()

    def view(self) -> dict:
        saved = self.saved(self.path.parent)
        now = self.now()
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT last_day FROM schedule WHERE id=1").fetchone()
        last = row[0] if row else ""
        today = now.date()
        # Today's send is still to come unless it ran, or was skipped at save time.
        following = today if last < today.isoformat() else today + timedelta(days=1)
        return {
            **saved.model_dump(),
            "timezone": now.tzname() or "",
            "last": last,
            "next": following.isoformat() if saved.enabled else "",
        }

    def check_clients(self, request: JobRequest):
        ops = self.operations(request.client_id)
        enabled = {p.id for p in ops.setup.settings.client_profiles if p.enabled}
        if {request.client_id, *request.client_ids} - enabled:
            raise ValueError("Choose enabled Torrent Clients for the daily Plan.")
        if any(value < 0 for value in request.client_budgets.values()):
            raise ValueError("Client budgets must be nonnegative byte counts.")
        ops.validate(request)
        return ops

    def save(self, body: DailyPlan) -> dict:
        if body.enabled:
            self.check_clients(body.build_request())
        now = self.now()
        # Saving never sends at once for a time that has already passed: the first run is
        # the next day's, and a day that already ran stays done.
        started = (
            now.date().isoformat() if body.enabled and now.strftime("%H:%M") >= body.at else ""
        )
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                "INSERT INTO schedule VALUES(1,?,1,?) ON CONFLICT(id) DO UPDATE SET "
                "definition=excluded.definition, revision=revision+1, "
                "last_day=max(last_day, excluded.last_day)",
                (body.model_dump_json(), started),
            )
        return self.view()

    def tick(self) -> str | None:
        now = self.now()
        day = now.date().isoformat()
        with self.jobs.lock, closing(sqlite3.connect(self.path)) as db:
            row = db.execute(
                "SELECT definition, revision FROM schedule WHERE id=1 AND last_day<?", (day,)
            ).fetchone()
            if not row:
                return None
            body = DailyPlan.model_validate_json(row[0])
            if not body.enabled or now.strftime("%H:%M") < body.at:
                return None
            client = body.options["client_id"]
            self.jobs.check_capacity("scheduled-plan", client, deduplicate=False)
            with db:
                claimed = db.execute(
                    "UPDATE schedule SET last_day=? WHERE id=1 AND revision=? AND last_day<?",
                    (day, row[1], day),
                ).rowcount
            if not claimed:
                return None

            def authorized():
                if self.now().date().isoformat() != day:
                    return False
                with closing(sqlite3.connect(self.path)) as current:
                    return bool(
                        current.execute(
                            "SELECT 1 FROM schedule WHERE id=1 AND revision=? AND last_day=?",
                            (row[1], day),
                        ).fetchone()
                    )

            return self.jobs.submit(
                "scheduled-plan",
                lambda stop, progress: self.execute(body, authorized, stop, progress),
                client_id=client,
                deduplicate=False,
            )

    def execute(self, body, authorized, stop, progress):
        if not authorized() or stop.is_set():
            return {"added": [], "skipped": True}
        request = body.build_request()
        owner = self.check_clients(request)
        # Keep the Owner's editable Plan and preferences intact. Use the same
        # operations class so desktop coordination and client checks still run.
        ops = type(owner)(owner.setup)
        ops.planner = PlanSession(ops.setup, ops.library, persistent=False)
        plan = ops.run(request, stop, progress)
        if plan.get("notice"):
            raise ValueError("Catalogue refresh failed. The scheduled Plan was not sent.")
        hashes = [row["hash"] for row in plan.get("rows", []) if not row["reseed"]][
            : body.daily_limit
        ]
        if not hashes or not authorized() or stop.is_set():
            return {"added": [], "skipped": True}
        return ops.run(
            JobRequest(
                kind="send-plan",
                client_id=request.client_id,
                plan_id=plan["plan_id"],
                plan_selection=hashes,
            ),
            stop,
            progress,
        )


def daily_plan_routes(app, directory, jobs, operations):
    schedule = app.state.plan_schedule = PlanSchedule(directory, jobs, operations)

    @app.get("/api/zen/plan/schedule")
    def daily_plan():
        return schedule.view()

    @app.post("/api/zen/plan/schedule")
    def save_daily_plan(body: DailyPlan):
        return schedule.save(body)

    return schedule
