"""A trust decision for named c411 torrents, reviewed before entering the local journal."""

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from torrentlinker.seeding import indexer_torrents
from torrentlinker.trackers import C411, tracker


class TrustVotes(BaseModel):
    model_config = ConfigDict(extra="forbid")
    hashes: list[str] = Field(min_length=1, max_length=10_000)
    vote: Literal["approve", "disapprove", "requeue"]
    reason: str = Field(default="", max_length=500)

    @model_validator(mode="after")
    def check_decision(self):
        if any(not re.fullmatch(r"[a-fA-F0-9]{40}", value) for value in self.hashes):
            raise ValueError("Select torrents by their complete info hashes.")
        self.hashes = list(dict.fromkeys(value.lower() for value in self.hashes))
        self.reason = self.reason.strip()
        if self.vote == "disapprove" and len(self.reason) < 5:
            raise ValueError("Disapproval needs a reason of at least five characters.")
        if self.vote == "requeue" and self.reason:
            raise ValueError("Retrying keeps each original vote and reason.")
        return self

    def select(self, rows):
        by_hash = {row["hash"]: row for row in rows}
        if any(value not in by_hash for value in self.hashes):
            raise ValueError("A selected torrent is no longer available. Review the titles again.")
        return [by_hash[value] for value in self.hashes]


def with_seeding(reviewed, current):
    """The reviewed rows, with how long the client says each torrent has been seeding now."""
    return [
        {**row, "seeding_time": now.get("seeding_time")}
        for row, now in zip(reviewed, current, strict=True)
    ]


def seeding_candidates(clients, catalogue):
    """Use client inventories only; the companion checks actual site eligibility before sending."""
    rows = {}
    unavailable = []
    for name, fetch in clients:
        try:
            torrents = [t for t in fetch() if t.is_seeding]
        except Exception:
            unavailable.append(name)
            continue
        known = catalogue.known_hashes([t.hash.lower() for t in torrents])
        for torrent in indexer_torrents(torrents, tracker(C411).indexer_url, known):
            key = torrent.hash.lower()
            if re.fullmatch(r"[a-f0-9]{40}", key):
                row = rows.setdefault(
                    key, {"hash": key, "title": torrent.name[:300], "seeding_time": None}
                )
                if torrent.seeding_time_known:
                    row["seeding_time"] = max(row["seeding_time"] or 0, torrent.seeding_time)
    return sorted(
        rows.values(), key=lambda row: (row["title"].casefold(), row["hash"])
    ), unavailable


def eligible_rows(workspace, clients, catalogue):
    account = workspace.community_account()
    rows, unavailable = seeding_candidates(clients, catalogue)
    with workspace.lock:
        if workspace.community_account() != account:
            raise ValueError("The c411 account changed. Review the titles again.")
        return account, workspace.community.trust_candidates(account, rows), unavailable


def owner_vote_action(workspace, clients, catalogue, operation, body=None):
    """The Owner reviews local torrents and the companion's already discovered library."""
    account, live, unavailable = eligible_rows(workspace, clients, catalogue)
    with workspace.lock:
        if workspace.community_account() != account:
            raise ValueError("The c411 account changed. Review the titles again.")
        by_hash = {row["hash"]: {**row, "seeding": True} for row in live}
        cached = workspace.community.discovered_torrents(account)
        for row in workspace.community.trust_candidates(account, cached):
            by_hash.setdefault(row["hash"], {**row, "seeding": False})
        rows = list(by_hash.values())
        if operation == "vote-candidates":
            return {"account": account, "rows": rows, "unavailable_clients": unavailable}
        if operation == "review-votes":
            decision = TrustVotes.model_validate(body)
            return {
                "account": account,
                "decision": decision.model_dump(),
                "rows": decision.select(rows),
            }
        if (
            operation != "queue-votes"
            or not isinstance(body, dict)
            or body.get("account") != account
        ):
            raise ValueError("The c411 account changed. Review the titles again.")
        decision = TrustVotes.model_validate(body.get("decision"))
        current = decision.select(rows)
        reviewed = body.get("rows")
        if not isinstance(reviewed, list) or len(reviewed) != len(current):
            raise ValueError("Review each selected title first.")
        for original, row in zip(reviewed, current, strict=True):
            if (
                not isinstance(original, dict)
                or original.get("hash") != row["hash"]
                or original.get("title") != row["title"]
            ):
                raise ValueError("A selected title changed. Review the titles again.")
            if (
                decision.vote == "requeue"
                and row["state"] == "refused"
                and row["note"] == "permission"
            ):
                if any(
                    original.get(key) != row.get(key)
                    for key in ("vote", "reason", "action_id", "revision")
                ):
                    raise ValueError("A refused vote changed. Review its original decision again.")
        return workspace.community.queue_votes(
            account, with_seeding(reviewed, current), decision.vote, decision.reason
        )
