"""Whisparr as an import Source (#286, ADR-0036): v2 (Sonarr-based) and v3 (Radarr-based).

Both lines answer under `/api/v3`; the major version in `system/status` tells them apart. The
importer reads titles the Radarr way: a Whisparr v3 `movie` is a title, and a Whisparr v2
episode (a scene of a studio's series) is shown to it as one, by `WhisparrView`, a read-only
adapter over the connector: it only calls GET on the same inventory the connector allows.

A title is identified by its StashDB or TPDB id (`identities`): never by its name, and never by
a TMDb id. A title without one is Conflicted. The identity is the primary id as `stash:<uuid>`
or `tpdb:<id>`, StashDB's first.
"""

from __future__ import annotations

import logging
import sqlite3
from collections import defaultdict
from contextlib import closing
from pathlib import Path
from typing import Any

from torrentlinker.adult_identity import stash_id, tpdb_id

logger = logging.getLogger(__name__)

STASH_FIELDS = ("stashId", "stashdbId", "stashDbId")
TPDB_FIELDS = ("tpdbId", "tpdbSceneId", "theporndbId")
# The metadata server a Whisparr v2 reads its studios and scenes from (keyless, read only).
METADATA_SITE = "https://api.whisparr.com/v3/site/"
DATABASE = "whisparr2.db"


def line(version: str) -> str:
    """The line a Whisparr version belongs to: v2 is Sonarr-based, v3 Radarr-based."""
    return "sonarr" if str(version).split(".")[0] == "2" else "radarr"


def identities(row: dict[str, Any]) -> dict[str, str]:
    """The StashDB and TPDB ids a Whisparr title states: their own fields, else a `foreignId`
    that is a UUID (a StashDB scene)."""
    found: dict[str, str] = {}
    for name in STASH_FIELDS:
        if ref := stash_id(row.get(name)):
            found["stash"] = ref
            break
    if "stash" not in found and (ref := stash_id(row.get("foreignId"))):
        found["stash"] = ref
    for name in TPDB_FIELDS:
        if ref := tpdb_id(row.get(name)):
            found["tpdb"] = ref
            break
    return found


def identity(row: dict[str, Any]) -> str:
    found = identities(row)
    return (
        f"stash:{found['stash']}" if "stash" in found else f"tpdb:{found['tpdb']}" if found else ""
    )


def split(value: str) -> dict[str, str]:
    """The id a `stash:<uuid>` or `tpdb:<id>` identity names, as a follow's body."""
    source, _, ref = str(value).partition(":")
    return {source: ref} if source in ("stash", "tpdb") and ref else {}


def database_scenes(config: str) -> dict[int, str]:
    """Each scene's TPDB id in a Whisparr v2 database, keyed by Whisparr's own scene id (an
    episode's `TvdbId`). `config` is the database or its config folder. Opened read-only."""
    path = Path(config)
    if path.is_file() and path.suffix.lower() == ".xml":
        path = path.parent
    if path.is_dir():
        path = path / DATABASE
    if not path.is_file():
        raise ValueError("Whisparr's database was not found there.")
    for suffix in ("mode=ro", "mode=ro&immutable=1"):  # the second: a database in WAL mode
        try:
            with closing(sqlite3.connect(f"{path.resolve().as_uri()}?{suffix}", uri=True)) as db:
                rows = db.execute("SELECT TvdbId, ExternalId FROM Episodes").fetchall()
        except sqlite3.Error:
            continue
        return {int(t): ref for t, e in rows if t and (ref := tpdb_id(e))}
    raise ValueError("Whisparr's database could not be read.")


class SceneIds:
    """The TPDB id of each Whisparr v2 scene, which its API does not give (#47): an episode
    carries only Whisparr's own metadata id, `tvdbId`. The id is read from Whisparr's database
    when its config folder is given, else from the metadata server Whisparr itself reads, once
    per studio. A scene neither knows stays without an id, so the import marks it Conflicted."""

    def __init__(self, config: str = "") -> None:
        self.config = config.strip()
        self._database: dict[int, str] | None = None
        self._sites: dict[int, dict[int, str]] = {}

    def check(self) -> None:
        """Refuse a config folder that holds no readable Whisparr database, before any read."""
        if self.config and self._database is None:
            self._database = database_scenes(self.config)

    def scene(self, studio: Any, scene: Any) -> str:
        if not isinstance(scene, int) or scene < 1:
            return ""
        self.check()
        if self._database and (ref := self._database.get(scene)):
            return ref
        if not isinstance(studio, int) or studio < 1:
            return ""
        if studio not in self._sites:
            self._sites[studio] = self._site(studio)
        return self._sites[studio].get(scene, "")

    @staticmethod
    def _site(studio: int) -> dict[int, str]:
        import httpx

        from torrentlinker import net

        try:
            with net.client(timeout=20, follow_redirects=False) as http:
                answer = http.get(f"{METADATA_SITE}{studio}")
                answer.raise_for_status()
                episodes = answer.json().get("Episodes") or []
        except (httpx.HTTPError, ValueError, AttributeError) as error:
            logger.warning("Whisparr's metadata server did not answer for a studio: %s", error)
            return {}
        return {
            e["ForeignId"]: ref
            for e in episodes
            if isinstance(e, dict)
            and isinstance(e.get("ForeignId"), int)
            and (ref := tpdb_id(e.get("ExternalId")))
        }


class WhisparrView:
    """A Whisparr v2 read as if it were a Radarr: each episode is a `movie`, each episode file a
    `moviefile` of it, and the queue and history name the episode as their `movieId`."""

    def __init__(self, source, scene_ids: SceneIds | None = None) -> None:
        self.source = source
        self.scene_ids = scene_ids or SceneIds()
        self.base, self.api = source.base, source.api
        self._scenes: list[dict[str, Any]] | None = None
        self._files: dict[int, list[dict[str, Any]]] = defaultdict(list)

    def _rows(self, resource: str, **params: int) -> list[dict[str, Any]]:
        found = self.source.request("GET", resource, **params)
        if not isinstance(found, list) or not all(isinstance(r, dict) for r in found):
            raise ValueError(f"Invalid {resource} inventory.")
        return found

    def _load(self) -> list[dict[str, Any]]:
        if self._scenes is not None:
            return self._scenes
        scenes = []
        for series in sorted(self._rows("series"), key=lambda r: r["id"]):
            files = {f["id"]: f for f in self._rows("episodefile", seriesId=series["id"])}
            for episode in sorted(
                self._rows("episode", seriesId=series["id"]), key=lambda r: r["id"]
            ):
                file = files.get(episode.get("episodeFileId"))
                scene = {
                    **series,
                    **{k: v for k, v in episode.items() if k not in ("seasons", "statistics")},
                    "id": episode["id"],
                    "title": episode.get("title") or series.get("title") or "",
                    "studio": series.get("title") or "",
                    "monitored": bool(episode.get("monitored") and series.get("monitored")),
                    "year": str(episode.get("airDate") or series.get("year") or "")[:4] or None,
                    "path": series.get("path"),
                    "qualityProfileId": series.get("qualityProfileId"),
                    "hasFile": file is not None,
                }
                for name in (*STASH_FIELDS, *TPDB_FIELDS, "foreignId"):
                    if episode.get(name):  # the scene's own id, not its studio's
                        scene[name] = episode[name]
                    else:
                        scene.pop(name, None)
                if not identities(scene) and (
                    ref := self.scene_ids.scene(series.get("tvdbId"), episode.get("tvdbId"))
                ):
                    scene["tpdbId"] = ref
                scenes.append(scene)
                if file is not None:
                    self._files[episode["id"]].append({**file, "movieId": episode["id"]})
        self._scenes = scenes
        return scenes

    def request(self, method: str, resource: str, **params: int):
        if resource == "movie":
            return self._load()
        if resource == "moviefile":
            self._load()
            return list(self._files.get(params.get("movieId", 0), []))
        if resource in ("history", "queue"):
            found = self.source.request(method, resource, **params)
            records = [{**r, "movieId": r.get("episodeId")} for r in found["records"]]
            return {**found, "records": records}
        if resource == "exclusions":  # Sonarr's name for them
            return self.source.request(method, "importlistexclusion")
        if resource == "customformat":
            try:
                return self.source.request(method, resource)
            except ValueError:  # a Sonarr v3 line has none
                return []
        return self.source.request(method, resource, **params)


def readable(source, status: dict[str, str], scene_ids: SceneIds | None = None):
    """The Whisparr as the importer reads it: a v3 as it is, a v2 through `WhisparrView`."""
    return WhisparrView(source, scene_ids) if status.get("line") == "sonarr" else source
