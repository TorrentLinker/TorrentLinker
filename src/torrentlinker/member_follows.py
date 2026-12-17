"""Members' follows with automatic download (#280; ADR-0034).

A Member asking for an airing series is offered a follow that downloads on its own, and may
take single episodes as they air. The Approver approves each follow once. From then on the
Owner's series follow machinery (`owner_series.py`) finds and sends releases, and every send is
charged its real size to the Members following the series, split equally, as an accepted
Request is. A download that a following Member's weekly quota cannot take waits for the Approver
instead of going. Stopping a follow stops what is charged to that Member; with no follower left
the series stops downloading.

A series the Owner already follows keeps the Owner's follow: Members joining it are not
charged and the Owner's own switches decide.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from typing import Any

from torrentlinker.member_requests import Requests

AIRING = ("Returning Series", "In Production")
WAITING = "member-quota"  # the note a series follow carries while a Member's quota holds a send


class MemberFollows:
    def __init__(self, requests: Requests, series: Any, accounts: Any) -> None:
        self.requests, self.series, self.accounts = requests, series, accounts
        self.db, self.lock = requests.db, requests.lock
        # Whether the Trackers show this TMDb series on air, for when TMDb gives no status (set
        # by the app: `series_airing`).
        self.tracker_airing: Callable[[str], bool] = lambda tmdb: False
        with self.lock, self.db:
            self.db.executescript(
                """
                CREATE TABLE IF NOT EXISTS member_follow (
                    id TEXT PRIMARY KEY, account TEXT NOT NULL, tmdb TEXT NOT NULL,
                    title TEXT NOT NULL, year TEXT NOT NULL DEFAULT '',
                    episodes INTEGER NOT NULL DEFAULT 0, seasons TEXT NOT NULL DEFAULT '[]',
                    state TEXT NOT NULL, created REAL NOT NULL, updated REAL NOT NULL,
                    answered_by TEXT NOT NULL DEFAULT '', answer TEXT NOT NULL DEFAULT '');
                CREATE INDEX IF NOT EXISTS member_follow_tmdb ON member_follow(tmdb, state);
                -- The series whose follow a Member made: only these charge Members.
                CREATE TABLE IF NOT EXISTS member_follow_series (
                    tmdb TEXT PRIMARY KEY, follow TEXT NOT NULL);
                """
            )
        series.gate = self.gate
        series.on_sent = self.charge

    # -- Reading -----------------------------------------------------------------------------

    def _public(self, row: Any) -> dict[str, Any]:
        """What the Member sees of their follow: never a release, a size or a source."""
        waiting = 0
        if row["state"] == "active":
            owned = self._owned(row["tmdb"])
            if owned:
                waiting = len(self.series._targets(owned)) if self._held(owned) else 0
        return {
            "id": row["id"], "tmdb": row["tmdb"], "title": row["title"], "year": row["year"],
            "episodes": bool(row["episodes"]), "state": row["state"],
            "waiting_for_approver": waiting, "answer": row["answer"], "created": row["created"],
        }  # fmt: skip

    def _held(self, series_id: str) -> bool:
        try:
            return self.series._row(series_id)["note"] == WAITING
        except ValueError:
            return False

    def _owned(self, tmdb: str) -> str:
        """The series follow a Member's follow made, "" when the Owner's own stands."""
        with self.lock:
            row = self.db.execute(
                "SELECT follow FROM member_follow_series WHERE tmdb=?", (tmdb,)
            ).fetchone()
        return row["follow"] if row else ""

    def mine(self, account: str) -> list[dict[str, Any]]:
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM member_follow WHERE account=? AND state<>'stopped' "
                "ORDER BY created DESC",
                (account,),
            ).fetchall()
        return [self._public(r) for r in rows]

    def _followers(self, tmdb: str) -> list[Any]:
        with self.lock:
            return self.db.execute(
                "SELECT * FROM member_follow WHERE tmdb=? AND state='active' ORDER BY created, id",
                (tmdb,),
            ).fetchall()

    # -- A Member follows, the Approver answers ----------------------------------------------

    def follow(
        self, account: str, tmdb: str, *, episodes: bool = False, seasons: list[int] | None = None
    ) -> dict[str, Any]:
        """Ask to follow an airing series with automatic download. ValueError when the series is
        not airing (TMDb's status, else the Trackers' releases), or the Member already follows
        it."""
        facts = self.series._facts(tmdb)
        if not facts.get("title"):
            raise KeyError(tmdb)
        status = facts.get("status")
        if status not in AIRING and (status or not self.tracker_airing(tmdb)):
            raise ValueError("This series is not airing: ask for its seasons instead.")
        with self.lock, self.db:
            if self.db.execute(
                "SELECT 1 FROM member_follow WHERE account=? AND tmdb=? "
                "AND state IN ('pending','active')",
                (account, tmdb),
            ).fetchone():
                raise ValueError("You already follow this series.")
            known = sorted(facts.get("seasons") or ())
            chosen = sorted(set(seasons)) if seasons else [n for n in known[-1:] if n > 0]
            if any(n < 1 for n in chosen):
                raise ValueError("Seasons are numbers from 1.")
            now = time.time()
            identifier = uuid.uuid4().hex
            self.db.execute(
                "INSERT INTO member_follow (id, account, tmdb, title, year, episodes, seasons, "
                "state, created, updated) VALUES (?,?,?,?,?,?,?,'pending',?,?)",
                (identifier, account, tmdb, facts["title"], facts.get("year", ""),
                 int(episodes), json_list(chosen), now, now),
            )  # fmt: skip
        return self.get(identifier)

    def get(self, identifier: str) -> dict[str, Any]:
        with self.lock:
            row = self.db.execute(
                "SELECT * FROM member_follow WHERE id=?", (identifier,)
            ).fetchone()
        if row is None:
            raise KeyError(identifier)
        return self._public(row)

    def _row(self, identifier: str) -> Any:
        with self.lock:
            row = self.db.execute(
                "SELECT * FROM member_follow WHERE id=?", (identifier,)
            ).fetchone()
        if row is None:
            raise KeyError(identifier)
        return row

    def review(self) -> dict[str, Any]:
        """For the Approver: follows to answer, and the sends held back by a Member's quota."""
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM member_follow WHERE state IN ('pending','active') ORDER BY created"
            ).fetchall()
            owned = self.db.execute("SELECT tmdb, follow FROM member_follow_series").fetchall()
        # Read the follow identities once. Building a full series card would scan the Library.
        member_owned = {row["tmdb"] for row in owned}
        owner_follows = (
            {row["tmdb"] for row in self.series._rows()} - member_owned if rows else set()
        )
        follows = [
            {
                "id": r["id"], "tmdb": r["tmdb"], "title": r["title"], "year": r["year"],
                "state": r["state"], "episodes": bool(r["episodes"]),
                "owner_follows": r["tmdb"] in owner_follows,
                "account": r["account"], "member": self.accounts.display_name(r["account"]),
            }
            for r in rows
        ]  # fmt: skip
        waiting = []
        for found in owned:
            try:
                row = self.series._row(found["follow"])
            except ValueError:
                continue
            members = [
                self.accounts.display_name(f["account"]) for f in self._followers(row["tmdb"])
            ]
            for t in self.series._targets(found["follow"]):
                if row["note"] == WAITING and t["ready_at"] <= self.series.f.clock():
                    release = t["release"]
                    waiting.append(
                        {
                            "series_id": found["follow"], "tmdb": row["tmdb"],
                            "title": row["title"], "target": t["target"],
                            "release": release["name"], "size": release["size"],
                            "tracker": release["indexer"], "members": members,
                        }
                    )  # fmt: skip
        return {"follows": follows, "waiting": waiting}

    def approve(self, identifier: str, actor: str, note: str = "") -> dict[str, Any]:
        """The Approver approves a follow, once: the series is followed with automatic download
        from now on, and its releases are charged to the Members following it."""
        row = self._row(identifier)
        if row["state"] != "pending":
            raise ValueError("This follow has already been answered.")
        self._answer(identifier, "active", actor, note)
        owned = self._owned(row["tmdb"])
        existing = self.series.by_tmdb(row["tmdb"])
        if existing is None:
            # Made idle, registered as the Members', then switched on: its first read must
            # already charge the Members, never go out as the Owner's.
            created = self.series.create(
                {
                    "tmdb": row["tmdb"], "auto": False, "upgrade": False, "retry": True,
                    "episodes": bool(row["episodes"]), "new_seasons": True,
                    "seasons": json_load(row["seasons"]),
                }
            )  # fmt: skip
            with self.lock, self.db:
                self.db.execute(
                    "INSERT OR REPLACE INTO member_follow_series VALUES (?,?)",
                    (row["tmdb"], created["id"]),
                )
            self.series.update(created["id"], {"auto": True})
        elif owned:
            seasons = sorted(set(existing["seasons"]) | set(json_load(row["seasons"])))
            wants = bool(row["episodes"]) or existing["episodes"]
            self.series.update(owned, {"auto": True, "episodes": wants, "seasons": seasons})
        return self.get(identifier)

    def refuse(self, identifier: str, actor: str, note: str = "") -> dict[str, Any]:
        if self._row(identifier)["state"] != "pending":
            raise ValueError("This follow has already been answered.")
        self._answer(identifier, "refused", actor, note)
        return self.get(identifier)

    def _answer(self, identifier: str, state: str, actor: str, note: str) -> None:
        with self.lock, self.db:
            self.db.execute(
                "UPDATE member_follow SET state=?, answered_by=?, answer=?, updated=? WHERE id=?",
                (state, actor, note, time.time(), identifier),
            )

    def stop(self, account: str, identifier: str) -> dict[str, Any]:
        """The Member stops their follow: nothing further is charged to them, and with no
        follower left the series stops downloading."""
        row = self._row(identifier)
        if row["account"] != account:
            raise KeyError(identifier)
        if row["state"] not in ("pending", "active"):
            raise ValueError("This follow is already over.")
        self._answer(identifier, "stopped", row["account"], "")
        owned = self._owned(row["tmdb"])
        if owned:
            left = self._followers(row["tmdb"])
            try:
                self.series.update(
                    owned,
                    {"auto": bool(left), "episodes": any(f["episodes"] for f in left)},
                )
            except ValueError:
                pass  # the Owner deleted the series follow
        return self.get(identifier)

    def cancel_all(self, account: str) -> None:
        """Before a Member is deleted: their follows stop."""
        for row in self.db.execute(
            "SELECT id FROM member_follow WHERE account=? AND state IN ('pending','active')",
            (account,),
        ).fetchall():
            self.stop(account, row["id"])

    def send_held(self, series_id: str, target: str) -> dict[str, Any]:
        """The Approver sends what a Member's quota held back. Only a series the Members'
        follows made can be sent here; the Members are charged as for any send."""
        with self.lock:
            known = self.db.execute(
                "SELECT 1 FROM member_follow_series WHERE follow=?", (series_id,)
            ).fetchone()
        if not known:
            raise ValueError("This series is not followed by Members.")
        return self.series.validate(series_id, target)

    # -- The sends of a followed series ------------------------------------------------------

    def _shares(self, tmdb: str, size: int) -> list[tuple[str, int]]:
        followers = self._followers(tmdb)
        if not followers:
            return []
        per_member, extra_bytes = divmod(size, len(followers))
        return [
            (f["account"], per_member + (index < extra_bytes)) for index, f in enumerate(followers)
        ]

    def gate(self, row: dict[str, Any], release: dict[str, Any]) -> bool:
        """May this automatic send go? Not when a following Member's quota cannot take their
        share (it then waits for the Approver), nor when no Member follows the series."""
        if not self._owned(row["tmdb"]):
            return True  # the Owner's own follow
        shares = self._shares(row["tmdb"], int(release["size"]))
        if not shares:
            return False
        if all(self.requests.fits(account, share) for account, share in shares):
            if row["note"] == WAITING:
                self.series._note(row["id"], "", "")
            return True
        self.series._note(row["id"], WAITING, "")
        return False

    def charge(
        self, series_id: str, release: dict[str, Any], *, auto: bool = True, upgrade: bool = False
    ) -> None:
        """Every send of a Member-followed series is charged to its followers, equally."""
        try:
            row = self.series._row(series_id)
        except ValueError:
            return
        if self._owned(row["tmdb"]) != series_id or not release.get("size"):
            return
        label = (
            f"{row['title']} · S{release['season']:02d}E{release['episode']:02d}"
            if release["kind"] == "episode"
            else f"{row['title']} · saison {release['season']}"
        )
        for account, share in self._shares(row["tmdb"], int(release["size"])):
            self.requests.charge_download(
                account, title=label, year=row["year"], infohash=release["hash"],
                release=release["name"], share=share, size=int(release["size"]),
                client_id=row["client"],
            )  # fmt: skip


def json_list(values: list[int]) -> str:
    import json

    return json.dumps(values)


def json_load(text: str) -> list[int]:
    import json

    return [int(n) for n in json.loads(text or "[]")]
