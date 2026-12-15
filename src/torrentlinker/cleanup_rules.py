"""Cleanup rules on watch state: what the Owner has stopped needing goes to the Corbeille (#273).

A rule reads one Library Folder: films and series seasons that match its conditions ("watched by
every account and older than 60 days", with an optional size and rating) are listed for a grace
period, during which the Owner can keep them (a kept one never matches again). After it, the
files go to the Corbeille as a Tâche of Fichiers, so they can be restored (a restored one is kept).
A release that still seeds waits for the rule's Fin du partage first, and a Torrent Client that
cannot be read never lets a seed be cut short. There is no rule until the Owner adds one.

Watch state is gathered from sources: Médias (progress and watched marks, per account and Viewer)
and, when the Owner connected them, Jellyfin and Plex (`media_server_watch`).
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol

from torrentlinker.file_storage import FileStorage, StorageError
from torrentlinker.library_replace import FinRule
from torrentlinker.media import VIDEO
from torrentlinker.reconcile import _hardlink

logger = logging.getLogger(__name__)

ACTOR = "cleanup"
ACTIVE = ("listed", "waiting-share", "failed")
DAY = 86400.0


def _files(path: Path) -> list[Path]:
    """The file, or every file under the folder."""
    if path.is_dir() and not path.is_symlink():
        return [Path(root) / name for root, _, found in os.walk(path) for name in found]
    return [path]


@dataclass(frozen=True)
class Rule:
    client: str = ""
    folder: str = ""  # a Library Folder; empty: every folder of the client
    name: str = ""
    scope: str = "both"  # films, series (seasons) or both
    watched_by: str = "everyone"  # every account, or any
    older_days: int = 60
    basis: str = "added"  # the age counts from the addition, or from the last watch
    min_size: int = 0  # bytes; 0: no limit
    min_rating: float = 0.0  # 0: no limit
    max_rating: float = 0.0  # 0: no limit
    grace_days: int = 7
    fin: FinRule = field(default_factory=FinRule)
    enabled: bool = True
    id: int = 0

    def checked(self) -> Rule:
        if self.watched_by not in {"everyone", "any"}:
            raise ValueError("A rule is watched by everyone or by any.")
        if self.scope not in {"films", "series", "both"}:
            raise ValueError("A rule covers films, series or both.")
        if self.basis not in {"added", "watched"}:
            raise ValueError("The age counts from the addition or from the last watch.")
        if self.older_days < 0 or self.grace_days < 0:
            raise ValueError("The age and the grace period cannot be negative.")
        if self.min_size < 0 or self.min_rating < 0 or self.max_rating < 0:
            raise ValueError("The size and the ratings cannot be negative.")
        if not self.client:
            raise ValueError("A rule names a Torrent Client.")
        return self

    @classmethod
    def parse(cls, value: dict[str, Any]) -> Rule:
        known = {k: v for k, v in value.items() if k in cls.__dataclass_fields__ and k != "fin"}
        fin = FinRule.parse(value["fin"]) if isinstance(value.get("fin"), dict) else FinRule()
        return cls(**known, fin=fin)


@dataclass(frozen=True)
class Evidence:
    """What a source knows of a unit's watch state."""

    everyone: bool = False
    anyone: bool = False
    last: float | None = None  # when it was last watched


@dataclass(frozen=True)
class Unit:
    """A film, or one season of a series: what a rule lists and removes together."""

    key: str
    kind: str  # film or season
    label: str
    items: tuple[str, ...]
    paths: tuple[str, ...]
    size: int
    added: float
    rating: float
    tmdb_id: str = ""
    imdb_id: str = ""
    season: int | None = None
    episodes: tuple[tuple[int | None, int | None, str], ...] = ()  # season, episode, path


class WatchSource(Protocol):
    def evidence(self, client_id: str, units: list[Unit]) -> dict[str, Evidence]: ...


def _number(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


class CleanupRules:
    def __init__(
        self,
        directory: Path,
        storage: FileStorage,
        media: Any,
        watchers: Callable[[], list[str]],
        now: Callable[[], float] = time.time,
    ) -> None:
        self.storage, self.media, self.watchers, self.now = storage, media, watchers, now
        self.sources: list[WatchSource] = []  # Jellyfin and Plex, added once connected
        self.unreadable: list[str] = []  # the sources the last pass could not read
        self._lock = threading.RLock()
        self._db = sqlite3.connect(directory / "cleanup.sqlite", check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        with self._db:
            self._db.executescript(
                """
                CREATE TABLE IF NOT EXISTS rule (id INTEGER PRIMARY KEY AUTOINCREMENT, body TEXT);
                CREATE TABLE IF NOT EXISTS candidate (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, rule_id INTEGER NOT NULL,
                    client TEXT NOT NULL, key TEXT NOT NULL, label TEXT NOT NULL,
                    kind TEXT NOT NULL, paths TEXT NOT NULL, size INTEGER NOT NULL,
                    matched REAL NOT NULL, state TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '',
                    acted REAL, UNIQUE(rule_id, key));
                CREATE TABLE IF NOT EXISTS kept (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, client TEXT NOT NULL,
                    key TEXT NOT NULL, label TEXT NOT NULL, at REAL NOT NULL,
                    UNIQUE(client, key));
                """
            )

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # Rules -------------------------------------------------------------------------------

    def rules(self) -> list[dict[str, Any]]:
        rows = self._db.execute("SELECT * FROM rule ORDER BY id").fetchall()
        return [{**json.loads(r["body"]), "id": r["id"]} for r in rows]

    def _rule(self, identifier: int) -> Rule | None:
        row = self._db.execute("SELECT * FROM rule WHERE id=?", (identifier,)).fetchone()
        return Rule.parse({**json.loads(row["body"]), "id": identifier}) if row else None

    def add(self, rule: Rule) -> dict[str, Any]:
        rule.checked()
        with self._lock, self._db:
            cursor = self._db.execute(
                "INSERT INTO rule (body) VALUES (?)", (json.dumps(asdict(rule)),)
            )
        return {**asdict(rule), "id": cursor.lastrowid}

    def update(self, identifier: int, rule: Rule) -> dict[str, Any]:
        rule.checked()
        if self._rule(identifier) is None:
            raise KeyError(identifier)
        with self._lock, self._db:
            self._db.execute(
                "UPDATE rule SET body=? WHERE id=?", (json.dumps(asdict(rule)), identifier)
            )
        return {**asdict(rule), "id": identifier}

    def remove(self, identifier: int) -> None:
        with self._lock, self._db:
            self._db.execute("DELETE FROM rule WHERE id=?", (identifier,))
            self._db.execute(
                "DELETE FROM candidate WHERE rule_id=? AND state IN ('listed','waiting-share',"
                "'failed')",
                (identifier,),
            )

    # Candidates and keeps ------------------------------------------------------------------

    def candidates(self, states: Iterable[str] = ACTIVE) -> list[dict[str, Any]]:
        wanted = tuple(states)
        marks = ",".join("?" * len(wanted))
        rows = self._db.execute(
            f"SELECT * FROM candidate WHERE state IN ({marks}) ORDER BY matched, id", wanted
        ).fetchall()
        graces = {r["id"]: r.get("grace_days", 7) for r in self.rules()}
        return [
            {
                "id": r["id"], "rule_id": r["rule_id"], "client": r["client"], "key": r["key"],
                "label": r["label"], "kind": r["kind"], "paths": json.loads(r["paths"]),
                "size": r["size"], "matched": r["matched"], "state": r["state"],
                "reason": r["reason"], "acted": r["acted"],
                "trash_at": r["matched"] + graces.get(r["rule_id"], 7) * DAY,
            }
            for r in rows
        ]  # fmt: skip

    def kept(self) -> list[dict[str, Any]]:
        rows = self._db.execute("SELECT * FROM kept ORDER BY at DESC").fetchall()
        return [dict(r) for r in rows]

    def keep(self, candidate_id: int) -> None:
        """Never match again: the Owner wants this one."""
        row = self._db.execute("SELECT * FROM candidate WHERE id=?", (candidate_id,)).fetchone()
        if row is None:
            raise KeyError(candidate_id)
        self._keep(row["client"], row["key"], row["label"])

    def _keep(self, client: str, key: str, label: str) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO kept (client, key, label, at) VALUES (?,?,?,?)",
                (client, key, label, self.now()),
            )
            self._db.execute(
                "DELETE FROM candidate WHERE client=? AND key=?",
                (client, key),
            )

    def unkeep(self, identifier: int) -> None:
        with self._lock, self._db:
            self._db.execute("DELETE FROM kept WHERE id=?", (identifier,))

    # Units and watch state -----------------------------------------------------------------

    def units(self, client: str, folder: str = "", scope: str = "both") -> list[Unit]:
        query, values = "SELECT * FROM media_items WHERE client=?", [client]
        if folder:
            query, values = query + " AND folder=?", [client, folder]
        with self.media.lock:
            rows = self.media.db.execute(query, values).fetchall()
        films: list[tuple[Any, dict]] = []
        seasons: dict[tuple[str, int], list[tuple[Any, dict]]] = defaultdict(list)
        for row in rows:
            body = json.loads(row["body"])
            if body.get("kind") != "video":
                continue
            if not body.get("series"):
                if scope != "series":
                    films.append((row, body))
            elif body.get("season") is not None and scope != "films":
                name = str(body.get("tmdb_id") or "") or str(body["series"]).casefold()
                seasons[(name, int(body["season"]))].append((row, body))
        found: list[Unit] = []
        taken = {str(b.get("tmdb_id")) for _, b in films if b.get("tmdb_id")}
        counted: dict[str, int] = defaultdict(int)
        for _, body in films:
            counted[str(body.get("tmdb_id") or "")] += 1
        for row, body in films:
            tmdb = str(body.get("tmdb_id") or "")
            unique = tmdb in taken and counted[tmdb] == 1
            found.append(
                Unit(
                    key=f"film:tmdb-{tmdb}" if unique else f"film:{row['id']}",
                    kind="film",
                    label=str(body.get("title") or Path(row["path"]).name),
                    items=(row["id"],),
                    paths=(row["path"],),
                    size=int(row["size"] or 0),
                    added=float(row["added"] or 0),
                    rating=_number(body.get("rating")),
                    tmdb_id=tmdb,
                    imdb_id=str(body.get("imdb_id") or ""),
                )
            )
        for (name, number), members in seasons.items():
            first = members[0][1]
            found.append(
                Unit(
                    key=f"season:{name}:{number}",
                    kind="season",
                    label=f"{first['series']}, saison {number}",
                    items=tuple(r["id"] for r, _ in members),
                    paths=tuple(r["path"] for r, _ in members),
                    size=sum(int(r["size"] or 0) for r, _ in members),
                    added=max(float(r["added"] or 0) for r, _ in members),
                    rating=max(_number(b.get("rating")) for _, b in members),
                    tmdb_id=str(first.get("tmdb_id") or ""),
                    imdb_id=str(first.get("imdb_id") or ""),
                    season=number,
                    episodes=tuple((number, b.get("episode"), r["path"]) for r, b in members),
                )
            )
        return found

    def _medias_evidence(self, client: str, units: list[Unit]) -> dict[str, Evidence]:
        """Per account (a Viewer counts for its account): who has watched every item of a unit."""
        accounts = self.watchers()
        with self.media.lock:
            rows = self.media.db.execute(
                "SELECT item, account, updated FROM media_progress WHERE client=? AND watched=1",
                (client,),
            ).fetchall()
        seen: dict[str, dict[str, float | None]] = defaultdict(dict)
        for row in rows:
            known = seen[row["item"]].get(row["account"], -1.0)
            stamp = row["updated"]
            if known == -1.0 or (stamp is not None and (known is None or stamp > known)):
                seen[row["item"]][row["account"]] = stamp
        found: dict[str, Evidence] = {}
        for unit in units:
            done = [
                account
                for account in accounts
                if all(account in seen.get(item, {}) for item in unit.items)
            ]
            stamps = [
                s for item in unit.items for s in seen.get(item, {}).values() if s is not None
            ]
            found[unit.key] = Evidence(
                everyone=bool(accounts) and len(done) == len(accounts),
                anyone=bool(done),
                last=max(stamps) if stamps else None,
            )
        return found

    def evidence(self, client: str, units: list[Unit]) -> dict[str, Evidence]:
        """Médias and every connected media server together: everyone or anyone in any source,
        the latest watch of all. A source that cannot be read adds nothing."""
        return self._gather(client, units)[0]

    def _gather(self, client: str, units: list[Unit]) -> tuple[dict[str, Evidence], list[str]]:
        """The evidence, and the sources that could not be read for it."""
        found = self._medias_evidence(client, units)
        unreadable: list[str] = []
        for source in self.sources:
            try:
                extra = source.evidence(client, units)
            except Exception:  # noqa: BLE001 - the other sources still count
                logger.warning("A watch source could not be read.", exc_info=True)
                unreadable.append(str(getattr(source, "name", "") or type(source).__name__))
                continue
            unreadable += [str(n) for n in getattr(source, "unreadable", None) or []]
            for key, more in extra.items():
                base = found.get(key, Evidence())
                lasts = [t for t in (base.last, more.last) if t is not None]
                found[key] = Evidence(
                    base.everyone or more.everyone,
                    base.anyone or more.anyone,
                    max(lasts) if lasts else None,
                )
        return found, unreadable

    def _matches(self, rule: Rule, unit: Unit, evidence: Evidence, now: float) -> bool:
        if not (evidence.everyone if rule.watched_by == "everyone" else evidence.anyone):
            return False
        since = unit.added
        if rule.basis == "watched" and evidence.last is not None:
            since = evidence.last
        if now - since < rule.older_days * DAY:
            return False
        if unit.size < rule.min_size:
            return False
        if rule.min_rating and unit.rating < rule.min_rating:
            return False
        return not (rule.max_rating and unit.rating > rule.max_rating)

    # Evaluation ----------------------------------------------------------------------------

    def evaluate(self, clients: Callable[[str], Any]) -> list[int]:
        """List what matches, forget what stopped matching and trash what outlived its grace
        period. `clients(id)` gives the Torrent Client; it is only asked once something is due.
        Returns the candidates trashed by this pass."""
        now = self.now()
        due: list[tuple[Rule, int]] = []
        unreadable_now: list[str] = []
        for body in self.rules():
            rule = Rule.parse(body)
            if not rule.enabled:
                continue
            units = self.units(rule.client, rule.folder, rule.scope)
            evidence, unreadable = self._gather(rule.client, units)
            unreadable_now += [name for name in unreadable if name not in unreadable_now]
            present = {u.key: u for u in units if all(os.path.lexists(p) for p in u.paths)}
            self._restored(rule, present)
            kept = {
                r["key"]
                for r in self._db.execute("SELECT key FROM kept WHERE client=?", (rule.client,))
            }
            matching = {
                key: unit
                for key, unit in present.items()
                if key not in kept and self._matches(rule, unit, evidence.get(key, Evidence()), now)
            }
            # A source that cannot be read leaves the list as it was: what it alone matched
            # keeps its place and its grace period, and only what the readable sources still
            # match is acted on (#48).
            self._refresh(rule, matching, now, keep_unmatched=bool(unreadable))
            due += [
                (rule, c["id"])
                for c in self._due(rule, now)
                if not unreadable or c["key"] in matching
            ]
        self.unreadable = unreadable_now
        return [identifier for rule, identifier in due if self._act(rule, identifier, clients)]

    def _restored(self, rule: Rule, present: dict[str, Unit]) -> None:
        """A trashed unit whose files are back was restored from the Corbeille: kept."""
        rows = self._db.execute(
            "SELECT * FROM candidate WHERE rule_id=? AND state='trashed'", (rule.id,)
        ).fetchall()
        for row in rows:
            if row["key"] in present:
                self._keep(row["client"], row["key"], row["label"])

    def _refresh(
        self, rule: Rule, matching: dict[str, Unit], now: float, *, keep_unmatched: bool = False
    ) -> None:
        with self._lock, self._db:
            listed = {
                r["key"]: r
                for r in self._db.execute(
                    "SELECT * FROM candidate WHERE rule_id=? AND state IN ('listed',"
                    "'waiting-share','failed')",
                    (rule.id,),
                )
            }
            for key in set() if keep_unmatched else listed.keys() - matching.keys():
                self._db.execute("DELETE FROM candidate WHERE id=?", (listed[key]["id"],))
            for key, unit in matching.items():
                if key in listed:
                    self._db.execute(
                        "UPDATE candidate SET label=?, paths=?, size=? WHERE id=?",
                        (unit.label, json.dumps(list(unit.paths)), unit.size, listed[key]["id"]),
                    )
                    continue
                self._db.execute(
                    "INSERT OR REPLACE INTO candidate (rule_id, client, key, label, kind, paths,"
                    " size, matched, state) VALUES (?,?,?,?,?,?,?,?,'listed')",
                    (rule.id, rule.client, key, unit.label, unit.kind,
                     json.dumps(list(unit.paths)), unit.size, now),
                )  # fmt: skip

    def _due(self, rule: Rule, now: float) -> list[sqlite3.Row]:
        rows = self._db.execute(
            "SELECT * FROM candidate WHERE rule_id=? AND state IN ('listed','waiting-share',"
            "'failed')",
            (rule.id,),
        ).fetchall()
        return [r for r in rows if now >= r["matched"] + rule.grace_days * DAY]

    def _set(self, identifier: int, state: str, reason: str = "") -> None:
        with self._lock, self._db:
            self._db.execute(
                "UPDATE candidate SET state=?, reason=?, acted=? WHERE id=?",
                (state, reason, self.now(), identifier),
            )

    def _act(self, rule: Rule, identifier: int, clients: Callable[[str], Any]) -> bool:
        row = self._db.execute("SELECT * FROM candidate WHERE id=?", (identifier,)).fetchone()
        paths = [Path(os.path.abspath(p)) for p in json.loads(row["paths"])]
        try:
            client = clients(rule.client)
            torrents = client.torrents(with_files=True)
        except Exception as error:  # noqa: BLE001 - never cut a seed short blind
            self._set(identifier, row["state"], f"Torrent Client unreachable: {error}")
            return False
        wanted = set(paths)
        links = {identity for path in paths if (identity := _hardlink(path))}

        def matches(path: Path) -> bool:
            return Path(os.path.abspath(path)) in wanted or bool(links and _hardlink(path) in links)

        # Every torrent on the files counts, whatever its state: a stopped one keeps its data
        # claim, and qBittorrent keeps a torrent whose files are gone.
        seeds = [
            torrent
            for torrent in torrents
            if any(matches(Path(torrent.save_path) / name) for name in torrent.files)
        ]
        names = {p.name for path in paths for p in _files(path)}
        for torrent in torrents:
            if torrent in seeds or os.path.lexists(torrent.save_path):
                continue
            if any(Path(name).name in names for name in torrent.files):
                self._set(
                    identifier,
                    row["state"],
                    f"{torrent.name} is in a folder this app cannot map to a local one:"
                    " nothing is trashed (check the Path Mappings).",
                )
                return False
        for torrent in seeds:
            others = (  # a pack: its other videos; a stray subtitle or nfo is not another title
                name
                for name in torrent.files
                if Path(name).suffix.lower() in VIDEO
                and not matches(Path(torrent.save_path) / name)
            )
            if next(others, None):
                self._set(
                    identifier,
                    row["state"],
                    f"{torrent.name} also seeds other titles: it stays, nothing is trashed.",
                )
                return False
        waiting = [t for t in seeds if not rule.fin.met(t.seeding_time / 3600, t.ratio)]
        if waiting:
            first = waiting[0]
            self._set(
                identifier,
                "waiting-share",
                f"Fin du partage: {first.name} seeds {first.seeding_time / 3600:.0f} h,"
                f" ratio {first.ratio:.2f}.",
            )
            return False
        try:
            self.storage.refuse_owned(*paths)
            for torrent in seeds:  # the torrent leaves the client, never with its data
                client.remove(torrent.hash, delete_files=False)
            for path in paths:
                if os.path.lexists(path):
                    self.storage.trash(
                        path,
                        ACTOR,
                        f"Règle de nettoyage: {row['label']}",
                        with_partners=True,
                        retired=[(rule.client, t.hash) for t in seeds],
                    )
        except (StorageError, OSError) as error:
            self._set(identifier, "failed", str(error))
            return False
        self._set(identifier, "trashed")
        return True
