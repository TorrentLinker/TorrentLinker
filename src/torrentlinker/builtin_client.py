"""The Torrent Client built into TorrentLinker, seen as the app sees every other client (#59).

The torrents are held by `torrent_engine.py`, in a process of its own; `EngineProcess` starts it,
talks to it and starts it again if it stops. `BuiltinApi` is the adapter: it keeps a copy of the
list and asks only for what changed since, so a library of 100,000 torrents stays quick to read.
"""

from __future__ import annotations

import atexit
import base64
import contextlib
import json
import logging
import multiprocessing
import secrets
import threading
import time
from collections.abc import Callable, Mapping
from concurrent.futures import Future
from dataclasses import replace
from pathlib import Path
from typing import Any

from torrentlinker.client_folders import ClientFolder
from torrentlinker.domain import Torrent, TorrentFile
from torrentlinker.qbit import AlreadyInClient
from torrentlinker.torrent_engine import run

log = logging.getLogger("torrentlinker")

PORTS = range(54000, 65536)
STARTING = 120.0  # to load a very large list
ANSWER = 60.0
LEAVING = 30.0
STARTS, STARTS_IN = 5, 600.0  # a client that stops more often than this is left stopped
FILES_AT_ONCE = 2000
AGED = 60.0  # seconds after which a seeding torrent's time is counted again


def random_port() -> int:
    """Picked once per installation: a port everyone uses is one networks look for."""
    return secrets.choice(PORTS)


class BuiltinClientError(RuntimeError):
    """What the built-in client refused, in words for the user."""


class EngineProcess:
    """One engine for one folder. Safe to call from several threads."""

    def __init__(self, folder: Path, settings: Callable[[], Mapping[str, Any]]) -> None:
        self.folder = folder
        self.settings = settings
        self.version = ""
        self.generation = 0  # a new one has its own revisions
        # Called with the hash of a torrent whose files go to the Trash: it has shared enough.
        self.on_shared: Callable[[str], None] | None = None
        self.on_damaged: Callable[[str, str], None] | None = None
        self._lock = threading.RLock()
        self._sending = threading.Lock()
        self._process: Any = None
        self._pipe: Any = None
        self._answers: dict[int, Future[Any]] = {}
        self._number = 0
        self._starts: list[float] = []
        self._closed = False
        atexit.register(self.close)

    def _start(self) -> None:
        """Under the lock."""
        if self._closed:
            raise ConnectionError("The built-in client is stopped.")
        if self._process is not None and self._process.is_alive():
            return
        now = time.monotonic()
        self._starts = [at for at in self._starts if now - at < STARTS_IN]
        if len(self._starts) >= STARTS:
            raise ConnectionError("The built-in client stopped several times. See the log.")
        self._starts.append(now)
        context = multiprocessing.get_context("spawn")
        ours, theirs = context.Pipe()
        process = context.Process(
            target=run, args=(str(self.folder), theirs), name="torrentlinker-client", daemon=True
        )
        process.start()
        theirs.close()  # held here too, its end would never be seen
        if self.generation:
            code = self._exit_code()
            log.log(
                logging.INFO if code == 0 else logging.WARNING,
                "The built-in client had stopped (%s): started again.",
                code,
            )
        self._process, self._pipe = process, ours
        threading.Thread(target=self._read, args=(ours,), daemon=True).start()
        try:
            first = self._send("start", dict(self.settings())).result(STARTING)
        except Exception:
            self._stop(process, ours)
            raise
        self.version = str(first["version"])
        self.generation += 1

    def _exit_code(self) -> Any:
        return self._process.exitcode if self._process is not None else None

    def _read(self, pipe: Any) -> None:
        with contextlib.suppress(EOFError, OSError):
            while True:
                said = json.loads(pipe.recv_bytes())
                if event := said["result"] if not said["id"] else None:
                    self._told(event)
                answer = self._answers.pop(said["id"], None)
                if answer is None:
                    continue
                if "error" not in said:
                    answer.set_result(said["result"])
                elif said["kind"] == "exists":
                    answer.set_exception(AlreadyInClient())
                else:
                    answer.set_exception(BuiltinClientError(said["error"]))
        with self._sending:
            lost, self._answers = self._answers, {}
        for answer in lost.values():
            answer.set_exception(ConnectionError("The built-in client stopped."))

    def _told(self, event: dict[str, Any]) -> None:
        told: tuple[Any, tuple[str, ...]] = (self.on_shared, (event["hash"],))
        if event["event"] == "damaged":
            told = (self.on_damaged, (event["hash"], event["name"]))
        if told[0] is not None:
            threading.Thread(target=told[0], args=told[1], daemon=True).start()

    def _send(self, name: str, values: dict[str, Any]) -> Future[Any]:
        answer: Future[Any] = Future()
        with self._sending:
            self._number += 1
            self._answers[self._number] = answer
            request = {"id": self._number, "do": name, "with": values}
            try:
                self._pipe.send_bytes(json.dumps(request).encode())
            except (OSError, ValueError):
                self._answers.pop(self._number, None)
                raise ConnectionError("The built-in client stopped.") from None
        return answer

    def ask(self, name: str, **values: Any) -> Any:
        with self._lock:
            self._start()
            answer = self._send(name, values)
        try:
            return answer.result(ANSWER)
        except TimeoutError:
            raise ConnectionError("The built-in client does not answer.") from None

    def apply(self) -> None:
        """The settings changed. An engine that is not running reads them when it starts."""
        with self._lock:
            running = self._process is not None and self._process.is_alive()
        if running:
            self.ask("settings", settings=dict(self.settings()))

    def rest(self) -> None:
        """Let it save and leave; the next request starts it again, with its settings of then."""
        with self._lock:
            if self._process is not None and self._process.is_alive():
                self._stop(self._process, self._pipe)
                self._starts = []  # wanted, unlike a client that stops on its own

    def close(self) -> None:
        """Let it save and leave."""
        with self._lock:
            self._closed = True
            if self._process is not None:
                self._stop(self._process, self._pipe)
        atexit.unregister(self.close)

    @staticmethod
    def _stop(process: Any, pipe: Any) -> None:
        # Closing the pipe is not enough here: the thread reading it keeps it open.
        with contextlib.suppress(OSError, ValueError):
            pipe.send_bytes(b'{"id": 0, "do": "leave"}')
        process.join(LEAVING)
        if process.is_alive():
            process.kill()
            process.join(5)
        pipe.close()


class BuiltinApi:
    client_name = "TorrentLinker"
    supports_category_tags = True
    can_move_from_empty_layout = True
    management_controls = ("reannounce", "limits", "category", "location")

    def __init__(self, engine: EngineProcess, save_path: str, *, add_stopped: bool = False) -> None:
        self._engine = engine
        self._save_path = save_path
        self._add_stopped = add_stopped
        self._lock = threading.Lock()
        self._generation = self._rev = -1
        self._rows: dict[str, dict[str, Any]] = {}
        self._made: dict[str, tuple[float, Torrent]] = {}
        self._files: dict[str, tuple[int, dict[str, int]]] = {}

    def prefer(self, save_path: str, add_stopped: bool) -> None:
        self._save_path, self._add_stopped = save_path, add_stopped

    # Reading -------------------------------------------------------------------------------

    def check(self) -> str:
        self._engine.ask("status")
        return f"libtorrent {self._engine.version}"

    def default_save_path(self) -> str:
        return self._save_path

    def folder_settings(self) -> list[ClientFolder]:
        return [ClientFolder("", self._save_path, "default")]

    def add_stopped_default(self) -> bool | None:
        return self._add_stopped

    def _update(self) -> None:
        """Bring the copy of the list up to date. Under the lock."""
        since = self._rev if self._generation == self._engine.generation else 0
        changes = self._engine.ask("changes", since=since)
        if self._generation != self._engine.generation and since:
            changes = self._engine.ask("changes", since=0)  # it was started again just now
        self._generation = self._engine.generation
        self._rev = changes["rev"]
        if changes["whole"]:
            self._rows, self._made, self._files = {}, {}, {}
        for hash in changes["removed"]:
            for kept in (self._rows, self._made, self._files):
                kept.pop(hash, None)  # type: ignore[attr-defined]
        for row in changes["rows"]:
            self._rows[row["hash"]] = row
            self._made.pop(row["hash"], None)

    def torrents(self, tag: str | None = None, with_files: bool = True) -> list[Torrent]:
        with self._lock:
            self._update()
            rows = [r for r in self._rows.values() if tag is None or tag in r["tags"]]
            if with_files:
                self._read_files(rows)
            now = time.time()
            return [self._shown(row, with_files, now) for row in rows]

    def torrent(self, hash: str, with_files: bool = True) -> Torrent | None:
        row = self._engine.ask("torrent", hash=hash)
        if row is None:
            return None
        found = _torrent(row, time.time())
        return replace(found, files=self.files(hash)) if with_files else found

    def _read_files(self, rows: list[dict[str, Any]]) -> None:
        old = [
            row["hash"]
            for row in rows
            if self._files.get(row["hash"], (-1, {}))[0] != row["files_rev"]
        ]
        for start in range(0, len(old), FILES_AT_ONCE):
            found = self._engine.ask("files", hashes=old[start : start + FILES_AT_ONCE])
            for hash, (rev, files) in found.items():
                self._files[hash] = (rev, {name: size for _, name, size in files})

    def _shown(self, row: dict[str, Any], with_files: bool, now: float) -> Torrent:
        at, made = self._made.get(row["hash"], (0.0, None))
        if made is None or (row["seeding"] and now - at > AGED):
            made = _torrent(row, now)
            self._made[row["hash"]] = (now, made)
        if with_files:
            return replace(made, files=dict(self._files.get(row["hash"], (0, {}))[1]))
        return made

    def _listing(self, hash: str) -> list[list[Any]]:
        found = self._engine.ask("files", hashes=[hash])
        if not found:
            raise BuiltinClientError("This torrent is no longer in the built-in client.")
        return next(iter(found.values()))[1]

    def files(self, hash: str) -> dict[str, int]:
        return {name: size for _, name, size in self._listing(hash)}

    def file_listing(self, hash: str) -> list[TorrentFile]:
        wanted = self._engine.ask("priorities", hash=hash)
        return [TorrentFile(i, name, size, wanted[i] > 0) for i, name, size in self._listing(hash)]

    def piece_states(self, hash: str) -> list[int]:
        return list(self._engine.ask("pieces", hash=hash)["states"])

    def media_preview_state(self, hash: str) -> dict[str, Any]:
        """Read live sequential mode and verified pieces. Never changes download priorities."""
        row = self._engine.ask("torrent", hash=hash)
        if row is None:
            raise ValueError("Torrent is no longer present in the built-in client.")
        pieces = self._engine.ask("pieces", hash=hash)
        files = []
        for index, name, size in self._listing(hash):
            first, last = pieces["ranges"][str(index)]
            files.append({"name": name, "size": size, "piece_range": [first, last]})
        return {
            "sequential": pieces["sequential"],
            "state": row["state"],
            "piece_size": pieces["piece_size"],
            "files": files,
            "piece_states": pieces["states"],
        }

    def tracker_messages(self) -> dict[str, list[str]]:
        return dict(self._engine.ask("said"))

    def export_torrent(self, hash: str) -> bytes:
        return base64.b64decode(self._engine.ask("export", hash=hash))

    # Adding --------------------------------------------------------------------------------

    def add(self, data: bytes, save_path: str, tags: list[str]) -> str:
        """Its files are already there, under names the app may still change."""
        return self._add(data, save_path, tags, stopped=True, sequential=False, fresh=False)

    def download(
        self,
        data: bytes,
        save_path: str,
        tags: list[str],
        *,
        sequential: bool = False,
        stopped: bool = False,
    ) -> str:
        return self._add(
            data,
            save_path,
            tags,
            stopped=stopped,
            sequential=sequential,
            fresh=True,
        )

    def _add(self, data: bytes, save_path: str, tags: list[str], **how: bool) -> str:
        return str(
            self._engine.ask(
                "add",
                data=base64.b64encode(data).decode(),
                save_path=save_path,
                tags=tags,
                **how,
            )
        )

    def take(
        self,
        data: bytes,
        save_path: str,
        files: list[TorrentFile],
        trackers: list[tuple[str, int]],
        torrent: Torrent,
        *,
        quick: bool,
    ) -> None:
        """Hold, stopped, a torrent another client shares from these same files."""
        self._engine.ask(
            "take",
            data=base64.b64encode(data).decode(),
            save_path=save_path,
            files=[[f.name, f.size, f.wanted] for f in files],
            trackers=[list(entry) for entry in trackers],
            tags=sorted(torrent.tags),
            category=torrent.category,
            known={
                "up": torrent.uploaded or 0,
                "down": torrent.downloaded or 0,
                "seeding": int(torrent.seeding_time) if torrent.seeding_time_known else 0,
                "added": torrent.added_at or 0,
                "completed": torrent.completed_at or 0,
                "active": torrent.last_activity_at or 0,
            },
            quick=quick,
        )

    # Acting --------------------------------------------------------------------------------

    def rename_file(self, hash: str, old: str, new: str) -> None:
        self._engine.ask("rename", hash=hash, old=old, new=new)

    def set_location(self, hash: str, save_path: str) -> None:
        self._engine.ask("move", hash=hash, save_path=save_path)

    def set_file_priority(self, hash: str, indexes: list[int], priority: int) -> None:
        self._engine.ask("priority", hash=hash, indexes=indexes, priority=priority)

    def recheck(self, hash: str) -> None:
        self._engine.ask("check", hashes=[hash])

    def pause(self, hash: str) -> None:
        self._engine.ask("stop", hashes=[hash])

    def resume(self, hash: str) -> None:
        self.start(hash)

    def start(self, hash: str) -> None:
        self._engine.ask("start", hashes=[hash])

    def remove(self, hash: str, *, delete_files: bool = False) -> None:
        self._engine.ask("remove", hashes=[hash], delete_files=delete_files)

    def act_many(self, hashes: list[str], action: str) -> None:
        """Pause, resume, recheck, remove or delete many torrents in one request."""
        if action in {"remove", "delete"}:
            self._engine.ask("remove", hashes=hashes, delete_files=action == "delete")
        elif name := {"pause": "stop", "resume": "start", "recheck": "check"}.get(action):
            self._engine.ask(name, hashes=hashes)
        else:
            raise ValueError("Unknown torrent action")

    def add_tags(self, hash: str, tags: list[str]) -> None:
        self.add_tags_many([hash], tags)

    def add_tags_many(self, hashes: list[str], tags: list[str]) -> None:
        self._engine.ask("tags", hashes=hashes, add=tags, remove=[])

    def remove_tags(self, hash: str, tags: list[str]) -> None:
        self._engine.ask("tags", hashes=[hash], add=[], remove=tags)

    def manage_control(self, hash: str, action: str, values: dict[str, Any]) -> None:
        """Explicit owner controls. Paths are already in the client's namespace."""
        if action == "reannounce":
            self.reannounce(hash)
        elif action == "limits":
            self._engine.ask(
                "limits",
                hash=hash,
                download=values["download_limit"],
                upload=values["upload_limit"],
            )
        elif action == "category":
            if any(t.startswith("torrentlinker") for t in [values["category"], *values["tags"]]):
                raise ValueError("TorrentLinker control tags are reserved.")
            self._engine.ask("category", hash=hash, category=values["category"])
            if values["tags"]:
                self.add_tags(hash, values["tags"])
        elif action == "location":
            if not values["path"].strip():
                raise ValueError("Choose a destination folder.")
            self.set_location(hash, values["path"])
        else:
            raise ValueError("Unsupported torrent control.")

    # Trackers ------------------------------------------------------------------------------

    def announce_entries(self, hash: str) -> list[Any]:
        from torrentlinker.tracker_updates import Announce

        return [Announce(url, tier) for url, tier in self._engine.ask("trackers", hash=hash)]

    def apply_announces(self, hash: str, before: list[Any], after: list[Any]) -> None:
        if self.announce_entries(hash) != list(before):
            raise RuntimeError("Tracker entries changed since the preview.")
        self._engine.ask("trackers", hash=hash, trackers=[[a.url, a.tier] for a in after])

    def remove_announces(self, hash: str, urls: list[str]) -> None:
        """Take these announce URLs off one torrent, and nothing else."""
        kept = [[a.url, a.tier] for a in self.announce_entries(hash) if a.url not in urls]
        self._engine.ask("trackers", hash=hash, trackers=kept)

    def reannounce(self, hash: str) -> None:
        self._engine.ask("reannounce", hash=hash)


def _torrent(row: dict[str, Any], now: float) -> Torrent:
    folder = Path(row["save_path"])
    seeded = row["seeding_time"] + (max(now - row["at"], 0) if row["seeding"] else 0)
    return Torrent(
        hash=row["hash"],
        name=row["name"],
        save_path=folder,
        tags=frozenset(row["tags"]),
        progress=row["progress"],
        state=row["state"],
        tracker=row["tracker"],
        trackers=tuple(row["trackers"]),
        answered=tuple(row["answered"]),
        category=row["category"],
        swarm_seeders=row["swarm_seeds"],
        swarm_peers=row["swarm_peers"],
        seeding_time=seeded,
        size=row["size"],
        download_rate=row["down_rate"],
        upload_rate=row["up_rate"],
        ratio=row["ratio"],
        eta=row["eta"],
        connected_seeds=row["seeds"],
        connected_peers=row["peers"],
        content_path=folder / row["root"] if row["root"] else folder,
        uploaded=row["up"],
        downloaded=row["down"],
        added_at=row["added"] or None,
        completed_at=row["completed"] or None,
        last_activity_at=row["active"] or None,
    )
