"""Usenet download clients: SABnzbd and NZBGet (#289, spec #275).

They are not Torrent Clients. A Torrent Client seeds what it downloaded; these hand over a
finished folder and have nothing left to do. They therefore never join `TorrentClient`,
`ClientProfile` or `CLIENT_FIELDS`, which every seeding, Fin du partage, Verification and
Cross-seed path reads: a Usenet client simply cannot be reached from them.

Paths cross this boundary in the client's view; `MappedUsenet` turns them into this app's
through the Path Mappings.
"""

from __future__ import annotations

import base64
import re
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any, Protocol

import httpx

from torrentlinker import net
from torrentlinker.client_folders import ClientFolder
from torrentlinker.domain import PathMapping
from torrentlinker.paths import PathMapper

QUEUED, DOWNLOADING, PAUSED, PROCESSING, COMPLETED, FAILED = (
    "queued",
    "downloading",
    "paused",
    "processing",
    "completed",
    "failed",
)
TIMEOUT = 30


class UsenetKind(StrEnum):
    SABNZBD = "sabnzbd"
    NZBGET = "nzbget"

    @property
    def display_name(self) -> str:
        return {"sabnzbd": "SABnzbd", "nzbget": "NZBGet"}[self.value]


class UsenetError(RuntimeError):
    """The client refused or could not do what was asked; the text never holds a secret."""


@dataclass(frozen=True)
class UsenetJob:
    """One NZB in a Usenet client: waiting, downloading, or in its history."""

    id: str
    name: str
    state: str = QUEUED
    progress: float = 0.0
    size: int = 0
    category: str = ""
    storage: str = ""  # the completed folder, in the client's view; "" until it is known
    error: str = ""

    @property
    def done(self) -> bool:
        return self.state in (COMPLETED, FAILED)


class UsenetClientApi(Protocol):
    def close(self) -> None: ...

    def check(self) -> str:
        """Log in and return the client's version."""
        ...

    def categories(self) -> list[str]: ...
    def folder_settings(self) -> list[ClientFolder]: ...

    def add(self, name: str, data: bytes, category: str = "") -> str:
        """Send an NZB; return the client's id for it."""
        ...

    def jobs(self) -> list[UsenetJob]:
        """The queue, then the history."""
        ...

    def job(self, identifier: str) -> UsenetJob | None: ...
    def remove(self, identifier: str, *, delete_files: bool = False) -> None: ...


def _safe(text: str, *secrets: str) -> str:
    for secret in secrets:
        if secret:
            text = text.replace(secret, "[secret]")
    return text


def _filename(name: str) -> str:
    stem = re.sub(r"[^\w.\- ()\[\]]+", "_", name).strip(" .") or "release"
    return stem if stem.lower().endswith(".nzb") else stem + ".nzb"


def _absolute(folder: str, base: str) -> str:
    if folder.startswith(("/", "\\")) or folder[1:3] == ":\\" or folder[1:3] == ":/":
        return folder
    return f"{base.rstrip('/')}/{folder}"


class SabnzbdApi:
    """SABnzbd's `/api?mode=...&output=json`, signed with its API key (or its login)."""

    def __init__(self, host: str, username: str = "", password: str = "", api_key: str = ""):
        self.host = host.strip().rstrip("/")
        self.username, self.password, self.api_key = username, password, api_key
        self._http = net.client(service="trackers", timeout=TIMEOUT, follow_redirects=True)

    def close(self) -> None:
        self._http.close()

    def _call(self, mode: str, *, files: Any = None, **params: Any) -> dict[str, Any]:
        query = {"mode": mode, "output": "json", **params}
        if self.api_key:
            query["apikey"] = self.api_key
        if self.username:
            query["ma_username"], query["ma_password"] = self.username, self.password
        try:
            if files is None:
                response = self._http.get(f"{self.host}/api", params=query)
            else:
                response = self._http.post(f"{self.host}/api", params=query, files=files)
            response.raise_for_status()
            body = response.json()
        except (httpx.HTTPError, ValueError) as error:
            raise UsenetError(
                _safe(
                    f"SABnzbd did not answer: {type(error).__name__}", self.api_key, self.password
                )
            ) from None
        if not isinstance(body, dict):
            raise UsenetError("SABnzbd gave an answer this app cannot read.")
        if body.get("status") is False and body.get("error"):
            raise UsenetError(
                _safe(f"SABnzbd refused: {body['error']}", self.api_key, self.password)
            )
        return body

    def check(self) -> str:
        self._call("get_cats")  # `version` needs no key: a wrong key must fail the test
        return str(self._call("version").get("version", ""))

    def categories(self) -> list[str]:
        found = self._call("get_cats").get("categories", [])
        return [str(c) for c in found if str(c) != "*"]

    def folder_settings(self) -> list[ClientFolder]:
        config = self._call("get_config").get("config", {})
        misc = config.get("misc", {})
        complete = str(misc.get("complete_dir") or "")
        found = []
        if complete:
            found.append(ClientFolder("Completed", complete, "completed"))
        if misc.get("download_dir"):
            found.append(ClientFolder("Incomplete", str(misc["download_dir"]), "incomplete"))
        for category in config.get("categories", []):
            name, folder = str(category.get("name") or ""), str(category.get("dir") or "")
            if name and name != "*" and folder:
                found.append(ClientFolder(name, _absolute(folder, complete)))
        return found

    def add(self, name: str, data: bytes, category: str = "") -> str:
        extra = {"cat": category} if category else {}
        body = self._call(
            "addfile",
            files={"name": (_filename(name), data, "application/x-nzb")},
            nzbname=re.sub(r"\.nzb$", "", name, flags=re.I),
            **extra,
        )
        ids = body.get("nzo_ids") or []
        if not body.get("status") or not ids:
            raise UsenetError("SABnzbd did not take the NZB.")
        return str(ids[0])

    @staticmethod
    def _queued(slot: dict[str, Any]) -> UsenetJob:
        status = str(slot.get("status", "")).lower()
        state = (
            PAUSED
            if status == "paused"
            else DOWNLOADING
            if status in {"downloading", "fetching", "grabbing"}
            else QUEUED
        )
        try:
            progress = float(slot.get("percentage") or 0) / 100
        except (TypeError, ValueError):
            progress = 0.0
        return UsenetJob(
            str(slot.get("nzo_id", "")),
            str(slot.get("filename", "")),
            state,
            max(0.0, min(1.0, progress)),
            int(float(slot.get("mb") or 0) * 1024 * 1024),
            str(slot.get("cat") or ""),
        )

    @staticmethod
    def _historic(slot: dict[str, Any]) -> UsenetJob:
        status = str(slot.get("status", "")).lower()
        state = COMPLETED if status == "completed" else FAILED if status == "failed" else PROCESSING
        return UsenetJob(
            str(slot.get("nzo_id", "")),
            str(slot.get("name", "")),
            state,
            1.0 if state == COMPLETED else 0.0,
            int(slot.get("bytes") or 0),
            str(slot.get("category") or ""),
            str(slot.get("storage") or "") if state == COMPLETED else "",
            str(slot.get("fail_message") or ""),
        )

    def archived_jobs(self, identifiers: set[str]) -> Iterator[UsenetJob]:
        """Completed jobs Sonarr/Radarr removed from SAB's normal history after import."""
        # SAB compares the comma-separated nzo_ids case-sensitively. Limit each URL and
        # filter the response too, as older servers may ignore an unfamiliar parameter.
        sab_ids = set()
        for identifier in identifiers:
            if re.fullmatch(r"SABnzbd_nzo_[A-Za-z0-9_-]+", identifier):
                sab_ids.add(identifier)
            elif re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", identifier, re.I):
                sab_ids.add(identifier.lower())
        ids = sorted(sab_ids)
        batch_size = 32
        for start in range(0, len(ids), batch_size):
            batch = ids[start : start + batch_size]
            history = self._call(
                "history", archive=1, nzo_ids=",".join(batch), status="Completed", limit=len(batch)
            ).get("history", {})
            for slot in history.get("slots", []):
                if slot.get("nzo_id") in batch and str(slot.get("status")).lower() == COMPLETED:
                    yield self._historic(slot)

    def jobs(self) -> list[UsenetJob]:
        queue = self._call("queue").get("queue", {}).get("slots", [])
        history = self._call("history", limit=200).get("history", {}).get("slots", [])
        return [self._queued(s) for s in queue] + [self._historic(s) for s in history]

    def job(self, identifier: str) -> UsenetJob | None:
        return next((j for j in self.jobs() if j.id == identifier), None)

    def remove(self, identifier: str, *, delete_files: bool = False) -> None:
        self._call("queue", name="delete", value=identifier, del_files=int(delete_files))
        self._call("history", name="delete", value=identifier, del_files=int(delete_files))


class NzbgetApi:
    """NZBGet's JSON-RPC at `/jsonrpc`, behind its basic-auth login."""

    def __init__(self, host: str, username: str = "", password: str = "", api_key: str = ""):
        self.host = host.strip().rstrip("/")
        self.username, self.password = username, password
        self._http = net.client(
            service="trackers",
            timeout=TIMEOUT,
            follow_redirects=True,
            auth=(username, password) if username else None,
        )

    def close(self) -> None:
        self._http.close()

    def _call(self, method: str, *params: Any) -> Any:
        try:
            response = self._http.post(
                f"{self.host}/jsonrpc", json={"method": method, "params": list(params), "id": 1}
            )
            if response.status_code in (401, 403):
                raise UsenetError("NZBGet refused the login. Check the username and password.")
            response.raise_for_status()
            body = response.json()
        except UsenetError:
            raise
        except (httpx.HTTPError, ValueError) as error:
            raise UsenetError(
                _safe(f"NZBGet did not answer: {type(error).__name__}", self.password)
            ) from None
        if not isinstance(body, dict):
            raise UsenetError("NZBGet gave an answer this app cannot read.")
        if body.get("error"):
            raise UsenetError("NZBGet refused the request.")
        return body.get("result")

    def check(self) -> str:
        return str(self._call("version"))

    def _config(self) -> dict[str, str]:
        return {str(r.get("Name")): str(r.get("Value")) for r in self._call("config") or []}

    @staticmethod
    def _category_folders(config: dict[str, str]) -> dict[str, str]:
        found = {}
        for key, value in config.items():
            match = re.fullmatch(r"Category(\d+)\.Name", key)
            if match and value:
                found[value] = config.get(f"Category{match.group(1)}.DestDir", "")
        return found

    def categories(self) -> list[str]:
        return list(self._category_folders(self._config()))

    def folder_settings(self) -> list[ClientFolder]:
        config = self._config()
        main = config.get("MainDir", "")

        def expand(value: str) -> str:
            return value.replace("${MainDir}", main)

        dest, inter = expand(config.get("DestDir", "")), expand(config.get("InterDir", ""))
        found = []
        if dest:
            found.append(ClientFolder("Completed", dest, "completed"))
        if inter:
            found.append(ClientFolder("Incomplete", inter, "incomplete"))
        for name, folder in self._category_folders(config).items():
            found.append(ClientFolder(name, expand(folder) or f"{dest.rstrip('/')}/{name}"))
        return found

    def add(self, name: str, data: bytes, category: str = "") -> str:
        identifier = self._call(
            "append",
            _filename(name),
            base64.b64encode(data).decode("ascii"),
            category,
            0,
            False,
            False,
            "",
            0,
            "SCORE",
            [],
        )
        if not isinstance(identifier, int) or identifier <= 0:
            raise UsenetError("NZBGet did not take the NZB.")
        return str(identifier)

    def jobs(self) -> list[UsenetJob]:
        found = []
        for group in self._call("listgroups") or []:
            status = str(group.get("Status", "")).upper()
            total = int(group.get("FileSizeMB") or 0)
            left = int(group.get("RemainingSizeMB") or 0)
            if status == "PAUSED":
                state = PAUSED
            elif status in {"DOWNLOADING", "FETCHING"}:
                state = DOWNLOADING
            elif status == "QUEUED":
                state = QUEUED
            else:
                state = PROCESSING
            found.append(
                UsenetJob(
                    str(group.get("NZBID", "")),
                    str(group.get("NZBName", "")),
                    state,
                    max(0.0, min(1.0, (total - left) / total)) if total else 0.0,
                    total * 1024 * 1024,
                    str(group.get("Category") or ""),
                )
            )
        for row in self._call("history") or []:
            status = str(row.get("Status", "")).upper()
            ok = status.startswith("SUCCESS")
            failed = status.split("/")[0] in {"FAILURE", "DELETED"}
            found.append(
                UsenetJob(
                    str(row.get("NZBID", "")),
                    str(row.get("Name") or row.get("NZBName", "")),
                    COMPLETED if ok else FAILED if failed else PROCESSING,
                    1.0 if ok else 0.0,
                    int(row.get("FileSizeMB") or 0) * 1024 * 1024,
                    str(row.get("Category") or ""),
                    str(row.get("FinalDir") or row.get("DestDir") or "") if ok else "",
                    "" if ok else status,
                )
            )
        return found

    def job(self, identifier: str) -> UsenetJob | None:
        return next((j for j in self.jobs() if j.id == identifier), None)

    def remove(self, identifier: str, *, delete_files: bool = False) -> None:
        number = int(identifier)
        self._call("editqueue", "GroupFinalDelete" if delete_files else "GroupDelete", "", [number])
        self._call(
            "editqueue", "HistoryFinalDelete" if delete_files else "HistoryDelete", "", [number]
        )


def connect_usenet(
    kind: UsenetKind, host: str, username: str = "", password: str = "", api_key: str = ""
) -> UsenetClientApi:
    if kind is UsenetKind.NZBGET:
        return NzbgetApi(host, username, password)
    return SabnzbdApi(host, username, password, api_key)


@dataclass
class UsenetClientSettings:
    """One SABnzbd or NZBGet. Its password and API key are secrets (`secret_name`)."""

    id: str
    name: str
    kind: UsenetKind = UsenetKind.SABNZBD
    host: str = "http://localhost:8085"
    username: str = ""
    category: str = ""  # the category an NZB is sent under unless a send names another
    path_mappings: list[PathMapping] = field(default_factory=list)
    enabled: bool = True

    def __post_init__(self) -> None:
        self.kind = UsenetKind(self.kind)
        self.path_mappings = [
            PathMapping(**m) if isinstance(m, dict) else m for m in self.path_mappings
        ]

    def secret_name(self, name: str) -> str:
        return f"usenet-{self.id}-{name}"


class MappedUsenet:
    """A Usenet client seen through its Path Mappings: callers only handle local paths."""

    def __init__(self, inner: UsenetClientApi, mapper: PathMapper) -> None:
        self.inner, self.mapper = inner, mapper

    def close(self) -> None:
        self.inner.close()

    def check(self) -> str:
        return self.inner.check()

    def categories(self) -> list[str]:
        return self.inner.categories()

    def folder_settings(self) -> list[ClientFolder]:
        return [replace(f, path=self.mapper.to_local(f.path)) for f in self.inner.folder_settings()]

    def add(self, name: str, data: bytes, category: str = "") -> str:
        return self.inner.add(name, data, category)

    def _local(self, job: UsenetJob) -> UsenetJob:
        return replace(job, storage=self.mapper.to_local(job.storage)) if job.storage else job

    def jobs(self) -> list[UsenetJob]:
        return [self._local(j) for j in self.inner.jobs()]

    def job(self, identifier: str) -> UsenetJob | None:
        found = self.inner.job(identifier)
        return self._local(found) if found else None

    def remove(self, identifier: str, *, delete_files: bool = False) -> None:
        self.inner.remove(identifier, delete_files=delete_files)
