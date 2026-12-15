"""Import a connected Radarr, Sonarr or Lidarr in one click (#256, #259, ADR-0036).

The import reads the dry run (`arr_preview`) and writes TorrentLinker records only, keyed by
(Source, its movie or series id) so a re-run updates them in place. It never writes to the
Source, except after the Owner confirms it in the request: one write per download client,
`enable` false.

A run keeps a snapshot of everything read and a journal (`arr-import/<run id>/`), so an
interrupted run resumes where it stopped and a rollback (#258) can find what a run wrote:
every record carries the run that created it and the run that last changed it.

Until takeover, #241's guard keeps the Source's folders owned. Takeover is either the Source no
longer answering (probed from a background loop, several times in a row) or the confirmed write.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
import uuid
from collections import Counter
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from torrentlinker.arr_preview import BUCKETS, rows, series_identities
from torrentlinker.arr_sources import App, ArrConnections, ArrSource
from torrentlinker.arr_whisparr import SceneIds, identity, readable, split
from torrentlinker.organisation import template_error
from torrentlinker.web.security import atomic_private

logger = logging.getLogger(__name__)

NO_LIMIT_GB = 1_000_000  # the daily limits are lifted for a migrating user; the reserve stays
NO_LIMIT_TORRENTS = 1000
RANGE_EVERY = 60.0  # seconds between two looks at the adopted downloads
PROBE_EVERY = 300.0  # seconds between two probes of a Source waiting to be taken over
STOPPED_AFTER = 3  # consecutive probes that find the Source gone
FLUSH_EVERY = 25
UNFINISHED = ("running", "interrupted")
APPS: tuple[App, ...] = ("radarr", "sonarr", "lidarr", "whisparr")


class ArrImport:
    def __init__(
        self,
        setup,
        follows,
        storage,
        *,
        clock: Callable[[], float] = time.time,
        make_source: Callable[[App], ArrSource] | None = None,
        range_one: Callable[..., str] | None = None,
    ) -> None:
        self.setup, self.follows, self.storage, self.clock = setup, follows, storage, clock
        self.range_one = range_one  # Auto's single-torrent ranging, for adopted downloads
        self.connections = ArrConnections(setup)
        self.make_source = make_source or self.connections.source
        from torrentlinker.arr_readarr import ReadarrImport

        self.readarr = ReadarrImport(
            setup, follows, lambda app: self.make_source(app), clock=lambda: self.clock()
        )  # Readarr's import is a small one of its own (#270)
        from torrentlinker.arr_comics import ComicsImport

        self.comics = {
            app: ComicsImport(
                setup, follows, lambda a: self.make_source(a), app, clock=lambda: self.clock()
            )
            for app in ("mylar", "kapowarr")
        }  # so are Mylar3's and Kapowarr's (#288)
        self.dir = self.connections.path.parent / "arr-import"
        self.taken_path = self.connections.path.parent / "arr-takeover.json"
        self.db, self.lock = follows.db, follows.lock
        self._running = threading.Lock()
        self._probed: dict[str, float] = {}
        with self.lock, self.db:
            self.db.executescript(
                """
                CREATE TABLE IF NOT EXISTS arr_record (
                    source TEXT, kind TEXT, source_id TEXT, tmdb TEXT DEFAULT '',
                    title TEXT DEFAULT '', library TEXT DEFAULT '', follow TEXT DEFAULT '',
                    evidence TEXT DEFAULT '{}', digest TEXT, created_run TEXT, run TEXT,
                    updated REAL, follow_made INTEGER DEFAULT 0, follow_fp TEXT DEFAULT '',
                    PRIMARY KEY(source, kind, source_id));
                -- "Never propose" marks, from the Source's exclusions: no existing mechanism
                -- keeps a title the Owner never wants proposed.
                CREATE TABLE IF NOT EXISTS arr_never_propose (
                    source TEXT, tmdb TEXT, title TEXT DEFAULT '', year TEXT DEFAULT '',
                    created_run TEXT, run TEXT, PRIMARY KEY(source, tmdb));
                -- A download pending in the Source's queue at import (#258): its title's follow
                -- and the provenance its folder gave.
                CREATE TABLE IF NOT EXISTS arr_adoption (
                    source TEXT, download_id TEXT, title TEXT DEFAULT '', movie_id TEXT DEFAULT '',
                    follow TEXT DEFAULT '', marked INTEGER DEFAULT 0, folder TEXT DEFAULT '',
                    client TEXT DEFAULT '', ranged REAL DEFAULT 0,
                    created_run TEXT, run TEXT, updated REAL,
                    PRIMARY KEY(source, download_id));
                """
            )
            have = {r[1] for r in self.db.execute("PRAGMA table_info(arr_record)")}
            for column, ddl in (
                ("follow_made", "INTEGER DEFAULT 0"),
                ("follow_fp", "TEXT DEFAULT ''"),
            ):
                if column not in have:
                    self.db.execute(f"ALTER TABLE arr_record ADD COLUMN {column} {ddl}")
            have = {r[1] for r in self.db.execute("PRAGMA table_info(arr_adoption)")}
            for column, ddl in (("client", "TEXT DEFAULT ''"), ("ranged", "REAL DEFAULT 0")):
                if column not in have:
                    self.db.execute(f"ALTER TABLE arr_adoption ADD COLUMN {column} {ddl}")

    # -- Runs --------------------------------------------------------------------------------

    def _journals(self, app: str) -> list[dict[str, Any]]:
        found = []
        for path in self.dir.glob("*/journal.json"):
            try:
                journal = json.loads(path.read_text())
            except (OSError, ValueError):
                continue
            if journal.get("source") == app:
                found.append(journal)
        return sorted(found, key=lambda j: (j["started"], j["seq"]))

    def _save(self, journal: dict[str, Any]) -> None:
        folder = self.dir / journal["run_id"]
        folder.mkdir(parents=True, exist_ok=True)
        atomic_private(folder / "journal.json", json.dumps(journal, sort_keys=True).encode())

    def _taken(self, app: str) -> dict[str, Any] | None:
        try:
            return json.loads(self.taken_path.read_text()).get(app)
        except (OSError, ValueError):
            return None

    def status(self, app: App, run_id: str = "") -> dict[str, Any]:
        if app == "readarr":
            return self.readarr.status()
        if app in self.comics:
            return self.comics[app].status()
        if app == "whisparr" and not self.follows.adult.enabled():
            return {}  # nothing adult exists without adult content
        found = self._journals(app)
        if run_id:
            found = [j for j in found if j["run_id"] == run_id]
            if not found:
                raise ValueError("This import run does not exist.")
        return self._public(found[-1]) if found else {}

    def _public(self, journal: dict[str, Any]) -> dict[str, Any]:
        outcomes = journal["outcomes"]
        counts = {b: 0 for b in BUCKETS}
        reasons: dict[str, Counter] = {b: Counter() for b in BUCKETS}
        for bucket, reason in outcomes.values():
            counts[bucket] += 1
            reasons[bucket][reason] += 1
        return {
            "run_id": journal["run_id"],
            "source": journal["source"],
            "status": journal["status"],
            "started": journal["started"],
            "finished": journal.get("finished"),
            "error": journal.get("error", ""),
            "counts": counts,
            "reasons": {b: dict(sorted(r.items())) for b, r in reasons.items()},
            "records": journal["records"],
            "takeover": journal.get("takeover"),
            "waiting_for": "stop" if journal["status"] == "waiting" else "",
            "stop_hint": journal.get("stop_hint", ""),
            "probe_failures": journal.get("probe_failures", 0),
            "last_probe": journal.get("last_probe"),
            "deletable": journal.get("deletable", []) if journal.get("takeover") else [],
            "adopted": journal.get("adopted", []),
            "profiles": journal.get("profiles", []),
            "metadata_profiles": journal.get("metadata_profiles", []),
            "rollback": journal.get("rollback"),
        }

    def run(
        self,
        app: App,
        *,
        confirm_disable_clients: bool = False,
        roots: list[str] | None = None,
        config: str = "",
    ) -> dict[str, Any]:
        """One click. Resumes an unfinished run of this Source, else starts a new one."""
        if app == "readarr":
            return self.readarr.run(roots=roots, config=config)
        if app in self.comics:
            return self.comics[app].run(roots=roots, config=config)
        if app == "whisparr" and config.strip():
            SceneIds(config).check()  # a folder without Whisparr's database is refused at once
        if not self._running.acquire(blocking=False):
            raise ValueError("An import is already running.")
        try:
            source = self.make_source(app)
            unfinished = [j for j in self._journals(app) if j["status"] in UNFINISHED]
            journal = unfinished[-1] if unfinished else self._start(app, source)
            if app == "whisparr" and config.strip():
                journal["config"] = config.strip()  # where its scene ids are read (#47)
            journal["status"], journal["error"] = "running", ""
            self._save(journal)
            try:
                self._execute(app, source, journal, confirm_disable_clients)
            except Exception as error:
                journal["status"] = "interrupted"
                journal["error"] = self.setup.secrets.redact(str(error))[:300]
                self._save(journal)
                raise
            return self._public(journal)
        finally:
            self._running.release()

    def _start(self, app: str, source: ArrSource) -> dict[str, Any]:
        journal = {
            "run_id": uuid.uuid4().hex[:12],
            "source": app,
            "started": self.clock(),
            "seq": len(list(self.dir.glob("*/journal.json"))),
            "status": "running",
            "steps": {},
            "outcomes": {},
            "records": {"created": 0, "updated": 0, "unchanged": 0},
            "done": [],
            "disabled": [],
            "probe_failures": 0,
        }
        self._save(journal)
        return journal

    def _execute(self, app, source, journal, confirm: bool) -> None:
        snapshot = self._read(app, source, journal)
        steps = journal["steps"]
        if "switches" not in steps:
            self._switches(snapshot, journal)
            steps["switches"] = "done"
            self._save(journal)
        self._profiles(snapshot, journal)
        if app == "lidarr":
            self._music(app, snapshot, journal)
        else:
            self._titles(app, snapshot, journal)
        self._adopt(app, snapshot, journal)
        self._exclusions(app, snapshot, journal)
        journal["deletable"] = self._deletable(app, snapshot)
        journal["stop_hint"] = self._stop_hint(app, snapshot)
        if (taken := self._taken(app)) and taken.get("url") == snapshot["status"]["url"]:
            journal["takeover"] = {"at": taken["at"], "how": taken["how"], "run_id": taken["run"]}
            journal["status"] = "taken_over"
        elif confirm:
            self._disable_clients(source, journal)
            self._take_over(app, snapshot["status"]["url"], journal, "confirmed")
        else:
            journal["status"] = "waiting"
        journal["finished"] = self.clock()
        self._save(journal)

    # -- Reading -----------------------------------------------------------------------------

    def _read(self, app: str, source: ArrSource, journal: dict[str, Any]) -> dict[str, Any]:
        path = self.dir / journal["run_id"] / "snapshot.json"
        if journal["steps"].get("read") == "done" and path.exists():
            return json.loads(path.read_text())
        from torrentlinker.arr_preview import preview

        def one(resource: str):
            result = view.request("GET", resource)
            return result if isinstance(result, dict) else {}

        # A Whisparr v2 answers as a Radarr would (#286).
        scene_ids = SceneIds(journal.get("config", "")) if app == "whisparr" else None
        view = (
            readable(source, source.status("whisparr"), scene_ids) if app == "whisparr" else source
        )
        system = one("system/status")
        clients = [
            {k: row.get(k) for k in ("id", "name", "implementation", "protocol", "enable")}
            for row in rows(view, "downloadclient")
        ]
        snapshot = {
            "run_id": journal["run_id"],
            "read_at": self.clock(),
            "system": {
                k: system.get(k)
                for k in ("appName", "instanceName", "version", "isDocker", "appData", "osName")
            },
            "preview": preview(self.setup, source, app, scene_ids),
            "naming": one("config/naming"),
            "mediamanagement": one("config/mediamanagement"),
            "profiles": [
                {k: p.get(k) for k in ("id", "name", "upgradeAllowed", "cutoff")}
                for p in rows(view, "qualityprofile")
            ],
            "exclusions": rows(
                view, "importlistexclusion" if app in ("sonarr", "lidarr") else "exclusions"
            ),
            "download_clients": clients,
        }
        snapshot["status"] = snapshot["preview"]["source"]
        folder = self.dir / journal["run_id"]
        folder.mkdir(parents=True, exist_ok=True)
        atomic_private(path, json.dumps(snapshot, sort_keys=True).encode())
        journal["steps"]["read"] = "done"
        self._save(journal)
        return snapshot

    # -- Switches ----------------------------------------------------------------------------

    def _switches(self, snapshot: dict[str, Any], journal: dict[str, Any]) -> None:
        out = journal["outcomes"]
        app = snapshot["status"]["app"]
        kind = self._kind(app)
        movies = [
            r for b in BUCKETS for r in snapshot["preview"]["records"][b] if r["kind"] == kind
        ]
        profiles = {p["id"]: p for p in snapshot["profiles"]}
        used = {m.get("quality_profile_id") for m in movies}
        changes: dict[str, Any] = {
            "auto": True,
            "retry": True,
            "keep_library": True,
            "daily_gb": NO_LIMIT_GB,
            "daily_torrents": NO_LIMIT_TORRENTS,
        }
        if app not in ("lidarr", "whisparr") and any(
            profiles.get(i, {}).get("upgradeAllowed") for i in used
        ):
            changes["upgrade"] = True
        if app == "sonarr":
            changes["episodes"] = True  # Sonarr grabs each episode as it airs
        asked = {f"follows.{k}": v for k, v in changes.items()}
        wanted = {**asked, "trust_names": True, "cross_seed.on_completion": True}
        wanted["unpack_on_completion"] = True  # replaces Unpackerr (#261)
        hardlinks = snapshot["mediamanagement"].get("copyUsingHardlinks") is True
        if hardlinks:
            wanted["link_into_library"] = True
        before = {key: self._switch_get(key) for key in wanted}
        self.follows.set_settings(changes)
        out["setting:follows"] = ["imported", "switches_ticked"]
        self._switch_set("trust_names", True)
        out["setting:trust_names"] = ["imported", "switch_ticked"]
        self._switch_set("unpack_on_completion", True)
        self._switch_set("cross_seed.on_completion", True)  # replaces cross-seed's webhook (#260)
        if hardlinks:
            self._switch_set("link_into_library", True)  # applies on one disk only (ADR-0035)
            out["setting:link_into_library"] = ["imported", "hardlinks_on"]
        else:
            out["setting:link_into_library"] = ["skipped", "hardlinks_off"]
        prefix = {"sonarr": "naming:series:", "lidarr": "naming:music:"}.get(app, "naming:")
        templates = {
            f"{prefix}{lib}": self._switch_get(f"{prefix}{lib}")
            for lib in {lib["path"] for lib in self.follows.libraries()}
        }
        out["setting:naming"] = (
            ["skipped", "adult_naming"]  # an adult library keeps its own naming (#286)
            if app == "whisparr"
            else self._series_naming(snapshot, movies)
            if app == "sonarr"
            else self._music_naming(snapshot, movies)
            if app == "lidarr"
            else self._naming(snapshot, movies)
        )
        after = {key: self._switch_get(key) for key in (*wanted, *templates)}
        before.update(templates)
        # What this run ticked, to undo it in a rollback: only the switches it changed.
        journal["switch_changes"] = [
            {"switch": key, "before": before[key], "after": after[key]}
            for key in before
            if before[key] != after[key]
        ]

    def _switch_get(self, key: str) -> Any:
        if key.startswith("follows."):
            return self.follows.settings()[key.removeprefix("follows.")]
        if key.startswith("cross_seed."):
            return getattr(self.setup.settings.cross_seed, key.removeprefix("cross_seed."))
        if key == "trust_names":
            return self.setup.settings.release_score.get("trust_names")
        if key == "link_into_library":
            return self.storage.link_into_library()
        if key == "unpack_on_completion":
            return self.storage.unpack_on_completion()
        folder, kind = self._naming_key(key)
        return self.storage.templates().get(folder, {}).get(kind, "")

    @staticmethod
    def _naming_key(key: str) -> tuple[str, str]:
        """The library and template kind a `naming:` switch names."""
        folder = key.removeprefix("naming:")
        for kind in ("series", "music"):
            if folder.startswith(f"{kind}:"):
                return folder.removeprefix(f"{kind}:"), kind
        return folder, "film"

    def _switch_set(self, key: str, value: Any) -> None:
        if key.startswith("follows."):
            self.follows.set_settings({key.removeprefix("follows."): value})
        elif key.startswith("cross_seed."):
            with self.setup.lock:
                setattr(self.setup.settings.cross_seed, key.removeprefix("cross_seed."), value)
                self.setup.save()
        elif key == "trust_names":
            with self.setup.lock:
                score = {**self.setup.settings.release_score}
                if value is None:
                    score.pop("trust_names", None)
                else:
                    score["trust_names"] = value
                self.setup.settings.release_score = score
                self.setup.save()
        elif key == "link_into_library":
            self.storage.set_link_into_library(bool(value))
        elif key == "unpack_on_completion":
            self.storage.set_unpack_on_completion(bool(value))
        else:
            folder, kind = self._naming_key(key)
            self.storage.set_template(folder, kind, str(value or ""))

    def _profiles(self, snapshot: dict[str, Any], journal: dict[str, Any]) -> None:
        """Each quality profile's ReleaseScore profile, written (or updated) by name (#257)."""
        from torrentlinker.release_score.preferences import Preferences, Profile

        listed = snapshot["preview"].get("profiles", [])
        journal["profiles"] = listed  # what the sheet lists (#257)
        if snapshot["status"]["app"] == "lidarr":
            journal["metadata_profiles"] = snapshot["preview"].get("metadata_profiles", [])
        found = [e for e in listed if e["release_score"]["profile"] is not None]
        if not found or snapshot["status"]["app"] == "whisparr":  # adult titles have no score
            return
        if not found:
            return
        with self.setup.lock:
            score = dict(self.setup.settings.release_score)
            profiles = {
                n: p.model_dump() for n, p in Preferences.model_validate(score).profiles.items()
            }
            created = journal.setdefault("profiles_made", {})
            for entry in found:
                made = entry["release_score"]
                dump = Profile.model_validate(made["profile"]).model_dump()
                if made["name"] not in profiles:
                    created[made["name"]] = dump  # this run made it: a rollback removes it
                elif made["name"] in created:
                    created[made["name"]] = dump
                profiles[made["name"]] = dump
            self.setup.settings.release_score = {**score, "profiles": profiles}
            self.setup.save()
        self._save(journal)

    def _naming(self, snapshot: dict[str, Any], movies: list[dict[str, Any]]) -> list[str]:
        naming = snapshot["naming"]
        if naming.get("renameMovies") is not True:
            return ["skipped", "no_rename"]
        folder, name = naming.get("movieFolderFormat"), naming.get("standardMovieFormat")
        if not folder or not name:
            return ["skipped", "no_naming"]
        template = f"{folder}/{name}"
        if why := template_error(template):
            logger.info("Radarr's naming is not imported: %s", why)
            return ["unsupported", "naming_token"]
        libraries = {lib["path"] for lib in self.follows.libraries() if lib.get("kind") == "films"}
        used = {
            str(path)
            for m in movies
            if (path := self._library(snapshot, m, libraries)) not in ("", "auto")
        }
        for library in sorted(used):
            self.storage.set_template(library, "film", template)
        return ["imported", "naming_template"] if used else ["skipped", "no_library"]

    def _series_naming(self, snapshot: dict[str, Any], series: list[dict[str, Any]]) -> list[str]:
        """Sonarr's series folder, season folder and episode name, as the library's series
        template; a token TorrentLinker does not know leaves the library's own template."""
        naming = snapshot["naming"]
        if naming.get("renameEpisodes") is not True:
            return ["skipped", "no_rename"]
        parts = [
            naming.get(k)
            for k in ("seriesFolderFormat", "seasonFolderFormat", "standardEpisodeFormat")
        ]
        if not all(parts):
            return ["skipped", "no_naming"]
        template = "/".join(str(p) for p in parts)
        if why := template_error(template):
            logger.info("Sonarr's naming is not imported: %s", why)
            return ["unsupported", "naming_token"]
        libraries = self._libraries("series")
        used = {
            str(path)
            for m in series
            if (path := self._library(snapshot, m, libraries)) not in ("", "auto")
        }
        for library in sorted(used):
            self.storage.set_template(library, "series", template)
        return ["imported", "naming_template"] if used else ["skipped", "no_library"]

    def _music_naming(self, snapshot: dict[str, Any], artists: list[dict[str, Any]]) -> list[str]:
        """Lidarr's artist folder and standard track format, as the library's music template;
        a token TorrentLinker does not know leaves the library's own template. The multi-disc
        format is not read: a multi-disc album gets TorrentLinker's disc level."""
        naming = snapshot["naming"]
        if naming.get("renameTracks") is not True:
            return ["skipped", "no_rename"]
        parts = [naming.get(k) for k in ("artistFolderFormat", "standardTrackFormat")]
        if not all(parts):
            return ["skipped", "no_naming"]
        template = "/".join(str(p) for p in parts)
        if why := template_error(template):
            logger.info("Lidarr's naming is not imported: %s", why)
            return ["unsupported", "naming_token"]
        libraries = self._libraries("music")
        used = {
            str(path)
            for a in artists
            if (path := self._library(snapshot, a, libraries)) not in ("", "auto")
        }
        for library in sorted(used):
            self.storage.set_template(library, "music", template)
        return ["imported", "naming_template"] if used else ["skipped", "no_library"]

    @staticmethod
    def _kind(app: str) -> str:
        return {"sonarr": "series", "lidarr": "artist"}.get(app, "movie")

    def _libraries(self, kind: str) -> set[str]:
        """The organised libraries a title of this kind may live in: a films library never
        takes a series, and a library of another kind takes either."""
        names = {"artist": "music", "music": "music", "series": "series", "adult": "adult"}
        fits = (names.get(kind, "films"), "other")
        return {lib["path"] for lib in self.follows.libraries() if lib.get("kind", "other") in fits}

    def _titles(self, app: str, snapshot: dict[str, Any], journal: dict[str, Any]) -> None:
        """Radarr's films or Sonarr's series, as records and follows."""
        preview = snapshot["preview"]
        kind = self._kind(app)
        files: dict[Any, list[dict[str, Any]]] = {}
        for record in preview["records"]["imported"]:
            if record["kind"] in ("moviefile", "episodefile"):
                files.setdefault(record["parent_id"], []).append(record)
        libraries = self._libraries("adult" if app == "whisparr" else kind)
        out, done = journal["outcomes"], set(journal["done"])
        titles = sorted(
            ((b, r) for b in BUCKETS for r in preview["records"][b] if r["kind"] == kind),
            key=lambda pair: pair[1]["id"],
        )
        for number, (bucket, title) in enumerate(titles, 1):
            key = f"{kind}:{title['id']}"
            if key in done:
                continue
            tmdb = str(title.get("tmdb_id") or "")
            held = bucket == "imported" and title["reason"] == "verified_path"
            wanted = bucket == "skipped" and title["reason"] == "no_file" and title.get("monitored")
            if bucket == "skipped" and title["reason"] == "no_file" and not wanted:
                out[key] = ["skipped", "no_file_unmonitored"]
            elif not (held or wanted) or not tmdb:
                out[key] = [bucket, title["reason"]]
            else:
                self._record(
                    app, snapshot, title, files.get(title["id"], []), held, libraries, journal
                )
                out[key] = [
                    "imported",
                    "verified_path"
                    if held
                    else "wanted_" + {"series": "series", "movie": "film"}[kind]
                    if app != "whisparr"
                    else "wanted_title",
                ]
            journal["done"].append(key)
            if number % FLUSH_EVERY == 0:
                self._save(journal)
        self._save(journal)

    # -- Films and series --------------------------------------------------------------------

    @staticmethod
    def _library(snapshot: dict[str, Any], movie: dict[str, Any], libraries: set[str]) -> str:
        """The organised library of a film: the one that is, holds or lies inside its root."""
        root = next(
            (r for r in snapshot["preview"]["roots"] if r["source"] == movie.get("source_root")),
            None,
        )
        if not root or not root["local"]:
            return "auto"
        local = Path(root["local"])
        found = {
            lib
            for lib in libraries
            if Path(lib) == local or local.is_relative_to(lib) or Path(lib).is_relative_to(local)
        }
        return next(iter(found)) if len(found) == 1 else "auto"

    @staticmethod
    def _plan(snapshot: dict[str, Any], series: dict[str, Any]) -> dict[str, Any]:
        """What a Sonarr series asks of its follow: the monitored seasons (the specials only
        when season 0 is monitored), whether new seasons are monitored, and the highest season
        Sonarr already lists, so only later ones count as new."""
        seasons = [
            r
            for b in BUCKETS
            for r in snapshot["preview"]["records"][b]
            if r["kind"] == "season" and r["series_id"] == series["id"]
        ]
        return {
            "seasons": sorted({r["number"] for r in seasons if r["monitored"] and r["number"] > 0}),
            "specials": any(r["monitored"] for r in seasons if r["number"] == 0),
            "new_seasons": series.get("new_items") == "all",
            "baseline": max((r["number"] for r in seasons), default=0),
        }

    def _record(self, app, snapshot, movie, files, held, libraries, journal) -> None:
        kind = self._kind(app)
        tmdb = str(movie["tmdb_id"])
        library = self._library(snapshot, movie, libraries)
        root = next(
            (r for r in snapshot["preview"]["roots"] if r["source"] == movie.get("source_root")),
            None,
        )
        ids = {"tmdb": tmdb, "imdb": movie.get("imdb_id") or ""}
        if app == "whisparr":
            ids = dict(movie.get("ids") or {})
        plan: dict[str, Any] = {}
        if kind == "series":
            ids = {"tmdb": tmdb, "tvdb": str(movie.get("tvdb_id") or "")}
            plan = self._plan(snapshot, movie)
        evidence = {
            "root": movie.get("source_root"),
            "proof": root["proof"] if root and held else None,
            "files": [f["local_path"] for f in files],
            "ids": ids,
            **({"plan": plan} if plan else {}),
        }
        translation = {} if app == "whisparr" else self._translation(snapshot, movie)
        follows_it = bool(movie.get("monitored")) and (
            kind == "movie" or bool(plan["seasons"] or plan["specials"] or plan["new_seasons"])
        )
        payload = {
            "profile": translation,
            "title": movie["title"],
            "tmdb": tmdb,
            "library": library,
            "evidence": evidence,
            "monitored": bool(movie.get("monitored")),
            "held": held,
        }
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        api = (
            self.follows.adult
            if app == "whisparr"
            else self.follows.series
            if kind == "series"
            else self.follows
        )
        with self.lock:
            old = self.db.execute(
                "SELECT digest, follow, follow_made, follow_fp FROM arr_record "
                "WHERE source=? AND kind=? AND source_id=?",
                (app, kind, str(movie["id"])),
            ).fetchone()
        follow = old["follow"] if old else ""
        made, fingerprint = (old["follow_made"], old["follow_fp"]) if old else (0, "")
        if follows_it and (not old or old["digest"] != digest or not follow):
            follow, created = self._follow(
                app, journal, movie, tmdb, library, held, bool(old and old["follow"]),
                {**translation, **{k: v for k, v in plan.items() if k != "baseline"}},
                plan.get("baseline"),
            )  # fmt: skip
            if not (old and old["follow"] == follow):
                made = int(created)
            fingerprint = json.dumps(api.facts(follow), sort_keys=True)
        counts = journal["records"]
        with self.lock, self.db:
            if old is None:
                self.db.execute(
                    "INSERT INTO arr_record (source, kind, source_id, tmdb, title, library, "
                    "follow, evidence, digest, created_run, run, updated, follow_made, follow_fp) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (app, kind, str(movie["id"]), tmdb, movie["title"], library, follow,
                     json.dumps(evidence), digest, journal["run_id"], journal["run_id"],
                     self.clock(), made, fingerprint),
                )  # fmt: skip
                counts["created"] += 1
            elif old["digest"] == digest and old["follow"] == follow:
                self.db.execute(
                    "UPDATE arr_record SET run=? WHERE source=? AND kind=? AND source_id=?",
                    (journal["run_id"], app, kind, str(movie["id"])),
                )
                counts["unchanged"] += 1
            else:
                self.db.execute(
                    "UPDATE arr_record SET tmdb=?, title=?, library=?, follow=?, evidence=?, "
                    "digest=?, run=?, updated=?, follow_made=?, follow_fp=? "
                    "WHERE source=? AND kind=? AND source_id=?",
                    (tmdb, movie["title"], library, follow, json.dumps(evidence), digest,
                     journal["run_id"], self.clock(), made, fingerprint, app, kind,
                     str(movie["id"])),
                )  # fmt: skip
                counts["updated"] += 1

    def _music(self, app: str, snapshot: dict[str, Any], journal: dict[str, Any]) -> None:
        """Lidarr's artists and albums as records: a monitored artist is followed (the albums
        Lidarr already lists are not new), and so is each monitored album still without a
        file. Held albums are records only: nothing is left to take."""
        preview = snapshot["preview"]
        files: dict[Any, list[dict[str, Any]]] = {}
        for record in preview["records"]["imported"]:
            if record["kind"] == "trackfile":
                files.setdefault(record["parent_id"], []).append(record)
        albums: dict[Any, list[tuple[str, dict[str, Any]]]] = {}
        for b in BUCKETS:
            for r in preview["records"][b]:
                if r["kind"] == "album":
                    albums.setdefault(r["artist_id"], []).append((b, r))
        libraries = self._libraries("music")
        out, done = journal["outcomes"], set(journal["done"])
        artists = sorted(
            ((b, r) for b in BUCKETS for r in preview["records"][b] if r["kind"] == "artist"),
            key=lambda pair: pair[1]["id"],
        )
        for number, (bucket, artist) in enumerate(artists, 1):
            key = f"artist:{artist['id']}"
            if key in done:
                continue
            mine = sorted(albums.get(artist["id"], []), key=lambda pair: pair[1]["id"])
            held = bucket == "imported" and artist["reason"] == "verified_path"
            wanted = bucket == "skipped" and artist["reason"] == "no_file" and (
                artist["monitored"] or any(r["monitored"] for _, r in mine)
            )  # fmt: skip
            if bucket == "skipped" and artist["reason"] == "no_file" and not wanted:
                out[key] = ["skipped", "no_file_unmonitored"]
            elif not (held or wanted) or not artist.get("mbid"):
                out[key] = [bucket, artist["reason"]]
            else:
                library = self._library(snapshot, artist, libraries)
                known = sorted({r["mbid"] for _, r in mine if r["mbid"]})
                self._music_record(
                    app, snapshot, journal, "artist", artist, library, held,
                    files.get(artist["id"], []),
                    follow={"artist_mbid": artist["mbid"], "artist": artist["title"],
                            "baseline": known}
                    if artist["monitored"] and artist.get("new_items") != "none" else None,
                )  # fmt: skip
                out[key] = ["imported", "verified_path" if held else "wanted_artist"]
            for album_bucket, album in mine:
                akey = f"album:{album['id']}"
                if akey in done:
                    continue
                ours = key in out and out[key][0] == "imported"
                has_file = album_bucket == "imported" and album["reason"] == "verified_path"
                missing = album_bucket == "skipped" and album["reason"] == "no_file"
                if missing and not album["monitored"]:
                    out[akey] = ["skipped", "no_file_unmonitored"]
                elif not ours or not album["mbid"] or not (has_file or missing):
                    out[akey] = [album_bucket, album["reason"]]
                else:
                    library = self._library(snapshot, artist, libraries)
                    inherited = {
                        k: artist.get(k)
                        for k in ("source_root", "quality_profile_id", "metadata_profile_id")
                    }
                    tracks = [
                        f for f in files.get(artist["id"], []) if f["album_id"] == album["id"]
                    ]
                    wish = {
                        "group_mbid": album["mbid"], "artist_mbid": artist["mbid"],
                        "artist": artist["title"], "title": album["title"], "year": album["year"],
                    }  # fmt: skip
                    self._music_record(
                        app,
                        snapshot,
                        journal,
                        "album",
                        {**album, **inherited},
                        library,
                        has_file,
                        tracks,
                        follow=wish if album["monitored"] and missing else None,
                    )
                    out[akey] = ["imported", "verified_path" if has_file else "wanted_album"]
                journal["done"].append(akey)
            journal["done"].append(key)
            if number % FLUSH_EVERY == 0:
                self._save(journal)
        self._save(journal)

    def _music_record(
        self, app, snapshot, journal, kind, entry, library, held, files, follow
    ) -> None:
        """One record of an artist or an album, keyed by (Lidarr, its id), and its follow when
        it has one: made once, never duplicated, updated only while still as imported."""
        mbid = str(entry["mbid"])
        root = next(
            (r for r in snapshot["preview"]["roots"] if r["source"] == entry.get("source_root")),
            None,
        )
        evidence = {
            "root": entry.get("source_root"),
            "proof": root["proof"] if root and held else None,
            "files": [f["local_path"] for f in files],
            "ids": {"musicbrainz": mbid},
        }
        translation = self._translation(snapshot, entry)
        payload = {
            "profile": translation, "title": entry["title"], "mbid": mbid, "library": library,
            "evidence": evidence, "monitored": bool(entry.get("monitored")), "held": held,
            "follow": follow,
        }  # fmt: skip
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        api = self.follows.music
        with self.lock:
            old = self.db.execute(
                "SELECT digest, follow, follow_made, follow_fp FROM arr_record "
                "WHERE source=? AND kind=? AND source_id=?",
                (app, kind, str(entry["id"])),
            ).fetchone()
        identifier = old["follow"] if old else ""
        made, fingerprint = (old["follow_made"], old["follow_fp"]) if old else (0, "")
        if follow and (not old or old["digest"] != digest or not identifier):
            identifier, created = self._music_follow(
                app, journal, follow, library, bool(old and old["follow"]), translation
            )
            if not (old and old["follow"] == identifier):
                made = int(created)
            fingerprint = json.dumps(api.facts(identifier), sort_keys=True)
        counts = journal["records"]
        with self.lock, self.db:
            if old is None:
                self.db.execute(
                    "INSERT INTO arr_record (source, kind, source_id, tmdb, title, library, "
                    "follow, evidence, digest, created_run, run, updated, follow_made, follow_fp) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (app, kind, str(entry["id"]), mbid, entry["title"], library, identifier,
                     json.dumps(evidence), digest, journal["run_id"], journal["run_id"],
                     self.clock(), made, fingerprint),
                )  # fmt: skip
                counts["created"] += 1
            elif old["digest"] == digest and old["follow"] == identifier:
                self.db.execute(
                    "UPDATE arr_record SET run=? WHERE source=? AND kind=? AND source_id=?",
                    (journal["run_id"], app, kind, str(entry["id"])),
                )
                counts["unchanged"] += 1
            else:
                self.db.execute(
                    "UPDATE arr_record SET tmdb=?, title=?, library=?, follow=?, evidence=?, "
                    "digest=?, run=?, updated=?, follow_made=?, follow_fp=? "
                    "WHERE source=? AND kind=? AND source_id=?",
                    (mbid, entry["title"], library, identifier, json.dumps(evidence), digest,
                     journal["run_id"], self.clock(), made, fingerprint, app, kind,
                     str(entry["id"])),
                )  # fmt: skip
                counts["updated"] += 1

    def _music_follow(self, app, journal, body, library, ours, translation) -> tuple[str, bool]:
        """The follow of an artist or an album and whether this call made it."""
        api = self.follows.music
        key = {"artist": body.get("artist_mbid", "")} if "group_mbid" not in body else {
            "group": body["group_mbid"]
        }  # fmt: skip
        existing = api.by_mbid(**key)
        if existing is None:
            made = {**body, "library": library}
            if not self._taken(app):  # Lidarr still manages it: inactive until takeover
                made["held_by"] = f"{app}:{journal['run_id']}"
            return str(api.create({**made, **translation})["id"]), True
        if ours and (
            existing["library"] != library or any(existing[k] != v for k, v in translation.items())
        ):
            api.update(existing["id"], {"library": library, **translation})
        return str(existing["id"]), False

    @staticmethod
    def _translation(snapshot: dict[str, Any], movie: dict[str, Any]) -> dict[str, Any]:
        """What the title's quality profile gives its follow: the ReleaseScore profile, the rules
        and the upgrade target; nothing when the Source named no profile."""
        entry = next(
            (
                p
                for p in snapshot["preview"].get("profiles", [])
                if p["id"] == movie.get("quality_profile_id")
            ),
            None,
        )
        if entry is None:
            return {}
        if entry["release_score"]["profile"] is None:  # Lidarr: rules only, music has no score
            types = next(
                (
                    p["types"]
                    for p in snapshot["preview"].get("metadata_profiles", [])
                    if p["id"] == movie.get("metadata_profile_id")
                ),
                None,
            )
            return {"rules": entry["rules"], **({"types": types} if types else {})}
        return {
            "profile": entry["release_score"]["name"],
            "rules": entry["rules"],
            "upgrade": entry["upgrade_allowed"],
            "upgrade_to": entry["upgrade_to"],
        }

    def _follow(
        self, app, journal, movie, tmdb, library, held, ours, translation, baseline=None
    ) -> tuple[str, bool]:
        """The title's follow and whether this call made it: created once, never duplicated,
        its library kept (#247)."""
        if app == "whisparr":
            return self._adult_follow(app, journal, movie, library, held, ours)
        series = app == "sonarr"
        api = self.follows.series if series else self.follows
        existing = api.by_tmdb(tmdb)
        if existing is None:
            body: dict[str, Any] = {
                "tmdb": tmdb,
                "title": movie["title"],
                "year": str(movie.get("year") or ""),
                "library": library,
            }
            if series:
                body["tvdb"] = str(movie.get("tvdb_id") or "")
                if baseline is not None:
                    body["baseline"] = baseline
            if not self._taken(app):  # the Source still manages the title: inactive until takeover
                body["held_by"] = f"{app}:{journal['run_id']}"
            if held:  # the Library has not scanned this title yet: nothing is downloaded for it
                body["auto"] = False
            return str(api.create({**body, **translation})["id"]), True
        if ours and (
            existing["library"] != library or any(existing[k] != v for k, v in translation.items())
        ):
            api.update(existing["id"], {"library": library, **translation})
        elif library not in ("", "auto"):
            self.follows.remember_library("series" if series else "film", tmdb, library)
        return str(existing["id"]), False

    def _adult_follow(self, app, journal, title, library, held, ours) -> tuple[str, bool]:
        """The follow of an adult title by its StashDB or TPDB id, and whether this call made
        it. Import brings the title, so StashDB and TPDB are not asked."""
        api = self.follows.adult
        found = dict(title.get("ids") or {})
        existing = api.by_ref(stash=found.get("stash", ""), tpdb=found.get("tpdb", ""))
        if existing is None:
            body: dict[str, Any] = {
                **found, "title": title["title"], "studio": title.get("studio") or "",
                "year": str(title.get("year") or ""), "library": library,
            }  # fmt: skip
            if not self._taken(app):  # the Source still manages the title: inactive until takeover
                body["held_by"] = f"{app}:{journal['run_id']}"
            if held:  # the Library has not scanned this title yet: nothing is downloaded for it
                body["auto"] = False
            return str(api.create(body)["id"]), True
        if ours and existing["library"] != library:
            api.update(existing["id"], {"library": library})
        return str(existing["id"]), False

    # -- Adoption of the queue (#258) -------------------------------------------------------

    def _adopt(self, app: str, snapshot: dict[str, Any], journal: dict[str, Any]) -> None:
        """Downloads pending in the Source's queue: the title's follow counts the torrent as
        sent. No folder gets a role and Auto is not turned on: once the Source is taken over,
        `range_adopted` ranges these torrents, and only these, into their title's library."""
        series, music = app == "sonarr", app == "lidarr"
        kind = self._kind(app)
        albums = {
            r["id"]: r["mbid"]
            for b in BUCKETS
            for r in snapshot["preview"]["records"][b]
            if r["kind"] == "album"
        }
        episodes = {
            r["id"]: (r["season"], r["number"])
            for b in BUCKETS
            for r in snapshot["preview"]["records"][b]
            if r["kind"] == "episode"
        }
        adopted = []
        for entry, covers in self._downloads(snapshot, series, episodes):
            download, reason = entry["download_id"], entry["reason"]
            with self.lock:
                record = self.db.execute(
                    "SELECT follow FROM arr_record WHERE source=? AND kind=? AND source_id=?",
                    (app, kind, str(entry["movie_id"])),
                ).fetchone()
                if music:  # the album's own follow, else the artist's
                    own = self.db.execute(
                        "SELECT follow FROM arr_record WHERE source=? AND kind='album'"
                        " AND source_id=? AND follow<>''",
                        (app, str(entry.get("album_id"))),
                    ).fetchone()
                    record = own or record
                old = self.db.execute(
                    "SELECT marked FROM arr_adoption WHERE source=? AND download_id=?",
                    (app, download),
                ).fetchone()
            follow = record["follow"] if record else ""
            marked = bool(old and old["marked"])
            if follow and download and not marked:
                marked = (
                    self.follows.series.adopt(follow, download, entry["title"], covers)
                    if series
                    else self.follows.music.adopt(
                        follow, download, entry["title"], [albums.get(entry.get("album_id"), "")]
                    )
                    if music
                    else self.follows.adult.adopt(follow, download, entry["title"])
                    if app == "whisparr"
                    else self.follows.adopt(follow, download, entry["title"])
                )
            ranges = bool(follow and entry["client_id"])
            if entry["client_id"] and not follow:
                reason = "no_follow"
            if download and ranges:
                with self.lock, self.db:
                    self.db.execute(
                        "INSERT INTO arr_adoption (source, download_id, title, movie_id, follow, "
                        "marked, folder, client, created_run, run, updated, ranged) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?) "
                        "ON CONFLICT(source, download_id) DO UPDATE SET title=excluded.title, "
                        "follow=excluded.follow, marked=excluded.marked, folder=excluded.folder, "
                        "client=excluded.client, run=excluded.run, updated=excluded.updated",
                        (app, download, entry["title"], str(entry["movie_id"] or ""), follow,
                         int(marked), entry["folder"] or "", entry["client_id"],
                         journal["run_id"], journal["run_id"], self.clock(), 0),
                    )  # fmt: skip
            adopted.append(
                {
                    "title": entry["title"],
                    "film": entry["film"],
                    "release": entry["release"],
                    "progress": entry["progress"],
                    "download_id": download,
                    "follow": bool(follow),
                    "range": ranges,
                    "folder": entry["folder"],
                    "reason": reason,
                }
            )
        journal["adopted"] = adopted
        self._save(journal)

    @staticmethod
    def _downloads(snapshot, series, episodes) -> list[tuple[dict[str, Any], list[list[int]]]]:
        """The queue's entries, each with what a series follow counts it as covering. A Sonarr
        download that names several episodes is a pack: it covers each of its seasons whole; one
        that names a single episode covers that episode."""
        found: list[tuple[dict[str, Any], list[list[int]]]] = []
        seen: dict[str, int] = {}
        pending: dict[str, list[tuple[int | None, int | None]]] = {}
        for entry in snapshot["preview"].get("adoption", []):
            download = entry["download_id"]
            if series:
                got = episodes.get(entry.get("episode_id"), (entry.get("season"), None))
                pending.setdefault(download, []).append(got)
            if series and download and download in seen:
                continue  # one line per download, not one per episode of a pack
            if download:
                seen[download] = len(found)
            found.append((entry, []))
        if series:
            for entry, covers in found:
                rows = pending.get(entry["download_id"], [])
                seasons = sorted({s for s, _ in rows if isinstance(s, int)})
                if len(rows) == 1 and rows[0][0] is not None and rows[0][1]:
                    covers.append([rows[0][0], rows[0][1]])
                else:
                    covers.extend([n, 0] for n in seasons)
        return found

    def range_adopted(self, app: str) -> int:
        """After the Source's takeover, hand each adopted torrent that has completed to Ranger,
        once, into its title's library (#247). Before it the Source still owns the download."""
        if self.range_one is None or not self._taken(app):
            return 0
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM arr_adoption WHERE source=? AND ranged=0", (app,)
            ).fetchall()
        from torrentlinker.paths import PathMapper
        from torrentlinker.usenet_clients import job_of, torrent_view

        done = 0
        for row in rows:
            try:
                if str(row["client"]).startswith("usenet:"):  # SABnzbd or NZBGet (#290)
                    found = job_of(self.setup, row["client"], row["download_id"])
                    if found is None or found[0].state != "completed":
                        continue
                    torrent, _ = torrent_view(*found, local=True)
                    state = self.range_one(row["client"], torrent, None)
                    if state:
                        with self.lock, self.db:
                            self.db.execute(
                                "UPDATE arr_adoption SET ranged=? WHERE source=? AND download_id=?",
                                (self.clock(), app, row["download_id"]),
                            )
                        done += 1
                    continue
                scope = self.setup.for_client(row["client"])
                client = scope.client()
                torrent = client.torrent(row["download_id"], with_files=False)
                if torrent is None:
                    continue
                mapper = PathMapper(scope.settings.path_mappings)
                torrent = replace(torrent, save_path=Path(mapper.to_local(str(torrent.save_path))))
                state = self.range_one(row["client"], torrent, client.files)
            except Exception:  # noqa: BLE001 - the client does not answer: looked at again
                logger.warning("An adopted download could not be checked.", exc_info=True)
                continue
            if state:
                with self.lock, self.db:
                    self.db.execute(
                        "UPDATE arr_adoption SET ranged=? WHERE source=? AND download_id=?",
                        (self.clock(), app, row["download_id"]),
                    )
                done += 1
        return done

    # -- Rollback (#258) ---------------------------------------------------------------------

    def rollback(self, app: App, run_id: str) -> dict[str, Any]:
        """Undo one run. Before the takeover every record stamped with its id goes; after it,
        only the records unchanged since. The switches it ticked are unticked when unchanged
        since, in both cases; the others are kept and listed. Files stay where Tâches put
        them, and nothing is written to the Source: this never opens a connection to it."""
        if app == "readarr":
            raise ValueError(
                "A Readarr import has no run to undo: remove its follows and Library Folders."
            )
        if app in self.comics:
            raise ValueError(
                f"A {app.title()} import has no run to undo: remove its follows and folders."
            )
        if app == "whisparr":
            self.follows.adult._require()  # its follows are hidden while adult content is off
        if not self._running.acquire(blocking=False):
            raise ValueError("An import is running.")
        try:
            journal = next((j for j in self._journals(app) if j["run_id"] == run_id), None)
            if journal is None:
                raise ValueError("This import run does not exist.")
            if journal.get("rollback"):
                return journal["rollback"]  # done already: nothing happens twice
            taken = bool(journal.get("takeover") or self._taken(app))
            removed: list[dict[str, str]] = []
            kept: list[dict[str, str]] = []
            unticked: list[dict[str, Any]] = []
            kept_follows = self._rollback_records(app, run_id, taken, removed, kept)
            self._rollback_adoptions(app, run_id, removed)
            self._rollback_never_propose(app, run_id, removed)
            self._rollback_profiles(journal, taken, kept_follows, removed, kept)
            for change in journal.get("switch_changes", []):
                key = change["switch"]
                if self._switch_get(key) != change["after"]:
                    kept.append(
                        {"kind": "switch", "title": key, "id": key, "reason": "changed_since"}
                    )
                    continue
                self._switch_set(key, change["before"])
                unticked.append({"switch": key, "from": change["after"], "to": change["before"]})
            result = {
                "run_id": run_id,
                "source": app,
                "taken_over": taken,
                "removed": removed,
                "kept": kept,
                "unticked": unticked,
                "at": self.clock(),
            }
            journal["rollback"], journal["status"] = result, "rolled_back"
            self._save(journal)
            return result
        finally:
            self._running.release()

    def _rollback_records(self, app, run_id, taken, removed, kept) -> set[str]:
        """The films' and series' records and the follows this run made. Returns the profiles
        the kept follows use."""
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM arr_record WHERE source=? AND created_run=? ORDER BY source_id",
                (app, run_id),
            ).fetchall()
        kept_follows: set[str] = set()
        for row in rows:
            item = {"kind": row["kind"], "title": row["title"], "id": row["source_id"]}
            follow = row["follow"]
            series = row["kind"] == "series"
            music = row["kind"] in ("artist", "album")
            adult = app == "whisparr"
            api = (
                self.follows.adult
                if adult
                else self.follows.series
                if series
                else self.follows.music
                if music
                else self.follows
            )
            if follow and row["follow_made"]:
                try:
                    current = api.follow(follow)
                except ValueError:
                    current = None
                if current is None:
                    again = None
                    if taken and row["tmdb"]:
                        again = (
                            self.follows.adult.by_ref(**split(row["tmdb"]))
                            if adult
                            else self.follows.series.by_tmdb(row["tmdb"])
                            if series
                            else self.follows.music.by_mbid(
                                **{("group" if row["kind"] == "album" else "artist"): row["tmdb"]}
                            )
                            if music
                            else self.follows.follow_of(row["tmdb"])
                        )
                    if again is not None:  # deleted, then made again by the Owner
                        kept.append({**item, "reason": "changed_since", "fields": ["recreated"]})
                        kept_follows.add(again["profile"])
                        continue
                else:
                    changed = self._changed_facts(follow, row["follow_fp"], api)
                    if taken and changed is not None:
                        kept.append({**item, "reason": "changed_since", "fields": changed})
                        kept_follows.add(current["profile"])
                        continue
                    api.remove(follow)
                    if not music and not adult:
                        self.follows.remember_library(
                            "series" if series else "film", row["tmdb"], "auto"
                        )
            with self.lock, self.db:
                self.db.execute(
                    "DELETE FROM arr_record WHERE source=? AND kind=? AND source_id=?",
                    (app, row["kind"], row["source_id"]),
                )
            removed.append(item)
        return kept_follows

    def _changed_facts(self, follow: str, stored: str, api: Any = None) -> list[str] | None:
        """The names of the follow's facts that differ from the ones stored at import, [] when
        only an old hash was stored and it differs, None when nothing changed."""
        now = (api or self.follows).facts(follow)
        if stored.startswith("{"):
            before = json.loads(stored)
            names = [k for k in now if now[k] != before.get(k)]
            return names or None
        return [] if self.follows.fingerprint(follow) != stored else None

    def _rollback_adoptions(self, app, run_id, removed) -> None:
        """Adopted downloads stop being watched; the follow's "sent" mark is undone. A torrent
        already ranged stays where Tâches put it."""
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM arr_adoption WHERE source=? AND created_run=? ORDER BY download_id",
                (app, run_id),
            ).fetchall()
        for row in rows:
            if row["marked"] and row["follow"]:
                if app == "whisparr":
                    self.follows.adult.unadopt(row["follow"], row["download_id"])
                else:
                    self.follows.unadopt(row["follow"], row["download_id"])
            with self.lock, self.db:
                self.db.execute(
                    "DELETE FROM arr_adoption WHERE source=? AND download_id=?",
                    (app, row["download_id"]),
                )
            removed.append({"kind": "adoption", "title": row["title"], "id": row["download_id"]})

    def _rollback_never_propose(self, app, run_id, removed) -> None:
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM arr_never_propose WHERE source=? AND created_run=? ORDER BY tmdb",
                (app, run_id),
            ).fetchall()
        for row in rows:
            with self.lock, self.db:
                self.db.execute(
                    "DELETE FROM arr_never_propose WHERE source=? AND tmdb=?", (app, row["tmdb"])
                )
            removed.append({"kind": "never_propose", "title": row["title"], "id": row["tmdb"]})

    def _rollback_profiles(self, journal, taken, kept_follows, removed, kept) -> None:
        """The ReleaseScore profiles this run made, unless changed since or still used."""
        from torrentlinker.release_score.preferences import Preferences

        made = journal.get("profiles_made", {})
        if not made:
            return
        with self.setup.lock:
            score = dict(self.setup.settings.release_score)
            profiles = {
                n: p.model_dump() for n, p in Preferences.model_validate(score).profiles.items()
            }
            for name, dump in sorted(made.items()):
                if name not in profiles:
                    continue
                item = {"kind": "profile", "title": name, "id": name}
                if name in kept_follows:
                    kept.append({**item, "reason": "used_by_kept_follow"})
                elif taken and profiles[name] != dump:
                    kept.append({**item, "reason": "changed_since"})
                else:
                    del profiles[name]
                    removed.append(item)
            self.setup.settings.release_score = {**score, "profiles": profiles}
            self.setup.save()

    # -- Exclusions --------------------------------------------------------------------------

    def _exclusions(self, app: str, snapshot: dict[str, Any], journal: dict[str, Any]) -> None:
        run = journal["run_id"]
        found = snapshot["exclusions"]
        ids: dict[Any, Any] = {r["id"]: r.get("tmdbId") for r in found}
        if app == "lidarr":  # Lidarr names an artist by its MusicBrainz id
            ids = {r["id"]: str(r.get("foreignId") or "").lower() for r in found}
        if app == "whisparr":  # Whisparr names a title by its StashDB or TPDB id
            ids = {r["id"]: identity(r) for r in found}
        if (
            app == "sonarr"
        ):  # Sonarr names a series by TVDB: TMDb translates it, or it is conflicted
            try:
                ids = series_identities(
                    self.setup, [{"id": r["id"], "tvdbId": r.get("tvdbId")} for r in found]
                )
            except ValueError:
                ids = {r["id"]: None for r in found}
        for row in found:
            tmdb = ids.get(row["id"])
            key = f"exclusion:{row['id']}"
            if not tmdb:
                journal["outcomes"][key] = [
                    "conflicted",
                    {
                        "sonarr": "untranslated_tvdb_id",
                        "lidarr": "missing_musicbrainz_id",
                        "whisparr": "missing_stash_or_tpdb_id",
                    }.get(app, "missing_tmdb_id"),
                ]  # fmt: skip
                continue
            name = str(row.get("movieTitle") or row.get("title") or row.get("artistName") or "")
            with self.lock, self.db:
                self.db.execute(
                    "INSERT INTO arr_never_propose VALUES (?,?,?,?,?,?) ON CONFLICT(source, tmdb) "
                    "DO UPDATE SET title=excluded.title, year=excluded.year, run=excluded.run",
                    (app, str(tmdb), name, str(row.get("movieYear") or ""), run, run),
                )  # fmt: skip
            journal["outcomes"][key] = ["imported", "never_propose"]
        self._save(journal)

    def never_proposed(
        self, tmdb: str, *, series: bool = False, music: bool = False, adult: bool = False
    ) -> bool:
        with self.lock:
            return (
                self.db.execute(
                    "SELECT 1 FROM arr_never_propose WHERE tmdb=? AND source=?",
                    (
                        str(tmdb),
                        "whisparr"
                        if adult
                        else "lidarr"
                        if music
                        else "sonarr"
                        if series
                        else "radarr",
                    ),
                ).fetchone()
                is not None
            )

    # -- Takeover ----------------------------------------------------------------------------

    def _disable_clients(self, source: ArrSource, journal: dict[str, Any]) -> None:
        for row in rows(source, "downloadclient"):
            if row.get("enable") is False or row["id"] in journal["disabled"]:
                continue
            source.disable_download_client(row)
            journal["disabled"].append(row["id"])
            self._save(journal)

    def _take_over(self, app: str, url: str, journal: dict[str, Any], how: str) -> None:
        at = self.clock()
        with self.lock:
            try:
                taken = json.loads(self.taken_path.read_text())
            except (OSError, ValueError):
                taken = {}
            taken[app] = {"url": url, "at": at, "how": how, "run": journal["run_id"]}
            atomic_private(self.taken_path, json.dumps(taken).encode())
        self.follows.release_holds(app)
        journal["takeover"] = {"at": at, "how": how, "run_id": journal["run_id"]}
        journal["status"] = "taken_over"
        self._save(journal)

    def watch(self) -> None:
        """Called from a background loop: a Source waiting for its takeover is probed every
        PROBE_EVERY seconds, and taken over once it has not answered STOPPED_AFTER times."""
        for comics in self.comics.values():
            comics.watch()
        now = self.clock()
        if now - self._probed.get("range", -RANGE_EVERY) >= RANGE_EVERY:
            self._probed["range"] = now
            for app in APPS:
                self.range_adopted(app)
        for app in APPS:
            waiting = [j for j in self._journals(app) if j["status"] == "waiting"]
            if not waiting or now - self._probed.get(app, -PROBE_EVERY) < PROBE_EVERY:
                continue
            self._probed[app] = now
            journal = waiting[-1]
            try:
                source = self.make_source(app)
            except ValueError:
                continue
            journal["last_probe"] = now
            journal["probe_failures"] = (
                0 if source.reachable() else journal.get("probe_failures", 0) + 1
            )
            if journal["probe_failures"] >= STOPPED_AFTER:
                url = self.connections.state().get(app, {}).get("url", source.base)
                self._take_over(app, url, journal, "stopped")
            else:
                self._save(journal)

    @staticmethod
    def _stop_hint(app: str, snapshot: dict[str, Any]) -> str:
        """How the Owner stops the Source: a Docker container is named by the host of the
        address it was connected with, when that is a bare service name."""
        host = urlsplit(snapshot["status"]["url"]).hostname or ""
        if snapshot["system"].get("isDocker") is True and re.fullmatch(r"[A-Za-z][\w-]*", host):
            if host.lower() != "localhost":
                return f"docker stop {host}"
        return f"Arrêtez {app.title()} depuis son service ou son application."

    def download_clients(self, app: App) -> list[dict[str, Any]]:
        """What the confirmation would disable: read live, nothing written."""
        return [
            {
                "id": row["id"],
                "name": row.get("name") or "",
                "implementation": row.get("implementation") or "",
                "enabled": row.get("enable") is not False,
            }
            for row in rows(self.make_source(app), "downloadclient")
        ]

    # -- The last screen ---------------------------------------------------------------------

    @staticmethod
    def _deletable(app: str, snapshot: dict[str, Any]) -> list[dict[str, str]]:
        system, name = snapshot["system"], app.title()
        instance = str(system.get("instanceName") or name)
        found = []
        if system.get("isDocker") is True:
            found.append(
                {"kind": "container", "label": f"The {instance} Docker container", "detail": ""}
            )
        else:
            found.append({"kind": "app", "label": f"the {name} app", "detail": ""})
        if system.get("appData"):
            found.append(
                {
                    "kind": "volume" if system.get("isDocker") is True else "folder",
                    "label": f"{name}'s configuration"
                    + (" volume" if system.get("isDocker") is True else " folder"),
                    "detail": str(system["appData"]),
                }
            )
        found.append(
            {
                "kind": "prowlarr_app",
                "label": f"{name} in Prowlarr's Apps",
                "detail": "Prowlarr, Settings, Apps: delete the entry for "
                f"{snapshot['status']['url']}.",
            }
        )
        return found
