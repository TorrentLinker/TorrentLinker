"""Torrents c411 removed or superseded, read from the member's c411 notifications (#299, #322).

Reading and matching change nothing on c411: the browser companion only reads the two
notification types through fixed routes and never marks a notification read. What to do about
a torrent (remove it, replace it) is not decided here."""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from torrentlinker.companion_downloads import SessionFetchError

PER_PAGE = 50  # c411's own maximum
MAX_PAGES = 40  # 2,000 notifications of these two types; c411 had 48 in 1,237 on 13 December 2026
TYPES = ("torrent_deleted", "slot_seeder_superseded")
ROUTE = "/api/notifications?offset={offset}&perPage=" + str(PER_PAGE) + "&types=" + ",".join(TYPES)
NO_COMPANION = "Connect the updated companion and keep a signed-in c411 tab open."
HASH = re.compile(r"[a-f0-9]{40}")


def _instant(value: Any) -> float | None:
    """An ISO date as seconds, or None when it is absent or unreadable."""
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _text(value: Any, limit: int = 600) -> str:
    return "".join(c for c in value[:limit] if c.isprintable()) if isinstance(value, str) else ""


def _hash(value: Any) -> str:
    text = str(value).lower() if isinstance(value, str) else ""
    return text if HASH.fullmatch(text) else ""


def _identifier(value: Any) -> str:
    if type(value) is int and value >= 0:
        return str(value)
    return value if isinstance(value, str) and 0 < len(value) <= 80 and value.isprintable() else ""


def _linked(value: Any) -> dict[str, str] | None:
    """A `{infoHash, name}` pair, or None when the hash is missing or malformed."""
    if not isinstance(value, dict):
        return None
    infohash = _hash(value.get("infoHash") or value.get("infohash"))
    return {"infohash": infohash, "name": _text(value.get("name"), 300)} if infohash else None


def parse(row: Any) -> dict | None:
    """What one notification keeps, or None when it is not one of the two types or lacks the
    info hash of the torrent concerned. Every other field is optional."""
    if not isinstance(row, dict):
        return None
    kind, identifier, data = row.get("type"), _identifier(row.get("id")), row.get("data")
    if kind not in TYPES or not identifier or not isinstance(data, dict):
        return None
    if kind == "torrent_deleted":
        infohash = _hash(data.get("infoHash"))
        name = _text(data.get("torrentName"), 300)
        replacement = _linked(data.get("replacement"))
    else:
        old = _linked(data.get("supersededTorrent")) or {"infohash": "", "name": ""}
        infohash, name = old["infohash"], old["name"]
        replacement = _linked(data.get("alternativeTorrent"))
    if not infohash:
        return None
    torrent_id = data.get("torrentId")
    audience = data.get("audience")
    return {
        "id": identifier,
        "type": kind,
        "infohash": infohash,
        "name": name,
        "torrent_id": torrent_id if type(torrent_id) is int and torrent_id >= 0 else None,
        "deleted_at": _instant(data.get("deletedAt")),
        "created_at": _instant(row.get("createdAt")),
        "reason_code": _text(data.get("reasonCode"), 80),
        "reason": _text(data.get("reason")),
        "cause": _text(data.get("cause"), 80),
        "note": _text(data.get("publicNote")),
        "audience": audience if audience in ("seeder", "downloader") else "",
        "slot_id": _identifier(data.get("slotId")),
        "replacement": replacement,
        "free_until": _instant(data.get("freeDownloadUntil")),
    }


def read_new(session: Any, known: set[str], stop: Callable[[], bool] = lambda: False) -> list[dict]:
    """The notifications of the two types newer than the ones already held, newest first, read
    through the browser session one fixed page at a time. Reading stops at the first notification
    already held. A failure stops the read and nothing partial is returned; beyond MAX_PAGES
    pages only the newest are kept."""
    found: list[dict] = []
    offset = 0
    for _ in range(MAX_PAGES):
        if stop():
            raise InterruptedError("Reading the c411 notifications was cancelled.")
        data = session.read_json(ROUTE.format(offset=offset))
        listed, meta = data.get("data"), data.get("meta")
        if not isinstance(listed, list) or not isinstance(meta, dict):
            raise SessionFetchError("c411 changed the format of its notifications. Nothing kept.")
        reached = False
        for row in listed:
            if not isinstance(row, dict) or not _identifier(row.get("id")):
                raise SessionFetchError(
                    "c411 changed the format of its notifications. Nothing kept."
                )
            if _identifier(row["id"]) in known:
                reached = True
                break
            record = parse(row)
            if record:
                found.append(record)
        if reached or not listed or meta.get("hasMore") is not True:
            break
        offset += PER_PAGE
    return found


@dataclass
class Holding:
    """What one Torrent Client holds, and the Library items its torrents cover."""

    client_id: str
    client_name: str
    torrents: dict[str, str]  # info hash -> torrent name
    library: dict[str, list[dict]] = field(default_factory=dict)  # info hash -> items


def library_by_hash(entries: Iterable[Any]) -> dict[str, list[dict]]:
    """The Library items each torrent covers, whether at the torrent's own path or through a
    hard link (the same reconciliation that marks an item Seeded)."""
    covered: dict[str, list[dict]] = {}
    for entry in entries:
        for infohash in entry.torrent_hashes:
            covered.setdefault(infohash.lower(), []).append(
                {
                    "path": str(entry.item.path),
                    "name": entry.display_name,
                    "hardlinked": entry.hardlinked,
                }
            )
    return covered


def describe(name: str) -> dict:
    """The title, year, season, part and quality a release name carries."""
    from torrentlinker.c411_requests import quality, release_facts
    from torrentlinker.queries import _guess

    info = dict(_guess(name)) if name else {}
    year, season, part = info.get("year"), info.get("season"), info.get("part")
    season = season[0] if isinstance(season, list) and season else season
    return {
        "title": str(info.get("title") or name),
        "year": year if type(year) is int else None,
        "season": season if type(season) is int else None,
        "part": part if type(part) is int else None,
        "quality": quality(release_facts(name)) if name else "",
    }


def order_key(item: dict, now: float) -> tuple:
    """Free download first, soonest deadline first; passed deadlines next, then those without
    one; the newest removal first among equals."""
    until = item["free_until"]
    rank = 2 if until is None else 1 if until < now else 0
    return (rank, until or 0, -(item["deleted_at"] or item["created_at"] or 0), item["name"])


def _best(records: list[dict]) -> dict:
    """The notification that tells the most about one torrent: one naming a replacement, then
    the newest."""
    return max(
        records,
        key=lambda r: (r["replacement"] is not None, r["deleted_at"] or r["created_at"] or 0),
    )


def view(
    records: list[dict],
    holdings: list[Holding],
    client_id: str,
    now: float,
    outcomes: dict[str, dict] | None = None,
    swaps: dict[str, dict] | None = None,
) -> tuple[list[dict], int]:
    """The notified torrents some selected client holds, in the order they are worked through,
    then the ones already dealt with, and how many notifications match none (kept, never shown
    as work). `outcomes` is what happened to the removals and replacements the owner confirmed
    (#323, #324); `swaps` is how far each replacement's run has come."""
    by_hash: dict[str, list[dict]] = {}
    for record in records:
        by_hash.setdefault(record["infohash"], []).append(record)
    chosen = [h for h in holdings if client_id in ("", "all", h.client_id)]
    items: list[dict] = []
    for holding in chosen:
        for infohash, group in by_hash.items():
            name = holding.torrents.get(infohash)
            if name is None:
                continue
            record = _best(group)
            replacement = record["replacement"]
            old = describe(record["name"] or name)
            library = holding.library.get(infohash, [])
            items.append(
                {
                    "key": f"{record['id']}:{holding.client_id}",
                    "id": record["id"],
                    "type": record["type"],
                    "kind": "superseded"
                    if record["type"] == "slot_seeder_superseded"
                    else "removed",
                    "state": "open",
                    "error": "",
                    "error_kind": "",
                    "uncertain": False,
                    "done_at": None,
                    "progress": None,
                    "ending": False,
                    "removable": record["type"] == "torrent_deleted" and replacement is None,
                    "replaceable": replacement is not None,
                    "client_id": holding.client_id,
                    "client_name": holding.client_name,
                    "infohash": infohash,
                    "name": record["name"] or name,
                    "title": old["title"],
                    "year": old["year"],
                    "season": old["season"],
                    "part": old["part"],
                    "quality": old["quality"],
                    "library": bool(library),
                    "library_items": library,
                    "deleted_at": record["deleted_at"],
                    "created_at": record["created_at"],
                    "reason_code": record["reason_code"],
                    "reason": record["reason"],
                    "cause": record["cause"],
                    "note": record["note"],
                    "audience": record["audience"],
                    "replacement": None
                    if replacement is None
                    else {**replacement, **{"quality": describe(replacement["name"])["quality"]}},
                    "free_until": record["free_until"],
                    "passed": record["free_until"] is not None and record["free_until"] < now,
                }
            )
    unmatched = sum(1 for infohash in by_hash if not any(infohash in h.torrents for h in holdings))
    items.sort(key=lambda i: order_key(i, now))
    done = settle(items, outcomes or {}, holdings, client_id, swaps or {})
    return items + done, unmatched


def settle(
    items: list[dict],
    outcomes: dict[str, dict],
    holdings: list[Holding],
    client_id: str,
    swaps: dict[str, dict] | None = None,
) -> list[dict]:
    """Apply what happened to the removals and replacements the owner confirmed: a failure or an
    uncertain result is shown on the row, a removed torrent moves to the ones already dealt with,
    and a replacement shows its download, then moves there once its files are swapped. Nothing here
    sends anything; an uncertain result is never retried by itself."""
    swaps = swaps or {}
    read = {h.client_id for h in holdings}  # the clients that answered
    live = {i["key"]: i for i in items}
    done: list[dict] = []
    for key, outcome in outcomes.items():
        snapshot = outcome["snapshot"]
        if client_id not in ("", "all", snapshot["client_id"]):
            continue
        row = live.get(key)
        kind = outcome["outcome"]
        if kind == "replacing":
            _replacing(items, done, row, snapshot, outcome, swaps.get(key))
            continue
        if kind in ("replace-failed", "replace-uncertain"):
            if row is not None:  # the old torrent is untouched and still listed
                uncertain = kind == "replace-uncertain"
                row.update(
                    error=outcome["detail"],
                    error_kind="replace",
                    uncertain=uncertain,
                    replaceable=row["replaceable"] and not uncertain,
                )
            continue
        if row is not None:
            if kind in ("failed", "uncertain"):
                row["error"], row["uncertain"] = outcome["detail"], kind == "uncertain"
            continue  # a removed torrent that is held again is work again
        gone = snapshot["client_id"] in read  # its client answered and does not hold it
        if kind == "removed" or (kind in ("failed", "uncertain") and gone):
            done.append(
                {
                    **snapshot,
                    "state": "removed",
                    "error": "",
                    "uncertain": False,
                    "done_at": outcome["at"],
                }
            )
        elif kind == "uncertain":  # the client does not answer: still not known
            items.append({**snapshot, "error": outcome["detail"], "uncertain": True})
    done.sort(key=lambda i: (-(i["done_at"] or 0), i["name"]))
    return done


def _replacing(
    items: list[dict],
    done: list[dict],
    row: dict | None,
    snapshot: dict,
    outcome: dict,
    swap: dict | None,
) -> None:
    """A replacement whose new torrent was sent: downloading until the run has swapped the files,
    then done (the old torrent may still be ending its share)."""
    state = swap["state"] if swap else "downloading"
    base = row if row is not None else {**snapshot, "error": "", "uncertain": False}
    if state in ("done", "seeding-out", "trash-failed"):
        if row is not None:
            items.remove(row)
        done.append(
            {
                **base,
                "state": "swapped",
                "error": "",
                "uncertain": False,
                "ending": state == "seeding-out",
                "removable": False,
                "replaceable": False,
                "done_at": outcome["at"],
            }
        )
        return
    update = {
        "state": "downloading",
        "progress": swap["progress"] if swap else None,
        "error": swap["error"] if swap else "",
        "error_kind": "swap",
        "uncertain": False,
        "removable": False,
        "replaceable": False,
    }
    if row is not None:
        row.update(update)
    else:
        items.append({**base, **update})


class Replacements:
    """The notified removals of one c411 account: read, kept, matched."""

    _lock = threading.Lock()
    _reading: set[str] = set()

    def __init__(self, store: Any, session: Any, clock: Callable[[], float] = time.time):
        self.store, self.session, self.clock = store, session, clock

    def account(self) -> str | None:
        """The c411 account of the paired companion, else the one last read."""
        try:
            return str(self.session.community_account())
        except (ValueError, AttributeError):
            last = self.store.c411_notifications_read()
            return last[0] if last else None

    def read(self, stop: Callable[[], bool] = lambda: False) -> dict:
        """Read the new notifications (through the companion) and keep them with their time."""
        if not getattr(self.session, "paired", False):
            raise ValueError(NO_COMPANION)
        account = str(self.session.community_account())
        with self._lock:
            if account in self._reading:
                raise ValueError("The c411 notifications are already being read.")
            self._reading.add(account)
        try:
            try:
                new = read_new(self.session, self.store.c411_notification_ids(account), stop)
            except SessionFetchError as error:
                raise ValueError(str(error)) from error
            read_at = self.clock()
            self.store.save_c411_notifications(account, read_at, new)
            # A deletion c411 announces leaves the Catalogue at once (#54); a superseded
            # torrent may still be listed, so only the refresh's own check removes it.
            for record in new:
                if record["type"] == "torrent_deleted":
                    self.store.drop_unavailable_torrent(record["infohash"])
            return {"new": len(new), "read_at": read_at}
        finally:
            with self._lock:
                self._reading.discard(account)

    def record(self, key: str, outcome: str, detail: str, item: dict) -> None:
        """Keep what happened to a confirmed removal, with the row as it was listed."""
        account = self.account()
        if account is None:
            raise ValueError(NO_COMPANION)
        snapshot = {**item, "state": "open", "error": "", "uncertain": False, "done_at": None}
        self.store.save_c411_replacement_outcome(
            account, key, outcome, detail, self.clock(), snapshot
        )

    def state(
        self,
        holdings: list[Holding],
        client_id: str,
        swaps: Callable[[dict[str, dict]], dict[str, dict]] | None = None,
    ) -> dict:
        account = self.account()
        paired = bool(getattr(self.session, "paired", False))
        read = self.store.c411_notifications_read(account) if account else None
        records = self.store.c411_notifications(account) if account else []
        now = self.clock()
        outcomes = self.store.c411_replacement_outcomes(account) if account else {}
        items, unmatched = view(
            records, holdings, client_id, now, outcomes, swaps(outcomes) if swaps else None
        )
        return {
            "now": now,
            "companion": paired,
            "read_at": read[1] if read else 0,
            "items": items,
            "count": sum(1 for i in items if i["state"] == "open"),
            "unmatched": unmatched,
        }


def notified_deleted(store: Any) -> set[str]:
    """The info hashes c411 told its members it removed: confirmed for the #121 audit, as a
    confirmed 404 with the notification as its source. A supersession counts only when it
    carries a deletion date."""
    return {
        r["infohash"]
        for r in store.c411_all_notifications()
        if r["type"] == "torrent_deleted" or r["deleted_at"] is not None
    }
