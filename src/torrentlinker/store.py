"""Local SQLite state: caches and the user's decisions."""

from __future__ import annotations

import copy
import json
import os
import re
import sqlite3
import threading
import time
import uuid
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path

from torrentlinker.sqlite_support import concurrent, migration
from torrentlinker.trackers import DEFAULT_TRACKER, tracker

DENIAL_AGE = 7 * 86400.0  # a refused download is not tried again before
SCHEMA = """
CREATE TABLE IF NOT EXISTS reseed_link_layout (
    client_id TEXT NOT NULL, hash TEXT NOT NULL, payload TEXT NOT NULL,
    PRIMARY KEY (client_id, hash)
);
CREATE TABLE IF NOT EXISTS reseed_workspace (
    client_id TEXT NOT NULL, item_path TEXT NOT NULL, payload TEXT NOT NULL,
    PRIMARY KEY (client_id, item_path)
);
-- Cross-seed (ADR-0024): one row per source and Indexer ('' candidate: its search), and
-- one per Candidate the search found.
CREATE TABLE IF NOT EXISTS crossseed_downloading (
    client_id TEXT PRIMARY KEY, sources TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS crossseed (
    client_id TEXT NOT NULL, source TEXT NOT NULL, indexer_id TEXT NOT NULL,
    candidate_key TEXT NOT NULL, state TEXT NOT NULL, payload TEXT NOT NULL,
    updated REAL NOT NULL,
    PRIMARY KEY (client_id, source, indexer_id, candidate_key)
);
CREATE TABLE IF NOT EXISTS local_draft (
    id TEXT PRIMARY KEY,
    client_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    status TEXT NOT NULL,
    payload TEXT NOT NULL,
    result TEXT NOT NULL DEFAULT '{}',
    updated REAL NOT NULL
);
-- c411 release requests (#187): the last read of the open ones, per c411 account, and the ones
-- the Owner chose to ignore.
CREATE TABLE IF NOT EXISTS c411_requests (
    account TEXT PRIMARY KEY, read_at REAL NOT NULL, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS c411_request_ignored (
    account TEXT NOT NULL, request_id INTEGER NOT NULL,
    PRIMARY KEY (account, request_id)
);
-- c411 notifications of removed and superseded torrents (#322), read incrementally per c411
-- account. `read_at` is when TorrentLinker read the row; the state table holds the last read.
CREATE TABLE IF NOT EXISTS c411_notifications (
    account TEXT NOT NULL, id TEXT NOT NULL, type TEXT NOT NULL, infohash TEXT NOT NULL,
    payload TEXT NOT NULL, read_at REAL NOT NULL,
    PRIMARY KEY (account, id)
);
CREATE INDEX IF NOT EXISTS c411_notifications_hash ON c411_notifications(infohash);
CREATE TABLE IF NOT EXISTS c411_notification_state (
    account TEXT PRIMARY KEY, read_at REAL NOT NULL
);
-- One local owner notice per read that delivered new events. Reading it never touches c411.
CREATE TABLE IF NOT EXISTS c411_notice_batches (
    id INTEGER PRIMARY KEY, account TEXT NOT NULL, created REAL NOT NULL,
    removed INTEGER NOT NULL, superseded INTEGER NOT NULL, seen INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS c411_notice_account ON c411_notice_batches(account, id);
-- Trackers the owner removed from TorrentLinker (#50). Their rows are deleted on upgrade, so this
-- small list is what remembers that a torrent announcing to `host` once belonged to one.
CREATE TABLE IF NOT EXISTS gone_tracker (
    host TEXT PRIMARY KEY, tag TEXT NOT NULL DEFAULT '', removed_at REAL NOT NULL
);
-- What the client listings showed of each announce host (#50): when it last answered, when it was
-- last listed, and since when its silence counts (a first sight, a last answer, or the end of a
-- long gap with nobody watching). TorrentLinker never contacts a tracker for it.
CREATE TABLE IF NOT EXISTS tracker_host_answer (
    host TEXT PRIMARY KEY, last_ok REAL, last_seen REAL NOT NULL, silent_since REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS torrents_setting (key TEXT PRIMARY KEY, value TEXT NOT NULL);
-- When each Library Folder was last read without an error (#55).
CREATE TABLE IF NOT EXISTS folder_scan (path TEXT PRIMARY KEY, at REAL NOT NULL);
-- What happened when the owner removed a notified torrent from a client (#323). `snapshot` is the
-- row as it was listed, so a removed torrent stays listed under "done".
CREATE TABLE IF NOT EXISTS c411_replacement_outcomes (
    account TEXT NOT NULL, key TEXT NOT NULL, outcome TEXT NOT NULL, detail TEXT NOT NULL,
    at REAL NOT NULL, snapshot TEXT NOT NULL,
    PRIMARY KEY (account, key)
);
CREATE TABLE IF NOT EXISTS client_plan (
    client_id TEXT PRIMARY KEY,
    payload TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS search_cache (
    key TEXT PRIMARY KEY,
    body TEXT NOT NULL,
    fetched_at REAL NOT NULL
);
-- A verified media descriptor containing an executable cannot become safe under the same hash.
CREATE TABLE IF NOT EXISTS unsafe_media_torrent (infohash TEXT PRIMARY KEY, reason TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS download_queue (
    id TEXT PRIMARY KEY,
    payload TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',
    reason TEXT NOT NULL DEFAULT '',
    added_at REAL NOT NULL,
    tracker TEXT NOT NULL DEFAULT 'c411'
);
CREATE TABLE IF NOT EXISTS verification (
    hash TEXT PRIMARY KEY,
    item_path TEXT NOT NULL,
    candidate_key TEXT NOT NULL,
    rechecked_at REAL,
    required_progress REAL NOT NULL DEFAULT 1.0,
    required_pieces TEXT,
    local_files TEXT
);
CREATE TABLE IF NOT EXISTS rejection (
    item_path TEXT NOT NULL,
    candidate_key TEXT NOT NULL,
    reason TEXT NOT NULL,
    PRIMARY KEY (item_path, candidate_key)
);
-- A torrent's file list, as its client last reported it: fixed for an info hash unless
-- files are renamed inside the torrent, so scans need not ask the client again.
CREATE TABLE IF NOT EXISTS torrent_files (
    client_id TEXT NOT NULL,
    infohash TEXT NOT NULL,
    files TEXT NOT NULL,
    PRIMARY KEY (client_id, infohash)
);
CREATE TABLE IF NOT EXISTS scan_cache (
    item_path TEXT PRIMARY KEY,
    signature TEXT NOT NULL,
    files TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS remembered_candidates (
    item_path TEXT PRIMARY KEY,
    candidates TEXT NOT NULL,
    searched_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS item_query (
    item_path TEXT PRIMARY KEY,
    query TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS catalogue (
    infohash TEXT NOT NULL,
    title TEXT NOT NULL,
    size INTEGER NOT NULL,
    seeders INTEGER NOT NULL,
    category INTEGER,
    download_url TEXT NOT NULL,
    details_url TEXT NOT NULL,
    seen_at REAL NOT NULL,
    source TEXT NOT NULL DEFAULT 'indexer',
    root INTEGER,
    leechers INTEGER,
    published_at REAL,
    metadata TEXT,
    tracker TEXT NOT NULL DEFAULT 'c411',
    PRIMARY KEY (tracker, infohash)
);
-- Exact sizes find Library Candidates without spending a search (catalogue_sized).
CREATE INDEX IF NOT EXISTS catalogue_by_size ON catalogue(size);
CREATE TABLE IF NOT EXISTS catalogue_crawl (
    category INTEGER NOT NULL,
    next_offset INTEGER NOT NULL DEFAULT 0,
    complete INTEGER NOT NULL DEFAULT 0,
    updated_at REAL,
    limited INTEGER NOT NULL DEFAULT 0,
    tracker TEXT NOT NULL DEFAULT 'c411',
    PRIMARY KEY (tracker, category)
);
CREATE TABLE IF NOT EXISTS unavailable_torrent (
    infohash TEXT NOT NULL,
    seen_at REAL NOT NULL,
    tracker TEXT NOT NULL DEFAULT 'c411',
    denied INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (tracker, infohash)
);
CREATE TABLE IF NOT EXISTS catalogue_feed (
    name TEXT NOT NULL,
    next_page INTEGER NOT NULL DEFAULT 1,
    updated_at REAL,
    count INTEGER NOT NULL DEFAULT 0,
    limited INTEGER NOT NULL DEFAULT 0,
    head_hashes TEXT NOT NULL DEFAULT '[]',
    started_at REAL,
    tracker TEXT NOT NULL DEFAULT 'c411',
    PRIMARY KEY (tracker, name)
);
CREATE TABLE IF NOT EXISTS unpacked_archive (
    folder TEXT PRIMARY KEY,
    archive TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS upload (
    item_path TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    infohash TEXT NOT NULL,
    draft_id INTEGER,
    made_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS category_options (
    subcategory INTEGER NOT NULL,
    body TEXT NOT NULL,
    fetched_at REAL NOT NULL,
    tracker TEXT NOT NULL DEFAULT 'c411',
    PRIMARY KEY (tracker, subcategory)
);
CREATE TABLE IF NOT EXISTS plan_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    made_at REAL NOT NULL,
    sending INTEGER NOT NULL DEFAULT 0,
    zen_added REAL
);
CREATE TABLE IF NOT EXISTS plan_item (
    position INTEGER PRIMARY KEY,
    infohash TEXT NOT NULL,
    title TEXT NOT NULL,
    size INTEGER NOT NULL,
    seeders INTEGER NOT NULL,
    category INTEGER,
    folder TEXT NOT NULL,
    zen REAL NOT NULL,
    note REAL,
    outcome TEXT,
    reason TEXT
);
-- Every file of every cached .torrent, by size: a local file finds the torrents that
-- hold it, episodes inside packs included, without a search (layouts_holding).
CREATE TABLE IF NOT EXISTS layout_file (
    cache_key TEXT NOT NULL,
    infohash TEXT NOT NULL,
    path TEXT NOT NULL,
    size INTEGER NOT NULL,
    PRIMARY KEY (cache_key, path)
);
CREATE INDEX IF NOT EXISTS layout_file_by_size ON layout_file(size);
-- Cached .torrent files already read into layout_file, even those with no usable file.
CREATE TABLE IF NOT EXISTS layout_indexed (cache_key TEXT PRIMARY KEY);
-- Profile history: one row per local day per account binding (see profile_history).
CREATE TABLE IF NOT EXISTS profile_history (
    account TEXT NOT NULL,
    day TEXT NOT NULL,
    payload TEXT NOT NULL,
    tracker TEXT NOT NULL DEFAULT 'c411',
    PRIMARY KEY (tracker, account, day)
);
"""


@dataclass(frozen=True)
class CatalogueRow:
    """A torrent of the Catalogue. `download_url` never holds the API key."""

    infohash: str
    title: str
    size: int
    seeders: int
    category: int | None
    download_url: str
    details_url: str
    seen_at: float
    source: str = "indexer"
    root: int | None = None  # c411's own category, known from its listing
    leechers: int | None = None
    published_at: float | None = None


@dataclass(frozen=True)
class SavedPlanItem:
    """A download of the saved Plan; `outcome` is None until it has been sent."""

    infohash: str
    title: str
    size: int
    seeders: int
    category: int | None
    folder: str
    zen: float
    note: float | None
    outcome: str | None = None  # added, refused or failed
    reason: str | None = None
    client_id: str = ""


@dataclass(frozen=True)
class SavedPlan:
    made_at: float
    sending: bool  # a send was running when the app stopped
    items: list[SavedPlanItem]
    zen_added: float | None = None  # ≈ Zen/day of the whole Plan, as it was made

    @property
    def pending(self) -> list[SavedPlanItem]:
        """Torrents still to send; a failed one is tried again, a refused one is final."""
        return [i for i in self.items if i.outcome not in ("added", "refused")]


@dataclass(frozen=True)
class FeedState:
    name: str
    next_page: int = 1
    updated_at: float | None = None
    count: int = 0
    limited: bool = False
    head_hashes: tuple[str, ...] = ()  # newest page of the last successful sync
    started_at: float | None = None  # baseline for an interrupted first latest-only update


@dataclass(frozen=True)
class CrawlState:
    category: int
    next_offset: int = 0  # where a paused full crawl resumes
    complete: bool = False  # a full crawl reached the end once
    updated_at: float | None = None
    limited: bool = False  # the Indexer stopped paging before coverage was established


@dataclass(frozen=True)
class SavedUpload:
    """An Upload the app made: its torrent and the c411 Draft it went to (ADR-0011)."""

    item_path: Path
    title: str
    infohash: str
    draft_id: int | None
    made_at: float


@dataclass(frozen=True)
class Verification:
    item_path: Path
    candidate_key: str
    rechecked_at: float | None
    # Piece ranges Verification checks when some files are absent; None means all of them.
    required_pieces: list[tuple[int, int]] | None
    # Local files that must stay in place, relative to the Local Item's folder.
    local_files: list[str] = field(default_factory=list)


_COLUMNS = (
    "infohash, title, size, seeders, category, download_url, details_url, seen_at, source, root,"
    " leechers, published_at"
)
_RANK = "(CASE {0}.source WHEN 'zen-lab' THEN 0 WHEN 'bundled' THEN 1 ELSE 2 END)"


class Store:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.client_id = "default"
        self.tracker = DEFAULT_TRACKER
        self.torrent_dir = path.parent / "torrents"
        self._db = concurrent(sqlite3.connect(path, check_same_thread=False))
        self._lock = threading.Lock()
        with self._lock, migration(self._db, SCHEMA):
            self._migrate()
            # Older versions retained completed sends in the queue. Pending and
            # uncertain work must survive; successful handoffs need no more action.
            self._db.execute("DELETE FROM download_queue WHERE status='sent'")
            self._db.execute(
                "UPDATE download_queue SET status='uncertain', retry_safe=0, "
                "reason='Interrupted send. Check the Torrent Client "
                "before removing and queueing again.' "
                "WHERE status='sending'"
            )

    def diagnostic_counts(self) -> dict:
        """Counts across all clients, without reading paths, titles, or payloads."""
        with self._lock:
            counts = {
                table: self._db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in ("catalogue", "scan_cache", "verification")
            }
            for table in ("download_queue", "local_draft"):
                counts[table] = dict(
                    self._db.execute(f"SELECT status, COUNT(*) FROM {table} GROUP BY status")
                )
        return counts

    def change_token(self) -> tuple[object, str, int, int]:
        """An in-process token for this connection, client scope and database state.

        data_version catches other connections' commits, while total_changes
        catches this connection's writes. Read before loading a display snapshot:
        a concurrent write then causes another refresh rather than being missed.
        """
        with self._lock:
            return (
                self._db,
                self.client_id,
                self._db.total_changes,
                self._db.execute("PRAGMA data_version").fetchone()[0],
            )

    def for_client(self, identifier: str) -> Store:
        """An immutable client scope sharing caches, SQLite connection and its lock."""
        if not identifier or not identifier.replace("-", "").isalnum():
            raise ValueError("Invalid Torrent Client profile ID.")
        result = copy.copy(self)
        result.client_id = identifier
        return result

    def for_tracker(self, identifier: str) -> Store:
        """A Tracker scope (ADR-0025): the Catalogue, crawl state, unavailable torrents,
        category options, queued downloads and Profile snapshots of that Tracker only.
        It shares the connection and lock; the same hash or category ID on another
        Tracker is another row."""
        tracker(identifier)
        result = copy.copy(self)
        result.tracker = identifier
        return result

    def _verification_key(self, hash: str) -> str:
        return hash if self.client_id == "default" else f"{self.client_id}:{hash}"

    def reseed_records(self) -> dict[str, dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT item_path,payload FROM reseed_workspace WHERE client_id=?",
                (self.client_id,),
            ).fetchall()
        return {path: json.loads(payload) for path, payload in rows}

    def reseed_record(self, path: str) -> dict:
        with self._lock:
            row = self._db.execute(
                "SELECT payload FROM reseed_workspace WHERE client_id=? AND item_path=?",
                (self.client_id, path),
            ).fetchone()
        return json.loads(row[0]) if row else {}

    def save_reseed_record(self, path: str, record: dict) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO reseed_workspace VALUES (?,?,?)",
                (self.client_id, path, json.dumps(record)),
            )

    # Cross-seed activity -----------------------------------------------------

    def crossseed_rows(
        self,
        state: str | None = None,
        indexer_id: str | None = None,
        *,
        limit: int = -1,
        newest: bool = False,
        torrent_sources_only: bool = False,
    ) -> list[dict]:
        query = "SELECT source,indexer_id,candidate_key,state,payload,updated FROM crossseed"
        query += " WHERE client_id=?"
        args: list = [self.client_id]
        if state is not None:
            query += " AND state=?"
            args.append(state)
        if torrent_sources_only:
            query += " AND source LIKE 'torrent:%'"
        if indexer_id is not None:
            query += " AND indexer_id=?"
            args.append(indexer_id)
        with self._lock:
            # A search queued by a completed download (#260) goes before the paced backlog.
            first = "json_extract(payload, '$.fresh') DESC, " if state == "queued" else ""
            rows = self._db.execute(
                query + f" ORDER BY {first}updated {'DESC' if newest else 'ASC'} LIMIT ?",
                [*args, limit],
            ).fetchall()
        return [
            {
                **json.loads(payload),
                "source": source,
                "indexer_id": indexer,
                "candidate_key": key,
                "state": st,
                "updated": updated,
            }
            for source, indexer, key, st, payload, updated in rows
        ]

    def crossseed_count(self, indexer_id: str) -> int:
        """Every Cross-seed record of an Indexer, whichever client holds it."""
        with self._lock:
            return int(
                self._db.execute(
                    "SELECT COUNT(*) FROM crossseed WHERE indexer_id=?", (indexer_id,)
                ).fetchone()[0]
            )

    def crossseed_known(self) -> set[tuple[str, str]]:
        """Every (source, Indexer) already queued or searched."""
        with self._lock:
            rows = self._db.execute(
                "SELECT source, indexer_id FROM crossseed WHERE client_id=? AND candidate_key=''",
                (self.client_id,),
            ).fetchall()
        return {(str(a), str(b)) for a, b in rows}

    def crossseed_counts(self) -> dict[str, int]:
        with self._lock:
            rows = self._db.execute(
                "SELECT state, COUNT(*) FROM crossseed WHERE client_id=? GROUP BY state",
                (self.client_id,),
            ).fetchall()
        return {str(state): int(count) for state, count in rows}

    def queue_crossseed(
        self,
        searches: list[tuple[str, str, dict]],
        downloading: set[str],
        unavailable: set[str],
        on_completion: bool,
    ) -> None:
        """Save the client's observed downloads and enqueue their completions in one transaction."""
        with self._lock, self._db:
            self._db.execute("BEGIN IMMEDIATE")
            row = self._db.execute(
                "SELECT sources FROM crossseed_downloading WHERE client_id=?", (self.client_id,)
            ).fetchone()
            observed = set(json.loads(row[0])) if row else set()
            # A previously incomplete torrent may need its files restored or a recheck.
            pending = downloading | (unavailable & observed)
            if pending != observed:
                self._db.execute(
                    "INSERT OR REPLACE INTO crossseed_downloading VALUES (?,?)",
                    (self.client_id, json.dumps(sorted(pending))),
                )
            if not searches:
                return
            self._db.executemany(
                "INSERT OR IGNORE INTO crossseed VALUES (?,?,?,'','queued',?,?)",
                [
                    (
                        self.client_id,
                        source,
                        indexer,
                        json.dumps(
                            {**payload, "fresh": True}
                            if on_completion and source in observed
                            else payload
                        ),
                        time.time(),
                    )
                    for source, indexer, payload in searches
                ],
            )

    def save_crossseed(
        self, source: str, indexer_id: str, candidate_key: str, state: str, payload: dict
    ) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO crossseed VALUES (?,?,?,?,?,?,?)",
                (
                    self.client_id,
                    source,
                    indexer_id,
                    candidate_key,
                    state,
                    json.dumps(payload),
                    time.time(),
                ),
            )

    def delete_crossseed(self, source: str, indexer_id: str, candidate_key: str) -> None:
        with self._lock, self._db:
            self._db.execute(
                "DELETE FROM crossseed WHERE client_id=? AND source=? AND indexer_id=?"
                " AND candidate_key=?",
                (self.client_id, source, indexer_id, candidate_key),
            )

    def reseed_link_layout(self, hash: str) -> dict:
        """An automatic Reseed's layout, independent of board progress."""
        with self._lock:
            row = self._db.execute(
                "SELECT payload FROM reseed_link_layout WHERE client_id=? AND hash=?",
                (self.client_id, hash),
            ).fetchone()
        return json.loads(row[0]) if row else {}

    def save_reseed_link_layout(self, hash: str, record: dict) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO reseed_link_layout VALUES (?,?,?)",
                (self.client_id, hash, json.dumps(record)),
            )

    def local_drafts(self) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT id,revision,status,payload,result,updated FROM local_draft "
                "WHERE client_id=? ORDER BY updated DESC",
                (self.client_id,),
            ).fetchall()
        return [
            {
                **json.loads(payload),
                "id": key,
                "client_id": self.client_id,
                "revision": revision,
                "status": status,
                "result": json.loads(result),
                "updated": updated,
            }
            for key, revision, status, payload, result, updated in rows
        ]

    def local_draft(self, identifier: str) -> dict:
        for row in self.local_drafts():
            if row["id"] == identifier:
                return row
        raise ValueError("Local Draft not found for this Torrent Client.")

    def save_local_draft(self, payload: dict, identifier: str = "", revision: int = 0) -> dict:
        key = identifier or uuid.uuid4().hex
        with self._lock, self._db:
            if identifier:
                changed = self._db.execute(
                    "UPDATE local_draft SET payload=?,revision=revision+1,updated=? "
                    "WHERE id=? AND client_id=? AND revision=? AND status='queued'",
                    (json.dumps(payload), time.time(), key, self.client_id, revision),
                ).rowcount
                if not changed:
                    raise ValueError("Local Draft changed or was sent. Reload it before editing.")
            else:
                self._db.execute(
                    "INSERT INTO local_draft(id,client_id,revision,status,payload,updated) "
                    "VALUES(?,?,1,'queued',?,?)",
                    (key, self.client_id, json.dumps(payload), time.time()),
                )
        return self.local_draft(key)

    def claim_local_draft(self, identifier: str, revision: int) -> None:
        with self._lock, self._db:
            changed = self._db.execute(
                "UPDATE local_draft SET status='sending',updated=? "
                "WHERE id=? AND client_id=? AND revision=? AND status='queued'",
                (time.time(), identifier, self.client_id, revision),
            ).rowcount
            if not changed:
                raise ValueError("Local Draft changed or is already being sent. Reload it.")

    def local_draft_outcome(self, identifier: str, status: str, result: dict) -> None:
        with self._lock, self._db:
            self._db.execute(
                "UPDATE local_draft SET status=?,result=?,updated=? "
                "WHERE id=? AND client_id=? AND status='sending'",
                (status, json.dumps(result), time.time(), identifier, self.client_id),
            )

    def update_local_draft_result(self, identifier: str, result: dict) -> None:
        """Replace the stored outcome of a draft that was sent (its c411 request proposal)."""
        with self._lock, self._db:
            changed = self._db.execute(
                "UPDATE local_draft SET result=?,updated=? "
                "WHERE id=? AND client_id=? AND status='sent'",
                (json.dumps(result), time.time(), identifier, self.client_id),
            ).rowcount
            if not changed:
                raise ValueError("Local Draft not found or not sent yet.")

    def remove_local_draft(self, identifier: str, revision: int) -> None:
        with self._lock, self._db:
            changed = self._db.execute(
                "DELETE FROM local_draft WHERE id=? AND client_id=? AND revision=? "
                "AND status!='sending'",
                (identifier, self.client_id, revision),
            ).rowcount
            if not changed:
                raise ValueError("Local Draft changed or is being sent. Reload it.")

    def reset_local_draft(self, identifier: str, revision: int) -> dict:
        """Owner confirms checking c411 after an ambiguous failed/interrupted submission."""
        with self._lock, self._db:
            changed = self._db.execute(
                "UPDATE local_draft SET status='queued',revision=revision+1,result='{}',updated=? "
                "WHERE id=? AND client_id=? AND revision=? AND status IN ('sending','uncertain')",
                (time.time(), identifier, self.client_id, revision),
            ).rowcount
            if not changed:
                raise ValueError("Local Draft changed. Reload it.")
        return self.local_draft(identifier)

    def reject_media_torrent(self, infohash: str, reason: str) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT OR IGNORE INTO unsafe_media_torrent VALUES (?,?)",
                (infohash.lower(), reason),
            )

    def unsafe_media_hashes(self) -> set[str]:
        with self._lock:
            return {r[0] for r in self._db.execute("SELECT infohash FROM unsafe_media_torrent")}

    def unsafe_media_reason(self, infohash: str) -> str:
        with self._lock:
            row = self._db.execute(
                "SELECT reason FROM unsafe_media_torrent WHERE infohash=?", (infohash.lower(),)
            ).fetchone()
        return row[0] if row else ""

    def enqueue_download(self, key: str, payload: dict[str, object]) -> bool:
        """Payload URLs must already have credentials redacted by the Indexer."""
        with self._lock, self._db:
            cursor = self._db.execute(
                "INSERT OR IGNORE INTO download_queue(id, payload, added_at, tracker)"
                " VALUES (?, ?, ?, ?)",
                (key, json.dumps(payload), time.time(), self.tracker),
            )
            added = cursor.rowcount > 0
            origin = payload.get("origin")
            if not added and isinstance(origin, dict) and origin.get("follow"):
                # A follow can adopt an existing queue entry. Keep its folder and other origins.
                self._db.execute(
                    "UPDATE download_queue SET payload=json_insert(payload, '$.origin', json('{}'),"
                    " '$.origin.follow', ?, '$.origin.upgrade', ?) WHERE id=? AND status='queued'",
                    (origin["follow"], int(bool(origin.get("upgrade"))), key),
                )
            return added

    def follow_download(self, key: str) -> bool:
        with self._lock:
            row = self._db.execute(
                "SELECT json_extract(payload,'$.origin.follow') FROM download_queue WHERE id=?",
                (key,),
            ).fetchone()
        return bool(row and row[0])

    def refused_follow_upgrades(self, follow_id: str) -> list[tuple[str, str, str]]:
        with self._lock:
            return self._db.execute(
                "SELECT u.infohash,json_extract(q.payload,'$.candidate.title'),u.reason"
                " FROM download_queue q JOIN unsafe_media_torrent u"
                " ON u.infohash=lower(json_extract(q.payload,'$.candidate.infohash'))"
                " WHERE q.status='refused' AND json_extract(q.payload,'$.origin.follow')=?"
                " AND json_extract(q.payload,'$.origin.upgrade')=1 ORDER BY q.added_at DESC",
                (follow_id,),
            ).fetchall()

    def queued_downloads(self) -> list[tuple[str, dict[str, object], str, str]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT id, payload, status, reason, priority, added_at, retry_safe "
                "FROM download_queue ORDER BY priority DESC, added_at, rowid"
            ).fetchall()
        return [
            (
                key,
                {
                    **json.loads(payload),
                    "priority": priority,
                    "added_at": added_at,
                    "retry_safe": bool(retry_safe),
                },
                status,
                reason,
            )
            for key, payload, status, reason, priority, added_at, retry_safe in rows
        ]

    def download_outcome(
        self, key: str, status: str, reason: str = "", *, retry_safe: bool = False
    ) -> None:
        with self._lock, self._db:
            self._db.execute(
                "UPDATE download_queue SET status=?, reason=?, retry_safe=? WHERE id=?",
                (status, reason, int(retry_safe), key),
            )

    def note_download_prefetch_failure(self, key: str, reason: str) -> None:
        with self._lock, self._db:
            self._db.execute(
                "UPDATE download_queue SET reason=? WHERE id=? AND status='queued'",
                (reason, key),
            )

    def set_free_download(self, key: str, enabled: bool) -> None:
        with self._lock, self._db:
            updated = self._db.execute(
                "UPDATE download_queue SET payload=json_set(payload,'$.free_download',json(?)) "
                "WHERE id=? AND status='queued' "
                "AND coalesce(json_extract(payload,'$.client_id'),'default')=? "
                "AND coalesce(json_extract(payload,'$.candidate.tracker'),'') IN ('','c411')",
                (json.dumps(enabled), key, self.client_id),
            )
            if updated.rowcount != 1:
                raise ValueError("This C411 queue entry changed. Refresh the queue.")

    def claim_download(self, key: str, *, free_download: bool = False) -> bool:
        """A removed/replaced or already claimed pending row can never be sent."""
        with self._lock, self._db:
            return (
                self._db.execute(
                    "UPDATE download_queue SET status='sending' WHERE id=? AND status='queued' "
                    "AND coalesce(json_extract(payload,'$.free_download'),0)=?",
                    (key, int(free_download)),
                ).rowcount
                == 1
            )

    def replace_pending_download(self, old_key: str, new_key: str, payload: dict) -> bool:
        with self._lock, self._db:
            # Lock across connections before reading; a sender must not claim the
            # old row between this status check and replacement.
            self._db.execute("BEGIN IMMEDIATE")
            old = self._db.execute(
                "SELECT status FROM download_queue WHERE id=?", (old_key,)
            ).fetchone()
            if old is None or old[0] != "queued":
                return False
            inserted = (
                self._db.execute(
                    "INSERT OR IGNORE INTO download_queue(id,payload,added_at) VALUES(?,?,?)",
                    (new_key, json.dumps(payload), time.time()),
                ).rowcount
                == 1
            )
            if inserted:
                self._db.execute("DELETE FROM download_queue WHERE id=?", (old_key,))
            return inserted

    def remove_downloads(self, keys: list[str]) -> None:
        with self._lock, self._db:
            self._db.executemany("DELETE FROM download_queue WHERE id=?", [(key,) for key in keys])

    def reconcile_downloads(self, keys: list[str], action: str) -> int:
        """Edit this client's local queue without racing a concurrent sender's claim."""
        if action not in {"retry", "remove", "clear-sent"}:
            raise ValueError("Unknown queue operation.")
        selected = set(keys)
        changed = 0
        with self._lock, self._db:
            self._db.execute("BEGIN IMMEDIATE")
            for key, payload, status, retry_safe in self._db.execute(
                "SELECT id,payload,status,retry_safe FROM download_queue"
            ).fetchall():
                if json.loads(payload).get("client_id", "default") != self.client_id:
                    continue
                if action == "clear-sent":
                    eligible = status == "sent"
                else:
                    eligible = key in selected and status != "sending"
                if not eligible:
                    continue
                if action == "retry":
                    if status != "refused" and not (status == "failed" and retry_safe):
                        continue
                    self._db.execute(
                        "UPDATE download_queue SET status='queued',reason='',retry_safe=0 "
                        "WHERE id=?",
                        (key,),
                    )
                else:
                    self._db.execute("DELETE FROM download_queue WHERE id=?", (key,))
                changed += 1
        return changed

    def edit_downloads(self, expected: list[dict], action: str, priority: int = 0) -> None:
        """Atomically edit only unchanged, definitively unsent queue rows."""
        with self._lock, self._db:
            current = {
                key: (
                    {
                        **json.loads(payload),
                        "priority": priority_value,
                        "added_at": added_at,
                        "retry_safe": bool(retry_safe),
                    },
                    status,
                )
                for key, payload, status, priority_value, added_at, retry_safe in self._db.execute(
                    "SELECT id,payload,status,priority,added_at,retry_safe FROM download_queue"
                )
            }
            for row in expected:
                payload, status = current.get(row["key"], ({}, "missing"))
                candidate = payload.get("candidate", {})
                actual = {
                    "key": row["key"],
                    "hash": candidate.get("infohash"),
                    "title": candidate.get("title"),
                    "size": candidate.get("size"),
                    "seeders": candidate.get("seeders"),
                    "categories": list(candidate.get("categories", [])),
                    "free_download": payload.get("free_download") is True,
                    "folder": payload.get("folder"),
                    "indexer_url": payload.get("indexer_url"),
                    "status": status,
                    "priority": payload.get("priority"),
                    "added_at": payload.get("added_at"),
                    "retry_safe": payload.get("retry_safe"),
                }
                if any(actual[k] != v for k, v in row.items() if k != "category"):
                    raise ValueError("Queue selection changed. Review it again.")
                safe = status in {"queued", "refused"} or (
                    status == "failed" and payload.get("retry_safe")
                )
                if (
                    not safe
                    or (
                        action == "retry" and not (status == "failed" and payload.get("retry_safe"))
                    )
                    or (action == "priority" and status != "queued")
                ):
                    raise ValueError(
                        "Only definitively unsent entries can be edited; "
                        "uncertain sends require owner investigation."
                    )
            for row in expected:
                if action == "remove":
                    self._db.execute("DELETE FROM download_queue WHERE id=?", (row["key"],))
                elif action == "retry":
                    self._db.execute(
                        "UPDATE download_queue SET status='queued',reason='',retry_safe=0 "
                        "WHERE id=?",
                        (row["key"],),
                    )
                elif action == "priority":
                    self._db.execute(
                        "UPDATE download_queue SET priority=? WHERE id=?", (priority, row["key"])
                    )
                else:
                    raise ValueError("Unknown queue edit action.")

    def _migrate(self) -> None:
        queue_columns = {r[1] for r in self._db.execute("PRAGMA table_info(download_queue)")}
        for name, definition in {
            "priority": "INTEGER NOT NULL DEFAULT 0",
            "retry_safe": "INTEGER NOT NULL DEFAULT 0",
        }.items():
            if name not in queue_columns:
                self._db.execute(f"ALTER TABLE download_queue ADD COLUMN {name} {definition}")
        feed_columns = {r[1] for r in self._db.execute("PRAGMA table_info(catalogue_feed)")}
        if "head_hashes" not in feed_columns:
            self._db.execute(
                "ALTER TABLE catalogue_feed ADD COLUMN head_hashes TEXT NOT NULL DEFAULT '[]'"
            )
        if "started_at" not in feed_columns:
            self._db.execute("ALTER TABLE catalogue_feed ADD COLUMN started_at REAL")
        catalogue_columns = {r[1] for r in self._db.execute("PRAGMA table_info(catalogue)")}
        if "source" not in catalogue_columns:
            self._db.execute(
                "ALTER TABLE catalogue ADD COLUMN source TEXT NOT NULL DEFAULT 'indexer'"
            )
        if "root" not in catalogue_columns:
            # c411's own category: Torznab ids alone mix some of them (Jeux vidéo and
            # Emulation are both 1000), so per-category parity needs the real one.
            self._db.execute("ALTER TABLE catalogue ADD COLUMN root INTEGER")
        if "metadata" not in catalogue_columns:
            self._db.execute("ALTER TABLE catalogue ADD COLUMN metadata TEXT")
        crawl_columns = {r[1] for r in self._db.execute("PRAGMA table_info(catalogue_crawl)")}
        if "limited" not in crawl_columns:
            self._db.execute(
                "ALTER TABLE catalogue_crawl ADD COLUMN limited INTEGER NOT NULL DEFAULT 0"
            )
            # Older versions called a repeated final page a completed crawl. Recheck
            # these categories once; their stored torrents remain available to Plans.
            self._db.execute(
                "UPDATE catalogue_crawl SET complete = 0, next_offset = 0 WHERE complete = 1"
            )
        # A rebuild interrupted before this version leaves the rows to copy in a table that
        # lacks the publication date, although the replacement table already has the column.
        needs_dates = "published_at" not in catalogue_columns or bool(
            self._db.execute(
                "SELECT 1 FROM sqlite_schema WHERE name = 'catalogue_before_trackers'"
            ).fetchone()
        )
        for table in (
            "catalogue",
            "catalogue_crawl",
            "unavailable_torrent",
            "catalogue_feed",
            "category_options",
            "profile_history",
        ):
            self._add_tracker(table)
            # tr4ker is gone (ADR-0031): its Catalogue, crawl state and snapshots with it.
            self._db.execute(f"DELETE FROM {table} WHERE tracker = 'tr4ker'")
        migrated_columns = {r[1] for r in self._db.execute("PRAGMA table_info(catalogue)")}
        if "denied" not in {
            r[1] for r in self._db.execute("PRAGMA table_info(unavailable_torrent)")
        }:
            self._db.execute(
                "ALTER TABLE unavailable_torrent ADD COLUMN denied INTEGER NOT NULL DEFAULT 0"
            )
        if "leechers" not in migrated_columns:
            self._db.execute("ALTER TABLE catalogue ADD COLUMN leechers INTEGER")
        if "published_at" not in migrated_columns:
            self._db.execute("ALTER TABLE catalogue ADD COLUMN published_at REAL")
        if needs_dates:
            # Rows saved before this version keep their c411 publication date in metadata.
            self._db.execute(
                "UPDATE catalogue SET published_at=unixepoch(json_extract(metadata,'$.createdAt'))"
                " WHERE published_at IS NULL AND json_valid(metadata)"
                " AND json_type(metadata,'$.createdAt')='text'"
            )
        self._db.execute("DROP TABLE IF EXISTS tr4ker_payout")
        self._db.execute("DELETE FROM crossseed WHERE indexer_id = 'tr4ker'")
        # Its torrents stay in the client: the gone-trackers list (#50) finds them by this host.
        self._db.execute(
            "INSERT OR IGNORE INTO gone_tracker(host, tag, removed_at)"
            " VALUES ('tr4ker.net', 'tr4ker', ?)",
            (time.time(),),
        )
        if "tracker" not in {r[1] for r in self._db.execute("PRAGMA table_info(download_queue)")}:
            self._db.execute(
                "ALTER TABLE download_queue ADD COLUMN tracker TEXT NOT NULL DEFAULT 'c411'"
            )
        self._db.execute("DELETE FROM download_queue WHERE tracker = 'tr4ker'")
        self._db.execute("CREATE INDEX IF NOT EXISTS catalogue_by_size ON catalogue(size)")
        self._db.execute(
            "CREATE INDEX IF NOT EXISTS catalogue_enriched_video ON catalogue(tracker,infohash)"
            " WHERE metadata IS NOT NULL AND root=1 AND seeders>0"
        )
        plan_columns = {r[1] for r in self._db.execute("PRAGMA table_info(plan_state)")}
        if "zen_added" not in plan_columns:  # 0.2.3 saved Plans without it
            self._db.execute("ALTER TABLE plan_state ADD COLUMN zen_added REAL")
        item_columns = {r[1] for r in self._db.execute("PRAGMA table_info(plan_item)")}
        if "client_id" not in item_columns:
            self._db.execute("ALTER TABLE plan_item ADD COLUMN client_id TEXT NOT NULL DEFAULT ''")
        columns = {r[1] for r in self._db.execute("PRAGMA table_info(verification)")}
        if "required_progress" not in columns:
            self._db.execute(
                "ALTER TABLE verification ADD COLUMN required_progress REAL NOT NULL DEFAULT 1.0"
            )
        if "required_pieces" not in columns:
            self._db.execute("ALTER TABLE verification ADD COLUMN required_pieces TEXT")
        if "local_files" not in columns:
            self._db.execute("ALTER TABLE verification ADD COLUMN local_files TEXT")

    def _add_tracker(self, table: str) -> None:
        """Move pre-Tracker rows into the c411 library, including interrupted rebuilds."""
        old = f"{table}_before_trackers"
        columns = [r[1] for r in self._db.execute(f"PRAGMA table_info({old})")]
        target = self._db.execute(f"PRAGMA table_info({table})").fetchall()
        conflict = ""
        if columns:
            # The replacement can contain newer rows saved since the failed upgrade.
            # Ignore only matching primary keys. Any other error leaves both tables intact.
            key = ", ".join(r[1] for r in sorted(target, key=lambda r: r[5]) if r[5])
            conflict = f" WHERE true ON CONFLICT ({key}) DO NOTHING"
        else:
            columns = [r[1] for r in target]
            if "tracker" in columns:
                return
            match = re.search(rf"CREATE TABLE IF NOT EXISTS {table} \(.*?\n\);", SCHEMA, re.S)
            assert match is not None
            self._db.execute(f"ALTER TABLE {table} RENAME TO {old}")
            self._db.execute(match.group(0))
        names = ", ".join(columns)
        self._db.execute(f"INSERT INTO {table} ({names}) SELECT {names} FROM {old}{conflict}")
        self._db.execute(f"DROP TABLE {old}")

    def cached_search(self, key: str, max_age: float) -> str | None:
        with self._lock:
            row = self._db.execute(
                "SELECT body, fetched_at FROM search_cache WHERE key = ?", (key,)
            ).fetchone()
        if row and time.time() - row[1] <= max_age:
            return str(row[0])
        return None

    def cache_search(self, key: str, body: str) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO search_cache VALUES (?, ?, ?)", (key, body, time.time())
            )

    def remember_candidates(self, item_path: Path, candidates_json: str) -> None:
        """Keep the last search's Candidates of a Local Item (already free of the API key)."""
        with self._lock, self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO remembered_candidates VALUES (?, ?, ?)",
                (str(item_path), candidates_json, time.time()),
            )

    def remembered_candidates(self, item_path: Path) -> str | None:
        with self._lock:
            row = self._db.execute(
                "SELECT candidates FROM remembered_candidates WHERE item_path = ?",
                (str(item_path),),
            ).fetchone()
        return str(row[0]) if row else None

    def item_query(self, item_path: Path) -> str | None:
        with self._lock:
            row = self._db.execute(
                "SELECT query FROM item_query WHERE item_path = ?", (str(item_path),)
            ).fetchone()
        return str(row[0]) if row else None

    def set_item_query(self, item_path: Path, query: str) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO item_query VALUES (?, ?)", (str(item_path), query)
            )

    def cached_torrent(self, key: str) -> bytes | None:
        f = self.torrent_dir / f"{key}.torrent"
        try:
            return f.read_bytes()
        except FileNotFoundError:
            return None

    def cache_torrent(self, key: str, data: bytes) -> None:
        # Private storage: a Tracker's torrent embeds the account's passkey.
        self.torrent_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.torrent_dir.chmod(0o700)
        temporary = self.torrent_dir / f".{key}.{uuid.uuid4().hex}.tmp"
        try:
            descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "wb") as output:
                output.write(data)
            temporary.replace(self.torrent_dir / f"{key}.torrent")
        finally:
            temporary.unlink(missing_ok=True)

    # Layouts of cached .torrent files ----------------------------------------

    def unindexed_torrent_keys(self) -> list[str]:
        """Cached .torrent files whose layout is not yet in `layout_file`."""
        if not self.torrent_dir.is_dir():
            return []
        cached = {f.stem for f in self.torrent_dir.glob("*.torrent")}
        with self._lock:
            done = {r[0] for r in self._db.execute("SELECT cache_key FROM layout_indexed")}
        return sorted(cached - done)

    def index_layout(self, key: str, infohash: str, files: dict[str, int]) -> None:
        """Record a cached .torrent's files; empty `files` marks one that cannot be read."""
        with self._lock, self._db:
            self._db.execute("DELETE FROM layout_file WHERE cache_key = ?", (key,))
            self._db.executemany(
                "INSERT OR REPLACE INTO layout_file VALUES (?, ?, ?, ?)",
                [(key, infohash.lower(), path, size) for path, size in files.items()],
            )
            self._db.execute("INSERT OR REPLACE INTO layout_indexed VALUES (?)", (key,))

    def layouts_holding(self, sizes: set[int], limit: int = 20) -> list[tuple[str, str]]:
        """Cached torrents (cache key, infohash) holding files of these exact sizes, the
        most bytes in common first."""
        common: dict[tuple[str, str], int] = {}
        ordered = sorted(sizes)
        with self._lock:
            for i in range(0, len(ordered), 500):
                chunk = ordered[i : i + 500]
                marks = ",".join("?" * len(chunk))
                for key, infohash, size in self._db.execute(
                    f"SELECT cache_key, infohash, size FROM layout_file WHERE size IN ({marks})",
                    chunk,
                ):
                    common[(key, infohash)] = common.get((key, infohash), 0) + size
        ranked = sorted(common, key=lambda k: (-common[k], k))
        return ranked[:limit]

    # Verifications in flight ------------------------------------------------

    def start_verification(
        self,
        hash: str,
        item_path: Path,
        candidate_key: str,
        required_pieces: list[tuple[int, int]] | None = None,
        local_files: list[str] | None = None,
    ) -> None:
        hash = self._verification_key(hash)
        pieces = json.dumps(required_pieces) if required_pieces is not None else None
        files = json.dumps(local_files or [])
        with self._lock, self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO verification"
                " (hash, item_path, candidate_key, rechecked_at, required_pieces, local_files)"
                " VALUES (?, ?, ?, NULL, ?, ?)",
                (hash, str(item_path), candidate_key, pieces, files),
            )

    def verification_hashes(self) -> list[str]:
        """Persisted Reseeds still waiting for client verification."""
        with self._lock:
            rows = [str(row[0]) for row in self._db.execute("SELECT hash FROM verification")]
        if self.client_id == "default":
            return [h for h in rows if ":" not in h]
        prefix = self.client_id + ":"
        return [h[len(prefix) :] for h in rows if h.startswith(prefix)]

    def mark_rechecked(self, hash: str) -> None:
        hash = self._verification_key(hash)
        with self._lock, self._db:
            self._db.execute(
                "UPDATE verification SET rechecked_at = ? WHERE hash = ?", (time.time(), hash)
            )

    def verification(self, hash: str) -> Verification | None:
        hash = self._verification_key(hash)
        with self._lock:
            row = self._db.execute(
                "SELECT item_path, candidate_key, rechecked_at, required_pieces, local_files"
                " FROM verification WHERE hash = ?",
                (hash,),
            ).fetchone()
        if not row:
            return None
        rechecked = float(row[2]) if row[2] is not None else None
        pieces = [tuple(r) for r in json.loads(row[3])] if row[3] is not None else None
        files = [str(f) for f in json.loads(row[4])] if row[4] else []
        return Verification(Path(row[0]), str(row[1]), rechecked, pieces, files)  # type: ignore[arg-type]

    def end_verification(self, hash: str) -> None:
        hash = self._verification_key(hash)
        with self._lock, self._db:
            self._db.execute("DELETE FROM verification WHERE hash = ?", (hash,))

    # Rejections -------------------------------------------------------------

    def reject(self, item_path: Path, candidate_key: str, reason: str) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO rejection VALUES (?, ?, ?)",
                (str(item_path), candidate_key, reason),
            )

    def unreject(self, item_path: Path, candidate_key: str) -> None:
        with self._lock, self._db:
            self._db.execute(
                "DELETE FROM rejection WHERE item_path = ? AND candidate_key = ?",
                (str(item_path), candidate_key),
            )

    def rejections(self, item_path: Path) -> dict[str, str]:
        with self._lock:
            rows = self._db.execute(
                "SELECT candidate_key, reason FROM rejection WHERE item_path = ?",
                (str(item_path),),
            ).fetchall()
        return {str(k): str(r) for k, r in rows}

    # Scan cache -------------------------------------------------------------

    def cached_scan(self, item_path: Path, signature: str) -> dict[str, int] | None:
        with self._lock:
            row = self._db.execute(
                "SELECT files FROM scan_cache WHERE item_path = ? AND signature = ?",
                (str(item_path), signature),
            ).fetchone()
        return {str(k): int(v) for k, v in json.loads(row[0]).items()} if row else None

    def cache_scan(self, item_path: Path, signature: str, files: dict[str, int]) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO scan_cache VALUES (?, ?, ?)",
                (str(item_path), signature, json.dumps(files)),
            )

    def torrent_files(self, hashes: list[str]) -> dict[str, dict[str, int]]:
        """File lists of these torrents read in an earlier scan, by lowercase hash."""
        found: dict[str, dict[str, int]] = {}
        with self._lock:
            for i in range(0, len(hashes), 500):
                chunk = [h.lower() for h in hashes[i : i + 500]]
                marks = ",".join("?" * len(chunk))
                for h, files in self._db.execute(
                    f"SELECT infohash, files FROM torrent_files WHERE client_id = ? "
                    f"AND infohash IN ({marks})",
                    [self.client_id, *chunk],
                ):
                    found[h] = {str(k): int(v) for k, v in json.loads(files).items()}
        return found

    def cache_torrent_files(self, files: dict[str, dict[str, int]]) -> None:
        with self._lock, self._db:
            self._db.executemany(
                "INSERT OR REPLACE INTO torrent_files VALUES (?, ?, ?)",
                [(self.client_id, h.lower(), json.dumps(f)) for h, f in files.items() if f],
            )

    def forget_torrent_files(self, infohash: str) -> None:
        """After renaming files inside a torrent: its next scan asks the client again."""
        with self._lock, self._db:
            self._db.execute(
                "DELETE FROM torrent_files WHERE client_id = ? AND infohash = ?",
                (self.client_id, infohash.lower()),
            )

    # Catalogue --------------------------------------------------------------

    def catalogue_unseen_count(self, since: float, root: int, categories: set[int]) -> int:
        """How many torrents `catalogue_unseen_since` has left to give."""
        marks = ",".join("?" * len(categories))
        with self._lock:
            return int(
                self._db.execute(
                    "SELECT COUNT(*) FROM catalogue WHERE tracker = ? AND seen_at < ? AND (root = ?"
                    f" OR (root IS NULL AND category IN ({marks})))",
                    (self.tracker, since, root, *sorted(categories)),
                ).fetchone()[0]
            )

    def catalogue_unseen_since(
        self, since: float, root: int, categories: set[int], limit: int = 500
    ) -> list[str]:
        """Torrents of a c411 category that no listing has returned since `since`,
        oldest first: those known to be of it, and those of unknown category whose
        Torznab category it uses."""
        marks = ",".join("?" * len(categories))
        with self._lock:
            return [
                row[0]
                for row in self._db.execute(
                    "SELECT infohash FROM catalogue WHERE tracker = ? AND seen_at < ? AND (root = ?"
                    f" OR (root IS NULL AND category IN ({marks}))) ORDER BY seen_at LIMIT ?",
                    (self.tracker, since, root, *sorted(categories), limit),
                )
            ]

    def drop_catalogue_unseen(self, since: float, roots: set[int], categories: set[int]) -> int:
        """Remove what a reading of c411's whole list begun at `since` did not return: the
        torrents of these c411 categories, and those of unknown category under these
        Torznab ones. A later listing may bring one back. How many were removed."""
        in_roots, in_categories = (",".join("?" * len(v)) for v in (roots, categories))
        with self._lock, self._db:
            return self._db.execute(
                f"DELETE FROM catalogue WHERE tracker = ? AND seen_at < ? AND (root IN ({in_roots})"
                f" OR (root IS NULL AND category IN ({in_categories})))",
                (self.tracker, since, *sorted(roots), *sorted(categories)),
            ).rowcount

    def catalogue_root_counts(self) -> tuple[dict[int, int], dict[int, int]]:
        """Torrents per c411 category where known, and per Torznab category where not."""
        known: dict[int, int] = {}
        unknown: dict[int, int] = {}
        with self._lock:
            for root, category, count in self._db.execute(
                "SELECT root, category, COUNT(*) FROM catalogue WHERE tracker = ?"
                " GROUP BY root, category",
                (self.tracker,),
            ):
                if root is not None:
                    known[root] = known.get(root, 0) + count
                elif category is not None:
                    unknown[category] = unknown.get(category, 0) + count
        return known, unknown

    def forget_feed_states(self, prefixes: tuple[str, ...]) -> None:
        with self._lock, self._db:
            for prefix in prefixes:
                self._db.execute(
                    "DELETE FROM catalogue_feed WHERE tracker = ? AND substr(name, 1, ?) = ?",
                    (self.tracker, len(prefix), prefix),
                )

    def mark_catalogue_seen(self, infohash: str, when: float) -> None:
        with self._lock, self._db:
            self._db.execute(
                "UPDATE catalogue SET seen_at = ? WHERE tracker = ? AND infohash = ?",
                (when, self.tracker, infohash.lower()),
            )

    def drop_unavailable_torrent(self, infohash: str, *, denied: bool = False) -> None:
        """Remove an explicitly unavailable torrent and keep refreshes from restoring it,
        until c411's whole list holds it again (`allow_listed`). `denied`: its download was
        refused, which being listed does not contradict."""
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO unavailable_torrent (infohash, seen_at, tracker, denied)"
                " VALUES (?, ?, ?, ?) ON CONFLICT(tracker, infohash) DO UPDATE SET"
                " seen_at=excluded.seen_at, denied=MAX(denied, excluded.denied)",
                (infohash.lower(), time.time(), self.tracker, int(denied)),
            )
            self._db.execute(
                "DELETE FROM catalogue WHERE tracker = ? AND infohash = ? COLLATE NOCASE",
                (self.tracker, infohash),
            )

    def allow_listed(self, hashes: list[str], now: float) -> int:
        """c411 withdraws a torrent for a while, then lists it again: those of its whole list
        are no longer unavailable. A refused download is tried again after a week."""
        allowed = 0
        with self._lock, self._db:
            for i in range(0, len(hashes), 500):
                chunk = [h.lower() for h in hashes[i : i + 500]]
                allowed += self._db.execute(
                    "DELETE FROM unavailable_torrent WHERE tracker = ? AND infohash IN"
                    f" ({','.join('?' * len(chunk))}) AND seen_at < ? - denied * ?",
                    (self.tracker, *chunk, now, DENIAL_AGE),
                ).rowcount
        return allowed

    def video_metadata_pages(self, kind: str):
        """Seeded C411 video listings in bounded batches, releasing the DB lock between pages."""
        after = ""
        while True:
            with self._lock:
                page = self._db.execute(
                    "SELECT infohash, metadata FROM catalogue WHERE tracker='c411'"
                    " AND metadata IS NOT NULL AND root=1 AND seeders>0 AND infohash>?"
                    " AND json_extract(metadata,'$.media.kind')=? ORDER BY infohash LIMIT 500",
                    (after, kind),
                ).fetchall()
            if not page:
                return
            yield {h: json.loads(value) for h, value in page}
            after = page[-1][0]

    def merge_catalogue_metadata(self, infohash: str, fields: dict) -> None:
        """An exact detail read supplements a surviving row without refreshing its swarm."""
        with self._lock, self._db:
            self._db.execute(
                "UPDATE catalogue SET metadata=json_patch(COALESCE(metadata,'{}'),?)"
                " WHERE tracker=? AND infohash=?",
                (json.dumps(fields, ensure_ascii=False), self.tracker, infohash),
            )

    def catalogue_metadata(self, hashes: list[str]) -> dict[str, dict]:
        """Read enriched rows on demand so full-catalogue planning stays lightweight."""
        result: dict[str, dict] = {}
        with self._lock:
            for start in range(0, len(hashes), 500):
                chunk = [h.lower() for h in hashes[start : start + 500]]
                marks = ",".join("?" for _ in chunk)
                rows = self._db.execute(
                    f"SELECT infohash, metadata FROM catalogue WHERE tracker=?"
                    f" AND metadata IS NOT NULL AND infohash IN ({marks})",
                    [self.tracker, *chunk],
                )
                result.update((h, json.loads(value)) for h, value in rows)
        return result

    def catalogue_by_tmdb(self, ids: list[str]) -> dict[str, list[tuple[str, str]]]:
        """The Catalogue's titles by TMDb id, each with its type (`movie` or `tv`); one pass."""
        wanted = {i for i in ids if i}
        found: dict[str, list[tuple[str, str]]] = {}
        if not wanted:
            return found
        with self._lock:
            rows = self._db.execute(
                "SELECT json_extract(metadata,'$.media.tmdbId'),"
                " COALESCE(json_extract(metadata,'$.media.tmdbType'),''), title"
                " FROM catalogue WHERE tracker=? AND metadata IS NOT NULL"
                " AND json_extract(metadata,'$.media.tmdbId') IS NOT NULL",
                (self.tracker,),
            ).fetchall()
        for tmdb, kind, title in rows:
            if str(tmdb) in wanted:
                found.setdefault(str(tmdb), []).append((str(kind), title))
        return found

    def c411_requests(self, account: str) -> dict | None:
        with self._lock:
            row = self._db.execute(
                "SELECT read_at, payload FROM c411_requests WHERE account=?", (account,)
            ).fetchone()
        return {**json.loads(row[1]), "read_at": row[0]} if row else None

    def save_c411_requests(self, account: str, read_at: float, payload: dict) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO c411_requests(account, read_at, payload) VALUES (?,?,?)",
                (account, read_at, json.dumps(payload)),
            )

    def c411_notification_ids(self, account: str) -> set[str]:
        with self._lock:
            return {
                r[0]
                for r in self._db.execute(
                    "SELECT id FROM c411_notifications WHERE account=?", (account,)
                )
            }

    def c411_notifications(self, account: str) -> list[dict]:
        """The kept notifications of one c411 account, each with the time it was read."""
        with self._lock:
            rows = self._db.execute(
                "SELECT payload, read_at FROM c411_notifications WHERE account=?", (account,)
            ).fetchall()
        return [{**json.loads(payload), "read_at": read_at} for payload, read_at in rows]

    def forget_tracker(self, host: str, tag: str = "") -> None:
        """Remember that a tracker was removed from TorrentLinker, so its torrents can be found."""
        with self._lock, self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO gone_tracker(host, tag, removed_at) VALUES (?,?,?)",
                (host.lower().rstrip("."), tag, time.time()),
            )

    def gone_trackers(self) -> dict[str, str]:
        """The removed trackers' hosts, each with the tag its torrents carry."""
        with self._lock:
            return dict(self._db.execute("SELECT host, tag FROM gone_tracker").fetchall())

    def note_tracker_hosts(self, seen: dict[str, bool], now: float, gap: float) -> None:
        """Record the announce hosts a client listing showed, and which of them answered. Silence
        counts from the first sight, from the last answer, or from the end of a gap longer than
        `gap` seconds in which nothing was listed (the client may simply have been off)."""
        if not seen:
            return
        with self._lock, self._db:
            known = {
                host: last_seen
                for host, last_seen in self._db.execute(
                    "SELECT host, last_seen FROM tracker_host_answer"
                )
            }
            for host, answered in seen.items():
                if host not in known:
                    self._db.execute(
                        "INSERT INTO tracker_host_answer(host,last_ok,last_seen,silent_since) "
                        "VALUES (?,?,?,?)",
                        (host, now if answered else None, now, now),
                    )
                elif answered:
                    self._db.execute(
                        "UPDATE tracker_host_answer SET last_ok=?, last_seen=?, silent_since=? "
                        "WHERE host=?",
                        (now, now, now, host),
                    )
                elif now - known[host] > gap:
                    self._db.execute(
                        "UPDATE tracker_host_answer SET last_seen=?, silent_since=? WHERE host=?",
                        (now, now, host),
                    )
                else:
                    self._db.execute(
                        "UPDATE tracker_host_answer SET last_seen=? WHERE host=?", (now, host)
                    )

    def tracker_host_silence(self) -> dict[str, float]:
        """Each announce host to the time since which it has not answered."""
        with self._lock:
            rows = self._db.execute("SELECT host, silent_since FROM tracker_host_answer").fetchall()
        return {host: since for host, since in rows}

    def folder_scans(self) -> dict[str, float]:
        """When each Library Folder was last read in full, without an error."""
        with self._lock:
            return dict(self._db.execute("SELECT path, at FROM folder_scan").fetchall())

    def save_folder_scans(self, folders: Iterable[Path], errors: Iterable[Path]) -> None:
        """Remember a scan that just ended, for the folders where nothing failed."""
        failed, now = list(errors), time.time()
        clean = [
            (str(folder), now)
            for folder in folders
            if not any(path == folder or folder in path.parents for path in failed)
        ]
        with self._lock, self._db:
            self._db.executemany("INSERT OR REPLACE INTO folder_scan(path, at) VALUES (?,?)", clean)

    def torrents_setting(self, key: str, default: str = "") -> str:
        with self._lock:
            row = self._db.execute(
                "SELECT value FROM torrents_setting WHERE key=?", (key,)
            ).fetchone()
        return row[0] if row else default

    def save_torrents_setting(self, key: str, value: str) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO torrents_setting(key, value) VALUES (?,?)", (key, value)
            )

    def c411_all_notifications(self) -> list[dict]:
        """Every kept notification of every account (a deletion is c411's, not an account's)."""
        with self._lock:
            rows = self._db.execute("SELECT payload FROM c411_notifications").fetchall()
        return [json.loads(payload) for (payload,) in rows]

    def c411_notifications_read(self, account: str | None = None) -> tuple[str, float] | None:
        """The account and time of its last notifications read; with no account, the latest."""
        with self._lock:
            row = (
                self._db.execute(
                    "SELECT account, read_at FROM c411_notification_state WHERE account=?",
                    (account,),
                ).fetchone()
                if account
                else self._db.execute(
                    "SELECT account, read_at FROM c411_notification_state "
                    "ORDER BY read_at DESC LIMIT 1"
                ).fetchone()
            )
        return (row[0], row[1]) if row else None

    def save_c411_notifications(self, account: str, read_at: float, records: list[dict]) -> None:
        with self._lock, self._db:
            inserted = {}
            for kind in ("torrent_deleted", "slot_seeder_superseded"):
                cursor = self._db.executemany(
                    "INSERT OR IGNORE INTO c411_notifications "
                    "(account,id,type,infohash,payload,read_at) VALUES (?,?,?,?,?,?)",
                    (
                        (account, r["id"], kind, r["infohash"], json.dumps(r), read_at)
                        for r in records
                        if r["type"] == kind
                    ),
                )
                inserted[kind] = cursor.rowcount
            if any(inserted.values()):
                self._db.execute(
                    "INSERT INTO c411_notice_batches(account,created,removed,superseded) "
                    "VALUES (?,?,?,?)",
                    (
                        account,
                        read_at,
                        inserted["torrent_deleted"],
                        inserted["slot_seeder_superseded"],
                    ),
                )
            self._db.execute(
                "INSERT OR REPLACE INTO c411_notification_state(account, read_at) VALUES (?,?)",
                (account, read_at),
            )

    def latest_c411_batch(self) -> int:
        with self._lock:
            return self._db.execute(
                "SELECT COALESCE(MAX(id),0) FROM c411_notice_batches"
            ).fetchone()[0]

    def c411_batches_after(self, identifier: int) -> list[tuple[int, int, int]]:
        """Only anonymous totals are forwarded to a subscribed owner webhook."""
        with self._lock:
            return self._db.execute(
                "SELECT id, removed, superseded FROM c411_notice_batches "
                "WHERE id>? ORDER BY id LIMIT 100",
                (identifier,),
            ).fetchall()

    def c411_notice_inbox(self, account: str | None) -> dict:
        with self._lock:
            rows = self._db.execute(
                "SELECT id, created, removed, superseded, seen FROM c411_notice_batches "
                "WHERE account=? ORDER BY created DESC, id DESC LIMIT 100",
                (account,),
            ).fetchall()
            unread = self._db.execute(
                "SELECT COUNT(*) FROM c411_notice_batches WHERE account=? AND seen=0", (account,)
            ).fetchone()[0]
        return {
            "notices": [
                {
                    "kind": "c411-replacements",
                    "id": f"c411-{identifier}",
                    "created": created,
                    "removed": removed,
                    "superseded": superseded,
                    "seen": bool(seen),
                }
                for identifier, created, removed, superseded, seen in rows
            ],
            "unread": unread,
        }

    def see_c411_notice_batches(self, account: str | None) -> None:
        with self._lock, self._db:
            self._db.execute(
                "UPDATE c411_notice_batches SET seen=1 WHERE account=? AND seen=0", (account,)
            )

    def c411_replacement_outcomes(self, account: str) -> dict[str, dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT key, outcome, detail, at, snapshot FROM c411_replacement_outcomes"
                " WHERE account=?",
                (account,),
            ).fetchall()
        return {
            key: {"outcome": outcome, "detail": detail, "at": at, "snapshot": json.loads(snapshot)}
            for key, outcome, detail, at, snapshot in rows
        }

    def save_c411_replacement_outcome(
        self, account: str, key: str, outcome: str, detail: str, at: float, snapshot: dict
    ) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO c411_replacement_outcomes(account, key, outcome, detail,"
                " at, snapshot) VALUES (?,?,?,?,?,?)",
                (account, key, outcome, detail, at, json.dumps(snapshot)),
            )

    def c411_ignored(self, account: str) -> set[int]:
        with self._lock:
            return {
                r[0]
                for r in self._db.execute(
                    "SELECT request_id FROM c411_request_ignored WHERE account=?", (account,)
                )
            }

    def c411_ignore(self, account: str, request_id: int | None) -> None:
        """Ignore one request, or (None) bring every ignored one back."""
        with self._lock, self._db:
            if request_id is None:
                self._db.execute("DELETE FROM c411_request_ignored WHERE account=?", (account,))
            else:
                self._db.execute(
                    "INSERT OR IGNORE INTO c411_request_ignored VALUES (?,?)", (account, request_id)
                )

    def save_catalogue(
        self, rows: list[CatalogueRow], *, metadata: dict[str, dict] | None = None
    ) -> None:
        metadata = metadata or {}
        with self._lock, self._db:
            self._db.executemany(
                "INSERT INTO catalogue (infohash, title, size, seeders, category, download_url,"
                " details_url, seen_at, source, root, leechers, published_at, tracker, metadata)"
                " SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?"
                " WHERE NOT EXISTS (SELECT 1 FROM unavailable_torrent"
                " WHERE tracker = ? AND infohash = lower(?))"
                " ON CONFLICT(tracker, infohash) DO UPDATE SET"
                " title=excluded.title, size=excluded.size, seeders=excluded.seeders,"
                " category=excluded.category, download_url=excluded.download_url,"
                " details_url=excluded.details_url, seen_at=excluded.seen_at,"
                " source=excluded.source, root=COALESCE(excluded.root, catalogue.root),"
                " leechers=COALESCE(excluded.leechers, catalogue.leechers),"
                " published_at=COALESCE(excluded.published_at, catalogue.published_at),"
                " metadata=CASE WHEN excluded.metadata IS NULL THEN catalogue.metadata"
                " WHEN catalogue.metadata IS NULL THEN excluded.metadata"
                " ELSE json_patch(catalogue.metadata, excluded.metadata) END"
                # Live c411 rows outrank the bundled Catalogue, which outranks Zen
                # Lab's coarser categories: a source never replaces a better one.
                f" WHERE {_RANK.format('excluded')} >= {_RANK.format('catalogue')}",
                [
                    (
                        r.infohash,
                        r.title,
                        r.size,
                        r.seeders,
                        r.category,
                        r.download_url,
                        r.details_url,
                        r.seen_at,
                        r.source,
                        r.root,
                        r.leechers,
                        r.published_at,
                        self.tracker,
                        json.dumps(metadata[r.infohash], ensure_ascii=False, separators=(",", ":"))
                        if metadata.get(r.infohash)
                        else None,
                        self.tracker,
                        r.infohash,
                    )
                    for r in rows
                ],
            )

    def known_hashes(self, hashes: list[str], *, seen_before: float | None = None) -> set[str]:
        with self._lock:
            found = set()
            for i in range(0, len(hashes), 500):
                chunk = hashes[i : i + 500]
                marks = ",".join("?" * len(chunk))
                found |= {
                    str(r[0])
                    for r in self._db.execute(
                        "SELECT infohash FROM catalogue WHERE tracker = ?"
                        f" AND infohash IN ({marks})"
                        + (" AND seen_at < ?" if seen_before is not None else ""),
                        [self.tracker, *chunk, *([seen_before] if seen_before is not None else [])],
                    )
                }
                # Excluded torrents still count as seen when deciding where a crawl stops.
                found |= {
                    str(r[0])
                    for r in self._db.execute(
                        f"SELECT infohash FROM unavailable_torrent WHERE tracker = ?"
                        f" AND infohash IN ({marks})"
                        + (" AND seen_at < ?" if seen_before is not None else ""),
                        [self.tracker, *chunk, *([seen_before] if seen_before is not None else [])],
                    )
                }
            return found

    def catalogue(self, hashes: list[str] | None = None) -> list[CatalogueRow]:
        with self._lock:
            if hashes is None:
                rows = self._db.execute(
                    f"SELECT {_COLUMNS} FROM catalogue WHERE tracker = ?", (self.tracker,)
                ).fetchall()
            else:
                rows = []
                for i in range(0, len(hashes), 500):
                    chunk = hashes[i : i + 500]
                    marks = ",".join("?" * len(chunk))
                    rows.extend(
                        self._db.execute(
                            f"SELECT {_COLUMNS} FROM catalogue WHERE tracker = ?"
                            f" AND infohash IN ({marks})",
                            [self.tracker, *chunk],
                        ).fetchall()
                    )
        return [CatalogueRow(*r) for r in rows]

    def catalogue_titled(self, words: list[str], limit: int = 200) -> list[CatalogueRow]:
        """Catalogue torrents whose name holds every word, best seeded first."""
        if not words:
            return []
        where = " AND ".join("title LIKE ?" for _ in words)
        with self._lock:
            rows = self._db.execute(
                f"SELECT {_COLUMNS} FROM catalogue WHERE tracker = ? AND {where}"
                " ORDER BY seeders DESC LIMIT ?",
                [self.tracker] + [f"%{w}%" for w in words] + [limit],
            ).fetchall()
        return [CatalogueRow(*r) for r in rows]

    def catalogue_published(self, infohashes: list[str]) -> dict[str, float]:
        """When the Tracker published these torrents (UTC Unix time), where it said."""
        found: dict[str, float] = {}
        for start in range(0, len(infohashes), 500):
            chunk = [h.lower() for h in infohashes[start : start + 500]]
            with self._lock:
                rows = self._db.execute(
                    "SELECT infohash, published_at FROM catalogue WHERE tracker = ?"
                    f" AND published_at IS NOT NULL AND infohash IN ({','.join('?' * len(chunk))})",
                    (self.tracker, *chunk),
                ).fetchall()
            found.update({r[0].lower(): float(r[1]) for r in rows})
        return found

    def catalogue_seeded(self, categories: tuple[int, ...]) -> list[tuple[CatalogueRow, int]]:
        """Torrents of these categories that have a seeder, each with its insertion order
        (a newer row has a larger one), for the film index."""
        marks = ",".join("?" * len(categories))
        with self._lock:
            rows = self._db.execute(
                f"SELECT {_COLUMNS}, rowid FROM catalogue WHERE tracker = ? AND seeders > 0"
                f" AND category IN ({marks})",
                (self.tracker, *categories),
            ).fetchall()
        return [(CatalogueRow(*r[:-1]), int(r[-1])) for r in rows]

    def catalogue_music(self) -> list[tuple[CatalogueRow, dict]]:
        """Seeded music torrents (c411's 3000 range, audiobooks apart) with their listing's
        metadata, for the music follows."""
        with self._lock:
            rows = self._db.execute(
                f"SELECT {_COLUMNS}, metadata FROM catalogue WHERE tracker = ? AND seeders > 0"
                " AND category BETWEEN 3000 AND 3999 AND category != 3030"
                " AND metadata IS NOT NULL",
                (self.tracker,),
            ).fetchall()
        return [(CatalogueRow(*r[:-1]), json.loads(r[-1])) for r in rows]

    def catalogue_books(self) -> list[tuple[CatalogueRow, dict]]:
        """Seeded book torrents (c411's 7000 range) with their listing's metadata, for the
        book follows."""
        with self._lock:
            rows = self._db.execute(
                f"SELECT {_COLUMNS}, metadata FROM catalogue WHERE tracker = ? AND seeders > 0"
                " AND category BETWEEN 7000 AND 7999 AND metadata IS NOT NULL",
                (self.tracker,),
            ).fetchall()
        return [(CatalogueRow(*r[:-1]), json.loads(r[-1])) for r in rows]

    def catalogue_comics(self) -> list[tuple[CatalogueRow, dict]]:
        """Seeded book torrents (c411's 7000 range) with their listing's metadata, if any, for
        the comic follows: a comic's listing often states no ISBN."""
        with self._lock:
            rows = self._db.execute(
                f"SELECT {_COLUMNS}, metadata FROM catalogue WHERE tracker = ? AND seeders > 0"
                " AND category BETWEEN 7000 AND 7999",
                (self.tracker,),
            ).fetchall()
        return [(CatalogueRow(*r[:-1]), json.loads(r[-1]) if r[-1] else {}) for r in rows]

    def catalogue_adult(self) -> list[tuple[CatalogueRow, dict]]:
        """Seeded adult torrents (c411's 6000 range) with their listing's metadata, for the
        adult follows."""
        with self._lock:
            rows = self._db.execute(
                f"SELECT {_COLUMNS}, metadata FROM catalogue WHERE tracker = ? AND seeders > 0"
                " AND category BETWEEN 6000 AND 6999",
                (self.tracker,),
            ).fetchall()
        return [(CatalogueRow(*r[:-1]), json.loads(r[-1]) if r[-1] else {}) for r in rows]

    def update_catalogue_seeders(self, counts: dict[str, int]) -> None:
        """Apply swarm observations without claiming size/category metadata was refreshed."""
        with self._lock, self._db:
            self._db.executemany(
                "UPDATE catalogue SET seeders = ? WHERE tracker = ? AND infohash = ?",
                [(count, self.tracker, h.lower()) for h, count in counts.items() if count >= 0],
            )

    def catalogue_sized(self, size: int, limit: int = 10) -> list[CatalogueRow]:
        """Catalogue torrents of exactly this many bytes, best seeded first."""
        with self._lock:
            rows = self._db.execute(
                f"SELECT {_COLUMNS} FROM catalogue WHERE tracker = ? AND size = ?"
                " ORDER BY seeders DESC LIMIT ?",
                (self.tracker, size, limit),
            ).fetchall()
        return [CatalogueRow(*r) for r in rows]

    def catalogue_row(self, infohash: str) -> CatalogueRow | None:
        with self._lock:
            row = self._db.execute(
                f"SELECT {_COLUMNS} FROM catalogue WHERE tracker = ? AND infohash = ?",
                (self.tracker, infohash.lower()),
            ).fetchone()
        return CatalogueRow(*row) if row else None

    def catalogue_sizes(self) -> frozenset[int]:
        """Every Catalogue torrent's exact size, to recognise a release folder by size."""
        with self._lock:
            return frozenset(
                row[0]
                for row in self._db.execute(
                    "SELECT DISTINCT size FROM catalogue WHERE tracker = ?", (self.tracker,)
                )
            )

    def catalogue_size(self) -> int:
        with self._lock:
            return int(
                self._db.execute(
                    "SELECT COUNT(*) FROM catalogue WHERE tracker = ?", (self.tracker,)
                ).fetchone()[0]
            )

    def catalogue_category_counts(self) -> dict[int, int]:
        """Counts by tracker category without loading each cached release into memory."""
        with self._lock:
            return dict(
                self._db.execute(
                    "SELECT category, COUNT(*) FROM catalogue WHERE tracker=? GROUP BY category",
                    (self.tracker,),
                )
            )

    def catalogue_categories(self, hashes: list[str]) -> set[int]:
        """Categories of the given torrents, as far as the Catalogue knows them."""
        with self._lock:
            found: set[int] = set()
            for i in range(0, len(hashes), 500):
                chunk = hashes[i : i + 500]
                marks = ",".join("?" * len(chunk))
                found |= {
                    int(r[0])
                    for r in self._db.execute(
                        f"SELECT DISTINCT category FROM catalogue WHERE tracker = ?"
                        f" AND infohash IN ({marks}) AND category IS NOT NULL",
                        [self.tracker, *chunk],
                    )
                }
            return found

    def crawl_state(self, category: int) -> CrawlState:
        with self._lock:
            row = self._db.execute(
                "SELECT next_offset, complete, updated_at, limited"
                " FROM catalogue_crawl WHERE tracker = ? AND category = ?",
                (self.tracker, category),
            ).fetchone()
        if not row:
            return CrawlState(category)
        return CrawlState(category, int(row[0]), bool(row[1]), row[2], bool(row[3]))

    def save_crawl_state(self, state: CrawlState) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO catalogue_crawl"
                " (tracker, category, next_offset, complete, updated_at, limited)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    self.tracker,
                    state.category,
                    state.next_offset,
                    int(state.complete),
                    state.updated_at,
                    int(state.limited),
                ),
            )

    def limited_categories(self) -> set[int]:
        """Categories where the Indexer's paging limit prevented a complete crawl."""
        with self._lock:
            return {
                int(row[0])
                for row in self._db.execute(
                    "SELECT category FROM catalogue_crawl WHERE tracker = ? AND limited = 1",
                    (self.tracker,),
                )
            }

    def feed_state(self, name: str) -> FeedState:
        with self._lock:
            row = self._db.execute(
                "SELECT next_page, updated_at, count, limited, head_hashes, started_at"
                " FROM catalogue_feed WHERE tracker = ? AND name = ?",
                (self.tracker, name),
            ).fetchone()
        return (
            FeedState(name, row[0], row[1], row[2], bool(row[3]), tuple(json.loads(row[4])), row[5])
            if row
            else FeedState(name)
        )

    def save_feed_state(self, state: FeedState) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO catalogue_feed"
                " (tracker, name, next_page, updated_at, count, limited, head_hashes, started_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    self.tracker,
                    state.name,
                    state.next_page,
                    state.updated_at,
                    state.count,
                    int(state.limited),
                    json.dumps(state.head_hashes),
                    state.started_at,
                ),
            )

    def catalogue_updated_at(self) -> float | None:
        with self._lock:
            row = self._db.execute(
                "SELECT MAX(updated_at) FROM catalogue_crawl WHERE tracker = ?", (self.tracker,)
            ).fetchone()
        return float(row[0]) if row and row[0] is not None else None

    def crawl_paused(self) -> bool:
        """Whether a full crawl stopped before the end of some category."""
        with self._lock:
            row = self._db.execute(
                "SELECT 1 FROM catalogue_crawl WHERE tracker = ? AND next_offset > 0"
                " AND complete = 0 LIMIT 1",
                (self.tracker,),
            ).fetchone()
            feed = self._db.execute(
                "SELECT 1 FROM catalogue_feed WHERE tracker = ? AND next_page > 1"
                " AND name NOT LIKE '%-latest:%' AND name NOT LIKE 'c411-inventory:%' LIMIT 1",
                (self.tracker,),
            ).fetchone()
        return row is not None or feed is not None

    # Archives unpacked to Reseed --------------------------------------------

    def remember_unpacked(self, folder: Path, archive: Path) -> None:
        """The archive `folder` was unpacked from, until its Reseed is verified."""
        with self._lock, self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO unpacked_archive (folder, archive) VALUES (?, ?)",
                (str(folder), str(archive)),
            )

    def take_unpacked(self, folder: Path) -> Path | None:
        """The archive `folder` was unpacked from, forgotten once read."""
        with self._lock, self._db:
            row = self._db.execute(
                "SELECT archive FROM unpacked_archive WHERE folder = ?", (str(folder),)
            ).fetchone()
            self._db.execute("DELETE FROM unpacked_archive WHERE folder = ?", (str(folder),))
        return Path(row[0]) if row else None

    # Uploads ----------------------------------------------------------------

    def save_upload(self, upload: SavedUpload) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO upload (item_path, title, infohash, draft_id, made_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    str(upload.item_path),
                    upload.title,
                    upload.infohash,
                    upload.draft_id,
                    upload.made_at,
                ),
            )

    def uploads(self) -> list[SavedUpload]:
        """Every Upload made, newest first."""
        with self._lock:
            rows = self._db.execute(
                "SELECT item_path, title, infohash, draft_id, made_at FROM upload "
                "ORDER BY made_at DESC"
            ).fetchall()
        return [SavedUpload(Path(r[0]), r[1], r[2], r[3], r[4]) for r in rows]

    def cached_options(self, subcategory: int) -> tuple[str, float] | None:
        """The Category Options response kept for a subcategory, and when it was fetched."""
        with self._lock:
            row = self._db.execute(
                "SELECT body, fetched_at FROM category_options"
                " WHERE tracker = ? AND subcategory = ?",
                (self.tracker, subcategory),
            ).fetchone()
        return (str(row[0]), float(row[1])) if row else None

    def cache_options(self, subcategory: int, body: str, fetched_at: float) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO category_options (tracker, subcategory, body, fetched_at)"
                " VALUES (?, ?, ?, ?)",
                (self.tracker, subcategory, body, fetched_at),
            )

    # The saved Plan ---------------------------------------------------------

    def save_plan(
        self,
        items: list[SavedPlanItem],
        made_at: float | None = None,
        zen_added: float | None = None,
    ) -> None:
        """Replace the saved Plan, so it survives a crash or a restart."""
        if self.client_id != "default":
            plan = SavedPlan(time.time() if made_at is None else made_at, False, items, zen_added)
            self._write_client_plan(plan if items else None)
            return
        with self._lock, self._db:
            self._db.execute("DELETE FROM plan_item")
            self._db.execute("DELETE FROM plan_state")
            if not items:
                return
            self._db.execute(
                "INSERT INTO plan_state (id, made_at, sending, zen_added) VALUES (1, ?, 0, ?)",
                (time.time() if made_at is None else made_at, zen_added),
            )
            self._db.executemany(
                "INSERT INTO plan_item (position, infohash, title, size, seeders, category,"
                " folder, zen, note, outcome, reason, client_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                [
                    (
                        n,
                        i.infohash,
                        i.title,
                        i.size,
                        i.seeders,
                        i.category,
                        i.folder,
                        i.zen,
                        i.note,
                        i.outcome,
                        i.reason,
                        i.client_id,
                    )
                    for n, i in enumerate(items)
                ],
            )

    def _write_client_plan(self, plan: SavedPlan | None) -> None:
        with self._lock, self._db:
            self._db.execute("DELETE FROM client_plan WHERE client_id=?", (self.client_id,))
            if plan is not None:
                self._db.execute(
                    "INSERT INTO client_plan VALUES (?, ?)",
                    (self.client_id, json.dumps(asdict(plan))),
                )

    def saved_plan(self) -> SavedPlan | None:
        if self.client_id != "default":
            with self._lock:
                row = self._db.execute(
                    "SELECT payload FROM client_plan WHERE client_id=?", (self.client_id,)
                ).fetchone()
            if row is None:
                return None
            data = json.loads(row[0])
            data["items"] = [SavedPlanItem(**i) for i in data["items"]]
            return SavedPlan(**data)
        with self._lock:
            state = self._db.execute(
                "SELECT made_at, sending, zen_added FROM plan_state"
            ).fetchone()
            rows = self._db.execute(
                "SELECT infohash, title, size, seeders, category, folder, zen, note, outcome,"
                " reason, client_id FROM plan_item ORDER BY position"
            ).fetchall()
        if state is None:
            return None
        return SavedPlan(
            float(state[0]), bool(state[1]), [SavedPlanItem(*r) for r in rows], state[2]
        )

    def set_plan_sending(self, sending: bool) -> None:
        if self.client_id != "default":
            if plan := self.saved_plan():
                self._write_client_plan(replace(plan, sending=sending))
            return
        with self._lock, self._db:
            self._db.execute("UPDATE plan_state SET sending = ?", (int(sending),))

    def mark_plan_item(self, infohash: str, outcome: str, reason: str = "") -> None:
        if self.client_id != "default":
            if plan := self.saved_plan():
                items = [
                    replace(i, outcome=outcome, reason=reason or None)
                    if i.infohash == infohash
                    else i
                    for i in plan.items
                ]
                self._write_client_plan(replace(plan, items=items))
            return
        with self._lock, self._db:
            self._db.execute(
                "UPDATE plan_item SET outcome = ?, reason = ? WHERE infohash = ?",
                (outcome, reason or None, infohash),
            )

    def clear_plan(self) -> None:
        self.save_plan([])

    def merge_profile_history(self, binding: str, account: str) -> None:
        """Atomically adopt legacy key-bound days once the profile identifies their owner."""
        with self._lock, self._db:
            rows = self._db.execute(
                "SELECT old.day, old.payload, dest.payload FROM profile_history AS old "
                "LEFT JOIN profile_history AS dest ON dest.tracker=old.tracker "
                "AND dest.day=old.day AND dest.account=? "
                "WHERE old.tracker=? AND old.account=?",
                (account, self.tracker, binding),
            ).fetchall()
            for day, raw, existing in rows:
                old = json.loads(raw)
                current = json.loads(existing) if existing else {}
                # Measured API figures outrank replayed ledger values on overlapping days.
                first, last = (
                    (current, old) if old.get("api") and not current.get("api") else (old, current)
                )
                values = {
                    **first.get("values", {}),
                    **{k: v for k, v in last.get("values", {}).items() if v is not None},
                }
                merged = {
                    key: bool(current.get(key) or old.get(key))
                    for key in ("api", "failed", "companion", "ledger")
                }
                self._db.execute(
                    "INSERT OR REPLACE INTO profile_history(tracker,account,day,payload) "
                    "VALUES(?,?,?,?)",
                    (self.tracker, account, day, json.dumps({**merged, "values": values})),
                )
            self._db.execute(
                "DELETE FROM profile_history WHERE tracker=? AND account=?", (self.tracker, binding)
            )

    def profile_day(self, account: str, day: str) -> dict | None:
        with self._lock:
            row = self._db.execute(
                "SELECT payload FROM profile_history WHERE tracker = ? AND account = ? AND day = ?",
                (self.tracker, account, day),
            ).fetchone()
        return json.loads(row[0]) if row else None

    def save_profile_day(self, account: str, day: str, payload: dict) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO profile_history (tracker, account, day, payload)"
                " VALUES (?, ?, ?, ?)",
                (self.tracker, account, day, json.dumps(payload, allow_nan=False)),
            )

    def profile_days(self, account: str) -> list[tuple[str, dict]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT day, payload FROM profile_history WHERE tracker = ? AND account = ?"
                " ORDER BY day",
                (self.tracker, account),
            ).fetchall()
        return [(day, json.loads(payload)) for day, payload in rows]
