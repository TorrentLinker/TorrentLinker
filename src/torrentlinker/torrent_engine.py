"""The built-in Torrent Client's engine: libtorrent, in a process of its own.

A crash of libtorrent cannot take the app down, and no port is opened for the app to talk to it:
JSON requests and answers go through a pipe only the two of them hold (`run`, started by
`builtin_client.py`). When the app goes away, however it does, that pipe ends; the engine then
saves and stops.

It keeps its torrents in one database of its folder, readable by this user only: the `.torrent`
files in it carry private announce addresses. Two rules protect the files it seeds:

- a torrent is loaded stopped, and starts only once libtorrent has found its files as it left
  them: a disk that is not there never makes it download everything again (`missingFiles`);
- a stopped torrent is checked with libtorrent's `stop_when_ready`, which stops it again before it
  could ask for a single piece.
"""

from __future__ import annotations

import base64
import contextlib
import errno
import json
import os
import signal
import sqlite3
import sys
import time
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlsplit

TICK = 0.2  # seconds between two looks at what libtorrent reports, when nobody asks
UPDATE_EVERY = 1.0
SAVE_EVERY = 60.0
COUNT_EVERY = 1800.0  # seeding times, one write for all the torrents
REPORT = 60.0  # for libtorrent to say how all its torrents are, at a start
WAIT = 20.0  # for libtorrent to finish a rename or a deletion
CLOSING = 25.0  # to save every torrent before leaving
CHECKS = 1  # torrents checked at once: more would only make a hard disk seek
REMOVED_KEPT = 20_000
NOT_FOUND = (2, 3)  # the system's "no such file", and Windows' "no such folder"
NOT_EMPTY_WINDOWS = 145
KEPT = ("down", "up", "progress", "completed")
CHECKING = (0, 1, 7)  # libtorrent: waiting for its check, checking, reading what was saved


class Refused(Exception):
    """An answer for the app, with what kind of refusal it is."""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind


@dataclass(slots=True)
class Held:
    """One torrent: libtorrent's handle, and what libtorrent does not keep."""

    handle: Any
    hash: str
    name: str
    size: int
    save_path: str
    paths: dict[int, str]
    sizes: dict[int, int]
    trackers: list[tuple[str, int]]
    tags: set[str] = field(default_factory=set)
    category: str = ""
    running: bool = False  # what the owner asked for
    missing: bool = False
    loading: bool = False
    check: str = ""  # "", "queued" or "running"
    had: int = 0  # bytes it had when its check was asked
    said: dict[str, str] = field(default_factory=dict)
    answered: set[str] = field(default_factory=set)
    dirty: bool = False
    files_rev: int = 0
    rev: int = 0
    row: dict[str, Any] = field(default_factory=dict)


def _seconds(value: Any) -> int:
    return int(value.total_seconds()) if hasattr(value, "total_seconds") else int(value or 0)


def _when(value: Any) -> int:
    return int(value.timestamp()) if hasattr(value, "timestamp") else int(value or 0)


def safe_relative(name: str) -> str:
    """A file's new place inside its torrent; never outside it."""
    parts = PurePosixPath(name).parts
    if not parts or name.startswith("/") or ".." in parts or "\\" in name or ":" in parts[0]:
        raise Refused("refused", "This file name leads outside the torrent's folder.")
    return str(PurePosixPath(*parts))


class Engine:
    def __init__(self, folder: Path, settings: dict[str, Any], send: Any) -> None:
        import libtorrent as lt

        self.lt = lt
        self.send = send
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = folder / "torrents.sqlite"
        self.path.touch(mode=0o600)
        self.db = sqlite3.connect(self.path, timeout=1)
        # Held until this process ends, however it ends: two engines on the same torrents
        # would announce them twice and write over each other.
        self.db.execute("PRAGMA locking_mode=EXCLUSIVE")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS torrent (hash TEXT PRIMARY KEY, meta BLOB NOT NULL,"
            " resume BLOB, save_path TEXT NOT NULL, tags TEXT NOT NULL DEFAULT '[]',"
            " category TEXT NOT NULL DEFAULT '', running INTEGER NOT NULL DEFAULT 0,"
            " missing INTEGER NOT NULL DEFAULT 0, seeded INTEGER NOT NULL DEFAULT 0)"
        )
        self.torrents: dict[str, Held] = {}  # the last changed is last
        self.removed: deque[tuple[int, str]] = deque(maxlen=REMOVED_KEPT)
        self.rev = 0
        self.checks: deque[str] = deque()
        self.checking: set[str] = set()
        self.waiting: dict[tuple[str, str, int], tuple[float, int]] = {}
        self.saving = 0
        self.updated = 0.0
        self.saved = self.counted = time.monotonic()
        self.session = lt.session(self._pack(settings))
        self._load()

    # Settings ------------------------------------------------------------------------------

    def _pack(self, settings: dict[str, Any]) -> dict[str, Any]:
        lt = self.lt
        category = lt.alert.category_t
        numbers = [int(n) for n in str(settings.get("version", "0")).split(".")[:3] if n.isdigit()]
        numbers += [0] * (3 - len(numbers))
        address = settings.get("address") or ""
        port = int(settings["port"])
        listen = [f"{address}:{port}"] if address else [f"0.0.0.0:{port}", f"[::]:{port}"]
        proxy = urlsplit(settings.get("proxy") or "")
        found = not settings.get("private_only", False)
        opened = bool(settings.get("open_port", True)) and not proxy.hostname
        kinds = lt.proxy_type_t
        kind = kinds.socks5_pw if proxy.username else kinds.socks5
        return {
            # Itself, never another client (decision of 14 December 2026).
            "user_agent": f"TorrentLinker/{settings.get('version', '0')} libtorrent/"
            + ".".join(lt.version.split(".")[:3]),
            "peer_fingerprint": lt.generate_fingerprint("TK", *numbers, 0),
            "listen_interfaces": ",".join(listen),
            "enable_dht": found,
            "enable_lsd": found and not proxy.hostname,
            "enable_upnp": opened,
            "enable_natpmp": opened,
            # Everything goes through it, or nowhere: libtorrent never falls back to a direct
            # connection, and looks up no name by itself.
            "proxy_type": kind if proxy.hostname else kinds.none,
            "proxy_hostname": proxy.hostname or "",
            "proxy_port": proxy.port or 0,
            "proxy_username": proxy.username or "",
            "proxy_password": proxy.password or "",
            "proxy_peer_connections": True,
            "proxy_tracker_connections": True,
            "proxy_hostnames": True,
            "download_rate_limit": int(settings.get("download_limit", 0)),
            "upload_rate_limit": int(settings.get("upload_limit", 0)),
            "alert_mask": category.error_notification
            | category.status_notification
            | category.storage_notification
            | category.tracker_notification,
            "alert_queue_size": 500_000,  # a start tells several things about each torrent
            "connections_limit": 500,
            # This module says what runs; libtorrent stops nothing on its own.
            "active_downloads": -1,
            "active_seeds": -1,
            "active_limit": -1,
            "active_tracker_limit": -1,
            "stop_tracker_timeout": 3,
        }

    def do_settings(self, settings: dict[str, Any]) -> None:
        self.session.apply_settings(self._pack(settings))

    # Loading and saving --------------------------------------------------------------------

    def _load(self) -> None:
        lt = self.lt
        rows = self.db.execute(
            "SELECT hash, meta, resume, save_path, tags, category, running, missing, seeded"
            " FROM torrent"
        )
        for hash, meta, resume, save_path, tags, category, running, missing, seeded in rows:
            try:
                params = lt.load_torrent_buffer(meta)
                if resume:
                    kept = lt.read_resume_data(resume)
                    kept.ti = params.ti
                    params = kept
                params.save_path = save_path
                params.seeding_time = max(params.seeding_time, seeded)
                held = self._hold(params, tags=set(json.loads(tags)), category=category)
            except Exception as error:  # noqa: BLE001 - one bad row must not lose the others
                print(f"{hash}: not loaded: {type(error).__name__}", file=sys.stderr, flush=True)
                continue
            held.running, held.missing = bool(running), bool(missing)
            # Without anything saved, libtorrent says nothing: there is nothing to wait for.
            held.loading = bool(resume)
            if not resume and running:
                self._check(held)
        # One report on all of them: asking for each would take ten times longer.
        self.session.post_torrent_updates()
        end = time.monotonic() + REPORT
        while any(not held.row for held in self.torrents.values()) and time.monotonic() < end:
            self.session.wait_for_alert(500)
            self._listen()
        for held in list(self.torrents.values()):
            if not held.row:
                self._refresh(held)

    def _hold(self, params: Any, *, tags: set[str], category: str) -> Held:
        """Give a torrent to libtorrent, stopped."""
        lt = self.lt
        flags = lt.torrent_flags
        order = params.flags & flags.sequential_download
        params.flags = flags.paused | flags.duplicate_is_error | flags.update_subscribe | order
        handle = self.session.add_torrent(params)
        info = params.ti
        tiers = [*params.tracker_tiers, *[0] * len(params.trackers)]
        layout = info.layout()
        kept = [
            i
            for i in range(layout.num_files())
            if not layout.file_flags(i) & lt.file_flags_t.flag_pad_file
        ]
        renamed = dict(params.renamed_files)
        held = Held(
            handle=handle,
            hash=self._hash(params.info_hashes if params.info_hashes.has_v1() else info),
            name=info.name(),
            size=sum(layout.file_size(i) for i in kept),
            save_path=params.save_path,
            paths={i: str(renamed.get(i) or layout.file_path(i)).replace("\\", "/") for i in kept},
            sizes={i: layout.file_size(i) for i in kept},
            trackers=[(str(url), int(tiers[i])) for i, url in enumerate(params.trackers)],
            tags=tags,
            category=category,
        )
        self.torrents[held.hash] = held
        return held

    @staticmethod
    def _hash(info: Any) -> str:
        hashes = info if hasattr(info, "has_v1") else info.info_hashes()
        return str(hashes.v1 if hashes.has_v1() else hashes.get_best()).lower()

    def _keep(self, held: Held) -> None:
        """What this module knows of a torrent; libtorrent's own part follows (`_save`)."""
        self.db.execute(
            "UPDATE torrent SET save_path=?, tags=?, category=?, running=?, missing=? WHERE hash=?",
            (
                held.save_path,
                json.dumps(sorted(held.tags)),
                held.category,
                held.running,
                held.missing,
                held.hash,
            ),
        )

    def _save(self, held: Held, always: bool = False) -> None:
        held.dirty = False
        self.saving += 1
        held.handle.save_resume_data(0 if always else self.lt.torrent_handle.only_if_modified)

    # Reading what libtorrent reports -------------------------------------------------------

    def _state(self, held: Held, status: Any) -> str:
        """In qBittorrent's names, which the rest of the app reads."""
        end = "UP" if status.is_finished else "DL"
        if status.errc.value():
            return "missingFiles" if status.errc.value() in NOT_FOUND else "error"
        if held.missing and not held.check:
            return "missingFiles"
        if status.moving_storage:
            return "moving"
        if held.loading:
            return "checkingResumeData"
        if held.check:
            return "checkingUP" if held.had >= held.size else "checkingDL"
        if status.paused:
            return "stopped" + end
        if status.state in CHECKING:
            return "checking" + end
        if end == "UP":
            return "uploading" if status.upload_payload_rate > 0 else "stalledUP"
        return "downloading" if status.download_payload_rate > 0 else "stalledDL"

    def _refresh(self, held: Held, status: Any = None) -> None:
        """Bring the torrent's row up to date; a row that changed gets the next revision."""
        s = status or held.handle.status()
        down, up = int(s.all_time_download), int(s.all_time_upload)
        rate = int(s.download_payload_rate)
        left = int(s.total_wanted) - int(s.total_wanted_done)
        heads = {name.split("/", 1)[0] for name in held.paths.values()}
        # What it seeded is counted from when it downloaded little of it: qBittorrent's ratio.
        base = down if down > held.size / 100 else int(s.total_done)
        row = {
            "hash": held.hash,
            "name": held.name,
            "save_path": held.save_path,
            "root": heads.pop() if len(heads) == 1 else "",
            "size": held.size,
            "progress": float(s.progress),
            "state": self._state(held, s),
            "tags": sorted(held.tags),
            "category": held.category,
            "tracker": str(s.current_tracker or (held.trackers[0][0] if held.trackers else "")),
            "trackers": [url for url, _ in held.trackers],
            "answered": sorted(held.answered),
            "down": down,
            "up": up,
            "down_rate": rate,
            "up_rate": int(s.upload_payload_rate),
            "ratio": round(up / base, 4) if base else 0.0,
            "eta": left // rate if rate and left > 0 else -1,
            "seeds": int(s.num_seeds),
            "peers": max(int(s.num_peers) - int(s.num_seeds), 0),
            "swarm_seeds": int(s.num_complete),
            "swarm_peers": int(s.num_incomplete),
            "added": _when(s.added_time),
            "completed": _when(s.completed_time),
            "active": max(_when(s.last_upload), _when(s.last_download)),
            "files_rev": held.files_rev,
            "seeding": bool(s.is_finished and not s.paused and not held.check),
        }
        if row == {k: v for k, v in held.row.items() if k not in ("seeding_time", "at")}:
            return
        # Only what is worth writing down again: a torrent that merely starts or stops is not.
        held.dirty = held.dirty or any(row[k] != held.row.get(k, row[k]) for k in KEPT)
        # Not compared: it grows every second, and the app adds the time since `at` itself.
        held.row = {**row, "seeding_time": _seconds(s.seeding_duration), "at": time.time()}
        self.rev += 1
        held.rev = self.rev
        self.torrents.pop(held.hash, None)
        self.torrents[held.hash] = held

    def _listen(self) -> None:
        for alert in self.session.pop_alerts():
            handler = getattr(self, "_on_" + type(alert).__name__.removesuffix("_alert"), None)
            if handler is not None:
                handler(alert)

    def _of(self, alert: Any) -> Held | None:
        with contextlib.suppress(Exception):  # the handle of a torrent removed meanwhile
            return self.torrents.get(self._hash(alert.handle.info_hashes()))
        return None

    def _on_state_update(self, alert: Any) -> None:
        for status in alert.status:
            held = self.torrents.get(self._hash(status.info_hashes))
            if held is not None:
                self._refresh(held, status)

    def _on_torrent_checked(self, alert: Any) -> None:
        held = self._of(alert)
        if held is None:
            return
        if held.loading:
            held.loading = False  # its files are here
            if held.missing:
                held.missing = False
                self._keep(held)
            if held.running:
                held.handle.resume()
            else:
                self._refresh(held)
            return  # the next report says how it is: a start brings one of these for each
        if held.check:
            held.check = ""
            self.checking.discard(held.hash)
            # Nothing left of what it had: a disk that is not there, more likely than files the
            # owner deleted. It must not start and download everything again on its own.
            held.missing = held.had > 0 and held.handle.status().total_done == 0
            self._keep(held)
        if held.running and not held.missing:
            held.handle.unset_flags(self.lt.torrent_flags.stop_when_ready)
            held.handle.resume()
        self._refresh(held)
        self._save(held)
        self._next_checks()

    def _on_fastresume_rejected(self, alert: Any) -> None:
        """Its files are not as it left them. It stays stopped: started, it would check, find
        them gone and download everything again, perhaps only for a disk not connected yet."""
        held = self._of(alert)
        if held is not None and held.loading:
            held.loading, held.missing, held.had = False, True, held.size
            self._keep(held)
            self._refresh(held)

    def _on_torrent_error(self, alert: Any) -> None:
        held = self._of(alert)
        if held is not None:
            if held.check:
                held.check = ""
                self.checking.discard(held.hash)
                self._next_checks()
            self._refresh(held)

    def _on_file_error(self, alert: Any) -> None:
        self._on_torrent_error(alert)

    def _on_torrent_finished(self, alert: Any) -> None:
        held = self._of(alert)
        if held is not None and not held.check:
            self._refresh(held)
            self._save(held)

    def _on_tracker_reply(self, alert: Any) -> None:
        held = self._of(alert)
        if held is not None:
            held.said.pop(alert.tracker_url(), None)
            held.answered.add(alert.tracker_url())
            self._refresh(held)

    def _on_tracker_error(self, alert: Any) -> None:
        held = self._of(alert)
        if held is not None:
            url = alert.tracker_url()
            held.said[url] = str(alert.failure_reason() or alert.error.message())[:500]
            held.answered.discard(url)
            self._refresh(held)

    def _on_tracker_warning(self, alert: Any) -> None:
        held = self._of(alert)
        if held is not None:
            held.said[alert.tracker_url()] = str(alert.warning_message())[:500]

    def _on_save_resume_data(self, alert: Any) -> None:
        self.saving -= 1
        held = self._of(alert)
        if held is not None and not held.loading and not held.missing:
            data = self.lt.write_resume_data_buf(alert.params)
            self.db.execute("UPDATE torrent SET resume=? WHERE hash=?", (data, held.hash))

    def _on_save_resume_data_failed(self, alert: Any) -> None:
        self.saving -= 1

    def _on_storage_moved(self, alert: Any) -> None:
        held = self._of(alert)
        if held is not None:
            held.save_path = alert.storage_path()
            self._keep(held)
            self._refresh(held)
            self._save(held, always=True)

    def _on_storage_moved_failed(self, alert: Any) -> None:
        held = self._of(alert)
        if held is not None:
            print(f"{held.hash}: not moved: {alert.error.message()}", file=sys.stderr, flush=True)
            self._refresh(held)

    def _on_file_renamed(self, alert: Any) -> None:
        held = self._of(alert)
        if held is not None:
            held.paths[alert.index] = str(alert.new_name()).replace("\\", "/")
            held.files_rev += 1
            self._refresh(held)
            self._save(held, always=True)
            self._answer(("rename", held.hash, alert.index), None)

    def _on_file_rename_failed(self, alert: Any) -> None:
        held = self._of(alert)
        if held is not None:
            error = Refused("refused", f"The file was not renamed: {alert.error.message()}")
            self._answer(("rename", held.hash, alert.index), error)

    def _on_torrent_deleted(self, alert: Any) -> None:
        self._answer(("delete", self._hash(alert.info_hashes), 0), None)

    def _on_torrent_delete_failed(self, alert: Any) -> None:
        key = ("delete", self._hash(alert.info_hashes), 0)
        if alert.error.value() in (errno.ENOTEMPTY, errno.EEXIST, NOT_EMPTY_WINDOWS):
            self._answer(key, None)  # its folder also holds files that are not its own
            return
        problem = f"Some files were not deleted: {alert.error.message()}"
        self._answer(key, Refused("refused", problem))

    # Checking ------------------------------------------------------------------------------

    def _check(self, held: Held) -> None:
        if not held.check:
            held.had = held.had if held.missing else int(held.handle.status().total_done)
            held.check = "queued"
            self.checks.append(held.hash)
            self._refresh(held)
            self._next_checks()

    def _next_checks(self) -> None:
        while self.checks and len(self.checking) < CHECKS:
            held = self.torrents.get(self.checks.popleft())
            if held is None or held.check != "queued":
                continue
            held.check, held.loading = "running", False
            self.checking.add(held.hash)
            held.handle.clear_error()
            held.handle.pause()
            held.handle.force_recheck()
            # After the check is asked, never before: a torrent that is ready already uses this
            # flag up at once, and would then start when its check ends.
            held.handle.set_flags(self.lt.torrent_flags.stop_when_ready)
            held.handle.resume()

    # Requests ------------------------------------------------------------------------------

    def _find(self, hash: str) -> Held:
        held = self.torrents.get(hash.lower())
        if held is None:
            raise Refused("absent", "This torrent is no longer in the built-in client.")
        return held

    def do_changes(self, since: int) -> dict[str, Any]:
        """Every row changed after revision `since`, and the torrents removed after it."""
        whole = since <= 0 or (len(self.removed) == REMOVED_KEPT and self.removed[0][0] > since)
        rows = []
        for held in reversed(self.torrents.values()):
            if not whole and held.rev <= since:
                break
            rows.append(held.row)
        return {
            "rev": self.rev,
            "whole": whole,
            "rows": rows,
            "removed": [] if whole else [hash for rev, hash in self.removed if rev > since],
        }

    def do_torrent(self, hash: str) -> dict[str, Any] | None:
        held = self.torrents.get(hash.lower())
        if held is None:
            return None
        self._refresh(held)
        return held.row

    def do_files(self, hashes: list[str]) -> dict[str, Any]:
        """Each torrent's files, as [index, path, size], with the revision of its names."""
        found = {}
        for hash in hashes:
            if held := self.torrents.get(hash.lower()):
                files = [[i, name, held.sizes[i]] for i, name in held.paths.items()]
                found[held.hash] = [held.files_rev, files]
        return found

    def do_priorities(self, hash: str) -> list[int]:
        return [int(p) for p in self._find(hash).handle.get_file_priorities()]

    def do_pieces(self, hash: str) -> dict[str, Any]:
        """Per piece: 0 missing, 1 downloading, 2 verified."""
        held = self._find(hash)
        status = held.handle.status()
        info = held.handle.torrent_file()
        if len(status.pieces) == info.num_pieces():
            states = [2 if have else 0 for have in status.pieces]
        else:  # libtorrent lists none when it has them all, or none of them
            states = [2 if status.is_seeding else 0] * info.num_pieces()
        for piece in held.handle.get_download_queue():
            if not states[piece["piece_index"]]:
                states[piece["piece_index"]] = 1
        return {
            "states": states,
            "piece_size": info.piece_length(),
            "ranges": {
                str(i): [
                    info.map_file(i, 0, 1).piece,
                    info.map_file(i, max(size - 1, 0), 1).piece,
                ]
                for i, size in held.sizes.items()
            },
            "sequential": bool(status.flags & self.lt.torrent_flags.sequential_download),
        }

    def do_export(self, hash: str) -> str:
        held = self._find(hash)
        row = self.db.execute("SELECT meta FROM torrent WHERE hash=?", (held.hash,)).fetchone()
        return base64.b64encode(row[0]).decode()

    def do_said(self) -> dict[str, list[str]]:
        """What the trackers of a torrent none of them accepts last said."""
        return {
            held.hash: list(held.said.values())
            for held in self.torrents.values()
            if held.said and not held.answered and held.running
        }

    def do_add(
        self, data: str, save_path: str, tags: list[str], stopped: bool, sequential: bool
    ) -> str:
        lt = self.lt
        meta = base64.b64decode(data)
        try:
            params = lt.load_torrent_buffer(meta)
        except Exception:  # noqa: BLE001 - whatever is wrong with it
            raise Refused("refused", "This is not a valid .torrent file.") from None
        hash = self._hash(params.ti)
        if hash in self.torrents:
            raise Refused("exists", "This torrent is already in the built-in client.")
        for i in range(params.ti.layout().num_files()):
            safe_relative(params.ti.layout().file_path(i).replace("\\", "/"))
        params.save_path = save_path
        params.flags = lt.torrent_flags.sequential_download if sequential else 0
        # On disk first: whatever happens next, a torrent the app was told about is still here.
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO torrent (hash, meta, save_path, tags, running)"
                " VALUES (?,?,?,?,?)",
                (hash, meta, save_path, json.dumps(sorted(set(tags))), not stopped),
            )
        try:
            held = self._hold(params, tags=set(tags), category="")
        except Exception:
            with self.db:
                self.db.execute("DELETE FROM torrent WHERE hash=?", (hash,))
            raise
        held.running = not stopped
        if sequential:
            self._ends_first(held)
        if held.running:
            held.handle.resume()  # it checks what is already there, then downloads the rest
        self._refresh(held)
        self._save(held, always=True)
        return hash

    def _ends_first(self, held: Held) -> None:
        """The first and last pieces of each file first: a player looks for its index there."""
        info = held.handle.torrent_file()
        for i, size in held.sizes.items():
            if size:
                first = info.map_file(i, 0, 1).piece
                last = info.map_file(i, size - 1, 1).piece
                for piece in {first, last}:
                    held.handle.piece_priority(piece, 7)

    def do_start(self, hashes: list[str]) -> None:
        for held in self._all(hashes):
            held.running = True
            self._keep(held)
            if held.missing or held.handle.status().errc.value():
                self._check(held)  # it starts if its files are back
            elif not held.check and not held.loading:
                held.handle.unset_flags(self.lt.torrent_flags.stop_when_ready)
                held.handle.resume()
            self._refresh(held)

    def do_stop(self, hashes: list[str]) -> None:
        for held in self._all(hashes):
            held.running = False
            self._keep(held)
            if not held.check:
                held.handle.pause()
            self._refresh(held)
            self._save(held)

    def do_check(self, hashes: list[str]) -> None:
        for held in self._all(hashes):
            if held.missing:
                # Asked for by the owner: if nothing is there, the torrent is left stopped and
                # empty, and starting it then downloads it again.
                held.running, held.missing, held.had = False, False, 0
                self._keep(held)
            self._check(held)

    def _all(self, hashes: Iterable[str]) -> list[Held]:
        return [self.torrents[h.lower()] for h in hashes if h.lower() in self.torrents]

    def do_remove(self, hashes: list[str], delete_files: bool, _id: int) -> Any:
        """Forget them first: whatever happens next, they do not come back."""
        gone = self._all(hashes)
        self.db.executemany("DELETE FROM torrent WHERE hash=?", [(h.hash,) for h in gone])
        self.db.commit()
        for held in gone:
            del self.torrents[held.hash]
            self.checking.discard(held.hash)
            self.rev += 1
            self.removed.append((self.rev, held.hash))
            if delete_files:
                self.session.remove_torrent(held.handle, self.lt.session.delete_files)
            else:
                self.session.remove_torrent(held.handle)
        self._next_checks()
        if not (delete_files and gone):
            return None
        self._wait(("delete", gone[-1].hash, 0), _id)
        return LATER

    def do_rename(self, hash: str, old: str, new: str, _id: int) -> Any:
        held = self._find(hash)
        new = safe_relative(new)
        index = next((i for i, name in held.paths.items() if name == old), None)
        if index is None:
            raise Refused("refused", "This torrent has no file of that name.")
        if new in held.paths.values():
            raise Refused("refused", "This torrent already has a file of that name.")
        root = Path(held.save_path)
        # libtorrent would write over a file that has this name already.
        if os.path.lexists(root / old) and os.path.lexists(root / new):
            raise Refused("refused", "A file of that name already exists. Nothing was renamed.")
        self._wait(("rename", held.hash, index), _id)
        held.handle.rename_file(index, new)
        return LATER

    def do_move(self, hash: str, save_path: str) -> None:
        held = self._find(hash)
        if not os.path.isabs(save_path):
            raise Refused("refused", "Choose a destination folder.")
        held.handle.move_storage(save_path, self.lt.move_flags_t.dont_replace)
        self._refresh(held)

    def do_priority(self, hash: str, indexes: list[int], priority: int) -> None:
        held = self._find(hash)
        priorities = list(held.handle.get_file_priorities())
        for i in indexes:
            if i not in held.paths:
                raise Refused("refused", "This torrent has no such file.")
            priorities[i] = priority
        held.handle.prioritize_files(priorities)
        held.dirty = True

    def do_tags(self, hashes: list[str], add: list[str], remove: list[str]) -> None:
        for held in self._all(hashes):
            held.tags = (held.tags | set(add)) - set(remove)
            self._keep(held)
            self._refresh(held)

    def do_category(self, hash: str, category: str) -> None:
        held = self._find(hash)
        held.category = category
        self._keep(held)
        self._refresh(held)

    def do_limits(self, hash: str, download: int, upload: int) -> None:
        held = self._find(hash)
        held.handle.set_download_limit(download)
        held.handle.set_upload_limit(upload)
        held.dirty = True

    def do_trackers(self, hash: str, trackers: list[list[Any]] | None = None) -> list[list[Any]]:
        held = self._find(hash)
        if trackers is not None:
            held.handle.replace_trackers([{"url": url, "tier": tier} for url, tier in trackers])
            held.trackers = [(str(url), int(tier)) for url, tier in trackers]
            urls = {url for url, _ in held.trackers}
            held.answered &= urls
            held.said = {url: said for url, said in held.said.items() if url in urls}
            self._refresh(held)
            self._save(held, always=True)
        return [[url, tier] for url, tier in held.trackers]

    def do_reannounce(self, hash: str) -> None:
        self._find(hash).handle.force_reannounce()

    def do_status(self) -> dict[str, Any]:
        return {"port": self.session.listen_port(), "torrents": len(self.torrents)}

    # Answers that wait for libtorrent ------------------------------------------------------

    def _wait(self, key: tuple[str, str, int], request: int) -> None:
        self.waiting[key] = (time.monotonic() + WAIT, request)

    def _answer(self, key: tuple[str, str, int], error: Refused | None) -> None:
        if found := self.waiting.pop(key, None):
            self.reply(found[1], None, error)

    # Running -------------------------------------------------------------------------------

    def reply(self, number: int, result: Any, error: Refused | None = None) -> None:
        self.db.commit()  # what is answered as done is on disk
        answer(self.send, number, result, error)

    def request(self, request: dict[str, Any]) -> None:
        number, name = int(request["id"]), str(request["do"])
        try:
            values = dict(request.get("with") or {})
            if name in ("remove", "rename"):
                values["_id"] = number
            result = getattr(self, "do_" + name)(**values)
        except Refused as refused:
            self.reply(number, None, refused)
        except Exception as error:  # noqa: BLE001 - one request must not stop the engine
            print(f"{name}: {type(error).__name__}: {error}", file=sys.stderr, flush=True)
            self.reply(number, None, Refused("failed", "The built-in client could not do this."))
        else:
            if result is not LATER:
                self.reply(number, result)

    def tick(self) -> None:
        now = time.monotonic()
        self._listen()
        self.db.commit()
        if now - self.updated >= UPDATE_EVERY:
            self.updated = now
            self.session.post_torrent_updates()
        if now - self.saved >= SAVE_EVERY:
            self.saved = now
            for held in list(self.torrents.values()):
                if held.dirty and not held.loading and not held.missing:
                    self._save(held)
        if now - self.counted >= COUNT_EVERY:
            self.counted = now
            self._count()
        for key, (end, _) in list(self.waiting.items()):
            if now > end:
                self._answer(key, Refused("refused", "The files are still in use. Try again."))

    def _count(self) -> None:
        now = time.time()
        self.db.executemany(
            "UPDATE torrent SET seeded=? WHERE hash=?",
            [
                (int(held.row["seeding_time"] + now - held.row["at"]), held.hash)
                for held in self.torrents.values()
                if held.row["seeding"]
            ],
        )

    def close(self) -> None:
        """Stop, save what changed, and leave."""
        self._count()
        self.session.pause()
        for held in self.torrents.values():
            if held.dirty and not held.loading and not held.missing:
                self._save(held)
        end = time.monotonic() + CLOSING
        while self.saving > 0 and time.monotonic() < end:
            self._listen()
            time.sleep(0.02)
        self.db.commit()
        self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        self.db.close()


LATER = object()


def answer(send: Any, number: int, result: Any, error: Refused | None = None) -> None:
    said: dict[str, Any] = {"id": number, "result": result}
    if error is not None:
        said = {"id": number, "error": str(error), "kind": error.kind}
    with contextlib.suppress(OSError):  # the app left meanwhile
        send(json.dumps(said, separators=(",", ":")).encode())


def run(folder: str, pipe: Any) -> None:
    """The process: `pipe` is a multiprocessing Connection, its first message the settings."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # Ctrl+C reaches the app, which closes the pipe
    try:
        first = json.loads(pipe.recv_bytes())
    except (EOFError, OSError):
        return
    try:
        engine = Engine(Path(folder), first["with"], pipe.send_bytes)
    except ImportError:
        problem = "The built-in client is not included in this installation."
    except sqlite3.OperationalError as error:
        problem = "The built-in client's list of torrents cannot be opened."
        if "locked" in str(error):
            problem = "The built-in client already runs in another TorrentLinker."
    else:
        answer(pipe.send_bytes, first["id"], {"version": engine.lt.version})
        _serve(engine, pipe)
        return
    answer(pipe.send_bytes, first["id"], None, Refused("failed", problem))


def _serve(engine: Engine, pipe: Any) -> None:
    while True:
        # Someone waits for libtorrent, or a check goes on: look again soon.
        busy = engine.waiting or engine.checking
        try:
            if pipe.poll(0.02 if busy else TICK):
                request = json.loads(pipe.recv_bytes())
                if request["do"] == "leave":
                    raise EOFError
                engine.request(request)
        except (EOFError, OSError):
            engine.close()
            return
        engine.tick()
