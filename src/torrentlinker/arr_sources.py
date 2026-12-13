"""Owner-configured Sonarr, Radarr, Lidarr and Readarr sources for read-only migration."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Literal
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, Field, SecretStr

from torrentlinker import net
from torrentlinker.web.security import atomic_private

App = Literal["sonarr", "radarr", "lidarr", "readarr", "whisparr", "mylar", "kapowarr"]
SUPPORTED = {
    "sonarr": (4, 5), "radarr": (5, 6, 7), "lidarr": (1, 2, 3), "readarr": (0, 1),
    "whisparr": (2, 3), "mylar": (), "kapowarr": (),
}  # fmt: skip
API = {"lidarr": "v1", "readarr": "v1"}  # Sonarr and Radarr: /api/v3, Lidarr, Readarr: /api/v1
RESOURCES = frozenset(
    "system/status rootfolder remotepathmapping downloadclient series movie episode episodefile "
    "moviefile qualityprofile customformat qualitydefinition tag importlistexclusion exclusions "
    "importlist history queue blocklist config/mediamanagement config/naming indexer "
    "artist album trackfile metadataprofile author book bookfile edition".split()
)


class SourceConnection(BaseModel):
    url: str = Field(max_length=2048)
    api_key: SecretStr | None = None


def source_url(value: str) -> str:
    """Only the origin and optional reverse-proxy base path belong in an instance address."""
    value = value.strip().rstrip("/")
    try:
        parts = urlsplit(value)
        valid = (
            parts.scheme in {"http", "https"}
            and parts.hostname
            and parts.username is None
            and parts.port != 0
            and not parts.query
            and not parts.fragment
            and re.fullmatch(r"(/[A-Za-z0-9._~-]+)*", parts.path)
            and not {".", ".."}.intersection(parts.path.split("/"))
            and not any(c.isspace() or c in "\\%@" for c in parts.netloc)
        )
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("Enter the instance HTTP(S) address without credentials or a query.")
    return value


class ArrSource:
    def __init__(self, base: str, key: str, api: str = "v3"):
        self.base = source_url(base)
        self.api = api
        if not key or key in self.base:
            raise ValueError("Enter the API key separately from the instance address.")
        self._key = key

    def request(self, method: str, resource: str, **params: int):
        """Refuse everything outside the inventory API, including redirects, before following it."""
        if method != "GET" or resource not in RESOURCES:
            raise ValueError("Unsupported read-only inventory operation.")
        allowed = {
            "history": {"page", "pageSize"},
            "queue": {"page", "pageSize"},
            "moviefile": {"movieId"},
            "episodefile": {"seriesId"},
            "episode": {"seriesId"},
            "trackfile": {"artistId"},
            "album": {"artistId"},
            "book": {"authorId"},
            "bookfile": {"authorId"},
            "edition": {"bookId"},
        }
        if any(
            name not in allowed.get(resource, ()) or type(value) is not int or value < 1
            for name, value in params.items()
        ):
            raise ValueError("Unsupported read-only inventory parameter.")
        try:
            with net.client(torrent_client=True, timeout=15, follow_redirects=False) as http:
                response = http.get(
                    f"{self.base}/api/{self.api}/{resource}",
                    headers={"X-Api-Key": self._key},
                    params=params,
                )
                response.raise_for_status()
                return response.json()
        except httpx.HTTPStatusError as error:
            raise ValueError(f"The instance returned HTTP {error.response.status_code}.") from None
        except (ValueError, httpx.HTTPError):
            raise ValueError("Could not read the instance API response.") from None

    def reachable(self) -> bool:
        """Whether the instance answers at all. Any HTTP answer but a proxy's 502, 503 or 504
        counts; a refused connection or a timeout does not."""
        try:
            with net.client(torrent_client=True, timeout=10, follow_redirects=False) as http:
                response = http.get(
                    f"{self.base}/api/{self.api}/system/status", headers={"X-Api-Key": self._key}
                )
        except httpx.TransportError:
            return False
        return response.status_code not in (502, 503, 504)

    def disable_download_client(self, row: dict) -> None:
        """The only write this connector makes, and only after the Owner confirms it at
        takeover (ADR-0036): the same download client, sent back with `enable` false."""
        identifier = row.get("id")
        if type(identifier) is not int or identifier < 1:
            raise ValueError("Unsupported download client.")
        try:
            with net.client(torrent_client=True, timeout=15, follow_redirects=False) as http:
                response = http.put(
                    f"{self.base}/api/{self.api}/downloadclient/{identifier}",
                    headers={"X-Api-Key": self._key},
                    json={**row, "enable": False},
                )
                response.raise_for_status()
        except httpx.HTTPStatusError as error:
            raise ValueError(f"The instance returned HTTP {error.response.status_code}.") from None
        except httpx.HTTPError:
            raise ValueError("Could not disable the instance's download client.") from None

    def status(self, app: App) -> dict[str, str]:
        row = self.request("GET", "system/status")
        if not isinstance(row, dict) or str(row.get("appName", "")).lower() != app:
            raise ValueError(f"This address did not identify itself as {app.title()}.")
        version = str(row.get("version", ""))
        if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)+(?:[-+][\w.-]+)?", version):
            raise ValueError("The instance did not report a valid version.")
        major = int(version.split(".")[0])
        if major not in SUPPORTED[app]:
            raise ValueError(f"Unsupported {app.title()} major version {major}.")
        name = row.get("instanceName") or app.title()
        if not isinstance(name, str) or any(self._key in s for s in (name, version)):
            raise ValueError("The instance returned invalid status details.")
        found = {"app": app, "version": version, "instance_name": name, "url": self.base}
        if app == "whisparr":  # v2 is Sonarr-based and v3 Radarr-based (#286)
            found["line"] = "sonarr" if major == 2 else "radarr"
        return found


def open_source(app: App, url: str, key: str):
    """The read-only connector of an app: Mylar3 and Kapowarr have their own (#288)."""
    if app in ("mylar", "kapowarr"):
        from torrentlinker.arr_comics import ComicSource

        return ComicSource(url, key, app)
    return ArrSource(url, key, API.get(app, "v3"))


class ArrConnections:
    """Shared by the Settings hosts. Only connection metadata is written outside the vault."""

    def __init__(self, setup):
        self.setup = setup._root or setup
        self.path = self.setup.path.parent / "arr-connections.json"
        with self.setup.lock:
            if not hasattr(self.setup, "arr_connection_revisions"):
                self.setup.arr_connection_revisions = {}
            self.revisions = self.setup.arr_connection_revisions

    def state(self) -> dict:
        with self.setup.lock:
            return json.loads(self.path.read_text()) if self.path.exists() else {}

    def visible(self) -> dict:
        """The saved connections the Owner may see: Whisparr's only with adult content on."""
        state = self.state()
        if not self.setup.settings.adult_content:
            state.pop("whisparr", None)
        return state

    @staticmethod
    def _credential(app: App, url: str) -> str:
        # A saved key can only be reused for the same instance and proxy path.
        return f"{app}-key-{hashlib.sha256(url.encode()).hexdigest()}"

    def _adult_only(self, app: App) -> None:
        """Whisparr is an adult Source: nothing of it exists without adult content enabled."""
        if app == "whisparr" and not self.setup.settings.adult_content:
            raise ValueError("Enable adult content in Settings first.")

    def connect(self, app: App, body: SourceConnection, *, save: bool) -> dict:
        self._adult_only(app)
        url = source_url(body.url)
        with self.setup.lock:
            state = self.state()
            old_url = state.get(app, {}).get("url")
            slot = self._credential(app, url)
            typed = body.api_key.get_secret_value().strip() if body.api_key else ""
            key = typed or (self.setup.secrets.get(slot) if old_url == url else "")
            if not key:
                raise ValueError(f"Enter the API key for this {app.title()} instance.")
            revision = self.revisions.get(app, 0)
        details = open_source(app, url, key).status(app)
        if not save:
            return details

        with self.setup.lock:
            if revision != self.revisions.get(app, 0):
                raise ValueError(
                    "This connection changed during the test. Reload Settings and retry."
                )
            state = self.state()
            if typed:
                self.setup.secrets.update({slot: typed})
            state[app] = details
            atomic_private(self.path, json.dumps(state).encode())
            self.revisions[app] = revision + 1
            if old_url and old_url != url:
                self.setup.secrets.update({self._credential(app, old_url): ""})
        return details

    def source(self, app: App) -> ArrSource:
        self._adult_only(app)
        with self.setup.lock:
            url = self.state().get(app, {}).get("url")
            key = self.setup.secrets.get(self._credential(app, url)) if url else ""
            if not key:
                raise ValueError(f"Connect {app.title()} before reading its inventory.")
        return open_source(app, url, key)

    def preview(self, app: App) -> dict:
        from torrentlinker.arr_preview import preview

        if app in ("mylar", "kapowarr"):  # their import reads the comic folders itself (#288)
            from torrentlinker.arr_comics import preview as comics

            return comics(self.source(app), app)  # type: ignore[arg-type]

        return preview(self.setup, self.source(app), app)

    def disconnect(self, app: App) -> dict:
        with self.setup.lock:
            state = self.state()
            self.revisions[app] = self.revisions.get(app, 0) + 1
            if old := state.pop(app, None):
                atomic_private(self.path, json.dumps(state).encode())
                self.setup.secrets.update({self._credential(app, old["url"]): ""})
            return state
