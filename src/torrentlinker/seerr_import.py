"""Import users and pending requests from Seerr (Overseerr, Jellyseerr) or Ombi (#272).

Read-only: the connector only issues GETs, and a write is refused before it leaves. A user is
proposed as a Member invited by a one-time link; nothing about their media-server account is read
beyond a display name, an email address and their quota: never a password, token or API key. A
pending request becomes a Request by its TMDb id (ADR-0033, #279): the same Request for a Tracker
Film or for a title no Catalogue holds, which the Approver then finds on any Indexer. Seerr's
quotas become the Member's weekly request cap.

Seerr: `{server}/api/v1`, `X-Api-Key`. Ombi: `{server}/api/v1`, `ApiKey` header, films only. The
response shapes are from the projects' public APIs and are UNVERIFIED against a live instance.
"""

from __future__ import annotations

import json
import math
import threading
from pathlib import Path
from typing import Any, Literal

import httpx

from torrentlinker import net
from torrentlinker.accounts import OWNER, Accounts, Actor, Caps, Permission
from torrentlinker.arr_sources import source_url
from torrentlinker.jellyfin_members import JellyfinMembers, identifier
from torrentlinker.member_requests import CapReached

Kind = Literal["seerr", "ombi"]
PAGE = 100
MAX_PAGES = 200
PENDING = 1  # Seerr's MediaRequestStatus: 1 pending approval, 2 approved, 3 declined
GRANTED = (Permission.FILMS, Permission.SERIES, Permission.REQUEST)


class Source:
    """One Seerr or Ombi, read with GET only."""

    def __init__(self, kind: Kind, base: str, key: str) -> None:
        if kind not in ("seerr", "ombi"):
            raise ValueError("Choose Seerr or Ombi.")
        self.kind, self.base = kind, source_url(base)
        if not key or key in self.base:
            raise ValueError("Enter the API key separately from the instance address.")
        self._key = key

    def get(self, path: str, **params: Any) -> Any:
        header = "X-Api-Key" if self.kind == "seerr" else "ApiKey"
        try:
            with net.client(torrent_client=True, timeout=20, follow_redirects=False) as http:
                response = http.request(
                    "GET", f"{self.base}/api/v1/{path}", headers={header: self._key}, params=params
                )
                response.raise_for_status()
                return response.json()
        except httpx.HTTPStatusError as error:
            raise ValueError(f"The instance returned HTTP {error.response.status_code}.") from None
        except (ValueError, httpx.HTTPError):
            raise ValueError("Could not read the instance API response.") from None

    def _pages(self, path: str, **params: Any) -> list[dict]:
        found: list[dict] = []
        for page in range(MAX_PAGES):
            answer = self.get(path, take=PAGE, skip=page * PAGE, **params)
            rows = answer.get("results") if isinstance(answer, dict) else None
            if not isinstance(rows, list):
                raise ValueError("Invalid response from the instance.")
            found += [r for r in rows if isinstance(r, dict)]
            if len(rows) < PAGE:
                return found
        raise ValueError("The instance has more rows than can be read.")

    def check(self) -> str:
        if self.kind == "ombi":
            self.get("Identity/Users")
            return "ombi"
        status = self.get("status")
        if not isinstance(status, dict) or "version" not in status:
            raise ValueError("This address did not identify itself as Seerr.")
        return str(status["version"])[:40]

    def users(self) -> list[dict]:
        """Whitelisted fields only: id, a name, an email and a quota."""
        found = []
        if self.kind == "ombi":
            for row in self.get("Identity/Users") or []:
                name = row.get("alias") or row.get("userName") or ""
                found.append(user(row.get("id"), name, row.get("emailAddress"), None))
            return found
        for row in self._pages("user"):
            name = row.get("displayName") or row.get("username") or row.get("jellyfinUsername")
            quota = self.get(f"user/{int(row['id'])}/quota")
            item = user(row.get("id"), name or "", row.get("email"), quota)
            if uid := identifier(row.get("jellyfinUserId")):
                item["jellyfin_user"] = uid
            found.append(item)
        return found

    def requests(self) -> list[dict]:
        """Every request with its state; only pending ones are imported."""
        found = []
        if self.kind == "ombi":
            for row in self.get("Request/movie") or []:
                tmdb = str(row.get("theMovieDbId") or "")
                if row.get("approved") or row.get("denied") or row.get("available"):
                    state = "other"
                else:
                    state = "pending"
                found.append(
                    request(row.get("id"), row.get("requestedUserId"), "movie", tmdb, [], state)
                )
            return found
        for row in self._pages("request", filter="all"):
            media: dict = row["media"] if isinstance(row.get("media"), dict) else {}
            seasons = [
                int(s["seasonNumber"])
                for s in row.get("seasons") or []
                if isinstance(s, dict) and str(s.get("seasonNumber", "")).isdigit()
            ]
            by: dict = row["requestedBy"] if isinstance(row.get("requestedBy"), dict) else {}
            found.append(
                request(
                    row.get("id"),
                    by.get("id"),
                    "tv" if row.get("type") == "tv" else "movie",
                    str(media.get("tmdbId") or ""),
                    seasons,
                    "pending" if row.get("status") == PENDING else "other",
                )
            )
        return found


def user(identifier: Any, name: Any, email: Any, quota: Any) -> dict:
    return {
        "id": str(identifier),
        "name": str(name or "").strip()[:100] or str(email or "").split("@")[0][:100],
        "email": str(email or "")[:254],
        "requests_per_week": weekly(quota),
    }


def request(identifier: Any, user_id: Any, kind: str, tmdb: str, seasons: list, state: str) -> dict:
    return {
        "id": str(identifier), "user": str(user_id), "type": kind,
        "tmdb_id": tmdb if tmdb.isdigit() else "", "seasons": seasons, "state": state,
    }  # fmt: skip


def weekly(quota: Any) -> int | None:
    """Seerr's quota is a count of requests per N days, one for films and one for series (0 is no
    limit). The Member's cap is a count per week: both limits added when both are set."""
    if not isinstance(quota, dict):
        return None
    total = 0
    for part in ("movie", "tv"):
        row = quota.get(part)
        limit, days = (row.get("limit"), row.get("days")) if isinstance(row, dict) else (0, 0)
        if isinstance(limit, int) and limit > 0 and isinstance(days, int) and days > 0:
            total += math.ceil(limit * 7 / days)
    return total or None


class SeerrImport:
    """The mapping of imported users and requests lives beside the accounts, so a second Import
    adds only what is new."""

    def __init__(
        self,
        directory: Path,
        accounts: Accounts,
        titles: Any,
        jellyfin: JellyfinMembers | None = None,
    ) -> None:
        self.accounts, self.titles = accounts, titles
        self.jellyfin = jellyfin
        self.lock = threading.Lock()
        self.legacy_journal: Path | None = directory / "seerr-import.json"
        with accounts.lock, accounts.db:
            accounts.db.execute(
                "CREATE TABLE IF NOT EXISTS imported_requests (source TEXT NOT NULL, "
                "remote_id TEXT NOT NULL, PRIMARY KEY(source,remote_id))"
            )

    def _migrate_journal(self) -> None:
        # A broken journal blocks only this import, before it creates any accounts.
        # Keep the original file for recovery and prefer existing SQLite rows on restart.
        with self.accounts.lock, self.accounts.db:
            path = self.legacy_journal
            if path is None:
                return
            try:
                legacy = json.loads(path.read_text())
                for source, done in legacy.items():
                    checked = set(done.get("jellyfin_checked", ()))
                    self.accounts.db.executemany(
                        "INSERT OR IGNORE INTO imported_members VALUES(?,?,?,?)",
                        (
                            (source, key, member, key in checked)
                            for key, member in done["users"].items()
                        ),
                    )
                    self.accounts.db.executemany(
                        "INSERT OR IGNORE INTO imported_requests VALUES(?,?)",
                        ((source, key) for key in done["requests"]),
                    )
            except FileNotFoundError:
                pass
            except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
                raise ValueError(
                    "Restore the previous Seerr import journal before importing."
                ) from error
        self.legacy_journal = None

    def _records(self, source: str) -> tuple[dict[str, str], set[str], set[str]]:
        self._migrate_journal()
        with self.accounts.lock:
            users = self.accounts.db.execute(
                "SELECT remote_id,account,jellyfin_checked FROM imported_members WHERE source=?",
                (source,),
            ).fetchall()
            requests = self.accounts.db.execute(
                "SELECT remote_id FROM imported_requests WHERE source=?", (source,)
            ).fetchall()
        return (
            {r["remote_id"]: r["account"] for r in users},
            {r["remote_id"] for r in users if r["jellyfin_checked"]},
            {r["remote_id"] for r in requests},
        )

    def preview(self, source: Source) -> dict:
        version = source.check()
        members, checked, imported_requests = self._records(self._key(source))
        users, requests = source.users(), source.requests()
        pending = [r for r in requests if r["state"] == "pending"]
        for row in users:
            row["imported"] = row["id"] in members
            row["needs_jellyfin_link"] = bool(
                self.jellyfin
                and row["imported"]
                and row.get("jellyfin_user")
                and row["id"] not in checked
            )
            row["pending_requests"] = sum(1 for r in pending if r["user"] == row["id"])
        return {
            "source": {"kind": source.kind, "version": version, "url": source.base},
            "users": users,
            "requests": {
                "pending": len(pending),
                "other": len(requests) - len(pending),
                "imported": sum(1 for r in pending if r["id"] in imported_requests),
            },
            "passwords": "never imported",
        }

    @staticmethod
    def _key(source: Source) -> str:
        return f"{source.kind}@{source.base}"

    def run(
        self,
        source: Source,
        *,
        users: list[str] | None,
        with_requests: bool,
        days: int,
        link,  # type: ignore[no-untyped-def]
    ) -> dict:
        """Invite the chosen users (all by default), then ask for their pending requests."""
        source.check()
        proposed = source.users()
        # Read both lists before creating invitations. An unavailable Source leaves them intact.
        requests = source.requests() if with_requests else []
        with self.lock:
            return self._apply(source, proposed, requests, users, days, link)

    def _apply(
        self,
        source: Source,
        proposed: list[dict],
        requests: list[dict],
        users: list[str] | None,
        days: int,
        link,
    ) -> dict:
        source_key = self._key(source)
        members, checked, imported_requests = self._records(source_key)
        wanted = {u["id"] for u in proposed} if users is None else set(users)
        server = ""
        if self.jellyfin and any(
            u.get("jellyfin_user") and u["id"] in wanted and u["id"] not in checked
            for u in proposed
        ):
            try:
                server = identifier(source.get("settings/jellyfin").get("serverId"))
            except (ValueError, AttributeError):
                pass  # Older Seerr versions still import by invitation.
        invited: list[dict] = []
        skipped: list[dict] = []
        for row in proposed:
            if row["id"] not in wanted:
                continue
            key = row["id"]
            token = ""
            if key not in members:
                if not row["name"]:
                    skipped.append({"user": key, "reason": "no_name"})
                    continue
                members[key], token = self.accounts.invite(
                    row["name"],
                    GRANTED,
                    Caps(requests_per_week=row["requests_per_week"]),
                    days=days,
                    inviter=OWNER,
                    source_record=(source_key, key),
                )
            account = members[key]
            reason = "already_imported"
            if self.jellyfin and server and row.get("jellyfin_user") and key not in checked:
                with self.accounts.lock, self.accounts.db:
                    claim = self.accounts.db.execute(
                        "UPDATE imported_members SET jellyfin_checked=1 "
                        "WHERE source=? AND remote_id=? AND jellyfin_checked=0",
                        (source_key, key),
                    )
                    if claim.rowcount:
                        if self.jellyfin.import_link(
                            account, server, row["jellyfin_user"], row["name"]
                        ):
                            reason = "jellyfin_linked"
                        else:
                            reason = "jellyfin_conflict"
                            self.accounts.db.execute(
                                "UPDATE imported_members SET jellyfin_checked=0 "
                                "WHERE source=? AND remote_id=?",
                                (source_key, key),
                            )
            if token:
                invited.append(
                    {
                        "user": key,
                        "name": row["name"],
                        "account": account,
                        "requests_per_week": row["requests_per_week"],
                        "link": link(token),
                    }
                )
            if not token or reason == "jellyfin_conflict":
                skipped.append({"user": key, "reason": reason})
        asked: list[dict] = []
        for row in requests:
            key = row["id"]
            if row["state"] != "pending" or key in imported_requests:
                continue
            outcome = self._ask(row, members.get(row["user"]), (source_key, key))
            if outcome["result"] != "no_member":
                with self.accounts.lock, self.accounts.db:
                    self.accounts.db.execute(
                        "INSERT OR IGNORE INTO imported_requests VALUES(?,?)", (source_key, key)
                    )
                imported_requests.add(key)
            asked.append(outcome)
        return {"invited": invited, "skipped": skipped, "requests": asked}

    def _ask(self, row: dict, account: str | None, source_record: tuple[str, str]) -> dict:
        found = {"request": row["id"], "tmdb_id": row["tmdb_id"], "type": row["type"]}
        if not account:
            return {**found, "result": "no_member"}
        actor: Actor | None = self.accounts.actor(account)
        if actor is None or not row["tmdb_id"]:
            return {**found, "result": "no_tmdb_id" if actor else "no_member"}
        if row["type"] == "tv" and not row["seasons"]:
            return {**found, "result": "no_seasons"}
        try:
            made = self.titles.ask(
                actor,
                row["tmdb_id"],
                row["type"],
                row["seasons"] if row["type"] == "tv" else None,
                source_record=source_record,
            )
        except CapReached:
            return {**found, "result": "cap_reached"}
        except PermissionError:
            return {**found, "result": "not_permitted"}
        except KeyError:
            return {**found, "result": "unknown_title"}
        except ValueError as error:
            return {**found, "result": "refused", "detail": str(error)}
        return {**found, "result": "request", "requests": [m["id"] for m in made]}
