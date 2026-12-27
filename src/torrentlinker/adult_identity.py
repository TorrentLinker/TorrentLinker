"""StashDB and TPDB for the adult follows (#285): which scene an identity names.

Both are the Owner's accounts: their API keys are Owner credentials kept in `setup.secrets`
(`stashdb-api-key`, `tpdb-api-key`) and never leave it, never shown in full. Tests replace the
clients with fakes; nothing here runs unless an adult follow is made or an adult Whisparr is
imported, and only with adult content enabled.
"""

from __future__ import annotations

import re
from typing import Any

from torrentlinker import net

STASH_KEY = "stashdb-api-key"
TPDB_KEY = "tpdb-api-key"
SOURCES = ("stash", "tpdb")
STASH_URL = "https://stashdb.org/graphql"
TPDB_URL = "https://api.theporndb.net/scenes/"
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)
_QUERY = "query($id: ID!){findScene(id: $id){id title release_date studio{name}}}"


def stash_id(value: Any) -> str:
    """A StashDB id (a UUID, written as is or as a `stashdb.org/scenes/` address), or ""."""
    found = UUID.search(str(value or ""))
    return found[0].lower() if found else ""


def tpdb_id(value: Any) -> str:
    """A TPDB id (a UUID, or its number), or "": the id a scene address ends with."""
    text = str(value or "").strip().rstrip("/").rsplit("/", 1)[-1]
    return text.lower() if UUID.fullmatch(text) or re.fullmatch(r"\d{1,12}", text) else ""


def mask(key: str) -> str:
    """A key as the Owner may see it: never in full."""
    return f"…{key[-4:]}" if len(key) > 8 else "…"


def scene(source: str, ref: str, key: str) -> dict[str, Any]:
    """What StashDB or TPDB says of a scene: its title, studio and year. Raises ValueError, with
    nothing of the key, when the key is missing or refused or the scene unknown."""
    if not key:
        name = "StashDB" if source == "stash" else "TPDB"
        raise ValueError(f"Enter your {name} API key in Settings.")
    try:
        with net.client(timeout=15, follow_redirects=False) as http:
            if source == "stash":
                reply = http.post(
                    STASH_URL, headers={"ApiKey": key},
                    json={"query": _QUERY, "variables": {"id": ref}},
                )  # fmt: skip
                reply.raise_for_status()
                found = (reply.json().get("data") or {}).get("findScene") or {}
                date, studio = found.get("release_date"), (found.get("studio") or {}).get("name")
            else:
                reply = http.get(TPDB_URL + ref, headers={"Authorization": f"Bearer {key}"})
                reply.raise_for_status()
                found = reply.json().get("data") or {}
                date, studio = found.get("date"), (found.get("site") or {}).get("name")
    except Exception:  # noqa: BLE001 - never repeat what the request carried
        raise ValueError("StashDB or TPDB did not answer for this scene.") from None
    if not isinstance(found, dict) or not found.get("title"):
        raise ValueError("StashDB or TPDB does not know this scene.")
    return {
        "title": str(found["title"]), "studio": str(studio or ""), "year": str(date or "")[:4],
    }  # fmt: skip


def check(source: str, key: str) -> bool:
    """Whether StashDB or TPDB accepts this key; raises when it does not answer."""
    with net.client(timeout=15, follow_redirects=False) as http:
        if source == "stash":
            reply = http.post(STASH_URL, headers={"ApiKey": key}, json={"query": "{me{id}}"})
        else:
            headers = {"Authorization": f"Bearer {key}", "Accept": "application/json"}
            reply = http.get(TPDB_URL.rstrip("/"), params={"per_page": 1}, headers=headers)
        if reply.status_code in (401, 403):
            return False
        reply.raise_for_status()
        body = reply.json()
    if source == "stash":  # an unknown key is nobody, without an HTTP error
        return bool((body.get("data") or {}).get("me"))
    return isinstance(body.get("data"), list)


class Identities:
    """The two sources, as the follows use them: `scene(source, ref)`."""

    def __init__(self, secrets) -> None:
        self.secrets = secrets

    def scene(self, source: str, ref: str) -> dict[str, Any]:
        return scene(source, ref, self.secrets.get(STASH_KEY if source == "stash" else TPDB_KEY))
