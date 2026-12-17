"""Requests and Wishes: what a Member asks for instead of downloading (ADR-0022, ADR-0028).

A Member's Request names a Tracker Film, never a release: the Approver chooses the release
when accepting (an Owner's own Request still names its release). A Wish names only a title,
for an Approver to find. Both start `pending`. A Request goes `accepted` → `sent` →
`downloading` → `available`, or ends `refused`, `cancelled` or `expired`; `send_failed` when
an accepted release could not reach the Torrent Client. A Wish resolved to a release becomes
an accepted Request.

Members asking for the same film while it is pending share one Request: each keeps their own
row (timeline, notification, cancel), linked by the film's identifier, and the Approver answers
them together. The group is charged min(the size quoted at the first ask, the chosen size),
split equally; `size` is a Member's share, `chosen_size` the real size for the Owner's margin.

Caps are checked at sending: accepted this week plus pending stay under the weekly count and
size, and pending under the pending cap. The week runs Monday 00:00 to Sunday 24:00, server
time. Refused, cancelled and expired ones give their slot and size back. They live in
`accounts.sqlite` with their timelines, and stay after their Member is deleted.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from datetime import time as midnight
from uuid import NAMESPACE_URL, uuid4, uuid5

from torrentlinker.accounts import OWNER, Accounts, Caps
from torrentlinker.sqlite_support import migration

EXPIRY = 14 * 86400  # a Request or Wish pending this long expires
ACCEPTED = ("accepted", "sent", "send_failed", "downloading", "available")
OPEN = ("pending", *ACCEPTED)
STATES = (*OPEN, "refused", "cancelled", "expired")


# Deleting a Member leaves their request history intact.
SCHEMA = """
CREATE TABLE IF NOT EXISTS requests (
    id TEXT PRIMARY KEY, account TEXT NOT NULL, kind TEXT NOT NULL,
    state TEXT NOT NULL, title TEXT NOT NULL, year TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '', infohash TEXT, release TEXT, size INTEGER,
    created REAL NOT NULL, updated REAL NOT NULL, accepted REAL,
    answered_by TEXT, answer TEXT NOT NULL DEFAULT '',
    seen INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS requests_account ON requests(account, state);
CREATE TABLE IF NOT EXISTS request_events (
    request TEXT NOT NULL REFERENCES requests(id) ON DELETE CASCADE,
    at REAL NOT NULL, state TEXT NOT NULL, actor TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT ''
);
"""


def week(now: float) -> tuple[float, float]:
    """This week's Monday 00:00 and next Monday 00:00, server time."""
    day = datetime.fromtimestamp(now).date()
    monday = datetime.combine(day - timedelta(days=day.weekday()), midnight())
    return monday.timestamp(), (monday + timedelta(days=7)).timestamp()


def title_key(title: str, year: str = "") -> str:
    """The key a Request with no TMDb id shares: its normalised title and year (ADR-0033)."""
    import hashlib
    import re
    import unicodedata

    plain = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode().casefold()
    plain = re.sub(r"[^a-z0-9]+", " ", plain).strip()
    return "title-" + hashlib.sha1(f"{plain}|{year}".encode()).hexdigest()[:12]


class CapReached(ValueError):
    """A cap refuses the Request: which one (count, size or pending), and when it resets."""

    def __init__(self, message: str, cap: str, reset: float | None):
        super().__init__(message)
        self.cap, self.reset = cap, reset


@dataclass(frozen=True)
class FilmAsk:
    """The Tracker Film a Member asks for, with the size of the release pre-selected for it."""

    film: str
    title: str
    year: str
    size: int
    # What one Member's ask for a series made together (Demandes shows it as one card):
    ask_id: str = ""  # shared by the season rows of the ask
    scope: str = ""  # "series" (the whole series) or "seasons"
    follow: bool = False  # the Member also asked to follow the series


@dataclass(frozen=True)
class Release:
    """The tracker release a Request names."""

    infohash: str
    name: str
    size: int
    title: str
    year: str = ""


class Requests:
    def __init__(self, accounts: Accounts):
        self.accounts = accounts
        self.db, self.lock = accounts.db, accounts.lock
        with self.lock, migration(self.db, SCHEMA):
            columns = {row[1] for row in self.db.execute("PRAGMA table_info(requests)")}
            if "origin_kind" not in columns:
                self.db.execute(
                    "ALTER TABLE requests ADD COLUMN origin_kind TEXT NOT NULL DEFAULT 'request'"
                )
                self.db.execute("UPDATE requests SET origin_kind=kind")
            for name, kind in (
                ("film", "TEXT"),
                ("quoted", "INTEGER"),
                ("chosen_size", "INTEGER"),
                ("client_id", "TEXT"),
                ("destination", "TEXT"),
                ("send_group", "TEXT"),
                ("ask_id", "TEXT"),
                ("scope", "TEXT"),
                ("follow_asked", "INTEGER"),
                ("snapshot", "TEXT"),
            ):
                if name not in columns:
                    self.db.execute(f"ALTER TABLE requests ADD COLUMN {name} {kind}")
            self.db.execute("CREATE INDEX IF NOT EXISTS requests_film ON requests(film, state)")
            self._wishes_become_requests()
            self._cancel_impossible_seasons()

    def _cancel_impossible_seasons(self) -> None:
        """A pending season Request above 99 came from the old parser reading S02E02 as S202:
        no series has such a season. Cancelled with a note; once none is left it finds nothing."""
        rows = self.db.execute(
            "SELECT id, film FROM requests WHERE state='pending' AND film GLOB '*:[0-9][0-9][0-9]*'"
        ).fetchall()
        for row in rows:
            tail = row["film"].rsplit(":", 1)[-1]
            if tail.isdigit() and int(tail) > 99:
                self._move(
                    row["id"],
                    "cancelled",
                    "",
                    f"Saison inexistante : S{int(tail) // 100:02d}E{int(tail) % 100:02d} "
                    f"avait été lu comme saison {tail}.",
                )

    def _wishes_become_requests(self) -> None:
        """ADR-0033: a pending Wish is a Request keyed by its title and year, still waiting for
        the Approver to find a release. Its origin stays `wish`. Runs on every start; once the
        Wishes are Requests it finds nothing."""
        rows = self.db.execute(
            "SELECT id, title, year FROM requests WHERE kind='wish' AND state='pending' "
            "AND film IS NULL"
        ).fetchall()
        keys = set()
        for row in rows:
            key = title_key(row["title"], row["year"])
            self.db.execute(
                "UPDATE requests SET kind='request', film=?, quoted=NULL WHERE id=?",
                (key, row["id"]),
            )
            keys.add(key)
        for key in keys:
            self._rebalance(key)

    # -- What Demandes needs to show a pending ask, kept with it (ADR-0037) -----------------------

    def snapshots(self, ids: list[str]) -> dict[str, dict]:
        """The stored snapshot of each of these Requests that has a readable one."""
        found: dict[str, dict] = {}
        with self.lock:
            for start in range(0, len(ids), 500):
                chunk = ids[start : start + 500]
                for row in self.db.execute(
                    f"SELECT id, snapshot FROM requests WHERE snapshot IS NOT NULL "
                    f"AND id IN ({','.join('?' * len(chunk))})",
                    chunk,
                ):
                    try:
                        value = json.loads(row["snapshot"])
                    except ValueError:
                        continue
                    if isinstance(value, dict):
                        found[row["id"]] = value
        return found

    def set_snapshot(self, film: str, snapshot: dict) -> None:
        """Keep one snapshot on every pending Request for this film key: Members asking for the
        same film share one card, so they share what was found for it."""
        text = json.dumps(snapshot, default=str)
        with self.lock, self.db:
            self.db.execute(
                "UPDATE requests SET snapshot=? WHERE film=? AND state='pending'", (text, film)
            )

    def pending_seasons(self, series: str) -> list[int]:
        """The seasons of this series (a `view.split_key` series id) asked for and still pending."""
        with self.lock:
            rows = self.db.execute(
                "SELECT film FROM requests WHERE state='pending' AND film LIKE ?",
                (series.replace("%", "").replace("_", "") + ":%",),
            ).fetchall()
        seasons = set()
        for row in rows:
            tail = row["film"].rsplit(":", 1)[-1]
            if tail.isdigit() and row["film"].rsplit(":", 1)[0] == series:
                seasons.add(int(tail))
        return sorted(seasons)

    def recover_sends(self) -> None:
        """A restart cannot prove whether a claimed send reached the client; require Retry."""
        with self.lock:
            rows = self.db.execute("SELECT id FROM requests WHERE state='accepted'").fetchall()
            for row in rows:
                self.move(
                    row["id"],
                    "send_failed",
                    "",
                    "Server restarted during send. Check the client and retry.",
                )

    def quota(self, account: str, now: float | None = None) -> dict:
        """What the account may still ask for this week; None where it has no cap."""
        now = time.time() if now is None else now
        start, reset = week(now)
        caps = self.accounts.caps(account) if account != OWNER else Caps()
        with self.lock:
            pending = self.db.execute(
                "SELECT COUNT(*), COALESCE(SUM(size),0) FROM requests "
                "WHERE account=? AND state='pending'",
                (account,),
            ).fetchone()
            accepted = self.db.execute(
                f"SELECT COUNT(*), COALESCE(SUM(size),0) FROM requests WHERE account=? "
                f"AND state IN ({','.join('?' * len(ACCEPTED))}) AND accepted>=?",
                (account, *ACCEPTED, start),
            ).fetchone()
        count, size = pending[0] + accepted[0], pending[1] + accepted[1]

        def left(cap: int | None, used: int) -> int | None:
            return None if cap is None else max(0, cap - used)

        return {
            "requests_left": left(caps.requests_per_week, count),
            "bytes_left": left(caps.bytes_per_week, size),
            "pending_left": left(caps.pending, pending[0]),
            "reset": reset,
        }

    def _check(self, account: str, size: int, now: float) -> None:
        quota = self.quota(account, now)
        reset = datetime.fromtimestamp(quota["reset"]).strftime("%A %d %B")
        if quota["pending_left"] == 0:
            raise CapReached(
                "Too many Requests are waiting for an answer: wait until one is answered.",
                "pending",
                None,
            )
        if quota["requests_left"] == 0:
            raise CapReached(
                f"Weekly quota reached. Next Request possible on {reset}.", "count", quota["reset"]
            )
        if quota["bytes_left"] is not None and size > quota["bytes_left"]:
            raise CapReached(
                f"This release is larger than what is left this week. More on {reset}.",
                "size",
                quota["reset"],
            )

    def ask(self, account: str, release: Release, now: float | None = None) -> dict:
        """A Request for a tracker release, refused with its reason when a cap is reached."""
        now = time.time() if now is None else now
        self.expire(now)
        with self.lock, self.db:
            if self.db.execute(
                f"SELECT 1 FROM requests WHERE account=? AND infohash=? "
                f"AND state IN ({','.join('?' * len(OPEN))})",
                (account, release.infohash, *OPEN),
            ).fetchone():
                raise ValueError("You have already asked for this release.")
            self._check(account, release.size, now)
            identifier = self._add(
                account,
                "request",
                release.title,
                release.year,
                "",
                now,
                infohash=release.infohash,
                release=release.name,
                size=release.size,
            )
        return self.get(identifier)

    def ask_film(
        self,
        account: str,
        ask: FilmAsk,
        now: float | None = None,
        *,
        source_record: tuple[str, str] | None = None,
    ) -> dict:
        """A Member's Request for a Tracker Film, with no release. The quota is checked against
        the pre-selected release's size, shared with the Members already asking for the film
        (decisions 5, 13, 15 and 17). It joins a pending Request for the film, and expires
        with it, not 14 days after the join."""
        now = time.time() if now is None else now
        self.expire(now)
        with self.lock, self.db:
            identifier = ""
            if source_record:
                key = json.dumps([account, *source_record, ask.film])
                identifier = uuid5(NAMESPACE_URL, "torrentlinker/import/request/" + key).hex
                # Serialize the replay check and insert even across server connections.
                if not self.db.in_transaction:
                    self.db.execute("BEGIN IMMEDIATE")
                if self.db.execute("SELECT 1 FROM requests WHERE id=?", (identifier,)).fetchone():
                    return self.get(identifier)
            if self.db.execute(
                f"SELECT 1 FROM requests WHERE account=? AND film=? "
                f"AND state IN ({','.join('?' * len(OPEN))})",
                (account, ask.film, *OPEN),
            ).fetchone():
                raise ValueError("You have already asked for this film.")
            group = self.db.execute(
                "SELECT created, quoted FROM requests WHERE film=? AND state='pending' "
                "ORDER BY created",
                (ask.film,),
            ).fetchall()
            base = (group[0]["quoted"] if group else ask.size) or 0
            self._check(account, -(-base // (len(group) + 1)), now)
            # No quote (a TMDb title no Catalogue holds): the real size is charged at acceptance.
            identifier = self._add(
                account, "request", ask.title, ask.year, "", now, film=ask.film,
                quoted=base or None, identifier=identifier,
            )  # fmt: skip
            if ask.ask_id:
                self.db.execute(
                    "UPDATE requests SET ask_id=?, scope=?, follow_asked=? WHERE id=?",
                    (ask.ask_id, ask.scope, int(ask.follow), identifier),
                )
            if group:
                self.db.execute(
                    "UPDATE requests SET created=? WHERE id=?", (group[0]["created"], identifier)
                )
            self._rebalance(ask.film)
        return self.get(identifier)

    def fits(self, account: str, share: int, now: float | None = None) -> bool:
        """Whether a download of this size still fits the account's weekly count and size."""
        quota = self.quota(account, now)
        return quota["requests_left"] != 0 and (
            quota["bytes_left"] is None or share <= quota["bytes_left"]
        )

    def charge_download(
        self,
        account: str,
        *,
        title: str,
        year: str,
        infohash: str,
        release: str,
        share: int,
        size: int,
        client_id: str,
        now: float | None = None,
    ) -> dict | None:
        """A followed series' download, charged to a Member when it is sent (ADR-0034): its
        share of the real size, counted in the week like an accepted Request. None when this
        download was already charged to them."""
        now = time.time() if now is None else now
        with self.lock, self.db:
            if self.db.execute(
                "SELECT 1 FROM requests WHERE account=? AND infohash=? AND origin_kind='follow'",
                (account, infohash),
            ).fetchone():
                return None
            identifier = uuid4().hex
            self.db.execute(
                "INSERT INTO requests (id, account, kind, origin_kind, state, title, year, "
                "infohash, release, size, chosen_size, created, updated, accepted, client_id, "
                "send_group, seen) VALUES (?,?,'request','follow','sent',?,?,?,?,?,?,?,?,?,?,?,0)",
                (identifier, account, title, year, infohash, release, share, size, now, now, now,
                 client_id, infohash),
            )  # fmt: skip
            self.db.execute(
                "INSERT INTO request_events VALUES (?,?,'sent','','')", (identifier, now)
            )
        return self.get(identifier)

    def _rebalance(self, film: str) -> None:
        """The pending Members of a film each carry an equal share of the quoted size."""
        rows = self.db.execute(
            "SELECT id, quoted FROM requests WHERE film=? AND state='pending' ORDER BY created, id",
            (film,),
        ).fetchall()
        for row in rows:
            self.db.execute(
                "UPDATE requests SET size=? WHERE id=?",
                (-(-row["quoted"] // len(rows)) if row["quoted"] is not None else 0, row["id"]),
            )

    def _group(self, row) -> list:
        """The rows answered together with this one: the same film, state and release."""
        if not row["film"]:
            return [row]
        return self.db.execute(
            "SELECT * FROM requests WHERE film=? AND state=? AND infohash IS ? "
            "AND send_group IS ? ORDER BY created, id",
            (row["film"], row["state"], row["infohash"], row["send_group"]),
        ).fetchall()

    def link_films(self, resolve: Callable[[str], str]) -> None:
        """Existing Requests keep working: where their release is in the film index, they get
        their film (review item 5). Wishes and unknown releases stay as they are."""
        with self.lock, self.db:
            rows = self.db.execute(
                f"SELECT id, infohash, size FROM requests WHERE film IS NULL AND infohash "
                f"IS NOT NULL AND state IN ({','.join('?' * len(OPEN))}) LIMIT 200",
                OPEN,
            ).fetchall()
            linked = set()
            for row in rows:
                if film := resolve(row["infohash"]):
                    self.db.execute(
                        "UPDATE requests SET film=?, quoted=?, chosen_size=? WHERE id=?",
                        (film, row["size"], row["size"], row["id"]),
                    )
                    linked.add(film)
            for film in linked:
                self._rebalance(film)

    def wish(self, account: str, title: str, year: str = "", note: str = "") -> dict:
        """A Wish is now a Request (ADR-0033): a title with no TMDb id, shared by title and year,
        for an Approver to find a release for."""
        now = time.time()
        title, year, note = title.strip(), year.strip(), note.strip()
        if not title or len(title) > 200:
            raise ValueError("Give the film's title.")
        if year and not (year.isdigit() and len(year) == 4):
            raise ValueError("Give the year with four digits, or leave it empty.")
        if len(note) > 500:
            raise ValueError("Keep the note under 500 characters.")
        self.expire(now)
        with self.lock, self.db:
            self._check(account, 0, now)
            key = title_key(title, year)
            if self.db.execute(
                f"SELECT 1 FROM requests WHERE account=? AND film=? "
                f"AND state IN ({','.join('?' * len(OPEN))})",
                (account, key, *OPEN),
            ).fetchone():
                raise ValueError("You have already asked for this film.")
            identifier = self._add(account, "request", title, year, note, now, film=key)
            self.db.execute("UPDATE requests SET origin_kind='wish' WHERE id=?", (identifier,))
            first = self.db.execute(
                "SELECT created FROM requests WHERE film=? AND state='pending' "
                "AND id<>? ORDER BY created",
                (key, identifier),
            ).fetchone()
            if first:
                self.db.execute(
                    "UPDATE requests SET created=? WHERE id=?", (first["created"], identifier)
                )
            self._rebalance(key)
        return self.get(identifier)

    def _add(
        self,
        account: str,
        kind: str,
        title: str,
        year: str,
        note: str,
        now: float,
        identifier: str = "",
        **release,
    ) -> str:
        identifier = identifier or uuid4().hex
        self.db.execute(
            "INSERT INTO requests (id, account, kind, state, title, year, note, infohash, "
            "release, size, created, updated, film, quoted) "
            "VALUES (?,?,?,'pending',?,?,?,?,?,?,?,?,?,?)",
            (
                identifier,
                account,
                kind,
                title,
                year,
                note,
                release.get("infohash"),
                release.get("release"),
                release.get("size"),
                now,
                now,
                release.get("film"),
                release.get("quoted"),
            ),
        )
        self.db.execute("UPDATE requests SET origin_kind=? WHERE id=?", (kind, identifier))
        self.db.execute(
            "INSERT INTO request_events VALUES (?,?,'pending',?,?)",
            (identifier, now, account, note),
        )
        return identifier

    def move(
        self, identifier: str, state: str, actor: str, note: str = "", now: float | None = None
    ) -> None:
        """Change a Request's state and note it in its timeline. A change the Member did not
        make is new to them until they have seen it."""
        with self.lock, self.db:
            self._move(identifier, state, actor, note, now)

    def _move(self, identifier, state, actor, note="", now=None):
        if state not in STATES:
            raise ValueError(f"Unknown Request state: {state}")
        now = time.time() if now is None else now
        row = self.db.execute(
            "SELECT account, accepted FROM requests WHERE id=?", (identifier,)
        ).fetchone()
        if row is None:
            raise KeyError(identifier)
        answered = actor != row["account"]
        self.db.execute(
            "UPDATE requests SET state=?, updated=?, seen=?, accepted=?, "
            "answered_by=CASE WHEN ? THEN ? ELSE answered_by END, "
            "answer=CASE WHEN ? THEN ? ELSE answer END WHERE id=?",
            (
                state,
                now,
                int(not answered),
                row["accepted"] if row["accepted"] or state not in ACCEPTED else now,
                answered and actor != "",
                actor,
                answered and bool(note),
                note,
                identifier,
            ),
        )
        self.db.execute(
            "INSERT INTO request_events VALUES (?,?,?,?,?)",
            (identifier, now, state, actor, note),
        )

    def review(self, group: bool = True) -> list[dict]:
        """Approvers see all Requests, their requesters, quotas and event history. Members
        asking for the same film in the same state are one entry, answered once."""
        self.expire()
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM requests WHERE state IN "
                "('pending','send_failed','accepted','sent','downloading') "
                "OR id IN (SELECT id FROM requests WHERE state NOT IN "
                "('pending','send_failed','accepted','sent','downloading') "
                "ORDER BY created DESC LIMIT 500) ORDER BY created DESC"
            ).fetchall()
            entries: dict[tuple, dict] = {}
            for row in rows:
                key = (
                    (row["film"], row["state"], row["infohash"], row["send_group"])
                    if group and row["film"]
                    else (row["id"],)
                )
                participant = {
                    "account": row["account"],
                    "reserved": row["size"] or 0,
                    "limits": self.approval_limits(row["account"], row["id"]),
                }
                if key in entries:
                    entry = entries[key]
                    entry["requesters"].append(self.accounts.display_name(row["account"]))
                    entry["participants"].append(participant)
                    entry["size"] = (entry["size"] or 0) + (row["size"] or 0)
                    if row["created"] < entry["created"]:  # the first ask names the group
                        entry["id"], entry["created"] = row["id"], row["created"]
                        entry["ask_id"] = row["ask_id"] or ""
                        entry["scope"] = row["scope"] or ""
                        entry["follow_asked"] = bool(row["follow_asked"])
                    continue
                entries[key] = {
                    **self._public(row),
                    "ask_id": row["ask_id"] or "",
                    "scope": row["scope"] or "",
                    "follow_asked": bool(row["follow_asked"]),
                    "client_id": row["client_id"] or "",
                    "destination": row["destination"] or "",
                    "account": row["account"],
                    "requester": self.accounts.display_name(row["account"]),
                    "requesters": [self.accounts.display_name(row["account"])],
                    "participants": [participant],
                    "quota": self.quota(row["account"]),
                    "approval_limits": participant["limits"],
                    "events": [
                        dict(event)
                        for event in self.db.execute(
                            "SELECT at,state,actor,note FROM request_events "
                            "WHERE request=? ORDER BY at",
                            (row["id"],),
                        )
                    ],
                }
            for entry in entries.values():
                entry["requester"] = ", ".join(entry["requesters"])
            return list(entries.values())

    def review_members(self) -> list[dict]:
        """Public identities and reservation totals visible to a Request approver."""
        start, _ = week(time.time())
        with self.lock:
            usage = {
                row["account"]: row
                for row in self.db.execute(
                    f"SELECT account, SUM(state='pending') AS pending, COUNT(*) AS count, "
                    f"COALESCE(SUM(size),0) AS bytes FROM requests WHERE state='pending' "
                    f"OR (state IN ({','.join('?' * len(ACCEPTED))}) AND accepted>=?) "
                    "GROUP BY account",
                    (*ACCEPTED, start),
                )
            }
            members = [(m["id"], m["name"]) for m in self.accounts.members()]
            if OWNER in usage:
                members.append((OWNER, self.accounts.display_name(OWNER)))
            result = []
            for identifier, name in members:
                caps = self.accounts.caps(identifier) if identifier != OWNER else Caps()
                used = usage.get(identifier)
                result.append(
                    {
                        "id": identifier,
                        "name": name,
                        "pending": used["pending"] if used else 0,
                        "count_used": used["count"] if used else 0,
                        "bytes_used": used["bytes"] if used else 0,
                        "count_limit": caps.requests_per_week,
                        "bytes_limit": caps.bytes_per_week,
                    }
                )
            return result

    def approval_limits(self, account: str, identifier: str) -> dict:
        caps = self.accounts.caps(account) if account != OWNER else Caps()
        start, _ = week(time.time())
        with self.lock:
            used = self.db.execute(
                "SELECT COUNT(*),COALESCE(SUM(size),0) FROM requests "
                "WHERE account=? AND accepted>=? AND id<>?",
                (account, start, identifier),
            ).fetchone()
        return {
            "count_left": None
            if caps.requests_per_week is None
            else max(0, caps.requests_per_week - used[0]),
            "bytes_left": None
            if caps.bytes_per_week is None
            else max(0, caps.bytes_per_week - used[1]),
        }

    def answer(
        self,
        identifier: str,
        actor: str,
        *,
        release: Release | None = None,
        note: str = "",
        client_id: str = "",
        destination: str = "",
        covered_ids: tuple[str, ...] = (),
        retry: bool = False,
        refuse: bool = False,
    ) -> dict:
        """Atomically claim a pending answer or failed send before any external action.

        A film's Request is answered for every Member asking for it: a refusal frees every
        slot; an acceptance charges each Member an equal share of min(the size quoted at the
        first ask, the chosen release's size), so a bigger release costs them nothing more."""
        self.expire()
        with self.lock, self.db:
            row = self.db.execute("SELECT * FROM requests WHERE id=?", (identifier,)).fetchone()
            if row is None:
                raise KeyError(identifier)
            expected = "send_failed" if retry else "pending"
            if row["state"] != expected:
                raise ValueError("This Request has already been answered or is being sent.")
            group = self._group(row)
            groups = [group]
            if retry and row["send_group"]:
                group = self.db.execute(
                    "SELECT * FROM requests WHERE send_group=? AND state=?",
                    (row["send_group"], expected),
                ).fetchall()
            elif covered_ids and not refuse:
                films = {row["film"]}
                for other_id in covered_ids:
                    other = self.db.execute(
                        "SELECT * FROM requests WHERE id=?", (other_id,)
                    ).fetchone()
                    if not other or other["state"] != expected:
                        raise ValueError("The covered season requests changed. Refresh the review.")
                    if other["film"] not in films:
                        groups.append(self._group(other))
                        films.add(other["film"])
                group = [member for season in groups for member in season]
            said = {member["id"]: note for member in group}
            if refuse:
                for member in group:
                    self._move(member["id"], "refused", actor, note)
            else:
                if release is None:
                    if not row["infohash"]:
                        raise ValueError("Choose a release for this Wish first.")
                    release = Release(
                        row["infohash"],
                        row["release"],
                        row["chosen_size"] or row["size"],
                        row["title"],
                        row["year"],
                    )
                group_size = -(-release.size // len(groups))
                shares = {}
                for season in groups:
                    quoted = season[0]["quoted"]
                    charged = group_size if quoted is None else min(quoted, group_size)
                    shares.update({m["id"]: -(-charged // len(season)) for m in season})
                batch = row["send_group"] if retry else identifier
                start, _ = week(time.time())
                for member in group:
                    share = member["size"] if retry else shares[member["id"]]
                    # The pending Request already reserves its original count and size.
                    owner = member["account"] == OWNER
                    caps = Caps() if owner else self.accounts.caps(member["account"])
                    used = self.db.execute(
                        "SELECT COUNT(*),COALESCE(SUM(size),0) FROM requests "
                        "WHERE account=? AND accepted>=? AND id<>?",
                        (member["account"], start, member["id"]),
                    ).fetchone()
                    over = (
                        caps.requests_per_week is not None
                        and used[0] + 1 > caps.requests_per_week
                        or caps.bytes_per_week is not None
                        and used[1] + share > caps.bytes_per_week
                    )
                    if over:
                        said[member["id"]] = (
                            note + "\nAccepted beyond the Member's weekly quota."
                        ).strip()
                    self.db.execute(
                        "UPDATE requests SET kind='request',infohash=?,release=?,size=?,"
                        "chosen_size=?,title=?,year=?,client_id=?,destination=?,send_group=? "
                        "WHERE id=?",
                        (
                            release.infohash,
                            release.name,
                            share,
                            release.size,
                            member["title"] if covered_ids or retry else release.title,
                            release.year,
                            client_id or member["client_id"],
                            destination or member["destination"],
                            batch or identifier,
                            member["id"],
                        ),
                    )
                    self._move(member["id"], "accepted", actor, said[member["id"]])
            for member in group:
                self.db.execute(
                    "UPDATE requests SET answered_by=?,answer=?,seen=0 WHERE id=?",
                    (actor, said[member["id"]], member["id"]),
                )
        return self.get(identifier)

    def move_group(self, identifier: str, state: str, actor: str, note: str = "") -> None:
        """Move the Request and every Member's row answered with it (same film and release)."""
        with self.lock, self.db:
            row = self.db.execute("SELECT * FROM requests WHERE id=?", (identifier,)).fetchone()
            if row is None:
                raise KeyError(identifier)
            group = (
                self.db.execute(
                    "SELECT * FROM requests WHERE send_group=? AND state=?",
                    (row["send_group"], row["state"]),
                ).fetchall()
                if row["send_group"]
                else self._group(row)
            )
            for member in group:
                self._move(member["id"], state, actor, note)

    def send_target(self, identifier):
        with self.lock:
            row = self.db.execute(
                "SELECT client_id,destination FROM requests WHERE id=?", (identifier,)
            ).fetchone()
        if row is None:
            raise KeyError(identifier)
        return row[0] or "", row[1] or ""

    def cancel(self, account: str, identifier: str) -> dict:
        """The Member cancels their own Request or Wish while it is pending."""
        with self.lock:
            row = self.db.execute(
                "SELECT state FROM requests WHERE id=? AND account=?", (identifier, account)
            ).fetchone()
            if row is None:
                raise KeyError(identifier)
            if row["state"] != "pending":
                raise ValueError("Only a pending Request can be cancelled.")
            with self.db:
                self.move(identifier, "cancelled", account)
                found = self.db.execute(
                    "SELECT film FROM requests WHERE id=?", (identifier,)
                ).fetchone()
                if found["film"]:
                    self._rebalance(found["film"])  # the others' shares grow back
        return self.get(identifier)

    def cancel_pending(self, account: str) -> None:
        """Before a Member is deleted: their pending Requests and Wishes are cancelled."""
        with self.lock:
            rows = self.db.execute(
                "SELECT id FROM requests WHERE account=? AND state='pending'", (account,)
            ).fetchall()
            for row in rows:
                self.cancel(account, row["id"])

    def expire(self, now: float | None = None) -> None:
        """Pending for 14 days: expired, and new to the Member."""
        now = time.time() if now is None else now
        with self.lock:
            rows = self.db.execute(
                "SELECT id FROM requests WHERE state='pending' AND created<?", (now - EXPIRY,)
            ).fetchall()
            for row in rows:
                self.move(row["id"], "expired", "", now=now)

    def get(self, identifier: str) -> dict:
        with self.lock:
            row = self.db.execute("SELECT * FROM requests WHERE id=?", (identifier,)).fetchone()
        if row is None:
            raise KeyError(identifier)
        return self._public(row)

    def mine(self, account: str) -> list[dict]:
        """The account's Requests and Wishes, newest first."""
        self.expire()
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM requests WHERE account=? ORDER BY created DESC LIMIT 200",
                (account,),
            ).fetchall()
            others = {
                r["film"]: r[1]
                for r in self.db.execute(
                    "SELECT film, COUNT(*) FROM requests WHERE state='pending' AND film IS NOT NULL"
                    " GROUP BY film"
                )
            }
        # A Member never learns who else asked, only that the Request is shared.
        return [
            {**self._public(r), "shared_with": others.get(r["film"], 1) - 1 if r["film"] else 0}
            for r in rows
        ]

    def seen(self, account: str) -> None:
        with self.lock, self.db:
            self.db.execute("UPDATE requests SET seen=1 WHERE account=?", (account,))

    def _public(self, row) -> dict:
        return {
            "id": row["id"],
            "kind": row["kind"],
            "state": row["state"],
            "title": row["title"],
            "year": row["year"],
            "note": row["note"],
            "infohash": row["infohash"] or "",
            "release": row["release"] or "",
            "size": row["size"],
            "film": row["film"] or "",
            "quoted": row["quoted"],
            "chosen_size": row["chosen_size"],
            "created": row["created"],
            "updated": row["updated"],
            "answered_by": (
                self.accounts.display_name(row["answered_by"]) if row["answered_by"] else ""
            ),
            "answer": row["answer"],
            "unread": not row["seen"],
            "origin": row["origin_kind"],
        }
