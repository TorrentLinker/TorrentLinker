"""Torrents whose trackers are gone (#50).

A torrent is listed when every one of its trackers either was removed from TorrentLinker (the
tracker is in the store's list of removed trackers) or has not answered for a number of days. The
answers are read from the client listings TorrentLinker already makes: no tracker is contacted
here. Removing a listed torrent never deletes a file, so the data of a Cross-seed stays with its
original, and the files of a sole holder stay where they are.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable
from typing import Any

from torrentlinker.domain import Torrent
from torrentlinker.torrent_management import _tracker_host, tracker_group

DEFAULT_DAYS = 14
MIN_DAYS, MAX_DAYS = 1, 365
GAP = 10 * 86400  # a longer pause in the listings restarts the count: the client may have been off
CROSS_SEED = "cross-seed"
DAY = 86400.0


def days(store: Any) -> int:
    """How many days without an answer make a tracker silent."""
    try:
        value = int(store.torrents_setting("gone_tracker_days", str(DEFAULT_DAYS)))
    except ValueError:
        return DEFAULT_DAYS
    return min(MAX_DAYS, max(MIN_DAYS, value))


def save_days(store: Any, value: object) -> int:
    """Keep the number of days, one to 365."""
    try:
        number = int(value)  # type: ignore[call-overload]
    except (TypeError, ValueError):
        raise ValueError("Enter a number of days from 1 to 365.") from None
    if not MIN_DAYS <= number <= MAX_DAYS:
        raise ValueError("Enter a number of days from 1 to 365.")
    store.save_torrents_setting("gone_tracker_days", str(number))
    return number


def hosts_of(torrent: Torrent) -> list[str]:
    """The announce hosts of a torrent, in the form the store keeps them."""
    found: set[str] = set()
    for url in (*torrent.trackers, torrent.tracker):
        try:
            if host := _tracker_host(url):
                found.add(host)
        except ValueError:
            continue
    return sorted(found)


def record(store: Any, torrents: Iterable[Torrent], now: float | None = None) -> None:
    """Note which tracker hosts a client listing showed answering. A client that does not say what
    its trackers answered adds nothing: its silence would tell nothing."""
    seen: dict[str, bool] = {}
    for torrent in torrents:
        if torrent.answered is None:
            continue
        answered = {h for url in torrent.answered if (h := _safe_host(url))}
        for host in hosts_of(torrent):
            seen[host] = seen.get(host, False) or host in answered
    store.note_tracker_hosts(seen, time.time() if now is None else now, GAP)


def _safe_host(url: str) -> str:
    try:
        return _tracker_host(url)
    except ValueError:
        return ""


def _removed(host: str, removed: dict[str, str]) -> str | None:
    """The removed tracker this host belongs to, if any."""
    for gone in removed:
        if host == gone or host.endswith("." + gone):
            return gone
    return None


def paused(torrent: Torrent) -> bool:
    return torrent.state.startswith(("paused", "stopped"))


def verdict(
    torrent: Torrent, removed: dict[str, str], silence: dict[str, float], limit: int, now: float
) -> dict[str, Any] | None:
    """Why this torrent's trackers are all gone, or None when one of them is not. A torrent that
    is paused announces nowhere, so only a removed tracker can say it is gone."""
    hosts = hosts_of(torrent)
    if not hosts:
        return None
    all_removed = True
    quiet: list[tuple[float, str]] = []
    for host in hosts:
        if _removed(host, removed) is not None:
            continue
        all_removed = False
        since = silence.get(host)
        if since is None or paused(torrent) or now - since < limit * DAY:
            return None
        quiet.append((now - since, host))
    if all_removed:
        return {"why": "removed", "tracker": hosts[0], "silent_days": 0}
    shortest = min(quiet)
    return {"why": "silent", "tracker": shortest[1], "silent_days": int(shortest[0] // DAY)}


def tracker_states(
    torrent: Torrent, removed: dict[str, str], silence: dict[str, float], limit: int, now: float
) -> list[dict[str, Any]]:
    """Every tracker of a torrent with where it stands: "removed" from TorrentLinker, "silent"
    (no answer for the chosen days) or "ok". A paused torrent announces nowhere, so there only
    a removed tracker counts as dead, as in `verdict`."""
    states: list[dict[str, Any]] = []
    for host in hosts_of(torrent):
        state, quiet = "ok", 0
        if _removed(host, removed) is not None:
            state = "removed"
        elif (since := silence.get(host)) is not None and not paused(torrent):
            if now - since >= limit * DAY:
                state, quiet = "silent", int((now - since) // DAY)
        states.append({"host": host, "state": state, "silent_days": quiet})
    return states


def _origin(url: str) -> str:
    """scheme://host[:port] of an announce URL: the path and query often hold a passkey."""
    from urllib.parse import urlsplit

    try:
        parts = urlsplit(url)
        port = f":{parts.port}" if parts.port else ""
        return f"{parts.scheme}://{parts.hostname}{port}" if parts.hostname else ""
    except ValueError:
        return ""


def dead_urls(urls: Iterable[str], dead_hosts: set[str]) -> tuple[list[str], list[str]]:
    """Split announce URLs into (dead, staying) by their host."""
    dead: list[str] = []
    staying: list[str] = []
    for url in urls:
        (dead if _safe_host(url) in dead_hosts else staying).append(url)
    return dead, staying


def view(
    clients: list[tuple[str, str, list[Torrent]]],
    shown: set[str],
    store: Any,
    library: Callable[[str, list[str]], dict[str, list[dict[str, Any]]]],
    detail: Callable[[str, str], Torrent | None] = lambda client_id, infohash: None,
    now: float | None = None,
    can_untrack: Callable[[str], bool] = lambda client_id: False,
) -> dict[str, Any]:
    """The gone-trackers list. `clients` holds (client id, name, torrents) for every enabled
    client, `shown` the ids of those the owner looks at, `library` gives, for a client and hashes,
    the Library items each covers, and `detail` reads one torrent again with its file list (the
    listing is without, which is much faster): only the torrents that are listed need it.
    `can_untrack` says whether a client can take one tracker off a torrent."""
    from pathlib import Path

    from torrentlinker.file_annotations import seeds_of, torrents_using

    now = time.time() if now is None else now
    limit = days(store)
    removed, silence = store.gone_trackers(), store.tracker_host_silence()
    everything = [(cid, name, t) for cid, name, torrents in clients for t in torrents]
    held = {(cid, t.hash.lower()): (name, t) for cid, name, t in everything}
    found: dict[tuple[str, str], dict[str, Any]] = {}
    for cid, _, torrent in everything:
        if cid in shown and (why := verdict(torrent, removed, silence, limit, now)):
            found[(cid, torrent.hash.lower())] = why
    for key in found:
        fuller = detail(*key)
        if fuller is not None:
            held[key] = (held[key][0], fuller)
    everything = [
        (cid, held[(cid, t.hash.lower())][0], held[(cid, t.hash.lower())][1])
        for cid, _, t in everything
    ]
    groups: dict[str, list[dict[str, Any]]] = {"crossseed": [], "sole": []}
    partners: set[tuple[str, str]] = set()
    covered = {
        cid: library(cid, [t.hash.lower() for t in torrents if (cid, t.hash.lower()) in found])
        for cid, _, torrents in clients
        if cid in shown
    }
    for (cid, infohash), why in found.items():
        name, torrent = held[(cid, infohash)]
        tops = [top for top, _ in seeds_of([(cid, name, torrent)])]
        others: dict[tuple[str, str], dict[str, Any]] = {}
        for top in tops:
            for info in torrents_using(top, everything):
                key = (info["client_id"], info["hash"])
                if key != (cid, infohash):
                    others[key] = info
        items = covered.get(cid, {}).get(infohash, [])
        # Who else holds the files: a torrent that is not itself on its way out first.
        partner = next((k for k in others if k not in found), next(iter(others), None))
        shared = bool(others) or (CROSS_SEED in torrent.tags and bool(items))
        partners.update(k for k in others if k not in found)
        row: dict[str, Any] = {
            "key": f"{cid}:{infohash}",
            "name": torrent.name,
            "client_name": name,
            "size": torrent.total_size,
            "tags": sorted(torrent.tags),
            "tracker": tracker_group(why["tracker"]),
            "why": why["why"],
            "silent_days": why["silent_days"],
            "trackers": tracker_states(torrent, removed, silence, limit, now),
            "partner": None,
            "library": "",
            "folder": str(tops[0] if tops else Path(torrent.save_path)),
        }
        if partner is not None:
            other_name, other = held[partner]
            row["partner"] = {
                "name": other.name,
                "client_name": other_name,
                "tracker": ", ".join(sorted({tracker_group(h) for h in hosts_of(other)})),
            }
        elif shared and items:
            row["library"] = items[0]["path"]
        groups["crossseed" if shared else "sole"].append(row)
    for rows in groups.values():
        rows.sort(key=lambda r: (r["name"].casefold(), r["key"]))
    gone_tags = {tag for tag in removed.values() if tag}
    tagged: list[dict[str, Any]] = []
    for cid, name, torrent in everything:
        infohash = torrent.hash.lower()
        if cid not in shown or (cid, infohash) in found:
            continue
        stale = (torrent.tags & gone_tags) | (
            {CROSS_SEED} if CROSS_SEED in torrent.tags and (cid, infohash) in partners else set()
        )
        if torrent.tags & gone_tags:
            stale |= {CROSS_SEED} & torrent.tags
        if stale:
            tagged.append(
                {
                    "key": f"{cid}:{infohash}",
                    "name": torrent.name,
                    "client_name": name,
                    "tags": sorted(stale),
                }
            )
    tagged.sort(key=lambda r: (r["name"].casefold(), r["key"]))
    dead: list[dict[str, Any]] = []
    for cid, name, torrent in everything:
        infohash = torrent.hash.lower()
        if cid not in shown or (cid, infohash) in found:
            continue
        states = tracker_states(torrent, removed, silence, limit, now)
        quiet = [x for x in states if x["state"] != "ok"]
        if not quiet or len(quiet) == len(states):
            continue
        quiet_hosts = {x["host"] for x in quiet}
        urls = [u for u in (*torrent.trackers, torrent.tracker) if _safe_host(u) in quiet_hosts]
        dead.append(
            {
                "key": f"{cid}:{infohash}",
                "name": torrent.name,
                "client_name": name,
                "size": torrent.total_size,
                "trackers": states,
                "alive": [x for x in states if x["state"] == "ok"],
                "dead": [
                    {
                        **x,
                        "urls": sorted(
                            {o for u in urls if _safe_host(u) == x["host"] and (o := _origin(u))}
                        ),
                    }
                    for x in quiet
                ],
                "can_untrack": can_untrack(cid),
            }
        )
    dead.sort(key=lambda r: (r["name"].casefold(), r["key"]))
    return {
        "days": limit,
        "now": now,
        "crossseed": groups["crossseed"],
        "sole": groups["sole"],
        "tagged": tagged,
        "dead": dead,
        "count": len(found),
    }
