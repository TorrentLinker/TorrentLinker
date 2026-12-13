"""Unregistered torrents (#264): torrents whose tracker says it no longer knows them.

A tracker answers "unregistered torrent", "torrent not found" and the like when a release was
deleted or replaced there. The filter lists them so the Owner can review them; nothing here
removes, pauses or re-tags a torrent. A client that cannot report what its trackers said is
named in the answer rather than passing for "none unregistered".
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

CACHE_SECONDS = 300  # a qBittorrent answer costs a call per torrent without a working tracker

# The usual tracker answers, in English, plus the French wordings a French tracker may use.
MESSAGES = re.compile(
    r"unregistered torrent|torrent (is )?not registered|not registered with this tracker"
    r"|torrent not found|infohash not found|info_hash not found|unknown torrent"
    r"|torrent (has been )?(deleted|removed)"
    r"|\btrump(ed)?\b"
    r"|torrent non enregistr|torrent inconnu|torrent introuvable|torrent supprim"
    r"|n'est pas enregistr|n'existe plus",
    re.IGNORECASE,
)


def is_unregistered(message: str) -> bool:
    return bool(MESSAGES.search(message))


def unregistered(clients: Iterable[tuple[str, str, Any]]) -> dict[str, Any]:
    """`clients` holds (client id, name, client). The torrents a tracker message calls
    unregistered, the clients that cannot say, and the ones that did not answer."""
    found: list[dict[str, Any]] = []
    unsupported: list[dict[str, str]] = []
    errors: list[dict[str, str]] = []
    for client_id, name, client in clients:
        report = getattr(client, "tracker_messages", None)
        if report is None or getattr(client, "reports_tracker_messages", True) is False:
            unsupported.append({"client_id": client_id, "name": name})
            continue
        try:
            said = report()
            names = {t.hash.lower(): t.name for t in client.torrents(with_files=False)}
        except Exception as error:  # noqa: BLE001 - one client down does not hide the others
            errors.append({"client_id": client_id, "name": name, "message": str(error)})
            continue
        for infohash, messages in said.items():
            bad = [m for m in messages if is_unregistered(m)]
            if bad:
                found.append(
                    {"client_id": client_id, "client": name, "hash": infohash,
                     "name": names.get(infohash, ""), "message": bad[0]}
                )  # fmt: skip
    found.sort(key=lambda r: (r["client"].casefold(), r["name"].casefold()))
    return {"torrents": found, "count": len(found), "unsupported": unsupported, "errors": errors}
