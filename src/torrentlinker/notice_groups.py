"""The Notifications page and bell list lines, not notices.

One line per ask (a Member's Request for a series and its seasons) or per batch (the same
Cross-seed event within a minute). Each carries the CURRENT state of what it is about, who
asked, the items it holds and where a click leads. The stored English `state` strings of
the notices never leave the server: the client labels each line from its event code.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from torrentlinker.member_notifications import Notifications

SAME_ASK = 60  # seconds: rows of one title by one Member created this close make one ask
BATCH = 60  # seconds: the same Cross-seed event this close makes one batch
LIMIT = 600  # notices read per listing, newest first
REQUEST_EVENTS = {
    "new-request",
    "new-wish",
    "cancelled",
    "accepted",
    "refused",
    "available",
    "wish-resolved",
    "request-cancelled",
}
NOTES_OF = {"cancelled", "request-cancelled", "refused"}  # events whose note says why
CATEGORY = {
    "invitation": "members",
    "locked": "members",
    "screen": "members",
    "cross-added": "torrents",
    "cross-failed": "torrents",
    "cross-review": "torrents",
    "cross-orphan": "torrents",
    "disk": "system",
    "margin": "system",
    "c411-session": "system",
    "torrent-damaged": "torrents",
    "report-handled": "system",
}
SEASON = re.compile(r" · saison (\d+)$")


def base_title(title: str) -> str:
    return SEASON.sub("", title)


def season_of(title: str) -> int | None:
    found = SEASON.search(title)
    return int(found.group(1)) if found else None


def ask_keys(rows: list) -> dict[str, str]:
    """Request id -> its ask. A row with an `ask_id` belongs to it; a row from before `ask_id`
    existed joins the same Member's rows of the same title created within a minute."""
    keys: dict[str, str] = {}
    last: dict[tuple[str, str], tuple[float, str]] = {}
    for row in sorted(rows, key=lambda r: (r["created"], r["id"])):
        if row["ask_id"]:
            keys[row["id"]] = f"ask:{row['ask_id']}"
            continue
        slot = (row["account"], base_title(row["title"]))
        before = last.get(slot)
        key = (
            before[1]
            if before and row["created"] - before[0] <= SAME_ASK
            else f"ask:{row['account']}:{int(row['created'])}:{row['id'][:8]}"
        )
        last[slot] = (row["created"], key)
        keys[row["id"]] = key
    return keys


def group_notices(notices: Notifications, account: str) -> dict:
    events = notices.event_names(account)
    lines: list[dict] = []
    if events:
        marks = ",".join("?" for _ in events)
        with notices.lock:
            rows = notices.db.execute(
                "SELECT n.id,n.event,n.title,n.state,n.note,n.created,n.seen,e.request AS request "
                "FROM notices n LEFT JOIN request_events e ON n.dedup='request:'||e.rowid "
                f"WHERE n.account=? AND n.event IN ({marks}) ORDER BY n.id DESC LIMIT {LIMIT}",
                (account, *events),
            ).fetchall()
            asked = {row["request"] for row in rows if row["request"]}
            requests = (
                notices.db.execute(
                    "SELECT id,account,title,state,created,updated,ask_id,origin_kind,film FROM "
                    "requests WHERE account IN (SELECT account FROM requests WHERE id IN "
                    f"({','.join('?' * len(asked))}))",
                    tuple(asked),
                ).fetchall()
                if asked
                else []
            )
        by_id = {row["id"]: row for row in requests}
        keys = ask_keys(requests)
        asks: dict[str, list] = {}
        for row in rows:
            request = by_id.get(row["request"]) if row["request"] else None
            if request is not None and row["event"] in REQUEST_EVENTS:
                asks.setdefault(keys[request["id"]], []).append(row)
        members: dict[str, list] = {}
        for request in requests:
            members.setdefault(keys[request["id"]], []).append(request)
        lines += [
            ask_line(notices, account, key, found, members[key], by_id)
            for key, found in asks.items()
        ]
        lines += other_lines(
            [
                r
                for r in rows
                if not (r["request"] and r["request"] in by_id and r["event"] in REQUEST_EVENTS)
            ]
        )
    lines.sort(key=lambda line: line["created"], reverse=True)
    return {"groups": lines}


def ask_line(notices, account, key, found, siblings, by_id) -> dict:
    first = by_id[found[0]["request"]]
    # Every row of the ask, not only those a notice names: the line shows the ask as it stands.
    rows = sorted(siblings, key=lambda r: (season_of(r["title"]) or 0, r["created"]))
    live = [r for r in rows if r["state"] not in ("cancelled", "expired")] or rows
    states = {r["state"] for r in live}
    notes: dict[str, str] = {}
    for row in reversed(found):  # oldest first: the latest word on a row wins
        if row["event"] in NOTES_OF and row["note"]:
            notes[row["request"]] = row["note"]
    seasons = [n for r in live if (n := season_of(r["title"])) is not None]
    mine = first["account"] == account
    wish = first["origin_kind"] == "wish"
    approver = any(row["event"] in ("new-request", "new-wish", "cancelled") for row in found)
    focus = next((r for r in live if r["state"] == "pending"), live[0])
    return {
        "id": key,
        "kind": "ask",
        "category": "requests",
        "event": found[0]["event"],
        "who": "" if mine else notices.accounts.display_name(first["account"]),
        "mine": mine,
        "wish": wish,
        "title": base_title(first["title"]),
        "seasons": sorted(set(seasons)),
        "count": len(live),
        "state": next(iter(states)) if len(states) == 1 else "partial",
        "created": max(row["created"] for row in found),
        "new": any(not row["seen"] for row in found),
        "ids": [row["id"] for row in found],
        "target": (
            {"page": "requests", "ask": first["ask_id"] or "", "request": focus["id"]}
            if approver
            else {"page": "media", "drawer": "requests"}
        ),
        "items": [
            {
                "title": r["title"],
                "state": r["state"],
                "note": notes.get(r["id"], ""),
                "created": r["updated"],
            }
            for r in rows
        ],
    }


def other_lines(rows: list) -> list[dict]:
    lines: list[dict] = []
    batches: dict[tuple[str, int], list] = {}
    for row in rows:
        if row["event"].startswith("cross-"):
            batches.setdefault((row["event"], int(row["created"] // BATCH)), []).append(row)
        else:
            lines.append(single_line(row))
    for (event, _), found in batches.items():
        count = len(found)
        if event == "cross-review":
            count = int(found[0]["state"].split()[0]) if found[0]["state"][:1].isdigit() else count
        lines.append(
            {
                "id": f"batch:{event}:{found[0]['id']}",
                "kind": "batch",
                "category": "torrents",
                "event": event,
                "who": "",
                "title": found[0]["title"],
                "note": found[0]["note"] if event == "cross-review" else "",
                "count": count,
                "state": "",
                "created": max(r["created"] for r in found),
                "new": any(not r["seen"] for r in found),
                "ids": [r["id"] for r in found],
                "target": {"page": "torrents"},
                "items": [
                    {"title": r["title"], "state": "", "note": r["note"], "created": r["created"]}
                    for r in found
                ]
                if event != "cross-review"
                else [],
            }
        )
    return lines


def single_line(row) -> dict:
    event = row["event"]
    category = CATEGORY.get(event) or ("requests" if event in REQUEST_EVENTS else "system")
    if category == "members":
        target = {"page": "setup", "section": "users"}
    elif event in ("report-handled", "accepted", "refused", "available", "wish-resolved"):
        target = {"page": "media", "drawer": "requests"}
    elif event in ("new-request", "new-wish", "cancelled"):
        target = {"page": "requests"}
    elif event == "c411-session":
        target = {"page": "setup", "section": "connections"}
    else:
        target = {"page": "torrents"}
    return {
        "id": f"n:{row['id']}",
        "kind": "member" if category == "members" else "single",
        "category": category,
        "event": event,
        "who": "",
        "title": row["title"],
        "note": row["note"],
        "count": 1,
        "state": "",
        "created": row["created"],
        "new": not row["seen"],
        "ids": [row["id"]],
        "target": target,
        "items": [],
    }
