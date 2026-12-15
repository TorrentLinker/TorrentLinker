"""Played state from Jellyfin and Plex for the cleanup rules (#284).

The Owner gives each server's address and an API key (Jellyfin) or token (Plex). The key lives
with the other credentials and is never shown in full. TorrentLinker only ever reads: every call
is a GET to a fixed list of read endpoints, and anything else is refused before a connection is
opened. The one exception is plex.tv's profile switch (#30): Plex keeps each Plex Home
profile's watched flags apart and its history may list none of them, so the owner's token asks
plex.tv for each profile's own token, which is then only used to read. A film played by every
user of a server counts as watched by everyone; where the token
sees only its own account, that is said and that one account is used.

An item is mapped to a Médias unit by its file path (through the Owner's path mapping when the
server sees the library elsewhere), then by the TMDb or IMDb ids the server holds; an episode by
its path, or by its series' TMDb id with its season and episode number.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from urllib.parse import quote, urlsplit

import httpx
from pydantic import BaseModel, Field, SecretStr

from torrentlinker import net
from torrentlinker.arr_sources import source_url
from torrentlinker.cleanup_rules import Evidence, Unit
from torrentlinker.web.security import atomic_private

logger = logging.getLogger(__name__)

Kind = Literal["jellyfin", "plex"]
READ = {
    "jellyfin": ("Users", "Users/Me", "Items"),
    "plex": ("accounts", "status/sessions/history/all", "library/metadata", "identity"),
}
PAGE = 500


class ServerConnection(BaseModel):
    url: str = Field(max_length=2048)
    api_key: SecretStr | None = None
    path_mappings: list[dict[str, str]] = Field(default_factory=list, max_length=50)


@dataclass(frozen=True)
class Played:
    when: float | None
    path: str = ""
    tmdb: str = ""
    imdb: str = ""
    series_tmdb: str = ""
    season: int | None = None
    episode: int | None = None


def hint(key: str) -> str:
    """What may be shown of a key: its last four characters."""
    return "…" + key[-4:] if len(key) > 8 else "…"


def local_path(path: str, mappings: Iterable[dict[str, str]]) -> str:
    """The server's path as TorrentLinker sees it, by the longest matching prefix."""
    best = ""
    result = path
    for mapping in mappings:
        server = mapping.get("server", "").rstrip("/")
        if server and (path == server or path.startswith(server + "/")) and len(server) > len(best):
            best, result = server, mapping.get("local", "").rstrip("/") + path[len(server) :]
    return result


def epoch(value: Any) -> float | None:
    """A Jellyfin ISO date (up to seven fractional digits) or a Plex epoch, as seconds."""
    if isinstance(value, int | float):
        return float(value)
    if not isinstance(value, str) or not value:
        return None
    text = re.sub(r"(\.\d{6})\d+", r"\1", value.strip()).replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(text).timestamp()
    except ValueError:
        return None


class ReadOnly:
    """GET only, to the read endpoints of one server kind, never following a redirect."""

    def __init__(self, kind: Kind, base: str, key: str) -> None:
        self.kind, self.base, self._key = kind, source_url(base), key
        if not key or key in self.base:
            raise ValueError("Enter the key separately from the server address.")

    def request(self, method: str, resource: str, params: dict[str, Any] | None = None) -> Any:
        if (
            method != "GET"
            or not (
                resource.startswith(READ[self.kind])
                or self.kind == "plex"
                and re.fullmatch(r"library/sections(?:/[0-9]+/all)?", resource)
            )
            or ".." in resource
            or "?" in resource
        ):
            raise ValueError("Unsupported read-only media server operation.")
        headers = (
            {
                "Authorization": 'MediaBrowser Client="TorrentLinker", Device="Web", '
                'DeviceId="TorrentLinker-media", Version="1", '
                f'Token="{quote(self._key, safe="")}"'
            }
            if self.kind == "jellyfin"
            else {"X-Plex-Token": self._key, "Accept": "application/json"}
        )
        try:
            with net.client(torrent_client=True, timeout=30, follow_redirects=False) as http:
                response = http.get(f"{self.base}/{resource}", headers=headers, params=params)
                response.raise_for_status()
                return response.json()
        except httpx.HTTPStatusError as error:
            raise ValueError(f"The server returned HTTP {error.response.status_code}.") from None
        except (ValueError, httpx.HTTPError):
            raise ValueError("Could not read the media server's answer.") from None

    def denied(self, resource: str) -> bool:
        """Whether the key is refused for this resource (an account-wide read needs an admin)."""
        try:
            self.request("GET", resource)
        except ValueError as error:
            return "HTTP 401" in str(error) or "HTTP 403" in str(error)
        return False


class Jellyfin(ReadOnly):
    def users(self) -> tuple[list[dict[str, str]], str]:
        """The users, and the scope: every user, or only the account the key belongs to."""
        try:
            rows = self.request("GET", "Users")
            scope = "all-users"
        except ValueError as error:
            if "HTTP 401" not in str(error) and "HTTP 403" not in str(error):
                raise
            rows, scope = [self.request("GET", "Users/Me")], "token-account-only"
        return [{"id": str(r["Id"]), "name": str(r.get("Name", ""))} for r in rows], scope

    def _items(self, params: dict[str, Any]) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        while True:
            page = self.request(
                "GET", "Items", {**params, "Recursive": "true", "StartIndex": len(found),
                                 "Limit": PAGE},
            )  # fmt: skip
            rows = page.get("Items", [])
            found += rows
            if len(rows) < PAGE or len(found) >= int(page.get("TotalRecordCount", 0) or 0):
                return found

    def played(self, user: str) -> list[Played]:
        series = {
            str(r["Id"]): str((r.get("ProviderIds") or {}).get("Tmdb", ""))
            for r in self._items({"IncludeItemTypes": "Series", "Fields": "ProviderIds"})
        }
        rows = self._items(
            {
                "UserId": user,
                "IncludeItemTypes": "Movie,Episode",
                "Fields": "Path,ProviderIds",
                "IsPlayed": "true",
            }
        )
        found = []
        for row in rows:
            data = row.get("UserData") or {}
            if not data.get("Played", True):
                continue
            ids = row.get("ProviderIds") or {}
            episode = row.get("Type") == "Episode"
            found.append(
                Played(
                    when=epoch(data.get("LastPlayedDate")),
                    path=str(row.get("Path") or ""),
                    tmdb="" if episode else str(ids.get("Tmdb", "")),
                    imdb="" if episode else str(ids.get("Imdb", "")),
                    series_tmdb=series.get(str(row.get("SeriesId")), "") if episode else "",
                    season=row.get("ParentIndexNumber") if episode else None,
                    episode=row.get("IndexNumber") if episode else None,
                )
            )
        return found


PLEX_TV = "https://plex.tv"
PLEX_HEADERS = {
    "X-Plex-Client-Identifier": "TorrentLinker-media",
    "X-Plex-Product": "TorrentLinker",
    "Accept": "application/json",
}
OWNER = "1"  # the server's own account id for the account that claimed it


class Plex(ReadOnly):
    _sole_user: str | None = None
    _profiles: dict[str, str] | None = None

    def _plex_tv(self, method: str, path: str, token: str) -> httpx.Response | None:
        """One call to plex.tv; None when it does not answer or refuses."""
        try:
            with net.client(timeout=30, follow_redirects=False) as http:
                response = http.request(
                    method, PLEX_TV + path, headers={**PLEX_HEADERS, "X-Plex-Token": token}
                )
        except httpx.HTTPError:
            return None
        return response if response.is_success else None

    def profile_tokens(self) -> dict[str, str]:
        """Each Plex Home profile's own token for this server, by account id, asked of plex.tv
        with the owner's token (#30). Empty without Plex Home; a profile plex.tv will not
        open (a PIN, a refusal) is left out and read from the history alone."""
        if self._profiles is not None:
            return self._profiles
        self._profiles = {}
        home = self._plex_tv("GET", "/api/v2/home/users", self._key)
        try:
            machine = self.request("GET", "identity")["MediaContainer"]["machineIdentifier"]
            users = home.json().get("users", []) if home else []
        except (ValueError, KeyError, TypeError, AttributeError):
            return self._profiles
        for user in users:
            if user.get("admin") or user.get("protected") or not user.get("id"):
                continue
            switched = self._plex_tv("POST", f"/api/home/users/{int(user['id'])}/switch", self._key)
            found = re.search(r'authenticationToken="([^"]+)"', switched.text) if switched else None
            resources = found and self._plex_tv("GET", "/api/v2/resources", found.group(1))
            try:
                rows = resources.json() if resources else []
            except ValueError:
                continue
            for row in rows if isinstance(rows, list) else []:
                if row.get("clientIdentifier") == machine and row.get("accessToken"):
                    self._profiles[str(user["id"])] = str(row["accessToken"])
        return self._profiles

    def users(self) -> tuple[list[dict[str, str]], str]:
        """Every account of the server, or the token's own when it may not list them."""
        self._sole_user = None
        self._profiles = None
        try:
            rows = self.request("GET", "accounts")["MediaContainer"].get("Account", [])
        except ValueError as error:
            if "HTTP 401" not in str(error) and "HTTP 403" not in str(error):
                raise
            return [{"id": "", "name": ""}], "token-account-only"
        users = [
            {"id": str(r["id"]), "name": str(r.get("name", ""))}
            for r in rows
            if int(r.get("id", 0)) > 0 and r.get("name")
        ]
        registered = [r for r in rows if int(r.get("id", 0)) > 0]
        if len(registered) == len(users) == 1:
            self._sole_user = users[0]["id"]
        return users, "all-users"

    def _guids(self, row: dict[str, Any]) -> dict[str, str]:
        found = {}
        for guid in row.get("Guid") or []:
            scheme, _, value = str(guid.get("id", "")).partition("://")
            found[scheme] = value
        return found

    def _metadata(self, keys: list[str]) -> dict[str, dict[str, Any]]:
        found: dict[str, dict[str, Any]] = {}
        for start in range(0, len(keys), 50):
            chunk = keys[start : start + 50]
            body = self.request("GET", "library/metadata/" + ",".join(chunk))
            for row in body["MediaContainer"].get("Metadata", []):
                found[str(row["ratingKey"])] = row
        return found

    def _watch_marks(self, token: str | None = None) -> dict[str, float]:
        """Read the token’s current film and episode flags, including manual marks. Another
        token than the server key is a Plex Home profile's own (`profile_tokens`)."""
        if token is not None:
            reader = Plex(self.kind, self.base, token)
            return reader._watch_marks()
        sections = self.request("GET", "library/sections")["MediaContainer"].get("Directory", [])
        marks: dict[str, float] = {}
        for section in sections:
            kind = {"movie": 1, "show": 4}.get(section.get("type"))
            key = str(section.get("key", ""))
            if not kind or not key.isdecimal():
                continue
            start = 0
            previous = None
            while True:
                data = self.request(
                    "GET",
                    f"library/sections/{key}/all",
                    {
                        "type": kind,
                        "unwatched": 0,
                        "X-Plex-Container-Start": start,
                        "X-Plex-Container-Size": PAGE,
                    },
                )["MediaContainer"]
                rows = data.get("Metadata", [])
                if not rows:
                    break
                first = rows[0].get("ratingKey")
                if first == previous:
                    raise ValueError("Plex repeated a page of watch marks.")
                previous = first
                for row in rows:
                    if row.get("ratingKey") and int(row.get("viewCount") or 0) > 0:
                        marks[str(row["ratingKey"])] = float(row.get("lastViewedAt") or 0)
                start += len(rows)
                if len(rows) < PAGE or ("totalSize" in data and start >= int(data["totalSize"])):
                    break
        return marks

    def played(self, user: str) -> list[Played]:
        views: dict[str, float] = {}
        start = 0
        while True:
            params: dict[str, Any] = {
                "X-Plex-Container-Start": start,
                "X-Plex-Container-Size": PAGE,
            }
            if user:
                params["accountID"] = user
            container = self.request("GET", "status/sessions/history/all", params)["MediaContainer"]
            rows = container.get("Metadata", [])
            for row in rows:
                if row.get("type") in {"movie", "episode"}:
                    key = str(row["ratingKey"])
                    views[key] = max(views.get(key, 0.0), float(row.get("viewedAt") or 0))
            start += len(rows)
            if len(rows) < PAGE:
                break
        # Plex exposes viewCount for the caller only: the owner's token gives the owner's flags,
        # a Plex Home profile's own token gives that profile's.
        marks: dict[str, float] | None = None
        if user == self._sole_user or user == OWNER:
            marks = self._watch_marks()
        elif user and (token := self.profile_tokens().get(user)):
            marks = self._watch_marks(token)
        if marks is not None:
            # The flags are the profile's own and current: a play unmarked since is unwatched.
            views = {k: max(when, views.get(k, 0.0)) for k, when in marks.items()}
        items = self._metadata(list(views))
        parents = {
            str(i["grandparentRatingKey"]) for i in items.values() if i.get("grandparentRatingKey")
        }
        shows = self._metadata(sorted(parents))
        found = []
        for key, row in items.items():
            parts = [p for m in row.get("Media", []) for p in m.get("Part", [])]
            path = str(parts[0].get("file", "")) if parts else ""
            ids = self._guids(row)
            episode = row.get("type") == "episode"
            show = shows.get(str(row.get("grandparentRatingKey")), {})
            found.append(
                Played(
                    when=views[key] or None,
                    path=path,
                    tmdb="" if episode else ids.get("tmdb", ""),
                    imdb="" if episode else ids.get("imdb", ""),
                    series_tmdb=self._guids(show).get("tmdb", "") if episode else "",
                    season=row.get("parentIndex") if episode else None,
                    episode=row.get("index") if episode else None,
                )
            )
        return found


def reader(kind: Kind, url: str, key: str) -> Jellyfin | Plex:
    return (Jellyfin if kind == "jellyfin" else Plex)(kind, url, key)


class Index:
    """What one user played, looked up by path, by ids, or by series id and episode number."""

    def __init__(self, played: Iterable[Played], mappings: list[dict[str, str]]) -> None:
        self.paths: dict[str, float | None] = {}
        self.ids: dict[str, float | None] = {}
        self.episodes: dict[tuple[str, int, int], float | None] = {}
        for item in played:
            if item.path:
                self.paths[local_path(item.path, mappings)] = item.when
            for scheme, value in (("tmdb", item.tmdb), ("imdb", item.imdb)):
                if value:
                    self.ids[f"{scheme}:{value}"] = item.when
            if item.series_tmdb and item.season is not None and item.episode is not None:
                self.episodes[(item.series_tmdb, item.season, item.episode)] = item.when

    def film(self, unit: Unit) -> tuple[bool, float | None]:
        for path in unit.paths:
            if path in self.paths:
                return True, self.paths[path]
        for scheme, value in (("tmdb", unit.tmdb_id), ("imdb", unit.imdb_id)):
            if value and f"{scheme}:{value}" in self.ids:
                return True, self.ids[f"{scheme}:{value}"]
        return False, None

    def season(self, unit: Unit) -> tuple[bool, float | None]:
        stamps: list[float] = []
        for season, episode, path in unit.episodes:
            if path in self.paths:
                when = self.paths[path]
            elif (
                season is not None
                and episode is not None
                and ((key := (unit.tmdb_id, season, episode)) in self.episodes)
            ):
                when = self.episodes[key]
            else:
                return False, None
            if when is not None:
                stamps.append(when)
        return bool(unit.episodes), max(stamps) if stamps else None

    def has(self, unit: Unit) -> tuple[bool, float | None]:
        return self.film(unit) if unit.kind == "film" else self.season(unit)


class MediaServers:
    """The Owner's connections, kept like the Sonarr and Radarr ones: addresses in a file, keys
    in the credentials."""

    def __init__(self, setup) -> None:
        self.setup = setup._root or setup
        self.path = self.setup.path.parent / "media-servers.json"

    def _state(self) -> dict[str, dict[str, Any]]:
        with self.setup.lock:
            return json.loads(self.path.read_text()) if self.path.exists() else {}

    @staticmethod
    def _slot(kind: str, url: str) -> str:
        return f"{kind}-key-{hashlib.sha256(url.encode()).hexdigest()}"

    def state(self) -> dict[str, dict[str, Any]]:
        """What is connected; the key shows as its last four characters at most."""
        found = {}
        for kind, row in self._state().items():
            key = self.setup.secrets.get(self._slot(kind, row["url"]))
            found[kind] = {**row, "key_hint": hint(key) if key else ""}
        return found

    @staticmethod
    def _mappings(body: ServerConnection) -> list[dict[str, str]]:
        return [
            {"server": m["server"].strip(), "local": m["local"].strip()}
            for m in body.path_mappings
            if m.get("server", "").strip() and m.get("local", "").strip()
        ]

    def connect(self, kind: Kind, body: ServerConnection, *, save: bool) -> dict[str, Any]:
        url = source_url(body.url)
        old = self._state().get(kind, {})
        typed = body.api_key.get_secret_value().strip() if body.api_key else ""
        key = typed or (
            self.setup.secrets.get(self._slot(kind, url)) if old.get("url") == url else ""
        )
        if not key:
            raise ValueError(f"Enter the key for this {kind.title()} server.")
        users, scope = reader(kind, url, key).users()
        details = {
            "kind": kind,
            "url": url,
            "scope": scope,
            "users": [u["name"] for u in users],
            "path_mappings": self._mappings(body),
            "host": urlsplit(url).hostname,
        }
        if scope == "token-account-only":
            details["note"] = (
                "This key sees only its own account: its played state alone is used, "
                "not every user's."
            )
        if not save:
            return details
        with self.setup.lock:
            state = self._state()
            if typed:
                self.setup.secrets.update({self._slot(kind, url): typed})
            state[kind] = details
            atomic_private(self.path, json.dumps(state).encode())
            if old.get("url") and old["url"] != url:
                self.setup.secrets.update({self._slot(kind, old["url"]): ""})
        return details

    def disconnect(self, kind: Kind) -> dict[str, dict[str, Any]]:
        with self.setup.lock:
            state = self._state()
            if old := state.pop(kind, None):
                atomic_private(self.path, json.dumps(state).encode())
                self.setup.secrets.update({self._slot(kind, old["url"]): ""})
        return self.state()

    def sources(self) -> list[tuple[Jellyfin | Plex, list[dict[str, str]]]]:
        found = []
        for kind, row in self._state().items():
            key = self.setup.secrets.get(self._slot(kind, row["url"]))
            if key:
                found.append((reader(kind, row["url"], key), row.get("path_mappings", [])))  # type: ignore[arg-type]
        return found


class MediaServersWatch:
    """A cleanup watch source over every connected server: a unit is watched by everyone when
    every user of one server played it, by anyone when any user did. A server that cannot be read
    adds nothing."""

    def __init__(self, servers: MediaServers) -> None:
        self.servers = servers
        self.unreadable: list[str] = []  # the servers the last reading could not read

    def evidence(self, client_id: str, units: list[Unit]) -> dict[str, Evidence]:
        found: dict[str, Evidence] = {}
        self.unreadable = []
        for server, mappings in self.servers.sources():
            try:
                users, _ = server.users()
                indexes = [Index(server.played(u["id"]), mappings) for u in users]
            except Exception:  # noqa: BLE001 - the other server and Médias still count
                logger.warning("A %s server could not be read.", server.kind, exc_info=True)
                self.unreadable.append(server.kind)
                continue
            for unit in units:
                hits = [i.has(unit) for i in indexes]
                done = [when for ok, when in hits if ok]
                stamps = [w for w in done if w is not None]
                base = found.get(unit.key, Evidence())
                lasts = [t for t in (base.last, max(stamps) if stamps else None) if t is not None]
                found[unit.key] = Evidence(
                    base.everyone or (bool(indexes) and len(done) == len(indexes)),
                    base.anyone or bool(done),
                    max(lasts) if lasts else None,
                )
        return found
