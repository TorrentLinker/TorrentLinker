"""Owner follows of series (#253, #254, #255; ADR-0034): a standing wish for a TMDb series.

A follow holds the seasons the Owner follows, a "follow new seasons" flag (Sonarr's
monitorNewItems: the seasons above the highest one known when the follow was made) and a
"specials" flag (season 0, only when chosen). It finds complete season packs and Intégrales in
the Tracker Series index and in the releases RSS reads, identified by TMDb (or TVDB) only: a
name alone never makes a release this series. A season the Library already holds, or that the
follow already sent, is not taken again.

"Episodes as they air" (a switch, off): single episodes of a followed season are taken as they
appear, and the follow remembers which episodes the Library holds or it sent. A season that
already has an episode, held or sent, is never taken as a pack later: a pack of it comes only as
an upgrade.

"Upgrade automatically": a followed season whose files score below the cutoff is replaced by a
better pack, sent through the follows' grant (daily limits and disk reserve); the replaced
releases follow Fin du partage, as a film's do. Files at the cutoff are kept.

Season packs download automatically when the follow says so and the pack fits the profile
threshold; otherwise they wait for the Owner's Valider, like a film's release.
"""

from __future__ import annotations

import json
import re
import threading
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from torrentlinker import tracker_series_view as view
from torrentlinker.media_tracker import UPGRADE_MARGIN, plain
from torrentlinker.tracker_series import parse_series_release

SERIES_CATEGORY = 5000
SEARCH_EVERY = 6 * 3600  # an upgrade is looked for this often at most
NZB_EVERY = 900  # the Usenet Indexers are asked about a series this often at most (#290)
POSTER = re.compile(r"/[A-Za-z0-9_-]{8,60}\.(jpg|png|webp)")
MAX_SEASON = 200
FIELDS = (
    "client", "library", "delay", "profile", "auto", "retry", "upgrade", "cutoff", "keep_library",
    "rules", "upgrade_to", "episodes", "seasons", "new_seasons", "specials",
)  # fmt: skip


class OwnerSeries:
    def __init__(self, follows) -> None:
        self.f = follows
        self.db, self.lock = follows.db, follows.lock
        self._busy = threading.RLock()
        # Starts the replacement of a released torrent by a better one: set by the app, which
        # owns Replace (library_replace.Replacements).
        self.replacements: Any = None
        # Members' follows (#280): `gate(row, release)` says whether an automatic send may go
        # (False: it waits for the Approver), `on_sent(follow id, release, auto=, upgrade=)` is
        # told of each send so the Members following the series are charged.
        self.gate: Callable[[dict[str, Any], dict[str, Any]], bool] | None = None
        self.on_sent: Callable[..., None] | None = None
        self._nzb: dict[tuple[str, str], tuple[float, list[dict[str, Any]]]] = {}
        self._season_facts_read: dict[str, float] = {}
        with self.lock, self.db:
            self.db.executescript(
                """
                CREATE TABLE IF NOT EXISTS owner_series (
                    id TEXT PRIMARY KEY, tmdb TEXT NOT NULL UNIQUE, tvdb TEXT DEFAULT '',
                    client TEXT NOT NULL, title TEXT NOT NULL, original_title TEXT DEFAULT '',
                    year TEXT DEFAULT '', status TEXT DEFAULT '', poster TEXT DEFAULT '',
                    library TEXT DEFAULT 'auto', delay INTEGER DEFAULT 0, profile TEXT DEFAULT '',
                    auto INTEGER DEFAULT 0, retry INTEGER DEFAULT 0, upgrade INTEGER DEFAULT 0,
                    cutoff INTEGER DEFAULT 90, upgrade_to TEXT DEFAULT '', rules TEXT DEFAULT '',
                    keep_library INTEGER DEFAULT 0, episodes INTEGER DEFAULT 0,
                    seasons TEXT DEFAULT '[]', new_seasons INTEGER DEFAULT 1,
                    specials INTEGER DEFAULT 0, baseline INTEGER DEFAULT 0, created REAL,
                    held_by TEXT DEFAULT '', note TEXT DEFAULT '', detail TEXT DEFAULT '',
                    upgrade_checked REAL DEFAULT 0, runtime INTEGER DEFAULT 0);
                CREATE TABLE IF NOT EXISTS owner_series_target (
                    follow TEXT, target TEXT, first REAL, release TEXT,
                    PRIMARY KEY(follow, target));
                CREATE TABLE IF NOT EXISTS owner_series_sent (
                    follow TEXT, hash TEXT, kind TEXT, covers TEXT, name TEXT, size INTEGER,
                    score REAL, at REAL, auto INTEGER, upgrade INTEGER DEFAULT 0,
                    adopted INTEGER DEFAULT 0, PRIMARY KEY(follow, hash));
                CREATE TABLE IF NOT EXISTS owner_series_watch (
                    follow TEXT, hash TEXT, watch TEXT, PRIMARY KEY(follow, hash));
                """
            )
            have = {r[1] for r in self.db.execute("PRAGMA table_info(owner_series_sent)")}
            if "adopted" not in have:
                self.db.execute(
                    "ALTER TABLE owner_series_sent ADD COLUMN adopted INTEGER DEFAULT 0"
                )

    # -- Reading -----------------------------------------------------------------------------

    @staticmethod
    def _decode(row) -> dict[str, Any]:
        found = dict(row)
        for key in ("auto", "retry", "upgrade", "keep_library", "episodes", "new_seasons"):
            found[key] = bool(found[key])
        found["specials"] = bool(found["specials"])
        found["seasons"] = json.loads(found["seasons"] or "[]")
        found["rules"] = json.loads(found["rules"]) if found.get("rules") else {}
        return found

    def _row(self, identifier: str) -> dict[str, Any]:
        with self.lock:
            row = self.db.execute("SELECT * FROM owner_series WHERE id=?", (identifier,)).fetchone()
        if row is None:
            raise ValueError("This follow does not exist.")
        return self._decode(row)

    def _rows(self) -> list[dict[str, Any]]:
        with self.lock:
            rows = self.db.execute("SELECT * FROM owner_series ORDER BY created DESC").fetchall()
        return [self._decode(r) for r in rows]

    def by_tmdb(self, tmdb: str) -> dict[str, Any] | None:
        with self.lock:
            row = self.db.execute(
                "SELECT * FROM owner_series WHERE tmdb=?", (str(tmdb),)
            ).fetchone()
        return self._public(self._decode(row)) if row else None

    def listing(self) -> dict[str, Any]:
        return {
            "follows": [self._public(r) for r in self._rows()],
            "settings": self.f.settings(),
            "options": self.f.options(),
        }

    def follow(self, identifier: str) -> dict[str, Any]:
        return self._public(self._row(identifier))

    @staticmethod
    def followed(row: dict[str, Any], season: int) -> bool:
        """Whether the follow wants this season: chosen, new since the follow was made, or
        the specials when chosen."""
        if season == 0:
            return bool(row["specials"])
        if season in row["seasons"]:
            return True
        return bool(row["new_seasons"]) and season > row["baseline"]

    def _public(self, row: dict[str, Any]) -> dict[str, Any]:
        library = self._library(row)
        sent = self._sent(row["id"])
        targets = self._targets(row["id"])
        now = self.f.clock()
        seen = {n for s in sent for n, _ in s["covers"]} | set(library) | set(row["seasons"])
        seen |= {t["season"] for t in targets}
        states = []
        for n in sorted(seen):
            covered = [s for s in sent if [n, 0] in s["covers"]]
            part = [s for s in sent if any(c[0] == n and c[1] for c in s["covers"])]
            there = [t for t in targets if n in t["covers_seasons"]]
            state = (
                "library" if library.get(n)
                else "sent" if covered or part
                else "found" if any(t["ready_at"] <= now for t in there)
                else "waiting" if there else "none"
            )  # fmt: skip
            states.append(
                {
                    "season": n, "followed": self.followed(row, n), "state": state,
                    "held_episodes": sorted(e for e in library.get(n, set()) if e),
                    "sent_episodes": sorted({c[1] for s in part for c in s["covers"] if c[0] == n}),
                }
            )  # fmt: skip
        return {
            "id": row["id"], "tmdb": row["tmdb"], "tvdb": row["tvdb"], "client_id": row["client"],
            "title": row["title"], "original_title": row["original_title"], "year": row["year"],
            "status": row["status"],
            "poster": f"api/follows/poster?path={row['poster']}" if row["poster"] else "",
            "library": row["library"], "delay": row["delay"], "profile": row["profile"],
            "auto": row["auto"], "retry": row["retry"], "upgrade": row["upgrade"],
            "cutoff": row["cutoff"], "upgrade_to": row["upgrade_to"], "rules": row["rules"],
            "keep_library": row["keep_library"], "episodes": row["episodes"],
            "seasons": row["seasons"], "new_seasons": row["new_seasons"],
            "specials": row["specials"], "baseline": row["baseline"],
            "held_until_takeover": bool(row["held_by"]),
            "held_source": row["held_by"].partition(":")[0],
            "season_states": states,
            "targets": [
                {k: v for k, v in t.items() if k != "covers_seasons"}
                | {"state": "found" if t["ready_at"] <= now else "waiting"}
                for t in targets
            ],
            "sent": [{k: v for k, v in s.items() if k != "follow"} for s in sent],
            "note": row["note"], "detail": row["detail"],
        }  # fmt: skip

    def _targets(self, identifier: str) -> list[dict[str, Any]]:
        with self.lock:
            rows = self.db.execute(
                "SELECT t.*, s.delay FROM owner_series_target AS t "
                "JOIN owner_series AS s ON s.id=t.follow WHERE t.follow=? ORDER BY t.target",
                (identifier,),
            ).fetchall()
        out = []
        for r in rows:
            release = json.loads(r["release"])
            out.append(
                {
                    "target": r["target"], "kind": release["kind"], "season": release["season"],
                    "episode": release["episode"], "release": release,
                    "covers_seasons": sorted({c[0] for c in release["covers"]}),
                    "ready_at": r["first"] + r["delay"] * 60,
                }
            )  # fmt: skip
        return out

    def _sent(self, identifier: str) -> list[dict[str, Any]]:
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM owner_series_sent WHERE follow=? ORDER BY at", (identifier,)
            ).fetchall()
        return [
            {**dict(r), "covers": json.loads(r["covers"]), "auto": bool(r["auto"]),
             "upgrade": bool(r["upgrade"]), "adopted": bool(r["adopted"])}
            for r in rows
        ]  # fmt: skip

    # -- The library -------------------------------------------------------------------------

    def _files(self, row: dict[str, Any]) -> dict[int, list[dict[str, Any]]]:
        """The Library's video files of this series by season, with their episode numbers."""
        media = self.f.service.media
        titles = {plain(t) for t in (row["title"], row["original_title"]) if t}
        try:
            with media.lock:
                rows = media.db.execute(
                    "SELECT id, path, folder, size, body FROM media_items WHERE client=?"
                    " AND json_extract(body,'$.series') <> ''"
                    " AND json_extract(body,'$.kind')='video'",
                    (row["client"],),
                ).fetchall()
        except Exception:  # noqa: BLE001 - no Media database yet: nothing is held
            return {}
        found: dict[int, list[dict[str, Any]]] = {}
        for r in rows:
            body = json.loads(r["body"])
            tmdb = str(body.get("tmdb_id") or "")
            if tmdb:
                if tmdb != row["tmdb"]:
                    continue
            elif plain(body.get("series") or "") not in titles:
                continue
            season = body.get("season")
            numbers = body.get("episode_numbers") or [body.get("episode")]
            found.setdefault(int(season) if str(season).isdigit() else 1, []).append(
                {
                    "id": r["id"], "path": r["path"], "folder": r["folder"], "size": r["size"],
                    "name": r["path"].replace("\\", "/").rsplit("/", 1)[-1],
                    "episodes": [int(n) for n in numbers if str(n).isdigit()],
                }
            )  # fmt: skip
        return found

    def _library(self, row: dict[str, Any]) -> dict[int, set[int]]:
        """The episodes the Library holds by season; 0 stands for a file whose episode is
        unknown, which makes the whole season held."""
        return {
            n: {e for f in files for e in (f["episodes"] or [0])}
            for n, files in self._files(row).items()
        }

    # -- Creating and changing ---------------------------------------------------------------

    def _facts(self, tmdb: str) -> dict[str, Any]:
        self._season_facts_read[tmdb] = self.f.clock()
        client = self.f._tmdb()
        if client is None:
            return {}
        try:
            info = client.details(tmdb, "tv")
        except Exception:  # noqa: BLE001 - the follow stands without TMDb's facts
            return {}
        if info is None:
            return {}
        raw = info.raw
        external = raw.get("external_ids") or {}
        seasons = {
            int(s["season_number"]): s
            for s in raw.get("seasons") or []
            if isinstance(s, dict) and str(s.get("season_number", "")).isdigit()
        }
        # The follow reads these facts even when this show has no Tracker Series entry.
        # Missing counts in a partial TMDb answer must preserve any previously known counts.
        counts = [
            (tmdb, n, str(s.get("name") or ""), s["episode_count"])
            for n, s in seasons.items()
            if type(s.get("episode_count")) is int and s["episode_count"] > 0
        ]
        if counts:
            media = self.f.service.media
            with media.lock, media.db:
                media.db.executemany(
                    "INSERT INTO series_season (tmdb,season,name,episodes) VALUES (?,?,?,?)"
                    " ON CONFLICT(tmdb,season) DO UPDATE SET episodes=excluded.episodes,"
                    " name=coalesce(nullif(excluded.name,''),series_season.name)",
                    counts,
                )
        return {
            "title": info.title, "original_title": info.original_title, "year": info.year,
            "status": str(raw.get("status") or ""), "poster": str(raw.get("poster_path") or ""),
            "tvdb": str(external.get("tvdb_id") or ""), "runtime": self._runtime(raw),
            "seasons": set(seasons),
        }  # fmt: skip

    @staticmethod
    def _runtime(raw: dict[str, Any]) -> int:
        """An episode's minutes, as TMDb gives them: the score of a release needs them."""
        listed = [r for r in raw.get("episode_run_time") or [] if isinstance(r, int) and r > 0]
        last = (raw.get("last_episode_to_air") or {}).get("runtime")
        return int(listed[0] if listed else last if isinstance(last, int) and last > 0 else 0)

    def _known_seasons(self, tmdb: str, facts: dict[str, Any]) -> set[int]:
        known = set(facts.get("seasons") or ())
        media = self.f.service.media
        try:
            known |= set(view._seasons(media, tmdb))
            entry = self._entry(tmdb)
            if entry is not None:
                known |= {n for r in entry["releases"] for n in r["seasons"]}
        except Exception:  # noqa: BLE001 - what the Catalogue knows is a bonus
            pass
        return {n for n in known if n > 0}

    def _checked(self, body: dict[str, Any], base: dict[str, Any]) -> dict[str, Any]:
        out = self.f._checked(body, base)
        if "episodes" in body:
            out["episodes"] = int(bool(body["episodes"]))
        if "new_seasons" in body:
            out["new_seasons"] = int(bool(body["new_seasons"]))
        if "specials" in body:
            out["specials"] = int(bool(body["specials"]))
        if "seasons" in body:
            seasons = body["seasons"]
            if not isinstance(seasons, list) or any(
                isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= MAX_SEASON
                for n in seasons
            ):
                raise ValueError("Seasons are numbers from 1; the specials have their own switch.")
            out["seasons"] = json.dumps(sorted(set(seasons)))
        return out

    def create(self, body: dict[str, Any]) -> dict[str, Any]:
        tmdb, tvdb = str(body.get("tmdb") or ""), str(body.get("tvdb") or "")
        if (
            tmdb
            and not re.fullmatch(r"\d{1,9}", tmdb)
            or tvdb
            and not re.fullmatch(r"\d{1,9}", tvdb)
        ):
            raise ValueError("Give a TMDb series number, or a TVDB one.")
        if not tmdb:
            tmdb = self._from_tvdb(tvdb)
        existing = self.by_tmdb(tmdb)
        if existing is not None:  # a series is followed once
            return existing
        client = str(body.get("client_id") or self.f.service.setup.settings.default_client_id)
        self.f.service.setup.settings.profile(client)
        facts = self._facts(tmdb)
        title = facts.get("title") or str(body.get("title") or "").strip()
        if not title:
            raise ValueError("TMDb does not know this series: give its title.")
        fields = self._checked(body, {})
        settings = self.f.settings()
        known = self._known_seasons(tmdb, facts)
        poster = facts.get("poster") or str(body.get("poster") or "")
        row = {
            "id": uuid.uuid4().hex[:12], "tmdb": tmdb, "tvdb": tvdb or facts.get("tvdb", ""),
            "client": client, "title": title[:300],
            "original_title": facts.get("original_title", ""),
            "year": facts.get("year") or str(body.get("year") or "")[:4],
            "status": facts.get("status", ""), "runtime": facts.get("runtime", 0),
            "poster": poster if POSTER.fullmatch(poster) else "",
            "library": "auto", "delay": 0, "profile": "", "auto": int(settings["auto"]),
            "retry": int(settings["retry"]), "upgrade": int(settings["upgrade"]),
            "cutoff": settings["upgrade_cutoff"], "keep_library": int(settings["keep_library"]),
            "episodes": int(settings["episodes"]), "seasons": json.dumps(sorted(known)),
            "new_seasons": 1, "specials": 0, "baseline": max(known, default=0),
            "created": self.f.clock(), "held_by": str(body.get("held_by") or ""), **fields,
        }  # fmt: skip
        if isinstance(body.get("baseline"), int) and not isinstance(body["baseline"], bool):
            # Seasons the importing Source already knew are not "new" (Sonarr's monitorNewItems).
            row["baseline"] = max(row["baseline"], body["baseline"])
        with self.lock, self.db:
            self.db.execute(
                f"INSERT INTO owner_series ({','.join(row)}) VALUES ({','.join('?' * len(row))})",
                list(row.values()),
            )
        self.f.remember_library("series", tmdb, row["library"])
        self.refresh(row["id"])
        return self.follow(row["id"])

    def _from_tvdb(self, tvdb: str) -> str:
        """A series TMDb cannot identify from its TVDB number is never followed by title."""
        client = self.f._tmdb()
        found = None
        if tvdb and client is not None:
            try:
                found = client.series_from_tvdb(int(tvdb))
            except Exception:  # noqa: BLE001 - TMDb unavailable
                found = None
        if not found:
            raise ValueError("TMDb does not identify this series from its TVDB number.")
        return str(found)

    def update(self, identifier: str, body: dict[str, Any]) -> dict[str, Any]:
        row = self._row(identifier)
        fields = self._checked(body, row)
        if fields:
            with self.lock, self.db:
                self.db.execute(
                    f"UPDATE owner_series SET {','.join(f'{k}=?' for k in fields)} WHERE id=?",
                    [*fields.values(), identifier],
                )
            if "library" in fields:
                self.f.remember_library("series", row["tmdb"], fields["library"])
            self.refresh(identifier)
        return self.follow(identifier)

    def remove(self, identifier: str) -> None:
        self._row(identifier)
        with self.lock, self.db:
            for table in (
                "owner_series",
                "owner_series_target",
                "owner_series_sent",
                "owner_series_watch",
            ):
                column = "id" if table == "owner_series" else "follow"
                self.db.execute(f"DELETE FROM {table} WHERE {column}=?", (identifier,))
            self.db.execute("DELETE FROM follow_rejected WHERE follow=?", (identifier,))

    def facts(self, identifier: str) -> dict[str, Any]:
        """The Owner-set fields of a follow, to tell later which one changed (#259)."""
        row = self._row(identifier)
        return {k: row[k] for k in FIELDS}

    def adopt(self, identifier: str, infohash: str, name: str, covers: list[list[int]]) -> bool:
        """A download another app started for this series (#259): the follow counts the seasons
        or episodes it holds as sent, so it does not take them again, and its completion keeps
        the series' library. Nothing is adopted when the follow already sent this torrent."""
        self._row(identifier)
        key = infohash.lower()
        if any(s["hash"] == key for s in self._sent(identifier)) or not covers:
            return False
        kind = "episode" if len(covers) == 1 and covers[0][1] else "season"
        with self.lock, self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO owner_series_sent (follow, hash, kind, covers, name, size,"
                " score, at, auto, upgrade, adopted) VALUES (?,?,?,?,?,0,NULL,?,0,0,1)",
                (identifier, key, kind, json.dumps(covers), name, self.f.clock()),
            )
        return True

    def unadopt(self, identifier: str, infohash: str) -> None:
        """Undo `adopt`; a release the follow sent itself stays."""
        with self.lock, self.db:
            gone = self.db.execute(
                "DELETE FROM owner_series_sent WHERE follow=? AND hash=? AND adopted=1",
                (identifier, infohash.lower()),
            ).rowcount
            if gone:
                self.db.execute(
                    "DELETE FROM owner_series_watch WHERE follow=? AND hash=?",
                    (identifier, infohash.lower()),
                )

    def release_holds(self, source: str) -> int:
        """Takeover of a Source: its imported series follows start on the next tick."""
        with self.lock, self.db:
            return self.db.execute(
                "UPDATE owner_series SET held_by='' WHERE held_by LIKE ?", (f"{source}:%",)
            ).rowcount

    def _write(self, identifier: str, fields: dict[str, Any]) -> None:
        with self.lock, self.db:
            self.db.execute(
                f"UPDATE owner_series SET {','.join(f'{k}=?' for k in fields)} WHERE id=?",
                [*fields.values(), identifier],
            )

    def _note(self, identifier: str, note: str, detail: str) -> None:
        self._write(identifier, {"note": note, "detail": detail})

    # -- Finding -----------------------------------------------------------------------------

    def _entry(self, tmdb: str) -> dict[str, Any] | None:
        index = self.f.service.media.series_index(fresh=True)
        return next((e for e in index if e["tmdb"] == tmdb), None)

    def _releases(self, row: dict[str, Any], announcing: str = "") -> list[dict[str, Any]]:
        """The series' releases the Tracker Series index and RSS know, each a season pack, an
        Intégrale or an episode, identified by the series' TMDb or TVDB id."""
        found: dict[str, dict[str, Any]] = {}
        entry = self._entry(row["tmdb"])
        for r in (entry or {}).get("releases", []):
            if r["pack"] and r["seeders"] > 0:
                found[str(r["infohash"]).lower()] = {
                    **r, "infohash": str(r["infohash"]).lower(), "source": "catalogue",
                    "tracker": r.get("tracker") or "c411",
                }  # fmt: skip
        for raw in self.f._feed_releases():
            facts = raw.get("metadata") or {}
            by_id = str(facts.get("tmdbid") or "") == row["tmdb"] or (
                bool(row["tvdb"]) and str(facts.get("tvdbid") or "") == row["tvdb"]
            )
            infohash = str(raw.get("infohash") or "").lower()
            if (
                not by_id or facts.get("kind") == "movie" or infohash in found
                or not re.fullmatch(r"[a-f0-9]{40}", infohash) or not raw.get("download_url")
            ):  # fmt: skip
                continue
            parsed = parse_series_release(raw.get("title", ""))
            if not parsed.pack:
                continue
            categories = list(raw.get("categories") or [])
            found[infohash] = {
                "infohash": infohash, "name": raw["title"], "size": raw.get("size") or 0,
                "seeders": raw.get("seeders") or 0, "pack": parsed.pack,
                "seasons": parsed.seasons, "season": parsed.season, "episode": parsed.episode,
                "category": categories[0] if categories else SERIES_CATEGORY,
                "tracker": facts.get("tracker") or "c411", "download_url": raw["download_url"],
                "source": "rss",
            }  # fmt: skip
        for usenet in self._usenet_releases(row, announcing):
            found.setdefault(usenet["infohash"], usenet)
        return list(found.values())

    def _usenet_releases(self, row: dict[str, Any], announcing: str) -> list[dict[str, Any]]:
        """The season packs and episodes the Newznab Indexers list for this series (#290), found
        by its TMDb or TVDB id only, as the film follows do. Each is named by its Indexer and
        address (an NZB has no hash) and has no seeders. Asked once per NZB_EVERY, and only
        while a Usenet client is connected to take them."""
        from torrentlinker.usenet_clients import UsenetClients, release_key

        setup = self.f.service.setup
        if not UsenetClients(setup).enabled():
            return []
        now = self.f.clock()
        found: list[dict[str, Any]] = []
        enabled = {c["id"] for c in setup.indexer_choices()}
        for entry in setup.settings.indexers:
            if entry.protocol != "usenet" or entry.id not in enabled:
                continue
            cache_key = row["tmdb"], entry.id
            kept = self._nzb.get(cache_key)
            if announcing and entry.id != announcing:
                if kept:
                    found.extend(kept[1])
                continue
            if not announcing and kept and now - kept[0] < NZB_EVERY:
                found.extend(kept[1])
                continue
            releases = []
            for candidate, source in self._usenet_search(row, entry.id):
                facts = candidate.metadata or {}
                if (
                    not (
                        str(facts.get("tmdbid") or "") == row["tmdb"]
                        or (bool(row["tvdb"]) and str(facts.get("tvdbid") or "") == row["tvdb"])
                    )
                    or not candidate.download_url
                ):
                    continue
                parsed = parse_series_release(candidate.title)
                if not parsed.pack:
                    continue
                categories = list(candidate.categories or ())
                key = release_key(entry.id, candidate.details_url or candidate.download_url, source)
                releases.append(
                    {
                        "infohash": key, "name": candidate.title, "size": candidate.size or 0,
                        "seeders": 0, "pack": parsed.pack, "seasons": parsed.seasons,
                        "season": parsed.season, "episode": parsed.episode,
                        "category": categories[0] if categories else SERIES_CATEGORY,
                        "tracker": entry.id, "download_url": source.redact(candidate.download_url),
                        "source": "search", "protocol": "usenet",
                    }
                )  # fmt: skip
            self._nzb[cache_key] = (now, releases)
            found.extend(releases)
        return found

    def _usenet_search(self, row: dict[str, Any], identifier: str) -> list[tuple[Any, Any]]:
        """What one Newznab Indexer answers for the series; one that cannot answer is skipped."""
        import httpx

        from torrentlinker.indexer import KeyRefused, RateLimited, SearchMode, SearchQuery

        setup = self.f.service.setup
        try:
            source = setup.indexer_for(identifier)
            tv = (source.supported_modes() or {}).get(SearchMode.TV, set())
            if "tmdbid" in tv:
                query = SearchQuery(mode=SearchMode.TV, tmdbid=row["tmdb"], limit=100)
            else:
                query = SearchQuery(
                    mode=SearchMode.TV, q=row["title"], categories=(SERIES_CATEGORY,), limit=100
                )
            with source.background(self.f.control.stop):
                results = self.f._search(source, query)
        except (RateLimited, KeyRefused, httpx.HTTPError, ValueError, KeyError):
            return []
        return [(c, source) for c in results if c.is_usenet]

    def _rejected(self, identifier: str) -> set[str]:
        with self.lock:
            return {
                r["infohash"]
                for r in self.db.execute(
                    "SELECT infohash FROM follow_rejected WHERE follow=?", (identifier,)
                )
            } | self.f.dangerous()

    def _counts(self, tmdb: str) -> dict[int, int]:
        """The episodes TMDb lists in each season."""
        media = self.f.service.media
        try:
            with media.lock:
                rows = media.db.execute(
                    "SELECT season, episodes FROM series_season WHERE tmdb=?", (tmdb,)
                ).fetchall()
        except Exception:  # noqa: BLE001 - no season list yet
            return {}
        return {r["season"]: r["episodes"] for r in rows if r["episodes"]}

    def _scorer(self, row: dict[str, Any]):
        """ReleaseScore of a release by the follow's profile. A season pack is scored by one of
        its episodes (its size over TMDb's episode count, TMDb's runtime), so a cutoff means
        something for packs; an Intégrale, or any release whose facts are missing, has no
        score."""
        prefs = self.f._preferences(row["profile"])
        media = self.f.service.media
        counts = self._counts(row["tmdb"])
        facts = {"title": row["title"], "year": row["year"], "runtime": row["runtime"],
                 "kind": "tv", "tmdb": row["tmdb"]}  # fmt: skip

        def score(release: dict[str, Any]) -> dict[str, Any]:
            name, size = release["name"], int(release["size"])
            if release["pack"] == "season":
                if len(release["seasons"]) != 1:
                    return {}
                season = release["seasons"][0]
                last_read = self._season_facts_read.get(row["tmdb"])
                if season not in counts and (
                    last_read is None or self.f.clock() - last_read >= SEARCH_EVERY
                ):
                    # An existing follow or a newly aired season may predate its stored count.
                    self._facts(row["tmdb"])
                    counts.update(self._counts(row["tmdb"]))
                count = counts.get(season)
                if not count:
                    return {}
                name, size = re.sub(r"\b(S\d{1,2})\b", r"\1E01", name, count=1), size // count
            elif release["pack"] != "episode":
                return {}
            try:
                found = media._score(prefs, name, size, facts)
            except Exception:  # noqa: BLE001 - an unreadable name has no score
                return {}
            return {"score": found.get("score"), "color": found.get("color", "")}

        return score

    def _allowed(self, row: dict[str, Any], releases: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """The releases the follow's rules let through."""
        pool = [
            {"name": r["name"], "size": r["size"], "seeders": r["seeders"],
             "categories": [r.get("category") or SERIES_CATEGORY], "release": r,
             "protocol": r.get("protocol", "")}
            for r in releases
        ]  # fmt: skip
        return [c["release"] for c in self.f._allowed(row, pool)]

    @staticmethod
    def _covers(release: dict[str, Any], season: int) -> bool:
        if release["pack"] == "season":
            return season in release["seasons"]
        return release["pack"] == "complete" and (
            not release["seasons"] or season in release["seasons"]
        )

    def _covered(self, identifier: str) -> set[tuple[int, int]]:
        """What the follow already sent: (season, 0) for a whole season, (season, n) for one
        episode. A season held by an Intégrale of several seasons is covered in each."""
        return {(n, e) for s in self._sent(identifier) for n, e in s["covers"]}

    def _plan(
        self, row: dict[str, Any], releases: list[dict[str, Any]], library: dict[int, set[int]]
    ) -> list[dict[str, Any]]:
        """What the follow takes now: a pack or Intégrale for each followed season the Library
        and the follow's sends do not touch, and, with the switch on, each missing episode."""
        covered = self._covered(row["id"])
        rejected = self._rejected(row["id"])
        usable = self._allowed(row, [r for r in releases if r["infohash"] not in rejected])
        order = [c["id"] for c in self.f.service.setup.indexer_choices()]
        scorer = self._scorer(row)
        mentioned = {n for r in usable for n in (r["seasons"] or ())} | {
            r["season"] for r in usable if r["pack"] == "episode"
        }
        wanted: list[int] = []
        for n in sorted(mentioned):
            if not self.followed(row, n) or (n, 0) in covered:
                continue
            held = library.get(n, set())
            sent = {e for s, e in covered if s == n}
            if not held and not sent and any(self._covers(r, n) for r in usable):
                wanted.append(n)
        entry = {"releases": [{**r, "infohash": r["infohash"]} for r in usable]}
        packs = view.preselect(entry, wanted, scorer, order, len(wanted)) if wanted else {}
        targets: list[dict[str, Any]] = []
        taken: set[str] = set()
        for n in wanted:
            pick = (packs.get("per_season") or {}).get(n)
            if pick is None or pick["infohash"] in taken:
                continue
            taken.add(pick["infohash"])
            seasons = [s for s in wanted if self._covers(pick, s)]
            targets.append(self._target(pick, "integrale" if pick["pack"] == "complete" else
                                        "season", min(seasons), 0, [[s, 0] for s in seasons],
                                        scorer))  # fmt: skip
        if row["episodes"]:
            done = {c[0] for t in targets for c in t["release"]["covers"] if not c[1]}
            for n in sorted(mentioned):
                if not self.followed(row, n) or n in done or (n, 0) in covered:
                    continue
                held = library.get(n, set())
                if 0 in held:
                    continue  # a file of unknown episode: the season is held
                have = held | {e for s, e in covered if s == n}
                best: dict[int, tuple[tuple[float, int, int], dict[str, Any]]] = {}
                for r in usable:
                    if r["pack"] != "episode" or r["season"] != n or r["episode"] in have:
                        continue
                    rank = (
                        scorer(r).get("score") or 0,
                        -(order.index(r["tracker"]) if r["tracker"] in order else len(order)),
                        r["seeders"],
                    )
                    if r["episode"] not in best or rank > best[r["episode"]][0]:
                        best[r["episode"]] = (rank, r)
                for e, (_, r) in sorted(best.items()):
                    targets.append(self._target(r, "episode", n, e, [[n, e]], scorer))
        return targets

    @staticmethod
    def _target(release, kind, season, episode, covers, scorer) -> dict[str, Any]:
        category = release.get("category") or SERIES_CATEGORY
        return {
            "target": f"s{season}e{episode}" if kind == "episode" else f"s{season}",
            "release": {
                "hash": release["infohash"], "name": release["name"], "size": release["size"],
                "seeders": release["seeders"], "indexer": release.get("tracker") or "c411",
                "download_url": release.get("download_url") or "", "categories": [category],
                "published_at": None, "verified": True, "source": release["source"],
                "kind": kind, "season": season, "episode": episode, "covers": covers,
                **({"protocol": "usenet"} if release.get("protocol") == "usenet" else {}),
                **scorer(release),
            },
        }  # fmt: skip

    def refresh(self, identifier: str, *, announcing: str = "") -> list[dict[str, Any]]:
        """Read what the Catalogue and RSS know, keep what the follow takes now, and send it
        when the follow downloads automatically and the delay has passed."""
        with self._busy:
            row = self._row(identifier)
            if row["held_by"]:
                return []
            now = self.f.clock()
            releases = self._releases(row, announcing)
            targets = self._plan(row, releases, self._library(row))
            with self.lock, self.db:
                first = {
                    r["target"]: r["first"]
                    for r in self.db.execute(
                        "SELECT target, first FROM owner_series_target WHERE follow=?",
                        (identifier,),
                    )
                }
                self.db.execute("DELETE FROM owner_series_target WHERE follow=?", (identifier,))
                for t in targets:
                    self.db.execute(
                        "INSERT INTO owner_series_target VALUES (?,?,?,?)",
                        (identifier, t["target"], first.get(t["target"], now),
                         json.dumps(t["release"])),
                    )  # fmt: skip
            if row["note"] in ("blocked", "none"):
                self._note(identifier, "", "")
            for t in self._targets(identifier):
                if (
                    t["ready_at"] <= now
                    and row["auto"]
                    and self.f._fits(row, t["release"])
                    and (self.gate is None or self.gate(row, t["release"]))
                ):
                    self._dispatch(identifier, t)
            return releases

    # -- Sending -----------------------------------------------------------------------------

    def _mark_sent(
        self, identifier: str, release: dict[str, Any], *, auto: bool, upgrade: bool = False
    ) -> None:
        with self.lock, self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO owner_series_sent (follow, hash, kind, covers, name, size,"
                " score, at, auto, upgrade) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (identifier, release["hash"], release["kind"], json.dumps(release["covers"]),
                 release["name"], release["size"], release.get("score"), self.f.clock(),
                 int(auto), int(upgrade)),
            )  # fmt: skip
            for season, episode in release["covers"]:
                self.db.execute(
                    "DELETE FROM owner_series_target WHERE follow=? AND target=?",
                    (identifier, f"s{season}e{episode}" if episode else f"s{season}"),
                )
        if self.on_sent is not None:
            self.on_sent(identifier, release, auto=auto, upgrade=upgrade)

    def _dispatch(self, identifier: str, target: dict[str, Any]) -> None:
        """Queue the release and send it under the follows' grant: the daily limits and the
        disk reserve apply. Blocked, it stays a target and is tried at the next tick."""
        row = self._row(identifier)
        release = target["release"]
        if release["hash"] in {s["hash"] for s in self._sent(identifier)}:
            return
        try:
            if release.get("protocol") == "usenet":
                self._send_usenet(row, release)
            else:
                key = self.f._enqueue(row, release)
                self.f._send(identifier, row["client"], release["hash"], key)
        except Exception as error:  # noqa: BLE001 - recorded for the Owner, tried again later
            self._note(identifier, "blocked", self.f.service.setup.secrets.redact(str(error)))
            return
        self._mark_sent(identifier, release, auto=True)

    def _send_usenet(self, row: dict[str, Any], release: dict[str, Any]) -> None:
        """Send a Newznab release to the first enabled Usenet client under the follows' grant
        (#290) and remember the client's job, which the failure review follows."""
        job = self.f.send_usenet(row["client"], release, row["id"])
        with self.lock, self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO owner_series_watch VALUES (?,?,?)",
                (row["id"], release["hash"], json.dumps({"usenet": job})),
            )

    def _target_row(self, identifier: str, target: str) -> dict[str, Any]:
        found = next((t for t in self._targets(identifier) if t["target"] == target), None)
        if found is None:
            raise ValueError("No release is waiting for review.")
        return found

    def validate(self, identifier: str, target: str) -> dict[str, Any]:
        """Send the proposed release of a target through the download queue."""
        with self._busy:
            row = self._row(identifier)
            if row["held_by"]:
                source = row["held_by"].partition(":")[0].title()
                raise ValueError(
                    f"{source} gère encore cette série : le suivi démarre quand {source} s'arrête."
                )
            found = self._target_row(identifier, target)
            release = found["release"]
            if release.get("protocol") == "usenet":  # sent to the Usenet client, never queued
                self._send_usenet(row, release)
                self._mark_sent(identifier, release, auto=False)
                return {**self.follow(identifier), "job": None, "queue_key": None}
            key = self.f._enqueue(row, release)
            self._mark_sent(identifier, release, auto=False)
            from torrentlinker.web.operations import JobRequest

            service = self.f.service
            runner = service.for_client(row["client"])
            request = JobRequest(kind="send-queue", hashes=[release["hash"]])
            job = service.jobs.submit(
                "search-send-queue",
                lambda stop, progress: runner.run(request, stop, progress),
                client_id=row["client"],
                parameters=request.model_dump(),
            )
            return {**self.follow(identifier), "job": job, "queue_key": key}

    def ignore(self, identifier: str, target: str) -> dict[str, Any]:
        """Remember the proposed release as rejected for this follow, and look again."""
        with self._busy:
            row = self._row(identifier)
            found = self._target_row(identifier, target)
            with self.lock, self.db:
                self.db.execute(
                    "INSERT OR IGNORE INTO follow_rejected VALUES (?,?)",
                    (identifier, found["release"]["hash"]),
                )
            self.f._unqueue(row, found["release"]["hash"])
            self.refresh(identifier)
            return self.follow(identifier)

    def search_now(self, identifier: str) -> dict[str, Any]:
        with self._busy:
            self.refresh(identifier)
            return self.follow(identifier)

    # -- A failed download (#251) -----------------------------------------------------------

    def _review_sent(self, row: dict[str, Any], queue: dict[str, tuple[str, str]]) -> None:
        """Each release sent for a target that has cleanly failed is blocked and the next best
        is chosen, when the follow's switch is on; off, the failure waits for the Owner."""
        for sent in self._sent(row["id"]):
            if sent["upgrade"]:  # Replace owns an upgrade
                continue
            with self._busy:
                if not any(s["hash"] == sent["hash"] for s in self._sent(row["id"])):
                    continue
                with self.lock:
                    found = self.db.execute(
                        "SELECT watch FROM owner_series_watch WHERE follow=? AND hash=?",
                        (row["id"], sent["hash"]),
                    ).fetchone()
                watch = json.loads(found["watch"]) if found else {}
                if watch.get("done"):
                    continue
                if watch.get("usenet"):
                    reason, done = self.f.usenet_check(row["client"], watch["usenet"])
                    update = {**watch, "done": True} if done else None
                else:
                    reason, update = self.f.judge(row["client"], sent["hash"], watch, queue)
                if update is not None:
                    with self.lock, self.db:
                        self.db.execute(
                            "INSERT OR REPLACE INTO owner_series_watch VALUES (?,?,?)",
                            (row["id"], sent["hash"], json.dumps(update)),
                        )
                if not reason:
                    continue
                if not row["retry"]:
                    if row["note"] != "failed":
                        self._note(row["id"], "failed", reason)
                    continue
                with self.lock, self.db:
                    self.db.execute(
                        "INSERT OR IGNORE INTO follow_rejected VALUES (?,?)",
                        (row["id"], sent["hash"]),
                    )
                    self.f.block_dangerous(sent["hash"], reason)
                    self.db.execute(
                        "DELETE FROM owner_series_sent WHERE follow=? AND hash=?",
                        (row["id"], sent["hash"]),
                    )
                    self.db.execute(
                        "DELETE FROM owner_series_watch WHERE follow=? AND hash=?",
                        (row["id"], sent["hash"]),
                    )
                if watch.get("usenet"):
                    self.f.usenet_remove(row["client"], watch["usenet"])
                else:
                    self.f._withdraw(row, sent["hash"], queue)
                self.refresh(row["id"])

    # -- Upgrade automatically (#255) -------------------------------------------------------

    def _incumbents(
        self,
        row: dict[str, Any],
        paths: set[Path],
        below: set[Path],
    ) -> tuple[set[str], dict[str, dict[str, list[int]]]]:
        """Resolve the selected episodes on the live client, including their Ranger names."""
        from torrentlinker.file_storage import StorageError
        from torrentlinker.library_replace_links import TorrentFileIndex, registered_names, snapshot
        from torrentlinker.media import VIDEO
        from torrentlinker.paths import PathMapper

        storage = self.replacements.storage
        setup = self.f._setup(row["client"])
        index = TorrentFileIndex(setup.client(), PathMapper(setup.settings.path_mappings))
        by_torrent: dict[str, set[Path]] = {}
        selected: dict[str, set[Path]] = {}
        for path in paths:
            names = registered_names(storage, path)
            if path.stat().st_nlink > len(names):
                raise StorageError(
                    "An episode has unregistered hardlinks; its source is ambiguous."
                )
            holders = list(index.matching(names))
            if len(holders) > 1 or (not holders and len(names) > 1):
                raise StorageError("Cannot confirm one source torrent for the linked episode.")
            infohash = ""
            if holders:
                torrent, files = holders[0]
                infohash = torrent.hash.lower()
                by_torrent[infohash] = files
            if path in below:
                selected.setdefault(infohash, set()).update(names)
        for infohash, files in by_torrent.items():
            # Retiring a torrent would also end sharing of its other seasons or editions.
            videos = {p for p in files if p.suffix.lower() in VIDEO}
            if not videos.issubset(selected.get(infohash, set())):
                selected.pop(infohash, None)
        manifests = {}
        for infohash, names in selected.items():
            storage.refuse_owned(*names)
            manifest = snapshot(storage, names)
            if set(manifest) != {str(p) for p in names}:
                raise StorageError("An episode selected for replacement is missing.")
            manifests[infohash] = manifest
        return set(by_torrent), manifests

    def _upgrade(self, row: dict[str, Any], now: float) -> None:
        """A followed season whose files score below the cutoff is replaced by a better pack,
        looked at once per SEARCH_EVERY. Files at the cutoff are kept, and so is a torrent that
        also holds one."""
        from torrentlinker.library_replace import FinRule
        from torrentlinker.release_score.preferences import Preferences

        if reason := self.f.upgrade_failure(row):
            if row["note"] != "failed" or row["detail"] != reason:
                self._note(row["id"], "failed", reason)
            return
        if self.replacements is None or now - row["upgrade_checked"] < SEARCH_EVERY:
            return
        self._write(row["id"], {"upgrade_checked": now})
        media = self.f.service.media
        threshold = Preferences.model_validate(
            self.f.service.setup.settings.release_score
        ).threshold
        target = row["upgrade_to"]
        wanted_height = int(target[:-1]) if target else 0
        files = self._files(row)
        rejected = self._rejected(row["id"])
        releases = self._allowed(
            row,
            [
                r
                for r in self._releases(row)
                if r.get("protocol") != "usenet" and r["infohash"] not in rejected
            ],
        )  # an NZB is never a replacement: Replace follows a torrent
        sent = {s["hash"] for s in self._sent(row["id"])}
        order = [c["id"] for c in self.f.service.setup.indexer_choices()]
        scorer = self._scorer(row)
        for n in sorted(files):
            if not self.followed(row, n):
                continue
            held = files[n]
            if row["library"] != "auto":
                held = [f for f in held if Path(f["path"]).is_relative_to(row["library"])]
            own = {
                f["path"]: scorer({"name": f["name"], "size": f["size"], "pack": "episode"}).get(
                    "score"
                )
                or 0
                for f in held
            }
            height = {f["path"]: media._height(f["name"], f["size"], {}) for f in held}
            below = [
                f for f in held
                if (height[f["path"]] < wanted_height if target else own[f["path"]] < row["cutoff"])
            ]  # fmt: skip
            if not below:
                continue  # at the cutoff: kept
            packs = [
                r for r in releases
                if self._covers(r, n) and r["infohash"] not in sent
                and not (target and media._height(r["name"], r["size"], {}) > wanted_height)
            ]  # fmt: skip
            if not packs:
                continue
            if any(
                run["film"] == f"series:{row['tmdb']}:{n}"
                and run["state"] in {"downloading", "seeding-out"}
                for run in self.replacements.runs(row["client"])
            ):
                continue  # a replacement of this season is under way
            try:
                incumbents, replaced = self._incumbents(
                    row, {Path(p) for p in own}, {Path(f["path"]) for f in below}
                )
                plans = {h: self._episode_plan(row, n, held, m) for h, m in replaced.items()}
                if len({p["root"] for p in plans.values()}) > 1:
                    raise ValueError("Choose one TV library for the season replacement.")
            except Exception as error:  # an offline client cannot confirm which torrent to retire
                reason = self.f.service.setup.secrets.redact(str(error))[:300]
                self._note(row["id"], "blocked", reason)
                return
            packs = [r for r in packs if r["infohash"].lower() not in incumbents]
            if not packs or not replaced:
                continue
            pick = view.preselect({"releases": packs}, [n], scorer, order, 1)["per_season"].get(n)
            if pick is None:
                continue
            score = scorer(pick).get("score") or 0
            best_own = max(own[f["path"]] for f in below)
            if score < threshold or score < best_own + UPGRADE_MARGIN:
                continue
            release = self._target(pick, "season", n, 0, [[n, 0]], scorer)["release"]
            try:
                key = self.f._enqueue(row, release, upgrade=True)
                self.f._send(row["id"], row["client"], release["hash"], key)
                for infohash, manifest in replaced.items():
                    self._replace(
                        row, n, release["hash"], infohash, manifest, plans[infohash], FinRule()
                    )
            except Exception as error:  # noqa: BLE001 - blocked: tried again at the next tick
                reason = self.f.service.setup.secrets.redact(str(error))[:300]
                self._write(row["id"], {"note": "blocked", "detail": reason, "upgrade_checked": 0})
                return
            self._mark_sent(row["id"], release, auto=True, upgrade=True)
            self._note(row["id"], "upgraded", f"{release['name']} (saison {n})")
            return

    def _episode_plan(self, row, season, held, manifest) -> dict[str, Any]:
        from torrentlinker.file_storage import StorageError
        from torrentlinker.series_replace_links import verify_old_numbers

        titles = [t for t in (row["title"], row["original_title"]) if t]
        selected = [f for f in held if f["path"] in manifest]
        roots = (
            {str(f["folder"]) for f in selected} if row["library"] == "auto" else {row["library"]}
        )
        if len(roots) != 1 or not selected:
            raise StorageError("Cannot identify one TV library for the original episodes.")
        root = Path(roots.pop())
        episodes = {}
        confirmed = set()
        for file in selected:
            path = Path(file["path"])
            if not file["episodes"] or not path.is_relative_to(root):
                raise StorageError("Cannot identify the selected episodes in their TV library.")
            verify_old_numbers(
                self.replacements.storage,
                path,
                {plain(t) for t in titles},
                season,
                file["episodes"],
            )
            aliases = [str(p) for p in self.replacements.storage.partners(path)]
            episodes[file["path"]] = {
                "numbers": file["episodes"],
                "item": file["id"],
                "aliases": aliases,
            }
            confirmed.update([str(path), *aliases])
        if confirmed != set(manifest):
            raise StorageError(
                "The original episode library names do not match the recorded files."
            )
        return {"root": str(root), "season": season, "episodes": episodes, "titles": titles}

    def series_root_allowed(self, run: dict[str, Any]) -> bool:
        _, tmdb, _ = run["film"].split(":")
        row = next(
            (r for r in self._rows() if r["tmdb"] == tmdb and r["client"] == run["client"]), None
        )
        if not row:
            return False
        root = Path(run["series_plan"]["root"])
        roots = [Path(lib["path"]) for lib in self.f.libraries()]
        if row["library"] != "auto":
            return root == Path(row["library"]) and root in roots
        configured = self.f._setup(row["client"]).settings.library_folders
        roots.extend(Path(lib.path) for lib in configured)
        return any(root.is_relative_to(r) for r in roots)

    def recover_episode_plan(self, run: dict[str, Any]) -> dict[str, Any]:
        """Recover a pending upgrade from its original Library records."""
        from torrentlinker.file_storage import StorageError

        _, tmdb, number = run["film"].split(":")
        row = next(
            (r for r in self._rows() if r["tmdb"] == tmdb and r["client"] == run["client"]), None
        )
        if row is None:
            raise StorageError("Cannot identify the original series follow for this replacement.")
        season = int(number)
        return self._episode_plan(row, season, self._files(row).get(season, []), run["old_paths"])

    def _replace(
        self, row: dict[str, Any], season: int, new_hash: str, old_hash: str,
        manifest: dict[str, list[int]], plan: dict[str, Any], rule,
    ) -> None:  # fmt: skip
        self.replacements.start(
            row["client"], f"series:{row['tmdb']}:{season}", new_hash=new_hash,
            old_hash=old_hash, old_paths=sorted(Path(p) for p in manifest), replace=True, wait=True,
            rule=rule, actor="follow", film_run=False, series_files=manifest, series_plan=plan,
        )  # fmt: skip

    # -- Running -----------------------------------------------------------------------------

    def tick(self) -> int:
        """Every series follow reads the Catalogue and RSS; those that upgrade look for a
        better pack. Returns how many follows were read."""
        now = self.f.clock()
        read = 0
        queue = self.f._queue_status()
        for row in self._rows():
            if row["held_by"]:  # a Source still manages this series
                continue
            self._review_sent(row, queue.get(row["client"], {}))
            self.refresh(row["id"])
            read += 1
            if row["upgrade"]:
                self._upgrade(row, now)
        return read

    # -- Workspace ---------------------------------------------------------------------------

    def request(self, parts: list[str], body: dict[str, Any], method: str):
        if not parts:
            if method == "GET":
                return self.listing()
            if method == "POST":
                return self.create(body)
        if len(parts) == 1 and method == "DELETE":
            self.remove(parts[0])
            return {"deleted": parts[0]}
        if len(parts) == 1 and method in ("PATCH", "POST"):
            return self.update(parts[0], body)
        if len(parts) == 2 and method == "POST":
            if parts[1] == "search":
                return self.search_now(parts[0])
            if parts[1] in ("validate", "ignore"):
                action = self.validate if parts[1] == "validate" else self.ignore
                return action(parts[0], str(body.get("target") or ""))
        raise ValueError("Unknown series follow operation.")
