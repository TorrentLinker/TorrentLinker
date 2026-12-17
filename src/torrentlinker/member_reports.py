"""A Member's problem report to the Owner, kept in accounts.sqlite (ADR-0038).

A Member writes what happened, what they expected and when, with their own few recent
requests. No log leaves the server for a Member's report. The Owner reads them in the Journal
and marks one handled, which notifies the Member through their notices.
"""

from __future__ import annotations

import json
import time
import uuid

from torrentlinker.accounts import OWNER

MAX_TEXT = 2000
RECENT = 5
EVENT = "report-handled"


class MemberReports:
    def __init__(self, accounts, notifications=None):
        self.accounts, self.notifications = accounts, notifications
        self.db, self.lock = accounts.db, accounts.lock
        with self.lock, self.db:
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS member_reports ("
                "id TEXT PRIMARY KEY, account TEXT REFERENCES accounts(id) ON DELETE CASCADE, "
                "what TEXT, expected TEXT, happened REAL, actions TEXT, language TEXT, "
                "created REAL, handled REAL)"
            )

    def create(
        self,
        account: str,
        what: str,
        expected: str,
        happened: float,
        actions: list[dict],
        language: str = "fr",
    ) -> str:
        if account == OWNER or self.accounts.actor(account) is None:
            raise PermissionError("Only a Member sends a report to the Owner.")
        what, expected = what.strip()[:MAX_TEXT], expected.strip()[:MAX_TEXT]
        if not what:
            raise ValueError("Say what happened.")
        identifier = uuid.uuid4().hex
        now = time.time()
        with self.lock, self.db:
            self.db.execute(
                "INSERT INTO member_reports VALUES (?,?,?,?,?,?,?,?,NULL)",
                (
                    identifier,
                    account,
                    what,
                    expected,
                    min(float(happened), now),
                    json.dumps(actions[:RECENT], ensure_ascii=False),
                    "en" if language == "en" else "fr",
                    now,
                ),
            )
        return identifier

    def listing(self) -> list[dict]:
        with self.lock:
            rows = self.db.execute(
                "SELECT r.*, a.name AS member FROM member_reports r "
                "LEFT JOIN accounts a ON a.id=r.account ORDER BY r.created DESC LIMIT 200"
            ).fetchall()
        return [
            {
                "id": row["id"],
                "from": row["member"] or "?",
                "what": row["what"],
                "expected": row["expected"],
                "when": row["happened"],
                "at": row["created"],
                "actions": json.loads(row["actions"] or "[]"),
                "state": "done" if row["handled"] else "new",
            }
            for row in rows
        ]

    def handled(self, identifier: str) -> bool:
        """Mark one handled and tell its Member; false when it is unknown or already handled."""
        with self.lock, self.db:
            row = self.db.execute(
                "SELECT account,what,language,handled FROM member_reports WHERE id=?",
                (identifier,),
            ).fetchone()
            if row is None or row["handled"]:
                return False
            self.db.execute(
                "UPDATE member_reports SET handled=? WHERE id=?", (time.time(), identifier)
            )
        if self.notifications is not None:
            english = row["language"] == "en"
            excerpt = row["what"].replace("\n", " ")
            excerpt = excerpt if len(excerpt) <= 80 else excerpt[:79] + "…"
            self.notifications.emit(
                row["account"],
                EVENT,
                ("Your report: " if english else "Votre signalement : ") + excerpt,
                "handled",
                note=(
                    "The owner has handled your report."
                    if english
                    else "Le propriétaire a traité votre signalement."
                ),
                dedup=f"report:{identifier}",
            )
        return True
