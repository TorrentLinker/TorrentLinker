"""ComicVine for the comic follows (#287): which issues a volume has.

The API key is the Owner's credential, kept in `setup.secrets` (`comicvine-api-key`), sent only
as the request's `api_key` and never shown in full or repeated in an error. ComicVine allows
about 200 requests per resource per hour: `Budget` keeps the app under it (no other part of the
app asks ComicVine). Tests replace the client with a fake; nothing else reaches ComicVine.
"""

from __future__ import annotations

import re
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any

from torrentlinker import net

KEY = "comicvine-api-key"
URL = "https://comicvine.gamespot.com/api/volume/4050-{ref}/"
VOLUMES = "https://comicvine.gamespot.com/api/volumes/"
LIMIT = 200  # requests per resource and hour, as ComicVine documents
WINDOW = 3600.0
VOLUME = re.compile(r"(?:4050-)?(\d{1,9})(?:/?)$")


def volume_id(value: Any) -> str:
    """A ComicVine volume id, written as a number, as `4050-123`, or as its address; or ""."""
    found = VOLUME.search(str(value or "").strip().rstrip("/"))
    return found[1] if found else ""


def mask(key: str) -> str:
    """A key as the Owner may see it: never in full."""
    return f"…{key[-4:]}" if len(key) > 8 else "…"


def issue_number(value: Any) -> str:
    """An issue number as ComicVine and release names compare it: no leading zeros."""
    text = str(value or "").strip().lstrip("#").strip().casefold()
    found = re.fullmatch(r"0*(\d+)(\.\d+)?", text)
    if found:
        return (found[1] if found[1] else "0") + (found[2] or "")
    return text


class Budget:
    """At most `limit` requests in any `window` seconds."""

    def __init__(
        self,
        limit: int = LIMIT,
        window: float = WINDOW,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.limit, self.window, self.clock = limit, window, clock
        self._seen: deque[float] = deque()
        self._lock = threading.Lock()

    def take(self) -> bool:
        """Spend one request; False when the hour's budget is used up."""
        with self._lock:
            now = self.clock()
            while self._seen and now - self._seen[0] >= self.window:
                self._seen.popleft()
            if len(self._seen) >= self.limit:
                return False
            self._seen.append(now)
            return True


BUDGET = Budget()


def volume(ref: str, key: str, budget: Budget = BUDGET) -> dict[str, Any]:
    """What ComicVine says of a volume: its name, publisher, start year and issue numbers.
    Raises ValueError, with nothing of the key, when the key is missing or refused, the volume
    unknown, or the hour's budget used up."""
    if not key:
        raise ValueError("Enter your ComicVine API key in Settings.")
    if not budget.take():
        raise ValueError("ComicVine's hourly limit is reached: try again later.")
    try:
        with net.client(timeout=20, follow_redirects=False) as http:
            reply = http.get(
                URL.format(ref=ref),
                params={
                    "api_key": key, "format": "json",
                    "field_list": "id,name,publisher,start_year,issues",
                },
                headers={"User-Agent": "TorrentLinker"},
            )  # fmt: skip
            reply.raise_for_status()
            body = reply.json()
    except Exception:  # noqa: BLE001 - never repeat what the request carried
        raise ValueError("ComicVine did not answer for this volume.") from None
    found = body.get("results") if isinstance(body, dict) else None
    if not isinstance(found, dict) or not found.get("name"):
        raise ValueError("ComicVine does not know this volume.")
    publisher: dict[str, Any] = found.get("publisher") or {}
    if not isinstance(publisher, dict):
        publisher = {}
    issues = [
        issue_number(i.get("issue_number"))
        for i in found.get("issues") or []
        if isinstance(i, dict) and i.get("issue_number") not in (None, "")
    ]
    return {
        "name": str(found["name"]), "publisher": str(publisher.get("name") or ""),
        "year": str(found.get("start_year") or "")[:4],
        "issues": sorted(set(issues), key=order_key),
    }  # fmt: skip


def check(key: str, budget: Budget = BUDGET) -> bool:
    """Whether ComicVine accepts this key; raises when it does not answer. One small request."""
    if not budget.take():
        raise ValueError("ComicVine's hourly limit is reached: try again later.")
    with net.client(timeout=20, follow_redirects=False) as http:
        reply = http.get(
            VOLUMES,
            params={"api_key": key, "format": "json", "field_list": "id", "limit": 1},
            headers={"User-Agent": "TorrentLinker"},
        )
        if reply.status_code in (401, 403):
            return False
        reply.raise_for_status()
        code = reply.json().get("status_code")  # its own: 1 is OK, 100 an invalid key
    if code not in (1, 100):
        raise ValueError(f"ComicVine answered {code!r}.")
    return code == 1


def order_key(number: str) -> tuple[float, str]:
    try:
        return (float(number), number)
    except ValueError:
        return (float("inf"), number)


class ComicVine:
    """The source, as the follows use it: `volume(ref)`."""

    def __init__(self, secrets) -> None:
        self.secrets = secrets

    def volume(self, ref: str) -> dict[str, Any]:
        return volume(ref, self.secrets.get(KEY))
